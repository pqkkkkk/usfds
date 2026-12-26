"""SQLAlchemy repositories for the `model` domain (moved from database/repositories.py, 26-11-14)."""
from datetime import datetime, timezone
from typing import Any, List, Optional, Union
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from usfds_core.domain.entities.enums import (
    DatasetRole,
    ExecutionType,
    ModelStatus,
    ModelVersionStatus,
    RiskLevel,
    TrainingRunStatus,
)
from usfds_core.domain.entities.model import Model, ModelVersion, RunDataset, TrainingRun
from usfds_core.repositories.base_model_repo import IModelRepository
from usfds_core.repositories.base_model_version_repo import (
    DuplicateModelVersionError,
    DuplicateRunModelVersionError,
    IModelVersionRepository,
    parse_version_sort_key,
)
from usfds_core.repositories.base_training_run_repo import ITrainingRunRepository
from usfds_infra.database.models import MLModel, ModelVersionModel, RunDatasetModel, TrainingRunModel


class SqliteModelRepository(IModelRepository):
    """SQLite implementation of IModelRepository using SQLAlchemy."""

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

    def _to_entity(self, record: MLModel) -> Model:
        exec_type: Union[ExecutionType, str] = ExecutionType.BUILTIN
        if record.execution_type:
            try:
                exec_type = ExecutionType(record.execution_type)
            except ValueError:
                exec_type = record.execution_type

        risk_val: Optional[Union[RiskLevel, str]] = None
        if record.risk_level:
            try:
                risk_val = RiskLevel(record.risk_level)
            except ValueError:
                risk_val = record.risk_level

        status_val: Union[ModelStatus, str] = ModelStatus.ACTIVE
        if record.status:
            try:
                status_val = ModelStatus(record.status)
            except ValueError:
                status_val = record.status

        return Model(
            model_id=UUID(record.model_id),
            project_id=UUID(record.project_id) if record.project_id else None,
            user_id=UUID(record.user_id) if record.user_id else None,
            model_name=record.model_name,
            display_name=record.display_name,
            description=record.description,
            execution_type=exec_type,
            entrypoint_uri=record.entrypoint_uri,
            hyperparameter_schema=record.hyperparameter_schema,
            default_hyperparameters=record.default_hyperparameters,
            risk_level=risk_val,
            github_repo=record.github_repo,
            status=status_val,
            archived_at=record.archived_at,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    def save(self, model: Model) -> Model:
        record = self.session.get(MLModel, str(model.model_id))
        exec_type_str = (
            model.execution_type.value
            if hasattr(model.execution_type, "value")
            else str(model.execution_type)
        )
        risk_str = (
            model.risk_level.value
            if hasattr(model.risk_level, "value")
            else str(model.risk_level) if model.risk_level else None
        )
        status_str = (
            model.status.value
            if hasattr(model.status, "value")
            else str(model.status) if model.status else ModelStatus.ACTIVE.value
        )

        if record is None:
            record = MLModel(
                model_id=str(model.model_id),
                project_id=str(model.project_id) if model.project_id else None,
                user_id=str(model.user_id) if model.user_id else None,
                model_name=model.model_name,
                display_name=model.display_name,
                description=model.description,
                execution_type=exec_type_str,
                entrypoint_uri=model.entrypoint_uri,
                hyperparameter_schema=model.hyperparameter_schema,
                default_hyperparameters=model.default_hyperparameters,
                risk_level=risk_str,
                github_repo=model.github_repo,
                status=status_str,
                archived_at=model.archived_at,
                created_at=model.created_at or datetime.now(timezone.utc),
                updated_at=model.updated_at or datetime.now(timezone.utc),
            )
            self.session.add(record)
        else:
            record.project_id = str(model.project_id) if model.project_id else None
            record.user_id = str(model.user_id) if model.user_id else None
            record.model_name = model.model_name
            record.display_name = model.display_name
            record.description = model.description
            record.execution_type = exec_type_str
            record.entrypoint_uri = model.entrypoint_uri
            record.hyperparameter_schema = model.hyperparameter_schema
            record.default_hyperparameters = model.default_hyperparameters
            record.risk_level = risk_str
            record.github_repo = model.github_repo
            record.status = status_str
            record.archived_at = model.archived_at
            record.updated_at = datetime.now(timezone.utc)

        self.session.flush()
        return self._to_entity(record)

    def get_by_id(self, model_id: UUID) -> Optional[Model]:
        record = self.session.get(MLModel, str(model_id))
        return self._to_entity(record) if record else None

    def list_models(
        self,
        include_archived: bool = False,
        status: Optional[Union[ModelStatus, str]] = None,
    ) -> List[Model]:
        stmt = select(MLModel)
        if status is not None:
            status_str = status.value if hasattr(status, "value") else str(status)
            stmt = stmt.where(MLModel.status == status_str)
        elif not include_archived:
            stmt = stmt.where(MLModel.status != ModelStatus.ARCHIVED.value)
        stmt = stmt.order_by(MLModel.created_at.desc())
        records = self.session.execute(stmt).scalars().all()
        return [self._to_entity(r) for r in records]


class SqliteModelVersionRepository(IModelVersionRepository):
    """SQLite implementation of IModelVersionRepository using SQLAlchemy."""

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

    def _to_entity(self, record: ModelVersionModel) -> ModelVersion:
        status_val: Union[ModelVersionStatus, str] = ModelVersionStatus.DRAFT
        if record.status:
            try:
                status_val = ModelVersionStatus(record.status)
            except ValueError:
                status_val = record.status

        archived_from_val: Optional[Union[ModelVersionStatus, str]] = None
        if record.archived_from_status:
            try:
                archived_from_val = ModelVersionStatus(record.archived_from_status)
            except ValueError:
                archived_from_val = record.archived_from_status

        return ModelVersion(
            version_id=UUID(record.version_id),
            model_id=UUID(record.model_id),
            project_id=UUID(record.project_id) if record.project_id else None,
            user_id=UUID(record.user_id),
            run_id=UUID(record.run_id) if record.run_id else None,
            semver=record.semver,
            artifact_uri=record.artifact_uri,
            description=record.description,
            artifact_size_mb=record.artifact_size_mb,
            checksum_sha256=record.checksum_sha256,
            framework=record.framework,
            decision_threshold=record.decision_threshold,
            status=status_val,
            archived_at=record.archived_at,
            archived_from_status=archived_from_val,
            registered_by=record.registered_by,
            registered_at=record.registered_at,
        )

    def save(self, version: ModelVersion) -> ModelVersion:
        record = self.session.get(ModelVersionModel, str(version.version_id))
        status_str = (
            version.status.value
            if hasattr(version.status, "value")
            else str(version.status)
        )
        archived_from_str = (
            version.archived_from_status.value
            if hasattr(version.archived_from_status, "value")
            else str(version.archived_from_status)
            if version.archived_from_status is not None
            else None
        )

        try:
            with self.session.begin_nested():
                if record is None:
                    record = ModelVersionModel(
                        version_id=str(version.version_id),
                        model_id=str(version.model_id),
                        project_id=str(version.project_id) if version.project_id else None,
                        user_id=str(version.user_id),
                        run_id=str(version.run_id) if version.run_id else None,
                        semver=version.semver,
                        artifact_uri=version.artifact_uri,
                        description=version.description,
                        artifact_size_mb=version.artifact_size_mb,
                        checksum_sha256=version.checksum_sha256,
                        framework=version.framework,
                        decision_threshold=version.decision_threshold,
                        status=status_str,
                        archived_at=version.archived_at,
                        archived_from_status=archived_from_str,
                        registered_by=version.registered_by,
                        registered_at=version.registered_at or datetime.now(timezone.utc),
                    )
                    self.session.add(record)
                else:
                    record.semver = version.semver
                    record.artifact_uri = version.artifact_uri
                    record.description = version.description
                    record.artifact_size_mb = version.artifact_size_mb
                    record.checksum_sha256 = version.checksum_sha256
                    record.framework = version.framework
                    record.decision_threshold = version.decision_threshold
                    record.status = status_str
                    record.archived_at = version.archived_at
                    record.archived_from_status = archived_from_str
                self.session.flush()
        except IntegrityError as exc:
            err_msg = str(exc.orig or exc)
            if "uq_model_versions_run_id" in err_msg or "model_versions.run_id" in err_msg:
                raise DuplicateRunModelVersionError(
                    f"ModelVersion already exists for training run {version.run_id}."
                ) from exc
            if (
                "uq_model_versions_project_model_semver" in err_msg
                or "uq_model_versions_null_project_model_semver" in err_msg
                or "model_versions.project_id, model_versions.model_id, model_versions.semver" in err_msg
                or "model_versions.model_id, model_versions.semver" in err_msg
            ):
                raise DuplicateModelVersionError(
                    f"ModelVersion '{version.semver}' already exists for model {version.model_id} "
                    f"in project {version.project_id}."
                ) from exc
            raise

        return self._to_entity(record)

    def get_by_id(self, version_id: UUID) -> Optional[ModelVersion]:
        record = self.session.get(ModelVersionModel, str(version_id))
        return self._to_entity(record) if record else None

    def get_by_run_id(self, run_id: UUID) -> Optional[ModelVersion]:
        stmt = (
            select(ModelVersionModel)
            .where(ModelVersionModel.run_id == str(run_id))
            .execution_options(populate_existing=True)
        )
        record = self.session.execute(stmt).scalar_one_or_none()
        return self._to_entity(record) if record else None

    def get_latest_version(
        self,
        model_id: UUID,
        project_id: Optional[UUID] = None,
        *,
        scope_to_project: bool = False,
    ) -> Optional[ModelVersion]:
        versions = self.list_by_model(
            model_id,
            project_id=project_id,
            scope_to_project=scope_to_project,
            include_archived=True,
        )
        if not versions:
            return None
        return versions[0]

    def list_by_model(
        self,
        model_id: UUID,
        project_id: Optional[UUID] = None,
        *,
        scope_to_project: bool = False,
        include_archived: bool = False,
        status: Optional[Union[ModelVersionStatus, str]] = None,
    ) -> List[ModelVersion]:
        stmt = select(ModelVersionModel).where(ModelVersionModel.model_id == str(model_id))
        if project_id is not None:
            stmt = stmt.where(ModelVersionModel.project_id == str(project_id))
        elif scope_to_project:
            stmt = stmt.where(ModelVersionModel.project_id.is_(None))
        if status is not None:
            status_str = status.value if hasattr(status, "value") else str(status)
            stmt = stmt.where(ModelVersionModel.status == status_str)
        elif not include_archived:
            stmt = stmt.where(ModelVersionModel.status != ModelVersionStatus.ARCHIVED.value)
        stmt = stmt.order_by(ModelVersionModel.registered_at.desc())
        records = self.session.execute(stmt).scalars().all()
        entities = [self._to_entity(r) for r in records]
        return sorted(
            entities,
            key=lambda v: (parse_version_sort_key(v.semver), v.registered_at),
            reverse=True,
        )


class SqliteTrainingRunRepository(ITrainingRunRepository):
    """SQLite implementation of ITrainingRunRepository using SQLAlchemy."""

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

    def _to_entity(self, record: TrainingRunModel) -> TrainingRun:
        status_val: Union[TrainingRunStatus, str] = TrainingRunStatus.PENDING
        if record.status:
            try:
                status_val = TrainingRunStatus(record.status)
            except ValueError:
                status_val = record.status

        return TrainingRun(
            run_id=UUID(record.run_id),
            project_id=UUID(record.project_id) if record.project_id else None,
            user_id=UUID(record.user_id),
            model_id=UUID(record.model_id) if record.model_id else None,
            version_id=UUID(record.version_id) if record.version_id else None,
            run_name=record.run_name,
            status=status_val,
            accuracy=record.accuracy,
            precision_score=record.precision_score,
            recall_score=record.recall_score,
            f1_score=record.f1_score,
            loss=record.loss,
            default_threshold=record.default_threshold,
            recommended_threshold=record.recommended_threshold,
            hyperparameters=record.hyperparameters,
            preprocessing_config=record.preprocessing_config,
            selected_features=record.selected_features,
            custom_metrics=record.custom_metrics,
            compute_target=record.compute_target,
            external_job_id=record.external_job_id,
            compute_metadata=record.compute_metadata,
            error_message=record.error_message,
            created_by=record.created_by,
            started_at=record.started_at,
            completed_at=record.completed_at,
            duration_seconds=record.duration_seconds,
            logs_path=record.logs_path,
            metrics_path=record.metrics_path,
            eval_predictions_path=record.eval_predictions_path,
            created_at=record.created_at,
        )

    def save(self, run: TrainingRun) -> TrainingRun:
        record = self.session.get(TrainingRunModel, str(run.run_id))
        status_str = (
            run.status.value
            if hasattr(run.status, "value")
            else str(run.status)
        )

        clean_hyperparameters = self._sanitize_json(run.hyperparameters)
        clean_preprocessing_config = self._sanitize_json(run.preprocessing_config)
        clean_selected_features = self._sanitize_json(run.selected_features)
        clean_custom_metrics = self._sanitize_json(run.custom_metrics)
        clean_compute_metadata = self._sanitize_json(run.compute_metadata)

        if record is None:
            record = TrainingRunModel(
                run_id=str(run.run_id),
                project_id=str(run.project_id) if run.project_id else None,
                user_id=str(run.user_id),
                model_id=str(run.model_id) if run.model_id else None,
                version_id=str(run.version_id) if run.version_id else None,
                run_name=run.run_name,
                status=status_str,
                accuracy=run.accuracy,
                precision_score=run.precision_score,
                recall_score=run.recall_score,
                f1_score=run.f1_score,
                loss=run.loss,
                default_threshold=run.default_threshold,
                recommended_threshold=run.recommended_threshold,
                hyperparameters=clean_hyperparameters,
                preprocessing_config=clean_preprocessing_config,
                selected_features=clean_selected_features,
                custom_metrics=clean_custom_metrics,
                compute_target=run.compute_target,
                external_job_id=run.external_job_id,
                compute_metadata=clean_compute_metadata,
                error_message=run.error_message,
                created_by=run.created_by,
                started_at=run.started_at,
                completed_at=run.completed_at,
                duration_seconds=run.duration_seconds,
                logs_path=run.logs_path,
                metrics_path=run.metrics_path,
                eval_predictions_path=run.eval_predictions_path,
                created_at=run.created_at or datetime.now(timezone.utc),
            )
            self.session.add(record)
        else:
            record.version_id = str(run.version_id) if run.version_id else None
            record.status = status_str
            record.accuracy = run.accuracy
            record.precision_score = run.precision_score
            record.recall_score = run.recall_score
            record.f1_score = run.f1_score
            record.loss = run.loss
            record.default_threshold = run.default_threshold
            record.recommended_threshold = run.recommended_threshold
            record.hyperparameters = clean_hyperparameters
            record.preprocessing_config = clean_preprocessing_config
            record.selected_features = clean_selected_features
            record.custom_metrics = clean_custom_metrics
            record.compute_target = run.compute_target
            record.external_job_id = run.external_job_id
            record.compute_metadata = clean_compute_metadata
            record.error_message = run.error_message
            record.started_at = run.started_at
            record.completed_at = run.completed_at
            record.duration_seconds = run.duration_seconds
            record.logs_path = run.logs_path
            record.metrics_path = run.metrics_path
            record.eval_predictions_path = run.eval_predictions_path

        try:
            self.session.flush()
        except Exception:
            self.session.rollback()
            raise
        return self._to_entity(record)

    def get_by_id(self, run_id: UUID) -> Optional[TrainingRun]:
        record = self.session.get(TrainingRunModel, str(run_id))
        return self._to_entity(record) if record else None

    def get_by_id_for_update(self, run_id: UUID) -> Optional[TrainingRun]:
        stmt = (
            select(TrainingRunModel)
            .where(TrainingRunModel.run_id == str(run_id))
            .execution_options(populate_existing=True)
        )
        if self.session.bind is not None and self.session.bind.dialect.name != "sqlite":
            stmt = stmt.with_for_update()
        record = self.session.execute(stmt).scalar_one_or_none()
        return self._to_entity(record) if record else None

    def link_dataset(
        self,
        run_id: UUID,
        dataset_artifact_id: UUID,
        dataset_role: Union[DatasetRole, str] = DatasetRole.TRAIN,
        sample_count: Optional[int] = None,
        usage_percentage: Optional[float] = None,
    ) -> RunDataset:
        role_str = (
            dataset_role.value
            if hasattr(dataset_role, "value")
            else str(dataset_role)
        )
        record = RunDatasetModel(
            run_id=str(run_id),
            dataset_artifact_id=str(dataset_artifact_id),
            dataset_role=role_str,
            sample_count=sample_count,
            usage_percentage=usage_percentage,
        )
        self.session.add(record)
        self.session.flush()
        return RunDataset(
            run_id=run_id,
            dataset_artifact_id=dataset_artifact_id,
            dataset_role=dataset_role,
            sample_count=sample_count,
            usage_percentage=usage_percentage,
        )

    def get_linked_datasets(self, run_id: UUID) -> List[RunDataset]:
        stmt = select(RunDatasetModel).where(RunDatasetModel.run_id == str(run_id))
        records = self.session.execute(stmt).scalars().all()
        result: List[RunDataset] = []
        for r in records:
            role_val: Union[DatasetRole, str] = DatasetRole.TRAIN
            try:
                role_val = DatasetRole(r.dataset_role)
            except ValueError:
                role_val = r.dataset_role
            result.append(
                RunDataset(
                    run_id=UUID(r.run_id),
                    dataset_artifact_id=UUID(r.dataset_artifact_id),
                    dataset_role=role_val,
                    sample_count=r.sample_count,
                    usage_percentage=r.usage_percentage,
                )
            )
        return result

    def list_by_model(self, model_id: UUID) -> List[TrainingRun]:
        stmt = (
            select(TrainingRunModel)
            .where(TrainingRunModel.model_id == str(model_id))
            .order_by(TrainingRunModel.created_at.desc())
        )
        records = self.session.execute(stmt).scalars().all()
        return [self._to_entity(r) for r in records]

    def list_active_by_artifact_ids(self, artifact_ids: List[UUID]) -> List[TrainingRun]:
        if not artifact_ids:
            return []
        str_ids = [str(aid) for aid in artifact_ids]
        subq = select(RunDatasetModel.run_id).where(RunDatasetModel.dataset_artifact_id.in_(str_ids))
        stmt = (
            select(TrainingRunModel)
            .where(
                TrainingRunModel.run_id.in_(subq),
                TrainingRunModel.status.in_([
                    TrainingRunStatus.PENDING.value,
                    TrainingRunStatus.RUNNING.value,
                ]),
            )
            .order_by(TrainingRunModel.created_at.desc())
        )
        records = self.session.execute(stmt).scalars().all()
        return [self._to_entity(r) for r in records]

    def list_active_by_project(self, project_id: UUID) -> List[TrainingRun]:
        stmt = (
            select(TrainingRunModel)
            .where(
                TrainingRunModel.project_id == str(project_id),
                TrainingRunModel.status.in_([
                    TrainingRunStatus.PENDING.value,
                    TrainingRunStatus.RUNNING.value,
                ]),
            )
            .order_by(TrainingRunModel.created_at.desc())
        )
        records = self.session.execute(stmt).scalars().all()
        return [self._to_entity(r) for r in records]

    def list_active_remote_runs(self) -> List[TrainingRun]:
        stmt = (
            select(TrainingRunModel)
            .where(
                TrainingRunModel.status == TrainingRunStatus.RUNNING.value,
                TrainingRunModel.external_job_id.is_not(None),
            )
            .order_by(TrainingRunModel.created_at.asc())
        )
        records = self.session.execute(stmt).scalars().all()
        return [self._to_entity(r) for r in records]

    def list_pending_remote_runs(self) -> List[TrainingRun]:
        stmt = (
            select(TrainingRunModel)
            .where(
                TrainingRunModel.status == TrainingRunStatus.PENDING.value,
                TrainingRunModel.external_job_id.is_(None),
            )
            .order_by(TrainingRunModel.created_at.asc())
        )
        records = self.session.execute(stmt).scalars().all()
        result: List[TrainingRun] = []
        for r in records:
            target = (r.compute_target or "").strip().lower()
            meta = r.compute_metadata if isinstance(r.compute_metadata, dict) else {}
            if target not in ("", "local", "worker") and meta.get("provider"):
                result.append(self._to_entity(r))
        return result
