from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union
from uuid import UUID, uuid4

from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import (
    DataClassification,
    DatasetPurpose,
    PipelineStage,
    ProjectStatus,
    TrainingReadiness,
    ValidationStatus,
)
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.artifact_output import validate_stage_outputs
from usfds_core.domain.schemas.compute_payloads import (
    DataIngestionPayload,
    DataIngestionResult,
)
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_dataset_repo import IDatasetRepository
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.services.data_management.executor import (
    ALLOWED_RAW_EXTENSIONS,
    DataIngestionExecutor,
)
from usfds_core.services.data_management.profiling import DataProfilingService
from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator
from usfds_core.storage.base_storage import IFileStorage
from usfds_core.storage.staging import cleanup_staged_upload


@dataclass
class PreparedDatasetImport:
    """Phase 1 plan produced inside a short OLTP session for Phase 2 DataIngestionExecutor."""

    dataset: Dataset
    payload: DataIngestionPayload
    source_path: str
    user_name: str
    project_exists: bool
    allow_lock_schema: bool


class DatasetIngestionService:
    """Service that coordinates raw dataset ingestion, data profiling,
    project-level RAW schema locking/validation, and immutable Dataset & DatasetArtifact
    persistence at the RAW pipeline stage.
    """

    ALLOWED_EXTENSIONS = ALLOWED_RAW_EXTENSIONS
    DEFAULT_MAX_FILE_SIZE = 1024 * 1024 * 1024  # 1 GB

    def __init__(
        self,
        file_storage: IFileStorage,
        artifact_repo: Optional[IDatasetArtifactRepository] = None,
        dataset_repo: Optional[IDatasetRepository] = None,
        project_repo: Optional[IProjectRepository] = None,
        profiling_service: Optional[DataProfilingService] = None,
        schema_validator: Optional[ProjectSchemaValidator] = None,
    ) -> None:
        self.file_storage = file_storage
        self.artifact_repo = artifact_repo
        self.dataset_repo = dataset_repo
        self.project_repo = project_repo
        self.profiling_service = profiling_service or DataProfilingService()
        self.schema_validator = schema_validator or ProjectSchemaValidator()

    def _cleanup_failed_ingestion(self, storage_dest: str, dataset_id: UUID) -> None:
        try:
            self.file_storage.delete(storage_dest)
            self.file_storage.delete(f"datasets/{dataset_id}")
        except Exception:
            pass

    def prepare_import(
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
        max_file_size: int = DEFAULT_MAX_FILE_SIZE,
        dataset_purpose: Union[DatasetPurpose, str] = DatasetPurpose.TRAINING,
        training_readiness: Union[TrainingReadiness, str] = TrainingReadiness.READY,
        source_metadata: Optional[Dict[str, Any]] = None,
        allow_lock_schema: bool = True,
    ) -> PreparedDatasetImport:
        """Phase 1 (short OLTP read): validate inputs & project state and pre-plan IDs/paths."""
        path_str = str(file_path).strip()
        if not self.file_storage.exists(path_str):
            raise FileNotFoundError(f"Tệp nguồn không tồn tại trên hệ thống: '{file_path}'")

        src_path = Path(path_str)
        ext = src_path.suffix.lower()
        src_name = src_path.name
        src_stem = src_path.stem

        if ext not in self.ALLOWED_EXTENSIONS:
            raise ValueError(
                f"Định dạng tệp '{ext}' không được hỗ trợ. Vui lòng chọn tệp .csv, .parquet hoặc .json."
            )

        if (
            getattr(type(self.file_storage), "get_file_size", None)
            is not getattr(IFileStorage, "get_file_size", None)
            and hasattr(self.file_storage, "get_file_size")
        ):
            file_size = self.file_storage.get_file_size(path_str)
            if file_size == 0:
                raise ValueError("Tệp dữ liệu rỗng (0 bytes). Vui lòng kiểm tra lại nội dung tệp.")
            if file_size > max_file_size:
                raise ValueError(
                    f"Kích thước tệp ({file_size} bytes) vượt quá dung lượng tối đa cho phép ({max_file_size} bytes)."
                )

        dataset_id = uuid4()
        artifact_id = uuid4()
        effective_project_id = project_id or uuid4()
        effective_user_id = user_id or uuid4()
        effective_name = dataset_name or src_stem
        effective_display = display_name or effective_name.replace("_", " ").title()

        project = None
        if self.project_repo is not None:
            project = self.project_repo.get_by_id(effective_project_id)
            if project is not None:
                proj_status = (
                    project.status.value
                    if hasattr(project.status, "value")
                    else str(project.status)
                )
                if proj_status == ProjectStatus.ARCHIVED.value:
                    raise ResourceConflictError(
                        f"Không thể tải dữ liệu vào dự án '{project.project_name}' vì dự án đang ở trạng thái ARCHIVED."
                    )
                if not project.is_schema_locked and not allow_lock_schema:
                    raise ValueError(
                        "Dự án chưa khóa cấu trúc RAW (raw_schema). Vui lòng nhập tập dữ liệu huấn luyện trước khi chạy phát hiện."
                    )

        if self.dataset_repo is not None:
            existing = self.dataset_repo.get_by_name(effective_project_id, effective_name)
            if existing is not None:
                raise ValueError(
                    f"Tên tập dữ liệu '{effective_name}' đã tồn tại trong dự án. Vui lòng chọn tên khác."
                )

        dataset = Dataset(
            dataset_id=dataset_id,
            project_id=effective_project_id,
            user_id=effective_user_id,
            dataset_name=effective_name,
            display_name=effective_display,
            description=description,
            contains_pii=contains_pii,
            data_classification=data_classification or DataClassification.INTERNAL,
            dataset_purpose=dataset_purpose,
            training_readiness=training_readiness,
            source_metadata=source_metadata,
        )

        storage_dest = f"datasets/{dataset_id}/raw/{src_name}"
        expected_raw_schema = (
            dict(project.raw_schema)
            if project is not None and project.is_schema_locked and project.raw_schema
            else None
        )
        should_lock_schema = bool(
            project is not None and not project.is_schema_locked and allow_lock_schema
        )

        payload = DataIngestionPayload(
            dataset_id=dataset_id,
            artifact_id=artifact_id,
            source_path=path_str,
            storage_dest=storage_dest,
            max_file_size=max_file_size,
            expected_raw_schema=expected_raw_schema,
            allow_missing_target=True,
            should_lock_schema=should_lock_schema,
        )
        return PreparedDatasetImport(
            dataset=dataset,
            payload=payload,
            source_path=path_str,
            user_name=user_name,
            project_exists=project is not None,
            allow_lock_schema=allow_lock_schema,
        )

    def finalize_import(
        self,
        prepared: PreparedDatasetImport,
        result: DataIngestionResult,
        *,
        cleanup_staging: bool = True,
    ) -> Tuple[Dataset, DatasetArtifact]:
        """Phase 3 (short OLTP commit): lock project row for race-safe schema locking & persist Dataset/Artifact."""
        dataset = prepared.dataset
        storage_dest = result.storage_dest
        val_report = dict(result.validation_report or {})

        try:
            validation_status = ValidationStatus(result.validation_status)
        except ValueError:
            validation_status = ValidationStatus.PASSED

        if self.project_repo is not None and prepared.project_exists:
            project = self.project_repo.get_by_id_for_update(dataset.project_id)
            if project is None:
                self._cleanup_failed_ingestion(storage_dest, dataset.dataset_id)
                raise LookupError(f"Dự án '{dataset.project_id}' không còn tồn tại.")

            proj_status = (
                project.status.value
                if hasattr(project.status, "value")
                else str(project.status)
            )
            if proj_status == ProjectStatus.ARCHIVED.value:
                self._cleanup_failed_ingestion(storage_dest, dataset.dataset_id)
                raise ResourceConflictError(
                    f"Không thể tải dữ liệu vào dự án '{project.project_name}' vì dự án đang ở trạng thái ARCHIVED."
                )

            if prepared.payload.expected_raw_schema is None and project.is_schema_locked and project.raw_schema:
                # Race: another concurrent import locked project.raw_schema while our Phase 2 ran.
                if not result.extracted_raw_schema:
                    self._cleanup_failed_ingestion(storage_dest, dataset.dataset_id)
                    raise ResourceConflictError(
                        "Dự án vừa được khóa RAW schema bởi một tác vụ đồng thời; vui lòng tải lại dữ liệu."
                    )
                val_res = self.schema_validator.validate_extracted_schema(
                    result.extracted_raw_schema,
                    project.raw_schema,
                    allow_missing_target=prepared.payload.allow_missing_target,
                )
                if not val_res.is_valid or val_res.extra_columns:
                    self._cleanup_failed_ingestion(storage_dest, dataset.dataset_id)
                    if not val_res.is_valid:
                        detail = " ".join(val_res.errors)
                    else:
                        detail = (
                            f"RAW schema của dự án vừa được khóa đồng thời và tập dữ liệu có {len(val_res.extra_columns)} "
                            f"cột dư chưa được lọc ({', '.join(val_res.extra_columns)})."
                        )
                    raise ResourceConflictError(detail)

                val_report["schema_validation"] = val_res.model_dump()
                validation_status = (
                    ValidationStatus.WARNING if val_res.warnings else ValidationStatus.PASSED
                )
            elif not project.is_schema_locked and prepared.allow_lock_schema and result.extracted_raw_schema:
                project.raw_schema = dict(result.extracted_raw_schema)
                project.base_dataset_id = dataset.dataset_id
                project.updated_at = datetime.now(timezone.utc)
                self.project_repo.save(project)

        if self.dataset_repo is not None:
            existing = self.dataset_repo.get_by_name(dataset.project_id, dataset.dataset_name)
            if existing is not None:
                self._cleanup_failed_ingestion(storage_dest, dataset.dataset_id)
                raise ValueError(
                    f"Tên tập dữ liệu '{dataset.dataset_name}' đã tồn tại trong dự án. Vui lòng chọn tên khác."
                )

        output_paths = dict(result.output_paths or {"raw": storage_dest})
        validate_stage_outputs(PipelineStage.RAW, output_paths)

        artifact = DatasetArtifact(
            artifact_id=result.artifact_id,
            dataset_id=dataset.dataset_id,
            parent_artifact_id=None,
            pipeline_stage=PipelineStage.RAW,
            change_type="RAW_INGESTION",
            storage_path=storage_dest,
            output_paths=output_paths,
            checksum_sha256=result.checksum_sha256,
            schema_snapshot=dict(result.schema_snapshot),
            row_count=result.row_count,
            column_count=result.column_count,
            validation_status=validation_status,
            validation_report=val_report,
            created_by=prepared.user_name,
        )

        try:
            if self.dataset_repo is not None:
                self.dataset_repo.save(dataset)
            if self.artifact_repo is not None:
                self.artifact_repo.save(artifact)
        except Exception:
            self._cleanup_failed_ingestion(storage_dest, dataset.dataset_id)
            raise

        if cleanup_staging:
            cleanup_staged_upload(self.file_storage, prepared.source_path)

        return dataset, artifact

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
        max_file_size: int = DEFAULT_MAX_FILE_SIZE,
        dataset_purpose: Union[DatasetPurpose, str] = DatasetPurpose.TRAINING,
        training_readiness: Union[TrainingReadiness, str] = TrainingReadiness.READY,
        source_metadata: Optional[Dict[str, Any]] = None,
        allow_lock_schema: bool = True,
    ) -> Tuple[Dataset, DatasetArtifact]:
        """Entry point for Data Management: prepare -> pure DataIngestionExecutor -> finalize."""
        prepared = self.prepare_import(
            file_path=file_path,
            dataset_name=dataset_name,
            display_name=display_name,
            description=description,
            project_id=project_id,
            user_id=user_id,
            contains_pii=contains_pii,
            data_classification=data_classification,
            user_name=user_name,
            max_file_size=max_file_size,
            dataset_purpose=dataset_purpose,
            training_readiness=training_readiness,
            source_metadata=source_metadata,
            allow_lock_schema=allow_lock_schema,
        )
        executor = DataIngestionExecutor(
            file_storage=self.file_storage,
            profiling_service=self.profiling_service,
            schema_validator=self.schema_validator,
        )
        result = executor.execute(prepared.payload)
        return self.finalize_import(prepared, result, cleanup_staging=True)


__all__ = ["DatasetIngestionService", "PreparedDatasetImport"]

