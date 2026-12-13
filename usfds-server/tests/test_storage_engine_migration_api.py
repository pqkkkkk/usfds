"""M3 acceptance tests for Storage Engine Admin APIs, RBAC, Maintenance Mode middleware, Poller orchestration, Retry/Cancel, and async /reports/sync (ISS-074)."""
import io
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pyarrow as pa
import pyarrow.parquet as pq

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import (
	DetectionJobStatus,
	OlapSyncStatus,
	ProjectStatus,
	TrainingRunStatus,
	UserStatus,
)
from usfds_core.domain.entities.model import TrainingRun
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database import (
	SqlOlapSyncRepository,
	SqlUserRepository,
	SqliteDetectionJobRepository,
	SqliteProjectRepository,
	SqliteTrainingRunRepository,
	session_scope,
)
from usfds_infra.graph.apache_age_engine import ApacheAgeGraphEngine
from usfds_infra.job_queue import JOB_OLAP_SYNC, QUEUE_ANALYTICS
from usfds_infra.security import PasswordHasher


class _FakeQueryResult:
	def __init__(self, result_rows=None):
		self.result_rows = result_rows or []


class _FakeClickHouseState:
	def __init__(self) -> None:
		self.commands: list[str] = []
		self.inserts: list[tuple[str, int]] = []
		self.fail_on_sync = False
		self.fail_on_purge = False


class _FakeClickHouseClient:
	def __init__(self, state: _FakeClickHouseState) -> None:
		self.state = state

	def command(self, sql: str, parameters: dict | None = None) -> None:
		if self.state.fail_on_purge and "DELETE" in sql.upper():
			raise ConnectionError("ClickHouse purge outage https://ch:PurgeSecret@ch.internal:8123/usfds")
		self.state.commands.append(sql)

	def insert(self, table: str, data: list, column_names: list[str] | None = None) -> None:
		if self.state.fail_on_sync:
			raise ConnectionError("ClickHouse insert outage")
		self.state.inserts.append((table, len(data)))

	def query(self, sql: str, parameters: dict | None = None) -> _FakeQueryResult:
		return _FakeQueryResult([(1,)])

	def close(self) -> None:
		return None


class _FakeAgeCursor:
	def __init__(self, fail_write: bool = False) -> None:
		self.fail_write = fail_write
		self._rows: list[tuple[Any, ...]] = []

	def __enter__(self):
		return self

	def __exit__(self, exc_type, exc, tb):
		return False

	def execute(self, sql: str, params: Any = None):
		if "pg_extension" in sql or "ag_catalog.ag_graph" in sql:
			self._rows = [(1,)]
			return self
		if self.fail_write and ("cypher(" in sql or "MERGE" in sql or "DETACH DELETE" in sql):
			raise ConnectionError("Apache AGE write outage")
		self._rows = [("1",)]
		return self

	def fetchall(self):
		return list(self._rows)

	def fetchone(self):
		return self._rows[0] if self._rows else None


class _FakeAgeConnection:
	def __init__(self, fail_write: bool = False) -> None:
		self.fail_write = fail_write

	def cursor(self):
		return _FakeAgeCursor(fail_write=self.fail_write)

	def commit(self):
		return None

	def rollback(self):
		return None

	def close(self):
		return None


def _write_predictions_parquet(storage, rel_path: str) -> None:
	table = pa.table(
		{
			"event_id": ["EV-1", "EV-2"],
			"user_id": ["U-1", "U-2"],
			"timestamp": ["2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z"],
			"amount": [100.0, 200.0],
			"model_score": [0.91, 0.2],
			"rule_action": ["ALLOW", "ALLOW"],
			"final_action": ["REVIEW", "ALLOW"],
			"triggered_rules": ['["R1"]', "[]"],
			"label": [1, 0],
			"device_id": ["DEV-1", "DEV-2"],
			"ip_address": ["10.0.0.1", "10.0.0.2"],
			"card_id": ["CARD-1", "CARD-2"],
			"merchant_id": ["M-1", "M-2"],
		}
	)
	buf = io.BytesIO()
	pq.write_table(table, buf)
	storage.save_bytes(rel_path, buf.getvalue())


def _patch_fake_clickhouse(monkeypatch, state: _FakeClickHouseState) -> None:
	fake_mod = SimpleNamespace(get_client=lambda **_kw: _FakeClickHouseClient(state))
	monkeypatch.setattr("importlib.util.find_spec", lambda name: object() if name == "clickhouse_connect" else None)
	monkeypatch.setattr("importlib.import_module", lambda name: fake_mod if name == "clickhouse_connect" else None)


def test_storage_engine_admin_endpoints_enforce_rbac_and_never_leak_secrets(server_settings, monkeypatch):
	"""ISS-074 / INV-001..004: Admin routes require system_metadata:manage, /maintenance-status allows authenticated users, secrets are encrypted write-only."""
	from usfds_server import dependencies
	from usfds_server.api import app

	fernet_key = Fernet.generate_key().decode()
	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "credentials_encryption_key", fernet_key)
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as tc:
		# Seed a regular non-admin user with no system_metadata:manage permission
		viewer_id = uuid4()
		with session_scope(dependencies._session_factory) as s:
			SqlUserRepository(s).save(
				User(
					user_id=viewer_id,
					username="analyst_user",
					email="analyst@usfds.local",
					password_hash=PasswordHasher().hash("AnalystPass123!"),
					status=UserStatus.ACTIVE,
				)
			)

		# 1. Unauthenticated -> 401
		assert tc.get("/api/v1/system-metadata/storage-engines/config").status_code == 401
		assert tc.get("/api/v1/system-metadata/maintenance-status").status_code == 401

		# Login both users
		user_token = tc.post(
			"/api/v1/auth/login",
			json={"username": "analyst_user", "password": "AnalystPass123!"},
		).json()["data"]["access_token"]
		admin_token = tc.post(
			"/api/v1/auth/login",
			json={"username": "admin", "password": "AdminPass123!"},
		).json()["data"]["access_token"]

		user_headers = {"Authorization": f"Bearer {user_token}"}
		admin_headers = {"Authorization": f"Bearer {admin_token}"}

		# 2. Regular user -> 200 on /maintenance-status, 403 on all /storage-engines/*
		m_resp = tc.get("/api/v1/system-metadata/maintenance-status", headers=user_headers)
		assert m_resp.status_code == 200
		assert m_resp.json()["data"]["status"] == "IDLE"
		assert "staged_config" not in m_resp.text

		for method, path, body in (
			("GET", "/api/v1/system-metadata/storage-engines/config", None),
			("PATCH", "/api/v1/system-metadata/storage-engines/config", {"domain": "olap", "config": {"sync_batch_size": 1000}}),
			("POST", "/api/v1/system-metadata/storage-engines/test-connection", {"domain": "olap", "engine_id": "duckdb"}),
			("POST", "/api/v1/system-metadata/storage-engines/migrate", {"domain": "olap", "target_engine_id": "duckdb"}),
			("POST", "/api/v1/system-metadata/storage-engines/maintenance/retry", None),
			("POST", "/api/v1/system-metadata/storage-engines/maintenance/cancel", None),
		):
			resp = tc.request(method, path, json=body, headers=user_headers)
			assert resp.status_code == 403, f"Expected 403 on {method} {path}, got {resp.status_code}"

		# 3. Admin updates ClickHouse password & Apache AGE custom db_url -> secrets never leaked back
		patch_olap = tc.patch(
			"/api/v1/system-metadata/storage-engines/config",
			json={
				"domain": "olap",
				"config": {"clickhouse": {"host": "ch.internal", "port": 8123, "username": "ch_adm"}},
				"secret": {"password": "TopSecretCH#99"},
			},
			headers=admin_headers,
		)
		assert patch_olap.status_code == 200, patch_olap.text

		patch_graph = tc.patch(
			"/api/v1/system-metadata/storage-engines/config",
			json={
				"domain": "graph",
				"config": {"apache_age": {"graph_name": "fraud_graph", "use_primary_db": False}},
				"secret": {"db_url": "postgresql+psycopg://age:TopSecretAGE#99@pg.internal:5432/graphdb"},
			},
			headers=admin_headers,
		)
		assert patch_graph.status_code == 200, patch_graph.text

		cfg_resp = tc.get("/api/v1/system-metadata/storage-engines/config", headers=admin_headers)
		assert cfg_resp.status_code == 200
		cfg_text = cfg_resp.text
		cfg_data = cfg_resp.json()["data"]
		assert cfg_data["olap"]["clickhouse"]["has_secret"] is True
		assert cfg_data["graph"]["apache_age"]["has_secret"] is True
		assert "***" in (cfg_data["graph"]["apache_age"]["masked_db_url"] or "")
		assert "TopSecretCH#99" not in cfg_text
		assert "TopSecretAGE#99" not in cfg_text

		# Regular user /maintenance-status still contains zero secret leakage
		m2 = tc.get("/api/v1/system-metadata/maintenance-status", headers=user_headers)
		assert "TopSecretCH#99" not in m2.text
		assert "TopSecretAGE#99" not in m2.text


def test_maintenance_mode_drains_active_jobs_blocks_business_routes_and_completes_cutover(
	client_queue_mode, server_settings, monkeypatch
):
	"""ISS-074 / INV-008: Migrate -> DRAINING (503 business routes, pollers paused) -> drain finishes -> MIGRATING (active+archived jobs) -> cutover IDLE."""
	from usfds_server import dependencies
	from usfds_server.providers.ingestion import get_ingestion_runtime, ingestion_job_queue
	from usfds_server.services.feedback_poller import LabelFeedbackPoller
	from usfds_server.services.ingestion_scheduler import IngestionSchedulerPoller
	from usfds_server.services.migration_poller import StorageMigrationPoller

	ch_state = _FakeClickHouseState()
	_patch_fake_clickhouse(monkeypatch, ch_state)
	monkeypatch.setattr(server_settings, "credentials_encryption_key", Fernet.generate_key().decode())

	storage = dependencies.get_storage()
	run_id = uuid4()
	proj_active = uuid4()
	proj_archived = uuid4()
	job_active = uuid4()
	job_archived = uuid4()

	with session_scope(dependencies._session_factory) as s:
		admin = SqlUserRepository(s).get_by_username("admin")
		assert admin is not None
		SqliteProjectRepository(s).save(
			Project(project_id=proj_active, user_id=admin.user_id, project_name="Active Mig Proj", status=ProjectStatus.ACTIVE)
		)
		SqliteProjectRepository(s).save(
			Project(project_id=proj_archived, user_id=admin.user_id, project_name="Archived Mig Proj", status=ProjectStatus.ARCHIVED)
		)
		SqliteTrainingRunRepository(s).save(
			TrainingRun(
				run_id=run_id,
				project_id=proj_active,
				user_id=admin.user_id,
				run_name="In-Flight Training",
				status=TrainingRunStatus.RUNNING,
			)
		)
		for pid, jid, name in (
			(proj_active, job_active, "Active Job"),
			(proj_archived, job_archived, "Archived Job"),
		):
			rel = f"datasets/{pid}/inferences/{jid}/predictions.parquet"
			_write_predictions_parquet(storage, rel)
			SqliteDetectionJobRepository(s).save(
				DetectionJob(
					job_id=jid,
					project_id=pid,
					user_id=admin.user_id,
					job_name=name,
					output_path=rel,
					score_threshold=0.5,
					status=DetectionJobStatus.COMPLETED,
					total_records=2,
				)
			)

	# 1. Admin triggers migration from duckdb -> clickhouse
	mig_resp = client_queue_mode.post(
		"/api/v1/system-metadata/storage-engines/migrate",
		json={
			"domain": "olap",
			"target_engine_id": "clickhouse",
			"config": {"clickhouse": {"host": "ch.internal", "port": 8123}},
			"secret": {"password": "ch-mig-secret"},
			"sync_mode": "full_rebuild",
			"include_archived": True,
		},
	)
	assert mig_resp.status_code == 200, mig_resp.text
	mig_data = mig_resp.json()["data"]
	assert mig_data["status"] == "DRAINING"
	assert mig_data["active_workloads"]["total"] == 1

	# 2. MaintenanceModeMiddleware blocks business routes with 503 + Retry-After, allows auth/admin/health
	blocked = client_queue_mode.post("/api/v1/projects", json={"project_name": "Blocked During Maintenance"})
	assert blocked.status_code == 503
	assert blocked.headers.get("retry-after") == "30"
	assert client_queue_mode.get("/api/v1/system-metadata/maintenance-status").status_code == 200
	assert client_queue_mode.get("/api/v1/system-metadata/storage-engines/config").status_code == 200

	# Background pollers skip ticks during Maintenance Mode
	ing_poller = IngestionSchedulerPoller(
		session_factory_getter=lambda: dependencies._session_factory,
		storage_getter=dependencies.get_storage,
		runtime_getter=get_ingestion_runtime,
		job_queue_getter=ingestion_job_queue,
	)
	fb_poller = LabelFeedbackPoller(
		session_factory_getter=lambda: dependencies._session_factory,
		storage_getter=dependencies.get_storage,
		job_queue_getter=lambda: dependencies.get_job_queue(),
		dispatch_backend_getter=lambda: server_settings.dispatch_backend,
	)
	assert ing_poller.poll_once() == 0
	assert fb_poller.poll_once() == 0

	# 3. Migration poller waits while TrainingRun is RUNNING
	mig_poller = StorageMigrationPoller(
		session_factory_getter=lambda: dependencies._session_factory,
		storage_getter=dependencies.get_storage,
		job_queue_getter=lambda: dependencies.get_job_queue(),
		dispatch_backend_getter=lambda: server_settings.dispatch_backend,
	)
	assert mig_poller.poll_once() == 0
	assert client_queue_mode.get("/api/v1/system-metadata/maintenance-status").json()["data"]["status"] == "DRAINING"

	# 4. Complete TrainingRun -> poller transitions MIGRATING, dispatches 2 OLAP sync jobs (InlineJobQueue runs them), & cuts over to clickhouse/IDLE
	with session_scope(dependencies._session_factory) as s:
		tr_repo = SqliteTrainingRunRepository(s)
		tr = tr_repo.get_by_id(run_id)
		assert tr is not None
		tr.status = TrainingRunStatus.COMPLETED
		tr_repo.save(tr)

	dispatched = mig_poller.poll_once()
	assert dispatched == 2

	# Confirm maintenance completed & cut over to clickhouse
	post_status = client_queue_mode.get("/api/v1/system-metadata/maintenance-status").json()["data"]
	assert post_status["status"] == "IDLE"
	assert post_status["active_olap_engine_id"] == "clickhouse"

	olap_jobs = [j for j in client_queue_mode.job_queue.jobs if j["name"] == JOB_OLAP_SYNC]
	assert len(olap_jobs) == 2
	assert all(j["state"] == "completed" for j in olap_jobs)
	assert all(j["data"].get("allow_archived") is True and j["data"].get("skip_purge") is True for j in olap_jobs)

	with session_scope(dependencies._session_factory) as s:
		olap_repo = SqlOlapSyncRepository(s)
		assert olap_repo.get_by_project_engine_job(proj_active, "clickhouse", job_active).status == OlapSyncStatus.SYNCED
		assert olap_repo.get_by_project_engine_job(proj_archived, "clickhouse", job_archived).status == OlapSyncStatus.SYNCED

	# 5. Business routes unblocked & reports endpoint reflects new active engine
	created = client_queue_mode.post("/api/v1/projects", json={"project_name": "Post-Cutover Proj"})
	assert created.status_code == 201, created.text
	eng_stat = client_queue_mode.get("/api/v1/reports/engine-status", params={"project_id": str(proj_active)})
	assert eng_stat.status_code == 200
	assert eng_stat.json()["data"]["engine_id"] == "clickhouse"
	assert eng_stat.json()["data"]["sync_summary"]["synced_jobs"] == 1


def test_migration_failure_keeps_old_engine_and_supports_retry_and_cancel(
	client_queue_mode, server_settings, monkeypatch
):
	"""ISS-074: Sync failures transition maintenance to FAILED keeping old engine; retry completes cutover; cancel drops staged config cleanly."""
	from usfds_server import dependencies
	from usfds_server.services.migration_poller import StorageMigrationPoller

	ch_state = _FakeClickHouseState()
	_patch_fake_clickhouse(monkeypatch, ch_state)

	storage = dependencies.get_storage()
	project_id = uuid4()
	job_id = uuid4()
	with session_scope(dependencies._session_factory) as s:
		admin = SqlUserRepository(s).get_by_username("admin")
		assert admin is not None
		SqliteProjectRepository(s).save(
			Project(project_id=project_id, user_id=admin.user_id, project_name="Fail Retry Proj")
		)
		rel = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
		_write_predictions_parquet(storage, rel)
		SqliteDetectionJobRepository(s).save(
			DetectionJob(
				job_id=job_id,
				project_id=project_id,
				user_id=admin.user_id,
				job_name="job-1",
				output_path=rel,
				score_threshold=0.5,
				status=DetectionJobStatus.COMPLETED,
				total_records=2,
			)
		)

	mig_poller = StorageMigrationPoller(
		session_factory_getter=lambda: dependencies._session_factory,
		storage_getter=dependencies.get_storage,
		job_queue_getter=lambda: dependencies.get_job_queue(),
		dispatch_backend_getter=lambda: server_settings.dispatch_backend,
	)

	# Scenario A0: full_rebuild fails during purge_project -> DSN scrubbed, then retry re-runs purge_project before syncing
	ch_state.fail_on_purge = True
	assert (
		client_queue_mode.post(
			"/api/v1/system-metadata/storage-engines/migrate",
			json={
				"domain": "olap",
				"target_engine_id": "clickhouse",
				"config": {"clickhouse": {"host": "ch.internal", "port": 8123}},
				"sync_mode": "full_rebuild",
			},
		).status_code
		== 200
	)
	mig_poller.poll_once()

	purge_failed = client_queue_mode.get("/api/v1/system-metadata/maintenance-status").json()["data"]
	assert purge_failed["status"] == "FAILED"
	assert "PurgeSecret" not in (purge_failed["error_message"] or "")
	assert "https://***@ch.internal:8123/usfds" in (purge_failed["error_message"] or "")

	# Heal purge & simulate insert outage on first sync attempt to cover Scenario A too
	ch_state.fail_on_purge = False
	ch_state.fail_on_sync = True
	ch_state.commands.clear()
	retry_after_purge = client_queue_mode.post("/api/v1/system-metadata/storage-engines/maintenance/retry")
	assert retry_after_purge.status_code == 200, retry_after_purge.text
	assert any("DELETE" in sql.upper() for sql in ch_state.commands)

	failed_stat = client_queue_mode.get("/api/v1/system-metadata/maintenance-status").json()["data"]
	assert failed_stat["status"] == "FAILED"
	assert failed_stat["active_olap_engine_id"] == "duckdb"
	assert "ClickHouse insert outage" in (failed_stat["error_message"] or "")

	# Heal engine and call /maintenance/retry -> purge already completed, completes cutover to clickhouse
	ch_state.fail_on_sync = False
	ch_state.commands.clear()
	retry_resp = client_queue_mode.post("/api/v1/system-metadata/storage-engines/maintenance/retry")
	assert retry_resp.status_code == 200, retry_resp.text
	assert not any("DELETE" in sql.upper() for sql in ch_state.commands)
	retry_data = retry_resp.json()["data"]
	assert retry_data["status"] == "IDLE"
	assert retry_data["active_olap_engine_id"] == "clickhouse"

	# Scenario B: Graph migrate to apache_age fails on sync -> /maintenance/cancel keeps ladybug and unlocks server
	class _FailingWriteAge(ApacheAgeGraphEngine):
		def __init__(self, *, db_url, graph_name="usfds_graph", batch_size=500, **_kw):
			super().__init__(
				db_url=db_url,
				graph_name=graph_name,
				batch_size=batch_size,
				connection_factory=lambda _dsn: _FakeAgeConnection(fail_write=True),
			)

	monkeypatch.setattr("usfds_infra.graph.factory.ApacheAgeGraphEngine", _FailingWriteAge)
	g_mig = client_queue_mode.post(
		"/api/v1/system-metadata/storage-engines/migrate",
		json={
			"domain": "graph",
			"target_engine_id": "apache_age",
			"config": {"apache_age": {"use_primary_db": False, "graph_name": "usfds_graph"}},
			"secret": {"db_url": "postgresql+psycopg://age:pw@age.internal:5432/graphdb"},
		},
	)
	assert g_mig.status_code == 200, g_mig.text
	mig_poller.poll_once()

	g_fail = client_queue_mode.get("/api/v1/system-metadata/maintenance-status").json()["data"]
	assert g_fail["status"] == "FAILED"
	assert g_fail["active_graph_engine_id"] == "ladybug"

	cancel_resp = client_queue_mode.post("/api/v1/system-metadata/storage-engines/maintenance/cancel")
	assert cancel_resp.status_code == 200, cancel_resp.text
	cancel_data = cancel_resp.json()["data"]
	assert cancel_data["status"] == "IDLE"
	assert cancel_data["active_graph_engine_id"] == "ladybug"
	assert client_queue_mode.post("/api/v1/projects", json={"project_name": "Post-Cancel Proj"}).status_code == 201


def test_olap_manual_sync_in_queue_mode_returns_queued_without_blocking(
	client_queue_mode, server_settings, monkeypatch
):
	"""ISS-074 / INV-008 / INV-002: Queue-mode POST /api/v1/reports/sync enforces job_id 404 parity, marks PENDING, counts jobs_targeted, and short-circuits requires_sync=False."""
	ch_state = _FakeClickHouseState()
	_patch_fake_clickhouse(monkeypatch, ch_state)
	monkeypatch.setattr(server_settings, "olap_engine", "clickhouse")
	monkeypatch.setattr(server_settings, "clickhouse_host", "ch.internal")

	from usfds_server import dependencies

	project_id = uuid4()
	other_project_id = uuid4()
	job_id = uuid4()
	other_job_id = uuid4()
	with session_scope(dependencies._session_factory) as s:
		admin = SqlUserRepository(s).get_by_username("admin")
		assert admin is not None
		SqliteProjectRepository(s).save(
			Project(project_id=project_id, user_id=admin.user_id, project_name="Async OLAP Sync Proj")
		)
		SqliteProjectRepository(s).save(
			Project(project_id=other_project_id, user_id=admin.user_id, project_name="Other OLAP Sync Proj")
		)
		rel = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
		_write_predictions_parquet(dependencies.get_storage(), rel)
		SqliteDetectionJobRepository(s).save(
			DetectionJob(
				job_id=job_id,
				project_id=project_id,
				user_id=admin.user_id,
				job_name="job-async",
				output_path=rel,
				score_threshold=0.5,
				status=DetectionJobStatus.COMPLETED,
				total_records=2,
			)
		)
		SqliteDetectionJobRepository(s).save(
			DetectionJob(
				job_id=other_job_id,
				project_id=other_project_id,
				user_id=admin.user_id,
				job_name="job-other",
				output_path=f"datasets/{other_project_id}/inferences/{other_job_id}/predictions.parquet",
				score_threshold=0.5,
				status=DetectionJobStatus.COMPLETED,
				total_records=2,
			)
		)

	def _forbid_blocking(*_args, **_kwargs):
		raise AssertionError("POST /api/v1/reports/sync in queue mode must not call enqueue_and_wait")

	monkeypatch.setattr(client_queue_mode.job_queue, "enqueue_and_wait", _forbid_blocking)

	# Cross-project or missing job_id returns 404 without enqueueing
	r_missing = client_queue_mode.post(
		"/api/v1/reports/sync",
		json={"project_id": str(project_id), "mode": "incremental", "job_id": str(other_job_id)},
	)
	assert r_missing.status_code == 404
	assert [j for j in client_queue_mode.job_queue.jobs if j["name"] == JOB_OLAP_SYNC] == []

	resp = client_queue_mode.post(
		"/api/v1/reports/sync",
		json={"project_id": str(project_id), "mode": "incremental"},
	)
	assert resp.status_code == 200, resp.text
	data = resp.json()["data"]
	assert data["queued"] is True
	assert data["jobs_targeted"] == 1
	assert data["engine_id"] == "clickhouse"
	assert data.get("job_id")
	olap_jobs = [j for j in client_queue_mode.job_queue.jobs if j["name"] == JOB_OLAP_SYNC]
	assert len(olap_jobs) == 1
	assert olap_jobs[0]["queue"] == QUEUE_ANALYTICS
	assert olap_jobs[0]["state"] == "completed"

	# requires_sync=False (duckdb) returns immediately with queued=False and does not enqueue
	monkeypatch.setattr(server_settings, "olap_engine", "duckdb")
	r_duck = client_queue_mode.post(
		"/api/v1/reports/sync",
		json={"project_id": str(project_id), "mode": "incremental"},
	)
	assert r_duck.status_code == 200, r_duck.text
	duck_data = r_duck.json()["data"]
	assert duck_data["requires_sync"] is False
	assert duck_data["queued"] is False
	assert len([j for j in client_queue_mode.job_queue.jobs if j["name"] == JOB_OLAP_SYNC]) == 1


def test_migration_drain_waits_for_active_syncing_row_then_proceeds(
	client_queue_mode, server_settings, monkeypatch
):
	"""ISS-074 / INV-008: Active SYNCING rows in olap_sync_state hold newly started migration in DRAINING until cleared."""
	from datetime import datetime, timezone
	from usfds_core.domain.entities.olap_sync import OlapSyncRecord
	from usfds_server import dependencies
	from usfds_server.services.migration_poller import StorageMigrationPoller

	ch_state = _FakeClickHouseState()
	_patch_fake_clickhouse(monkeypatch, ch_state)
	monkeypatch.setattr(server_settings, "credentials_encryption_key", Fernet.generate_key().decode())

	storage = dependencies.get_storage()
	project_id = uuid4()
	job_id = uuid4()

	with session_scope(dependencies._session_factory) as s:
		admin = SqlUserRepository(s).get_by_username("admin")
		assert admin is not None
		SqliteProjectRepository(s).save(
			Project(project_id=project_id, user_id=admin.user_id, project_name="Syncing Drain Proj", status=ProjectStatus.ACTIVE)
		)
		rel = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
		_write_predictions_parquet(storage, rel)
		SqliteDetectionJobRepository(s).save(
			DetectionJob(
				job_id=job_id,
				project_id=project_id,
				user_id=admin.user_id,
				job_name="in-flight-sync-job",
				output_path=rel,
				score_threshold=0.5,
				status=DetectionJobStatus.COMPLETED,
				total_records=2,
			)
		)
		SqlOlapSyncRepository(s).upsert(
			OlapSyncRecord(
				project_id=project_id,
				engine_id="clickhouse",
				detection_job_id=job_id,
				status=OlapSyncStatus.SYNCING,
				updated_at=datetime.now(timezone.utc),
			)
		)

	mig_resp = client_queue_mode.post(
		"/api/v1/system-metadata/storage-engines/migrate",
		json={
			"domain": "olap",
			"target_engine_id": "clickhouse",
			"config": {"clickhouse": {"host": "ch.internal", "port": 8123}},
			"secret": {"password": "ch-drain-secret"},
			"sync_mode": "full_rebuild",
		},
	)
	assert mig_resp.status_code == 200, mig_resp.text
	mig_data = mig_resp.json()["data"]
	assert mig_data["status"] == "DRAINING"
	assert mig_data["active_workloads"]["olap_sync_jobs"] == 1
	assert mig_data["active_workloads"]["total"] == 1

	mig_poller = StorageMigrationPoller(
		session_factory_getter=lambda: dependencies._session_factory,
		storage_getter=dependencies.get_storage,
		job_queue_getter=lambda: dependencies.get_job_queue(),
		dispatch_backend_getter=lambda: server_settings.dispatch_backend,
	)
	# Must stay in DRAINING while old SYNCING row is active
	assert mig_poller.poll_once() == 0
	assert client_queue_mode.get("/api/v1/system-metadata/maintenance-status").json()["data"]["status"] == "DRAINING"

	# Old Phase-2 job finishes/clears to FAILED -> next poll transitions MIGRATING and cuts over cleanly
	with session_scope(dependencies._session_factory) as s:
		SqlOlapSyncRepository(s).upsert(
			OlapSyncRecord(
				project_id=project_id,
				engine_id="clickhouse",
				detection_job_id=job_id,
				status=OlapSyncStatus.FAILED,
				error_message="cancelled previous run",
				updated_at=datetime.now(timezone.utc),
			)
		)

	mig_poller.poll_once()
	final_stat = client_queue_mode.get("/api/v1/system-metadata/maintenance-status").json()["data"]
	assert final_stat["status"] == "IDLE"
	assert final_stat["active_olap_engine_id"] == "clickhouse"

