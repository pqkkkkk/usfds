"""Domain entities for pluggable data source ingestion (ISS-070)."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from usfds_core.domain.entities.enums import DataSourceType, IngestionRunStatus, WatermarkType


def _now() -> datetime:
	return datetime.now(timezone.utc)


@dataclass
class DataSourceConnection:
	"""A saved connection to an external data source. Secrets live only in `encrypted_secret`."""

	name: str
	connector_type: DataSourceType
	user_id: UUID
	project_id: Optional[UUID] = None  # None = global (usable by every project)
	non_secret_config: Dict[str, Any] = field(default_factory=dict)
	encrypted_secret: Optional[str] = None
	is_active: bool = True
	connection_id: UUID = field(default_factory=uuid4)
	created_at: datetime = field(default_factory=_now)
	updated_at: datetime = field(default_factory=_now)

	@property
	def has_secret(self) -> bool:
		return bool(self.encrypted_secret)


@dataclass
class IngestionSchedule:
	"""Auto-Pull schedule bound to one connection and one resource (table / prefix)."""

	project_id: UUID
	connection_id: UUID
	user_id: UUID
	name: str
	resource_spec: Dict[str, Any] = field(default_factory=dict)
	watermark_column: Optional[str] = None
	watermark_type: Optional[WatermarkType] = None
	last_watermark: Optional[str] = None
	interval_minutes: int = 60
	is_enabled: bool = True
	next_run_at: datetime = field(default_factory=_now)
	options: Dict[str, Any] = field(default_factory=dict)
	schedule_id: UUID = field(default_factory=uuid4)
	created_at: datetime = field(default_factory=_now)
	updated_at: datetime = field(default_factory=_now)


@dataclass
class IngestionRun:
	"""One execution that turns an external payload into a Dataset + RAW artifact."""

	project_id: UUID
	user_id: UUID
	source_type: DataSourceType
	status: IngestionRunStatus = IngestionRunStatus.PENDING
	connection_id: Optional[UUID] = None
	schedule_id: Optional[UUID] = None
	idempotency_key: Optional[str] = None
	watermark_from: Optional[str] = None
	watermark_to: Optional[str] = None
	dataset_id: Optional[UUID] = None
	artifact_id: Optional[UUID] = None
	rows_ingested: int = 0
	bytes_ingested: int = 0
	staged_path: Optional[str] = None
	options: Dict[str, Any] = field(default_factory=dict)
	result_meta: Dict[str, Any] = field(default_factory=dict)
	error_message: Optional[str] = None
	run_id: UUID = field(default_factory=uuid4)
	created_at: datetime = field(default_factory=_now)
	started_at: Optional[datetime] = None
	finished_at: Optional[datetime] = None


@dataclass
class IngestionApiKey:
	"""Project-scoped credential for the Banking Push API. Only the SHA-256 hash is stored."""

	project_id: UUID
	user_id: UUID
	name: str
	key_prefix: str
	key_hash: str
	scopes: List[str] = field(default_factory=lambda: ["ingest:push"])
	is_active: bool = True
	expires_at: Optional[datetime] = None
	last_used_at: Optional[datetime] = None
	key_id: UUID = field(default_factory=uuid4)
	created_at: datetime = field(default_factory=_now)
