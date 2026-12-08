"""SQLAlchemy repositories for the `dataset` domain (moved from database/repositories.py, 26-11-14)."""
from datetime import datetime, timezone
from typing import Any, List, Optional, Union
from uuid import UUID
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import (
    DataClassification,
    DatasetPurpose,
    DatasetStatus,
    PipelineStage,
    TrainingReadiness,
    ValidationStatus,
)
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_dataset_repo import IDatasetRepository
from usfds_infra.database.models import DatasetArtifactModel, DatasetModel
from usfds_infra.database.repos.model import SqliteTrainingRunRepository  # shared _sanitize_json helper


class SqliteDatasetRepository(IDatasetRepository):
    """SQLite implementation of IDatasetRepository using SQLAlchemy."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _sanitize_json(obj: Any) -> Any:
        import math
        if isinstance(obj, float):
            if math.isnan(obj):
                return None
            if math.isinf(obj):
                return 1.0 if obj > 0 else 0.0
            return obj
        if isinstance(obj, dict):
            return {k: SqliteTrainingRunRepository._sanitize_json(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [SqliteTrainingRunRepository._sanitize_json(v) for v in obj]
        return obj

    def _to_entity(self, model: DatasetModel) -> Dataset:
        classification = None
        if model.data_classification:
            try:
                classification = DataClassification(model.data_classification)
            except ValueError:
                classification = model.data_classification

        purpose_val: Union[DatasetPurpose, str] = DatasetPurpose.TRAINING
        raw_purpose = getattr(model, "dataset_purpose", None)
        if raw_purpose:
            try:
                purpose_val = DatasetPurpose(raw_purpose)
            except ValueError:
                purpose_val = raw_purpose

        readiness_val: Union[TrainingReadiness, str] = TrainingReadiness.READY
        raw_readiness = getattr(model, "training_readiness", None)
        if raw_readiness:
            try:
                readiness_val = TrainingReadiness(raw_readiness)
            except ValueError:
                readiness_val = raw_readiness

        status_val: Union[DatasetStatus, str] = DatasetStatus.ACTIVE
        if model.status:
            try:
                status_val = DatasetStatus(model.status)
            except ValueError:
                status_val = model.status

        return Dataset(
            dataset_id=UUID(model.dataset_id),
            project_id=UUID(model.project_id),
            user_id=UUID(model.user_id),
            dataset_name=model.dataset_name,
            display_name=model.display_name,
            description=model.description,
            contains_pii=model.contains_pii,
            data_classification=classification,
            dataset_purpose=purpose_val,
            training_readiness=readiness_val,
            source_metadata=dict(model.source_metadata) if getattr(model, "source_metadata", None) is not None else None,
            status=status_val,
            archived_at=model.archived_at,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    def save(self, dataset: Dataset) -> Dataset:
        model = self.session.get(DatasetModel, str(dataset.dataset_id))
        cls_str = (
            dataset.data_classification.value
            if hasattr(dataset.data_classification, "value")
            else str(dataset.data_classification) if dataset.data_classification else None
        )
        purpose_str = (
            dataset.dataset_purpose.value
            if hasattr(dataset.dataset_purpose, "value")
            else str(dataset.dataset_purpose) if dataset.dataset_purpose else DatasetPurpose.TRAINING.value
        )
        readiness_str = (
            dataset.training_readiness.value
            if hasattr(dataset.training_readiness, "value")
            else str(dataset.training_readiness) if dataset.training_readiness else TrainingReadiness.READY.value
        )
        src_meta = self._sanitize_json(dataset.source_metadata) if dataset.source_metadata is not None else None
        status_str = (
            dataset.status.value
            if hasattr(dataset.status, "value")
            else str(dataset.status) if dataset.status else DatasetStatus.ACTIVE.value
        )

        if model is None:
            model = DatasetModel(
                dataset_id=str(dataset.dataset_id),
                project_id=str(dataset.project_id),
                user_id=str(dataset.user_id),
                dataset_name=dataset.dataset_name,
                display_name=dataset.display_name,
                description=dataset.description,
                contains_pii=dataset.contains_pii,
                data_classification=cls_str,
                dataset_purpose=purpose_str,
                training_readiness=readiness_str,
                source_metadata=src_meta,
                status=status_str,
                archived_at=dataset.archived_at,
                created_at=dataset.created_at or datetime.now(timezone.utc),
                updated_at=dataset.updated_at or datetime.now(timezone.utc),
            )
            self.session.add(model)
        else:
            model.dataset_name = dataset.dataset_name
            model.display_name = dataset.display_name
            model.description = dataset.description
            model.contains_pii = dataset.contains_pii
            model.data_classification = cls_str
            model.dataset_purpose = purpose_str
            model.training_readiness = readiness_str
            model.source_metadata = src_meta
            model.status = status_str
            model.archived_at = dataset.archived_at
            model.updated_at = datetime.now(timezone.utc)

        self.session.flush()
        return self._to_entity(model)

    def get_by_id(self, dataset_id: UUID) -> Optional[Dataset]:
        model = self.session.get(DatasetModel, str(dataset_id))
        return self._to_entity(model) if model else None

    def get_by_name(self, project_id: UUID, dataset_name: str) -> Optional[Dataset]:
        stmt = select(DatasetModel).where(
            DatasetModel.project_id == str(project_id),
            DatasetModel.dataset_name == dataset_name,
        )
        model = self.session.execute(stmt).scalar_one_or_none()
        return self._to_entity(model) if model else None

    def list_by_project(
        self,
        project_id: UUID,
        include_archived: bool = False,
    ) -> List[Dataset]:
        stmt = select(DatasetModel).where(DatasetModel.project_id == str(project_id))
        if not include_archived:
            stmt = stmt.where(DatasetModel.status != DatasetStatus.ARCHIVED.value)
        stmt = stmt.order_by(DatasetModel.created_at.desc())
        models = self.session.execute(stmt).scalars().all()
        return [self._to_entity(m) for m in models]

    def list_all(
        self,
        project_id: Optional[UUID] = None,
        search: Optional[str] = None,
        include_archived: bool = False,
        status: Optional[Union[DatasetStatus, str]] = None,
        purpose: Optional[Union[DatasetPurpose, str]] = None,
        readiness: Optional[Union[TrainingReadiness, str]] = None,
    ) -> List[Dataset]:
        stmt = select(DatasetModel)
        if project_id:
            stmt = stmt.where(DatasetModel.project_id == str(project_id))
        if status is not None:
            status_str = status.value if hasattr(status, "value") else str(status)
            stmt = stmt.where(DatasetModel.status == status_str)
        elif not include_archived:
            stmt = stmt.where(DatasetModel.status != DatasetStatus.ARCHIVED.value)
        if purpose is not None:
            purpose_str = purpose.value if hasattr(purpose, "value") else str(purpose)
            stmt = stmt.where(DatasetModel.dataset_purpose == purpose_str)
        if readiness is not None:
            readiness_str = readiness.value if hasattr(readiness, "value") else str(readiness)
            stmt = stmt.where(DatasetModel.training_readiness == readiness_str)
        if search:
            search_pattern = f"%{search}%"
            stmt = stmt.where(
                or_(
                    DatasetModel.dataset_name.ilike(search_pattern),
                    DatasetModel.display_name.ilike(search_pattern),
                    DatasetModel.description.ilike(search_pattern),
                )
            )
        stmt = stmt.order_by(DatasetModel.created_at.desc())
        models = self.session.execute(stmt).scalars().all()
        return [self._to_entity(m) for m in models]

    def delete(self, dataset_id: UUID) -> bool:
        model = self.session.get(DatasetModel, str(dataset_id))
        if model:
            self.session.delete(model)
            self.session.flush()
            return True
        return False


class SqliteDatasetArtifactRepository(IDatasetArtifactRepository):
    """SQLite implementation of IDatasetArtifactRepository using SQLAlchemy."""

    def __init__(self, session: Session) -> None:
        self.session = session

    @staticmethod
    def _sanitize_json(obj: Any) -> Any:
        import math
        if isinstance(obj, float):
            if math.isnan(obj):
                return None
            if math.isinf(obj):
                return 1.0 if obj > 0 else 0.0
            return obj
        if isinstance(obj, dict):
            return {k: SqliteTrainingRunRepository._sanitize_json(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [SqliteTrainingRunRepository._sanitize_json(v) for v in obj]
        return obj

    def _to_entity(self, model: DatasetArtifactModel) -> DatasetArtifact:
        stage = (
            PipelineStage(model.pipeline_stage)
            if model.pipeline_stage in PipelineStage._value2member_map_
            else model.pipeline_stage
        )
        status = (
            ValidationStatus(model.validation_status)
            if model.validation_status in ValidationStatus._value2member_map_
            else model.validation_status
        )

        return DatasetArtifact(
            artifact_id=UUID(model.artifact_id),
            dataset_id=UUID(model.dataset_id),
            parent_artifact_id=UUID(model.parent_artifact_id) if model.parent_artifact_id else None,
            pipeline_stage=stage,
            change_type=model.change_type,
            storage_path=model.storage_path,
            output_paths=model.output_paths or {},
            checksum_sha256=model.checksum_sha256,
            schema_snapshot=model.schema_snapshot,
            row_count=model.row_count,
            column_count=model.column_count,
            validation_status=status,
            validation_report=model.validation_report,
            created_by=model.created_by,
            created_at=model.created_at,
        )

    def save(self, artifact: DatasetArtifact) -> DatasetArtifact:
        model = self.session.get(DatasetArtifactModel, str(artifact.artifact_id))
        stage_str = (
            artifact.pipeline_stage.value
            if hasattr(artifact.pipeline_stage, "value")
            else str(artifact.pipeline_stage)
        )
        status_str = (
            artifact.validation_status.value
            if hasattr(artifact.validation_status, "value")
            else str(artifact.validation_status) if artifact.validation_status else "PENDING"
        )

        if model is None:
            model = DatasetArtifactModel(
                artifact_id=str(artifact.artifact_id),
                dataset_id=str(artifact.dataset_id),
                parent_artifact_id=str(artifact.parent_artifact_id) if artifact.parent_artifact_id else None,
                pipeline_stage=stage_str,
                change_type=artifact.change_type,
                storage_path=artifact.storage_path,
                output_paths=artifact.output_paths or {},
                checksum_sha256=artifact.checksum_sha256,
                schema_snapshot=artifact.schema_snapshot,
                row_count=artifact.row_count,
                column_count=artifact.column_count,
                validation_status=status_str,
                validation_report=artifact.validation_report,
                created_by=artifact.created_by or "system",
                created_at=artifact.created_at or datetime.now(timezone.utc),
            )
            self.session.add(model)
        else:
            model.pipeline_stage = stage_str
            model.change_type = artifact.change_type
            model.storage_path = artifact.storage_path
            model.output_paths = artifact.output_paths or {}
            model.checksum_sha256 = artifact.checksum_sha256
            model.schema_snapshot = artifact.schema_snapshot
            model.row_count = artifact.row_count
            model.column_count = artifact.column_count
            model.validation_status = status_str
            model.validation_report = artifact.validation_report

        self.session.flush()
        return self._to_entity(model)

    def get_by_id(self, artifact_id: UUID) -> Optional[DatasetArtifact]:
        model = self.session.get(DatasetArtifactModel, str(artifact_id))
        return self._to_entity(model) if model else None

    def list_by_dataset(self, dataset_id: UUID) -> List[DatasetArtifact]:
        stmt = select(DatasetArtifactModel).where(
            DatasetArtifactModel.dataset_id == str(dataset_id)
        ).order_by(DatasetArtifactModel.created_at.asc())
        models = self.session.execute(stmt).scalars().all()
        return [self._to_entity(m) for m in models]

    def get_latest_artifact(self, dataset_id: UUID) -> Optional[DatasetArtifact]:
        stmt = select(DatasetArtifactModel).where(
            DatasetArtifactModel.dataset_id == str(dataset_id)
        ).order_by(DatasetArtifactModel.created_at.desc()).limit(1)
        model = self.session.execute(stmt).scalar_one_or_none()
        return self._to_entity(model) if model else None
