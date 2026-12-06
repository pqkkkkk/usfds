"""M3 acceptance tests: Label Feedback policy API, LabelFeedbackPoller locks/watermarks, and closed-loop E2E (ISS-070)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pandas as pd
import pytest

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
	TrainingReadiness,
	ValidationStatus,
)
from usfds_core.domain.entities.feedback import FeedbackPolicyConfig, LabelFeedbackJob
from usfds_core.services.feedback import LabelFeedbackConfigService
from usfds_infra.database import (
	SqlLabelFeedbackJobRepository,
	SqlSystemSettingsRepository,
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteDetectionJobRepository,
	session_scope,
)
from usfds_infra.database.case_repositories import SqliteCaseRepository
from usfds_infra.job_queue import JOB_DATASET_COMBINE, JOB_LABEL_FEEDBACK_SYNC


def _login_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
	res = client.post("/api/v1/auth/login", json={"username": username, "password": password})
	assert res.status_code == 200, res.text
	return {"Authorization": f"Bearer {res.json()['data']['access_token']}"}


def _make_training_csv(path: Path, n_rows: int = 40) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	base = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
	rows = []
	for i in range(n_rows):
		rows.append(
			{
				"event_id": f"TR-{i:04d}",
				"user_id": f"U-{i % 5}",
				"timestamp": (base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"),
				"amount": 50.0 + (i * 25.0),
				"label": 1 if i % 5 == 0 else 0,
			}
		)
	pd.DataFrame(rows).to_csv(path, index=False)


def _make_unlabeled_inference_csv(path: Path) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	base = datetime(2026, 10, 2, 0, 0, tzinfo=timezone.utc)
	rows = []
	for i in range(25):
		# First 20 low-amount ALLOW; last 5 high-amount REJECT/flagged
		amt = 100.0 + i if i < 20 else 900.0 + i
		rows.append(
			{
				"event_id": f"INF-{i:04d}",
				"user_id": f"UI-{i % 4}",
				"timestamp": (base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S"),
				"amount": amt,
			}
		)
	pd.DataFrame(rows).to_csv(path, index=False)


def test_system_metadata_label_feedback_policy_api_rbac_and_watermark_change(server_settings, monkeypatch):
	"""ISS-070 / P-01 / P-02 / INV-001: Auth & RBAC on /label-feedback-policy, invalid policy 400,
	and policy update bumps system_settings.updated_at so source_watermark changes and poller triggers resync."""
	from usfds_server import dependencies
	from usfds_server.api import app
	from usfds_server.services.feedback_poller import LabelFeedbackPoller

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as client:
		# Unauthenticated -> 401
		assert client.get("/api/v1/system-metadata/label-feedback-policy").status_code == 401
		assert client.put("/api/v1/system-metadata/label-feedback-policy", json={}).status_code == 401

		admin_h = _login_headers(client, "admin", "AdminPass123!")
		proj_id = client.post("/api/v1/projects", json={"project_name": "Policy WM Proj"}, headers=admin_h).json()["data"]["project_id"]

		roles = client.get("/api/v1/rbac/roles", headers=admin_h).json()["data"]
		ds_role = next(r for r in roles if r["name"] == "data_scientist")
		client.post(
			f"/api/v1/projects/{proj_id}/members",
			json={"username": "ds_policy", "password": "DsPass123!", "role_id": ds_role["role_id"]},
			headers=admin_h,
		)
		ds_h = _login_headers(client, "ds_policy", "DsPass123!")

		# DS can GET 200 (sees dynamic catalogs), CANNOT PUT (403)
		get_res = client.get("/api/v1/system-metadata/label-feedback-policy", headers=ds_h)
		assert get_res.status_code == 200, get_res.text
		body = get_res.json()["data"]
		assert any(p["policy_key"] == "assume_legit_after_maturity" for p in body["available_unflagged_policies"])
		assert any(p["policy_key"] == "threshold_ratio" for p in body["available_readiness_policies"])

		put_ds = client.put(
			"/api/v1/system-metadata/label-feedback-policy",
			json=body["config"],
			headers=ds_h,
		)
		assert put_ds.status_code == 403

		# Unknown policy key -> 400
		bad_payload = dict(body["config"], unflagged_policy="non_existent_policy")
		assert client.put("/api/v1/system-metadata/label-feedback-policy", json=bad_payload, headers=admin_h).status_code == 400

		# Seed INFERENCE dataset with completed DetectionJob
		tr_csv = Path(server_settings.storage_dir) / "wm_tr.csv"
		_make_training_csv(tr_csv)
		imp_res = client.post(
			"/api/v1/datasets/import",
			json={"file_path": str(tr_csv), "dataset_name": "wm_train", "project_id": proj_id},
			headers=admin_h,
		)
		assert imp_res.status_code == 201
		assert client.post(
			"/api/v1/rules",
			json={
				"project_id": proj_id,
				"rule_code": "R-WM",
				"name": "High Amt",
				"condition": {">": [{"var": "amount"}, 800]},
				"action": "REJECT",
				"status": "ACTIVE",
			},
			headers=admin_h,
		).status_code == 201

		inf_csv = Path(server_settings.storage_dir) / "wm_inf.csv"
		_make_unlabeled_inference_csv(inf_csv)
		det_res = client.post(
			"/api/v1/detection/jobs",
			json={"project_id": proj_id, "input_file_path": str(inf_csv), "use_rules": True},
			headers=admin_h,
		)
		assert det_res.status_code == 201
		inf_ds_id = UUID(det_res.json()["data"]["summary_metrics"]["dataset_id"])

		poller = LabelFeedbackPoller(
			session_factory_getter=lambda: dependencies._session_factory,
			storage_getter=lambda: dependencies.get_storage(),
			job_queue_getter=lambda: dependencies.get_job_queue(),
			dispatch_backend_getter=lambda: "sync",
			interval_seconds=60.0,
		)
		assert poller.poll_once() == 1

		with session_scope(dependencies._session_factory) as s:
			jobs1 = SqlLabelFeedbackJobRepository(s).list_by_dataset(inf_ds_id)
			assert len(jobs1) == 1
			wm1 = jobs1[0].source_watermark

		time.sleep(0.02)
		updated_cfg = dict(
			body["config"],
			readiness_policy="verified_count_only",
			readiness_params={"min_verified_cases": 1},
			debounce_seconds=0,
		)
		put_adm = client.put("/api/v1/system-metadata/label-feedback-policy", json=updated_cfg, headers=admin_h)
		assert put_adm.status_code == 200, put_adm.text

		# Watermark MUST change after policy update, causing poller to trigger a new sync job
		assert poller.poll_once() == 1
		with session_scope(dependencies._session_factory) as s:
			jobs2 = SqlLabelFeedbackJobRepository(s).list_by_dataset(inf_ds_id)
			assert len(jobs2) == 2
			assert jobs2[0].source_watermark != wm1


def test_feedback_poller_locks_handles_running_watermark_change_and_skips_repeat_failed(client):
	"""ISS-070 / INV-008: Poller respects active RUNNING job while watermark moves, runs W2 once W1 finishes,
	skips terminal FAILED job with unchanged watermark, and allows manual POST /feedback-sync (409 when active)."""
	from usfds_server import dependencies
	from usfds_server.config import settings
	from usfds_server.services.feedback_poller import LabelFeedbackPoller

	proj_id = client.post("/api/v1/projects", json={"project_name": "Poller Lock Proj"}).json()["data"]["project_id"]
	tr_csv = Path(settings.storage_dir) / "lock_tr.csv"
	_make_training_csv(tr_csv)
	assert client.post(
		"/api/v1/datasets/import",
		json={"file_path": str(tr_csv), "dataset_name": "lock_tr", "project_id": proj_id},
	).status_code == 201
	assert client.post(
		"/api/v1/rules",
		json={
			"project_id": proj_id,
			"rule_code": "R-LOCK",
			"name": "High Amt",
			"condition": {">": [{"var": "amount"}, 800]},
			"action": "REJECT",
			"status": "ACTIVE",
		},
	).status_code == 201

	inf_csv = Path(settings.storage_dir) / "lock_inf.csv"
	_make_unlabeled_inference_csv(inf_csv)
	det_res = client.post(
		"/api/v1/detection/jobs",
		json={"project_id": proj_id, "input_file_path": str(inf_csv), "use_rules": True},
	)
	assert det_res.status_code == 201
	det_job_id = det_res.json()["data"]["job_id"]
	inf_ds_id = det_res.json()["data"]["summary_metrics"]["dataset_id"]

	# Send 1 flagged row to investigation (creates OPEN case)
	bulk_res = client.post(
		f"/api/v1/detection/jobs/{det_job_id}/send-to-investigation",
		json={"event_ids": ["INF-0020"]},
	)
	assert bulk_res.status_code == 201, bulk_res.text
	case_id = bulk_res.json()["data"]["created_case_ids"][0]

	# Insert an active RUNNING job at initial watermark W1
	with session_scope(dependencies._session_factory) as s:
		fb_repo = SqlLabelFeedbackJobRepository(s)
		ds = SqliteDatasetRepository(s).get_by_id(UUID(inf_ds_id))
		cfg_svc = LabelFeedbackConfigService(SqlSystemSettingsRepository(s))
		_, pol_ts, _ = cfg_svc.get_config_record()
		# Set debounce_seconds=0 so poller doesn't wait
		cfg_svc.update_config({**cfg_svc.get_config().to_dict(), "debounce_seconds": 0}, updated_by="test")
		wm1 = fb_repo.compute_dataset_watermarks([ds], pol_ts)[ds.dataset_id].source_watermark
		running_job_id = uuid4()
		fb_repo.create_active_job(
			LabelFeedbackJob(
				job_id=running_job_id,
				project_id=UUID(proj_id),
				dataset_id=UUID(inf_ds_id),
				trigger_source=FeedbackTriggerSource.AUTO_POLLER,
				status=FeedbackJobStatus.RUNNING,
				source_watermark=wm1,
				planned_artifact_id=uuid4(),
			)
		)

	# Resolve case so watermark moves W1 -> W2 while RUNNING job is active
	res_res = client.post(
		f"/api/v1/cases/{case_id}/resolve",
		params={"project_id": proj_id},
		json={
			"expected_version": 1,
			"verdict": "FRAUD",
			"reason": "OTHER_FRAUD",
			"summary": "Confirmed unauthorized fraud activity during poller lock test",
		},
	)
	assert res_res.status_code == 200, res_res.text

	poller = LabelFeedbackPoller(
		session_factory_getter=lambda: dependencies._session_factory,
		storage_getter=lambda: dependencies.get_storage(),
		job_queue_getter=lambda: dependencies.get_job_queue(),
		dispatch_backend_getter=lambda: "sync",
		interval_seconds=60.0,
	)

	# 1. While RUNNING lock exists: poller triggers 0 AND manual POST /feedback-sync returns 409 Conflict
	assert poller.poll_once() == 0
	conflict_res = client.post(f"/api/v1/datasets/{inf_ds_id}/feedback-sync", params={"project_id": proj_id})
	assert conflict_res.status_code == 409

	# Finish Job #1 (COMPLETED at old W1) -> next poll MUST immediately see W2 != W1 and trigger Job #2!
	with session_scope(dependencies._session_factory) as s:
		fb_repo = SqlLabelFeedbackJobRepository(s)
		j1 = fb_repo.get_by_id(running_job_id)
		assert j1 is not None
		j1.status = FeedbackJobStatus.COMPLETED
		j1.completed_at = datetime.now(timezone.utc)
		fb_repo.save(j1)

	assert poller.poll_once() == 1
	with session_scope(dependencies._session_factory) as s:
		jobs = SqlLabelFeedbackJobRepository(s).list_by_dataset(UUID(inf_ds_id))
		assert len(jobs) == 2
		assert jobs[0].source_watermark != wm1
		assert jobs[0].status == FeedbackJobStatus.COMPLETED

		# 2. Mark latest job at W2 as terminal FAILED -> poller MUST skip repeat FAILED at same watermark
		latest = jobs[0]
		latest.status = FeedbackJobStatus.FAILED
		latest.error_message = "Simulated failure"
		fb_repo = SqlLabelFeedbackJobRepository(s)
		fb_repo.save(latest)

	assert poller.poll_once() == 0

	# 3. Manual POST /feedback-sync STILL works after terminal FAILED
	manual_res = client.post(f"/api/v1/datasets/{inf_ds_id}/feedback-sync", params={"project_id": proj_id})
	assert manual_res.status_code == 202, manual_res.text
	assert manual_res.json()["data"]["status"] in ("COMPLETED", "SKIPPED")

	# 4. Queue-mode enqueue failure cleans up PENDING job so no orphaned lock remains (INV-008)
	class _FailingQueue:
		def enqueue(self, *_args, **_kwargs):
			raise RuntimeError("Simulated queue broker outage")

	prev_backend = settings.dispatch_backend
	prev_queue = dependencies._job_queue
	try:
		settings.dispatch_backend = "queue"
		dependencies._job_queue = _FailingQueue()
		fail_sync = client.post(f"/api/v1/datasets/{inf_ds_id}/feedback-sync", params={"project_id": proj_id})
		assert fail_sync.status_code == 503, fail_sync.text
	finally:
		settings.dispatch_backend = prev_backend
		dependencies._job_queue = prev_queue

	with session_scope(dependencies._session_factory) as s:
		jobs = SqlLabelFeedbackJobRepository(s).list_by_dataset(UUID(inf_ds_id))
		assert jobs[0].status == FeedbackJobStatus.FAILED
		assert "Simulated queue broker outage" in (jobs[0].error_message or "")

	# Lock is released so immediate retry in sync mode succeeds (202, not 409)
	retry_sync = client.post(f"/api/v1/datasets/{inf_ds_id}/feedback-sync", params={"project_id": proj_id})
	assert retry_sync.status_code == 202, retry_sync.text


@pytest.mark.parametrize("dispatch_mode", ["sync", "queue"])
def test_e2e_closed_loop_detection_investigate_poller_fe_train_and_combine(
	dispatch_mode: str,
	server_settings,
	monkeypatch,
):
	"""ISS-070 / INV-002 / INV-003 / INV-008 / INV-009: Full closed loop in sync & queue modes:
	upload inference CSV -> auto Dataset(INFERENCE, PENDING_LABELS) -> investigate & resolve -> poller sync ->
	READY -> data_scientist FE & Train -> combine datasets -> reopen & resync -> promote-readiness -> cross-project 404."""
	from usfds_server import dependencies
	from usfds_server.api import app
	from usfds_server.providers.insight import get_active_analytic_engine
	from usfds_server.services.feedback_poller import LabelFeedbackPoller
	from usfds_worker.handlers import WorkerContext
	from usfds_worker.testing import InlineJobQueue

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "dispatch_backend", dispatch_mode)
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as client:
		queue: InlineJobQueue | None = None
		if dispatch_mode == "queue":
			holder: dict[str, InlineJobQueue] = {}
			queue = InlineJobQueue(
				lambda: WorkerContext(
					session_factory=dependencies._session_factory,
					storage=dependencies.get_storage(),
					analytic_engine=get_active_analytic_engine(storage=dependencies.get_storage()),
					job_queue=holder.get("queue"),
				)
			)
			holder["queue"] = queue
			dependencies._job_queue = queue

		admin_h = _login_headers(client, "admin", "AdminPass123!")
		proj_id = client.post("/api/v1/projects", json={"project_name": f"E2E Loop {dispatch_mode}"}, headers=admin_h).json()["data"]["project_id"]
		other_proj_id = client.post("/api/v1/projects", json={"project_name": "Other Proj"}, headers=admin_h).json()["data"]["project_id"]

		roles = client.get("/api/v1/rbac/roles", headers=admin_h).json()["data"]
		fa_role = next(r for r in roles if r["name"] == "fraud_analyst")
		ds_role = next(r for r in roles if r["name"] == "data_scientist")
		client.post(
			f"/api/v1/projects/{proj_id}/members",
			json={"username": "fa_loop", "password": "FaPass123!", "role_id": fa_role["role_id"]},
			headers=admin_h,
		)
		client.post(
			f"/api/v1/projects/{proj_id}/members",
			json={"username": "ds_loop", "password": "DsPass123!", "role_id": ds_role["role_id"]},
			headers=admin_h,
		)
		fa_h = _login_headers(client, "fa_loop", "FaPass123!")
		ds_h = _login_headers(client, "ds_loop", "DsPass123!")

		# Admin sets debounce_seconds=0 for fast deterministic poller ticks
		pol_cfg = client.get("/api/v1/system-metadata/label-feedback-policy", headers=admin_h).json()["data"]["config"]
		pol_cfg["debounce_seconds"] = 0
		assert client.put("/api/v1/system-metadata/label-feedback-policy", json=pol_cfg, headers=admin_h).status_code == 200

		# 1. Seed initial TRAINING dataset, map schema, FE, and rule so Detection & Combine can run
		tr_csv = Path(server_settings.storage_dir) / f"tr_{dispatch_mode}.csv"
		_make_training_csv(tr_csv, n_rows=40)
		imp_res = client.post(
			"/api/v1/datasets/import",
			json={"file_path": str(tr_csv), "dataset_name": "seed_train", "project_id": proj_id},
			headers=ds_h,
		)
		assert imp_res.status_code == 201, imp_res.text
		train_ds_id = imp_res.json()["data"]["dataset"]["dataset_id"]
		assert client.post(
			f"/api/v1/datasets/{train_ds_id}/schema-mapping",
			json={"event_id_column": "event_id", "user_id_column": "user_id", "time_column": "timestamp", "amount_column": "amount", "target_column": "label"},
			headers=ds_h,
		).status_code == 201
		assert client.post(
			"/api/v1/rules",
			json={"project_id": proj_id, "rule_code": "R-E2E", "name": "High Amt", "condition": {">": [{"var": "amount"}, 800]}, "action": "REJECT", "status": "ACTIVE"},
			headers=admin_h,
		).status_code == 201

		# 2. fraud_analyst uploads unlabeled inference CSV -> auto-registered Dataset(INFERENCE, PENDING_LABELS)
		inf_csv = Path(server_settings.storage_dir) / f"inf_{dispatch_mode}.csv"
		_make_unlabeled_inference_csv(inf_csv)
		det_res = client.post(
			"/api/v1/detection/jobs",
			json={"project_id": proj_id, "input_file_path": str(inf_csv), "use_rules": True},
			headers=fa_h,
		)
		assert det_res.status_code == 201, det_res.text
		det_data = det_res.json()["data"]
		det_job_id = det_data["job_id"]
		inf_ds_id = det_data["summary_metrics"]["dataset_id"]

		ds_detail = client.get(f"/api/v1/datasets/{inf_ds_id}", params={"project_id": proj_id}, headers=ds_h).json()["data"]["dataset"]
		assert ds_detail["dataset_purpose"] == "INFERENCE"
		assert ds_detail["training_readiness"] == "PENDING_LABELS"

		# 3. fraud_analyst sends 5 flagged rows to Investigation and resolves 4/5 (80% -> threshold_ratio=0.8 passes!)
		flagged_evs = [f"INF-{i:04d}" for i in range(20, 25)]
		send_res = client.post(
			f"/api/v1/detection/jobs/{det_job_id}/send-to-investigation",
			json={"event_ids": flagged_evs},
			headers=fa_h,
		)
		assert send_res.status_code == 201, send_res.text
		created_case_ids = send_res.json()["data"]["created_case_ids"]
		assert len(created_case_ids) == 5

		for idx, cid in enumerate(created_case_ids[:4]):
			verdict = "FRAUD" if idx < 2 else "LEGITIMATE"
			reason = "OTHER_FRAUD" if idx < 2 else "OTHER_LEGITIMATE"
			r = client.post(
				f"/api/v1/cases/{cid}/resolve",
				params={"project_id": proj_id},
				json={
					"expected_version": 1,
					"verdict": verdict,
					"reason": reason,
					"summary": "Verified closed-loop investigation evidence for label feedback",
				},
				headers=fa_h,
			)
			assert r.status_code == 200, r.text

		# 4. Run LabelFeedbackPoller -> syncs labels & transitions Dataset(INFERENCE) -> READY
		poller = LabelFeedbackPoller(
			session_factory_getter=lambda: dependencies._session_factory,
			storage_getter=lambda: dependencies.get_storage(),
			job_queue_getter=lambda: dependencies.get_job_queue(),
			dispatch_backend_getter=lambda: dispatch_mode,
			interval_seconds=60.0,
		)
		assert poller.poll_once() == 1
		if queue is not None:
			assert any(j["name"] == JOB_LABEL_FEEDBACK_SYNC and j["state"] == "completed" for j in queue.jobs)

		jobs_res = client.get(f"/api/v1/datasets/{inf_ds_id}/feedback-jobs", params={"project_id": proj_id}, headers=ds_h)
		assert jobs_res.status_code == 200
		fb_jobs = jobs_res.json()["data"]
		assert len(fb_jobs) == 1 and fb_jobs[0]["status"] == "COMPLETED"

		# Dataset filter query & READY status
		ready_list = client.get(
			"/api/v1/datasets",
			params={"project_id": proj_id, "purpose": "INFERENCE", "readiness": "READY"},
			headers=ds_h,
		)
		assert ready_list.status_code == 200
		assert len(ready_list.json()["data"]["items"]) == 1
		assert ready_list.json()["data"]["items"][0]["latest_feedback_job"]["status"] == "COMPLETED"

		# 5. non-owner data_scientist runs FE + Training directly on INFERENCE dataset (dataset:update PROJECT scope!)
		fe_res = client.post(
			f"/api/v1/datasets/{inf_ds_id}/feature-engineering",
			json={"enable_hour_of_day": True, "enable_amount_ratios": False, "enable_velocity_features": False},
			headers=ds_h,
		)
		assert fe_res.status_code == 201, fe_res.text
		fe_art_id = fe_res.json()["data"]["artifact_id"]

		models = client.get("/api/v1/training/models", params={"project_id": proj_id}, headers=ds_h).json()["data"]["items"]
		rf_id = next(m["model_id"] for m in models if m["model_name"] == "random_forest")
		run_res = client.post(
			"/api/v1/training/runs",
			json={"project_id": proj_id, "model_id": rf_id, "dataset_artifact_id": fe_art_id, "hyperparameters": {"n_estimators": 5}},
			headers=ds_h,
		)
		assert run_res.status_code == 201, run_res.text

		# 6. Combine TRAINING READY + INFERENCE READY datasets
		combine_res = client.post(
			"/api/v1/datasets/combine",
			json={"project_id": proj_id, "dataset_ids": [train_ds_id, inf_ds_id], "dataset_name": "combined_loop"},
			headers=ds_h,
		)
		assert combine_res.status_code == 201, combine_res.text
		combined_ds = combine_res.json()["data"]["dataset"]
		assert combined_ds["dataset_purpose"] == "TRAINING"
		assert combined_ds["training_readiness"] == "READY"
		if queue is not None:
			assert any(j["name"] == JOB_DATASET_COMBINE and j["state"] == "completed" for j in queue.jobs)

		# 7. Reopen 1 resolved case -> poller triggers resync -> produces 2nd immutable MAPPED artifact & demotes READY -> PENDING_LABELS
		reopen_res = client.post(
			f"/api/v1/cases/{created_case_ids[0]}/reopen",
			params={"project_id": proj_id},
			json={"expected_version": 2, "summary": "Re-checking verdict"},
			headers=fa_h,
		)
		assert reopen_res.status_code == 200
		assert poller.poll_once() == 1

		after_reopen = client.get(f"/api/v1/datasets/{inf_ds_id}", params={"project_id": proj_id}, headers=ds_h).json()["data"]
		mapped_arts = [a for a in after_reopen["artifacts"] if a["pipeline_stage"] == "MAPPED"]
		assert len(mapped_arts) == 2
		assert after_reopen["dataset"]["training_readiness"] == "PENDING_LABELS"

		# 8. Manual promote-readiness: short reason < 10 -> 400; valid reason -> 200 & READY
		assert client.post(
			f"/api/v1/datasets/{inf_ds_id}/promote-readiness",
			params={"project_id": proj_id},
			json={"reason": "short"},
			headers=ds_h,
		).status_code == 400
		prom_res = client.post(
			f"/api/v1/datasets/{inf_ds_id}/promote-readiness",
			params={"project_id": proj_id},
			json={"reason": "Đủ dữ liệu và phân bổ lớp cân bằng để mở khóa huấn luyện thử nghiệm"},
			headers=ds_h,
		)
		assert prom_res.status_code == 200, prom_res.text
		assert prom_res.json()["data"]["dataset"]["training_readiness"] == "READY"

		# 9. Cross-project anti-404-oracle checks (INV-002)
		assert client.get(
			f"/api/v1/datasets/{inf_ds_id}/feedback-jobs",
			params={"project_id": other_proj_id},
			headers=admin_h,
		).status_code == 404
		assert client.post(
			f"/api/v1/datasets/{inf_ds_id}/feedback-sync",
			params={"project_id": other_proj_id},
			headers=admin_h,
		).status_code == 404
		assert client.post(
			f"/api/v1/datasets/{inf_ds_id}/promote-readiness",
			params={"project_id": other_proj_id},
			json={"reason": "Cross project check reason"},
			headers=admin_h,
		).status_code == 404


def test_combine_datasets_rbac_read_scope_and_isolation(server_settings, monkeypatch):
	"""INV-002 / INV-003: POST /datasets/combine enforces dataset:read scope + per-source owner_id,
	anti-404-oracle across projects, and blocks PENDING_LABELS source datasets (409)."""
	from usfds_server.api import app

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "dispatch_backend", "sync")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as client:
		admin_h = _login_headers(client, "admin", "AdminPass123!")
		proj1 = client.post("/api/v1/projects", json={"project_name": "Combine Auth P1"}, headers=admin_h).json()["data"]["project_id"]
		proj2 = client.post("/api/v1/projects", json={"project_name": "Combine Auth P2"}, headers=admin_h).json()["data"]["project_id"]

		roles = client.get("/api/v1/rbac/roles", headers=admin_h).json()["data"]
		ds_role = next(r for r in roles if r["name"] == "data_scientist")

		# Custom role: dataset:create PROJECT + dataset:read OWN (cannot read teammate's datasets)
		own_role_res = client.post(
			"/api/v1/rbac/roles",
			json={
				"name": "combine_own_reader",
				"display_name": "Combine Own Reader",
				"scope": "PROJECT",
				"grants": [
					{"permission_code": "dataset:create", "grant_scope": "PROJECT"},
					{"permission_code": "dataset:read", "grant_scope": "OWN"},
					{"permission_code": "project:read", "grant_scope": "PROJECT"},
				],
			},
			headers=admin_h,
		)
		assert own_role_res.status_code == 201, own_role_res.text
		own_role_id = own_role_res.json()["data"]["role_id"]

		# Custom role: dataset:create ONLY (no dataset:read at all)
		no_read_role_res = client.post(
			"/api/v1/rbac/roles",
			json={
				"name": "combine_no_read",
				"display_name": "Combine No Read",
				"scope": "PROJECT",
				"grants": [
					{"permission_code": "dataset:create", "grant_scope": "PROJECT"},
					{"permission_code": "project:read", "grant_scope": "PROJECT"},
				],
			},
			headers=admin_h,
		)
		assert no_read_role_res.status_code == 201, no_read_role_res.text
		no_read_role_id = no_read_role_res.json()["data"]["role_id"]

		assert client.post(
			f"/api/v1/projects/{proj1}/members",
			json={"username": "own_user", "password": "OwnPass123!", "role_id": own_role_id},
			headers=admin_h,
		).status_code == 201
		assert client.post(
			f"/api/v1/projects/{proj1}/members",
			json={"username": "noread_user", "password": "NoReadPass123!", "role_id": no_read_role_id},
			headers=admin_h,
		).status_code == 201
		assert client.post(
			f"/api/v1/projects/{proj1}/members",
			json={"username": "peer_ds", "password": "PeerPass123!", "role_id": ds_role["role_id"]},
			headers=admin_h,
		).status_code == 201

		own_h = _login_headers(client, "own_user", "OwnPass123!")
		noread_h = _login_headers(client, "noread_user", "NoReadPass123!")
		peer_h = _login_headers(client, "peer_ds", "PeerPass123!")

		csv_a1 = Path(server_settings.storage_dir) / "c_a1.csv"
		csv_a2 = Path(server_settings.storage_dir) / "c_a2.csv"
		csv_b = Path(server_settings.storage_dir) / "c_b.csv"
		csv_p2 = Path(server_settings.storage_dir) / "c_p2.csv"
		_make_training_csv(csv_a1, n_rows=20)
		_make_training_csv(csv_a2, n_rows=20)
		_make_training_csv(csv_b, n_rows=20)
		_make_training_csv(csv_p2, n_rows=20)

		def _imp_and_map(csv_p: Path, name: str, pid: str, hdrs: dict[str, str]) -> str:
			r = client.post("/api/v1/datasets/import", json={"file_path": str(csv_p), "dataset_name": name, "project_id": pid}, headers=hdrs)
			assert r.status_code == 201, r.text
			did = r.json()["data"]["dataset"]["dataset_id"]
			m = client.post(
				f"/api/v1/datasets/{did}/schema-mapping",
				json={"event_id_column": "event_id", "user_id_column": "user_id", "time_column": "timestamp", "amount_column": "amount", "target_column": "label"},
				headers=admin_h,
			)
			assert m.status_code == 201, m.text
			return did

		ds_a1 = _imp_and_map(csv_a1, "ds_a1", proj1, own_h)
		ds_a2 = _imp_and_map(csv_a2, "ds_a2", proj1, own_h)
		ds_b = _imp_and_map(csv_b, "ds_b", proj1, peer_h)
		ds_p2 = _imp_and_map(csv_p2, "ds_p2", proj2, admin_h)

		# Inference PENDING_LABELS dataset in proj1
		assert client.post(
			"/api/v1/rules",
			json={"project_id": proj1, "rule_code": "R-COMB-RBAC", "name": "High Amt", "condition": {">": [{"var": "amount"}, 800]}, "action": "REJECT", "status": "ACTIVE"},
			headers=admin_h,
		).status_code == 201
		inf_csv = Path(server_settings.storage_dir) / "c_inf.csv"
		_make_unlabeled_inference_csv(inf_csv)
		det = client.post("/api/v1/detection/jobs", json={"project_id": proj1, "input_file_path": str(inf_csv), "use_rules": True}, headers=admin_h)
		assert det.status_code == 201, det.text
		ds_pending = det.json()["data"]["summary_metrics"]["dataset_id"]

		# 1. Missing dataset:read entirely -> 403
		assert client.post(
			"/api/v1/datasets/combine",
			json={"project_id": proj1, "dataset_ids": [ds_a1, ds_a2], "dataset_name": "fail_no_read"},
			headers=noread_h,
		).status_code == 403

		# 2. GrantScope.OWN combining another member's dataset -> 403
		assert client.post(
			"/api/v1/datasets/combine",
			json={"project_id": proj1, "dataset_ids": [ds_a1, ds_b], "dataset_name": "fail_other_owner"},
			headers=own_h,
		).status_code == 403

		# 3. Cross-project dataset & non-existent UUID -> both return 404 (INV-002 anti-oracle)
		missing_id = str(uuid4())
		assert client.post(
			"/api/v1/datasets/combine",
			json={"project_id": proj1, "dataset_ids": [ds_a1, ds_p2], "dataset_name": "fail_cross_proj"},
			headers=own_h,
		).status_code == 404
		assert client.post(
			"/api/v1/datasets/combine",
			json={"project_id": proj1, "dataset_ids": [ds_a1, missing_id], "dataset_name": "fail_missing_id"},
			headers=own_h,
		).status_code == 404
		assert client.post(
			f"/api/v1/datasets/{missing_id}/feedback-sync",
			params={"project_id": proj1},
			headers=admin_h,
		).status_code == 404
		assert client.post(
			f"/api/v1/datasets/{missing_id}/promote-readiness",
			params={"project_id": proj1},
			json={"reason": "Missing dataset oracle parity check"},
			headers=admin_h,
		).status_code == 404

		# 4. PENDING_LABELS dataset -> 409
		assert client.post(
			"/api/v1/datasets/combine",
			json={"project_id": proj1, "dataset_ids": [ds_b, ds_pending], "dataset_name": "fail_pending"},
			headers=peer_h,
		).status_code == 409

		# 5. Combining own two READY datasets -> 201
		ok = client.post(
			"/api/v1/datasets/combine",
			json={"project_id": proj1, "dataset_ids": [ds_a1, ds_a2], "dataset_name": "ok_own_combine"},
			headers=own_h,
		)
		assert ok.status_code == 201, ok.text


