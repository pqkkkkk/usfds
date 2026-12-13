"""Infra acceptance tests for Fernet secret encryption, SSRF guard, and stale SYNCING recovery (ISS-074)."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from cryptography.fernet import Fernet
import pytest

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, GraphSyncStatus, OlapSyncStatus
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.entities.system import Project, User
from usfds_core.domain.schemas.storage_engine_config import StorageEngineDomain
from usfds_core.services.system.storage_engine_service import StorageEngineConfigService
from usfds_infra.database import (
	SqlGraphSyncRepository,
	SqlOlapSyncRepository,
	SqlSystemSettingsRepository,
	SqlUserRepository,
	SqliteDetectionJobRepository,
	SqliteProjectRepository,
)
from usfds_infra.security.secret_cipher import build_secret_cipher
from usfds_infra.storage_engines.runtime import StorageEngineRuntimeResolver


def _make_services(db_session, *, encryption_key=None, auth_mode="required", allow_loopback=False):
	cipher = build_secret_cipher(
		encryption_key=encryption_key,
		fallback_secret="test-jwt-secret",
		require_explicit_key=(auth_mode == "required"),
	)
	resolver = StorageEngineRuntimeResolver(
		secret_cipher=cipher,
		file_storage=None,
		auth_mode=auth_mode,
		has_encryption_key=bool(encryption_key),
		allow_loopback=allow_loopback,
	)
	settings_repo = SqlSystemSettingsRepository(db_session)
	config_svc = StorageEngineConfigService(
		settings_repo=settings_repo,
		runtime_resolver=resolver,
		secret_cipher=cipher,
	)
	return settings_repo, resolver, config_svc


def test_storage_engine_config_encrypts_secrets_and_preserves_on_blank_update(db_session):
	"""ISS-074 / INV-004: ClickHouse password & Apache AGE db_url are stored encrypted with Fernet, never leaked, and preserved when secret patch is blank."""
	key = Fernet.generate_key().decode()
	settings_repo, resolver, config_svc = _make_services(db_session, encryption_key=key)

	# Save ClickHouse config with password
	config_svc.update_config(
		StorageEngineDomain.OLAP,
		{"clickhouse": {"host": "ch.internal", "port": 8123, "username": "analyst", "database": "usfds"}},
		secret_updates={"password": "super-secret-ch-password"},
		actor_username="admin",
	)
	db_session.commit()

	raw_row = settings_repo.get("storage_engine.olap")
	assert raw_row is not None
	assert "super-secret-ch-password" not in str(raw_row.value)
	assert raw_row.value["clickhouse"]["encrypted_secret"]

	# Update port with blank password -> existing encrypted secret MUST be preserved
	config_svc.update_config(
		StorageEngineDomain.OLAP,
		{"clickhouse": {"port": 8443}},
		secret_updates={"password": ""},
		actor_username="admin",
	)
	db_session.commit()

	ch_cfg = resolver.resolve_clickhouse_config(config_svc.get_olap_settings())
	assert ch_cfg.host == "ch.internal"
	assert ch_cfg.port == 8443
	assert ch_cfg.password == "super-secret-ch-password"

	# Save Apache AGE custom db_url -> encrypted & masked
	config_svc.update_config(
		StorageEngineDomain.GRAPH,
		{"apache_age": {"graph_name": "fraud_graph", "use_primary_db": False}},
		secret_updates={"db_url": "postgresql+psycopg://age_user:top-secret-db-pw@pg-graph.internal:5432/graphdb"},
		actor_username="admin",
	)
	db_session.commit()

	raw_graph = settings_repo.get("storage_engine.graph")
	assert raw_graph is not None
	assert "top-secret-db-pw" not in str(raw_graph.value)
	assert "***" in (raw_graph.value["apache_age"]["masked_db_url"] or "")
	assert resolver.resolve_age_db_url(config_svc.get_graph_settings()) == (
		"postgresql+psycopg://age_user:top-secret-db-pw@pg-graph.internal:5432/graphdb"
	)

	admin_view = config_svc.get_admin_config_view()
	assert admin_view["olap"]["clickhouse"]["has_secret"] is True
	assert admin_view["graph"]["apache_age"]["has_secret"] is True
	assert "super-secret-ch-password" not in str(admin_view)
	assert "top-secret-db-pw" not in str(admin_view)


def test_storage_engine_config_rejects_secret_without_key_in_required_mode(db_session):
	"""ISS-074 / INV-004: In auth_mode=required without USFDS_CREDENTIALS_ENCRYPTION_KEY, saving a secret fails fast via DisabledSecretCipher."""
	settings_repo, _resolver, config_svc = _make_services(db_session, encryption_key=None, auth_mode="required")

	with pytest.raises(ValueError, match="USFDS_CREDENTIALS_ENCRYPTION_KEY"):
		config_svc.update_config(
			StorageEngineDomain.OLAP,
			{"clickhouse": {"host": "ch.internal", "port": 8123}},
			secret_updates={"password": "plaintext-must-fail"},
		)
	assert settings_repo.get("storage_engine.olap") is None


def test_storage_engine_ssrf_blocks_cloud_metadata_host(db_session):
	"""ISS-074 / INV-004: Cloud metadata, CGNAT, and loopback SSRF targets are rejected even with partial blocked_cidrs_csv; env password fallback respects host changes."""
	key = Fernet.generate_key().decode()
	cipher = build_secret_cipher(encryption_key=key, fallback_secret="test-jwt-secret", require_explicit_key=True)
	resolver = StorageEngineRuntimeResolver(
		secret_cipher=cipher,
		file_storage=None,
		auth_mode="required",
		has_encryption_key=True,
		allow_loopback=False,
		blocked_cidrs_csv="169.254.0.0/16,fe80::/10,127.0.0.0/8",
		clickhouse_host="env-ch.internal",
		clickhouse_password="env-ch-password",
	)
	config_svc = StorageEngineConfigService(
		settings_repo=SqlSystemSettingsRepository(db_session),
		runtime_resolver=resolver,
		secret_cipher=cipher,
	)

	for bad_host in ("169.254.169.254", "metadata.google.internal", "127.0.0.1", "localhost", "100.64.0.1", "fd00:ec2::254"):
		with pytest.raises(ValueError):
			config_svc.update_config(
				StorageEngineDomain.OLAP,
				{"clickhouse": {"host": bad_host, "port": 8123}},
			)
		with pytest.raises(ValueError):
			resolver.test_engine_connection(
				StorageEngineDomain.OLAP,
				"clickhouse",
				{"clickhouse": {"host": bad_host, "port": 8123}},
			)

	with pytest.raises(ValueError):
		config_svc.update_config(
			StorageEngineDomain.GRAPH,
			{"apache_age": {"use_primary_db": False}},
			secret_updates={"db_url": "postgresql://u:p@169.254.169.254:5432/db"},
		)

	# Changing ClickHouse host via UI without new secret does not reuse .env password for the new host
	config_svc.update_config(
		StorageEngineDomain.OLAP,
		{"clickhouse": {"host": "new-ch.internal", "port": 8123}},
	)
	resolved_ch = resolver.resolve_clickhouse_config(config_svc.get_olap_settings())
	assert resolved_ch.password == ""
	assert config_svc.get_admin_config_view()["olap"]["clickhouse"]["has_secret"] is False


def test_stale_syncing_records_are_recovered_to_failed(db_session):
	"""ISS-074 / INV-008: Stale SYNCING rows in olap_sync_state & graph_sync_state older than cutoff transition to FAILED while fresh SYNCING rows stay untouched."""
	user_id = uuid4()
	project_id = uuid4()
	stale_job_id = uuid4()
	fresh_job_id = uuid4()

	SqlUserRepository(db_session).save(
		User(user_id=user_id, username="sync_tester", email="sync@test.local", password_hash="x")
	)
	SqliteProjectRepository(db_session).save(
		Project(project_id=project_id, user_id=user_id, project_name="Sync Recovery Proj")
	)
	job_repo = SqliteDetectionJobRepository(db_session)
	for jid, name in ((stale_job_id, "stale"), (fresh_job_id, "fresh")):
		job_repo.save(
			DetectionJob(
				job_id=jid,
				project_id=project_id,
				user_id=user_id,
				job_name=name,
				output_path=f"datasets/{project_id}/inferences/{jid}/predictions.parquet",
				status=DetectionJobStatus.COMPLETED,
			)
		)

	now = datetime.now(timezone.utc)
	stale_ts = now - timedelta(minutes=45)
	fresh_ts = now - timedelta(minutes=2)
	cutoff = now - timedelta(minutes=30)

	olap_repo = SqlOlapSyncRepository(db_session)
	olap_repo.upsert(OlapSyncRecord(project_id=project_id, engine_id="clickhouse", detection_job_id=stale_job_id, status=OlapSyncStatus.SYNCING, updated_at=stale_ts))
	olap_repo.upsert(OlapSyncRecord(project_id=project_id, engine_id="clickhouse", detection_job_id=fresh_job_id, status=OlapSyncStatus.SYNCING, updated_at=fresh_ts))

	graph_repo = SqlGraphSyncRepository(db_session)
	graph_repo.upsert(GraphSyncRecord(project_id=project_id, engine_id="apache_age", detection_job_id=stale_job_id, status=GraphSyncStatus.SYNCING, updated_at=stale_ts))
	graph_repo.upsert(GraphSyncRecord(project_id=project_id, engine_id="apache_age", detection_job_id=fresh_job_id, status=GraphSyncStatus.SYNCING, updated_at=fresh_ts))
	db_session.commit()

	olap_recovered = olap_repo.fail_stale_syncing("clickhouse", cutoff, "Timed out in SYNCING state")
	graph_recovered = graph_repo.fail_stale_syncing("apache_age", cutoff, "Timed out in SYNCING state")
	db_session.commit()

	assert olap_recovered == 1
	assert graph_recovered == 1

	assert olap_repo.get_by_project_engine_job(project_id, "clickhouse", stale_job_id).status == OlapSyncStatus.FAILED
	assert olap_repo.get_by_project_engine_job(project_id, "clickhouse", fresh_job_id).status == OlapSyncStatus.SYNCING
	assert graph_repo.get_by_key(project_id, "apache_age", stale_job_id).status == GraphSyncStatus.FAILED
	assert graph_repo.get_by_key(project_id, "apache_age", fresh_job_id).status == GraphSyncStatus.SYNCING


def test_workload_inspector_counts_active_syncing_and_stale_recovery_across_engines(db_session):
	"""ISS-074 / INV-008: SqlActiveWorkloadInspector counts SYNCING OLAP/Graph rows (not PENDING/SYNCED/FAILED) and fail_stale_syncing(None, ...) cleans all engines."""
	from usfds_infra.storage_engines import SqlActiveWorkloadInspector

	user_id = uuid4()
	project_id = uuid4()
	j_syncing = uuid4()
	j_pending = uuid4()
	j_synced = uuid4()
	j_failed = uuid4()

	SqlUserRepository(db_session).save(
		User(user_id=user_id, username="wl_tester", email="wl@test.local", password_hash="x")
	)
	SqliteProjectRepository(db_session).save(
		Project(project_id=project_id, user_id=user_id, project_name="Workload Inspector Proj")
	)
	job_repo = SqliteDetectionJobRepository(db_session)
	for jid, name in (
		(j_syncing, "syncing"),
		(j_pending, "pending"),
		(j_synced, "synced"),
		(j_failed, "failed"),
	):
		job_repo.save(
			DetectionJob(
				job_id=jid,
				project_id=project_id,
				user_id=user_id,
				job_name=name,
				output_path=f"datasets/{project_id}/inferences/{jid}/predictions.parquet",
				status=DetectionJobStatus.COMPLETED,
			)
		)

	now = datetime.now(timezone.utc)
	stale_ts = now - timedelta(hours=1)
	olap_repo = SqlOlapSyncRepository(db_session)
	olap_repo.upsert(OlapSyncRecord(project_id=project_id, engine_id="clickhouse", detection_job_id=j_syncing, status=OlapSyncStatus.SYNCING, updated_at=stale_ts))
	olap_repo.upsert(OlapSyncRecord(project_id=project_id, engine_id="clickhouse", detection_job_id=j_pending, status=OlapSyncStatus.PENDING, updated_at=now))
	olap_repo.upsert(OlapSyncRecord(project_id=project_id, engine_id="clickhouse", detection_job_id=j_synced, status=OlapSyncStatus.SYNCED, updated_at=now))
	olap_repo.upsert(OlapSyncRecord(project_id=project_id, engine_id="clickhouse", detection_job_id=j_failed, status=OlapSyncStatus.FAILED, updated_at=now))

	graph_repo = SqlGraphSyncRepository(db_session)
	graph_repo.upsert(GraphSyncRecord(project_id=project_id, engine_id="apache_age", detection_job_id=j_syncing, status=GraphSyncStatus.SYNCING, updated_at=stale_ts))
	graph_repo.upsert(GraphSyncRecord(project_id=project_id, engine_id="apache_age", detection_job_id=j_pending, status=GraphSyncStatus.PENDING, updated_at=now))
	db_session.commit()

	inspector = SqlActiveWorkloadInspector(db_session)
	summary = inspector.get_active_workloads()
	assert summary.olap_sync_jobs == 1
	assert summary.graph_sync_jobs == 1
	assert summary.total == 2

	cutoff = now - timedelta(minutes=30)
	assert olap_repo.fail_stale_syncing(None, cutoff, "Recovered across engines") == 1
	assert graph_repo.fail_stale_syncing(None, cutoff, "Recovered across engines") == 1
	db_session.commit()

	summary_after = inspector.get_active_workloads()
	assert summary_after.olap_sync_jobs == 0
	assert summary_after.graph_sync_jobs == 0
	assert summary_after.total == 0

