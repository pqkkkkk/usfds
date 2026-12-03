"""M2 acceptance tests for the custom report builder API: catalog, query (sync + queue) and saved reports (ISS-069)."""
import json
from uuid import UUID, uuid4

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from usfds_core.domain.entities.auth import Role
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, RoleScope, UserStatus
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database.repos.auth import SqlProjectMemberRepository, SqlRoleRepository, SqlUserRepository
from usfds_infra.database.repos.detection import SqliteDetectionJobRepository
from usfds_infra.database.repos.project import SqliteProjectRepository
from usfds_infra.job_queue import JOB_INSIGHT_REPORT, QUEUE_ANALYTICS
from usfds_infra.security import PasswordHasher

_SPEC = {"measures": ["tx_count", "total_amount"], "dimensions": ["final_action"], "chart_type": "BAR"}
_EXPECTED_ROWS = {
	"ALLOW": (1, 25.0),
	"REVIEW": (1, 80.0),
	"REJECT": (1, 1500.0),
}


def _seed_job(project_id: str, owner_id: str) -> None:
	"""Writes one COMPLETED detection job (3 scanned transactions) for `project_id` into the shared storage/DB."""
	from usfds_server import dependencies

	job_id = uuid4()
	rows = [
		{"event_id": "EV-1", "user_id": "U-1", "timestamp": "2026-11-02T01:30:00Z", "amount": 1500.0, "model_score": 0.94,
		 "rule_action": "REJECT", "final_action": "REJECT", "is_flagged": 1, "triggered_rules": json.dumps(["R_ATO"]), "label": 1},
		{"event_id": "EV-2", "user_id": "U-2", "timestamp": "2026-11-02T14:00:00Z", "amount": 80.0, "model_score": 0.62,
		 "rule_action": "ALLOW", "final_action": "REVIEW", "is_flagged": 1, "triggered_rules": "[]", "label": 0},
		{"event_id": "EV-3", "user_id": "U-3", "timestamp": "2026-11-02T16:00:00Z", "amount": 25.0, "model_score": 0.05,
		 "rule_action": "ALLOW", "final_action": "ALLOW", "is_flagged": 0, "triggered_rules": "[]", "label": 0},
	]
	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	dependencies.get_storage().save_bytes(path, pd.DataFrame(rows).to_parquet(index=False))
	with dependencies._session_factory() as session:
		SqliteDetectionJobRepository(session).save(DetectionJob(
			job_id=job_id, project_id=UUID(project_id), user_id=UUID(owner_id), job_name="Scan", output_path=path, score_threshold=0.5,
			status=DetectionJobStatus.COMPLETED, total_records=3, fraud_records=2,
		))
		session.commit()


def _create_project(client: TestClient) -> tuple[str, str]:
	res = client.post("/api/v1/projects", json={"project_name": f"Custom Report {uuid4().hex[:6]}"})
	assert res.status_code == 201, res.text
	data = res.json()["data"]
	return data["project_id"], data["user_id"]


def _assert_expected_rows(body: dict) -> None:
	data = body["data"]
	by_action = {r["final_action"]: (r["tx_count"], r["total_amount"]) for r in data["rows"]}
	assert by_action == _EXPECTED_ROWS
	assert data["truncated"] is False


def test_catalog_endpoint_lists_measures_dimensions_and_limits(client):
	"""ISS-069: the catalog is static, Vietnamese-labelled and exposes limits + flags the builder UI needs."""
	project_id, _ = _create_project(client)
	res = client.get("/api/v1/reports/custom/catalog", params={"project_id": project_id})
	assert res.status_code == 200, res.text
	data = res.json()["data"]
	measures = {m["key"]: m for m in data["measures"]}
	dimensions = {d["key"]: d for d in data["dimensions"]}
	assert len(measures) == 14 and len(dimensions) == 16
	assert measures["labeled_fraud_rate"]["requires_label"] is True
	assert measures["labeled_fraud_rate"]["label"] == "Tỷ lệ gian lận (trên giao dịch có nhãn)"
	assert dimensions["merchant_id"]["high_cardinality"] is True
	assert dimensions["final_action"]["options"] is not None
	assert data["limits"]["max_row_limit"] == 500 and data["limits"]["small_sample_threshold"] == 30
	assert set(data["chart_types"]) == {"KPI", "BAR", "LINE", "PIE", "TABLE"}


def test_custom_query_in_sync_mode_returns_expected_rows(client):
	project_id, owner_id = _create_project(client)
	_seed_job(project_id, owner_id)
	res = client.post("/api/v1/reports/custom/query", json={"project_id": project_id, "spec": _SPEC})
	assert res.status_code == 200, res.text
	_assert_expected_rows(res.json())


def test_custom_query_returns_same_result_in_queue_mode(client_queue_mode):
	"""INV-008, P-03: queue mode returns the same payload through router -> JSON job -> worker handler."""
	project_id, owner_id = _create_project(client_queue_mode)
	_seed_job(project_id, owner_id)
	res = client_queue_mode.post("/api/v1/reports/custom/query", json={"project_id": project_id, "spec": _SPEC})
	assert res.status_code == 200, res.text
	_assert_expected_rows(res.json())
	assert [(j["queue"], j["name"], j["state"]) for j in client_queue_mode.job_queue.jobs] == [
		(QUEUE_ANALYTICS, JOB_INSIGHT_REPORT, "completed"),
	]


@pytest.mark.parametrize("mode", ["client", "client_queue_mode"])
def test_custom_query_invalid_spec_returns_400(mode, request):
	"""ISS-069: spec violations are `400` with a message, in both dispatch modes."""
	test_client = request.getfixturevalue(mode)
	project_id, _ = _create_project(test_client)
	for bad_spec in (
		{"measures": ["tx_count"], "dimensions": ["final_action", "rule_action"], "chart_type": "PIE"},
		{"measures": ["drop table"], "dimensions": [], "chart_type": "KPI"},
	):
		res = test_client.post("/api/v1/reports/custom/query", json={"project_id": project_id, "spec": bad_spec})
		assert res.status_code == 400, res.text
		assert res.json()["error"] or res.json()["message"]


def _required_mode(server_settings, monkeypatch) -> TestClient:
	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")
	from usfds_server.api import app

	return TestClient(app)


def _seed_users_and_projects():
	"""alice: data_scientist (report:read only) on P1. bob: fraud_analyst (read + create) on P1 and P2. carol: not a member."""
	from usfds_server import dependencies

	ids = {"p1": uuid4(), "p2": uuid4(), "p3": uuid4()}
	hasher = PasswordHasher()
	with dependencies._session_factory() as session:
		users, roles, projects, members = SqlUserRepository(session), SqlRoleRepository(session), SqliteProjectRepository(session), SqlProjectMemberRepository(session)
		admin = users.get_by_username("admin")
		system_member = roles.get_by_scope_and_name(RoleScope.SYSTEM, "system_member")
		user_ids = {}
		for name in ("alice", "bob", "carol"):
			user_ids[name] = uuid4()
			users.save(User(
				user_id=user_ids[name], username=name, email=f"{name}@usfds.local", full_name=name.title(),
				password_hash=hasher.hash(f"{name.title()}Pass123!"), status=UserStatus.ACTIVE,
			))
			roles.set_system_user_roles(user_ids[name], [system_member.role_id])
		for key in ("p1", "p2", "p3"):
			projects.save(Project(project_id=ids[key], project_name=f"Project {key}", user_id=admin.user_id))
		ds_role = roles.get_by_scope_and_name(RoleScope.PROJECT, "data_scientist")
		analyst_role = roles.get_by_scope_and_name(RoleScope.PROJECT, "fraud_analyst")
		no_read = roles.save(Role(role_id=uuid4(), name="no_report_read", display_name="No report read", scope=RoleScope.PROJECT))
		members.add_member(ids["p1"], user_ids["alice"], ds_role.role_id)
		members.add_member(ids["p1"], user_ids["bob"], analyst_role.role_id)
		members.add_member(ids["p2"], user_ids["bob"], analyst_role.role_id)
		members.add_member(ids["p3"], user_ids["alice"], no_read.role_id)
		session.commit()
	return {k: str(v) for k, v in ids.items()}


def _login(client: TestClient, name: str) -> dict:
	res = client.post("/api/v1/auth/login", json={"username": name, "password": f"{name.title()}Pass123!"})
	assert res.status_code == 200, res.text
	return {"Authorization": f"Bearer {res.json()['data']['access_token']}"}


def test_custom_query_requires_report_read_and_project_membership(server_settings, monkeypatch):
	"""INV-001..003: unauthenticated -> 401; members with report:read -> 200; non-members / no report:read -> 403."""
	with _required_mode(server_settings, monkeypatch) as client:
		ids = _seed_users_and_projects()
		body = {"project_id": ids["p1"], "spec": _SPEC}
		assert client.post("/api/v1/reports/custom/query", json=body).status_code == 401

		alice = _login(client, "alice")
		ok = client.post("/api/v1/reports/custom/query", json=body, headers=alice)
		assert ok.status_code == 200, ok.text
		assert ok.json()["data"]["rows"] == []  # empty project -> empty state, not an error
		assert client.get("/api/v1/reports/custom/catalog", params={"project_id": ids["p1"]}, headers=alice).status_code == 200

		assert client.post("/api/v1/reports/custom/query", json={**body, "project_id": ids["p2"]}, headers=alice).status_code == 403  # not a member
		assert client.post("/api/v1/reports/custom/query", json={**body, "project_id": ids["p3"]}, headers=alice).status_code == 403  # no report:read
		assert client.get("/api/v1/reports/custom/catalog", params={"project_id": ids["p2"]}, headers=alice).status_code == 403
		assert client.post("/api/v1/reports/custom/query", json=body, headers=_login(client, "carol")).status_code == 403


def test_saved_report_crud_permissions_and_cross_project_404(server_settings, monkeypatch):
	"""INV-002/003: write needs report:create; cross-project ids are 404; duplicate names are 409."""
	with _required_mode(server_settings, monkeypatch) as client:
		ids = _seed_users_and_projects()
		alice, bob = _login(client, "alice"), _login(client, "bob")
		payload = {"project_id": ids["p1"], "name": "Theo hành động", "description": "demo", "spec": _SPEC}

		assert client.post("/api/v1/reports/custom", json=payload, headers=alice).status_code == 403  # read-only role

		created = client.post("/api/v1/reports/custom", json=payload, headers=bob)
		assert created.status_code == 201, created.text
		report = created.json()["data"]
		report_id = report["custom_report_id"]
		assert report["owner_id"] and report["spec"]["chart_type"] == "BAR"
		assert client.post("/api/v1/reports/custom", json=payload, headers=bob).status_code == 409  # duplicate name
		assert client.post("/api/v1/reports/custom", json={**payload, "name": "Sai", "spec": {"measures": ["x"], "chart_type": "KPI"}}, headers=bob).status_code == 400

		# read-only member can list and open, but cannot mutate
		listed = client.get("/api/v1/reports/custom", params={"project_id": ids["p1"]}, headers=alice)
		assert listed.status_code == 200 and [r["name"] for r in listed.json()["data"]] == ["Theo hành động"]
		assert client.get(f"/api/v1/reports/custom/{report_id}", params={"project_id": ids["p1"]}, headers=alice).status_code == 200
		update_body = {"project_id": ids["p1"], "name": "Đổi tên", "description": "", "spec": {**_SPEC, "chart_type": "PIE", "dimensions": ["case_priority"], "measures": ["tx_count"]}}
		assert client.put(f"/api/v1/reports/custom/{report_id}", json=update_body, headers=alice).status_code == 403
		assert client.delete(f"/api/v1/reports/custom/{report_id}", params={"project_id": ids["p1"]}, headers=alice).status_code == 403

		# bob is a member of P2 too: the P1 report id must not be reachable through P2
		assert client.get(f"/api/v1/reports/custom/{report_id}", params={"project_id": ids["p2"]}, headers=bob).status_code == 404
		assert client.put(f"/api/v1/reports/custom/{report_id}", json={**update_body, "project_id": ids["p2"]}, headers=bob).status_code == 404
		assert client.delete(f"/api/v1/reports/custom/{report_id}", params={"project_id": ids["p2"]}, headers=bob).status_code == 404

		updated = client.put(f"/api/v1/reports/custom/{report_id}", json=update_body, headers=bob)
		assert updated.status_code == 200, updated.text
		assert updated.json()["data"]["name"] == "Đổi tên" and updated.json()["data"]["spec"]["chart_type"] == "PIE"

		assert client.delete(f"/api/v1/reports/custom/{report_id}", params={"project_id": ids["p1"]}, headers=bob).status_code == 200
		assert client.get(f"/api/v1/reports/custom/{report_id}", params={"project_id": ids["p1"]}, headers=bob).status_code == 404


def test_saved_report_own_scope_isolation(server_settings, monkeypatch):
	"""INV-003: GrantScope.OWN restricts custom report list/get/update/delete to the report owner."""
	from usfds_server import dependencies

	with _required_mode(server_settings, monkeypatch) as client:
		ids = _seed_users_and_projects()
		hasher = PasswordHasher()
		own_role_id = uuid4()
		with dependencies._session_factory() as session:
			users, roles, members = SqlUserRepository(session), SqlRoleRepository(session), SqlProjectMemberRepository(session)
			own_role = roles.save(Role(role_id=own_role_id, name="own_custom_reporter", display_name="Own Reporter", scope=RoleScope.PROJECT))
			system_member = roles.get_by_scope_and_name(RoleScope.SYSTEM, "system_member")
			dave_id = uuid4()
			users.save(User(
				user_id=dave_id, username="dave", email="dave@usfds.local", full_name="Dave",
				password_hash=hasher.hash("DavePass123!"), status=UserStatus.ACTIVE,
			))
			roles.set_system_user_roles(dave_id, [system_member.role_id])
			members.add_member(UUID(ids["p1"]), dave_id, own_role.role_id)
			session.commit()

		admin_res = client.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass123!"})
		assert admin_res.status_code == 200, admin_res.text
		admin_hdr = {"Authorization": f"Bearer {admin_res.json()['data']['access_token']}"}
		perm_res = client.put(
			f"/api/v1/rbac/roles/{own_role_id}/permissions",
			json={"grants": [
				{"permission_code": "report:read", "grant_scope": "OWN"},
				{"permission_code": "report:create", "grant_scope": "OWN"},
			]},
			headers=admin_hdr,
		)
		assert perm_res.status_code == 200, perm_res.text

		bob, dave = _login(client, "bob"), _login(client, "dave")
		bob_rep = client.post(
			"/api/v1/reports/custom",
			json={"project_id": ids["p1"], "name": "Bob Report", "description": "", "spec": _SPEC},
			headers=bob,
		)
		assert bob_rep.status_code == 201, bob_rep.text
		bob_id = bob_rep.json()["data"]["custom_report_id"]

		dave_rep = client.post(
			"/api/v1/reports/custom",
			json={"project_id": ids["p1"], "name": "Dave Report", "description": "", "spec": _SPEC},
			headers=dave,
		)
		assert dave_rep.status_code == 201, dave_rep.text
		dave_id_rep = dave_rep.json()["data"]["custom_report_id"]

		# Dave (OWN scope) sees only Dave Report, cannot read/update/delete Bob Report
		listed = client.get("/api/v1/reports/custom", params={"project_id": ids["p1"]}, headers=dave)
		assert listed.status_code == 200
		assert [r["name"] for r in listed.json()["data"]] == ["Dave Report"]
		assert client.get(f"/api/v1/reports/custom/{bob_id}", params={"project_id": ids["p1"]}, headers=dave).status_code == 403
		assert client.put(
			f"/api/v1/reports/custom/{bob_id}",
			json={"project_id": ids["p1"], "name": "Hijack", "description": "", "spec": _SPEC},
			headers=dave,
		).status_code == 403
		assert client.delete(f"/api/v1/reports/custom/{bob_id}", params={"project_id": ids["p1"]}, headers=dave).status_code == 403

		# Dave can read/update/delete his own report
		assert client.get(f"/api/v1/reports/custom/{dave_id_rep}", params={"project_id": ids["p1"]}, headers=dave).status_code == 200
		assert client.put(
			f"/api/v1/reports/custom/{dave_id_rep}",
			json={"project_id": ids["p1"], "name": "Dave Updated", "description": "", "spec": _SPEC},
			headers=dave,
		).status_code == 200
		assert client.delete(f"/api/v1/reports/custom/{dave_id_rep}", params={"project_id": ids["p1"]}, headers=dave).status_code == 200
