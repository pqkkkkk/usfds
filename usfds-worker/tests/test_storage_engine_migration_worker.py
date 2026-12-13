"""M2 acceptance tests for dynamic worker storage engine resolution, staged config decryption, ARCHIVED allowance, and stale SYNCING recovery (ISS-074)."""
from datetime import datetime, timedelta, timezone
import io
import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from cryptography.fernet import Fernet
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import (
	DetectionJobStatus,
	GraphSyncStatus,
	OlapSyncStatus,
	ProjectStatus,
)
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.entities.system import Project, User
from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.storage_engine_config import (
	GRAPH_ENGINE_SETTINGS_CATEGORY,
	GRAPH_ENGINE_SETTINGS_KEY,
	MAINTENANCE_SETTINGS_CATEGORY,
	MAINTENANCE_SETTINGS_KEY,
	OLAP_ENGINE_SETTINGS_CATEGORY,
	OLAP_ENGINE_SETTINGS_KEY,
	ApacheAgeEngineConfig,
	ClickHouseEngineConfig,
	GraphStorageSettings,
	MaintenanceState,
	MaintenanceStatus,
	OlapStorageSettings,
	StorageEngineDomain,
)
from usfds_infra.database import (
	SqlGraphSyncRepository,
	SqlOlapSyncRepository,
	SqlSystemSettingsRepository,
	SqlUserRepository,
	SqliteDetectionJobRepository,
	SqliteProjectRepository,
)
from usfds_infra.graph.apache_age_engine import ApacheAgeGraphEngine
from usfds_infra.security.secret_cipher import build_secret_cipher
from usfds_worker.handlers import WorkerContext, handle_graph_sync, handle_olap_sync


class _FakeQueryResult:
	def __init__(self, result_rows: list[tuple[Any, ...]] | None = None) -> None:
		self.result_rows = result_rows or []


class _FakeClickHouseClient:
	def __init__(self, commands_log: list[str], inserts_log: list[tuple[str, int]]) -> None:
		self.commands_log = commands_log
		self.inserts_log = inserts_log

	def command(self, sql: str, parameters: dict | None = None) -> None:
		self.commands_log.append(sql)

	def insert(self, table: str, data: list, column_names: list[str] | None = None) -> None:
		self.inserts_log.append((table, len(data)))

	def query(self, sql: str, parameters: dict | None = None) -> _FakeQueryResult:
		return _FakeQueryResult([(1,)])

	def close(self) -> None:
		return None


class _FakeAgeCursor:
	def __init__(self, conn: "_FakeAgeConnection") -> None:
		self._conn = conn
		self._rows: list[tuple[Any, ...]] = []

	def __enter__(self) -> "_FakeAgeCursor":
		return self

	def __exit__(self, exc_type, exc, tb) -> bool:
		return False

	def execute(self, sql: str, params: Any = None) -> "_FakeAgeCursor":
		self._conn.executed_sql.append(sql)
		if "pg_extension" in sql or "ag_catalog.ag_graph" in sql:
			self._rows = [(1,)]
		elif "INSERT INTO " in sql and "RETURNING " in sql:
			rows = json.loads(params[0]) if params else []
			self._rows = [(r["id"], f"844424930199{idx}") for idx, r in enumerate(rows)]
		else:
			self._rows = []
		return self

	def fetchall(self) -> list[tuple[Any, ...]]:
		return list(self._rows)

	def fetchone(self) -> tuple[Any, ...] | None:
		return self._rows[0] if self._rows else None


class _FakeAgeConnection:
	def __init__(self, executed_sql: list[str]) -> None:
		self.executed_sql = executed_sql

	def cursor(self) -> _FakeAgeCursor:
		return _FakeAgeCursor(self)

	def commit(self) -> None:
		return None

	def rollback(self) -> None:
		return None

	def close(self) -> None:
		return None


def _write_predictions_parquet(storage, rel_path: str) -> None:
	table = pa.table(
		{
			"event_id": ["EV-1", "EV-2"],
			"user_id": ["U-1", "U-2"],
			"timestamp": ["2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z"],
			"amount": [150.0, 250.0],
			"model_score": [0.92, 0.25],
			"rule_action": ["ALLOW", "ALLOW"],
			"final_action": ["REVIEW", "ALLOW"],
			"triggered_rules": ['["R1"]', "[]"],
			"label": [1, 0],
			"device_id": ["DEV-1", "DEV-1"],
			"ip_address": ["10.0.0.1", "10.0.0.2"],
			"card_id": ["CARD-1", "CARD-2"],
			"merchant_id": ["M-1", "M-1"],
		}
	)
	buf = io.BytesIO()
	pq.write_table(table, buf)
	storage.save_bytes(rel_path, buf.getvalue())


def _seed_project_and_job(session_factory, storage, *, status: ProjectStatus) -> tuple[Any, Any]:
	user_id = uuid4()
	project_id = uuid4()
	job_id = uuid4()
	out_rel = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	_write_predictions_parquet(storage, out_rel)

	with session_factory() as s:
		SqlUserRepository(s).save(
			User(user_id=user_id, username=f"u_{user_id.hex[:8]}", email=f"{user_id.hex[:8]}@usfds.local", password_hash="x")
		)
		SqliteProjectRepository(s).save(
			Project(project_id=project_id, user_id=user_id, project_name=f"Proj-{status.value}", status=status)
		)
		SqliteDetectionJobRepository(s).save(
			DetectionJob(
				job_id=job_id,
				project_id=project_id,
				user_id=user_id,
				job_name="completed-job",
				output_path=out_rel,
				score_threshold=0.5,
				status=DetectionJobStatus.COMPLETED,
				total_records=2,
			)
		)
		s.commit()
	return project_id, job_id


def test_worker_olap_and_graph_sync_use_staged_config_and_allow_archived(
	session_factory, local_storage, monkeypatch
):
	"""ISS-074 / INV-008 / INV-011: Worker resolves Fernet-encrypted staged config, respects skip_purge, allows ARCHIVED projects only when allow_archived=True."""
	fernet_key = Fernet.generate_key().decode()
	cipher = build_secret_cipher(encryption_key=fernet_key, fallback_secret="jwt-secret", require_explicit_key=True)
	project_id, job_id = _seed_project_and_job(session_factory, local_storage, status=ProjectStatus.ARCHIVED)

	# Fake ClickHouse capturing client kwargs, commands and inserts
	ch_calls: list[dict[str, Any]] = []
	ch_commands: list[str] = []
	ch_inserts: list[tuple[str, int]] = []

	def _fake_get_ch_client(**kwargs):
		ch_calls.append(dict(kwargs))
		return _FakeClickHouseClient(ch_commands, ch_inserts)

	fake_ch_mod = SimpleNamespace(get_client=_fake_get_ch_client)
	monkeypatch.setattr("importlib.util.find_spec", lambda name: object() if name == "clickhouse_connect" else None)
	monkeypatch.setattr("importlib.import_module", lambda name: fake_ch_mod if name == "clickhouse_connect" else None)

	# Fake Apache AGE wrapper preserving real db_url & graph_name resolution
	age_inits: list[dict[str, Any]] = []
	age_sql: list[str] = []

	class _StubbedApacheAge(ApacheAgeGraphEngine):
		def __init__(self, *, db_url, graph_name="usfds_graph", batch_size=500, **_kwargs):
			age_inits.append({"db_url": db_url, "graph_name": graph_name, "batch_size": batch_size})
			super().__init__(
				db_url=db_url,
				graph_name=graph_name,
				batch_size=batch_size,
				connection_factory=lambda _dsn: _FakeAgeConnection(age_sql),
			)

	monkeypatch.setattr("usfds_infra.graph.factory.ApacheAgeGraphEngine", _StubbedApacheAge)

	ctx = WorkerContext(
		session_factory=session_factory,
		storage=local_storage,
		credentials_encryption_key=fernet_key,
		jwt_secret="jwt-secret",
		auth_mode="required",
		olap_engine="duckdb",
		graph_engine="ladybug",
		db_url="sqlite:///local.db",
	)

	# Seed staged ClickHouse migration in system_settings
	staged_olap = OlapStorageSettings(
		active_engine_id="clickhouse",
		sync_auto=True,
		sync_batch_size=5000,
		clickhouse=ClickHouseEngineConfig(
			host="ch.staged.internal",
			port=8123,
			username="mig_user",
			database="usfds_mig",
			encrypted_secret=cipher.encrypt({"password": "staged-ch-password"}),
		),
	)
	now = datetime.now(timezone.utc)
	with session_factory() as s:
		repo = SqlSystemSettingsRepository(s)
		repo.upsert(
			SystemSetting(
				setting_key=OLAP_ENGINE_SETTINGS_KEY,
				category=OLAP_ENGINE_SETTINGS_CATEGORY,
				value=OlapStorageSettings(active_engine_id="duckdb").model_dump(mode="json"),
				created_at=now,
				updated_at=now,
			)
		)
		repo.upsert(
			SystemSetting(
				setting_key=GRAPH_ENGINE_SETTINGS_KEY,
				category=GRAPH_ENGINE_SETTINGS_CATEGORY,
				value=GraphStorageSettings(active_engine_id="ladybug").model_dump(mode="json"),
				created_at=now,
				updated_at=now,
			)
		)
		repo.upsert(
			SystemSetting(
				setting_key=MAINTENANCE_SETTINGS_KEY,
				category=MAINTENANCE_SETTINGS_CATEGORY,
				value=MaintenanceState(
					status=MaintenanceStatus.MIGRATING,
					migration_id="mig-olap-1",
					domain=StorageEngineDomain.OLAP,
					source_engine_id="duckdb",
					target_engine_id="clickhouse",
					sync_mode="full_rebuild",
					include_archived=True,
					staged_config=staged_olap.model_dump(mode="json"),
				).model_dump(mode="json"),
				created_at=now,
				updated_at=now,
			)
		)
		s.commit()

	# 1. ARCHIVED project MUST still fail with ResourceConflictError when allow_archived=False
	with pytest.raises(ResourceConflictError):
		handle_olap_sync(
			ctx,
			{
				"project_id": str(project_id),
				"mode": "full_rebuild",
				"engine_id": "clickhouse",
				"use_staged_config": True,
				"allow_archived": False,
			},
		)

	# 2. With allow_archived=True and skip_purge=True, sync uses decrypted staged ClickHouse config & skips purge
	olap_res = handle_olap_sync(
		ctx,
		{
			"project_id": str(project_id),
			"mode": "full_rebuild",
			"job_id": str(job_id),
			"engine_id": "clickhouse",
			"use_staged_config": True,
			"allow_archived": True,
			"skip_purge": True,
		},
	)
	assert olap_res["engine_id"] == "clickhouse"
	assert olap_res["jobs_synced"] == 1
	assert any(c.get("host") == "ch.staged.internal" and c.get("password") == "staged-ch-password" for c in ch_calls)
	assert not any("DELETE WHERE project_id" in sql for sql in ch_commands)
	assert any("fact_transactions" in tbl and cnt == 2 for tbl, cnt in ch_inserts)
	with session_factory() as s:
		rec = SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_id)
		assert rec is not None and rec.status == OlapSyncStatus.SYNCED

	# Seed staged Apache AGE migration in system_settings
	staged_graph = GraphStorageSettings(
		active_engine_id="apache_age",
		sync_auto=True,
		sync_batch_size=300,
		apache_age=ApacheAgeEngineConfig(
			graph_name="fraud_staged_graph",
			use_primary_db=False,
			encrypted_secret=cipher.encrypt({"db_url": "postgresql+psycopg://age:staged-age-pw@age.staged.internal:5432/graphdb"}),
			masked_db_url="postgresql+psycopg://age:***@age.staged.internal:5432/graphdb",
		),
	)
	with session_factory() as s:
		SqlSystemSettingsRepository(s).upsert(
			SystemSetting(
				setting_key=MAINTENANCE_SETTINGS_KEY,
				category=MAINTENANCE_SETTINGS_CATEGORY,
				value=MaintenanceState(
					status=MaintenanceStatus.MIGRATING,
					migration_id="mig-graph-1",
					domain=StorageEngineDomain.GRAPH,
					source_engine_id="ladybug",
					target_engine_id="apache_age",
					sync_mode="full_rebuild",
					include_archived=True,
					staged_config=staged_graph.model_dump(mode="json"),
				).model_dump(mode="json"),
				created_at=now,
				updated_at=now,
			)
		)
		s.commit()

	# 3. Graph sync rejects ARCHIVED when allow_archived=False
	with pytest.raises(ResourceConflictError):
		handle_graph_sync(
			ctx,
			{
				"project_id": str(project_id),
				"mode": "full_rebuild",
				"engine_id": "apache_age",
				"use_staged_config": True,
				"allow_archived": False,
			},
		)

	# 4. Graph sync with allow_archived=True & skip_purge=True decrypts staged db_url and avoids project purge
	graph_res = handle_graph_sync(
		ctx,
		{
			"project_id": str(project_id),
			"mode": "full_rebuild",
			"job_id": str(job_id),
			"engine_id": "apache_age",
			"use_staged_config": True,
			"allow_archived": True,
			"skip_purge": True,
		},
	)
	assert graph_res["engine_id"] == "apache_age"
	assert graph_res["synced_jobs"] == 1
	assert any(
		cfg["db_url"] == "postgresql+psycopg://age:staged-age-pw@age.staged.internal:5432/graphdb"
		and cfg["graph_name"] == "fraud_staged_graph"
		for cfg in age_inits
	)
	assert not any("DETACH DELETE" in sql for sql in age_sql)
	assert not any("DELETE FROM " in sql for sql in age_sql)
	with session_factory() as s:
		grec = SqlGraphSyncRepository(s).get_by_key(project_id, "apache_age", job_id)
		assert grec is not None and grec.status == GraphSyncStatus.SYNCED


def test_worker_stale_syncing_recovery_before_select(session_factory, local_storage, monkeypatch):
	"""ISS-074 / INV-008: Worker recovers timed-out SYNCING rows to FAILED so stale jobs never stay stuck in SYNCING."""
	project_id, job_id = _seed_project_and_job(session_factory, local_storage, status=ProjectStatus.ACTIVE)

	fake_ch_mod = SimpleNamespace(get_client=lambda **_kw: _FakeClickHouseClient([], []))
	monkeypatch.setattr("importlib.util.find_spec", lambda name: object() if name == "clickhouse_connect" else None)
	monkeypatch.setattr("importlib.import_module", lambda name: fake_ch_mod if name == "clickhouse_connect" else None)
	monkeypatch.setattr(
		"usfds_infra.graph.factory.ApacheAgeGraphEngine",
		lambda *, db_url, graph_name="usfds_graph", batch_size=500, **_kw: ApacheAgeGraphEngine(
			db_url=db_url,
			graph_name=graph_name,
			batch_size=batch_size,
			connection_factory=lambda _dsn: _FakeAgeConnection([]),
		),
	)

	now = datetime.now(timezone.utc)
	stale_ts = now - timedelta(minutes=60)
	other_job_id = uuid4()
	other_out = f"datasets/{project_id}/inferences/{other_job_id}/predictions.parquet"
	_write_predictions_parquet(local_storage, other_out)

	with session_factory() as s:
		proj = SqliteProjectRepository(s).get_by_id(project_id)
		SqliteDetectionJobRepository(s).save(
			DetectionJob(
				job_id=other_job_id,
				project_id=project_id,
				user_id=proj.user_id,
				job_name="stale-sibling",
				output_path=other_out,
				score_threshold=0.5,
				status=DetectionJobStatus.COMPLETED,
				total_records=2,
			)
		)
		SqlSystemSettingsRepository(s).upsert(
			SystemSetting(
				setting_key=OLAP_ENGINE_SETTINGS_KEY,
				category=OLAP_ENGINE_SETTINGS_CATEGORY,
				value=OlapStorageSettings(
					active_engine_id="clickhouse",
					stale_sync_timeout_minutes=30,
					clickhouse=ClickHouseEngineConfig(host="ch.internal", port=8123),
				).model_dump(mode="json"),
				created_at=now,
				updated_at=now,
			)
		)
		SqlSystemSettingsRepository(s).upsert(
			SystemSetting(
				setting_key=GRAPH_ENGINE_SETTINGS_KEY,
				category=GRAPH_ENGINE_SETTINGS_CATEGORY,
				value=GraphStorageSettings(
					active_engine_id="apache_age",
					stale_sync_timeout_minutes=30,
					apache_age=ApacheAgeEngineConfig(use_primary_db=False),
				).model_dump(mode="json"),
				created_at=now,
				updated_at=now,
			)
		)
		SqlOlapSyncRepository(s).upsert(
			OlapSyncRecord(
				project_id=project_id,
				engine_id="clickhouse",
				detection_job_id=other_job_id,
				status=OlapSyncStatus.SYNCING,
				updated_at=stale_ts,
			)
		)
		SqlGraphSyncRepository(s).upsert(
			GraphSyncRecord(
				project_id=project_id,
				engine_id="apache_age",
				detection_job_id=other_job_id,
				status=GraphSyncStatus.SYNCING,
				updated_at=stale_ts,
			)
		)
		s.commit()

	ctx = WorkerContext(
		session_factory=session_factory,
		storage=local_storage,
		db_url="sqlite:///local.db",
		age_db_url="postgresql+psycopg://age:pw@age.internal:5432/graphdb",
	)

	olap_res = handle_olap_sync(ctx, {"project_id": str(project_id), "mode": "incremental", "job_id": str(job_id)})
	assert olap_res["jobs_synced"] == 1
	graph_res = handle_graph_sync(ctx, {"project_id": str(project_id), "mode": "incremental", "job_id": str(job_id)})
	assert graph_res["synced_jobs"] == 1

	with session_factory() as s:
		assert SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_id).status == OlapSyncStatus.SYNCED
		assert SqlGraphSyncRepository(s).get_by_key(project_id, "apache_age", job_id).status == GraphSyncStatus.SYNCED
		stale_olap = SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", other_job_id)
		stale_graph = SqlGraphSyncRepository(s).get_by_key(project_id, "apache_age", other_job_id)
		assert stale_olap is not None and stale_olap.status == OlapSyncStatus.FAILED
		assert stale_graph is not None and stale_graph.status == GraphSyncStatus.FAILED


def test_worker_phase1_and_terminal_failure_mark_sync_failed_never_pending(session_factory, local_storage):
	"""ISS-074 / INV-008: Phase 1 decrypt failure & BullMQ terminal failure mark OLAP/Graph sync FAILED with sanitized error text."""
	from types import SimpleNamespace
	from usfds_infra.job_queue import JOB_GRAPH_SYNC, JOB_OLAP_SYNC
	from usfds_worker.main import _sync_terminal_failed_job_to_db

	key_a = Fernet.generate_key().decode()
	key_b = Fernet.generate_key().decode()
	cipher_a = build_secret_cipher(encryption_key=key_a, fallback_secret="jwt-secret", require_explicit_key=True)
	project_id, job_id = _seed_project_and_job(session_factory, local_storage, status=ProjectStatus.ACTIVE)
	now = datetime.now(timezone.utc)

	# Seed staged migration encrypted with key_a, and PENDING target record
	with session_factory() as s:
		SqlSystemSettingsRepository(s).upsert(
			SystemSetting(
				setting_key=MAINTENANCE_SETTINGS_KEY,
				category=MAINTENANCE_SETTINGS_CATEGORY,
				value=MaintenanceState(
					status=MaintenanceStatus.MIGRATING,
					migration_id="mig-phase1",
					domain=StorageEngineDomain.OLAP,
					source_engine_id="duckdb",
					target_engine_id="clickhouse",
					staged_config=OlapStorageSettings(
						active_engine_id="clickhouse",
						clickhouse=ClickHouseEngineConfig(
							host="ch.internal",
							port=8123,
							encrypted_secret=cipher_a.encrypt({"password": "pw"}),
						),
					).model_dump(mode="json"),
				).model_dump(mode="json"),
				created_at=now,
				updated_at=now,
			)
		)
		SqlOlapSyncRepository(s).upsert(
			OlapSyncRecord(
				project_id=project_id,
				engine_id="clickhouse",
				detection_job_id=job_id,
				status=OlapSyncStatus.PENDING,
				updated_at=now,
			)
		)
		s.commit()

	# Worker has mismatched key_b -> Phase 1 decrypt fails and must record FAILED instead of leaving PENDING
	wrong_ctx = WorkerContext(
		session_factory=session_factory,
		storage=local_storage,
		credentials_encryption_key=key_b,
		jwt_secret="jwt-secret",
		auth_mode="required",
		olap_engine="duckdb",
		graph_engine="ladybug",
		db_url="sqlite:///local.db",
	)
	with pytest.raises(Exception):
		handle_olap_sync(
			wrong_ctx,
			{
				"project_id": str(project_id),
				"mode": "full_rebuild",
				"job_id": str(job_id),
				"engine_id": "clickhouse",
				"use_staged_config": True,
				"allow_archived": True,
				"skip_purge": True,
			},
		)

	with session_factory() as s:
		rec = SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_id)
		assert rec is not None and rec.status == OlapSyncStatus.FAILED

	# Also test BullMQ terminal failed listener for both JOB_OLAP_SYNC & JOB_GRAPH_SYNC from PENDING
	job_olap_2 = uuid4()
	job_graph_2 = uuid4()
	with session_factory() as s:
		proj = SqliteProjectRepository(s).get_by_id(project_id)
		for jid, name in ((job_olap_2, "term-olap"), (job_graph_2, "term-graph")):
			SqliteDetectionJobRepository(s).save(
				DetectionJob(
					job_id=jid,
					project_id=project_id,
					user_id=proj.user_id,
					job_name=name,
					output_path=f"datasets/{project_id}/{jid}.parquet",
					status=DetectionJobStatus.COMPLETED,
				)
			)
		SqlOlapSyncRepository(s).upsert(
			OlapSyncRecord(
				project_id=project_id,
				engine_id="clickhouse",
				detection_job_id=job_olap_2,
				status=OlapSyncStatus.PENDING,
				updated_at=now,
			)
		)
		SqlGraphSyncRepository(s).upsert(
			GraphSyncRecord(
				project_id=project_id,
				engine_id="apache_age",
				detection_job_id=job_graph_2,
				status=GraphSyncStatus.PENDING,
				updated_at=now,
			)
		)
		s.commit()

	assert _sync_terminal_failed_job_to_db(
		wrong_ctx,
		SimpleNamespace(
			name=JOB_OLAP_SYNC,
			id="term-1",
			finishedOn=1,
			failedReason="Failed postgresql+psycopg://ch:LeakSecret@ch.internal/db",
			data={"project_id": str(project_id), "job_id": str(job_olap_2), "engine_id": "clickhouse"},
		),
	) is True
	assert _sync_terminal_failed_job_to_db(
		wrong_ctx,
		SimpleNamespace(
			name=JOB_GRAPH_SYNC,
			id="term-2",
			finishedOn=1,
			failedReason="Stalled postgresql+psycopg://age:LeakAge@pg.internal/db",
			data={"project_id": str(project_id), "job_id": str(job_graph_2), "engine_id": "apache_age"},
		),
	) is True

	with session_factory() as s:
		o2 = SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_olap_2)
		g2 = SqlGraphSyncRepository(s).get_by_key(project_id, "apache_age", job_graph_2)
		assert o2 is not None and o2.status == OlapSyncStatus.FAILED
		assert "LeakSecret" not in (o2.error_message or "")
		assert g2 is not None and g2.status == GraphSyncStatus.FAILED
		assert "LeakAge" not in (g2.error_message or "")


def test_worker_skips_leftover_migration_jobs_after_cancel(session_factory, local_storage):
	"""ISS-074 / INV-008: Queued migration jobs delivered after cancel_migration short-circuit safely without touching DB or engine."""
	project_id, job_id = _seed_project_and_job(session_factory, local_storage, status=ProjectStatus.ACTIVE)
	ctx = WorkerContext(
		session_factory=session_factory,
		storage=local_storage,
		db_url="sqlite:///local.db",
	)

	# Maintenance state is IDLE (cancelled / completed), yet payload carries a stale migration_id
	olap_res = handle_olap_sync(
		ctx,
		{
			"project_id": str(project_id),
			"mode": "full_rebuild",
			"job_id": str(job_id),
			"engine_id": "clickhouse",
			"use_staged_config": True,
			"migration_id": "cancelled-mig-1",
		},
	)
	graph_res = handle_graph_sync(
		ctx,
		{
			"project_id": str(project_id),
			"mode": "full_rebuild",
			"job_id": str(job_id),
			"engine_id": "apache_age",
			"use_staged_config": True,
			"migration_id": "cancelled-mig-1",
		},
	)
	assert olap_res["requires_sync"] is False
	assert graph_res["skipped"] is True

	with session_factory() as s:
		assert SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_id) is None
		assert SqlGraphSyncRepository(s).get_by_key(project_id, "apache_age", job_id) is None


def test_worker_phase3_and_terminal_fence_cancelled_and_superseded_migrations(
	session_factory, local_storage, monkeypatch
):
	"""ISS-074 / INV-008: Cancelled/superseded Phase 2 jobs never overwrite a newer migration, clear only own SYNCING rows on IDLE/DRAINING, and fence terminal failure listener."""
	from usfds_infra.job_queue import JOB_GRAPH_SYNC, JOB_OLAP_SYNC
	from usfds_worker.main import _sync_terminal_failed_job_to_db

	project_id, job_id = _seed_project_and_job(session_factory, local_storage, status=ProjectStatus.ACTIVE)
	now = datetime.now(timezone.utc)

	def _set_maintenance(state: MaintenanceState) -> None:
		with session_factory() as s:
			SqlSystemSettingsRepository(s).upsert(
				SystemSetting(
					setting_key=MAINTENANCE_SETTINGS_KEY,
					category=MAINTENANCE_SETTINGS_CATEGORY,
					value=state.model_dump(mode="json"),
					created_at=now,
					updated_at=now,
				)
			)
			s.commit()

	ctx = WorkerContext(
		session_factory=session_factory,
		storage=local_storage,
		olap_engine="duckdb",
		graph_engine="ladybug",
		db_url="sqlite:///local.db",
		age_db_url="postgresql+psycopg://age:pw@age.internal:5432/graphdb",
	)

	# --- A. Superseded during Phase 2 (mig-A -> MIGRATING mig-B + PENDING reset) ---
	olap_staged = OlapStorageSettings(
		active_engine_id="clickhouse",
		clickhouse=ClickHouseEngineConfig(host="ch.internal", port=8123),
	).model_dump(mode="json")
	graph_staged = GraphStorageSettings(
		active_engine_id="apache_age",
		apache_age=ApacheAgeEngineConfig(use_primary_db=False),
	).model_dump(mode="json")

	on_phase2_insert = {"fn": None}
	on_phase2_age_write = {"fn": None}

	class _HookClickHouseClient(_FakeClickHouseClient):
		def insert(self, table: str, data: list, column_names: list[str] | None = None) -> None:
			super().insert(table, data, column_names)
			if on_phase2_insert["fn"] is not None:
				on_phase2_insert["fn"]()

	class _HookApacheAge(ApacheAgeGraphEngine):
		def __init__(self, *, db_url, graph_name="usfds_graph", batch_size=500, **_kw):
			class _HookConn(_FakeAgeConnection):
				def commit(self) -> None:
					if on_phase2_age_write["fn"] is not None:
						on_phase2_age_write["fn"]()

			super().__init__(
				db_url=db_url,
				graph_name=graph_name,
				batch_size=batch_size,
				connection_factory=lambda _dsn: _HookConn([]),
			)

	fake_ch_mod = SimpleNamespace(get_client=lambda **_kw: _HookClickHouseClient([], []))
	monkeypatch.setattr("importlib.util.find_spec", lambda name: object() if name == "clickhouse_connect" else None)
	monkeypatch.setattr("importlib.import_module", lambda name: fake_ch_mod if name == "clickhouse_connect" else None)
	monkeypatch.setattr("usfds_infra.graph.factory.ApacheAgeGraphEngine", _HookApacheAge)

	def _supersede_olap(*, raise_err: bool = False) -> None:
		_set_maintenance(
			MaintenanceState(
				status=MaintenanceStatus.MIGRATING,
				migration_id="mig-olap-B",
				domain=StorageEngineDomain.OLAP,
				source_engine_id="duckdb",
				target_engine_id="clickhouse",
				staged_config=olap_staged,
			)
		)
		with session_factory() as s:
			SqlOlapSyncRepository(s).upsert(
				OlapSyncRecord(
					project_id=project_id,
					engine_id="clickhouse",
					detection_job_id=job_id,
					status=OlapSyncStatus.PENDING,
					updated_at=now,
				)
			)
			s.commit()
		if raise_err:
			raise RuntimeError("Phase 2 OLAP IO error after supersede")

	# 1. Superseded OLAP success path leaves mig-B's PENDING row intact
	_set_maintenance(
		MaintenanceState(
			status=MaintenanceStatus.MIGRATING,
			migration_id="mig-olap-A",
			domain=StorageEngineDomain.OLAP,
			source_engine_id="duckdb",
			target_engine_id="clickhouse",
			staged_config=olap_staged,
		)
	)
	on_phase2_insert["fn"] = lambda: _supersede_olap(raise_err=False)
	olap_sup_ok = handle_olap_sync(
		ctx,
		{
			"project_id": str(project_id),
			"mode": "full_rebuild",
			"job_id": str(job_id),
			"engine_id": "clickhouse",
			"use_staged_config": True,
			"skip_purge": True,
			"raise_on_failure": True,
			"migration_id": "mig-olap-A",
		},
	)
	assert olap_sup_ok["requires_sync"] is False
	with session_factory() as s:
		assert SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_id).status == OlapSyncStatus.PENDING

	# 2. Superseded OLAP error path does not raise and leaves mig-B's PENDING row intact
	_set_maintenance(
		MaintenanceState(
			status=MaintenanceStatus.MIGRATING,
			migration_id="mig-olap-A",
			domain=StorageEngineDomain.OLAP,
			source_engine_id="duckdb",
			target_engine_id="clickhouse",
			staged_config=olap_staged,
		)
	)
	on_phase2_insert["fn"] = lambda: _supersede_olap(raise_err=True)
	olap_sup_err = handle_olap_sync(
		ctx,
		{
			"project_id": str(project_id),
			"mode": "full_rebuild",
			"job_id": str(job_id),
			"engine_id": "clickhouse",
			"use_staged_config": True,
			"skip_purge": True,
			"raise_on_failure": True,
			"migration_id": "mig-olap-A",
		},
	)
	assert olap_sup_err["requires_sync"] is False
	with session_factory() as s:
		assert SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_id).status == OlapSyncStatus.PENDING

	def _supersede_graph(*, raise_err: bool = False) -> None:
		_set_maintenance(
			MaintenanceState(
				status=MaintenanceStatus.MIGRATING,
				migration_id="mig-graph-B",
				domain=StorageEngineDomain.GRAPH,
				source_engine_id="ladybug",
				target_engine_id="apache_age",
				staged_config=graph_staged,
			)
		)
		with session_factory() as s:
			SqlGraphSyncRepository(s).upsert(
				GraphSyncRecord(
					project_id=project_id,
					engine_id="apache_age",
					detection_job_id=job_id,
					status=GraphSyncStatus.PENDING,
					updated_at=now,
				)
			)
			s.commit()
		if raise_err:
			raise RuntimeError("Phase 2 Graph IO error after supersede")

	# 3. Superseded Graph success & error paths leave mig-B's PENDING row intact
	for raise_flag in (False, True):
		_set_maintenance(
			MaintenanceState(
				status=MaintenanceStatus.MIGRATING,
				migration_id="mig-graph-A",
				domain=StorageEngineDomain.GRAPH,
				source_engine_id="ladybug",
				target_engine_id="apache_age",
				staged_config=graph_staged,
			)
		)
		on_phase2_age_write["fn"] = lambda rf=raise_flag: _supersede_graph(raise_err=rf)
		g_sup = handle_graph_sync(
			ctx,
			{
				"project_id": str(project_id),
				"mode": "full_rebuild",
				"job_id": str(job_id),
				"engine_id": "apache_age",
				"use_staged_config": True,
				"skip_purge": True,
				"migration_id": "mig-graph-A",
			},
		)
		assert g_sup["skipped"] is True
		with session_factory() as s:
			assert SqlGraphSyncRepository(s).get_by_key(project_id, "apache_age", job_id).status == GraphSyncStatus.PENDING

	# --- B. Cancelled during Phase 2 -> DRAINING / IDLE clears ONLY own SYNCING row to FAILED ---
	def _cancel_to_draining(*, raise_err: bool = False) -> None:
		_set_maintenance(
			MaintenanceState(
				status=MaintenanceStatus.DRAINING,
				migration_id="mig-next-drain",
				domain=StorageEngineDomain.OLAP,
				source_engine_id="duckdb",
				target_engine_id="clickhouse",
				staged_config=olap_staged,
			)
		)
		if raise_err:
			raise RuntimeError("IO fail after cancel")

	_set_maintenance(
		MaintenanceState(
			status=MaintenanceStatus.MIGRATING,
			migration_id="mig-olap-cancel",
			domain=StorageEngineDomain.OLAP,
			source_engine_id="duckdb",
			target_engine_id="clickhouse",
			staged_config=olap_staged,
		)
	)
	on_phase2_insert["fn"] = lambda: _cancel_to_draining(raise_err=False)
	olap_cancel_res = handle_olap_sync(
		ctx,
		{
			"project_id": str(project_id),
			"mode": "full_rebuild",
			"job_id": str(job_id),
			"engine_id": "clickhouse",
			"use_staged_config": True,
			"skip_purge": True,
			"migration_id": "mig-olap-cancel",
		},
	)
	assert olap_cancel_res["requires_sync"] is False
	with session_factory() as s:
		rec = SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_id)
		assert rec is not None and rec.status == OlapSyncStatus.FAILED
		assert "hủy" in (rec.error_message or "")

	_set_maintenance(
		MaintenanceState(
			status=MaintenanceStatus.MIGRATING,
			migration_id="mig-graph-cancel",
			domain=StorageEngineDomain.GRAPH,
			source_engine_id="ladybug",
			target_engine_id="apache_age",
			staged_config=graph_staged,
		)
	)
	on_phase2_age_write["fn"] = lambda: _set_maintenance(MaintenanceState(status=MaintenanceStatus.IDLE))
	graph_cancel_res = handle_graph_sync(
		ctx,
		{
			"project_id": str(project_id),
			"mode": "full_rebuild",
			"job_id": str(job_id),
			"engine_id": "apache_age",
			"use_staged_config": True,
			"skip_purge": True,
			"migration_id": "mig-graph-cancel",
		},
	)
	assert graph_cancel_res["skipped"] is True
	with session_factory() as s:
		grec = SqlGraphSyncRepository(s).get_by_key(project_id, "apache_age", job_id)
		assert grec is not None and grec.status == GraphSyncStatus.FAILED
		assert "hủy" in (grec.error_message or "")

	# --- C. Terminal failed listener ignores stale migration_id and keeps mig-B rows intact ---
	_set_maintenance(
		MaintenanceState(
			status=MaintenanceStatus.MIGRATING,
			migration_id="mig-B",
			domain=StorageEngineDomain.OLAP,
			source_engine_id="duckdb",
			target_engine_id="clickhouse",
		)
	)
	with session_factory() as s:
		SqlOlapSyncRepository(s).upsert(
			OlapSyncRecord(
				project_id=project_id,
				engine_id="clickhouse",
				detection_job_id=job_id,
				status=OlapSyncStatus.PENDING,
				updated_at=now,
			)
		)
		SqlGraphSyncRepository(s).upsert(
			GraphSyncRecord(
				project_id=project_id,
				engine_id="apache_age",
				detection_job_id=job_id,
				status=GraphSyncStatus.SYNCING,
				updated_at=now,
			)
		)
		s.commit()

	assert (
		_sync_terminal_failed_job_to_db(
			ctx,
			SimpleNamespace(
				name=JOB_OLAP_SYNC,
				id="stale-term-1",
				finishedOn=1,
				failedReason="old mig-A error",
				data={
					"project_id": str(project_id),
					"job_id": str(job_id),
					"engine_id": "clickhouse",
					"migration_id": "mig-A",
				},
			),
		)
		is False
	)
	assert (
		_sync_terminal_failed_job_to_db(
			ctx,
			SimpleNamespace(
				name=JOB_GRAPH_SYNC,
				id="stale-term-2",
				finishedOn=1,
				failedReason="old mig-A graph error",
				data={
					"project_id": str(project_id),
					"job_id": str(job_id),
					"engine_id": "apache_age",
					"migration_id": "mig-A",
				},
			),
		)
		is False
	)
	with session_factory() as s:
		assert SqlOlapSyncRepository(s).get_by_project_engine_job(project_id, "clickhouse", job_id).status == OlapSyncStatus.PENDING
		assert SqlGraphSyncRepository(s).get_by_key(project_id, "apache_age", job_id).status == GraphSyncStatus.SYNCING

