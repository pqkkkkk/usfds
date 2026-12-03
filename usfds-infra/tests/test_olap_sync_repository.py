"""M2 acceptance tests: olap_sync_state migration, PG compatibility, upsert & cascade delete (ISS-067, INV-006)."""

from datetime import datetime, timezone
from uuid import uuid4

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, OlapSyncStatus
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database import (
	SqlUserRepository,
	SqliteDetectionJobRepository,
	SqliteProjectRepository,
)
from usfds_infra.database.migrate import head_revisions, schema_drift


def test_olap_sync_state_migration_pg_compat_and_upsert(db_engine, db_session):
	"""ISS-067 / INV-006 / INV-015: olap_sync_state has single head, zero drift, upsert idempotency & cascade delete."""
	from usfds_infra.database.repos.olap_sync import SqlOlapSyncRepository

	assert len(head_revisions()) == 1
	assert schema_drift(db_engine) == []

	user = User(
		user_id=uuid4(), username="olap_tester", email="olap@usfds.local",
		full_name="OLAP Tester", password_hash="hash",
	)
	SqlUserRepository(db_session).save(user)

	project = Project(project_id=uuid4(), user_id=user.user_id, project_name="OLAP Repo Test")
	SqliteProjectRepository(db_session).save(project)

	job1 = DetectionJob(
		job_id=uuid4(), project_id=project.project_id, user_id=user.user_id,
		job_name="Job A", input_path="in.parquet", output_path="out/a.parquet",
		status=DetectionJobStatus.COMPLETED, total_records=100,
	)
	job2 = DetectionJob(
		job_id=uuid4(), project_id=project.project_id, user_id=user.user_id,
		job_name="Job B", input_path="in.parquet", output_path="out/b.parquet",
		status=DetectionJobStatus.COMPLETED, total_records=200,
	)
	job_repo = SqliteDetectionJobRepository(db_session)
	job_repo.save(job1)
	job_repo.save(job2)

	repo = SqlOlapSyncRepository(db_session)

	# 1. Insert PENDING record
	rec1 = repo.upsert(OlapSyncRecord(
		project_id=project.project_id,
		engine_id="clickhouse",
		detection_job_id=job1.job_id,
		status=OlapSyncStatus.PENDING,
		records_synced=0,
		source_fingerprint="out/a.parquet",
		attempt_count=1,
	))
	assert rec1.status == OlapSyncStatus.PENDING
	assert rec1.attempt_count == 1

	# 2. Upsert same (project_id, engine_id, detection_job_id) updates in-place
	now = datetime.now(timezone.utc)
	rec1_updated = repo.upsert(OlapSyncRecord(
		project_id=project.project_id,
		engine_id="clickhouse",
		detection_job_id=job1.job_id,
		status=OlapSyncStatus.SYNCED,
		records_synced=100,
		source_fingerprint="out/a.parquet",
		attempt_count=2,
		synced_at=now,
	))
	assert rec1_updated.sync_id == rec1.sync_id
	assert rec1_updated.status == OlapSyncStatus.SYNCED
	assert rec1_updated.records_synced == 100
	assert rec1_updated.attempt_count == 2
	assert rec1_updated.synced_at is not None

	# 3. Insert second job & verify list_by_project / filter by engine_id
	repo.upsert(OlapSyncRecord(
		project_id=project.project_id,
		engine_id="clickhouse",
		detection_job_id=job2.job_id,
		status=OlapSyncStatus.FAILED,
		error_message="Connection refused",
		attempt_count=1,
	))
	listed = repo.list_by_project(project.project_id, engine_id="clickhouse")
	assert len(listed) == 2
	assert repo.list_by_project(project.project_id, engine_id="bigquery") == []

	fetched = repo.get_by_project_engine_job(project.project_id, "clickhouse", job2.job_id)
	assert fetched is not None
	assert fetched.status == OlapSyncStatus.FAILED
	assert fetched.error_message == "Connection refused"

	# 4. Delete by project/engine
	deleted = repo.delete_by_project(project.project_id, engine_id="clickhouse")
	assert deleted == 2
	assert repo.list_by_project(project.project_id) == []

	# 5. ON DELETE CASCADE when parent DetectionJob is deleted
	from usfds_infra.database.models import DetectionJobModel

	repo.upsert(OlapSyncRecord(
		project_id=project.project_id,
		engine_id="clickhouse",
		detection_job_id=job1.job_id,
		status=OlapSyncStatus.SYNCED,
		records_synced=100,
	))
	db_session.commit()
	assert repo.get_by_project_engine_job(project.project_id, "clickhouse", job1.job_id) is not None

	parent_job_row = db_session.get(DetectionJobModel, str(job1.job_id))
	assert parent_job_row is not None
	db_session.delete(parent_job_row)
	db_session.commit()
	assert repo.get_by_project_engine_job(project.project_id, "clickhouse", job1.job_id) is None
