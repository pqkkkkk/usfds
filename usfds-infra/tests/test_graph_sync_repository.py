"""M2 acceptance tests for graph_sync_state migration, PostgreSQL compatibility, upsert & cascade delete (ISS-066 / INV-006 / INV-015)."""
from datetime import datetime, timezone
import io
from contextlib import redirect_stdout
from uuid import uuid4

from alembic import command

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, GraphSyncStatus
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database import (
	SqlGraphSyncRepository,
	SqlUserRepository,
	SqliteDetectionJobRepository,
	SqliteProjectRepository,
	create_session_factory,
	create_sqlite_engine,
	init_db,
)
from usfds_infra.database.migrate import alembic_config, head_revisions, schema_drift


def test_graph_sync_state_migration_pg_compat_and_upsert(tmp_path):
	"""ISS-066 / INV-006: graph_sync_state has 1 head, 0 drift, valid PG DDL, idempotent upsert & ON DELETE CASCADE."""
	assert len(head_revisions()) == 1

	# Offline PostgreSQL SQL render includes graph_sync_state & unique constraint
	output = io.StringIO()
	with redirect_stdout(output):
		command.upgrade(alembic_config("postgresql+psycopg://usfds@localhost/usfds"), "head", sql=True)
	pg_sql = output.getvalue()
	assert "CREATE TABLE IF NOT EXISTS graph_sync_state" in pg_sql
	assert "uq_graph_sync_state_project_engine_job" in pg_sql

	engine = create_sqlite_engine(tmp_path / "graph_sync.db")
	init_db(engine)
	assert schema_drift(engine) == []

	factory = create_session_factory(engine)
	user_id = uuid4()
	project_id = uuid4()
	job_id = uuid4()
	now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)

	with factory() as session:
		SqlUserRepository(session).save(
			User(user_id=user_id, username="sync_tester", email="sync@usfds.local", password_hash="h")
		)
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=user_id, project_name="Graph Sync Proj")
		)
		SqliteDetectionJobRepository(session).save(
			DetectionJob(
				job_id=job_id,
				project_id=project_id,
				user_id=user_id,
				input_path="datasets/p/in.parquet",
				output_path="datasets/p/out.parquet",
				status=DetectionJobStatus.COMPLETED,
				created_at=now,
			)
		)
		repo = SqlGraphSyncRepository(session)
		created = repo.upsert(
			GraphSyncRecord(
				project_id=project_id,
				engine_id="apache_age",
				detection_job_id=job_id,
				status=GraphSyncStatus.PENDING,
				attempt_count=0,
			)
		)
		assert created.status == GraphSyncStatus.PENDING

		# Upsert same (project_id, engine_id, detection_job_id) updates in place
		updated = repo.upsert(
			GraphSyncRecord(
				project_id=project_id,
				engine_id="apache_age",
				detection_job_id=job_id,
				status=GraphSyncStatus.SYNCED,
				nodes_synced=42,
				edges_synced=17,
				source_fingerprint="sha256:abc",
				attempt_count=1,
				synced_at=now,
			)
		)
		session.commit()

	with factory() as session:
		repo = SqlGraphSyncRepository(session)
		rows = repo.list_by_project(project_id, engine_id="apache_age")
		assert len(rows) == 1
		assert rows[0].sync_id == created.sync_id
		assert rows[0].status == GraphSyncStatus.SYNCED
		assert rows[0].nodes_synced == 42
		assert rows[0].edges_synced == 17
		assert rows[0].attempt_count == 1
		assert rows[0].synced_at is not None

		# Delete project cascades graph_sync_state rows
		SqliteProjectRepository(session).delete(project_id)
		session.commit()

	with factory() as session:
		assert SqlGraphSyncRepository(session).list_by_project(project_id) == []

	engine.dispose()
