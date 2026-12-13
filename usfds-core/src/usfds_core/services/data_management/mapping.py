from typing import Any, Dict, List, Optional, Union
from uuid import UUID, uuid4

from usfds_core.domain.entities.dataset import DatasetArtifact
from usfds_core.domain.entities.enums import (
    ColumnCategory,
    PipelineStage,
    ValidationStatus,
)
from usfds_core.domain.entities.system_metadata import SystemColumnMetadata
from usfds_core.domain.schemas.artifact_output import validate_stage_outputs
from usfds_core.domain.schemas.compute_payloads import (
    SchemaMappingPayload,
    SchemaMappingResult,
)
from usfds_core.domain.schemas.label_normalization import validate_label_value_mapping
from usfds_core.domain.schemas.preprocessing_config import (
    DataMappingConfig,
    SupportedTimeFormat,
)
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_system_metadata_repo import ISystemColumnMetadataRepository
from usfds_core.services.data_management.executor import (
    SchemaMappingExecutor,
    boolean_parse_sql,
    not_blank_sql,
    numeric_parse_sql,
    serialize_metadata_snapshot,
    timestamp_parse_sql,
)
from usfds_core.services.data_management.validation import DataQualityValidationService
from usfds_core.storage.base_storage import IFileStorage


class DataMappingService:
    """Service implementing Mapping raw schema to standardized FDS 5-core schema,

    generating mapped.parquet, and automatically executing data quality validation.
    """

    def __init__(
        self,
        file_storage: IFileStorage,
        artifact_repo: Optional[IDatasetArtifactRepository] = None,
        validation_service: Optional[DataQualityValidationService] = None,
        metadata_repo: Optional[ISystemColumnMetadataRepository] = None,
    ) -> None:
        self.file_storage = file_storage
        self.artifact_repo = artifact_repo
        self.validation_service = validation_service or DataQualityValidationService()
        self.metadata_repo = metadata_repo

    @staticmethod
    def _not_blank_sql(col_ident: str, col_type: str) -> str:
        return not_blank_sql(col_ident, col_type)

    @staticmethod
    def _timestamp_parse_sql(
        col_ident: str,
        col_type: str,
        time_format: Union[SupportedTimeFormat, str],
    ) -> str:
        return timestamp_parse_sql(col_ident, col_type, time_format)

    @staticmethod
    def _numeric_parse_sql(col_ident: str) -> str:
        return numeric_parse_sql(col_ident)

    @staticmethod
    def _boolean_parse_sql(col_ident: str) -> str:
        return boolean_parse_sql(col_ident)

    @staticmethod
    def _serialize_metadata_snapshot(active_metadata: List[SystemColumnMetadata]) -> List[Dict[str, Any]]:
        return serialize_metadata_snapshot(active_metadata)

    def prepare_mapping(
        self,
        dataset_id: UUID,
        parent_artifact: DatasetArtifact,
        mapping_config: DataMappingConfig,
        user_name: str = "system",
    ) -> SchemaMappingPayload:
        """Phase 1 (short OLTP read): validate mapping inputs, load metadata snapshot, and pre-plan ID/path."""
        if parent_artifact.pipeline_stage != PipelineStage.RAW:
            raise ValueError(
                f"DataMappingService requires parent artifact at stage RAW, got '{parent_artifact.pipeline_stage}'."
            )

        mandatory_fields = {
            "event_id": mapping_config.event_id_column,
            "timestamp": mapping_config.time_column,
            "amount": mapping_config.amount_column,
            "user_id": mapping_config.user_id_column,
            "label": mapping_config.target_column,
        }
        missing_fields = [k for k, v in mandatory_fields.items() if not v or not str(v).strip()]
        if missing_fields:
            raise ValueError(
                f"Chưa ánh xạ đầy đủ 5 trường dữ liệu bắt buộc ({', '.join(missing_fields)}). "
                "Vui lòng hoàn tất trước khi lưu."
            )

        core_cols = [
            mapping_config.event_id_column,
            mapping_config.time_column,
            mapping_config.amount_column,
            mapping_config.user_id_column,
            mapping_config.target_column,
        ]
        if len(set(core_cols)) < len(core_cols):
            raise ValueError("Mỗi trường chuẩn chỉ được ánh xạ tối đa với 1 cột nguồn duy nhất.")

        active_metadata: List[SystemColumnMetadata] = (
            self.metadata_repo.list_all(include_inactive=False)
            if self.metadata_repo is not None
            else []
        )
        domain_meta_by_key: Dict[str, SystemColumnMetadata] = {
            m.column_key: m
            for m in active_metadata
            if (m.category.value if hasattr(m.category, "value") else str(m.category)) == ColumnCategory.DOMAIN.value
        }
        mapped_optional_targets = {
            str(target_col).strip()
            for target_col in mapping_config.optional_columns.values()
            if target_col and str(target_col).strip()
        }
        missing_required_domain = [
            key
            for key, meta in domain_meta_by_key.items()
            if meta.is_required and key not in mapped_optional_targets
        ]
        if missing_required_domain:
            raise ValueError(
                f"Chưa ánh xạ đầy đủ trường nghiệp vụ bắt buộc ({', '.join(missing_required_domain)}). "
                "Vui lòng hoàn tất trước khi lưu."
            )

        validate_label_value_mapping(mapping_config.label_value_mapping)

        source_path = (
            parent_artifact.output_paths.get("raw")
            or parent_artifact.storage_path
        )
        if not source_path or not self.file_storage.exists(source_path):
            raise FileNotFoundError(f"File not found in storage at '{source_path}'.")

        artifact_id = uuid4()
        storage_path = f"datasets/{dataset_id}/mapped/{artifact_id}/mapped.parquet"
        return SchemaMappingPayload(
            dataset_id=dataset_id,
            parent_artifact_id=parent_artifact.artifact_id,
            artifact_id=artifact_id,
            source_path=source_path,
            output_storage_path=storage_path,
            mapping_config=mapping_config,
            active_metadata_snapshot=self._serialize_metadata_snapshot(active_metadata),
            user_name=user_name,
        )

    def finalize_mapping(self, result: SchemaMappingResult) -> DatasetArtifact:
        """Phase 3 (short OLTP commit): construct and persist the MAPPED DatasetArtifact."""
        output_paths = dict(result.output_paths or {"mapped": result.storage_path})
        validate_stage_outputs(PipelineStage.MAPPED, output_paths)
        try:
            validation_status = ValidationStatus(result.validation_status)
        except ValueError:
            validation_status = ValidationStatus.PASSED

        artifact = DatasetArtifact(
            artifact_id=result.artifact_id,
            dataset_id=result.dataset_id,
            parent_artifact_id=result.parent_artifact_id,
            pipeline_stage=PipelineStage.MAPPED,
            change_type="DATA_MAPPING",
            storage_path=result.storage_path,
            output_paths=output_paths,
            checksum_sha256=result.checksum_sha256,
            schema_snapshot=dict(result.schema_snapshot),
            row_count=result.row_count,
            column_count=result.column_count,
            validation_status=validation_status,
            validation_report=dict(result.validation_report),
            created_by=result.created_by,
        )
        if self.artifact_repo is not None:
            self.artifact_repo.save(artifact)
        return artifact

    def map_dataset(
        self,
        dataset_id: UUID,
        parent_artifact: DatasetArtifact,
        mapping_config: DataMappingConfig,
        user_name: str = "system",
    ) -> DatasetArtifact:
        """Executes data mapping: prepare -> pure SchemaMappingExecutor -> finalize."""
        payload = self.prepare_mapping(
            dataset_id=dataset_id,
            parent_artifact=parent_artifact,
            mapping_config=mapping_config,
            user_name=user_name,
        )
        executor = SchemaMappingExecutor(
            file_storage=self.file_storage,
            validation_service=self.validation_service,
        )
        result = executor.execute(payload)
        return self.finalize_mapping(result)


__all__ = ["DataMappingService"]

