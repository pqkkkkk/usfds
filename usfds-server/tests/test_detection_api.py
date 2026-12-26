import io
import os
import shutil
import tempfile
from uuid import UUID, uuid4
from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import PipelineStage, ValidationStatus
from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator
from usfds_server import dependencies
from usfds_server.api import app
from usfds_server.config import settings
from usfds_infra.database import SqliteDatasetArtifactRepository, SqliteDatasetRepository, SqliteProjectRepository


# DEPRECATED [26-11-14]: replaced by the autouse `server_settings` fixture in tests/conftest.py (ISS-025).
# @pytest.fixture(autouse=True)
# def temporary_environment():
# 	temp_dir = tempfile.mkdtemp(prefix="usfds_detection_api_test_")
# 	db_file = os.path.join(temp_dir, "test.db")
# 	storage_path = os.path.join(temp_dir, "storage")
#
# 	settings.db_path = db_file
# 	settings.storage_dir = storage_path
# 	dependencies._engine = None
# 	dependencies._session_factory = None
# 	dependencies._storage = None
#
# 	yield temp_dir
#
# 	dependencies.teardown_infrastructure()
# 	dependencies._session_factory = None
# 	dependencies._storage = None
# 	if os.path.exists(temp_dir):
# 		shutil.rmtree(temp_dir, ignore_errors=True)


def _seed_project_and_datasets(project_id_str: str):
	"""Seed a RAW artifact and a FEATURE_ENGINEERED artifact for a project."""
	assert dependencies._session_factory is not None
	session = dependencies._session_factory()
	try:
		proj_repo = SqliteProjectRepository(session)
		ds_repo = SqliteDatasetRepository(session)
		art_repo = SqliteDatasetArtifactRepository(session)
		storage = dependencies.get_storage()

		proj = proj_repo.get_by_id(UUID(project_id_str))
		assert proj is not None

		rng = np.random.default_rng(101)
		n_rows = 40
		df = pd.DataFrame({
			"event_id": [f"evt_{i}" for i in range(n_rows)],
			"user_id": [f"usr_{i % 5}" for i in range(n_rows)],
			"timestamp": pd.date_range("2026-10-01", periods=n_rows, freq="h", tz="UTC").astype(str),
			"amount": [650.0 if i % 4 == 0 else float(rng.uniform(10.0, 200.0)) for i in range(n_rows)],
			"velocity_1h": rng.integers(1, 8, size=n_rows).astype(float),
			"country": rng.choice(["US", "VN", "SG"], size=n_rows),
			"label": np.array([1 if i % 4 == 0 else 0 for i in range(n_rows)]),
		})

		proj.raw_schema = ProjectSchemaValidator.extract_raw_schema(df).to_dict()
		proj_repo.save(proj)

		csv_buf = io.BytesIO()
		df.drop(columns=["label"]).to_csv(csv_buf, index=False)
		raw_csv_bytes = csv_buf.getvalue()

		pq_buf = io.BytesIO()
		df.to_parquet(pq_buf, index=False)
		pq_bytes = pq_buf.getvalue()

		dataset_id = uuid4()
		raw_artifact_id = uuid4()
		fe_artifact_id = uuid4()

		raw_rel = f"datasets/{dataset_id}/artifacts/{raw_artifact_id}/raw.csv"
		train_rel = f"datasets/{dataset_id}/artifacts/{fe_artifact_id}/train_enriched.parquet"
		test_rel = f"datasets/{dataset_id}/artifacts/{fe_artifact_id}/test_enriched.parquet"

		storage.save_bytes(raw_rel, raw_csv_bytes)
		storage.save_bytes(train_rel, pq_bytes)
		storage.save_bytes(test_rel, pq_bytes)

		dataset = Dataset(
			dataset_id=dataset_id,
			project_id=UUID(project_id_str),
			user_id=proj.user_id,
			dataset_name="detection_test_ds",
		)
		ds_repo.save(dataset)

		raw_artifact = DatasetArtifact(
			artifact_id=raw_artifact_id,
			dataset_id=dataset_id,
			pipeline_stage=PipelineStage.RAW,
			storage_path=raw_rel,
			output_paths={"raw": raw_rel},
			row_count=n_rows,
			column_count=6,
			validation_status=ValidationStatus.PASSED,
		)
		art_repo.save(raw_artifact)

		fe_artifact = DatasetArtifact(
			artifact_id=fe_artifact_id,
			dataset_id=dataset_id,
			parent_artifact_id=raw_artifact_id,
			pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
			storage_path=f"datasets/{dataset_id}/artifacts/{fe_artifact_id}",
			output_paths={"train": train_rel, "test": test_rel},
			row_count=n_rows,
			column_count=7,
			validation_status=ValidationStatus.PASSED,
			validation_report={"target_column": "label"},
		)
		art_repo.save(fe_artifact)
		session.commit()

		# Also write an external CSV file in temp_dir for Option 2 testing
		external_csv_path = os.path.join(settings.storage_dir, "external_upload_batch.csv")
		with open(external_csv_path, "wb") as f:
			f.write(raw_csv_bytes)

		return str(raw_artifact_id), str(fe_artifact_id), external_csv_path
	finally:
		session.close()


def test_detection_api_end_to_end(server_settings):
	with TestClient(app) as client:
		# 1. Create a project with raw_schema
		res_proj = client.post(
			"/api/v1/projects",
			json={
				"project_name": "E-Commerce Fraud Detection",
				"description": "Hybrid detection API test",
				"raw_schema": {
					"event_id": "string",
					"user_id": "string",
					"amount": "float",
					"velocity_1h": "float",
					"country": "string",
				},
			},
		)
		assert res_proj.status_code == 201, res_proj.text
		project_id = res_proj.json()["data"]["project_id"]

		raw_artifact_id, fe_artifact_id, external_csv_path = _seed_project_and_datasets(project_id)

		# 2. Create and activate an ACTIVE rule (REJECT if amount > 500)
		res_rule = client.post(
			"/api/v1/rules",
			json={
				"project_id": project_id,
				"rule_code": "RL-HIGH-AMOUNT",
				"name": "High Amount Immediate Block",
				"condition": {">": [{"var": "amount"}, 500.0]},
				"action": "REJECT",
				"status": "ACTIVE",
			},
		)
		assert res_rule.status_code == 201, res_rule.text

		# 3. Train and activate a Built-in Random Forest model version
		res_models = client.get("/api/v1/training/models", params={"project_id": project_id})
		rf_model = next(m for m in res_models.json()["data"]["items"] if m["model_name"] == "random_forest")

		res_run = client.post(
			"/api/v1/training/runs",
			json={
				"project_id": project_id,
				"model_id": rf_model["model_id"],
				"dataset_artifact_id": fe_artifact_id,
				"hyperparameters": {"n_estimators": 10},
				"run_name": "rf-for-detection",
			},
		)
		assert res_run.status_code == 201, res_run.text
		version_id = res_run.json()["data"]["version_id"]

		res_act = client.post(
			f"/api/v1/training/versions/{version_id}/activate",
			json={"decision_threshold": 0.55, "description": "Approved for batch detection"},
		)
		assert res_act.status_code == 200, res_act.text

		# 4. Reject non-RAW target_artifact_id (Option 1 validation)
		res_bad_stage = client.post(
			"/api/v1/detection/jobs",
			json={
				"project_id": project_id,
				"target_artifact_id": fe_artifact_id,
				"model_version_id": version_id,
				"use_rules": True,
			},
		)
		assert res_bad_stage.status_code == 400
		assert "must be at stage 'RAW'" in res_bad_stage.json()["error"]

		# 5. Start Hybrid Detection Job using Option 1 (RAW target_artifact_id + ModelVersion + Active Rules)
		res_job1 = client.post(
			"/api/v1/detection/jobs",
			json={
				"project_id": project_id,
				"target_artifact_id": raw_artifact_id,
				"model_version_id": version_id,
				"score_threshold": 0.55,
				"use_rules": True,
				"job_name": "Batch-Scan-Option1-RAW-Artifact",
			},
		)
		assert res_job1.status_code == 201, res_job1.text
		job1 = res_job1.json()["data"]
		assert job1["status"] == "COMPLETED"
		assert job1["total_records"] == 40
		assert job1["summary_metrics"]["reject_count"] == 10  # 40 / 4 rows have amount = 650 > 500

		# 6. Start Detection Job using Option 2 (input_file_path in Rule-Only mode)
		res_job2 = client.post(
			"/api/v1/detection/jobs",
			json={
				"project_id": project_id,
				"input_file_path": external_csv_path,
				"model_version_id": None,
				"use_rules": True,
				"job_name": "Batch-Scan-Option2-FilePath",
			},
		)
		assert res_job2.status_code == 201, res_job2.text
		job2 = res_job2.json()["data"]
		assert job2["status"] == "COMPLETED"
		assert job2["total_records"] == 40

		# 7. List Detection Jobs (SUC-19)
		res_list = client.get(f"/api/v1/detection/jobs?project_id={project_id}")
		assert res_list.status_code == 200
		jobs = res_list.json()["data"]["items"]
		assert len(jobs) == 2

		# 8. View Detection Results (SUC-16)
		res_results = client.get(
			f"/api/v1/detection/jobs/{job1['job_id']}/results?project_id={project_id}&action_filter=FLAGGED&limit=25&offset=0"
		)
		assert res_results.status_code == 200, res_results.text
		results_data = res_results.json()["data"]
		assert results_data["total_filtered"] >= 10
		first_flagged = results_data["transactions"][0]
		assert first_flagged["final_action"] in ("REJECT", "REVIEW")

		# 9. Export Detection Results as CSV
		res_export = client.get(
			f"/api/v1/detection/jobs/{job1['job_id']}/export?project_id={project_id}&only_flagged=true&file_format=csv"
		)
		assert res_export.status_code == 200
		assert "text/csv" in res_export.headers["content-type"]

		# 10. Send to Investigation (SUC-16) and query Investigation Cases
		res_dispatch = client.post(
			f"/api/v1/detection/jobs/{job1['job_id']}/send-to-investigation",
			json={
				"event_ids": [first_flagged["event_id"]],
				"analyst_notes": "Confirmed high-value anomaly during batch scan",
			},
		)
		assert res_dispatch.status_code == 201, res_dispatch.text
		dispatched = res_dispatch.json()["data"]
		assert dispatched["accepted_count"] == 1
		case_id = dispatched["created_case_ids"][0]

		res_cases = client.get(f"/api/v1/cases?project_id={project_id}")
		assert res_cases.status_code == 200
		cases = res_cases.json()["data"]["items"]
		assert len(cases) == 1
		assert cases[0]["event_id"] == first_flagged["event_id"]
		assert cases[0]["dataset_artifact_id"] is None
		bench = client.get(f"/api/v1/cases/{case_id}/workbench?project_id={project_id}")
		assert bench.status_code == 200, bench.text
		assert bench.json()["data"]["profile"]["timeline"]
		note_logs = [log for log in bench.json()["data"]["audit_logs"] if log["action"] == "NOTE_ADDED"]
		assert note_logs and note_logs[-1]["note"] == "Confirmed high-value anomaly during batch scan"
		retry = client.post(f"/api/v1/detection/jobs/{job1['job_id']}/send-to-investigation", json={"event_ids": [first_flagged["event_id"]]})
		assert retry.json()["data"]["accepted_count"] == 0
		assert retry.json()["data"]["skipped_event_ids"] == [first_flagged["event_id"]]
		annotated = client.get(f"/api/v1/detection/jobs/{job1['job_id']}/results", params={"project_id": project_id}).json()["data"]["transactions"]
		assert next(row for row in annotated if row["event_id"] == first_flagged["event_id"])["case_id"] == case_id
		production_rows = client.get(f"/api/v1/detection/jobs/{job2['job_id']}/results", params={"project_id": project_id}).json()["data"]["transactions"]
		new_event = next(row["event_id"] for row in production_rows if row["is_flagged"] and not row["case_id"])
		failed = client.post(f"/api/v1/detection/jobs/{job2['job_id']}/send-to-investigation", json={"event_ids": [new_event, "UNKNOWN"]})
		assert failed.status_code == 400
		assert client.get(f"/api/v1/cases?project_id={project_id}").json()["data"]["total"] == 1
		allowed_event = next(row["event_id"] for row in production_rows if not row["is_flagged"])
		assert client.post(f"/api/v1/detection/jobs/{job2['job_id']}/send-to-investigation", json={"event_ids": [allowed_event]}).status_code == 400
		production = client.post(f"/api/v1/detection/jobs/{job2['job_id']}/send-to-investigation", json={"event_ids": [new_event]})
		assert production.status_code == 201, production.text
		production_case_id = production.json()["data"]["created_case_ids"][0]
		production_case = client.get(f"/api/v1/cases/{production_case_id}?project_id={project_id}").json()["data"]
		assert production_case["detection_job_id"] == job2["job_id"]
		assert production_case["dataset_artifact_id"] is None
		assert production_case["model_score"] is None
		assert client.get(f"/api/v1/cases/{production_case_id}/workbench?project_id={project_id}").status_code == 200


def test_detection_api_with_velocity_feature_engineering_and_raw_columns(server_settings):
	"""End-to-end test: Import RAW CSV (with 'transaction_id', 'transaction_time', 'is_fraud') ->
	Schema Mapping -> Velocity Feature Engineering (tx_freq_last_*h, tx_sum_last_*h) ->
	Train Random Forest -> Activate ModelVersion -> Batch Detection on unlabeled RAW CSV.
	"""
	with TestClient(app) as client:
		# 1. Create Project
		res_proj = client.post(
			"/api/v1/projects",
			json={
				"project_name": "Velocity FE Detection Project",
				"description": "Test velocity features on RAW input",
			},
		)
		assert res_proj.status_code == 201, res_proj.text
		project_id = res_proj.json()["data"]["project_id"]

		# 2. Write RAW training CSV and unlabeled batch CSV with non-canonical column names
		rng = np.random.default_rng(2026)
		n_rows = 60
		raw_train_df = pd.DataFrame({
			"transaction_id": [i + 1 for i in range(n_rows)],
			"user_id": [(i % 6) + 1 for i in range(n_rows)],
			"amount": [float(rng.uniform(20.0, 500.0)) for _ in range(n_rows)],
			"country": rng.choice(["US", "FR", "TR"], size=n_rows),
			"channel": rng.choice(["web", "app"], size=n_rows),
			"transaction_time": [f"2024-01-01T{(i // 6) % 24:02d}:{(i * 7) % 60:02d}:00Z" for i in range(n_rows)],
			"is_fraud": [1 if i % 5 == 0 else 0 for i in range(n_rows)],
		})

		train_csv_path = os.path.join(settings.storage_dir, "raw_ecommerce_train.csv")
		os.makedirs(settings.storage_dir, exist_ok=True)
		raw_train_df.to_csv(train_csv_path, index=False)

		unlabeled_batch_df = raw_train_df.drop(columns=["is_fraud"]).iloc[:20].copy()
		unlabeled_csv_path = os.path.join(settings.storage_dir, "test_random_unlabeled.csv")
		unlabeled_batch_df.to_csv(unlabeled_csv_path, index=False)

		# 3. Import Dataset (locks project raw_schema)
		res_imp = client.post(
			"/api/v1/datasets/import",
			json={
				"file_path": train_csv_path,
				"dataset_name": "ecommerce_raw_ds",
				"project_id": project_id,
			},
		)
		assert res_imp.status_code == 201, res_imp.text
		dataset_id = res_imp.json()["data"]["dataset"]["dataset_id"]

		# 4. Schema Mapping (transaction_id -> event_id, transaction_time -> timestamp, is_fraud -> label)
		res_map = client.post(
			f"/api/v1/datasets/{dataset_id}/schema-mapping",
			json={
				"event_id_column": "transaction_id",
				"time_column": "transaction_time",
				"amount_column": "amount",
				"user_id_column": "user_id",
				"target_column": "is_fraud",
				"optional_columns": {
					"country": "country",
					"channel": "channel",
				},
			},
		)
		assert res_map.status_code == 201, res_map.text
		mapped_art = res_map.json()["data"]
		assert "column_mapping" in mapped_art["validation_report"]

		# 5. Execute Feature Engineering with Velocity Features enabled
		res_fe = client.post(
			f"/api/v1/datasets/{dataset_id}/feature-engineering",
			json={
				"enable_velocity_features": True,
				"velocity_windows": [1, 24, 168],
				"enable_amount_ratios": False,
				"enable_hour_of_day": False,
			},
		)
		assert res_fe.status_code == 201, res_fe.text
		fe_artifact_id = res_fe.json()["data"]["artifact_id"]

		# 6. Train Built-in Random Forest Model & Activate Version
		res_models = client.get("/api/v1/training/models", params={"project_id": project_id})
		rf_model = next(m for m in res_models.json()["data"]["items"] if m["model_name"] == "random_forest")

		res_run = client.post(
			"/api/v1/training/runs",
			json={
				"project_id": project_id,
				"model_id": rf_model["model_id"],
				"dataset_artifact_id": fe_artifact_id,
				"hyperparameters": {"n_estimators": 10},
				"run_name": "rf-velocity-run",
			},
		)
		assert res_run.status_code == 201, res_run.text
		version_id = res_run.json()["data"]["version_id"]

		res_act = client.post(
			f"/api/v1/training/versions/{version_id}/activate",
			json={"decision_threshold": 0.4, "description": "Approved RF with velocity features"},
		)
		assert res_act.status_code == 200, res_act.text

		# 7. Run Detection Job on unlabeled RAW CSV (with 'transaction_time' and 'transaction_id')
		res_job = client.post(
			"/api/v1/detection/jobs",
			json={
				"project_id": project_id,
				"input_file_path": unlabeled_csv_path,
				"model_version_id": version_id,
				"score_threshold": 0.4,
				"use_rules": False,
				"job_name": "Velocity-RAW-Batch-Scan",
			},
		)
		assert res_job.status_code == 201, res_job.text
		job_data = res_job.json()["data"]
		assert job_data["status"] == "COMPLETED", f"Job failed with: {job_data.get('error_message')}"
		assert job_data["total_records"] == 20



def test_detection_export_and_send_to_investigation_use_duckdb_without_full_frame_load(client, monkeypatch):
	import io
	import json
	from uuid import uuid4

	import pandas as pd

	from usfds_core.domain.entities.detection import DetectionJob
	from usfds_core.domain.entities.enums import DetectionJobStatus
	from usfds_core.domain.entities.system import Project
	from usfds_infra.database import SqlUserRepository, SqliteDetectionJobRepository, SqliteProjectRepository
	from usfds_server import dependencies

	project_id, job_id = uuid4(), uuid4()
	session = dependencies._session_factory()
	actor_id = SqlUserRepository(session).get_by_username("admin").user_id
	SqliteProjectRepository(session).save(Project(project_id=project_id, user_id=actor_id, project_name="Duck Export"))
	detail = [{"rule_id": str(uuid4()), "rule_version_id": str(uuid4()), "rule_code": "R_BIG", "rule_name": "Big", "version_number": 1, "action": "REJECT", "matched_clauses": ["amount >= 1000"]}]
	rows = [
		{"event_id": "EV-1", "user_id": "U-1", "timestamp": "2026-11-02T01:30:00Z", "amount": 1500.0, "model_score": 0.94, "rule_action": "REJECT",
		 "final_action": "REJECT", "is_flagged": 1, "triggered_rules": json.dumps(["R_BIG"]), "triggered_rule_details": json.dumps(detail)},
		{"event_id": "EV-2", "user_id": "U-2", "timestamp": "2026-11-02T02:00:00Z", "amount": 80.0, "model_score": 0.62, "rule_action": "ALLOW",
		 "final_action": "REVIEW", "is_flagged": 1, "triggered_rules": "[]", "triggered_rule_details": "[]"},
		{"event_id": "EV-3", "user_id": "U-3", "timestamp": "2026-11-02T03:00:00Z", "amount": 25.0, "model_score": 0.05, "rule_action": "ALLOW",
		 "final_action": "ALLOW", "is_flagged": 0, "triggered_rules": "[]", "triggered_rule_details": "[]"},
	]
	output = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	dependencies.get_storage().save_bytes(output, pd.DataFrame(rows).to_parquet(index=False))
	SqliteDetectionJobRepository(session).save(DetectionJob(
		job_id=job_id, project_id=project_id, user_id=actor_id, job_name="Duck Job", output_path=output,
		status=DetectionJobStatus.COMPLETED, total_records=3, fraud_records=2,
	))
	session.commit()
	session.close()

	def _blocked(*args, **kwargs):
		raise AssertionError("pd.read_parquet must not be used (ISS-012)")

	monkeypatch.setattr(pd, "read_parquet", _blocked)

	export = client.get(f"/api/v1/detection/jobs/{job_id}/export", params={"project_id": str(project_id), "only_flagged": "true", "file_format": "csv"})
	assert export.status_code == 200, export.text
	frame = pd.read_csv(io.BytesIO(export.content))
	assert sorted(frame["event_id"]) == ["EV-1", "EV-2"]
	assert "attachment" in export.headers["content-disposition"]

	sent = client.post(f"/api/v1/detection/jobs/{job_id}/send-to-investigation", json={"event_ids": ["EV-1"]})
	assert sent.status_code == 201, sent.text
	assert sent.json()["data"]["accepted_count"] == 1
	assert client.post(f"/api/v1/detection/jobs/{job_id}/send-to-investigation", json={"event_ids": ["EV-3"]}).status_code == 400
	assert client.post(f"/api/v1/detection/jobs/{job_id}/send-to-investigation", json={"event_ids": ["UNKNOWN"]}).status_code == 400


def test_project_default_policy_job_override_and_auto_detect(client):
	from usfds_core.domain.entities.ingestion import IngestionRun
	from usfds_infra.database import SqlUserRepository
	from usfds_infra.ingestion.runner import _detection_starter
	from usfds_server import dependencies

	# 1. Create Project A and Project B
	proj_a = client.post(
		"/api/v1/projects",
		json={"project_name": "Decision Engine E2E A", "description": "Multi-model policy"},
	).json()["data"]["project_id"]
	proj_b = client.post(
		"/api/v1/projects",
		json={"project_name": "Decision Engine E2E B", "description": "Cross-project isolation"},
	).json()["data"]["project_id"]

	raw_a, fe_a, _ = _seed_project_and_datasets(proj_a)
	_, fe_b, _ = _seed_project_and_datasets(proj_b)

	# 2. Rule risk_weight CRUD & versioning
	r_res = client.post(
		"/api/v1/rules",
		json={
			"project_id": proj_a,
			"rule_code": "R_DEC_WT",
			"name": "Weighted Rule",
			"condition": {">": [{"var": "amount"}, 500.0]},
			"action": "REVIEW",
			"risk_weight": 55.0,
			"status": "ACTIVE",
		},
	)
	assert r_res.status_code == 201, r_res.text
	rule_data = r_res.json()["data"]
	assert rule_data["current_version"]["risk_weight"] == pytest.approx(55.0)
	r_upd = client.put(
		f"/api/v1/rules/{rule_data['rule_id']}",
		json={"risk_weight": 65.0, "change_summary": "Raise rule weight"},
	)
	assert r_upd.status_code == 200, r_upd.text
	assert r_upd.json()["data"]["current_version"]["version_number"] == 2
	assert r_upd.json()["data"]["current_version"]["risk_weight"] == pytest.approx(65.0)

	# 3. Blacklist entity usr_0
	bl_res = client.post(
		"/api/v1/blacklist",
		json={
			"project_id": proj_a,
			"entity_type": "USER_ID",
			"entity_value": "usr_0",
			"reason": "Known fraud mule account for test",
		},
	)
	assert bl_res.status_code in (200, 201), bl_res.text

	# 4. Train & approve 2 models in Project A and 1 model in Project B
	models_a = client.get("/api/v1/training/models", params={"project_id": proj_a}).json()["data"]["items"]
	m_rf = next(m for m in models_a if m["model_name"] == "random_forest")
	m_xgb = next(m for m in models_a if m["model_name"] == "xgboost")

	def _train_and_approve(proj_id: str, model_id: str, fe_id: str, name: str, thr: float) -> str:
		r = client.post(
			"/api/v1/training/runs",
			json={"project_id": proj_id, "model_id": model_id, "dataset_artifact_id": fe_id, "run_name": name},
		)
		assert r.status_code == 201, r.text
		vid = r.json()["data"]["version_id"]
		a = client.post(
			f"/api/v1/training/versions/{vid}/activate",
			json={"decision_threshold": thr, "description": name},
		)
		assert a.status_code == 200, a.text
		return vid

	v_rf = _train_and_approve(proj_a, m_rf["model_id"], fe_a, "rf-pol", 0.40)
	v_xgb = _train_and_approve(proj_a, m_xgb["model_id"], fe_a, "xgb-pol", 0.50)
	v_other = _train_and_approve(proj_b, m_rf["model_id"], fe_b, "rf-other", 0.50)

	# 5. PUT & GET project default decision policy
	default_policy = {
		"model_aggregation": "THRESHOLD_CALIBRATED",
		"hybrid_mode": "UNIFIED_RISK_SCORE",
		"models": [
			{"model_version_id": v_rf, "model_name": "random_forest", "weight": 2.0, "threshold": 0.40, "role": "ACTIVE"},
			{"model_version_id": v_xgb, "model_name": "xgboost", "weight": 1.0, "threshold": 0.50, "role": "ACTIVE"},
		],
		"unified_risk": {"formula": "weighted_blend", "alpha": 0.5, "review_threshold": 40.0, "reject_threshold": 75.0},
		"use_blacklist": True,
	}
	put_pol = client.put(f"/api/v1/projects/{proj_a}/decision-policy", json=default_policy)
	assert put_pol.status_code == 200, put_pol.text
	get_pol = client.get(f"/api/v1/projects/{proj_a}/decision-policy")
	assert get_pol.status_code == 200, get_pol.text
	assert get_pol.json()["data"]["hybrid_mode"] == "UNIFIED_RISK_SCORE"
	assert len(get_pol.json()["data"]["models"]) == 2

	# Cross-project model must be blocked (INV-002)
	bad_job = client.post(
		"/api/v1/detection/jobs",
		json={
			"project_id": proj_a,
			"target_artifact_id": raw_a,
			"decision_policy": {
				**default_policy,
				"models": [{"model_version_id": v_other, "weight": 1.0, "role": "ACTIVE"}],
			},
		},
	)
	assert bad_job.status_code in (400, 403, 404)

	# 6. Start detection job WITHOUT passing decision_policy -> inherits Project Default Policy
	job_inherited_res = client.post(
		"/api/v1/detection/jobs",
		json={"project_id": proj_a, "target_artifact_id": raw_a, "job_name": "Inherited-Policy-Job"},
	)
	assert job_inherited_res.status_code == 201, job_inherited_res.text
	job_inherited = job_inherited_res.json()["data"]
	assert job_inherited["status"] == "COMPLETED"
	assert job_inherited["decision_policy"]["hybrid_mode"] == "UNIFIED_RISK_SCORE"
	assert len(job_inherited["decision_policy"]["models"]) == 2

	res_list = client.get(
		f"/api/v1/detection/jobs/{job_inherited['job_id']}/results",
		params={"project_id": proj_a, "limit": 50},
	)
	assert res_list.status_code == 200, res_list.text
	txs = res_list.json()["data"]["transactions"]
	row_evt0 = next(t for t in txs if t["event_id"] == "evt_0")
	assert len(row_evt0["model_scores_breakdown"]) == 2
	assert row_evt0["watchlist_hit"] is not None
	assert row_evt0["watchlist_hit"]["entity_value"] == "usr_0"
	assert row_evt0["final_action"] == "REJECT"
	assert row_evt0["decision_trace"]["final_action"] == "REJECT"

	# 7. Send to investigation & confirm decision_evidence carried onto Case
	sent = client.post(
		f"/api/v1/detection/jobs/{job_inherited['job_id']}/send-to-investigation",
		json={"event_ids": ["evt_0"]},
	)
	assert sent.status_code == 201, sent.text
	case_id = sent.json()["data"]["created_case_ids"][0]
	case_data = client.get(f"/api/v1/cases/{case_id}", params={"project_id": proj_a}).json()["data"]
	assert case_data["decision_evidence"] is not None
	assert len(case_data["decision_evidence"]["model_scores_breakdown"]) == 2
	assert case_data["decision_evidence"]["watchlist_hit"]["entity_value"] == "usr_0"

	# 8. Override policy on job + save_as_project_default=True -> updates project default to MATRIX_2D
	override_policy = {
		"model_aggregation": "WEIGHTED_AVERAGE",
		"hybrid_mode": "MATRIX_2D",
		"models": default_policy["models"],
		"use_blacklist": True,
	}
	job_override_res = client.post(
		"/api/v1/detection/jobs",
		json={
			"project_id": proj_a,
			"target_artifact_id": raw_a,
			"decision_policy": override_policy,
			"save_as_project_default": True,
			"job_name": "Override-And-Save",
		},
	)
	assert job_override_res.status_code == 201, job_override_res.text
	assert job_override_res.json()["data"]["decision_policy"]["hybrid_mode"] == "MATRIX_2D"
	assert client.get(f"/api/v1/projects/{proj_a}/decision-policy").json()["data"]["hybrid_mode"] == "MATRIX_2D"

	# 9. auto_detect via _detection_starter omits model_version_id -> inherits MATRIX_2D default policy
	with dependencies._session_factory() as sess:
		actor_id = SqlUserRepository(sess).get_by_username("admin").user_id
		starter = _detection_starter(sess, dependencies.get_storage(), None)
		run = IngestionRun(
			project_id=UUID(proj_a),
			user_id=actor_id,
			artifact_id=UUID(raw_a),
			source_type="PUSH_API",
			options={"auto_detect": True},
		)
		auto_job_id = starter(run)
		sess.commit()
	assert auto_job_id is not None
	auto_job = client.get(f"/api/v1/detection/jobs/{auto_job_id}", params={"project_id": proj_a}).json()["data"]
	assert auto_job["decision_policy"]["hybrid_mode"] == "MATRIX_2D"


def test_decision_policy_rbac_own_scope_and_archived_project(server_settings, monkeypatch):
	from usfds_core.domain.entities.enums import ProjectStatus, UserStatus
	from usfds_core.domain.entities.system import User
	from usfds_infra.database import SqliteProjectRepository, SqlUserRepository
	from usfds_infra.security import PasswordHasher
	from usfds_server import dependencies

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as tc:
		admin_tok = tc.post(
			"/api/v1/auth/login",
			json={"username": "admin", "password": "AdminPass123!"},
		).json()["data"]["access_token"]
		admin_h = {"Authorization": f"Bearer {admin_tok}"}

		# Role with project:read + project:update at OWN scope + detection:create
		role_id = tc.post(
			"/api/v1/rbac/roles",
			json={"name": "own_policy_mgr", "display_name": "Own Policy", "scope": "PROJECT"},
			headers=admin_h,
		).json()["data"]["role_id"]
		tc.put(
			f"/api/v1/rbac/roles/{role_id}/permissions",
			json={
				"grants": [
					{"permission_code": "project:read", "grant_scope": "OWN"},
					{"permission_code": "project:update", "grant_scope": "OWN"},
					{"permission_code": "detection:create", "grant_scope": "PROJECT"},
					{"permission_code": "detection:read", "grant_scope": "OWN"},
				]
			},
			headers=admin_h,
		)
		ro_role_id = tc.post(
			"/api/v1/rbac/roles",
			json={"name": "det_only", "display_name": "Detect Only", "scope": "PROJECT"},
			headers=admin_h,
		).json()["data"]["role_id"]
		tc.put(
			f"/api/v1/rbac/roles/{ro_role_id}/permissions",
			json={
				"grants": [
					{"permission_code": "project:read", "grant_scope": "PROJECT"},
					{"permission_code": "detection:create", "grant_scope": "PROJECT"},
				]
			},
			headers=admin_h,
		)

		u_own_res = tc.post(
			"/api/v1/users",
			json={"username": "own_u", "password": "Pass12345!", "email": "own@usfds.local", "full_name": "Own", "system_roles": ["system_member"]},
			headers=admin_h,
		)
		assert u_own_res.status_code == 201, u_own_res.text
		u_owner_id = u_own_res.json()["data"]["user_id"]
		u_det_res = tc.post(
			"/api/v1/users",
			json={"username": "det_u", "password": "Pass12345!", "email": "det@usfds.local", "full_name": "Det", "system_roles": ["system_member"]},
			headers=admin_h,
		)
		assert u_det_res.status_code == 201, u_det_res.text
		u_analyst_id = u_det_res.json()["data"]["user_id"]

		own_tok = tc.post("/api/v1/auth/login", json={"username": "own_u", "password": "Pass12345!"}).json()["data"]["access_token"]
		det_tok = tc.post("/api/v1/auth/login", json={"username": "det_u", "password": "Pass12345!"}).json()["data"]["access_token"]
		own_h = {"Authorization": f"Bearer {own_tok}"}
		det_h = {"Authorization": f"Bearer {det_tok}"}

		proj_id = tc.post(
			"/api/v1/projects",
			json={"project_name": "RBAC Policy Proj"},
			headers=admin_h,
		).json()["data"]["project_id"]
		raw_id, _, _ = _seed_project_and_datasets(proj_id)

		# Give own_u OWN-scoped project:update (note proj is owned by admin, so 403)
		tc.post(f"/api/v1/projects/{proj_id}/members", json={"user_id": u_owner_id, "role_id": role_id}, headers=admin_h)
		tc.post(f"/api/v1/projects/{proj_id}/members", json={"user_id": u_analyst_id, "role_id": ro_role_id}, headers=admin_h)

		# Analyst without project:update -> 403 on PUT /decision-policy & save_as_project_default=True
		assert tc.put(f"/api/v1/projects/{proj_id}/decision-policy", json={"hybrid_mode": "H1"}, headers=det_h).status_code == 403
		assert tc.post(
			"/api/v1/detection/jobs",
			json={"project_id": proj_id, "target_artifact_id": raw_id, "save_as_project_default": True},
			headers=det_h,
		).status_code == 403

		# own_u does NOT own proj_id (admin owns it) -> 403 on save_as_project_default=True
		assert tc.post(
			"/api/v1/detection/jobs",
			json={"project_id": proj_id, "target_artifact_id": raw_id, "save_as_project_default": True},
			headers=own_h,
		).status_code == 403

		# Project owned by own_u (via real project creation + role assignment to own_policy_mgr) -> OWN scope project:update SUCCEEDS
		proj_own = tc.post(
			"/api/v1/projects",
			json={"project_name": "RBAC Own Project"},
			headers=own_h,
		).json()["data"]["project_id"]
		raw_own, _, _ = _seed_project_and_datasets(proj_own)
		pa_role = next(r for r in tc.get("/api/v1/rbac/roles", headers=admin_h).json()["data"] if r["name"] == "project_admin")
		admin_me = tc.get("/api/v1/auth/me", headers=admin_h).json()["data"]
		tc.post(f"/api/v1/projects/{proj_own}/members", json={"user_id": admin_me["user_id"], "role_id": pa_role["role_id"]}, headers=admin_h)
		tc.put(f"/api/v1/projects/{proj_own}/members/{u_owner_id}/roles", json={"role_ids": [role_id]}, headers=admin_h)
		tc.post(
			"/api/v1/blacklist",
			json={"project_id": proj_own, "entity_type": "USER_ID", "entity_value": "usr_0", "reason": "Own test blacklist"},
			headers=admin_h,
		)
		res_own_ok = tc.post(
			"/api/v1/detection/jobs",
			json={
				"project_id": proj_own,
				"target_artifact_id": raw_own,
				"decision_policy": {"hybrid_mode": "RULE_AST_ONLY", "use_rules": False, "use_blacklist": True},
				"save_as_project_default": True,
			},
			headers=own_h,
		)
		assert res_own_ok.status_code == 201, res_own_ok.text

		# Archived project -> 409 Conflict on PUT /decision-policy
		with dependencies._session_factory() as sess:
			p_repo = SqliteProjectRepository(sess)
			p_obj = p_repo.get_by_id(UUID(proj_id))
			p_obj.status = ProjectStatus.ARCHIVED
			p_repo.save(p_obj)
			sess.commit()
		res_arch = tc.put(
			f"/api/v1/projects/{proj_id}/decision-policy",
			json={"hybrid_mode": "PRIORITY_WATERFALL"},
			headers=admin_h,
		)
		assert res_arch.status_code == 409


def test_create_detection_job_idempotency_key_returns_existing_job(client_queue_mode, server_settings, monkeypatch):
	"""ISS-088: Re-sending POST /api/v1/detection/jobs with the same Idempotency-Key returns the existing job without re-enqueueing."""
	from usfds_core.domain.entities.case import BlacklistEntityType, EntityBlacklist
	from usfds_infra.database.case_repositories import SqliteBlacklistRepository
	from usfds_infra.job_queue import JOB_BATCH_INFERENCE
	from usfds_server import dependencies

	monkeypatch.setattr(server_settings, "auth_mode", "local_auto")
	proj_res = client_queue_mode.post("/api/v1/projects", json={"project_name": "Idemp Det Proj"})
	assert proj_res.status_code in (200, 201), proj_res.text
	proj_id = proj_res.json()["data"]["project_id"]
	raw_id, _, _ = _seed_project_and_datasets(proj_id)

	with dependencies._session_factory() as sess:
		SqliteBlacklistRepository(sess).save(
			EntityBlacklist(
				project_id=UUID(proj_id),
				entity_type=BlacklistEntityType.USER_ID,
				entity_value="usr_0",
				reason="Seed blacklist",
				created_by="system",
			)
		)
		sess.commit()

	payload = {
		"project_id": proj_id,
		"target_artifact_id": raw_id,
		"use_rules": False,
		"decision_policy": {"hybrid_mode": "RULE_AST_ONLY", "use_rules": False, "use_blacklist": True},
	}
	res1 = client_queue_mode.post(
		"/api/v1/detection/jobs",
		json=payload,
		headers={"Idempotency-Key": "det-key-abc-123"},
	)
	assert res1.status_code == 201, res1.text
	job_id_1 = res1.json()["data"]["job_id"]
	enqueued_after_1 = [j for j in client_queue_mode.job_queue.jobs if j["name"] == JOB_BATCH_INFERENCE]
	assert len(enqueued_after_1) == 1

	# Same key via header -> returns identical job_id, zero extra enqueue
	res2 = client_queue_mode.post(
		"/api/v1/detection/jobs",
		json=payload,
		headers={"Idempotency-Key": "det-key-abc-123"},
	)
	assert res2.status_code == 201, res2.text
	assert res2.json()["data"]["job_id"] == job_id_1
	enqueued_after_2 = [j for j in client_queue_mode.job_queue.jobs if j["name"] == JOB_BATCH_INFERENCE]
	assert len(enqueued_after_2) == 1

	# Same key via body field -> also returns identical job_id
	res3 = client_queue_mode.post(
		"/api/v1/detection/jobs",
		json={**payload, "idempotency_key": "det-key-abc-123"},
	)
	assert res3.status_code == 201, res3.text
	assert res3.json()["data"]["job_id"] == job_id_1
	assert len([j for j in client_queue_mode.job_queue.jobs if j["name"] == JOB_BATCH_INFERENCE]) == 1


def test_create_detection_job_blocks_concurrent_duplicate_in_flight_with_409(client, server_settings, monkeypatch):
	"""ISS-088: Without Idempotency-Key, duplicate PENDING/RUNNING job with same artifact & policy returns 409; once COMPLETED it returns 201."""
	from usfds_core.domain.entities.case import BlacklistEntityType, EntityBlacklist
	from usfds_core.domain.entities.enums import DetectionJobStatus
	from usfds_infra.database import SqliteDetectionJobRepository
	from usfds_infra.database.case_repositories import SqliteBlacklistRepository
	from usfds_server import dependencies

	monkeypatch.setattr(server_settings, "auth_mode", "local_auto")
	proj_res = client.post("/api/v1/projects", json={"project_name": "DupGuard Det Proj"})
	assert proj_res.status_code in (200, 201), proj_res.text
	proj_id = proj_res.json()["data"]["project_id"]
	raw_id, _, _ = _seed_project_and_datasets(proj_id)

	with dependencies._session_factory() as sess:
		SqliteBlacklistRepository(sess).save(
			EntityBlacklist(
				project_id=UUID(proj_id),
				entity_type=BlacklistEntityType.USER_ID,
				entity_value="usr_0",
				reason="Seed blacklist",
				created_by="system",
			)
		)
		sess.commit()

	payload = {
		"project_id": proj_id,
		"target_artifact_id": raw_id,
		"use_rules": False,
		"decision_policy": {"hybrid_mode": "RULE_AST_ONLY", "use_rules": False, "use_blacklist": True},
	}
	res1 = client.post("/api/v1/detection/jobs", json=payload)
	assert res1.status_code == 201, res1.text
	job1_id = UUID(res1.json()["data"]["job_id"])

	# Force job1 to RUNNING to simulate an in-flight worker job
	with dependencies._session_factory() as sess:
		repo = SqliteDetectionJobRepository(sess)
		j1 = repo.get_by_id(job1_id)
		assert j1 is not None
		j1.status = DetectionJobStatus.RUNNING
		repo.save(j1)
		sess.commit()

	# Duplicate request without Idempotency-Key -> 409 Conflict
	res_dup = client.post("/api/v1/detection/jobs", json=payload)
	assert res_dup.status_code == 409, res_dup.text
	assert str(job1_id) in res_dup.text

	# Mark job1 COMPLETED -> re-running the same payload succeeds with 201
	with dependencies._session_factory() as sess:
		repo = SqliteDetectionJobRepository(sess)
		j1 = repo.get_by_id(job1_id)
		assert j1 is not None
		j1.status = DetectionJobStatus.COMPLETED
		repo.save(j1)
		sess.commit()

	res_rerun = client.post("/api/v1/detection/jobs", json=payload)
	assert res_rerun.status_code == 201, res_rerun.text
	assert res_rerun.json()["data"]["job_id"] != str(job1_id)


