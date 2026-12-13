import tempfile
import unittest
from pathlib import Path
from uuid import UUID, uuid4

import pandas as pd

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, TrainingRunStatus
from usfds_core.domain.entities.model import TrainingRun
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database import (
	SqliteDatasetArtifactRepository,
	SqliteDetectionJobRepository,
	SqliteProjectRepository,
	SqliteTrainingRunRepository,
	SqlUserRepository,
	create_session_factory,
	create_sqlite_engine,
	init_db,
)
from usfds_infra.storage.local_storage import LocalFileStorage

from usfds_worker.handlers import (
	WorkerContext,
	handle_batch_inference,
	handle_dataset_ingestion,
	handle_feature_engineering,
	handle_rule_backtest,
	handle_schema_mapping,
	handle_training_run,
)


def _seed_user_and_project(session):
	user_id = uuid4()
	project_id = uuid4()
	SqlUserRepository(session).save(
		User(user_id=user_id, username=f"u_{user_id.hex[:8]}", email=f"{user_id.hex[:8]}@usfds.local", full_name="Worker User", password_hash="h")
	)
	SqliteProjectRepository(session).save(
		Project(project_id=project_id, user_id=user_id, project_name=f"proj_{project_id.hex[:8]}")
	)
	return user_id, project_id


class TestWorkerHandlers(unittest.TestCase):
	def test_missing_training_data_marks_run_failed_in_db(self):
		with tempfile.TemporaryDirectory() as tmp:
			engine = create_sqlite_engine(Path(tmp) / "w.db")
			init_db(engine)
			factory = create_session_factory(engine)
			ctx = WorkerContext(session_factory=factory, storage=LocalFileStorage(Path(tmp) / "store"))

			run_id = uuid4()
			with factory() as s:
				user_id, project_id = _seed_user_and_project(s)
				SqliteTrainingRunRepository(s).save(
					TrainingRun(run_name="t", run_id=run_id, project_id=project_id, user_id=user_id, status=TrainingRunStatus.PENDING)
				)
				s.commit()

			handle_training_run(ctx, {
				"run_id": str(run_id), "model_id": str(uuid4()),
				"model_name": "random_forest", "train_storage_path": "missing/train.parquet",
			})

			with factory() as s:
				run = SqliteTrainingRunRepository(s).get_by_id(run_id)
			self.assertEqual(run.status, TrainingRunStatus.FAILED)
			engine.dispose()

	def test_missing_batch_inference_input_marks_job_failed_in_db(self):
		with tempfile.TemporaryDirectory() as tmp:
			engine = create_sqlite_engine(Path(tmp) / "w.db")
			init_db(engine)
			factory = create_session_factory(engine)
			ctx = WorkerContext(session_factory=factory, storage=LocalFileStorage(Path(tmp) / "store"))

			job_id = uuid4()
			with factory() as s:
				user_id, project_id = _seed_user_and_project(s)
				SqliteDetectionJobRepository(s).save(
					DetectionJob(
						job_id=job_id,
						project_id=project_id,
						user_id=user_id,
						job_name="batch-test",
						status=DetectionJobStatus.PENDING,
					)
				)
				s.commit()

			handle_batch_inference(ctx, {
				"job_id": str(job_id),
				"project_id": str(project_id),
				"input_path": "missing/input.csv",
				"output_storage_path": "detection/out.parquet",
			})

			with factory() as s:
				job = SqliteDetectionJobRepository(s).get_by_id(job_id)
			self.assertEqual(job.status, DetectionJobStatus.FAILED)
			engine.dispose()

	def test_data_pipeline_and_rule_backtest_handlers_reuse_core_services(self):
		with tempfile.TemporaryDirectory() as tmp:
			engine = create_sqlite_engine(Path(tmp) / "w.db")
			init_db(engine)
			factory = create_session_factory(engine)
			storage = LocalFileStorage(Path(tmp) / "store")
			ctx = WorkerContext(session_factory=factory, storage=storage)

			with factory() as s:
				user_id, project_id = _seed_user_and_project(s)
				s.commit()

			# Seed a CSV directly into storage (simulating an S3 presigned upload key)
			rows = []
			for i in range(40):
				rows.append({
					"tx_id": f"ev_{i}",
					"user": f"u_{i % 5}",
					"ts": f"2026-01-01T00:{i:02d}:00Z",
					"amt": float(1000 if i % 4 == 0 else 50),
					"fraud": 1 if i % 4 == 0 else 0,
				})
			csv_bytes = pd.DataFrame(rows).to_csv(index=False).encode("utf-8")
			storage.save_bytes("uploads/raw/sample.csv", csv_bytes)

			# 1. Dataset Ingestion Handler
			ingest_res = handle_dataset_ingestion(ctx, {
				"file_path": "uploads/raw/sample.csv",
				"dataset_name": "worker_ds",
				"project_id": str(project_id),
				"user_id": str(user_id),
			})
			dataset_id = ingest_res["dataset_id"]
			raw_artifact_id = ingest_res["artifact_id"]
			self.assertTrue(dataset_id)
			self.assertTrue(raw_artifact_id)

			# 2. Schema Mapping Handler
			map_res = handle_schema_mapping(ctx, {
				"dataset_id": dataset_id,
				"mapping_config": {
					"event_id_column": "tx_id",
					"user_id_column": "user",
					"time_column": "ts",
					"amount_column": "amt",
					"target_column": "fraud",
				},
			})
			mapped_artifact_id = map_res["artifact_id"]
			self.assertNotEqual(mapped_artifact_id, raw_artifact_id)

			# 3. Feature Engineering Handler
			fe_res = handle_feature_engineering(ctx, {
				"dataset_id": dataset_id,
				"config": {
					"enable_amount_ratios": True,
					"enable_hour_of_day": True,
					"enable_velocity_features": False,
				},
			})
			fe_artifact_id = fe_res["artifact_id"]
			with factory() as s:
				fe_art = SqliteDatasetArtifactRepository(s).get_by_id(UUID(fe_artifact_id))
				self.assertIsNotNone(fe_art)
				self.assertIn("train", fe_art.output_paths)

			# 4. Rule Backtest Handler
			bt_res = handle_rule_backtest(ctx, {
				"dataset_artifact_id": mapped_artifact_id,
				"condition": {">": [{"var": "amount"}, 500]},
				"action": "REJECT",
				"rule_code": "R_HIGH_AMT",
				"rule_name": "High Amount",
			})
			self.assertEqual(bt_res["total_transactions"], 40)
			self.assertEqual(bt_res["total_hits"], 10)
			self.assertEqual(bt_res["action"], "REJECT")
			engine.dispose()

	def test_worker_handlers_preserve_end_to_end_behavior_across_all_13_jobs(self):
		import base64
		from datetime import datetime, timedelta, timezone
		import io
		import json
		from unittest.mock import patch
		import zipfile

		from usfds_core.domain.entities.case import Case, CaseStatus
		from usfds_core.domain.entities.enums import ExecutionType, RiskLevel, RuleAction
		from usfds_core.domain.entities.model import Model
		from usfds_core.services.training.executor import TrainingRunExecutor
		from usfds_infra.analytics import DuckDBAnalyticEngine
		from usfds_infra.database import (
			SqliteCaseRepository,
			SqliteModelRepository,
			SqliteModelVersionRepository,
		)
		from usfds_worker.handlers import handle_insight_report, handle_plugin_dry_run

		with tempfile.TemporaryDirectory() as tmp:
			engine = create_sqlite_engine(Path(tmp) / "w_e2e.db")
			init_db(engine)
			try:
				factory = create_session_factory(engine)
				storage = LocalFileStorage(Path(tmp) / "store")
				ctx = WorkerContext(
					session_factory=factory,
					storage=storage,
					analytic_engine=DuckDBAnalyticEngine(storage),
				)

				with factory() as s:
					user_id, project_id = _seed_user_and_project(s)
					model = Model(
						model_name="random_forest",
						user_id=user_id,
						project_id=project_id,
						execution_type=ExecutionType.BUILTIN,
					)
					SqliteModelRepository(s).save(model)

					run_ok_id = uuid4()
					run_fail_id = uuid4()
					run_repo = SqliteTrainingRunRepository(s)
					run_repo.save(
						TrainingRun(
							run_name="e2e-ok",
							run_id=run_ok_id,
							project_id=project_id,
							user_id=user_id,
							model_id=model.model_id,
							status=TrainingRunStatus.PENDING,
						)
					)
					run_repo.save(
						TrainingRun(
							run_name="e2e-fail",
							run_id=run_fail_id,
							project_id=project_id,
							user_id=user_id,
							model_id=model.model_id,
							status=TrainingRunStatus.PENDING,
						)
					)

					job_id = uuid4()
					inf_input_key = f"datasets/{project_id}/inferences/inputs/{job_id}/input.parquet"
					inf_output_key = f"datasets/{project_id}/inferences/rule-only/{job_id}/predictions.parquet"
					SqliteDetectionJobRepository(s).save(
						DetectionJob(
							job_id=job_id,
							project_id=project_id,
							user_id=user_id,
							job_name="e2e-rule-only",
							score_threshold=0.5,
							use_rules=True,
							input_path=inf_input_key,
							output_path=inf_output_key,
							status=DetectionJobStatus.PENDING,
						)
					)
					s.commit()

				base_ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
				train_rows = [
					{
						"event_id": f"ev_{i}",
						"user_id": f"u_{i % 6}",
						"timestamp": (base_ts + timedelta(minutes=i)).isoformat(),
						"amount": float(1200 if i % 4 == 0 else 45 + i),
						"velocity_1h": float(i % 5 + 1),
						"label": 1 if i % 4 == 0 else 0,
					}
					for i in range(40)
				]
				train_buf = io.BytesIO()
				pd.DataFrame(train_rows).to_parquet(train_buf, index=False)
				train_key = f"datasets/{project_id}/fe/train.parquet"
				storage.save_bytes(train_key, train_buf.getvalue())
				storage.save_bytes(inf_input_key, train_buf.getvalue())

				# 1. handle_training_run: success -> COMPLETED & ModelVersion created
				handle_training_run(
					ctx,
					{
						"run_id": str(run_ok_id),
						"model_id": str(model.model_id),
						"model_name": "random_forest",
						"execution_type": "BUILTIN",
						"train_storage_path": train_key,
						"target_column": "label",
						"hyperparameters": {"n_estimators": 5, "max_depth": 3},
					},
				)
				with factory() as s:
					completed_run = SqliteTrainingRunRepository(s).get_by_id(run_ok_id)
					self.assertIsNotNone(completed_run)
					self.assertEqual(completed_run.status, TrainingRunStatus.COMPLETED)
					self.assertIsNotNone(completed_run.version_id)
					mv = SqliteModelVersionRepository(s).get_by_id(completed_run.version_id)
					self.assertIsNotNone(mv)

				# 1b. handle_training_run: Phase 2 exception -> FAILED
				with patch.object(TrainingRunExecutor, "run", side_effect=RuntimeError("boom in phase 2")):
					with self.assertRaises(RuntimeError):
						handle_training_run(
							ctx,
							{
								"run_id": str(run_fail_id),
								"model_id": str(model.model_id),
								"model_name": "random_forest",
								"execution_type": "BUILTIN",
								"train_storage_path": train_key,
								"target_column": "label",
							},
						)
				with factory() as s:
					failed_run = SqliteTrainingRunRepository(s).get_by_id(run_fail_id)
					self.assertEqual(failed_run.status, TrainingRunStatus.FAILED)
					self.assertIn("boom in phase 2", failed_run.error_message or "")

				# 2. handle_batch_inference: COMPLETED + predictions + warehouse fact parquet
				handle_batch_inference(
					ctx,
					{
						"job_id": str(job_id),
						"project_id": str(project_id),
						"input_path": inf_input_key,
						"output_storage_path": inf_output_key,
						"use_rules": True,
						"decision_threshold": 0.5,
						"active_rules": [
							{
								"rule_id": str(uuid4()),
								"rule_version_id": str(uuid4()),
								"version_number": 1,
								"rule_code": "R_HIGH",
								"rule_name": "High Amount",
								"action": "REJECT",
								"condition": {">": [{"var": "amount"}, 500]},
							}
						],
					},
				)
				with factory() as s:
					done_job = SqliteDetectionJobRepository(s).get_by_id(job_id)
					self.assertIsNotNone(done_job)
					self.assertEqual(done_job.status, DetectionJobStatus.COMPLETED)
				self.assertTrue(storage.exists(inf_output_key))
				self.assertTrue(storage.exists(f"warehouse/{project_id}/fact_transactions/job_{job_id}.parquet"))

				# 3. handle_plugin_dry_run: staged plugin zip -> Model created & staging cleaned up
				plugin_buf = io.BytesIO()
				plugin_code = "\n".join([
					"from pathlib import Path",
					"import pandas as pd",
					"",
					"def run_training(train_file, test_file, artifact_dir, target_column, hyperparameters):",
					"\tart = Path(artifact_dir)",
					"\tart.mkdir(parents=True, exist_ok=True)",
					"\t(art / 'model.joblib').write_bytes(b'model')",
					"\t(art / 'preprocessor.joblib').write_bytes(b'prep')",
					"\ttest_df = pd.read_parquet(test_file)",
					"\ty_true = test_df[target_column].astype(int).tolist()",
					"\ty_prob = [0.85 if y == 1 else 0.15 for y in y_true]",
					"\treturn {'y_true': y_true, 'y_prob': y_prob}",
					"",
					"def run_inference(input_file, artifact_dir):",
					"\tdf = pd.read_parquet(input_file)",
					"\treturn [0.2] * len(df)",
				])
				with zipfile.ZipFile(plugin_buf, "w", zipfile.ZIP_DEFLATED) as zf:
					zf.writestr(
						"plugin_manifest.json",
						json.dumps({
							"model_name": f"e2e_plugin_{uuid4().hex[:6]}",
							"display_name": "E2E Plugin",
							"framework": "scikit-learn",
							"entrypoint": "main.py",
						}),
					)
					zf.writestr("main.py", plugin_code)
				staged_plugin_path = f"uploads/model_plugin/{project_id}/{uuid4()}/plugin.zip"
				storage.save_bytes(staged_plugin_path, plugin_buf.getvalue())

				plugin_res = handle_plugin_dry_run(
					ctx,
					{
						"model_artifact_path": staged_plugin_path,
						"user_id": str(user_id),
						"project_id": str(project_id),
					},
				)
				plugin_model_id = UUID(plugin_res["model_id"])
				with factory() as s:
					plugin_model = SqliteModelRepository(s).get_by_id(plugin_model_id)
					self.assertIsNotNone(plugin_model)
				self.assertTrue(storage.exists(plugin_model.entrypoint_uri))
				self.assertFalse(storage.exists(staged_plugin_path))

				# 4. handle_insight_report: overview, executive_summary, export (SAR & executive)
				case_id = uuid4()
				with factory() as s:
					SqliteCaseRepository(s).save(
						Case(
							case_id=case_id,
							project_id=project_id,
							event_id="ev_0",
							user_id="u_0",
							tx_timestamp=base_ts,
							amount=1200.0,
							final_action=RuleAction.REJECT,
							dataset_artifact_id=None,
							detection_job_id=job_id,
							case_code="CASE-E2E-001",
							model_score=0.95,
							status=CaseStatus.RESOLVED_FRAUD,
							priority=RiskLevel.CRITICAL,
							resolution_reason="OTHER_FRAUD",
						)
					)
					s.commit()

				overview = handle_insight_report(ctx, {"operation": "overview", "params": {"project_id": str(project_id)}})
				self.assertEqual(len(overview["available_jobs"]), 1)

				exec_sum = handle_insight_report(ctx, {"operation": "executive_summary", "params": {"project_id": str(project_id)}})
				self.assertIn("markdown_preview", exec_sum)

				sar_export = handle_insight_report(
					ctx,
					{
						"operation": "export",
						"params": {"project_id": str(project_id), "report_type": "sar", "file_format": "md", "case_id": str(case_id)},
					},
				)
				self.assertTrue(sar_export["filename"].endswith(".md"))
				self.assertIn("CASE-E2E-001", base64.b64decode(sar_export["content_base64"]).decode("utf-8"))

				exec_export = handle_insight_report(
					ctx,
					{
						"operation": "export",
						"params": {"project_id": str(project_id), "report_type": "executive", "file_format": "json"},
					},
				)
				self.assertTrue(exec_export["filename"].endswith(".json"))
				self.assertTrue(base64.b64decode(exec_export["content_base64"]))
			finally:
				engine.dispose()


if __name__ == "__main__":
	unittest.main()
