"""Infra tests for ingestion persistence (ISS-070, plan M2): atomic claim, FKs, settings JSON, API key hash."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from usfds_core.domain.entities.enums import DataSourceType, IngestionRunStatus, WatermarkType
from usfds_core.domain.entities.ingestion import (
	DataSourceConnection,
	IngestionApiKey,
	IngestionRun,
	IngestionSchedule,
)
from usfds_core.domain.entities.system import Project, User
from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.services.data_management.system_settings_service import SystemSettingsService
from usfds_infra.database import (
	SqlDataSourceConnectionRepository,
	SqlIngestionApiKeyRepository,
	SqlIngestionRunRepository,
	SqlIngestionScheduleRepository,
	SqlSystemSettingsRepository,
	SqliteProjectRepository,
	SqlUserRepository,
)

NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def seeded(db_session):
	user = SqlUserRepository(db_session).save(User(username=f"u-{uuid4().hex[:6]}"))
	project = SqliteProjectRepository(db_session).save(Project(project_name="P", user_id=user.user_id))
	conn = SqlDataSourceConnectionRepository(db_session).save(
		DataSourceConnection(
			name="bank", connector_type=DataSourceType.SQL_DATABASE, user_id=user.user_id,
			non_secret_config={"host": "db"}, encrypted_secret="gAAAA-cipher",
		)
	)
	db_session.commit()
	return user, project, conn


def _schedule(user, project, conn, **kw) -> IngestionSchedule:
	args = dict(
		project_id=project.project_id, connection_id=conn.connection_id, user_id=user.user_id, name="tx",
		resource_spec={"table": "transactions"}, watermark_column="ts", watermark_type=WatermarkType.TIMESTAMP,
		interval_minutes=30, next_run_at=NOW - timedelta(minutes=1),
	)
	args.update(kw)
	return IngestionSchedule(**args)


def test_ingestion_repos_atomic_claim_and_cascade_fks(db_session, session_factory, seeded):
	"""INV-006 / concurrency: a due schedule is claimed exactly once, and not while a live run exists."""
	user, project, conn = seeded
	schedules = SqlIngestionScheduleRepository(db_session)
	runs = SqlIngestionRunRepository(db_session)
	sch = schedules.save(_schedule(user, project, conn))
	db_session.commit()
	stale_before = NOW - timedelta(hours=6)

	first = schedules.claim_due_schedules(NOW, stale_before)
	db_session.commit()
	second = schedules.claim_due_schedules(NOW, stale_before)

	assert [s.schedule_id for s in first] == [sch.schedule_id]
	assert first[0].next_run_at == NOW + timedelta(minutes=30)
	assert second == []

	# a second replica (own session) racing on the stale snapshot cannot claim the same cycle either
	with session_factory() as other:
		assert SqlIngestionScheduleRepository(other).claim_due_schedules(NOW, stale_before) == []

	# live run blocks the next claim even when due again; a stale one does not
	sch.next_run_at = NOW - timedelta(minutes=1)
	schedules.save(sch)
	run = runs.save(IngestionRun(
		project_id=project.project_id, user_id=user.user_id, source_type=DataSourceType.SQL_DATABASE,
		schedule_id=sch.schedule_id, created_at=NOW - timedelta(minutes=5),
	))
	db_session.commit()
	assert schedules.claim_due_schedules(NOW, stale_before) == []
	assert runs.has_live_run_for_schedule(sch.schedule_id, stale_before) is True
	assert runs.has_live_run_for_schedule(sch.schedule_id, NOW) is False  # run older than stale_before => dead

	run.status = IngestionRunStatus.COMPLETED
	runs.save(run)
	assert len(schedules.claim_due_schedules(NOW, stale_before)) == 1

	# disabled schedules are never claimed
	sch.is_enabled, sch.next_run_at = False, NOW - timedelta(minutes=1)
	schedules.save(sch)
	assert schedules.claim_due_schedules(NOW, stale_before) == []


def test_ingestion_fk_rules_restrict_connection_delete_and_set_null_on_runs(db_session, seeded):
	"""FK contract: schedule RESTRICTs connection delete; runs keep history (SET NULL) when source rows go away."""
	user, project, conn = seeded
	conns = SqlDataSourceConnectionRepository(db_session)
	schedules = SqlIngestionScheduleRepository(db_session)
	runs = SqlIngestionRunRepository(db_session)
	sch = schedules.save(_schedule(user, project, conn))
	run = runs.save(IngestionRun(
		project_id=project.project_id, user_id=user.user_id, source_type=DataSourceType.SQL_DATABASE,
		connection_id=conn.connection_id, schedule_id=sch.schedule_id, idempotency_key="k1",
	))
	db_session.commit()

	with pytest.raises(IntegrityError):
		conns.delete(conn.connection_id)
	db_session.rollback()

	assert schedules.delete(sch.schedule_id) is True
	assert conns.delete(conn.connection_id) is True
	db_session.commit()
	kept = runs.get_by_id(run.run_id)
	assert kept is not None and kept.schedule_id is None and kept.connection_id is None

	# UQ(project_id, idempotency_key)
	assert runs.get_by_idempotency_key(project.project_id, "k1").run_id == run.run_id
	with pytest.raises(IntegrityError):
		runs.save(IngestionRun(
			project_id=project.project_id, user_id=user.user_id, source_type=DataSourceType.PUSH_API, idempotency_key="k1",
		))
	db_session.rollback()


def test_system_settings_round_trips_policy_json_and_api_key_stores_only_hash(db_session, seeded):
	"""P-01: ingestion.policy survives a JSON round trip; INV-004: API keys are persisted as hash + prefix only."""
	user, project, _ = seeded
	settings_repo = SqlSystemSettingsRepository(db_session)
	service = SystemSettingsService(settings_repo)
	assert service.get_ingestion_policy().max_file_size_mb == 1024
	service.update_ingestion_policy({"max_file_size_mb": 7, "scheduler_enabled": True}, updated_by_user_id=user.user_id)
	db_session.commit()
	db_session.expire_all()

	stored = settings_repo.get("ingestion.policy")
	assert stored.value["max_file_size_mb"] == 7 and stored.updated_by_user_id == user.user_id
	assert [s.setting_key for s in settings_repo.list_by_category("ingestion")] == ["ingestion.policy"]
	assert settings_repo.upsert(SystemSetting(setting_key="graph.limits", category="graph", value={"a": 1})).value == {"a": 1}

	keys = SqlIngestionApiKeyRepository(db_session)
	key = keys.save(IngestionApiKey(
		project_id=project.project_id, user_id=user.user_id, name="etl", key_prefix="usfds_ing_ab",
		key_hash="f" * 64, scopes=["ingest:push"], expires_at=NOW,
	))
	db_session.commit()
	assert keys.get_by_hash("f" * 64).key_id == key.key_id
	assert keys.get_by_hash("nope") is None
	assert keys.list_by_project(project.project_id)[0].expires_at == NOW
	assert keys.get_by_id(key.key_id).scopes == ["ingest:push"]


def test_create_active_run_enforces_single_live_run_and_expires_stale(db_session, seeded):
	"""DB partial index blocks duplicate live runs on same schedule; expire_stale_runs_for_schedule unblocks safely."""
	from usfds_core.domain.exceptions import ResourceConflictError

	user, project, conn = seeded
	schedules = SqlIngestionScheduleRepository(db_session)
	runs = SqlIngestionRunRepository(db_session)
	sch = schedules.save(_schedule(user, project, conn))
	db_session.flush()

	stale_run = runs.create_active_run(
		IngestionRun(
			project_id=project.project_id,
			user_id=user.user_id,
			source_type=DataSourceType.SQL_DATABASE,
			connection_id=conn.connection_id,
			schedule_id=sch.schedule_id,
			status=IngestionRunStatus.PENDING,
			created_at=NOW - timedelta(hours=3),
		)
	)
	with pytest.raises(ResourceConflictError):
		runs.create_active_run(
			IngestionRun(
				project_id=project.project_id,
				user_id=user.user_id,
				source_type=DataSourceType.SQL_DATABASE,
				connection_id=conn.connection_id,
				schedule_id=sch.schedule_id,
				status=IngestionRunStatus.PENDING,
				created_at=NOW,
			)
		)

	expired = runs.expire_stale_runs_for_schedule(sch.schedule_id, NOW - timedelta(minutes=30), NOW)
	assert expired == 1
	assert runs.get_by_id(stale_run.run_id).status == IngestionRunStatus.FAILED

	fresh = runs.create_active_run(
		IngestionRun(
			project_id=project.project_id,
			user_id=user.user_id,
			source_type=DataSourceType.SQL_DATABASE,
			connection_id=conn.connection_id,
			schedule_id=sch.schedule_id,
			status=IngestionRunStatus.PENDING,
			created_at=NOW,
		)
	)
	assert fresh.status == IngestionRunStatus.PENDING
