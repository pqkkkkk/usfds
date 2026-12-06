"""API schemas for pluggable data source ingestion (ISS-070)."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from usfds_core.domain.entities.enums import DataSourceType, WatermarkType
from usfds_core.domain.entities.ingestion import (
	DataSourceConnection,
	IngestionApiKey,
	IngestionRun,
	IngestionSchedule,
)
from usfds_core.domain.schemas.ingestion_policy import IngestionPolicyConfig


# --------------------------------------------------------------------------- policy
class IngestionPolicyResponse(IngestionPolicyConfig):
	pass


class UpdateIngestionPolicyRequest(BaseModel):
	"""Partial update: only the provided fields change."""

	model_config = ConfigDict(extra="forbid")

	max_file_size_mb: Optional[int] = None
	pull_batch_size: Optional[int] = None
	max_pull_rows: Optional[int] = None
	connect_timeout_seconds: Optional[int] = None
	query_timeout_seconds: Optional[int] = None
	scheduler_enabled: Optional[bool] = None
	default_watermark_lag_seconds: Optional[int] = None
	min_interval_minutes: Optional[int] = None
	default_interval_minutes: Optional[int] = None
	stale_run_timeout_minutes: Optional[int] = None


# --------------------------------------------------------------------------- connections
class DataSourceConnectionResponse(BaseModel):
	connection_id: UUID
	project_id: Optional[UUID] = None
	name: str
	connector_type: str
	non_secret_config: Dict[str, Any] = Field(default_factory=dict)
	has_secret: bool
	is_active: bool
	created_at: datetime
	updated_at: datetime

	@classmethod
	def from_entity(cls, c: DataSourceConnection) -> "DataSourceConnectionResponse":
		return cls(
			connection_id=c.connection_id,
			project_id=c.project_id,
			name=c.name,
			connector_type=c.connector_type.value,
			non_secret_config=c.non_secret_config,
			has_secret=c.has_secret,
			is_active=c.is_active,
			created_at=c.created_at,
			updated_at=c.updated_at,
		)


class CreateDataSourceRequest(BaseModel):
	name: str = Field(..., min_length=1, max_length=255)
	connector_type: DataSourceType
	project_id: Optional[UUID] = None
	non_secret_config: Dict[str, Any] = Field(default_factory=dict)
	secret: Optional[Dict[str, Any]] = Field(default=None, description="Write-only; never returned by any endpoint")


class UpdateDataSourceRequest(BaseModel):
	name: Optional[str] = Field(default=None, min_length=1, max_length=255)
	non_secret_config: Optional[Dict[str, Any]] = None
	secret: Optional[Dict[str, Any]] = Field(default=None, description="Omit or leave empty to keep the stored secret")
	is_active: Optional[bool] = None


class ConnectionTestResponse(BaseModel):
	ok: bool
	message: str = ""
	latency_ms: Optional[int] = None


class SourceResourceResponse(BaseModel):
	name: str
	kind: str
	detail: Dict[str, Any] = Field(default_factory=dict)


class PreviewRequest(BaseModel):
	resource_spec: Dict[str, Any]
	limit: int = Field(default=20, ge=1, le=50)


class PreviewResponse(BaseModel):
	columns: List[str]
	rows: List[Dict[str, Any]]
	truncated: bool = False


# --------------------------------------------------------------------------- pull / runs
class PullRequest(BaseModel):
	project_id: UUID
	connection_id: UUID
	resource_spec: Dict[str, Any]
	dataset_name: Optional[str] = Field(default=None, max_length=200)
	display_name: Optional[str] = None
	description: Optional[str] = None
	contains_pii: bool = False
	data_classification: Optional[str] = None
	watermark_column: Optional[str] = None
	watermark_type: Optional[WatermarkType] = None
	watermark_from: Optional[str] = None
	watermark_to: Optional[str] = None
	auto_detect: bool = False
	model_version_id: Optional[UUID] = None
	use_rules: bool = True
	score_threshold: Optional[float] = None


class IngestionRunResponse(BaseModel):
	run_id: UUID
	project_id: UUID
	user_id: UUID
	source_type: str
	status: str
	connection_id: Optional[UUID] = None
	schedule_id: Optional[UUID] = None
	idempotency_key: Optional[str] = None
	watermark_from: Optional[str] = None
	watermark_to: Optional[str] = None
	dataset_id: Optional[UUID] = None
	artifact_id: Optional[UUID] = None
	rows_ingested: int = 0
	bytes_ingested: int = 0
	result_meta: Dict[str, Any] = Field(default_factory=dict)
	error_message: Optional[str] = None
	created_at: datetime
	started_at: Optional[datetime] = None
	finished_at: Optional[datetime] = None

	@classmethod
	def from_entity(cls, r: IngestionRun) -> "IngestionRunResponse":
		return cls(
			run_id=r.run_id,
			project_id=r.project_id,
			user_id=r.user_id,
			source_type=r.source_type.value,
			status=r.status.value,
			connection_id=r.connection_id,
			schedule_id=r.schedule_id,
			idempotency_key=r.idempotency_key,
			watermark_from=r.watermark_from,
			watermark_to=r.watermark_to,
			dataset_id=r.dataset_id,
			artifact_id=r.artifact_id,
			rows_ingested=r.rows_ingested,
			bytes_ingested=r.bytes_ingested,
			result_meta=r.result_meta,
			error_message=r.error_message,
			created_at=r.created_at,
			started_at=r.started_at,
			finished_at=r.finished_at,
		)


# --------------------------------------------------------------------------- schedules
class IngestionScheduleResponse(BaseModel):
	schedule_id: UUID
	project_id: UUID
	connection_id: UUID
	name: str
	resource_spec: Dict[str, Any]
	watermark_column: Optional[str] = None
	watermark_type: Optional[str] = None
	last_watermark: Optional[str] = None
	interval_minutes: int
	is_enabled: bool
	next_run_at: datetime
	options: Dict[str, Any] = Field(default_factory=dict)

	@classmethod
	def from_entity(cls, s: IngestionSchedule) -> "IngestionScheduleResponse":
		return cls(
			schedule_id=s.schedule_id,
			project_id=s.project_id,
			connection_id=s.connection_id,
			name=s.name,
			resource_spec=s.resource_spec,
			watermark_column=s.watermark_column,
			watermark_type=s.watermark_type.value if s.watermark_type else None,
			last_watermark=s.last_watermark,
			interval_minutes=s.interval_minutes,
			is_enabled=s.is_enabled,
			next_run_at=s.next_run_at,
			options=s.options,
		)


class CreateScheduleRequest(BaseModel):
	project_id: UUID
	connection_id: UUID
	name: str = Field(..., min_length=1, max_length=255)
	resource_spec: Dict[str, Any]
	watermark_type: WatermarkType
	watermark_column: Optional[str] = None
	interval_minutes: Optional[int] = Field(default=None, ge=1, description="Defaults to ingestion.policy.default_interval_minutes")
	is_enabled: bool = True
	dataset_name: Optional[str] = Field(default=None, max_length=200)
	contains_pii: bool = False
	data_classification: Optional[str] = None
	auto_detect: bool = False
	model_version_id: Optional[UUID] = None
	use_rules: bool = True
	score_threshold: Optional[float] = None


class UpdateScheduleRequest(BaseModel):
	name: Optional[str] = Field(default=None, min_length=1, max_length=255)
	resource_spec: Optional[Dict[str, Any]] = None
	watermark_column: Optional[str] = None
	interval_minutes: Optional[int] = Field(default=None, ge=1)
	is_enabled: Optional[bool] = None
	auto_detect: Optional[bool] = None


# --------------------------------------------------------------------------- API keys
class IngestionApiKeyResponse(BaseModel):
	key_id: UUID
	project_id: UUID
	user_id: UUID
	name: str
	key_prefix: str
	scopes: List[str]
	is_active: bool
	expires_at: Optional[datetime] = None
	last_used_at: Optional[datetime] = None
	created_at: datetime

	@classmethod
	def from_entity(cls, k: IngestionApiKey) -> "IngestionApiKeyResponse":
		return cls(
			key_id=k.key_id,
			project_id=k.project_id,
			user_id=k.user_id,
			name=k.name,
			key_prefix=k.key_prefix,
			scopes=list(k.scopes),
			is_active=k.is_active,
			expires_at=k.expires_at,
			last_used_at=k.last_used_at,
			created_at=k.created_at,
		)


class CreateApiKeyRequest(BaseModel):
	project_id: UUID
	name: str = Field(..., min_length=1, max_length=255)
	scopes: List[str] = Field(default_factory=lambda: ["ingest:push"])
	expires_at: Optional[datetime] = None


class CreatedApiKeyResponse(IngestionApiKeyResponse):
	api_key: str = Field(..., description="Plaintext key, shown exactly once at creation")


__all__ = [name for name in dir() if name.endswith(("Request", "Response"))]
