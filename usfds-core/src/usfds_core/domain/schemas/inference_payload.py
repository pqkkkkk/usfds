"""Data Transfer Objects for Batch Inference Execution."""

from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import BaseModel, Field

from usfds_core.domain.schemas.decision_policy import BlacklistEntrySnapshot


class ActiveRuleSnapshot(BaseModel):
	"""Snapshot of an ACTIVE rule version sent to the BatchInferenceExecutor."""
	rule_id: str
	rule_version_id: str
	version_number: int = 1
	rule_code: str
	rule_name: str
	action: str
	risk_weight: float = 25.0
	condition: Dict[str, Any] = Field(default_factory=dict)


class InferenceModelSpec(BaseModel):
	"""Artifact + weight/threshold metadata for one ModelVersion inside BatchInferenceExecutor."""
	model_version_id: UUID
	model_name: Optional[str] = None
	alias: Optional[str] = None
	model_artifact_uri: str
	fe_artifact_path: Optional[str] = None
	dataset_prep_artifact_path: Optional[str] = None
	prep_artifact_path: Optional[str] = None
	model_prep_artifact_path: Optional[str] = None
	non_ml_columns: List[str] = Field(default_factory=list)
	column_mapping: Dict[str, str] = Field(default_factory=dict)
	decision_threshold: float = 0.5
	weight: float = 1.0
	role: str = "ACTIVE"


class BatchInferencePayload(BaseModel):
	"""Data Transfer Object sent to Batch Inference Worker Executor (zero direct DB access)."""
	job_id: UUID
	project_id: UUID
	deployment_id: Optional[UUID] = None
	model_version_id: Optional[UUID] = None
	input_path: str
	output_storage_path: str
	fe_artifact_path: Optional[str] = None
	dataset_prep_artifact_path: Optional[str] = None
	prep_artifact_path: Optional[str] = None
	model_prep_artifact_path: Optional[str] = None
	model_artifact_uri: Optional[str] = None
	non_ml_columns: List[str] = Field(default_factory=list)
	decision_threshold: float = 0.5
	column_mapping: Dict[str, str] = Field(default_factory=dict)
	models: List[InferenceModelSpec] = Field(default_factory=list)
	decision_policy: Optional[Dict[str, Any]] = None
	blacklist_entries: List[BlacklistEntrySnapshot] = Field(default_factory=list)
	use_rules: bool = True
	active_rules: List[ActiveRuleSnapshot] = Field(default_factory=list)
	rule_feature_definitions: List[Dict[str, Any]] = Field(default_factory=list)
	job_name: Optional[str] = None
	job_created_at: Optional[str] = None
	label_value_mapping: Optional[Dict[str, int]] = None
	warehouse_fact_path: Optional[str] = None


class BatchInferenceResult(BaseModel):
	"""Data Transfer Object returned from Batch Inference Worker Executor."""
	job_id: UUID
	is_success: bool
	output_path: Optional[str] = None
	total_records: int = 0
	fraud_records: int = 0
	fraud_rate: float = 0.0
	duration_seconds: float = 0.0
	summary_metrics: Optional[Dict[str, Any]] = None
	error_message: Optional[str] = None
	warehouse_facts_written: bool = False
	warehouse_fact_path: Optional[str] = None

