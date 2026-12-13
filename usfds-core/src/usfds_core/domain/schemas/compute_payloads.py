"""Pure serializable DTO payloads and results for DB-free compute executors (ISS-076)."""
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import BaseModel, Field

from usfds_core.domain.schemas.model_plugin import ModelPluginManifest
from usfds_core.domain.schemas.preprocessing_config import (
	DataMappingConfig,
	FeatureEngineeringConfig,
)


class DataIngestionPayload(BaseModel):
	"""Input DTO for pure DuckDB raw dataset ingestion (`DataIngestionExecutor`)."""

	dataset_id: UUID
	artifact_id: UUID
	source_path: str
	storage_dest: str
	max_file_size: int = 1024 * 1024 * 1024
	expected_raw_schema: Optional[Dict[str, Any]] = None
	should_lock_schema: bool = False
	allow_missing_target: bool = True


class DataIngestionResult(BaseModel):
	"""Result DTO returned by `DataIngestionExecutor` (zero DB persistence)."""

	dataset_id: UUID
	artifact_id: UUID
	storage_dest: str
	output_paths: Dict[str, str]
	checksum_sha256: str
	schema_snapshot: Dict[str, str]
	row_count: int
	column_count: int
	validation_status: str
	validation_report: Dict[str, Any] = Field(default_factory=dict)
	extracted_raw_schema: Optional[Dict[str, Any]] = None
	locked_schema_applied: bool = False
	extra_columns_stripped: bool = False


class SchemaMappingPayload(BaseModel):
	"""Input DTO for pure DuckDB schema mapping (`SchemaMappingExecutor`)."""

	dataset_id: UUID
	parent_artifact_id: UUID
	artifact_id: UUID
	source_path: str
	output_storage_path: str
	mapping_config: DataMappingConfig
	active_metadata_snapshot: List[Dict[str, Any]] = Field(default_factory=list)
	user_name: str = "system"


class SchemaMappingResult(BaseModel):
	"""Result DTO returned by `SchemaMappingExecutor` (zero DB persistence)."""

	dataset_id: UUID
	parent_artifact_id: UUID
	artifact_id: UUID
	storage_path: str
	output_paths: Dict[str, str]
	checksum_sha256: str
	schema_snapshot: Dict[str, str]
	row_count: int
	column_count: int
	validation_status: str
	validation_report: Dict[str, Any] = Field(default_factory=dict)
	created_by: str = "system"


class FeatureEngineeringPayload(BaseModel):
	"""Input DTO for pure feature engineering (`FeatureEngineeringExecutor`)."""

	dataset_id: UUID
	parent_artifact_id: UUID
	artifact_id: UUID
	parent_storage_path: str
	parent_output_paths: Dict[str, str] = Field(default_factory=dict)
	parent_validation_status: str = "PASSED"
	parent_validation_report: Dict[str, Any] = Field(default_factory=dict)
	config: FeatureEngineeringConfig
	user_name: str = "system"


class FeatureEngineeringResult(BaseModel):
	"""Result DTO returned by `FeatureEngineeringExecutor` (zero DB persistence)."""

	dataset_id: UUID
	parent_artifact_id: UUID
	artifact_id: UUID
	storage_path: str
	output_paths: Dict[str, str]
	checksum_sha256: str
	schema_snapshot: Dict[str, str]
	row_count: int
	column_count: int
	validation_status: str
	validation_report: Dict[str, Any] = Field(default_factory=dict)
	created_by: str = "system"


class PluginDryRunPayload(BaseModel):
	"""Input DTO for pure plugin AST + dry-run validation & packaging (`PluginDryRunExecutor`)."""

	model_id: UUID
	entrypoint_uri: str
	staged_zip_path: Optional[str] = None
	zip_base64: Optional[str] = None
	manifest_override: Optional[ModelPluginManifest] = None


class PluginDryRunResult(BaseModel):
	"""Result DTO returned by `PluginDryRunExecutor` (zero DB persistence)."""

	model_id: UUID
	entrypoint_uri: str
	is_valid: bool
	manifest: Optional[Dict[str, Any]] = None
	validation_result: Optional[Dict[str, Any]] = None
	errors: List[str] = Field(default_factory=list)
	warnings: List[str] = Field(default_factory=list)


class RuleBacktestPayload(BaseModel):
	"""Input DTO for pure storage-backed rule backtesting (`RuleExecutor.backtest_from_storage`)."""

	dataset_artifact_id: str
	artifact_paths: List[str]
	condition: Dict[str, Any]
	action: str = "REVIEW"
	rule_id: Optional[str] = None
	rule_version_id: Optional[str] = None
	version_number: int = 1
	rule_code: str = "AD_HOC"
	rule_name: str = "Ad-hoc Rule"
	target_column: Optional[str] = None
	amount_column: Optional[str] = None
	max_samples: int = 50
	feature_definitions: Optional[List[Dict[str, Any]]] = None
	label_value_mapping: Optional[Dict[str, int]] = None


__all__ = [
	"DataIngestionPayload",
	"DataIngestionResult",
	"FeatureEngineeringPayload",
	"FeatureEngineeringResult",
	"PluginDryRunPayload",
	"PluginDryRunResult",
	"RuleBacktestPayload",
	"SchemaMappingPayload",
	"SchemaMappingResult",
]
