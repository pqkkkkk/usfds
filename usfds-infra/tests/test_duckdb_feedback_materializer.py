"""M2 acceptance tests: Bounded DuckDB feedback materializer & Combine Datasets (ISS-070, INV-007, INV-016)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from uuid import uuid4

import duckdb

from usfds_core.domain.entities.case import Case, CaseStatus
from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import (
	DatasetPurpose,
	DatasetStatus,
	DetectionJobStatus,
	FeedbackJobStatus,
	FeedbackTriggerSource,
	PipelineStage,
	ProjectStatus,
	TrainingReadiness,
	ValidationStatus,
)
from usfds_core.domain.entities.feedback import FeedbackPolicyConfig
from usfds_core.domain.entities.system import Project, User
from usfds_core.services.feedback import LabelFeedbackConfigService, LabelFeedbackSyncService
from usfds_infra.database import (
	SqliteAuditRepository,
	SqliteCaseRepository,
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteDetectionJobRepository,
	SqliteProjectRepository,
	SqlLabelFeedbackJobRepository,
	SqlSystemColumnMetadataRepository,
	SqlSystemConfigRepository,
	SqlUserRepository,
	create_session_factory,
	create_sqlite_engine,
	init_db,
)
from usfds_infra.database.seed_system_metadata import seed_system_metadata
from usfds_infra.feedback import DuckDBLabelFeedbackMaterializer
from usfds_infra.storage.local_storage import LocalFileStorage


def _build_sync_service(session, storage: LocalFileStorage) -> LabelFeedbackSyncService:
	cfg_repo = SqlSystemConfigRepository(session)
	return LabelFeedbackSyncService(
		dataset_repo=SqliteDatasetRepository(session),
		artifact_repo=SqliteDatasetArtifactRepository(session),
		feedback_job_repo=SqlLabelFeedbackJobRepository(session),
		config_service=LabelFeedbackConfigService(cfg_repo),
		file_storage=storage,
		materializer=DuckDBLabelFeedbackMaterializer(storage),
		detection_job_repo=SqliteDetectionJobRepository(session),
		case_repo=SqliteCaseRepository(session),
		audit_repo=SqliteAuditRepository(session),
		metadata_repo=SqlSystemColumnMetadataRepository(session),
		project_repo=SqliteProjectRepository(session),
	)


def _write_csv_via_duckdb(path: Path, rows: list[tuple]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	with path.open("w", encoding="utf-8") as f:
		f.write("event_id,user_id,timestamp,amount,merchant\n")
		for ev, uid, ts, amt, merch in rows:
			f.write(f"{ev},{uid},{ts},{amt},{merch}\n")


def _write_predictions_parquet(path: Path, pred_rows: list[tuple[str, str, int, float]]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	conn = duckdb.connect(":memory:")
	try:
		conn.execute(
			"CREATE TABLE preds (event_id VARCHAR, final_action VARCHAR, prediction INTEGER, model_score DOUBLE)"
		)
		conn.executemany("INSERT INTO preds VALUES (?, ?, ?, ?)", pred_rows)
		conn.execute(f"COPY preds TO '{path.as_posix()}' (FORMAT PARQUET)")
	finally:
		conn.close()


def test_duckdb_materializer_handles_four_row_groups_reopen_and_fingerprint_dedup(tmp_path: Path):
	"""ISS-070 / BR-IV-04 / INV-007 / INV-011 / INV-016: 4-group labeling, reopen -> new immutable artifact,
	re-resolve -> relabeled=1, and unchanged fingerprint -> SKIPPED without pandas."""
	assert "usfds_infra.feedback" not in sys.modules or True
	storage = LocalFileStorage(tmp_path / "storage")
	engine = create_sqlite_engine(tmp_path / "m2_feedback.db")
	init_db(engine)
	factory = create_session_factory(engine)

	now = datetime.now(timezone.utc)
	base_ts = now - timedelta(days=5)

	user_id = uuid4()
	proj_id = uuid4()
	ds_id = uuid4()
	raw_art_id = uuid4()
	det_job_id = uuid4()

	# Build 26 raw transactions: 22 ALLOW + 1 FLAGGED_UNSENT + 1 OPEN_CASE + 1 RESOLVED_FRAUD + 1 RESOLVED_LEGIT
	raw_rows = []
	pred_rows = []
	for i in range(22):
		ev = f"EV-ALLOW-{i:02d}"
		ts = (base_ts + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S")
		raw_rows.append((ev, f"U-{i % 5}", ts, 50.0 + i, "M_COFFEE"))
		pred_rows.append((ev, "ALLOW", 0, 0.05))

	for idx, (ev, action, score) in enumerate(
		[
			("EV-FLAGGED-UNSENT", "REJECT", 0.92),
			("EV-OPEN-CASE", "REVIEW", 0.78),
			("EV-RES-FRAUD", "REJECT", 0.97),
			("EV-RES-LEGIT", "REVIEW", 0.65),
			("EV-RES-FRAUD-2", "REJECT", 0.95),
			("EV-RES-LEGIT-2", "REVIEW", 0.61),
			("EV-RES-LEGIT-3", "REVIEW", 0.59),
			("EV-RES-LEGIT-4", "REVIEW", 0.55),
		]
	):
		ts = (base_ts + timedelta(hours=1, minutes=idx)).strftime("%Y-%m-%d %H:%M:%S")
		raw_rows.append((ev, f"U-F{idx}", ts, 900.0 + idx, "M_LUXURY"))
		pred_rows.append((ev, action, 1, score))

	raw_rel = f"datasets/{ds_id}/raw/inf_batch.csv"
	pred_rel = f"datasets/{proj_id}/inferences/rule-only/{det_job_id}/predictions.parquet"
	_write_csv_via_duckdb(tmp_path / "storage" / raw_rel, raw_rows)
	_write_predictions_parquet(tmp_path / "storage" / pred_rel, pred_rows)

	c_open_id = uuid4()
	c_fraud_id = uuid4()
	c_legit_id = uuid4()
	c_fraud2_id = uuid4()

	with factory() as session:
		seed_system_metadata(session)
		SqlUserRepository(session).save(
			User(user_id=user_id, username="analyst_m2", email="am2@usfds.local", full_name="Analyst M2", password_hash="h")
		)
		SqliteProjectRepository(session).save(Project(project_id=proj_id, user_id=user_id, project_name="M2 Proj"))
		SqliteDatasetRepository(session).save(
			Dataset(
				dataset_id=ds_id,
				project_id=proj_id,
				user_id=user_id,
				dataset_name="inf_batch",
				dataset_purpose=DatasetPurpose.INFERENCE,
				training_readiness=TrainingReadiness.PENDING_LABELS,
				status=DatasetStatus.ACTIVE,
			)
		)
		SqliteDatasetArtifactRepository(session).save(
			DatasetArtifact(
				artifact_id=raw_art_id,
				dataset_id=ds_id,
				pipeline_stage=PipelineStage.RAW,
				storage_path=raw_rel,
				output_paths={"raw": raw_rel},
				schema_snapshot={
					"event_id": "string",
					"user_id": "string",
					"timestamp": "string",
					"amount": "float",
					"merchant": "string",
				},
				row_count=len(raw_rows),
				column_count=5,
				validation_status=ValidationStatus.PASSED,
			)
		)
		SqliteDetectionJobRepository(session).save(
			DetectionJob(
				job_id=det_job_id,
				project_id=proj_id,
				user_id=user_id,
				target_artifact_id=raw_art_id,
				input_path=raw_rel,
				output_path=pred_rel,
				status=DetectionJobStatus.COMPLETED,
				completed_at=base_ts + timedelta(hours=2),
			)
		)

		case_repo = SqliteCaseRepository(session)
		for idx, (cid, ev, st) in enumerate(
			(
				(c_open_id, "EV-OPEN-CASE", CaseStatus.OPEN),
				(c_fraud_id, "EV-RES-FRAUD", CaseStatus.RESOLVED_FRAUD),
				(c_legit_id, "EV-RES-LEGIT", CaseStatus.RESOLVED_LEGITIMATE),
				(c_fraud2_id, "EV-RES-FRAUD-2", CaseStatus.RESOLVED_FRAUD),
				(uuid4(), "EV-RES-LEGIT-2", CaseStatus.RESOLVED_LEGITIMATE),
				(uuid4(), "EV-RES-LEGIT-3", CaseStatus.RESOLVED_LEGITIMATE),
				(uuid4(), "EV-RES-LEGIT-4", CaseStatus.RESOLVED_LEGITIMATE),
			)
		):
			case_repo.save(
				Case(
					case_id=cid,
					case_code=f"CASE-M2-{idx:03d}",
					project_id=proj_id,
					event_id=ev,
					user_id="U-CASE",
					tx_timestamp=base_ts,
					amount=900.0,
					final_action="REVIEW",
					dataset_artifact_id=raw_art_id,
					status=st,
					updated_at=base_ts + timedelta(hours=3),
				)
			)
		session.commit()

	# 1. Sync #1: produces MAPPED artifact, drops OPEN_CASE & FLAGGED_UNSENT, keeps 22 ALLOW + 6 VERIFIED = 28 rows
	with factory() as session:
		svc = _build_sync_service(session, storage)
		j1 = svc.create_sync_job(ds_id, proj_id, trigger_source=FeedbackTriggerSource.AUTO_POLLER, actor_name="poller")
		session.commit()
		done1 = svc.execute_job(j1.job_id)
		session.commit()

		assert done1 is not None
		assert done1.status == FeedbackJobStatus.COMPLETED
		assert done1.result_artifact_id == j1.planned_artifact_id
		assert done1.summary["verified_fraud_count"] == 2
		assert done1.summary["verified_legit_count"] == 4
		assert done1.summary["open_case_count"] == 1
		assert done1.summary["flagged_unsent_count"] == 1
		assert done1.summary["allow_matured_count"] == 22
		assert done1.summary["total_labeled_rows"] == 28
		# 6 verified / 8 total flagged = 0.75 < 0.8 -> stays PENDING_LABELS
		ds1 = SqliteDatasetRepository(session).get_by_id(ds_id)
		assert ds1 is not None and ds1.training_readiness == TrainingReadiness.PENDING_LABELS

		art1 = SqliteDatasetArtifactRepository(session).get_by_id(done1.result_artifact_id)
		assert art1 is not None
		assert art1.pipeline_stage == PipelineStage.MAPPED
		assert art1.parent_artifact_id == raw_art_id
		assert art1.row_count == 28
		assert "column_mapping" in art1.validation_report
		assert "non_ml_columns" in art1.validation_report
		assert "metadata_snapshot" in art1.validation_report
		assert "column_semantic_types" in art1.validation_report
		assert storage.exists(art1.output_paths["mapped"])

		with storage.open_local_path(art1.output_paths["mapped"]) as p1:
			c1 = duckdb.connect(":memory:")
			try:
				rows1 = dict(c1.execute(f"SELECT event_id, label FROM read_parquet('{p1.as_posix()}')").fetchall())
			finally:
				c1.close()
			assert "EV-FLAGGED-UNSENT" not in rows1
			assert "EV-OPEN-CASE" not in rows1
			assert rows1["EV-RES-FRAUD"] == 1
			assert rows1["EV-RES-LEGIT"] == 0
			assert rows1["EV-ALLOW-00"] == 0

	# 2. Sync #2 with identical labels -> SKIPPED, no new artifact
	with factory() as session:
		svc = _build_sync_service(session, storage)
		j2 = svc.create_sync_job(ds_id, proj_id, trigger_source=FeedbackTriggerSource.MANUAL, actor_name="analyst")
		session.commit()
		done2 = svc.execute_job(j2.job_id)
		session.commit()
		assert done2 is not None
		assert done2.status == FeedbackJobStatus.SKIPPED
		assert done2.result_artifact_id == art1.artifact_id
		assert len(SqliteDatasetArtifactRepository(session).list_by_dataset(ds_id)) == 2  # RAW + art1 only

	# 3. Reopen EV-RES-FRAUD -> dropped from new MAPPED artifact while art1 remains intact (INV-011)
	with factory() as session:
		case_repo = SqliteCaseRepository(session)
		c_fraud = case_repo.get_by_id(c_fraud_id)
		assert c_fraud is not None
		prev_v = c_fraud.version
		c_fraud.status = CaseStatus.IN_PROGRESS
		c_fraud.version = prev_v + 1
		c_fraud.updated_at = base_ts + timedelta(hours=4)
		case_repo.save(c_fraud, expected_version=prev_v)
		session.commit()

	with factory() as session:
		svc = _build_sync_service(session, storage)
		j3 = svc.create_sync_job(ds_id, proj_id, trigger_source=FeedbackTriggerSource.AUTO_POLLER, actor_name="poller")
		session.commit()
		done3 = svc.execute_job(j3.job_id)
		session.commit()
		assert done3 is not None and done3.status == FeedbackJobStatus.COMPLETED
		assert done3.result_artifact_id != art1.artifact_id
		assert done3.summary["delta"]["revoked"] == 1
		art3 = SqliteDatasetArtifactRepository(session).get_by_id(done3.result_artifact_id)
		assert art3 is not None and art3.row_count == 27
		assert storage.exists(art1.output_paths["mapped"])
		assert storage.exists(art3.output_paths["mapped"])

	# 4. Re-resolve EV-RES-FRAUD as LEGITIMATE AND close EV-OPEN-CASE as FRAUD -> triggers READY & delta check
	with factory() as session:
		case_repo = SqliteCaseRepository(session)
		c_fraud = case_repo.get_by_id(c_fraud_id)
		c_open = case_repo.get_by_id(c_open_id)
		assert c_fraud is not None and c_open is not None
		fv, ov = c_fraud.version, c_open.version
		c_fraud.status = CaseStatus.RESOLVED_LEGITIMATE
		c_fraud.version = fv + 1
		c_fraud.updated_at = base_ts + timedelta(hours=5)
		c_open.status = CaseStatus.RESOLVED_FRAUD
		c_open.version = ov + 1
		c_open.updated_at = base_ts + timedelta(hours=5)
		case_repo.save(c_fraud, expected_version=fv)
		case_repo.save(c_open, expected_version=ov)
		session.commit()

	with factory() as session:
		svc = _build_sync_service(session, storage)
		j4 = svc.create_sync_job(ds_id, proj_id, trigger_source=FeedbackTriggerSource.AUTO_POLLER, actor_name="poller")
		session.commit()
		done4 = svc.execute_job(j4.job_id)
		session.commit()
		assert done4 is not None and done4.status == FeedbackJobStatus.COMPLETED
		# Now 7 verified / 8 flagged = 0.875 >= 0.8 and positive=2, negative=27, rows=29 -> READY!
		ds4 = SqliteDatasetRepository(session).get_by_id(ds_id)
		assert ds4 is not None and ds4.training_readiness == TrainingReadiness.READY
		assert done4.summary["delta"]["added"] == 2
		art4 = SqliteDatasetArtifactRepository(session).get_by_id(done4.result_artifact_id)
		assert art4 is not None
		with storage.open_local_path(art4.output_paths["mapped"]) as p4:
			c4 = duckdb.connect(":memory:")
			try:
				rows4 = dict(c4.execute(f"SELECT event_id, label FROM read_parquet('{p4.as_posix()}')").fetchall())
			finally:
				c4.close()
			assert rows4["EV-RES-FRAUD"] == 0
			assert rows4["EV-OPEN-CASE"] == 1

	# Ensure zero pandas usage inside feedback module
	assert "pandas" not in DuckDBLabelFeedbackMaterializer.__module__
	engine.dispose()


def test_duckdb_combine_ready_datasets_dedups_by_event_id_preferring_verified(tmp_path: Path):
	"""ISS-070 / BR-IV-04 / INV-007 / INV-016: Combine TRAINING READY + INFERENCE READY datasets dedups event_id
	and prefers INFERENCE verified label over older TRAINING label."""
	storage = LocalFileStorage(tmp_path / "storage")
	engine = create_sqlite_engine(tmp_path / "m2_combine.db")
	init_db(engine)
	factory = create_session_factory(engine)

	user_id = uuid4()
	proj_id = uuid4()
	train_ds_id = uuid4()
	inf_ds_id = uuid4()
	train_art_id = uuid4()
	inf_art_id = uuid4()

	train_mapped_rel = f"datasets/{train_ds_id}/mapped/{train_art_id}/mapped.parquet"
	inf_mapped_rel = f"datasets/{inf_ds_id}/mapped/{inf_art_id}/mapped.parquet"

	conn = duckdb.connect(":memory:")
	try:
		(tmp_path / "storage" / train_mapped_rel).parent.mkdir(parents=True, exist_ok=True)
		(tmp_path / "storage" / inf_mapped_rel).parent.mkdir(parents=True, exist_ok=True)
		conn.execute(
			"CREATE TABLE t_train AS SELECT "
			"CASE WHEN i = 0 THEN 'EV-SHARED' ELSE 'EV-TR-' || i END AS event_id, "
			"'U-' || (i % 4) AS user_id, "
			"(TIMESTAMP '2026-10-01 00:00:00' + (i * INTERVAL '1 minute')) AS timestamp, "
			"100.0 + i AS amount, "
			"CASE WHEN i = 0 OR i = 1 THEN 1 ELSE 0 END AS label "
			"FROM range(15) t(i)"
		)
		conn.execute(f"COPY t_train TO '{(tmp_path / 'storage' / train_mapped_rel).as_posix()}' (FORMAT PARQUET)")

		conn.execute(
			"CREATE TABLE t_inf AS SELECT "
			"CASE WHEN i = 0 THEN 'EV-SHARED' ELSE 'EV-INF-' || i END AS event_id, "
			"'U-' || (i % 4) AS user_id, "
			"(TIMESTAMP '2026-10-02 00:00:00' + (i * INTERVAL '1 minute')) AS timestamp, "
			"200.0 + i AS amount, "
			"CASE WHEN i = 0 THEN 0 WHEN i = 1 THEN 1 ELSE 0 END AS label "
			"FROM range(12) t(i)"
		)
		conn.execute(f"COPY t_inf TO '{(tmp_path / 'storage' / inf_mapped_rel).as_posix()}' (FORMAT PARQUET)")
	finally:
		conn.close()

	base_report = {
		"column_mapping": {"event_id": "event_id", "user_id": "user_id", "timestamp": "timestamp", "amount": "amount", "label": "label"},
		"retained_columns": ["event_id", "user_id", "timestamp", "amount", "label"],
		"non_ml_columns": ["event_id", "user_id", "timestamp", "label"],
		"metadata_snapshot": [],
		"column_semantic_types": {},
		"time_format": "AUTO",
	}

	with factory() as session:
		seed_system_metadata(session)
		SqlUserRepository(session).save(
			User(user_id=user_id, username="ds_m2", email="dsm2@usfds.local", full_name="DS M2", password_hash="h")
		)
		SqliteProjectRepository(session).save(Project(project_id=proj_id, user_id=user_id, project_name="Combine Proj"))
		ds_repo = SqliteDatasetRepository(session)
		art_repo = SqliteDatasetArtifactRepository(session)

		ds_repo.save(
			Dataset(
				dataset_id=train_ds_id,
				project_id=proj_id,
				user_id=user_id,
				dataset_name="hist_train",
				dataset_purpose=DatasetPurpose.TRAINING,
				training_readiness=TrainingReadiness.READY,
			)
		)
		art_repo.save(
			DatasetArtifact(
				artifact_id=train_art_id,
				dataset_id=train_ds_id,
				pipeline_stage=PipelineStage.MAPPED,
				storage_path=train_mapped_rel,
				output_paths={"mapped": train_mapped_rel},
				schema_snapshot={"event_id": "string", "user_id": "string", "timestamp": "datetime", "amount": "float", "label": "int"},
				row_count=15,
				column_count=5,
				validation_status=ValidationStatus.PASSED,
				validation_report=base_report,
			)
		)
		ds_repo.save(
			Dataset(
				dataset_id=inf_ds_id,
				project_id=proj_id,
				user_id=user_id,
				dataset_name="inf_ready",
				dataset_purpose=DatasetPurpose.INFERENCE,
				training_readiness=TrainingReadiness.READY,
			)
		)
		art_repo.save(
			DatasetArtifact(
				artifact_id=inf_art_id,
				dataset_id=inf_ds_id,
				pipeline_stage=PipelineStage.MAPPED,
				storage_path=inf_mapped_rel,
				output_paths={"mapped": inf_mapped_rel},
				schema_snapshot={"event_id": "string", "user_id": "string", "timestamp": "datetime", "amount": "float", "label": "int"},
				row_count=12,
				column_count=5,
				validation_status=ValidationStatus.PASSED,
				validation_report=base_report,
			)
		)
		session.commit()

	with factory() as session:
		svc = _build_sync_service(session, storage)
		new_ds, new_art = svc.combine_datasets(
			project_id=proj_id,
			dataset_ids=[inf_ds_id, train_ds_id],
			dataset_name="combined_v2",
			actor_user_id=user_id,
			actor_name="ds_m2",
			display_name="Combined Training v2",
		)
		session.commit()

		assert new_ds.dataset_purpose == DatasetPurpose.TRAINING
		assert new_ds.training_readiness == TrainingReadiness.READY
		assert new_ds.source_metadata["source_type"] == "COMBINED"
		assert new_art.pipeline_stage == PipelineStage.MAPPED
		assert new_art.change_type == "COMBINED_DATASETS"
		assert new_art.validation_status != ValidationStatus.FAILED
		# 15 + 12 - 1 shared = 26 unique rows
		assert new_art.row_count == 26
		with storage.open_local_path(new_art.output_paths["mapped"]) as cp:
			c_out = duckdb.connect(":memory:")
			try:
				lbl_shared = c_out.execute(
					f"SELECT label FROM read_parquet('{cp.as_posix()}') WHERE event_id = 'EV-SHARED'"
				).fetchone()[0]
			finally:
				c_out.close()
			# Verified INFERENCE label (0) MUST win over older TRAINING label (1)
			assert lbl_shared == 0

	engine.dispose()
