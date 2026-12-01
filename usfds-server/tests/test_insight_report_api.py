from datetime import datetime, timezone
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pandas as pd

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus
from usfds_core.domain.entities.system import Project
from usfds_infra.database import SqliteDetectionJobRepository, SqliteProjectRepository
from usfds_server.api import app
from usfds_server.config import settings
from usfds_server.dependencies import get_db, get_storage
from usfds_server.routers.investigation_router import ingest_request
from usfds_server.schemas.investigation_api_schemas import CaseIntakeRequest


def test_insight_report_api_endpoints_and_exports(tmp_path):
	old_db, old_storage = settings.db_path, settings.storage_dir
	settings.db_path, settings.storage_dir = str(tmp_path / "reports.db"), str(tmp_path / "storage")
	try:
		with TestClient(app) as client:
			from usfds_infra.database import SqlUserRepository

			project_id, job_id = uuid4(), uuid4()
			session_gen = get_db()
			session = next(session_gen)
			actor_id = SqlUserRepository(session).get_by_username("admin").user_id
			SqliteProjectRepository(session).save(
				Project(project_id=project_id, user_id=actor_id, project_name="Insight Audit Project")
			)

			pred_df = pd.DataFrame([
				{
					"event_id": "EV-1", "user_id": "U-100", "timestamp": "2026-11-02T01:30:00Z",
					"amount": 1500.0, "model_score": 0.94, "rule_action": "REJECT", "final_action": "REJECT",
					"is_flagged": 1, "triggered_rules": json.dumps(["R_ATO"]), "label": 1,
				},
				{
					"event_id": "EV-2", "user_id": "U-200", "timestamp": "2026-11-02T14:00:00Z",
					"amount": 80.0, "model_score": 0.62, "rule_action": "ALLOW", "final_action": "REVIEW",
					"is_flagged": 1, "triggered_rules": "[]", "label": 0,
				},
				{
					"event_id": "EV-3", "user_id": "U-300", "timestamp": "2026-11-02T16:00:00Z",
					"amount": 25.0, "model_score": 0.05, "rule_action": "ALLOW", "final_action": "ALLOW",
					"is_flagged": 0, "triggered_rules": "[]", "label": 0,
				},
			])
			output_rel = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
			get_storage().save_bytes(output_rel, pred_df.to_parquet(index=False))

			SqliteDetectionJobRepository(session).save(
				DetectionJob(
					job_id=job_id,
					project_id=project_id,
					user_id=actor_id,
					job_name="Audit Scan #1",
					output_path=output_rel,
					score_threshold=0.5,
					status=DetectionJobStatus.COMPLETED,
					total_records=3,
					fraud_records=2,
					created_at=datetime(2026, 11, 2, 2, 0, tzinfo=timezone.utc),
				)
			)
			session.commit()
			session_gen.close()

			# Dispatch EV-1 and EV-2 into Investigation and resolve EV-1 as Confirmed Fraud
			intake_gen = get_db()
			intake_session = next(intake_gen)
			intake_res = ingest_request(
				CaseIntakeRequest.model_validate({
					"project_id": str(project_id),
					"detection_job_id": str(job_id),
					"transactions": [
						{
							"event_id": "EV-1", "user_id": "U-100", "timestamp": "2026-11-02T01:30:00Z",
							"amount": 1500.0, "model_score": 0.94, "final_action": "REJECT",
							"triggered_rules": [{"rule_id": str(uuid4()), "rule_version_id": str(uuid4()), "rule_code": "R_ATO", "rule_name": "ATO Rule", "version_number": 1, "action": "REJECT", "trigger_reason": "amount >= 1000"}],
						},
						{
							"event_id": "EV-2", "user_id": "U-200", "timestamp": "2026-11-02T14:00:00Z",
							"amount": 80.0, "model_score": 0.62, "final_action": "REVIEW",
						},
					],
				}),
				intake_session,
				get_storage(),
				"local-analyst",
			)
			intake_session.commit()
			intake_gen.close()

			case_1_id = intake_res["created_case_ids"][0]
			resolve_res = client.post(
				f"/api/v1/cases/{case_1_id}/resolve",
				params={"project_id": str(project_id)},
				json={
					"expected_version": 1,
					"verdict": "FRAUD",
					"reason": "ACCOUNT_TAKEOVER",
					"summary": "Confirmed account takeover via credential stuffing",
					"block_entities": [{"entity_type": "USER_ID", "entity_value": "U-100"}],
				},
			)
			assert resolve_res.status_code == 200, resolve_res.text

			# 1. GET /api/v1/reports/overview
			ov = client.get("/api/v1/reports/overview", params={"project_id": str(project_id)})
			assert ov.status_code == 200, ov.text
			ov_data = ov.json()["data"]
			assert ov_data["kpis"]["gross_scanned_volume"] == 1605.0
			assert ov_data["kpis"]["confirmed_fraud_loss_prevented"] == 1500.0
			assert ov_data["kpis"]["false_positive_friction_volume"] == 80.0  # EV-2 via dataset fallback

			# 2. GET /api/v1/reports/effectiveness
			eff = client.get("/api/v1/reports/effectiveness", params={"project_id": str(project_id)})
			assert eff.status_code == 200, eff.text
			eff_data = eff.json()["data"]
			assert eff_data["attribution"]["total_caught_fraud_count"] == 1
			assert eff_data["rule_leaderboard"][0]["rule_code"] == "R_ATO"

			# 3. GET /api/v1/reports/patterns
			pat = client.get("/api/v1/reports/patterns", params={"project_id": str(project_id)})
			assert pat.status_code == 200, pat.text
			pat_data = pat.json()["data"]
			assert pat_data["watchlist_summary"]["active_blacklist_count"] == 1
			assert len(pat_data["hourly_distribution"]) == 24

			# 4. GET /api/v1/reports/sar/{case_id}
			sar = client.get(
				f"/api/v1/reports/sar/{case_1_id}",
				params={"project_id": str(project_id), "prepared_by": "Compliance Lead"},
			)
			assert sar.status_code == 200, sar.text
			sar_data = sar.json()["data"]
			assert sar_data["section_1_identification"]["subject_user_id"] == "U-100"
			assert sar_data["section_5_mitigation_and_audit"]["is_subject_blacklisted"] is True
			assert "SUSPICIOUS ACTIVITY REPORT" in sar_data["markdown_preview"]

			# 5. GET /api/v1/reports/executive-summary & /api/v1/reports/export
			exec_rep = client.get("/api/v1/reports/executive-summary", params={"project_id": str(project_id)})
			assert exec_rep.status_code == 200
			assert "EXECUTIVE FRAUD & POLICY AUDIT REPORT" in exec_rep.json()["data"]["markdown_preview"]

			dl_md = client.get(
				"/api/v1/reports/export",
				params={"project_id": str(project_id), "report_type": "sar", "file_format": "md", "case_id": case_1_id},
			)
			assert dl_md.status_code == 200
			assert "attachment; filename=" in dl_md.headers.get("content-disposition", "")
	finally:
		settings.db_path, settings.storage_dir = old_db, old_storage


def _seed_report_job(project_name: str) -> str:
	"""Project + completed DetectionJob with 3 scanned transactions, via the running app's DB/storage."""
	from usfds_infra.database import SqlUserRepository
	from usfds_server import dependencies

	project_id, job_id = uuid4(), uuid4()
	session = dependencies._session_factory()
	actor_id = SqlUserRepository(session).get_by_username("admin").user_id
	SqliteProjectRepository(session).save(Project(project_id=project_id, user_id=actor_id, project_name=project_name))
	pred_df = pd.DataFrame([
		{"event_id": "EV-1", "user_id": "U-1", "timestamp": "2026-11-02T01:30:00Z", "amount": 1500.0, "model_score": 0.94,
		 "rule_action": "REJECT", "final_action": "REJECT", "is_flagged": 1, "triggered_rules": json.dumps(["R_ATO"]), "label": 1},
		{"event_id": "EV-2", "user_id": "U-2", "timestamp": "2026-11-02T14:00:00Z", "amount": 80.0, "model_score": 0.62,
		 "rule_action": "ALLOW", "final_action": "REVIEW", "is_flagged": 1, "triggered_rules": "[]", "label": 0},
		{"event_id": "EV-3", "user_id": "U-3", "timestamp": "2026-11-02T16:00:00Z", "amount": 25.0, "model_score": 0.05,
		 "rule_action": "ALLOW", "final_action": "ALLOW", "is_flagged": 0, "triggered_rules": "[]", "label": 0},
	])
	output_rel = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	dependencies.get_storage().save_bytes(output_rel, pred_df.to_parquet(index=False))
	SqliteDetectionJobRepository(session).save(DetectionJob(
		job_id=job_id, project_id=project_id, user_id=actor_id, job_name="Queue Scan", output_path=output_rel,
		score_threshold=0.5, status=DetectionJobStatus.COMPLETED, total_records=3, fraud_records=2,
		created_at=datetime(2026, 11, 2, 2, 0, tzinfo=timezone.utc),
	))
	session.commit()
	session.close()
	return str(project_id)


def test_insight_report_runs_on_analytics_worker_queue_in_queue_mode(client_queue_mode):
	from usfds_infra.job_queue import JOB_INSIGHT_REPORT, QUEUE_ANALYTICS

	project_id = _seed_report_job("Queue Insight")
	params = {"project_id": project_id}

	ov = client_queue_mode.get("/api/v1/reports/overview", params=params)
	assert ov.status_code == 200, ov.text
	assert ov.json()["data"]["kpis"]["gross_scanned_volume"] == 1605.0
	eff = client_queue_mode.get("/api/v1/reports/effectiveness", params=params)
	assert eff.status_code == 200, eff.text
	assert eff.json()["data"]["rule_leaderboard"][0]["rule_code"] == "R_ATO"
	pat = client_queue_mode.get("/api/v1/reports/patterns", params=params)
	assert pat.status_code == 200, pat.text
	assert len(pat.json()["data"]["hourly_distribution"]) == 24
	summary = client_queue_mode.get("/api/v1/reports/executive-summary", params=params)
	assert summary.status_code == 200, summary.text
	export = client_queue_mode.get("/api/v1/reports/export", params={**params, "report_type": "executive", "file_format": "csv"})
	assert export.status_code == 200, export.text
	assert b"R_ATO" in export.content and "attachment" in export.headers["content-disposition"]

	jobs = client_queue_mode.job_queue.jobs
	assert [(j["queue"], j["name"], j["state"]) for j in jobs] == [(QUEUE_ANALYTICS, JOB_INSIGHT_REPORT, "completed")] * 5
	assert {j["attempts"] for j in jobs} == {3}  # analytics jobs retry transient failures (ISS-021)
	assert {j["timeout_seconds"] for j in jobs} == {120.0}


def test_insight_report_queue_mode_maps_worker_lookup_error_to_404(client_queue_mode):
	res = client_queue_mode.get("/api/v1/reports/overview", params={"project_id": str(uuid4())})

	assert res.status_code == 404, res.text
	assert client_queue_mode.job_queue.jobs[-1]["failed_reason"].startswith("LookupError:")


def test_api_reports_return_upgraded_payload_and_model_labels(tmp_path):
	"""SUC-22..25, BR-IR-01, ISS-046: API returns new OLAP keys, resolved model labels, structured HTML, and enforces project isolation."""
	old_db, old_storage = settings.db_path, settings.storage_dir
	settings.db_path, settings.storage_dir = str(tmp_path / "upgraded_reports.db"), str(tmp_path / "storage")
	try:
		with TestClient(app) as client:
			from usfds_core.domain.entities.case import Case, CaseStatus
			from usfds_core.domain.entities.enums import RiskLevel, RuleAction
			from usfds_core.domain.entities.model import Model, ModelVersion
			from usfds_infra.database import (
				SqliteModelRepository,
				SqliteModelVersionRepository,
				SqlUserRepository,
			)
			from usfds_infra.database.case_repositories import SqliteCaseRepository

			project_id, other_project_id, job_id = uuid4(), uuid4(), uuid4()
			session_gen = get_db()
			session = next(session_gen)
			actor_id = SqlUserRepository(session).get_by_username("admin").user_id
			SqliteProjectRepository(session).save(
				Project(project_id=project_id, user_id=actor_id, project_name="FDS Upgraded API")
			)
			SqliteProjectRepository(session).save(
				Project(project_id=other_project_id, user_id=actor_id, project_name="Isolated Other Project")
			)

			model = Model(model_name="fraud_gbdt", display_name="FraudNet GBDT", user_id=actor_id, project_id=project_id)
			SqliteModelRepository(session).save(model)
			mv = ModelVersion(
				model_id=model.model_id,
				semver="1.2.0",
				artifact_uri="models/fraudnet.bin",
				project_id=project_id,
				user_id=actor_id,
			)
			SqliteModelVersionRepository(session).save(mv)

			rows = []
			for i in range(24):
				is_fraud = 1 if i < 6 else 0
				score = 0.90 if is_fraud else round(0.05 + (i % 4) * 0.05, 2)
				action = "REJECT" if is_fraud and i < 3 else ("REVIEW" if is_fraud and i < 5 else "ALLOW")
				rows.append({
					"event_id": f"API-EV-{i}",
					"user_id": f"U-API-{i % 5}",
					"timestamp": f"2026-11-{1 + (i // 12):02d}T{i % 24:02d}:00:00Z",
					"amount": 500.0 if is_fraud else 50.0,
					"model_score": score,
					"rule_action": "REJECT" if i == 0 else "ALLOW",
					"final_action": action,
					"is_flagged": 1 if action != "ALLOW" else 0,
					"triggered_rules": json.dumps(["R_VEL"]) if i == 0 else "[]",
					"label": is_fraud,
					"merchant_category": "RETAIL" if i % 2 == 0 else "TRAVEL",
					"device_id": f"DEV-{i % 3}",
				})
			output_rel = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
			get_storage().save_bytes(output_rel, pd.DataFrame(rows).to_parquet(index=False))

			SqliteDetectionJobRepository(session).save(DetectionJob(
				job_id=job_id,
				project_id=project_id,
				user_id=actor_id,
				model_version_id=mv.version_id,
				job_name="Upgraded Scan",
				output_path=output_rel,
				score_threshold=0.5,
				status=DetectionJobStatus.COMPLETED,
				total_records=24,
				fraud_records=5,
				created_at=datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc),
			))
			SqliteCaseRepository(session).save(Case(
				project_id=project_id,
				event_id="API-EV-0",
				user_id="U-API-0",
				tx_timestamp=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc),
				amount=500.0,
				final_action=RuleAction.REJECT,
				dataset_artifact_id=None,
				detection_job_id=job_id,
				model_version_id=mv.version_id,
				case_code="CASE-API-1",
				model_score=0.90,
				status=CaseStatus.RESOLVED_FRAUD,
				priority=RiskLevel.CRITICAL,
				resolution_reason="VELOCITY_ATTACK",
				resolution_summary="Verified",
				created_at=datetime(2026, 11, 1, 1, 0, tzinfo=timezone.utc),
				resolved_at=datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc),
				resolved_by="analyst_api",
			))
			session.commit()
			session_gen.close()

			params = {"project_id": str(project_id)}
			ov = client.get("/api/v1/reports/overview", params=params)
			assert ov.status_code == 200, ov.text
			ov_data = ov.json()["data"]
			assert "case_sla" in ov_data
			assert ov_data["kpis"]["value_detection_rate"] is not None
			assert ov_data["kpis"]["missed_fraud_amount"] == 500.0

			eff = client.get("/api/v1/reports/effectiveness", params=params)
			assert eff.status_code == 200, eff.text
			eff_data = eff.json()["data"]
			assert "score_drift" in eff_data
			assert "lift_gain_curve" in eff_data
			assert "model_health" in eff_data
			assert len(eff_data["model_comparison"]) == 1
			assert eff_data["model_comparison"][0]["model_name"] == "FraudNet GBDT"
			assert eff_data["model_comparison"][0]["display_label"] == "FraudNet GBDT v1.2.0"

			pat = client.get("/api/v1/reports/patterns", params=params)
			assert pat.status_code == 200, pat.text
			pat_data = pat.json()["data"]
			assert pat_data["segment_analytics"]["merchant_category"]["available"] is True
			assert pat_data["segment_analytics"]["device_id"]["available"] is True

			summary = client.get("/api/v1/reports/executive-summary", params=params)
			assert summary.status_code == 200, summary.text
			assert "case_sla" in summary.json()["data"]["section_2_operations_funnel"]

			exp_html = client.get(
				"/api/v1/reports/export",
				params={**params, "report_type": "executive", "file_format": "html"},
			)
			assert exp_html.status_code == 200, exp_html.text
			assert "<table" in exp_html.text and "@media print" in exp_html.text

			# BR-IR-01 cross-project isolation: other project sees 0 transactions
			other_ov = client.get("/api/v1/reports/overview", params={"project_id": str(other_project_id)})
			assert other_ov.status_code == 200
			assert other_ov.json()["data"]["kpis"]["gross_scanned_count"] == 0
	finally:
		settings.db_path, settings.storage_dir = old_db, old_storage


def test_insight_engine_status_and_sync_api_rbac_and_503(client, server_settings, server_session_factory, monkeypatch):
	"""ISS-067 / INV-001..004,011: RBAC (401/403), ARCHIVED 409, ClickHouse unavailable 503 (SAR still 200), zero secret leaks."""
	from usfds_core.domain.entities.case import Case, CaseStatus
	from usfds_core.domain.entities.enums import ProjectStatus, RiskLevel, RuleAction
	from usfds_core.domain.entities.system import Project, User
	from usfds_infra.database import (
		SqlProjectMemberRepository,
		SqlRoleRepository,
		SqlUserRepository,
		SqliteProjectRepository,
	)
	from usfds_infra.database.case_repositories import SqliteCaseRepository
	from usfds_infra.security import PasswordHasher

	secret_host = "secret-ch-internal.corp.local"
	secret_pass = "super-secret-ch-password-999"

	with server_session_factory() as session:
		admin = SqlUserRepository(session).get_by_username("admin")
		viewer_id = uuid4()
		viewer = User(
			user_id=viewer_id,
			username="report_viewer",
			email="viewer@usfds.local",
			full_name="Report Viewer",
			password_hash=PasswordHasher().hash("viewerpass123"),
		)
		SqlUserRepository(session).save(viewer)

		active_pid = uuid4()
		archived_pid = uuid4()
		SqliteProjectRepository(session).save(
			Project(project_id=active_pid, user_id=admin.user_id, project_name="Active OLAP Proj", status=ProjectStatus.ACTIVE)
		)
		SqliteProjectRepository(session).save(
			Project(project_id=archived_pid, user_id=admin.user_id, project_name="Archived OLAP Proj", status=ProjectStatus.ARCHIVED)
		)

		ds_role = SqlRoleRepository(session).get_by_scope_and_name("PROJECT", "data_scientist")
		assert ds_role is not None
		SqlProjectMemberRepository(session).add_member(active_pid, viewer_id, ds_role.role_id)

		case = Case(
			project_id=active_pid,
			event_id="EV-SAR-ONLY",
			user_id="U-SAR",
			tx_timestamp=datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc),
			amount=420.0,
			final_action=RuleAction.REJECT,
			dataset_artifact_id=None,
			case_code="CASE-CH-503",
			model_score=0.91,
			status=CaseStatus.RESOLVED_FRAUD,
			priority=RiskLevel.HIGH,
			resolution_reason="ACCOUNT_TAKEOVER",
			resolution_summary="Verified fraud",
			resolved_at=datetime(2026, 11, 2, 11, 0, tzinfo=timezone.utc),
			resolved_by="admin",
		)
		SqliteCaseRepository(session).save(case)
		session.commit()

	# 1. Switch to auth_mode=required to test 401 and 403 RBAC
	monkeypatch.setattr(server_settings, "auth_mode", "required")
	assert client.get("/api/v1/reports/engine-status", params={"project_id": str(active_pid)}).status_code == 401
	assert client.post("/api/v1/reports/sync", json={"project_id": str(active_pid), "mode": "incremental"}).status_code == 401

	# Login as viewer (has report:read, lacks report:create)
	v_login = client.post("/api/v1/auth/login", json={"username": "report_viewer", "password": "viewerpass123"})
	assert v_login.status_code == 200, v_login.text
	v_headers = {"Authorization": f"Bearer {v_login.json()['data']['access_token']}"}

	# Viewer can read engine-status on active project, but cannot trigger sync (403)
	st_viewer = client.get("/api/v1/reports/engine-status", params={"project_id": str(active_pid)}, headers=v_headers)
	assert st_viewer.status_code == 200, st_viewer.text
	assert st_viewer.json()["data"]["engine_id"] == "duckdb"
	assert st_viewer.json()["data"]["requires_sync"] is False

	sync_viewer = client.post(
		"/api/v1/reports/sync",
		json={"project_id": str(active_pid), "mode": "incremental"},
		headers=v_headers,
	)
	assert sync_viewer.status_code == 403

	# Login as admin
	a_login = client.post(
		"/api/v1/auth/login",
		json={"username": server_settings.bootstrap_admin_username, "password": server_settings.bootstrap_admin_password},
	)
	assert a_login.status_code == 200, a_login.text
	a_headers = {"Authorization": f"Bearer {a_login.json()['data']['access_token']}"}

	# 2. ARCHIVED project is blocked with 409 Conflict on /sync
	arch_sync = client.post(
		"/api/v1/reports/sync",
		json={"project_id": str(archived_pid), "mode": "incremental"},
		headers=a_headers,
	)
	assert arch_sync.status_code == 409, arch_sync.text

	# 3. Configure ClickHouse unavailable (missing driver) with secret host/password -> 503 on analytics & sync, 200 on SAR, zero secret leak
	monkeypatch.setattr(server_settings, "olap_engine", "clickhouse")
	monkeypatch.setattr(server_settings, "clickhouse_host", secret_host)
	monkeypatch.setattr(server_settings, "clickhouse_password", secret_pass)
	monkeypatch.setattr("importlib.util.find_spec", lambda name: None if name == "clickhouse_connect" else object())

	st_ch = client.get("/api/v1/reports/engine-status", params={"project_id": str(active_pid)}, headers=a_headers)
	assert st_ch.status_code == 200, st_ch.text
	st_text = st_ch.text
	assert secret_host not in st_text and secret_pass not in st_text
	st_data = st_ch.json()["data"]
	assert st_data["engine_id"] == "clickhouse"
	assert st_data["available"] is False
	assert st_data["requires_sync"] is True
	assert st_data["unavailable_reason"]

	ov_503 = client.get("/api/v1/reports/overview", params={"project_id": str(active_pid)}, headers=a_headers)
	assert ov_503.status_code == 503, ov_503.text
	assert secret_host not in ov_503.text and secret_pass not in ov_503.text

	sync_503 = client.post(
		"/api/v1/reports/sync",
		json={"project_id": str(active_pid), "mode": "incremental"},
		headers=a_headers,
	)
	assert sync_503.status_code == 503, sync_503.text
	assert secret_host not in sync_503.text and secret_pass not in sync_503.text

	# SAR dossier reads OLTP only -> MUST still return 200 even when ClickHouse is unavailable
	sar_200 = client.get(
		f"/api/v1/reports/sar/{case.case_id}",
		params={"project_id": str(active_pid)},
		headers=a_headers,
	)
	assert sar_200.status_code == 200, sar_200.text
	assert sar_200.json()["data"]["section_1_identification"]["case_code"] == "CASE-CH-503"


def test_detection_completion_triggers_non_blocking_olap_sync_in_queue_mode(client_queue_mode, server_settings, monkeypatch):
	"""ISS-067 / INV-008: Completing a DetectionJob enqueues JOB_OLAP_SYNC on QUEUE_ANALYTICS; sync failure never fails DetectionJob."""
	from contextlib import nullcontext
	from usfds_core.domain.entities.enums import OlapSyncStatus
	from usfds_core.domain.schemas.inference_payload import BatchInferenceResult
	from usfds_core.services.insight_report.olap_ports import IAnalyticEngineProvider
	from usfds_infra.database import SqlOlapSyncRepository, SqlUserRepository
	from usfds_infra.job_queue import JOB_OLAP_SYNC, QUEUE_ANALYTICS
	from usfds_server import dependencies
	from usfds_server.providers import insight as insight_providers
	from usfds_server.providers.detection import get_inference_service

	class _FakePushClickHouse(IAnalyticEngineProvider):
		def __init__(self):
			self.should_fail = False
			self.synced_jobs: list = []

		@property
		def engine_id(self) -> str:
			return "clickhouse"

		@property
		def display_name(self) -> str:
			return "ClickHouse (Fake)"

		@property
		def requires_sync(self) -> bool:
			return True

		def is_available(self):
			return True, None

		def ensure_schema(self) -> None:
			pass

		def sync_job_facts(self, job, file_storage) -> int:
			if self.should_fail:
				raise ConnectionError("Simulated ClickHouse network outage")
			self.synced_jobs.append(job.job_id)
			return int(job.total_records or 5)

		def purge_project(self, project_id) -> None:
			pass

		def open_query_session(self, project_id, jobs, cases, label_source="VERIFIED_WITH_DATASET_FALLBACK", date_from=None, date_to=None):
			return nullcontext(None)

	fake_ch = _FakePushClickHouse()
	monkeypatch.setattr(server_settings, "olap_engine", "clickhouse")
	monkeypatch.setattr(server_settings, "olap_sync_auto", True)
	monkeypatch.setattr(insight_providers, "get_active_analytic_engine", lambda storage=None: fake_ch)

	# Rebind InlineJobQueue's WorkerContext factory to use our fake ClickHouse engine
	from usfds_worker.handlers import WorkerContext
	client_queue_mode.job_queue._context_factory = lambda: WorkerContext(
		session_factory=dependencies._session_factory,
		storage=dependencies.get_storage(),
		analytic_engine=fake_ch,
		job_queue=client_queue_mode.job_queue,
		olap_sync_auto=True,
	)

	project_id = uuid4()
	job_ok_id = uuid4()
	job_fail_id = uuid4()
	with dependencies._session_factory() as session:
		actor_id = SqlUserRepository(session).get_by_username("admin").user_id
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=actor_id, project_name="Queue Auto-Sync")
		)
		for jid, name in ((job_ok_id, "Job OK"), (job_fail_id, "Job CH Fail")):
			out_rel = f"datasets/{project_id}/inferences/{jid}/predictions.parquet"
			df = pd.DataFrame([
				{
					"event_id": f"E-{jid}-1", "user_id": "U-1", "timestamp": "2026-11-02T01:00:00Z",
					"amount": 100.0, "model_score": 0.9, "rule_action": "ALLOW", "final_action": "REVIEW",
					"triggered_rules": "[]", "label": 1,
				}
			])
			dependencies.get_storage().save_bytes(out_rel, df.to_parquet(index=False))
			SqliteDetectionJobRepository(session).save(DetectionJob(
				job_id=jid, project_id=project_id, user_id=actor_id, job_name=name,
				output_path=out_rel, score_threshold=0.5, status=DetectionJobStatus.RUNNING,
			))
		session.commit()

	# 1. Success path: handle_job_completion enqueues JOB_OLAP_SYNC -> olap_sync_state = SYNCED
	with dependencies._session_factory() as session:
		inf_svc = get_inference_service(
			project_repo=SqliteProjectRepository(session),
			detection_job_repo=SqliteDetectionJobRepository(session),
			storage=dependencies.get_storage(),
			olap_sync_repo=SqlOlapSyncRepository(session),
		)
		done_ok = inf_svc.handle_job_completion(BatchInferenceResult(
			job_id=job_ok_id,
			is_success=True,
			output_path=f"datasets/{project_id}/inferences/{job_ok_id}/predictions.parquet",
			total_records=1,
			fraud_records=1,
			fraud_rate=1.0,
		))
		session.commit()
		assert done_ok.status == DetectionJobStatus.COMPLETED

	olap_jobs = [j for j in client_queue_mode.job_queue.jobs if j["name"] == JOB_OLAP_SYNC]
	assert len(olap_jobs) == 1
	assert olap_jobs[0]["queue"] == QUEUE_ANALYTICS
	assert olap_jobs[0]["state"] == "completed"

	with dependencies._session_factory() as session:
		rec_ok = SqlOlapSyncRepository(session).get_by_project_engine_job(project_id, "clickhouse", job_ok_id)
		assert rec_ok is not None
		assert rec_ok.status == OlapSyncStatus.SYNCED
		assert rec_ok.records_synced == 1

	# 2. ClickHouse outage path: sync marks FAILED, DetectionJob MUST stay COMPLETED (non-blocking)
	fake_ch.should_fail = True
	with dependencies._session_factory() as session:
		inf_svc = get_inference_service(
			project_repo=SqliteProjectRepository(session),
			detection_job_repo=SqliteDetectionJobRepository(session),
			storage=dependencies.get_storage(),
			olap_sync_repo=SqlOlapSyncRepository(session),
		)
		done_fail = inf_svc.handle_job_completion(BatchInferenceResult(
			job_id=job_fail_id,
			is_success=True,
			output_path=f"datasets/{project_id}/inferences/{job_fail_id}/predictions.parquet",
			total_records=1,
			fraud_records=1,
			fraud_rate=1.0,
		))
		session.commit()
		assert done_fail.status == DetectionJobStatus.COMPLETED

	with dependencies._session_factory() as session:
		det = SqliteDetectionJobRepository(session).get_by_id(job_fail_id)
		assert det is not None and det.status == DetectionJobStatus.COMPLETED
		rec_fail = SqlOlapSyncRepository(session).get_by_project_engine_job(project_id, "clickhouse", job_fail_id)
		assert rec_fail is not None
		assert rec_fail.status == OlapSyncStatus.FAILED
		assert "network outage" in (rec_fail.error_message or "")


def test_olap_sync_setup_failure_marks_failed_and_cross_project_job_returns_404(
	client, server_settings, server_session_factory, monkeypatch
):
	"""Regression for BLOCKER 5 & INV-002: ensure_schema/purge_project failures transition SYNCING->FAILED (never stuck), and cross-project job_id returns 404."""
	from contextlib import nullcontext
	import pytest
	from usfds_core.domain.entities.enums import OlapSyncStatus
	from usfds_core.services.insight_report.olap_ports import IAnalyticEngineProvider
	from usfds_infra.database import SqlOlapSyncRepository, SqlUserRepository
	from usfds_server import dependencies
	from usfds_server.providers import insight as insight_providers
	from usfds_worker.handlers import WorkerContext, handle_olap_sync

	class _FailingSetupClickHouse(IAnalyticEngineProvider):
		def __init__(self):
			self.fail_ensure_schema = False
			self.fail_purge = False

		@property
		def engine_id(self) -> str:
			return "clickhouse"

		@property
		def display_name(self) -> str:
			return "ClickHouse (Failing Setup)"

		@property
		def requires_sync(self) -> bool:
			return True

		def is_available(self):
			return True, None

		def ensure_schema(self) -> None:
			if self.fail_ensure_schema:
				raise ConnectionError("ClickHouse ensure_schema failed")

		def sync_job_facts(self, job, file_storage) -> int:
			return 5

		def purge_project(self, project_id) -> None:
			if self.fail_purge:
				raise ConnectionError("ClickHouse purge_project failed")

		def open_query_session(self, project_id, jobs, cases, label_source="VERIFIED_WITH_DATASET_FALLBACK", date_from=None, date_to=None):
			return nullcontext(None)

	fake_engine = _FailingSetupClickHouse()
	monkeypatch.setattr(server_settings, "olap_engine", "clickhouse")
	monkeypatch.setattr(insight_providers, "get_active_analytic_engine", lambda storage=None: fake_engine)

	proj_a, proj_b = uuid4(), uuid4()
	job_a, job_b = uuid4(), uuid4()
	with server_session_factory() as session:
		actor_id = SqlUserRepository(session).get_by_username("admin").user_id
		SqliteProjectRepository(session).save(Project(project_id=proj_a, user_id=actor_id, project_name="Proj A"))
		SqliteProjectRepository(session).save(Project(project_id=proj_b, user_id=actor_id, project_name="Proj B"))
		SqliteDetectionJobRepository(session).save(DetectionJob(
			job_id=job_a, project_id=proj_a, user_id=actor_id, job_name="Job A",
			output_path=f"datasets/{proj_a}/inferences/{job_a}/predictions.parquet",
			status=DetectionJobStatus.COMPLETED, total_records=5,
		))
		SqliteDetectionJobRepository(session).save(DetectionJob(
			job_id=job_b, project_id=proj_b, user_id=actor_id, job_name="Job B",
			output_path=f"datasets/{proj_b}/inferences/{job_b}/predictions.parquet",
			status=DetectionJobStatus.COMPLETED, total_records=5,
		))
		session.commit()

	ctx = WorkerContext(
		session_factory=server_session_factory,
		storage=dependencies.get_storage(),
		analytic_engine=fake_engine,
	)

	# 1. ensure_schema() failure transitions targeted job from SYNCING -> FAILED (never stuck in SYNCING)
	fake_engine.fail_ensure_schema = True
	with pytest.raises(RuntimeError, match="ensure_schema failed"):
		handle_olap_sync(ctx, {"project_id": str(proj_a), "mode": "incremental", "job_id": str(job_a), "raise_on_failure": True})
	with server_session_factory() as session:
		rec = SqlOlapSyncRepository(session).get_by_project_engine_job(proj_a, "clickhouse", job_a)
		assert rec is not None
		assert rec.status == OlapSyncStatus.FAILED
		assert "ensure_schema failed" in (rec.error_message or "")

	# 2. purge_project() failure on full_rebuild marks FAILED instead of leaving SYNCING or wiping records
	fake_engine.fail_ensure_schema = False
	fake_engine.fail_purge = True
	res_purge_fail = handle_olap_sync(ctx, {"project_id": str(proj_a), "mode": "full_rebuild"})
	assert res_purge_fail["jobs_failed"] == 1
	assert res_purge_fail["jobs_synced"] == 0
	with server_session_factory() as session:
		rec = SqlOlapSyncRepository(session).get_by_project_engine_job(proj_a, "clickhouse", job_a)
		assert rec is not None
		assert rec.status == OlapSyncStatus.FAILED
		assert "purge_project failed" in (rec.error_message or "")

	# 3. Cross-project job_id rejected with 404 on POST /api/v1/reports/sync (INV-002)
	fake_engine.fail_purge = False
	cross_resp = client.post(
		"/api/v1/reports/sync",
		json={"project_id": str(proj_a), "mode": "incremental", "job_id": str(job_b)},
	)
	assert cross_resp.status_code == 404, cross_resp.text


