"""Domain schemas for admin-configurable OLAP/Graph storage engines & maintenance migration (ISS-074)."""
from datetime import datetime
from enum import StrEnum
import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

OLAP_ENGINE_SETTINGS_KEY = "storage_engine.olap"
OLAP_ENGINE_SETTINGS_CATEGORY = "warehouse"

GRAPH_ENGINE_SETTINGS_KEY = "storage_engine.graph"
GRAPH_ENGINE_SETTINGS_CATEGORY = "graph"

MAINTENANCE_SETTINGS_KEY = "system.maintenance"
MAINTENANCE_SETTINGS_CATEGORY = "system"

_CLICKHOUSE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_AGE_GRAPH_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class MaintenanceStatus(StrEnum):
	"""System maintenance & engine migration state machine."""

	IDLE = "IDLE"
	DRAINING = "DRAINING"
	MIGRATING = "MIGRATING"
	FAILED = "FAILED"


class StorageEngineDomain(StrEnum):
	"""Storage engine domains configurable at runtime."""

	OLAP = "olap"
	GRAPH = "graph"


def mask_db_url(raw_url: Optional[str]) -> Optional[str]:
	"""Mask embedded password credentials in a database URL before display or storage."""
	text = str(raw_url or "").strip()
	if not text:
		return None
	if "://" not in text:
		return "***"
	scheme, rest = text.split("://", 1)
	if "@" not in rest:
		return f"{scheme}://{rest}"
	userinfo, hostpart = rest.rsplit("@", 1)
	if ":" in userinfo:
		user, _ = userinfo.split(":", 1)
		masked_user = f"{user}:***" if user else "***"
	else:
		masked_user = "***"
	return f"{scheme}://{masked_user}@{hostpart}"


_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@")


def sanitize_error_message(raw: Optional[str], max_len: int = 2000) -> str:
	"""Scrub embedded URL userinfo/passwords from exception strings before persistence/display."""
	text = _URL_CRED_RE.sub(r"\1***@", str(raw or ""))
	if max_len > 0 and len(text) > max_len:
		return text[:max_len]
	return text


class ClickHouseEngineConfig(BaseModel):
	"""ClickHouse OLAP adapter configuration (password stored encrypted in `encrypted_secret`)."""

	host: str = ""
	port: int = Field(default=8123, ge=1, le=65535)
	username: str = "default"
	database: str = "usfds"
	secure: bool = False
	encrypted_secret: Optional[str] = None

	@field_validator("host", mode="before")
	@classmethod
	def _normalize_host(cls, v: Any) -> str:
		return str(v or "").strip()

	@field_validator("username", mode="before")
	@classmethod
	def _normalize_username(cls, v: Any) -> str:
		cleaned = str(v or "").strip()
		return cleaned or "default"

	@field_validator("database", mode="before")
	@classmethod
	def _validate_database(cls, v: Any) -> str:
		cleaned = str(v or "").strip() or "usfds"
		if not _CLICKHOUSE_IDENT_RE.match(cleaned):
			raise ValueError(f"Tên database ClickHouse không hợp lệ: '{cleaned}'.")
		return cleaned


class ApacheAgeEngineConfig(BaseModel):
	"""Apache AGE graph adapter configuration (custom db_url stored encrypted in `encrypted_secret`)."""

	graph_name: str = "usfds_graph"
	use_primary_db: bool = True
	encrypted_secret: Optional[str] = None
	masked_db_url: Optional[str] = None

	@field_validator("graph_name", mode="before")
	@classmethod
	def _validate_graph_name(cls, v: Any) -> str:
		cleaned = str(v or "").strip() or "usfds_graph"
		if not _AGE_GRAPH_NAME_RE.match(cleaned):
			raise ValueError(
				f"Tên đồ thị Apache AGE không hợp lệ: '{cleaned}'. Phải khớp ^[a-z_][a-z0-9_]{{0,62}}$."
			)
		return cleaned


class OlapStorageSettings(BaseModel):
	"""Runtime OLAP engine settings persisted in `system_settings['storage_engine.olap']`."""

	active_engine_id: str = "duckdb"
	sync_auto: bool = True
	sync_batch_size: int = Field(default=20000, ge=100, le=500000)
	stale_sync_timeout_minutes: int = Field(default=30, ge=1, le=1440)
	clickhouse: ClickHouseEngineConfig = Field(default_factory=ClickHouseEngineConfig)

	@field_validator("active_engine_id", mode="before")
	@classmethod
	def _normalize_engine_id(cls, v: Any) -> str:
		cleaned = str(v or "").strip().lower()
		return cleaned or "duckdb"


class GraphStorageSettings(BaseModel):
	"""Runtime Graph engine settings persisted in `system_settings['storage_engine.graph']`."""

	active_engine_id: str = "ladybug"
	sync_auto: bool = True
	sync_batch_size: int = Field(default=500, ge=50, le=50000)
	stale_sync_timeout_minutes: int = Field(default=30, ge=1, le=1440)
	cache_max_entries: int = Field(default=4, ge=1, le=64)
	cache_ttl_seconds: int = Field(default=600, ge=10, le=86400)
	buffer_pool_mb: int = Field(default=256, ge=32, le=16384)
	super_node_degree: int = Field(default=50, ge=2, le=10000)
	apache_age: ApacheAgeEngineConfig = Field(default_factory=ApacheAgeEngineConfig)

	@field_validator("active_engine_id", mode="before")
	@classmethod
	def _normalize_engine_id(cls, v: Any) -> str:
		cleaned = str(v or "").strip().lower()
		return cleaned or "ladybug"


class ActiveWorkloadSummary(BaseModel):
	"""Counts of active PENDING/RUNNING workloads and SYNCING engine jobs that must drain before migration."""

	training_runs: int = 0
	detection_jobs: int = 0
	ingestion_runs: int = 0
	label_feedback_jobs: int = 0
	olap_sync_jobs: int = 0
	graph_sync_jobs: int = 0

	@property
	def total(self) -> int:
		return (
			int(self.training_runs)
			+ int(self.detection_jobs)
			+ int(self.ingestion_runs)
			+ int(self.label_feedback_jobs)
			+ int(self.olap_sync_jobs)
			+ int(self.graph_sync_jobs)
		)

	def to_dict(self) -> Dict[str, int]:
		return {
			"training_runs": int(self.training_runs),
			"detection_jobs": int(self.detection_jobs),
			"ingestion_runs": int(self.ingestion_runs),
			"label_feedback_jobs": int(self.label_feedback_jobs),
			"olap_sync_jobs": int(self.olap_sync_jobs),
			"graph_sync_jobs": int(self.graph_sync_jobs),
			"total": self.total,
		}


class MigrationProgressSummary(BaseModel):
	"""Per-job backfill progress tracked during MIGRATING / FAILED."""

	total_projects: int = 0
	total_jobs: int = 0
	synced_jobs: int = 0
	pending_jobs: int = 0
	syncing_jobs: int = 0
	failed_jobs: int = 0


class MaintenanceState(BaseModel):
	"""Persisted system maintenance & engine cutover state (`system_settings['system.maintenance']`)."""

	status: MaintenanceStatus = MaintenanceStatus.IDLE
	migration_id: Optional[str] = None
	domain: Optional[StorageEngineDomain] = None
	source_engine_id: Optional[str] = None
	target_engine_id: Optional[str] = None
	sync_mode: str = "incremental"
	include_archived: bool = True
	purge_completed: bool = False
	staged_config: Optional[Dict[str, Any]] = None
	target_job_refs: List[Dict[str, str]] = Field(default_factory=list)
	reason: Optional[str] = None
	error_message: Optional[str] = None
	started_by: Optional[str] = None
	started_at: Optional[datetime] = None
	drain_completed_at: Optional[datetime] = None
	completed_at: Optional[datetime] = None
	updated_at: Optional[datetime] = None
	progress: MigrationProgressSummary = Field(default_factory=MigrationProgressSummary)

	def to_public_dict(self, active_workloads: Optional[ActiveWorkloadSummary] = None) -> Dict[str, Any]:
		"""Return safe public status without staged_config or any encrypted secrets."""
		workloads = active_workloads or ActiveWorkloadSummary()
		return {
			"status": self.status.value,
			"is_maintenance_active": self.status != MaintenanceStatus.IDLE,
			"migration_id": self.migration_id,
			"domain": self.domain.value if self.domain is not None else None,
			"source_engine_id": self.source_engine_id,
			"target_engine_id": self.target_engine_id,
			"sync_mode": self.sync_mode,
			"include_archived": self.include_archived,
			"reason": self.reason,
			"error_message": self.error_message,
			"started_by": self.started_by,
			"started_at": self.started_at.isoformat() if self.started_at else None,
			"drain_completed_at": self.drain_completed_at.isoformat() if self.drain_completed_at else None,
			"completed_at": self.completed_at.isoformat() if self.completed_at else None,
			"updated_at": self.updated_at.isoformat() if self.updated_at else None,
			"active_workloads": workloads.to_dict(),
			"progress": self.progress.model_dump(),
		}
