"""Pydantic API schemas for Runtime Storage Engine Config & System Maintenance Mode (ISS-074)."""
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from usfds_core.domain.schemas.storage_engine_config import (
	MaintenanceStatus,
	StorageEngineDomain,
)


class UpdateStorageEngineConfigRequest(BaseModel):
	"""Partial update for non-switching OLAP or Graph storage engine configuration."""

	model_config = ConfigDict(extra="forbid")

	domain: StorageEngineDomain
	config: Dict[str, Any] = Field(default_factory=dict)
	secret: Optional[Dict[str, Any]] = Field(
		default=None,
		description="Write-only secret patch (password / db_url / clear_*); never returned",
	)


class TestStorageEngineConnectionRequest(BaseModel):
	"""Probe connectivity of an OLAP or Graph storage engine without mutating stored config."""

	model_config = ConfigDict(extra="forbid")

	domain: StorageEngineDomain
	engine_id: str = Field(..., min_length=1, max_length=64)
	config: Dict[str, Any] = Field(default_factory=dict)
	secret: Optional[Dict[str, Any]] = Field(
		default=None,
		description="Write-only secret patch used only for probing connection",
	)


class StartStorageMigrationRequest(BaseModel):
	"""Request to validate target engine, enter Maintenance Mode, drain, backfill, and cut over."""

	model_config = ConfigDict(extra="forbid")

	domain: StorageEngineDomain
	target_engine_id: str = Field(..., min_length=1, max_length=64)
	config: Dict[str, Any] = Field(default_factory=dict)
	secret: Optional[Dict[str, Any]] = Field(
		default=None,
		description="Write-only target engine credentials; encrypted with Fernet before staging",
	)
	sync_mode: Literal["incremental", "full_rebuild"] = "incremental"
	include_archived: bool = True
	reason: Optional[str] = Field(default=None, max_length=500)


class StorageEngineTestResponse(BaseModel):
	ok: bool
	engine_id: str
	domain: str
	message: str = ""
	latency_ms: Optional[int] = None


class ActiveWorkloadSummaryResponse(BaseModel):
	training_runs: int = 0
	detection_jobs: int = 0
	ingestion_runs: int = 0
	label_feedback_jobs: int = 0
	olap_sync_jobs: int = 0
	graph_sync_jobs: int = 0
	total: int = 0


class MigrationProgressResponse(BaseModel):
	total_projects: int = 0
	total_jobs: int = 0
	synced_jobs: int = 0
	pending_jobs: int = 0
	syncing_jobs: int = 0
	failed_jobs: int = 0


class MaintenanceStatusResponse(BaseModel):
	status: MaintenanceStatus
	is_maintenance_active: bool
	migration_id: Optional[str] = None
	domain: Optional[str] = None
	source_engine_id: Optional[str] = None
	target_engine_id: Optional[str] = None
	sync_mode: str = "incremental"
	include_archived: bool = True
	reason: Optional[str] = None
	error_message: Optional[str] = None
	started_by: Optional[str] = None
	started_at: Optional[str] = None
	drain_completed_at: Optional[str] = None
	completed_at: Optional[str] = None
	updated_at: Optional[str] = None
	active_workloads: ActiveWorkloadSummaryResponse = Field(default_factory=ActiveWorkloadSummaryResponse)
	progress: MigrationProgressResponse = Field(default_factory=MigrationProgressResponse)
	active_olap_engine_id: str = "duckdb"
	active_graph_engine_id: str = "ladybug"


class ClickHouseConfigViewResponse(BaseModel):
	host: str = ""
	port: int = 8123
	username: str = "default"
	database: str = "usfds"
	secure: bool = False
	has_secret: bool = False


class ApacheAgeConfigViewResponse(BaseModel):
	graph_name: str = "usfds_graph"
	use_primary_db: bool = True
	masked_db_url: Optional[str] = None
	has_secret: bool = False


class StorageEngineOptionResponse(BaseModel):
	engine_id: str
	display_name: str
	requires_sync: bool
	available: bool
	unavailable_reason: Optional[str] = None


class SyncOverviewCountsResponse(BaseModel):
	synced: int = 0
	pending: int = 0
	syncing: int = 0
	failed: int = 0


class ProjectSyncOverviewResponse(BaseModel):
	project_id: str
	project_name: str
	status: str
	total_completed_jobs: int = 0
	by_engine: Dict[str, SyncOverviewCountsResponse] = Field(default_factory=dict)


class SyncOverviewResponse(BaseModel):
	total_projects: int = 0
	total_completed_jobs: int = 0
	by_engine: Dict[str, SyncOverviewCountsResponse] = Field(default_factory=dict)
	projects: List[ProjectSyncOverviewResponse] = Field(default_factory=list)


class OlapEngineDomainResponse(BaseModel):
	active_engine_id: str
	sync_auto: bool
	sync_batch_size: int
	stale_sync_timeout_minutes: int
	clickhouse: ClickHouseConfigViewResponse
	engines: List[StorageEngineOptionResponse] = Field(default_factory=list)
	sync_overview: SyncOverviewResponse = Field(default_factory=SyncOverviewResponse)


class GraphEngineDomainResponse(BaseModel):
	active_engine_id: str
	sync_auto: bool
	sync_batch_size: int
	stale_sync_timeout_minutes: int
	cache_max_entries: int
	cache_ttl_seconds: int
	buffer_pool_mb: int
	super_node_degree: int
	apache_age: ApacheAgeConfigViewResponse
	engines: List[StorageEngineOptionResponse] = Field(default_factory=list)
	sync_overview: SyncOverviewResponse = Field(default_factory=SyncOverviewResponse)


class DeploymentInfoResponse(BaseModel):
	dispatch_backend: str
	auth_mode: str
	has_encryption_key: bool
	client_server_recommended: bool


class StorageEnginesConfigResponse(BaseModel):
	olap: OlapEngineDomainResponse
	graph: GraphEngineDomainResponse
	maintenance: MaintenanceStatusResponse
	deployment: DeploymentInfoResponse
