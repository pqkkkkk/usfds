from dataclasses import dataclass
from datetime import datetime, timezone
import io
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
from uuid import UUID, uuid4
import pandas as pd

from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import (
    DataClassification,
    DatasetPurpose,
    DatasetStatus,
    FeatureSetStatus,
    FeatureStatus,
    PipelineStage,
    ProjectStatus,
    TrainingReadiness,
    ValidationStatus,
)
from usfds_core.domain.entities.feature import DatasetArtifactFeatureLink, Feature
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.compute_payloads import (
    DataIngestionResult,
    FeatureEngineeringPayload,
    FeatureEngineeringResult,
    SchemaMappingPayload,
    SchemaMappingResult,
)
from usfds_core.domain.schemas.preprocessing_config import (
    DataMappingConfig,
    FeatureEngineeringConfig,
)
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_dataset_repo import IDatasetRepository
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.base_feature_repo import IFeatureRepository, IFeatureSetRepository
from usfds_core.repositories.base_feedback_repo import ILabelFeedbackJobRepository
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.repositories.base_system_metadata_repo import ISystemColumnMetadataRepository
from usfds_core.repositories.base_training_run_repo import ITrainingRunRepository
from usfds_core.services.data_management.export import DatasetExportService
from usfds_core.services.data_management.ingestion import (
    DatasetIngestionService,
    PreparedDatasetImport,
)
from usfds_core.services.data_management.lineage import DataLineageService, LineageGraph
from usfds_core.services.data_management.mapping import DataMappingService
from usfds_core.services.data_management.profiling import DataProfilingService
from usfds_core.services.data_management.validation import DataQualityValidationService
from usfds_core.services.preprocessing.executor import FeatureEngineeringExecutor
from usfds_core.services.preprocessing.feature_engineering_service import (
    FeatureEngineeringExecutionService,
)
from usfds_core.services.project_management.project_service import ProjectManagementService
from usfds_core.storage.base_storage import IFileStorage


@dataclass
class PreparedFeatureEngineeringPlan:
    """Phase 1 plan produced inside a short OLTP session for FeatureEngineeringExecutor."""

    dataset_id: UUID
    payload: FeatureEngineeringPayload
    resolved_set_ids: List[UUID]


class DatasetInUseError(ResourceConflictError):
    """Raised when attempting to archive a dataset currently referenced by active runs or jobs."""


class DataManagementService:
    """Unified Application Service / Facade orchestrating all Data Management use cases.

    Provides an entry-point for the desktop application, encapsulating repository access,
    file storage operations, profiling, schema mapping, validation, lineage, and export.
    """

    def __init__(
        self,
        dataset_repo: IDatasetRepository,
        artifact_repo: IDatasetArtifactRepository,
        file_storage: IFileStorage,
        project_repo: Optional[IProjectRepository] = None,
        project_service: Optional[ProjectManagementService] = None,
        training_run_repo: Optional[ITrainingRunRepository] = None,
        detection_job_repo: Optional[IDetectionJobRepository] = None,
        metadata_repo: Optional[ISystemColumnMetadataRepository] = None,
        ingestion_service: Optional[DatasetIngestionService] = None,
        profiling_service: Optional[DataProfilingService] = None,
        mapping_service: Optional[DataMappingService] = None,
        validation_service: Optional[DataQualityValidationService] = None,
        lineage_service: Optional[DataLineageService] = None,
        export_service: Optional[DatasetExportService] = None,
        fe_service: Optional[FeatureEngineeringExecutionService] = None,
        feature_repo: Optional[IFeatureRepository] = None,
        feature_set_repo: Optional[IFeatureSetRepository] = None,
        feedback_job_repo: Optional[ILabelFeedbackJobRepository] = None,
    ) -> None:
        self.dataset_repo = dataset_repo
        self.artifact_repo = artifact_repo
        self.file_storage = file_storage
        self.project_repo = project_repo
        self.project_service = project_service
        self.training_run_repo = training_run_repo
        self.detection_job_repo = detection_job_repo
        self.metadata_repo = metadata_repo
        self.feature_repo = feature_repo
        self.feature_set_repo = feature_set_repo
        self.feedback_job_repo = feedback_job_repo

        self.profiling_service = profiling_service or DataProfilingService()
        self.validation_service = validation_service or DataQualityValidationService()
        self.ingestion_service = ingestion_service or DatasetIngestionService(
            file_storage=file_storage,
            artifact_repo=artifact_repo,
            dataset_repo=dataset_repo,
            project_repo=project_repo,
            profiling_service=self.profiling_service,
        )
        self.mapping_service = mapping_service or DataMappingService(
            file_storage=file_storage,
            artifact_repo=artifact_repo,
            validation_service=self.validation_service,
            metadata_repo=metadata_repo,
        )
        self.lineage_service = lineage_service or DataLineageService(
            artifact_repo=artifact_repo
        )
        self.export_service = export_service or DatasetExportService(
            file_storage=file_storage
        )
        self.fe_service = fe_service or FeatureEngineeringExecutionService(
            file_storage=file_storage
        )


    def _require_writable_project(self, project_id: UUID) -> None:
        if self.project_repo is None:
            return
        project = self.project_repo.get_by_id(project_id)
        if project is None:
            return
        proj_status = project.status.value if hasattr(project.status, "value") else str(project.status)
        if proj_status == ProjectStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể thực hiện thao tác ghi."
            )

    def _require_active_dataset(self, dataset: Dataset) -> None:
        ds_status = dataset.status.value if hasattr(dataset.status, "value") else str(dataset.status)
        if ds_status == DatasetStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Tập dữ liệu '{dataset.dataset_name}' đang ở trạng thái ARCHIVED, không thể chạy biến đổi mới."
            )

    def _require_training_ready(self, dataset: Dataset) -> None:
        readiness = (
            dataset.training_readiness.value
            if hasattr(dataset.training_readiness, "value")
            else str(dataset.training_readiness or TrainingReadiness.READY.value)
        )
        if readiness != TrainingReadiness.READY.value:
            raise ResourceConflictError(
                f"Tập dữ liệu '{dataset.dataset_name}' đang ở trạng thái '{readiness}', "
                "chưa sẵn sàng cho kỹ thuật đặc trưng hoặc huấn luyện."
            )

    def list_datasets(
        self,
        project_id: Optional[UUID] = None,
        search: Optional[str] = None,
        include_archived: bool = False,
        status: Optional[Union[DatasetStatus, str]] = None,
        purpose: Optional[Union[DatasetPurpose, str]] = None,
        readiness: Optional[Union[TrainingReadiness, str]] = None,
    ) -> List[Tuple[Dataset, List[DatasetArtifact]]]:
        """Lists datasets with their associated artifacts."""
        datasets = self.dataset_repo.list_all(
            project_id=project_id,
            search=search,
            include_archived=include_archived,
            status=status,
            purpose=purpose,
            readiness=readiness,
        )
        results: List[Tuple[Dataset, List[DatasetArtifact]]] = []
        for ds in datasets:
            artifacts = self.artifact_repo.list_by_dataset(ds.dataset_id)
            results.append((ds, artifacts))
        return results

    def get_dataset(self, dataset_id: UUID) -> Tuple[Dataset, List[DatasetArtifact], LineageGraph]:
        """Retrieves a single dataset, all of its artifacts, and its lineage tree/DAG."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")
        artifacts = self.artifact_repo.list_by_dataset(dataset_id)
        lineage = self.lineage_service.get_lineage(dataset_id)
        return dataset, artifacts, lineage

    def get_artifact(self, dataset_id: UUID, artifact_id: UUID) -> DatasetArtifact:
        """Retrieves a single artifact by its ID, ensuring it belongs to the given dataset."""
        artifact = self.artifact_repo.get_by_id(artifact_id)
        if not artifact or artifact.dataset_id != dataset_id:
            raise ValueError(f"Artifact '{artifact_id}' không tồn tại trong dataset '{dataset_id}'.")
        return artifact

    def archive_dataset(self, dataset_id: UUID) -> Dataset:
        """Archives a dataset while preserving all DB lineage and storage artifacts (ISS-065)."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")

        self._require_writable_project(dataset.project_id)

        ds_status = dataset.status.value if hasattr(dataset.status, "value") else str(dataset.status)
        if ds_status == DatasetStatus.ARCHIVED.value:
            raise ResourceConflictError(f"Tập dữ liệu '{dataset.dataset_name}' đã ở trạng thái ARCHIVED.")

        if self.feedback_job_repo is not None:
            active_fb = self.feedback_job_repo.get_active_by_dataset(dataset_id)
            if active_fb is not None:
                raise DatasetInUseError(
                    f"Không thể lưu trữ dataset '{dataset_id}' vì đang có tiến trình đồng bộ phản hồi nhãn ở trạng thái {active_fb.status}."
                )

        artifacts = self.artifact_repo.list_by_dataset(dataset_id)
        artifact_ids = [a.artifact_id for a in artifacts]

        # Guard against archiving datasets currently in use by active workloads (ISS-003 / ISS-065)
        if artifact_ids:
            if self.training_run_repo is not None:
                active_runs = self.training_run_repo.list_active_by_artifact_ids(artifact_ids)
                if active_runs:
                    raise DatasetInUseError(
                        f"Không thể lưu trữ dataset '{dataset_id}' vì đang được sử dụng bởi "
                        f"{len(active_runs)} tiến trình huấn luyện (TrainingRun) ở trạng thái PENDING/RUNNING."
                    )
            if self.detection_job_repo is not None:
                active_jobs = self.detection_job_repo.list_active_by_target_artifact_ids(artifact_ids)
                if active_jobs:
                    raise DatasetInUseError(
                        f"Không thể lưu trữ dataset '{dataset_id}' vì đang được sử dụng bởi "
                        f"{len(active_jobs)} tác vụ phát hiện (DetectionJob) ở trạng thái PENDING/RUNNING."
                    )

        now = datetime.now(timezone.utc)
        dataset.status = DatasetStatus.ARCHIVED
        dataset.archived_at = now
        dataset.updated_at = now
        return self.dataset_repo.save(dataset)

    def unarchive_dataset(self, dataset_id: UUID) -> Dataset:
        """Restores an ARCHIVED dataset back to ACTIVE."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")

        self._require_writable_project(dataset.project_id)

        ds_status = dataset.status.value if hasattr(dataset.status, "value") else str(dataset.status)
        if ds_status != DatasetStatus.ARCHIVED.value:
            raise ResourceConflictError(f"Tập dữ liệu '{dataset.dataset_name}' không ở trạng thái ARCHIVED.")

        now = datetime.now(timezone.utc)
        dataset.status = DatasetStatus.ACTIVE
        dataset.archived_at = None
        dataset.updated_at = now
        return self.dataset_repo.save(dataset)


    def prepare_import_dataset(
        self,
        file_path: Union[str, Path],
        dataset_name: Optional[str] = None,
        display_name: Optional[str] = None,
        description: Optional[str] = None,
        project_id: Optional[UUID] = None,
        user_id: Optional[UUID] = None,
        contains_pii: bool = False,
        data_classification: Optional[DataClassification] = None,
        user_name: str = "system",
    ) -> PreparedDatasetImport:
        """Phase 1 of RAW dataset import (short OLTP validation & pre-planned IDs/paths)."""
        return self.ingestion_service.prepare_import(
            file_path=file_path,
            dataset_name=dataset_name,
            display_name=display_name,
            description=description,
            project_id=project_id,
            user_id=user_id,
            contains_pii=contains_pii,
            data_classification=data_classification,
            user_name=user_name,
        )

    def finalize_import_dataset(
        self,
        prepared: PreparedDatasetImport,
        result: DataIngestionResult,
        *,
        cleanup_staging: bool = True,
    ) -> Tuple[Dataset, DatasetArtifact]:
        """Phase 3 of RAW dataset import (lock-safe schema commit & Dataset/Artifact persistence)."""
        return self.ingestion_service.finalize_import(
            prepared=prepared,
            result=result,
            cleanup_staging=cleanup_staging,
        )

    def import_dataset(
        self,
        file_path: Union[str, Path],
        dataset_name: Optional[str] = None,
        display_name: Optional[str] = None,
        description: Optional[str] = None,
        project_id: Optional[UUID] = None,
        user_id: Optional[UUID] = None,
        contains_pii: bool = False,
        data_classification: Optional[DataClassification] = None,
        user_name: str = "system",
    ) -> Tuple[Dataset, DatasetArtifact]:
        """Imports a local raw dataset, creates the Dataset entity, calculates data profiling,

        and saves the RAW artifact.
        """
        return self.ingestion_service.import_dataset(
            file_path=file_path,
            dataset_name=dataset_name,
            display_name=display_name,
            description=description,
            project_id=project_id,
            user_id=user_id,
            contains_pii=contains_pii,
            data_classification=data_classification,
            user_name=user_name,
        )

    def prepare_map_schema(
        self,
        dataset_id: UUID,
        mapping_config: DataMappingConfig,
        user_name: str = "system",
    ) -> SchemaMappingPayload:
        """Phase 1 of schema mapping (short OLTP validation & pre-planned MAPPED artifact ID/path)."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")
        self._require_writable_project(dataset.project_id)
        self._require_active_dataset(dataset)
        ds_purpose = (
            dataset.dataset_purpose.value
            if hasattr(dataset.dataset_purpose, "value")
            else str(dataset.dataset_purpose or DatasetPurpose.TRAINING.value)
        )
        if ds_purpose == DatasetPurpose.INFERENCE.value:
            self._require_training_ready(dataset)

        artifacts = self.artifact_repo.list_by_dataset(dataset_id)
        raw_art = next((a for a in artifacts if a.pipeline_stage == PipelineStage.RAW), None)
        if not raw_art:
            raise ValueError(f"Không tìm thấy bản ghi RAW artifact cho dataset '{dataset_id}'. Vui lòng import trước.")

        return self.mapping_service.prepare_mapping(
            dataset_id=dataset_id,
            parent_artifact=raw_art,
            mapping_config=mapping_config,
            user_name=user_name,
        )

    def finalize_map_schema(self, result: SchemaMappingResult) -> DatasetArtifact:
        """Phase 3 of schema mapping (short OLTP persistence of MAPPED artifact)."""
        return self.mapping_service.finalize_mapping(result)

    def map_schema(
        self,
        dataset_id: UUID,
        mapping_config: DataMappingConfig,
        user_name: str = "system",
    ) -> DatasetArtifact:
        """Executes schema mapping from RAW to standard 5-core fields and automatically validates."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")
        self._require_writable_project(dataset.project_id)
        self._require_active_dataset(dataset)
        ds_purpose = (
            dataset.dataset_purpose.value
            if hasattr(dataset.dataset_purpose, "value")
            else str(dataset.dataset_purpose or DatasetPurpose.TRAINING.value)
        )
        if ds_purpose == DatasetPurpose.INFERENCE.value:
            self._require_training_ready(dataset)

        artifacts = self.artifact_repo.list_by_dataset(dataset_id)
        raw_art = next((a for a in artifacts if a.pipeline_stage == PipelineStage.RAW), None)
        if not raw_art:
            raise ValueError(f"Không tìm thấy bản ghi RAW artifact cho dataset '{dataset_id}'. Vui lòng import trước.")

        return self.mapping_service.map_dataset(
            dataset_id=dataset_id,
            parent_artifact=raw_art,
            mapping_config=mapping_config,
            user_name=user_name,
        )

    def prepare_feature_engineering(
        self,
        dataset_id: UUID,
        config: FeatureEngineeringConfig,
        user_name: str = "system",
    ) -> PreparedFeatureEngineeringPlan:
        """Phase 1 of feature engineering (validate dataset, resolve feature DAG, pre-plan artifact ID)."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")
        self._require_writable_project(dataset.project_id)
        self._require_active_dataset(dataset)
        self._require_training_ready(dataset)

        effective_config = config.model_copy(deep=True)
        requested_mapped_id = effective_config.mapped_artifact_id or effective_config.parent_artifact_id
        mapped_art: Optional[DatasetArtifact] = None
        if requested_mapped_id:
            try:
                target_uuid = UUID(str(requested_mapped_id))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"mapped_artifact_id không hợp lệ: '{requested_mapped_id}'.") from exc
            mapped_art = self.artifact_repo.get_by_id(target_uuid)
            if mapped_art is None or mapped_art.dataset_id != dataset_id:
                raise ValueError(
                    f"Artifact MAPPED '{target_uuid}' không tồn tại trong dataset '{dataset_id}'."
                )
            if mapped_art.pipeline_stage != PipelineStage.MAPPED:
                raise ValueError(
                    f"Artifact '{target_uuid}' không ở giai đoạn MAPPED (hiện tại: {mapped_art.pipeline_stage})."
                )
        else:
            artifacts = self.artifact_repo.list_by_dataset(dataset_id)
            mapped_candidates = [a for a in artifacts if a.pipeline_stage == PipelineStage.MAPPED]
            if mapped_candidates:
                def _artifact_recency_key(pair: Tuple[int, DatasetArtifact]) -> Tuple[datetime, int]:
                    idx, art = pair
                    ts = art.created_at
                    if ts is None:
                        norm_ts = datetime.min.replace(tzinfo=timezone.utc)
                    elif ts.tzinfo is None:
                        norm_ts = ts.replace(tzinfo=timezone.utc)
                    else:
                        norm_ts = ts.astimezone(timezone.utc)
                    return (norm_ts, idx)

                mapped_art = max(enumerate(mapped_candidates), key=_artifact_recency_key)[1]
        if not mapped_art:
            raise ValueError("Kỹ thuật đặc trưng yêu cầu dataset đã hoàn tất bước Ánh xạ (MAPPED).")

        resolved_set_ids: List[UUID] = []
        if not effective_config.feature_definitions and (
            effective_config.feature_set_ids or effective_config.feature_ids
        ):
            if self.feature_repo is None or self.feature_set_repo is None:
                raise RuntimeError("Thiếu FeatureRepository hoặc FeatureSetRepository để giải mã Kho đặc trưng.")
            from usfds_core.services.features.compiler import DAGResolver

            for raw_sid in (effective_config.feature_set_ids or []):
                sid = UUID(str(raw_sid))
                if sid not in resolved_set_ids:
                    resolved_set_ids.append(sid)

            origin_by_fid: Dict[UUID, Optional[UUID]] = {}
            selected_fids: List[UUID] = []
            if resolved_set_ids:
                for fs in self.feature_set_repo.list_by_ids(resolved_set_ids):
                    if fs.project_id is not None and fs.project_id != dataset.project_id:
                        raise ValueError(f"Gói đặc trưng '{fs.name}' không thuộc dự án hiện tại.")
                    fs_status = fs.status.value if hasattr(fs.status, "value") else str(fs.status)
                    if fs_status == FeatureSetStatus.ARCHIVED.value:
                        raise ResourceConflictError(
                            f"Gói đặc trưng '{fs.name}' đang ở trạng thái ARCHIVED, không thể sử dụng."
                        )
                    for fid in (fs.feature_ids or []):
                        if fid not in origin_by_fid:
                            origin_by_fid[fid] = fs.feature_set_id
                            selected_fids.append(fid)

            for raw_fid in (effective_config.feature_ids or []):
                fid = UUID(str(raw_fid))
                if fid not in origin_by_fid:
                    origin_by_fid[fid] = None
                    selected_fids.append(fid)

            if selected_fids:
                catalog = self.feature_repo.list_by_project(dataset.project_id, include_builtin=True)
                catalog_by_id = {f.feature_id: f for f in catalog}
                selected_feats: List[Feature] = []
                for fid in selected_fids:
                    feat = catalog_by_id.get(fid)
                    if feat is None:
                        existing_feat = self.feature_repo.get_by_id(fid)
                        if existing_feat is not None:
                            f_st = (
                                existing_feat.status.value
                                if hasattr(existing_feat.status, "value")
                                else str(existing_feat.status)
                            )
                            if f_st == FeatureStatus.ARCHIVED.value:
                                raise ResourceConflictError(
                                    f"Đặc trưng '{existing_feat.feature_key}' đang ở trạng thái ARCHIVED, không thể sử dụng."
                                )
                        raise ValueError(f"Đặc trưng '{fid}' không tồn tại trong phạm vi dự án.")
                    selected_feats.append(feat)

                full_feats = DAGResolver.collect_transitive_closure(selected_feats, catalog)
                def_dicts: List[Dict[str, Any]] = []
                for f in full_feats:
                    d = f.to_dict()
                    src_sid = origin_by_fid.get(f.feature_id)
                    if src_sid is not None:
                        d["source_feature_set_id"] = str(src_sid)
                    def_dicts.append(d)
                effective_config.feature_definitions = def_dicts

        parent_val_status = (
            mapped_art.validation_status.value
            if hasattr(mapped_art.validation_status, "value")
            else str(mapped_art.validation_status)
        )
        planned_artifact_id = uuid4()
        payload = FeatureEngineeringPayload(
            dataset_id=dataset_id,
            parent_artifact_id=mapped_art.artifact_id,
            artifact_id=planned_artifact_id,
            parent_storage_path=mapped_art.storage_path,
            parent_output_paths=dict(mapped_art.output_paths or {}),
            parent_validation_status=parent_val_status,
            parent_validation_report=dict(mapped_art.validation_report or {}),
            config=effective_config,
            user_name=user_name,
        )
        return PreparedFeatureEngineeringPlan(
            dataset_id=dataset_id,
            payload=payload,
            resolved_set_ids=resolved_set_ids,
        )

    def finalize_feature_engineering(
        self,
        plan: PreparedFeatureEngineeringPlan,
        result: FeatureEngineeringResult,
    ) -> DatasetArtifact:
        """Phase 3 of feature engineering (persist FEATURE_ENGINEERED artifact & feature lineage links)."""
        try:
            validation_status = ValidationStatus(result.validation_status)
        except ValueError:
            validation_status = ValidationStatus.PASSED

        fe_artifact = DatasetArtifact(
            artifact_id=result.artifact_id,
            dataset_id=result.dataset_id,
            parent_artifact_id=result.parent_artifact_id,
            pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
            change_type="FEATURE_ENGINEERING",
            storage_path=result.storage_path,
            output_paths=dict(result.output_paths),
            checksum_sha256=result.checksum_sha256,
            schema_snapshot=dict(result.schema_snapshot),
            row_count=result.row_count,
            column_count=result.column_count,
            validation_status=validation_status,
            validation_report=dict(result.validation_report),
            created_by=result.created_by,
        )
        self.artifact_repo.save(fe_artifact)

        if self.feature_set_repo is not None and plan.resolved_set_ids:
            self.feature_set_repo.record_artifact_feature_sets(fe_artifact.artifact_id, plan.resolved_set_ids)

        if self.feature_repo is not None and isinstance(fe_artifact.validation_report, dict):
            mat = fe_artifact.validation_report.get("materialized_features") or []
            links: List[DatasetArtifactFeatureLink] = []
            for item in mat:
                if not isinstance(item, dict) or not item.get("feature_key"):
                    continue
                links.append(
                    DatasetArtifactFeatureLink(
                        artifact_id=fe_artifact.artifact_id,
                        feature_key=str(item["feature_key"]),
                        feature_id=UUID(str(item["feature_id"])) if item.get("feature_id") else None,
                        source_feature_set_id=(
                            UUID(str(item["source_feature_set_id"]))
                            if item.get("source_feature_set_id")
                            else None
                        ),
                        status=str(item.get("status", "APPLIED")),
                    )
                )
            if links:
                self.feature_repo.record_artifact_features(fe_artifact.artifact_id, links)

        return fe_artifact

    def execute_feature_engineering(
        self,
        dataset_id: UUID,
        config: FeatureEngineeringConfig,
        user_name: str = "system",
    ) -> DatasetArtifact:
        """Executes feature engineering on a MAPPED dataset."""
        plan = self.prepare_feature_engineering(
            dataset_id=dataset_id,
            config=config,
            user_name=user_name,
        )
        result = FeatureEngineeringExecutor(file_storage=self.file_storage).execute(plan.payload)
        return self.finalize_feature_engineering(plan, result)


    def get_lineage(self, dataset_id: UUID) -> LineageGraph:
        """Constructs and returns the Data Lineage DAG."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")
        return self.lineage_service.get_lineage(dataset_id)


    def export_dataset(
        self,
        dataset_id: UUID,
        artifact_id: UUID,
        include_train: bool = True,
        include_test: bool = True,
        include_pipeline: bool = True,
        include_schema: bool = True,
        file_format: str = "parquet",
    ) -> Tuple[bytes, str]:
        """Bundles and exports normalized dataset files into a ZIP package."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")

        art = self.artifact_repo.get_by_id(artifact_id)
        if not art or art.dataset_id != dataset_id:
            raise ValueError(f"Artifact '{artifact_id}' không tồn tại cho dataset '{dataset_id}'.")

        return self.export_service.export_artifact_bundle(
            artifact=art,
            include_train=include_train,
            include_test=include_test,
            include_pipeline=include_pipeline,
            include_schema=include_schema,
            file_format=file_format,
        )

    def export_dataset_to_file(
        self,
        dataset_id: UUID,
        artifact_id: UUID,
        dest_path: Union[str, Path],
        include_train: bool = True,
        include_test: bool = True,
        include_pipeline: bool = True,
        include_schema: bool = True,
        file_format: str = "parquet",
    ) -> str:
        """Bundles and writes normalized dataset files into a ZIP archive on disk."""
        dataset = self.dataset_repo.get_by_id(dataset_id)
        if not dataset:
            raise ValueError(f"Dataset '{dataset_id}' không tồn tại.")

        art = self.artifact_repo.get_by_id(artifact_id)
        if not art or art.dataset_id != dataset_id:
            raise ValueError(f"Artifact '{artifact_id}' không tồn tại cho dataset '{dataset_id}'.")

        return self.export_service.export_artifact_bundle_to_file(
            artifact=art,
            dest_path=dest_path,
            include_train=include_train,
            include_test=include_test,
            include_pipeline=include_pipeline,
            include_schema=include_schema,
            file_format=file_format,
        )


__all__ = ["DataManagementService", "PreparedFeatureEngineeringPlan"]
