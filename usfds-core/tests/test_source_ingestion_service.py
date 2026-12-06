"""Acceptance tests for pluggable data source ingestion (ISS-070, plan M1).

Core tests never import usfds_infra: repositories, connector, cipher and importer are in-memory fakes.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

import pytest

from usfds_core.domain.entities.auth import AuthenticationError, PermissionDeniedError
from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import (
	DataSourceType,
	IngestionRunStatus,
	PipelineStage,
	ProjectStatus,
	WatermarkType,
)
from usfds_core.domain.entities.ingestion import (
	DataSourceConnection,
	IngestionApiKey,
	IngestionRun,
	IngestionSchedule,
)
from usfds_core.domain.entities.system import Project
from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.repositories.base_ingestion_repo import (
	IDataSourceConnectionRepository,
	IIngestionApiKeyRepository,
	IIngestionRunRepository,
	IIngestionScheduleRepository,
)
from usfds_core.repositories.base_system_settings_repo import ISystemSettingsRepository
from usfds_core.services.data_management.ingestion_ports import (
	ConnectorHealthResult,
	DataSourceConnectorRegistry,
	ExtractResult,
	IDataSourceConnector,
	ISecretCipher,
	SourcePreviewResult,
	SourceResourceInfo,
	WatermarkWindow,
)
from usfds_core.services.data_management.source_ingestion_service import SourceIngestionService
from usfds_core.services.data_management.system_settings_service import SystemSettingsService
from usfds_core.storage.in_memory_storage import InMemoryFileStorage


# ----------------------------- fakes ---------------------------------------------------------------------------
class MemConnections(IDataSourceConnectionRepository):
	def __init__(self) -> None:
		self.rows: Dict[UUID, DataSourceConnection] = {}

	def save(self, connection):
		self.rows[connection.connection_id] = connection
		return connection

	def get_by_id(self, connection_id):
		return self.rows.get(connection_id)

	def list_all(self, project_id=None, active_only=False):
		return [
			c for c in self.rows.values()
			if (not active_only or c.is_active) and (project_id is None or c.project_id in (None, project_id))
		]

	def delete(self, connection_id):
		return self.rows.pop(connection_id, None) is not None


class MemRuns(IIngestionRunRepository):
	def __init__(self) -> None:
		self.rows: Dict[UUID, IngestionRun] = {}

	def save(self, run):
		self.rows[run.run_id] = run
		return run

	def get_by_id(self, run_id):
		return self.rows.get(run_id)

	def get_by_idempotency_key(self, project_id, idempotency_key):
		for r in self.rows.values():
			if r.project_id == project_id and r.idempotency_key == idempotency_key:
				return r
		return None

	def list_by_project(self, project_id, owner_id=None, schedule_id=None, limit=100):
		return [
			r for r in self.rows.values()
			if r.project_id == project_id
			and (owner_id is None or r.user_id == owner_id)
			and (schedule_id is None or r.schedule_id == schedule_id)
		][:limit]

	def has_live_run_for_schedule(self, schedule_id, stale_before):
		return any(
			r.schedule_id == schedule_id
			and r.status in (IngestionRunStatus.PENDING, IngestionRunStatus.RUNNING)
			and r.created_at >= stale_before
			for r in self.rows.values()
		)

	def create_active_run(self, run):
		if run.schedule_id is not None and any(
			r.schedule_id == run.schedule_id
			and r.status in (IngestionRunStatus.PENDING, IngestionRunStatus.RUNNING)
			and r.run_id != run.run_id
			for r in self.rows.values()
		):
			raise ResourceConflictError("Lịch này đang có lượt nạp chưa hoàn tất; vui lòng đợi lượt hiện tại kết thúc.")
		return self.save(run)

	def expire_stale_runs_for_schedule(self, schedule_id, stale_before, now):
		count = 0
		for r in self.rows.values():
			if (
				r.schedule_id == schedule_id
				and r.status in (IngestionRunStatus.PENDING, IngestionRunStatus.RUNNING)
				and r.created_at < stale_before
			):
				r.status = IngestionRunStatus.FAILED
				r.finished_at = now
				count += 1
		return count


class MemSchedules(IIngestionScheduleRepository):
	def __init__(self, runs: MemRuns) -> None:
		self.rows: Dict[UUID, IngestionSchedule] = {}
		self.runs = runs

	def save(self, schedule):
		self.rows[schedule.schedule_id] = schedule
		return schedule

	def get_by_id(self, schedule_id):
		return self.rows.get(schedule_id)

	def list_by_project(self, project_id, owner_id=None):
		return [s for s in self.rows.values() if s.project_id == project_id and (owner_id is None or s.user_id == owner_id)]

	def count_enabled_by_connection(self, connection_id):
		return sum(1 for s in self.rows.values() if s.connection_id == connection_id and s.is_enabled)

	def delete(self, schedule_id):
		return self.rows.pop(schedule_id, None) is not None

	def claim_due_schedules(self, now, stale_before, limit=50):
		claimed = []
		for s in self.rows.values():
			if s.is_enabled and s.next_run_at <= now and not self.runs.has_live_run_for_schedule(s.schedule_id, stale_before):
				s.next_run_at = now + timedelta(minutes=s.interval_minutes)
				claimed.append(s)
		return claimed[:limit]


class MemKeys(IIngestionApiKeyRepository):
	def __init__(self) -> None:
		self.rows: Dict[UUID, IngestionApiKey] = {}

	def save(self, key):
		self.rows[key.key_id] = key
		return key

	def get_by_id(self, key_id):
		return self.rows.get(key_id)

	def get_by_hash(self, key_hash):
		return next((k for k in self.rows.values() if k.key_hash == key_hash), None)

	def list_by_project(self, project_id):
		return [k for k in self.rows.values() if k.project_id == project_id]


class MemSettings(ISystemSettingsRepository):
	def __init__(self) -> None:
		self.rows: Dict[str, SystemSetting] = {}

	def get(self, setting_key):
		return self.rows.get(setting_key)

	def list_by_category(self, category=None):
		return [s for s in self.rows.values() if category is None or s.category == category]

	def upsert(self, setting):
		self.rows[setting.setting_key] = setting
		return setting


class MemProjects:
	def __init__(self) -> None:
		self.rows: Dict[UUID, Project] = {}

	def get_by_id(self, project_id):
		return self.rows.get(project_id)


class FakeCipher(ISecretCipher):
	def encrypt(self, secret):
		return "enc:" + repr(sorted(secret.items()))[::-1]

	def decrypt(self, token):
		assert token.startswith("enc:")
		return dict(eval(token[4:][::-1]))  # noqa: S307 - test double only


class FakeConnector(IDataSourceConnector):
	"""Scripted connector: each `extract_to_parquet` call pops the next outcome (ExtractResult or Exception)."""

	def __init__(self, ctype: str = "sql_database") -> None:
		self._ctype = ctype
		self.outcomes: List[Any] = []
		self.calls: List[Dict[str, Any]] = []

	@property
	def connector_type(self) -> str:
		return self._ctype

	def test_connection(self, config, secret):
		return ConnectorHealthResult(ok=True, message="ok")

	def list_resources(self, config, secret, name_filter=None):
		return [SourceResourceInfo(name="transactions", kind="table")]

	def preview(self, config, secret, spec, limit=20):
		return SourcePreviewResult(columns=["id"], rows=[{"id": 1}])

	def extract_to_parquet(self, config, secret, spec, watermark, dest_path, max_bytes, max_rows, batch_size):
		self.calls.append({"config": config, "secret": secret, "spec": spec, "watermark": watermark, "dest": dest_path})
		outcome = self.outcomes.pop(0)
		if isinstance(outcome, Exception):
			raise outcome
		if outcome.row_count:
			Path(dest_path).write_bytes(b"PAR1-fake")
		return outcome


class FakeImporter:
	def __init__(self, storage: InMemoryFileStorage) -> None:
		self.calls: List[Dict[str, Any]] = []
		self.storage = storage
		self.error: Optional[Exception] = None

	def import_dataset(self, **kwargs):
		self.calls.append(kwargs)
		if self.error is not None:
			raise self.error
		assert self.storage.exists(kwargs["file_path"]), "staged payload must exist when importing"
		self.storage.delete(kwargs["file_path"])  # real importer cleans staged uploads
		dataset = Dataset(
			project_id=kwargs["project_id"],
			user_id=kwargs["user_id"],
			dataset_name=kwargs["dataset_name"],
			display_name=kwargs.get("display_name") or kwargs["dataset_name"],
		)
		artifact = DatasetArtifact(
			artifact_id=uuid4(),
			dataset_id=dataset.dataset_id,
			parent_artifact_id=None,
			pipeline_stage=PipelineStage.RAW,
			change_type="RAW_INGESTION",
			storage_path=f"datasets/{dataset.dataset_id}/raw/x.parquet",
			output_paths={"raw": f"datasets/{dataset.dataset_id}/raw/x.parquet"},
			checksum_sha256="0" * 64,
			schema_snapshot={},
			row_count=5,
			column_count=2,
		)
		return dataset, artifact


NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)


class Env:
	def __init__(self) -> None:
		self.storage = InMemoryFileStorage()
		self.connections = MemConnections()
		self.runs = MemRuns()
		self.schedules = MemSchedules(self.runs)
		self.keys = MemKeys()
		self.settings = MemSettings()
		self.projects = MemProjects()
		self.connector = FakeConnector()
		self.registry = DataSourceConnectorRegistry()
		self.registry.register(self.connector)
		self.importer = FakeImporter(self.storage)
		self.detections: List[UUID] = []
		self.owner = uuid4()
		self.project = Project(project_name="P", user_id=self.owner)
		self.projects.rows[self.project.project_id] = self.project
		self.service = SourceIngestionService(
			connection_repo=self.connections,
			schedule_repo=self.schedules,
			run_repo=self.runs,
			api_key_repo=self.keys,
			project_repo=self.projects,
			registry=self.registry,
			cipher=FakeCipher(),
			settings_service=SystemSettingsService(self.settings),
			dataset_importer=self.importer,
			file_storage=self.storage,
			detection_starter=self._start_detection,
			clock=lambda: NOW,
		)

	def _start_detection(self, run):
		job_id = uuid4()
		self.detections.append(job_id)
		return job_id

	def connection(self, **kw) -> DataSourceConnection:
		return self.service.create_connection(
			name="core-banking",
			connector_type=DataSourceType.SQL_DATABASE,
			user_id=self.owner,
			non_secret_config={"host": "db.internal"},
			secret={"password": "s3cr3t"},
			**kw,
		)

	def schedule(self, connection, **kw) -> IngestionSchedule:
		args = dict(
			project_id=self.project.project_id,
			user_id=self.owner,
			connection_id=connection.connection_id,
			name="tx-hourly",
			resource_spec={"table": "transactions"},
			watermark_column="trans_date_time",
			watermark_type=WatermarkType.TIMESTAMP,
			interval_minutes=60,
			options={"dataset_name": "tx"},
		)
		args.update(kw)
		return self.service.create_schedule(**args)


@pytest.fixture
def env() -> Env:
	return Env()


# ----------------------------- M1 acceptance tests -------------------------------------------------------------
def test_connector_registry_dispatches_by_type_and_rejects_unknown():
	"""P-02, P-04: resolve() dispatches by connector_type without if/else and rejects unknown types."""
	registry = DataSourceConnectorRegistry()
	sql, s3 = FakeConnector("sql_database"), FakeConnector("external_s3")
	registry.register(sql)
	registry.register(s3)

	assert registry.resolve("sql_database") is sql
	assert registry.resolve(DataSourceType.EXTERNAL_S3) is s3
	with pytest.raises(LookupError):
		registry.resolve("sftp")


def test_pull_advances_watermark_only_on_success_and_skips_empty_batch(env: Env):
	"""ISS-070 watermark: FAILED keeps watermark, 0 rows => NO_NEW_DATA (no Dataset), rows => COMPLETED + MAX watermark."""
	conn = env.connection()
	schedule = env.schedule(conn)
	schedule.last_watermark = "2026-12-01T00:00:00+00:00"
	max_wm = "2026-12-02T00:00:00+00:00"
	env.connector.outcomes = [
		ConnectionError("network down"),
		ExtractResult(row_count=0),
		ExtractResult(row_count=5, bytes_written=9, max_watermark=max_wm),
	]

	failed = env.service.run_pull(env.service.trigger_schedule(schedule.schedule_id, env.owner).run_id)
	assert failed.status == IngestionRunStatus.FAILED
	assert "network down" in (failed.error_message or "")
	assert schedule.last_watermark == "2026-12-01T00:00:00+00:00"

	empty = env.service.run_pull(env.service.trigger_schedule(schedule.schedule_id, env.owner).run_id)
	assert empty.status == IngestionRunStatus.NO_NEW_DATA
	assert empty.dataset_id is None and env.importer.calls == []
	assert schedule.last_watermark == "2026-12-01T00:00:00+00:00"

	done = env.service.run_pull(env.service.trigger_schedule(schedule.schedule_id, env.owner).run_id)
	assert done.status == IngestionRunStatus.COMPLETED
	assert done.dataset_id is not None and done.artifact_id is not None
	assert done.rows_ingested == 5
	assert schedule.last_watermark == max_wm
	# the connector got the half-open window (last_watermark, now - lag]
	window: WatermarkWindow = env.connector.calls[-1]["watermark"]
	assert window.column == "trans_date_time" and window.from_value == "2026-12-01T00:00:00+00:00"
	assert window.to_value == (NOW - timedelta(seconds=60)).isoformat()
	# staged payload is cleaned up in every outcome
	assert env.storage.list_files("uploads/") == []


def test_pull_dataset_names_are_unique_per_run_and_numeric_window_has_no_upper_bound(env: Env):
	"""1 run = 1 Dataset named {base}_{timestamp}_{run8}; NUMERIC watermark has no `now - lag` upper bound."""
	conn = env.connection()
	schedule = env.schedule(conn, watermark_column="id", watermark_type=WatermarkType.NUMERIC)
	env.connector.outcomes = [
		ExtractResult(row_count=5, bytes_written=9, max_watermark="105"),
		ExtractResult(row_count=5, bytes_written=9, max_watermark="110"),
	]
	r1 = env.service.run_pull(env.service.trigger_schedule(schedule.schedule_id, env.owner).run_id)
	r2 = env.service.run_pull(env.service.trigger_schedule(schedule.schedule_id, env.owner).run_id)

	names = [c["dataset_name"] for c in env.importer.calls]
	assert names[0] != names[1]
	assert all(n.startswith("tx_20261206T120000_") for n in names)
	assert env.connector.calls[0]["watermark"].to_value is None
	assert env.connector.calls[1]["watermark"].from_value == "105"
	assert r1.status == r2.status == IngestionRunStatus.COMPLETED


def test_pull_failure_in_schema_validation_marks_failed_and_keeps_watermark(env: Env):
	"""BR-PM-01..03: importer rejection => FAILED, staged payload removed, watermark untouched."""
	conn = env.connection()
	schedule = env.schedule(conn)
	env.connector.outcomes = [ExtractResult(row_count=5, bytes_written=9, max_watermark="2026-12-02T00:00:00+00:00")]
	env.importer.error = ValueError("schema drift")

	run = env.service.run_pull(env.service.trigger_schedule(schedule.schedule_id, env.owner).run_id)

	assert run.status == IngestionRunStatus.FAILED and "schema drift" in run.error_message
	assert schedule.last_watermark is None
	assert env.storage.list_files("uploads/") == []


def test_trigger_blocked_while_schedule_has_live_run_and_scheduler_respects_policy(env: Env):
	"""A schedule never runs twice at once (same watermark_from would duplicate rows); scheduler honors policy."""
	conn = env.connection()
	schedule = env.schedule(conn)
	first = env.service.trigger_schedule(schedule.schedule_id, env.owner)
	assert first.status == IngestionRunStatus.PENDING
	with pytest.raises(ResourceConflictError):
		env.service.trigger_schedule(schedule.schedule_id, env.owner)

	schedule.next_run_at = NOW - timedelta(minutes=1)
	assert env.service.dispatch_due_schedules() == []  # scheduler_enabled defaults to False

	env.service.settings_service.update_ingestion_policy({"scheduler_enabled": True})
	assert env.service.dispatch_due_schedules() == []  # still blocked by the live PENDING run

	first.status = IngestionRunStatus.COMPLETED
	created = env.service.dispatch_due_schedules()
	assert len(created) == 1 and created[0].schedule_id == schedule.schedule_id
	assert created[0].status == IngestionRunStatus.PENDING
	assert schedule.next_run_at == NOW + timedelta(minutes=60)


def test_schedule_interval_is_configurable_and_bounded_by_policy_minimum(env: Env):
	"""interval_minutes is per schedule; the floor is system_settings `min_interval_minutes` (configurable)."""
	conn = env.connection()
	with pytest.raises(ValueError):
		env.schedule(conn, interval_minutes=5)  # default floor is 15

	env.service.settings_service.update_ingestion_policy({"min_interval_minutes": 5})
	assert env.schedule(conn, interval_minutes=5).interval_minutes == 5

	with pytest.raises(ValueError):
		env.service.settings_service.update_ingestion_policy({"min_interval_minutes": 90, "default_interval_minutes": 60})


def test_push_idempotency_and_archived_project_conflict(env: Env):
	"""INV-011 + idempotency: same key returns the old run (no extra run); ARCHIVED project => ResourceConflictError."""
	pid = env.project.project_id
	env.storage.save_bytes("uploads/push_ingest/a.csv", b"a,b\n1,2\n")
	run1, created1 = env.service.register_push_run(
		project_id=pid, user_id=env.owner, staged_path="uploads/push_ingest/a.csv",
		options={"dataset_name": "batch"}, idempotency_key="k-1", bytes_ingested=9,
	)
	env.storage.save_bytes("uploads/push_ingest/b.csv", b"a,b\n1,2\n")
	run2, created2 = env.service.register_push_run(
		project_id=pid, user_id=env.owner, staged_path="uploads/push_ingest/b.csv",
		options={"dataset_name": "batch"}, idempotency_key="k-1", bytes_ingested=9,
	)

	assert created1 and not created2
	assert run2.run_id == run1.run_id and len(env.runs.rows) == 1
	assert not env.storage.exists("uploads/push_ingest/b.csv")  # duplicate payload is discarded

	env.project.status = ProjectStatus.ARCHIVED
	env.storage.save_bytes("uploads/push_ingest/c.csv", b"x")
	with pytest.raises(ResourceConflictError):
		env.service.register_push_run(
			project_id=pid, user_id=env.owner, staged_path="uploads/push_ingest/c.csv",
			options={}, idempotency_key="k-2", bytes_ingested=1,
		)
	assert not env.storage.exists("uploads/push_ingest/c.csv")
	conn = env.connection()
	with pytest.raises(ResourceConflictError):
		env.service.trigger_pull(
			project_id=pid, user_id=env.owner, connection_id=conn.connection_id,
			resource_spec={"table": "transactions"}, options={},
		)


def test_push_run_imports_dataset_and_auto_detect_never_fails_the_run(env: Env):
	"""Push runs converge on import_dataset; auto_detect stores detection_job_id; detector errors are recorded only."""
	pid = env.project.project_id
	env.storage.save_bytes("uploads/push_ingest/a.csv", b"a,b\n1,2\n")
	run, _ = env.service.register_push_run(
		project_id=pid, user_id=env.owner, staged_path="uploads/push_ingest/a.csv",
		options={"dataset_name": "batch", "auto_detect": True, "use_rules": True}, idempotency_key=None, bytes_ingested=9,
	)

	done = env.service.process_push_run(run.run_id)

	assert done.status == IngestionRunStatus.COMPLETED and done.rows_ingested == 5
	assert done.result_meta["detection_job_id"] == str(env.detections[0])
	assert env.importer.calls[0]["user_id"] == env.owner
	# redelivery of an already-finished run is a no-op
	assert env.service.process_push_run(run.run_id).status == IngestionRunStatus.COMPLETED
	assert len(env.importer.calls) == 1

	def boom(run):
		raise RuntimeError("no active model")

	env.service.detection_starter = boom
	env.storage.save_bytes("uploads/push_ingest/b.csv", b"a,b\n1,2\n")
	run_b, _ = env.service.register_push_run(
		project_id=pid, user_id=env.owner, staged_path="uploads/push_ingest/b.csv",
		options={"dataset_name": "batch2", "auto_detect": True}, idempotency_key=None, bytes_ingested=9,
	)
	done_b = env.service.process_push_run(run_b.run_id)
	assert done_b.status == IngestionRunStatus.COMPLETED
	assert "no active model" in done_b.result_meta["detection_error"]


def test_api_key_validation_enforces_project_scope_expiry_and_revocation(env: Env):
	"""INV-002: key bound to project; expiry/revocation rejected; missing scope rejected; plaintext only returned once."""
	pid = env.project.project_id
	key, raw = env.service.create_api_key(project_id=pid, user_id=env.owner, name="etl", scopes=["ingest:push"])
	assert raw.startswith("usfds_ing_") and key.key_prefix == raw[:12]
	assert raw not in repr(key) and key.key_hash != raw

	assert env.service.authenticate_api_key(raw, pid, required_scopes=["ingest:push"]).key_id == key.key_id
	assert key.last_used_at is not None

	with pytest.raises(PermissionDeniedError):
		env.service.authenticate_api_key(raw, uuid4(), required_scopes=["ingest:push"])  # other project
	with pytest.raises(PermissionDeniedError):
		env.service.authenticate_api_key(raw, pid, required_scopes=["ingest:push", "detection:trigger"])
	with pytest.raises(AuthenticationError):
		env.service.authenticate_api_key("usfds_ing_unknown", pid, required_scopes=["ingest:push"])

	expired, raw_exp = env.service.create_api_key(
		project_id=pid, user_id=env.owner, name="old", scopes=["ingest:push"], expires_at=NOW - timedelta(seconds=1)
	)
	with pytest.raises(AuthenticationError):
		env.service.authenticate_api_key(raw_exp, pid, required_scopes=["ingest:push"])

	env.service.revoke_api_key(key.key_id, pid)
	with pytest.raises(AuthenticationError):
		env.service.authenticate_api_key(raw, pid, required_scopes=["ingest:push"])


def test_connection_secrets_are_encrypted_kept_on_patch_and_delete_blocked_by_active_schedule(env: Env):
	"""INV-004: secret stored only encrypted; update without secret keeps it; connection in use cannot be deleted."""
	conn = env.connection()
	assert conn.has_secret and "s3cr3t" not in conn.encrypted_secret

	before = conn.encrypted_secret
	updated = env.service.update_connection(conn.connection_id, name="core-banking-2", secret=None)
	assert updated.name == "core-banking-2" and updated.encrypted_secret == before

	env.service.update_connection(conn.connection_id, secret={"password": "new"})
	assert env.connections.rows[conn.connection_id].encrypted_secret != before

	schedule = env.schedule(conn)
	with pytest.raises(ResourceConflictError):
		env.service.delete_connection(conn.connection_id)
	schedule.is_enabled = False
	assert env.service.delete_connection(conn.connection_id) is True


def test_pull_decrypts_secret_for_connector_and_applies_policy_limits(env: Env):
	"""Worker Phase 1 decrypts the secret itself; connector receives policy timeouts, nothing secret is in the run row."""
	conn = env.connection()
	env.service.settings_service.update_ingestion_policy({"connect_timeout_seconds": 3, "pull_batch_size": 500})
	env.connector.outcomes = [ExtractResult(row_count=0)]
	run = env.service.trigger_pull(
		project_id=env.project.project_id, user_id=env.owner, connection_id=conn.connection_id,
		resource_spec={"table": "transactions"}, options={"dataset_name": "adhoc"},
	)
	assert "s3cr3t" not in repr(run)

	env.service.run_pull(run.run_id)

	call = env.connector.calls[0]
	assert call["secret"] == {"password": "s3cr3t"}
	assert call["config"]["connect_timeout_seconds"] == 3
	assert call["watermark"] is None  # ad-hoc pull without window


def test_ingestion_policy_defaults_and_validation(env: Env):
	"""P-01: policy has sane defaults, merges partial updates, and rejects invalid values with ValueError."""
	svc = env.service.settings_service
	assert svc.get_ingestion_policy().scheduler_enabled is False
	updated = svc.update_ingestion_policy({"max_file_size_mb": 5})
	assert updated.max_file_size_mb == 5 and svc.get_ingestion_policy().max_file_size_mb == 5
	assert svc.get_ingestion_policy().pull_batch_size == 50_000
	with pytest.raises(ValueError):
		svc.update_ingestion_policy({"max_file_size_mb": 0})
	with pytest.raises(ValueError):
		svc.update_ingestion_policy({"unknown_key": 1})


# ----------------------------- review follow-ups (adversarial review of ISS-070) -----------------------------
def test_update_schedule_resets_watermark_when_table_or_column_changes(env: Env):
	"""A watermark of another table/column would silently skip rows, so it is cleared on such a change."""
	schedule = env.schedule(env.connection())
	schedule.last_watermark = "2026-12-01T00:00:00+00:00"
	env.service.update_schedule(schedule.schedule_id, env.project.project_id, name="renamed")
	assert schedule.last_watermark == "2026-12-01T00:00:00+00:00"
	env.service.update_schedule(schedule.schedule_id, env.project.project_id, resource_spec={"table": "other"})
	assert schedule.last_watermark is None


def test_run_owner_is_revalidated_and_import_failure_rolls_back_before_failing(env: Env):
	"""Schedules run as their owner: a disabled/de-privileged owner fails the run. A failed import drops half-applied state."""
	calls: List[str] = []

	def deny(user_id, project_id, auto_detect):
		raise PermissionDeniedError("owner disabled")

	env.service.rollback = lambda: calls.append("rollback")
	env.service.owner_validator = deny
	schedule = env.schedule(env.connection())
	run = env.service.run_pull(env.service.trigger_schedule(schedule.schedule_id, env.owner).run_id)
	assert run.status == IngestionRunStatus.FAILED and "owner disabled" in run.error_message
	assert env.connector.calls == []  # nothing was pulled

	env.service.owner_validator = None
	env.connector.outcomes = [ExtractResult(row_count=5, bytes_written=9, max_watermark="2026-12-02T00:00:00+00:00")]
	env.importer.error = ValueError("profiling blew up")
	run = env.service.run_pull(env.service.trigger_schedule(schedule.schedule_id, env.owner).run_id)
	assert run.status == IngestionRunStatus.FAILED and calls == ["rollback"]


def test_stale_running_run_is_failed_but_fresh_one_is_left_alone(env: Env):
	"""A worker that died mid-extract leaves RUNNING forever; redelivery recovers it only after the stale timeout."""
	schedule = env.schedule(env.connection())
	run = env.service.trigger_schedule(schedule.schedule_id, env.owner)
	run.status = IngestionRunStatus.RUNNING
	run.started_at = NOW - timedelta(minutes=5)
	assert env.service.fail_if_stale(run.run_id) is None and run.status == IngestionRunStatus.RUNNING
	run.started_at = NOW - timedelta(hours=7)  # default stale_run_timeout_minutes = 360
	assert env.service.fail_if_stale(run.run_id).status == IngestionRunStatus.FAILED


def test_verify_api_key_is_read_only_and_rejects_unknown_and_revoked_keys(env: Env):
	"""The Push API rejects junk keys before reading the body; verifying never writes `last_used_at`."""
	key, raw = env.service.create_api_key(env.project.project_id, env.owner, "bank")
	assert env.service.verify_api_key(raw).key_id == key.key_id and key.last_used_at is None
	with pytest.raises(AuthenticationError):
		env.service.verify_api_key("usfds_junk")
	env.service.revoke_api_key(key.key_id, env.project.project_id)
	with pytest.raises(AuthenticationError):
		env.service.verify_api_key(raw)


def test_dataset_name_truncated_to_100_and_auto_detect_registers_inference_pending_labels(env: Env):
	"""ISS-070 + ISS-071: _dataset_name never exceeds 100 chars (PG String(100)), and auto_detect=True passes INFERENCE/PENDING_LABELS/allow_lock_schema=False on both Pull and Push."""
	from usfds_core.domain.entities.enums import DatasetPurpose, TrainingReadiness

	pid = env.project.project_id
	long_base = "x" * 160
	env.storage.save_bytes("uploads/push_ingest/long.csv", b"a,b\n1,2\n")
	push_run, _ = env.service.register_push_run(
		project_id=pid,
		user_id=env.owner,
		staged_path="uploads/push_ingest/long.csv",
		options={"dataset_name": long_base, "auto_detect": True},
		idempotency_key=None,
		bytes_ingested=8,
	)
	env.service.process_push_run(push_run.run_id)
	push_call = env.importer.calls[-1]
	assert len(push_call["dataset_name"]) <= 100
	assert push_call["dataset_purpose"] == DatasetPurpose.INFERENCE
	assert push_call["training_readiness"] == TrainingReadiness.PENDING_LABELS
	assert push_call["allow_lock_schema"] is False

	conn = env.connection()
	env.connector.outcomes = [ExtractResult(row_count=3, bytes_written=10, max_watermark="2026-12-03T00:00:00+00:00")]
	pull_run = env.service.trigger_pull(
		project_id=pid,
		user_id=env.owner,
		connection_id=conn.connection_id,
		resource_spec={"table": "transactions"},
		options={"dataset_name": long_base, "auto_detect": True},
	)
	env.service.run_pull(pull_run.run_id)
	pull_call = env.importer.calls[-1]
	assert len(pull_call["dataset_name"]) <= 100
	assert pull_call["dataset_purpose"] == DatasetPurpose.INFERENCE
	assert pull_call["training_readiness"] == TrainingReadiness.PENDING_LABELS
	assert pull_call["allow_lock_schema"] is False


def test_update_schedule_blocks_spec_change_during_live_run_and_inactive_preview_fails(env: Env):
	"""ISS-070: Cannot edit table/watermark while a live run exists; project cannot preview an inactive connection."""
	conn = env.connection()
	schedule = env.schedule(conn)
	env.service.trigger_schedule(schedule.schedule_id, env.owner)
	with pytest.raises(ResourceConflictError):
		env.service.update_schedule(schedule.schedule_id, env.project.project_id, resource_spec={"table": "other"})

	conn.is_active = False
	env.service.connection_repo.save(conn)
	with pytest.raises(ValueError, match="vô hiệu hóa"):
		env.service.list_resources(conn.connection_id, project_id=env.project.project_id)
	with pytest.raises(ValueError, match="vô hiệu hóa"):
		env.service.preview(conn.connection_id, project_id=env.project.project_id, spec={"table": "transactions"})
