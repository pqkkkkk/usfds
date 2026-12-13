"""Core acceptance & unit tests for Storage Engine configuration and Maintenance Mode migration (ISS-074)."""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

import pytest

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, GraphSyncStatus, OlapSyncStatus, ProjectStatus
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.entities.system import Project
from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.storage_engine_config import (
	ActiveWorkloadSummary,
	MaintenanceState,
	MaintenanceStatus,
	StorageEngineDomain,
)
from usfds_core.repositories.base_graph_sync_repo import IGraphSyncRepository
from usfds_core.repositories.base_olap_sync_repo import IOlapSyncRepository
from usfds_core.repositories.base_system_settings_repo import ISystemSettingsRepository
from usfds_core.services.data_management.ingestion_ports import ISecretCipher
from usfds_core.services.insight_report.olap_ports import AnalyticEngineRegistry, IAnalyticEngineProvider
from usfds_core.services.investigation.graph_ports import (
	GraphEngineRegistry,
	GraphEngineStatus,
	GraphQueryContext,
	GraphSnapshotInfo,
	GraphSyncBatch,
	GraphSyncStats,
	IGraphEngineProvider,
	IGraphFactSource,
)
from usfds_core.services.investigation.graph_sync_service import GraphSyncService
from usfds_core.services.system.storage_engine_ports import (
	EngineConnectionTestResult,
	IActiveWorkloadInspector,
	IStorageEngineRuntimeResolver,
)
from usfds_core.services.system.storage_engine_service import (
	StorageEngineConfigService,
	StorageMigrationService,
)


class _StubSecretCipher(ISecretCipher):
	def encrypt(self, secret: Dict[str, Any]) -> str:
		import json
		return "enc:" + json.dumps(secret, sort_keys=True)

	def decrypt(self, token: str) -> Dict[str, Any]:
		import json
		if not str(token).startswith("enc:"):
			raise ValueError("invalid token")
		return json.loads(str(token)[4:])


class _MemSettingsRepo(ISystemSettingsRepository):
	def __init__(self) -> None:
		self._rows: Dict[str, SystemSetting] = {}

	def get(self, setting_key: str) -> Optional[SystemSetting]:
		return self._rows.get(setting_key)

	def list_by_category(self, category: Optional[str] = None) -> List[SystemSetting]:
		rows = list(self._rows.values())
		if category is not None:
			rows = [r for r in rows if r.category == category]
		return rows

	def upsert(self, setting: SystemSetting) -> SystemSetting:
		self._rows[setting.setting_key] = setting
		return setting


class _MemOlapSyncRepo(IOlapSyncRepository):
	def __init__(self) -> None:
		self._rows: Dict[tuple, OlapSyncRecord] = {}

	def upsert(self, record: OlapSyncRecord) -> OlapSyncRecord:
		key = (record.project_id, record.engine_id, record.detection_job_id)
		self._rows[key] = record
		return record

	def get_by_project_engine_job(self, project_id: UUID, engine_id: str, detection_job_id: UUID) -> Optional[OlapSyncRecord]:
		return self._rows.get((project_id, engine_id, detection_job_id))

	def list_by_project(self, project_id: UUID, engine_id: Optional[str] = None) -> List[OlapSyncRecord]:
		return [
			r for r in self._rows.values()
			if r.project_id == project_id and (engine_id is None or r.engine_id == engine_id)
		]

	def list_by_engine(self, engine_id: str) -> List[OlapSyncRecord]:
		return [r for r in self._rows.values() if r.engine_id == engine_id]

	def fail_stale_syncing(self, engine_id: Optional[str], older_than: datetime, error_message: str) -> int:
		cnt = 0
		for rec in self._rows.values():
			if (engine_id is None or rec.engine_id == engine_id) and rec.status == OlapSyncStatus.SYNCING and rec.updated_at < older_than:
				rec.status = OlapSyncStatus.FAILED
				rec.error_message = error_message
				cnt += 1
		return cnt

	def delete_by_project(self, project_id: UUID, engine_id: Optional[str] = None) -> int:
		keys = [k for k in self._rows if k[0] == project_id and (engine_id is None or k[1] == engine_id)]
		for k in keys:
			del self._rows[k]
		return len(keys)


class _MemGraphSyncRepo(IGraphSyncRepository):
	def __init__(self) -> None:
		self._rows: Dict[tuple, GraphSyncRecord] = {}

	def get_by_key(self, project_id: UUID, engine_id: str, detection_job_id: UUID) -> Optional[GraphSyncRecord]:
		return self._rows.get((project_id, engine_id, detection_job_id))

	def list_by_project(self, project_id: UUID, engine_id: Optional[str] = None) -> List[GraphSyncRecord]:
		return [
			r for r in self._rows.values()
			if r.project_id == project_id and (engine_id is None or r.engine_id == engine_id)
		]

	def list_by_engine(self, engine_id: str) -> List[GraphSyncRecord]:
		return [r for r in self._rows.values() if r.engine_id == engine_id]

	def fail_stale_syncing(self, engine_id: Optional[str], older_than: datetime, error_message: str) -> int:
		cnt = 0
		for rec in self._rows.values():
			if (engine_id is None or rec.engine_id == engine_id) and rec.status == GraphSyncStatus.SYNCING and rec.updated_at < older_than:
				rec.status = GraphSyncStatus.FAILED
				rec.error_message = error_message
				cnt += 1
		return cnt

	def upsert(self, record: GraphSyncRecord) -> GraphSyncRecord:
		self._rows[(record.project_id, record.engine_id, record.detection_job_id)] = record
		return record

	def delete_by_project(self, project_id: UUID, engine_id: Optional[str] = None) -> int:
		keys = [k for k in self._rows if k[0] == project_id and (engine_id is None or k[1] == engine_id)]
		for k in keys:
			del self._rows[k]
		return len(keys)


class _StubWorkloadInspector(IActiveWorkloadInspector):
	def __init__(self) -> None:
		self.summary = ActiveWorkloadSummary()

	def get_active_workloads(self) -> ActiveWorkloadSummary:
		return self.summary


class _FakeOlapProvider(IAnalyticEngineProvider):
	def __init__(self, eid: str, requires_sync: bool = False) -> None:
		self._id = eid
		self._requires_sync = requires_sync

	@property
	def engine_id(self) -> str:
		return self._id

	@property
	def display_name(self) -> str:
		return self._id.upper()

	@property
	def requires_sync(self) -> bool:
		return self._requires_sync

	def is_available(self):
		return True, None

	def ensure_schema(self) -> None:
		return None

	def sync_job_facts(self, job, file_storage) -> int:
		return 10

	def purge_project(self, project_id: UUID) -> None:
		return None

	def open_query_session(self, project_id, jobs, cases, label_source="VERIFIED_WITH_DATASET_FALLBACK", date_from=None, date_to=None):
		raise NotImplementedError


class _FakeGraphProvider(IGraphEngineProvider):
	def __init__(self, eid: str = "apache_age", requires_sync: bool = True) -> None:
		self._id = eid
		self._requires_sync = requires_sync
		self.purged_projects: list[UUID] = []
		self.synced_batches: list[GraphSyncBatch] = []

	@property
	def engine_id(self) -> str:
		return self._id

	@property
	def display_name(self) -> str:
		return "Fake Graph"

	@property
	def requires_sync(self) -> bool:
		return self._requires_sync

	def is_available(self):
		return True, None

	def health_check(self) -> GraphEngineStatus:
		return GraphEngineStatus(engine_id=self._id, display_name=self.display_name, requires_sync=self._requires_sync, available=True)

	def ensure_schema(self) -> None:
		return None

	def sync_batch(self, batch: GraphSyncBatch) -> GraphSyncStats:
		self.synced_batches.append(batch)
		return GraphSyncStats(nodes_synced=len(batch.users), edges_synced=len(batch.edges))

	def purge_project(self, project_id: UUID) -> None:
		self.purged_projects.append(project_id)

	def prepare_query(self, ctx: GraphQueryContext) -> GraphSnapshotInfo:
		return GraphSnapshotInfo(available=True)

	def query_hub_candidates(self, ctx: GraphQueryContext, limit: int):
		return []

	def query_node(self, ctx: GraphQueryContext, entity_type: str, entity_value: str):
		return None

	def query_1hop_from_user(self, ctx: GraphQueryContext, user_id: str, allowed_types):
		return [], []

	def query_1hop_from_secondary(self, ctx: GraphQueryContext, entity_type: str, entity_value: str):
		return [], []

	def query_secondary_users_risk(self, ctx: GraphQueryContext, entity_type: str, entity_value: str):
		return []


class _FakeFactSource(IGraphFactSource):
	def __init__(self) -> None:
		self.extract_calls: list[tuple[UUID, Optional[UUID]]] = []

	def sync_missing_jobs(self, jobs) -> None:
		return None

	def extract_sync_batch(self, project_id: UUID, jobs, target_job_id: Optional[UUID] = None, artifact_path=None, days: int = 0) -> GraphSyncBatch:
		self.extract_calls.append((project_id, target_job_id))
		return GraphSyncBatch(project_id=project_id, source_fingerprint=f"fp:{target_job_id}")

	def query_edge_transactions(self, project_id, jobs, user_id, entity_type, entity_value, days=90, limit=100, artifact_path=None):
		return True, None, 0, []


class _StubRuntimeResolver(IStorageEngineRuntimeResolver):
	def __init__(self) -> None:
		self._olap = AnalyticEngineRegistry()
		self._olap.register(_FakeOlapProvider("duckdb", requires_sync=False))
		self._olap.register(_FakeOlapProvider("clickhouse", requires_sync=True))
		self._graph = GraphEngineRegistry()
		self._graph.register(_FakeGraphProvider("ladybug", requires_sync=False))
		self._graph.register(_FakeGraphProvider("apache_age", requires_sync=True))

	def get_olap_env_defaults(self):
		from usfds_core.domain.schemas.storage_engine_config import OlapStorageSettings
		return OlapStorageSettings()

	def get_graph_env_defaults(self):
		from usfds_core.domain.schemas.storage_engine_config import GraphStorageSettings
		return GraphStorageSettings()

	def has_env_clickhouse_secret(self) -> bool:
		return False

	def has_env_age_secret(self) -> bool:
		return False

	def get_masked_env_age_url(self) -> Optional[str]:
		return None

	def get_deployment_info(self) -> Dict[str, Any]:
		return {"dispatch_backend": "queue", "auth_mode": "required", "has_encryption_key": True}

	def validate_engine_target(self, domain, engine_id, settings_dict, secret_patch=None) -> None:
		if engine_id not in ("duckdb", "clickhouse", "ladybug", "apache_age"):
			raise ValueError(f"Unknown engine {engine_id}")

	def build_olap_registry(self, olap_settings=None) -> AnalyticEngineRegistry:
		return self._olap

	def build_graph_registry(self, graph_settings=None) -> GraphEngineRegistry:
		return self._graph

	def test_engine_connection(self, domain, engine_id, settings_dict, plain_secrets=None) -> EngineConnectionTestResult:
		return EngineConnectionTestResult(ok=True, engine_id=engine_id, domain=domain.value, message="OK", latency_ms=1)


class _StubProjectRepo:
	def __init__(self, projects: List[Project]) -> None:
		self._projects = projects

	def list_all(self, user_id=None, status=None, search=None, include_archived: bool = False):
		if include_archived:
			return list(self._projects)
		return [p for p in self._projects if p.status != ProjectStatus.ARCHIVED]


class _StubDetectionJobRepo:
	def __init__(self, jobs: List[DetectionJob]) -> None:
		self._jobs = jobs

	def get_by_id(self, job_id: UUID) -> Optional[DetectionJob]:
		return next((j for j in self._jobs if j.job_id == job_id), None)

	def list_by_project(self, project_id: UUID) -> List[DetectionJob]:
		return [j for j in self._jobs if j.project_id == project_id]


def test_graph_full_rebuild_processes_jobs_individually_not_single_batch():
	"""ISS-074 / INV-007: full_rebuild purges project once and processes each completed DetectionJob individually (never target_job_id=None)."""
	project_id = uuid4()
	now = datetime(2026, 12, 12, tzinfo=timezone.utc)
	jobs = [
		DetectionJob(
			job_id=uuid4(),
			project_id=project_id,
			job_name=f"scan-{i}",
			output_path=f"datasets/{project_id}/inferences/{i}/predictions.parquet",
			score_threshold=0.5,
			status=DetectionJobStatus.COMPLETED,
			created_at=now + timedelta(minutes=i),
		)
		for i in range(3)
	]

	engine = _FakeGraphProvider(eid="apache_age", requires_sync=True)
	fact_source = _FakeFactSource()
	results, _, _ = GraphSyncService.execute_sync_io(
		engine=engine,
		fact_source=fact_source,
		project_id=project_id,
		completed_jobs=jobs,
		mode="full_rebuild",
		target_jobs=jobs,
	)

	assert engine.purged_projects == [project_id]
	assert len(results) == 3
	assert len(fact_source.extract_calls) == 3
	assert all(target_id is not None for _, target_id in fact_source.extract_calls)
	assert [target_id for _, target_id in fact_source.extract_calls] == [j.job_id for j in jobs]


def test_storage_engine_service_rejects_direct_active_engine_switch_and_enforces_state_machine():
	"""ISS-074: Direct active_engine_id update via config endpoint is rejected; migration state machine drains, migrates, handles failure/retry/cancel, and promotes atomically."""
	settings_repo = _MemSettingsRepo()
	olap_repo = _MemOlapSyncRepo()
	graph_repo = _MemGraphSyncRepo()
	resolver = _StubRuntimeResolver()
	cipher = _StubSecretCipher()
	inspector = _StubWorkloadInspector()

	proj_active = Project(project_id=uuid4(), user_id=uuid4(), project_name="Active", status=ProjectStatus.ACTIVE)
	proj_archived = Project(project_id=uuid4(), user_id=uuid4(), project_name="Archived", status=ProjectStatus.ARCHIVED)
	job1 = DetectionJob(
		job_id=uuid4(),
		project_id=proj_active.project_id,
		job_name="j1",
		output_path="datasets/p1/j1.parquet",
		status=DetectionJobStatus.COMPLETED,
	)
	job2 = DetectionJob(
		job_id=uuid4(),
		project_id=proj_archived.project_id,
		job_name="j2",
		output_path="datasets/p2/j2.parquet",
		status=DetectionJobStatus.COMPLETED,
	)
	proj_repo = _StubProjectRepo([proj_active, proj_archived])
	job_repo = _StubDetectionJobRepo([job1, job2])

	config_svc = StorageEngineConfigService(settings_repo=settings_repo, runtime_resolver=resolver, secret_cipher=cipher)
	mig_svc = StorageMigrationService(
		config_service=config_svc,
		settings_repo=settings_repo,
		runtime_resolver=resolver,
		secret_cipher=cipher,
		olap_sync_repo=olap_repo,
		graph_sync_repo=graph_repo,
		project_repo=proj_repo,
		detection_job_repo=job_repo,
		workload_inspector=inspector,
	)

	# 1. Direct active_engine_id mutation is forbidden in update_config
	with pytest.raises(ValueError, match="migrate"):
		config_svc.update_config(
			StorageEngineDomain.OLAP,
			{"active_engine_id": "clickhouse"},
		)

	# 2. Start migration while an active workload is running -> enters DRAINING
	inspector.summary = ActiveWorkloadSummary(training_runs=1)
	state = mig_svc.start_migration(
		domain=StorageEngineDomain.OLAP,
		target_engine_id="clickhouse",
		config_patch={"clickhouse": {"host": "ch.internal", "port": 8123}},
		secret_patch={"password": "ch-secret"},
		sync_mode="full_rebuild",
		include_archived=True,
		actor_username="admin",
	)
	assert state.status == MaintenanceStatus.DRAINING
	assert state.source_engine_id == "duckdb"
	assert state.target_engine_id == "clickhouse"
	assert config_svc.get_olap_settings().active_engine_id == "duckdb"

	# Public dict must never expose staged_config or encrypted_secret
	pub = state.to_public_dict(inspector.summary)
	assert "staged_config" not in pub
	assert "ch-secret" not in str(pub)

	# Concurrent migrate or config edit while active -> 409 ResourceConflictError
	with pytest.raises(ResourceConflictError):
		mig_svc.start_migration(domain=StorageEngineDomain.GRAPH, target_engine_id="apache_age")
	with pytest.raises(ResourceConflictError):
		config_svc.update_config(StorageEngineDomain.OLAP, {"sync_batch_size": 10000})

	# While active workload > 0, drain does not dispatch yet
	plan_waiting = mig_svc.evaluate_drain_and_plan()
	assert plan_waiting.action == "WAIT"
	assert config_svc.get_maintenance_state().status == MaintenanceStatus.DRAINING

	# Drain finishes -> MIGRATING, includes both active and archived project jobs
	inspector.summary = ActiveWorkloadSummary()
	plan_dispatch = mig_svc.evaluate_drain_and_plan()
	assert plan_dispatch.action == "DISPATCH"
	assert len(plan_dispatch.jobs) == 2
	assert config_svc.get_maintenance_state().status == MaintenanceStatus.MIGRATING

	# Simulate 1 job FAILED, 1 job SYNCED -> FAILED, keeps old active engine
	olap_repo.upsert(OlapSyncRecord(project_id=proj_active.project_id, engine_id="clickhouse", detection_job_id=job1.job_id, status=OlapSyncStatus.SYNCED, records_synced=10))
	olap_repo.upsert(OlapSyncRecord(project_id=proj_archived.project_id, engine_id="clickhouse", detection_job_id=job2.job_id, status=OlapSyncStatus.FAILED, error_message="boom"))
	after_fail = mig_svc.reconcile_migrating_progress()
	assert after_fail.status == MaintenanceStatus.FAILED
	assert config_svc.get_olap_settings().active_engine_id == "duckdb"

	# Retry re-queues ONLY the failed job and rotates migration_id to fence stale Phase-2 workers
	orig_migration_id = after_fail.migration_id
	retry_plan = mig_svc.retry_migration()
	assert retry_plan.action == "DISPATCH"
	assert retry_plan.state.migration_id and retry_plan.state.migration_id != orig_migration_id
	assert [ref[1] for ref in retry_plan.jobs] == [job2.job_id]
	assert config_svc.get_maintenance_state().status == MaintenanceStatus.MIGRATING

	# Second job succeeds -> cutover promotes clickhouse and returns to IDLE
	olap_repo.upsert(OlapSyncRecord(project_id=proj_archived.project_id, engine_id="clickhouse", detection_job_id=job2.job_id, status=OlapSyncStatus.SYNCED, records_synced=5))
	final_state = mig_svc.reconcile_migrating_progress()
	assert final_state.status == MaintenanceStatus.IDLE
	assert final_state.staged_config is None
	assert config_svc.get_olap_settings().active_engine_id == "clickhouse"
	assert config_svc.get_olap_settings().clickhouse.host == "ch.internal"

	# 3. Cancel from DRAINING drops staged config and keeps active engine
	inspector.summary = ActiveWorkloadSummary(detection_jobs=1)
	mig_svc.start_migration(domain=StorageEngineDomain.OLAP, target_engine_id="duckdb")
	cancelled = mig_svc.cancel_migration()
	assert cancelled.status == MaintenanceStatus.IDLE
	assert cancelled.staged_config is None
	assert config_svc.get_olap_settings().active_engine_id == "clickhouse"


def test_storage_migration_cancel_from_migrating_rejects_syncing_retry_and_scrubs_dsn():
	"""ISS-074 / INV-004 / INV-008: Cancel works from MIGRATING, retry rejects active SYNCING, and DSN secrets are scrubbed."""
	from usfds_core.domain.schemas.storage_engine_config import sanitize_error_message

	assert "SecretPW" not in sanitize_error_message("FATAL postgresql+psycopg://admin:SecretPW@pg:5432/db down")
	assert "postgresql+psycopg://***@pg:5432/db" in sanitize_error_message(
		"FATAL postgresql+psycopg://admin:SecretPW@pg:5432/db down"
	)
	assert "onlypw" not in sanitize_error_message("postgresql://:onlypw@pg:5432/db")

	settings_repo = _MemSettingsRepo()
	olap_repo = _MemOlapSyncRepo()
	graph_repo = _MemGraphSyncRepo()
	resolver = _StubRuntimeResolver()
	cipher = _StubSecretCipher()
	inspector = _StubWorkloadInspector()

	proj = Project(project_id=uuid4(), user_id=uuid4(), project_name="Mig Guard", status=ProjectStatus.ACTIVE)
	job = DetectionJob(
		job_id=uuid4(),
		project_id=proj.project_id,
		job_name="j-mig",
		output_path="datasets/p/j.parquet",
		status=DetectionJobStatus.COMPLETED,
	)
	config_svc = StorageEngineConfigService(settings_repo=settings_repo, runtime_resolver=resolver, secret_cipher=cipher)
	mig_svc = StorageMigrationService(
		config_service=config_svc,
		settings_repo=settings_repo,
		runtime_resolver=resolver,
		secret_cipher=cipher,
		olap_sync_repo=olap_repo,
		graph_sync_repo=graph_repo,
		project_repo=_StubProjectRepo([proj]),
		detection_job_repo=_StubDetectionJobRepo([job]),
		workload_inspector=inspector,
	)

	mig_svc.start_migration(domain=StorageEngineDomain.OLAP, target_engine_id="clickhouse")
	plan = mig_svc.evaluate_drain_and_plan()
	assert plan.state.status == MaintenanceStatus.MIGRATING

	# Simulate FAILED maintenance while another job is still SYNCING -> retry raises 409 conflict
	mig_svc.fail_migration("partial failure postgresql://u:TopSecret@ch.internal/db")
	st_failed = config_svc.get_maintenance_state()
	assert "TopSecret" not in (st_failed.error_message or "")
	olap_repo.upsert(
		OlapSyncRecord(
			project_id=proj.project_id,
			engine_id="clickhouse",
			detection_job_id=job.job_id,
			status=OlapSyncStatus.SYNCING,
		)
	)
	with pytest.raises(ResourceConflictError, match="SYNCING"):
		mig_svc.retry_migration()

	# Cancel from MIGRATING clears staged config and restores IDLE on old engine
	olap_repo.upsert(
		OlapSyncRecord(
			project_id=proj.project_id,
			engine_id="clickhouse",
			detection_job_id=job.job_id,
			status=OlapSyncStatus.PENDING,
		)
	)
	settings_repo.upsert(
		SystemSetting(
			setting_key="system.maintenance",
			category="system",
			value=st_failed.model_copy(update={"status": MaintenanceStatus.MIGRATING}).model_dump(mode="json"),
		)
	)
	recovered = mig_svc.cancel_migration()
	assert recovered.status == MaintenanceStatus.IDLE
	assert recovered.staged_config is None
	assert config_svc.get_olap_settings().active_engine_id == "duckdb"


def test_drain_waits_on_active_syncing_recovers_stale_and_fences_purge_fail():
	"""ISS-074 / INV-008: Drain waits on active olap/graph SYNCING jobs, recovers stale SYNCING rows first, and fences mark_purge_completed/fail_migration."""
	from datetime import timedelta

	settings_repo = _MemSettingsRepo()
	olap_repo = _MemOlapSyncRepo()
	graph_repo = _MemGraphSyncRepo()
	resolver = _StubRuntimeResolver()
	cipher = _StubSecretCipher()
	inspector = _StubWorkloadInspector()

	proj = Project(project_id=uuid4(), user_id=uuid4(), project_name="Drain Sync Guard", status=ProjectStatus.ACTIVE)
	job = DetectionJob(
		job_id=uuid4(),
		project_id=proj.project_id,
		job_name="j-sync",
		output_path="datasets/p/j.parquet",
		status=DetectionJobStatus.COMPLETED,
	)
	config_svc = StorageEngineConfigService(settings_repo=settings_repo, runtime_resolver=resolver, secret_cipher=cipher)
	mig_svc = StorageMigrationService(
		config_service=config_svc,
		settings_repo=settings_repo,
		runtime_resolver=resolver,
		secret_cipher=cipher,
		olap_sync_repo=olap_repo,
		graph_sync_repo=graph_repo,
		project_repo=_StubProjectRepo([proj]),
		detection_job_repo=_StubDetectionJobRepo([job]),
		workload_inspector=inspector,
	)

	# 1. Start migration while stale SYNCING workloads exist -> DRAINING recovers stale SYNCING rows before inspecting workloads
	stale_ts = datetime.now(timezone.utc) - timedelta(hours=2)
	olap_repo.upsert(
		OlapSyncRecord(
			project_id=proj.project_id,
			engine_id="clickhouse",
			detection_job_id=job.job_id,
			status=OlapSyncStatus.SYNCING,
			updated_at=stale_ts,
		)
	)
	graph_repo.upsert(
		GraphSyncRecord(
			project_id=proj.project_id,
			engine_id="apache_age",
			detection_job_id=job.job_id,
			status=GraphSyncStatus.SYNCING,
			updated_at=stale_ts,
		)
	)
	mig_svc.start_migration(
		domain=StorageEngineDomain.OLAP,
		target_engine_id="clickhouse",
		sync_mode="full_rebuild",
	)

	inspector.summary = ActiveWorkloadSummary(olap_sync_jobs=1)
	assert inspector.summary.total == 1
	assert mig_svc.evaluate_drain_and_plan().action == "WAIT"
	# Stale SYNCING rows were recovered across all engines before inspecting workloads
	assert olap_repo.get_by_project_engine_job(proj.project_id, "clickhouse", job.job_id).status == OlapSyncStatus.FAILED
	assert graph_repo.get_by_key(proj.project_id, "apache_age", job.job_id).status == GraphSyncStatus.FAILED

	inspector.summary = ActiveWorkloadSummary(graph_sync_jobs=1)
	assert inspector.summary.total == 1
	assert mig_svc.evaluate_drain_and_plan().action == "WAIT"

	# 2. Drain clears -> enters MIGRATING; mismatched expected_migration_id must be a no-op
	inspector.summary = ActiveWorkloadSummary()
	plan = mig_svc.evaluate_drain_and_plan()
	assert plan.action == "DISPATCH"
	real_mig_id = plan.state.migration_id
	assert plan.state.purge_completed is False

	ignored_purge = mig_svc.mark_purge_completed(expected_migration_id="wrong-mig-id")
	assert ignored_purge.purge_completed is False
	ignored_fail = mig_svc.fail_migration("stale error", expected_migration_id="wrong-mig-id")
	assert ignored_fail.status == MaintenanceStatus.MIGRATING

	# Valid migration_id updates purge_completed and fail_migration normally
	ok_purge = mig_svc.mark_purge_completed(expected_migration_id=real_mig_id)
	assert ok_purge.purge_completed is True
	ok_fail = mig_svc.fail_migration("real error", expected_migration_id=real_mig_id)
	assert ok_fail.status == MaintenanceStatus.FAILED

