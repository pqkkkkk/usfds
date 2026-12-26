"""M2 acceptance tests for Network Graph read API, live Case/Blacklist overlay, and project isolation (ISS-041 / SUC-19)."""
from datetime import datetime, timezone
import json
from uuid import uuid4

import pandas as pd
from fastapi.testclient import TestClient

from usfds_core.domain.entities.case import BlacklistEntityType, Case, EntityBlacklist
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, ProjectStatus, RuleAction
from usfds_core.domain.entities.system import Project
from usfds_infra.database import SqliteDetectionJobRepository, SqliteProjectRepository, SqlUserRepository
from usfds_infra.database.case_repositories import SqliteBlacklistRepository, SqliteCaseRepository
from usfds_server.api import app
from usfds_server.dependencies import get_storage


def _seed_network_project(session, storage, actor_id, project_id, name: str = "Net Test", status: ProjectStatus = ProjectStatus.ACTIVE):
	SqliteProjectRepository(session).save(
		Project(project_id=project_id, user_id=actor_id, project_name=name, status=status)
	)
	job_id = uuid4()
	df = pd.DataFrame([
		{
			"event_id": "EV-1",
			"user_id": "U-BLK",
			"timestamp": "2026-11-10T10:00:00Z",
			"amount": 500.0,
			"model_score": 0.91,
			"rule_action": "REJECT",
			"final_action": "REJECT",
			"triggered_rules": json.dumps(["R1"]),
			"device_id": "DEV-SHARED",
			"ip_address": "10.1.1.1",
			"merchant_id": "M-1",
			"merchant_category": "CRYPTO",
		},
		{
			"event_id": "EV-2",
			"user_id": "U-OPEN",
			"timestamp": "2026-11-10T11:00:00Z",
			"amount": 320.0,
			"model_score": 0.78,
			"rule_action": "REVIEW",
			"final_action": "REVIEW",
			"triggered_rules": json.dumps(["R2"]),
			"device_id": "DEV-SHARED",
			"ip_address": "10.1.1.2",
			"merchant_id": "M-1",
			"merchant_category": "CRYPTO",
		},
		{
			"event_id": "EV-3",
			"user_id": "U-CLEAN",
			"timestamp": "2026-11-10T12:00:00Z",
			"amount": 90.0,
			"model_score": 0.12,
			"rule_action": "ALLOW",
			"final_action": "ALLOW",
			"triggered_rules": json.dumps([]),
			"device_id": "DEV-SHARED",
			"ip_address": "10.1.1.3",
			"merchant_id": "M-2",
			"merchant_category": "GROCERY",
		},
	])
	output_path = storage.save_bytes(
		f"datasets/{project_id}/inferences/{job_id}/predictions.parquet",
		df.to_parquet(index=False),
	)
	SqliteDetectionJobRepository(session).save(
		DetectionJob(
			job_id=job_id,
			project_id=project_id,
			user_id=actor_id,
			job_name="Network Scan",
			output_path=output_path,
			score_threshold=0.5,
			status=DetectionJobStatus.COMPLETED,
			created_at=datetime(2026, 11, 10, 13, 0, tzinfo=timezone.utc),
		)
	)
	return job_id


def test_network_api_hubs_subgraph_expand_and_edge_transactions_with_live_overlay(client, server_session_factory):
	"""ISS-041 / SUC-19: /api/v1/network/* overlays live Case/Blacklist status even on cache hits and binds case_id on edge transactions."""
	project_id = uuid4()
	with server_session_factory() as session:
		actor_id = SqlUserRepository(session).get_by_username("admin").user_id
		job_id = _seed_network_project(session, get_storage(), actor_id, project_id)
		# Seed 1 blacklisted user and 1 OPEN case
		SqliteBlacklistRepository(session).save(
			EntityBlacklist(
				project_id=project_id,
				entity_type=BlacklistEntityType.USER_ID,
				entity_value="U-BLK",
				reason="Known fraudster account",
				created_by="admin",
			)
		)
		open_case = SqliteCaseRepository(session).save(
			Case(
				project_id=project_id,
				event_id="EV-2",
				user_id="U-OPEN",
				tx_timestamp=datetime(2026, 11, 10, 11, 0, tzinfo=timezone.utc),
				amount=320.0,
				final_action=RuleAction.REVIEW,
				dataset_artifact_id=None,
				detection_job_id=job_id,
				model_score=0.78,
			)
		)
		open_case_id = str(open_case.case_id)
		session.commit()

	params = {"project_id": str(project_id)}

	hubs_res = client.get("/api/v1/network/hubs", params={**params, "days": 90})
	assert hubs_res.status_code == 200, hubs_res.text
	hubs_data = hubs_res.json()["data"]
	assert hubs_data["available"] is True
	assert any(h["id"] == "DEVICE_ID:DEV-SHARED" and h["pattern_type"] == "DEVICE_IP_CARD_HUB" for h in hubs_data["hubs"])

	# 1-hop subgraph from U-OPEN -> DEV-SHARED, IP 10.1.1.2, M-1
	sub_res = client.get(
		"/api/v1/network/subgraph",
		params={**params, "seed_type": "USER_ID", "seed_value": "U-OPEN", "hops": 1, "days": 90},
	)
	assert sub_res.status_code == 200, sub_res.text
	sub = sub_res.json()["data"]
	nodes_by_id = {n["id"]: n for n in sub["nodes"]}
	assert nodes_by_id["USER_ID:U-OPEN"]["risk_status"] == "WARNING"
	assert open_case_id in nodes_by_id["USER_ID:U-OPEN"]["case_ids"]

	# Expand DEV-SHARED -> adds U-BLK (CRITICAL) & U-CLEAN (NORMAL)
	exp_res = client.post(
		"/api/v1/network/expand",
		json={
			"project_id": str(project_id),
			"entity_type": "DEVICE_ID",
			"entity_value": "DEV-SHARED",
			"existing_node_ids": [n["id"] for n in sub["nodes"]],
			"days": 90,
		},
	)
	assert exp_res.status_code == 200, exp_res.text
	added_by_id = {n["id"]: n for n in exp_res.json()["data"]["added_nodes"]}
	assert added_by_id["USER_ID:U-BLK"]["risk_status"] == "CRITICAL"
	assert added_by_id["USER_ID:U-BLK"]["is_blacklisted"] is True
	assert added_by_id["USER_ID:U-CLEAN"]["risk_status"] == "NORMAL"

	# Add U-CLEAN to blacklist AFTER graph is cached -> next subgraph call must reflect live CRITICAL status
	with server_session_factory() as session:
		SqliteBlacklistRepository(session).save(
			EntityBlacklist(
				project_id=project_id,
				entity_type=BlacklistEntityType.USER_ID,
				entity_value="U-CLEAN",
				reason="Blocked after initial graph build",
				created_by="admin",
			)
		)
		session.commit()

	sub2_res = client.get(
		"/api/v1/network/subgraph",
		params={**params, "seed_type": "DEVICE_ID", "seed_value": "DEV-SHARED", "hops": 1, "days": 90},
	)
	assert sub2_res.status_code == 200
	nodes2 = {n["id"]: n for n in sub2_res.json()["data"]["nodes"]}
	assert nodes2["USER_ID:U-CLEAN"]["risk_status"] == "CRITICAL"
	assert nodes2["USER_ID:U-CLEAN"]["is_blacklisted"] is True

	# Edge transactions binds existing case_id
	edge_res = client.get(
		"/api/v1/network/edge-transactions",
		params={**params, "user_id": "U-OPEN", "entity_type": "DEVICE_ID", "entity_value": "DEV-SHARED", "days": 90},
	)
	assert edge_res.status_code == 200, edge_res.text
	txs = edge_res.json()["data"]["transactions"]
	assert len(txs) == 1
	assert txs[0]["event_id"] == "EV-2"
	assert txs[0]["case_id"] == open_case_id
	assert txs[0]["job_id"] == str(job_id)


def test_network_and_bulk_api_project_isolation_and_archived_guard(server_settings, monkeypatch):
	"""ISS-041: Cross-project reads on /api/v1/network/* are forbidden (403/404); ARCHIVED project allows graph reads (200)."""
	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as test_client:
		admin_token = test_client.post(
			"/api/v1/auth/login",
			json={"username": "admin", "password": "AdminPass123!"},
		).json()["data"]["access_token"]
		admin_headers = {"Authorization": f"Bearer {admin_token}"}

		p_a = test_client.post("/api/v1/projects", json={"project_name": "Net Proj A"}, headers=admin_headers).json()["data"]["project_id"]
		p_b = test_client.post("/api/v1/projects", json={"project_name": "Net Proj B"}, headers=admin_headers).json()["data"]["project_id"]

		from usfds_server import dependencies
		with dependencies._session_factory() as session:
			admin_id = SqlUserRepository(session).get_by_username("admin").user_id
			_seed_network_project(session, get_storage(), admin_id, p_a if not isinstance(p_a, str) else uuid4() if False else __import__("uuid").UUID(p_a))
			# Create archived project
			p_arch_id = uuid4()
			_seed_network_project(session, get_storage(), admin_id, p_arch_id, name="Archived Net", status=ProjectStatus.ARCHIVED)
			session.commit()

		# Create user with fraud_analyst role ONLY on project A
		u_res = test_client.post(
			"/api/v1/users",
			json={"username": "net_analyst", "email": "net_analyst@usfds.local", "password": "UserPass123!"},
			headers=admin_headers,
		)
		assert u_res.status_code == 201
		user_id = u_res.json()["data"]["user_id"]
		roles = test_client.get("/api/v1/rbac/roles", headers=admin_headers).json()["data"]
		analyst_role = next(r for r in roles if r["name"] == "fraud_analyst")
		test_client.post(
			f"/api/v1/projects/{p_a}/members/{user_id}/roles",
			json={"role_id": analyst_role["role_id"]},
			headers=admin_headers,
		)

		user_token = test_client.post(
			"/api/v1/auth/login",
			json={"username": "net_analyst", "password": "UserPass123!"},
		).json()["data"]["access_token"]
		user_headers = {"Authorization": f"Bearer {user_token}"}

		# Allowed on Project A
		assert test_client.get("/api/v1/network/hubs", params={"project_id": p_a}, headers=user_headers).status_code == 200
		# Forbidden on Project B
		assert test_client.get("/api/v1/network/hubs", params={"project_id": p_b}, headers=user_headers).status_code in (403, 404)
		assert test_client.get(
			"/api/v1/network/subgraph",
			params={"project_id": p_b, "seed_type": "USER_ID", "seed_value": "U-BLK"},
			headers=user_headers,
		).status_code in (403, 404)
		assert test_client.post(
			"/api/v1/network/expand",
			json={"project_id": p_b, "entity_type": "DEVICE_ID", "entity_value": "DEV-SHARED", "existing_node_ids": []},
			headers=user_headers,
		).status_code in (403, 404)

		# Archived project still allows read-only graph queries as admin
		arch_res = test_client.get("/api/v1/network/hubs", params={"project_id": str(p_arch_id)}, headers=admin_headers)
		assert arch_res.status_code == 200, arch_res.text
		assert arch_res.json()["data"]["available"] is True


def test_network_engine_status_and_sync_api_rbac_and_503(server_settings, monkeypatch):
	"""ISS-066 / INV-001..004,011: /engine-status and /sync enforce RBAC, block ARCHIVED (409), return 503 when configured engine is unavailable, and never leak secrets."""
	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as test_client:
		# 1. Unauthenticated -> 401
		dummy_pid = str(uuid4())
		assert test_client.get("/api/v1/network/engine-status", params={"project_id": dummy_pid}).status_code == 401
		assert test_client.post("/api/v1/network/sync", json={"project_id": dummy_pid, "mode": "incremental"}).status_code == 401

		admin_token = test_client.post(
			"/api/v1/auth/login",
			json={"username": "admin", "password": "AdminPass123!"},
		).json()["data"]["access_token"]
		admin_headers = {"Authorization": f"Bearer {admin_token}"}

		p_active = test_client.post("/api/v1/projects", json={"project_name": "Engine Active"}, headers=admin_headers).json()["data"]["project_id"]

		from usfds_server import dependencies
		with dependencies._session_factory() as session:
			admin_id = SqlUserRepository(session).get_by_username("admin").user_id
			p_arch_id = uuid4()
			_seed_network_project(session, get_storage(), admin_id, p_arch_id, name="Engine Archived", status=ProjectStatus.ARCHIVED)
			session.commit()

		# Create custom read-only role (has case:read, NO case:create) and assign to net_viewer on p_active
		u_res = test_client.post(
			"/api/v1/users",
			json={"username": "net_viewer", "email": "net_viewer@usfds.local", "password": "UserPass123!"},
			headers=admin_headers,
		)
		assert u_res.status_code == 201
		viewer_id = u_res.json()["data"]["user_id"]
		role_res = test_client.post(
			"/api/v1/rbac/roles",
			json={
				"name": "net_case_reader",
				"display_name": "Network Case Reader",
				"scope": "PROJECT",
				"grants": [{"permission_code": "case:read", "grant_scope": "PROJECT"}],
			},
			headers=admin_headers,
		)
		assert role_res.status_code == 201, role_res.text
		viewer_role = role_res.json()["data"]
		test_client.post(
			f"/api/v1/projects/{p_active}/members/{viewer_id}/roles",
			json={"role_id": viewer_role["role_id"]},
			headers=admin_headers,
		)
		viewer_token = test_client.post(
			"/api/v1/auth/login",
			json={"username": "net_viewer", "password": "UserPass123!"},
		).json()["data"]["access_token"]
		viewer_headers = {"Authorization": f"Bearer {viewer_token}"}

		# 2. Default ladybug engine: viewer can read engine-status (200), cannot trigger sync (403)
		st_res = test_client.get("/api/v1/network/engine-status", params={"project_id": p_active}, headers=viewer_headers)
		assert st_res.status_code == 200, st_res.text
		st_data = st_res.json()["data"]
		assert st_data["engine_id"] == "ladybug"
		assert st_data["requires_sync"] is False
		assert st_data["available"] is True

		sync_forbidden = test_client.post(
			"/api/v1/network/sync",
			json={"project_id": p_active, "mode": "incremental"},
			headers=viewer_headers,
		)
		assert sync_forbidden.status_code == 403

		# 3. ARCHIVED project blocks POST /sync with 409 Conflict (INV-011)
		sync_archived = test_client.post(
			"/api/v1/network/sync",
			json={"project_id": str(p_arch_id), "mode": "incremental"},
			headers=admin_headers,
		)
		assert sync_archived.status_code == 409

		# 4. Configured apache_age without Postgres URL (SQLite desktop) -> engine-status reports available=False, queries & sync return 503, no secret leak
		monkeypatch.setattr(server_settings, "graph_engine", "apache_age")
		monkeypatch.setattr(server_settings, "age_db_url", None)
		monkeypatch.setattr(server_settings, "db_url", None)

		age_status = test_client.get("/api/v1/network/engine-status", params={"project_id": p_active}, headers=admin_headers)
		assert age_status.status_code == 200, age_status.text
		age_data = age_status.json()["data"]
		assert age_data["engine_id"] == "apache_age"
		assert age_data["requires_sync"] is True
		assert age_data["available"] is False
		assert age_data["unavailable_reason"]

		assert test_client.get("/api/v1/network/hubs", params={"project_id": p_active}, headers=admin_headers).status_code == 503
		assert test_client.get(
			"/api/v1/network/subgraph",
			params={"project_id": p_active, "seed_type": "USER_ID", "seed_value": "U-BLK"},
			headers=admin_headers,
		).status_code == 503
		assert test_client.post(
			"/api/v1/network/expand",
			json={"project_id": p_active, "entity_type": "DEVICE_ID", "entity_value": "DEV-SHARED", "existing_node_ids": []},
			headers=admin_headers,
		).status_code == 503
		assert test_client.post(
			"/api/v1/network/sync",
			json={"project_id": p_active, "mode": "incremental"},
			headers=admin_headers,
		).status_code == 503

		# Cross-project isolation on /engine-status & /sync -> 403/404 for viewer on another project
		p_other = test_client.post("/api/v1/projects", json={"project_name": "Engine Other"}, headers=admin_headers).json()["data"]["project_id"]
		assert test_client.get("/api/v1/network/engine-status", params={"project_id": p_other}, headers=viewer_headers).status_code in (403, 404)
		assert test_client.post(
			"/api/v1/network/sync",
			json={"project_id": p_other, "mode": "incremental"},
			headers=viewer_headers,
		).status_code in (403, 404)

		# Even when age_db_url has a password and fails to connect, response must NEVER leak credentials
		monkeypatch.setattr(server_settings, "age_db_url", "postgresql://usfds:top_secret_pw_99@127.0.0.1:1/usfds")
		bad_status = test_client.get("/api/v1/network/engine-status", params={"project_id": p_active}, headers=admin_headers)
		assert bad_status.status_code == 200
		assert "top_secret_pw_99" not in bad_status.text


def test_network_sync_queue_mode_uses_unique_colon_free_job_ids_and_skips_noop_incremental(client_queue_mode):
	"""ISS-066 / BLOCKER 2 + RISK 3: Queue-mode POST /sync generates unique colon-free job_ids across repeats and skips no-op incremental sync."""
	from usfds_core.services.investigation.graph_ports import (
		GraphEngineStatus,
		GraphSnapshotInfo,
		GraphSyncStats,
		IGraphEngineProvider,
	)
	from usfds_infra.job_queue import JOB_GRAPH_SYNC, QUEUE_ANALYTICS
	from usfds_server import dependencies
	from usfds_server.providers.graph import get_active_graph_engine
	from usfds_worker.handlers import WorkerContext
	from usfds_worker.testing import InlineJobQueue

	class _FakeAgeQueueEngine(IGraphEngineProvider):
		@property
		def engine_id(self) -> str:
			return "apache_age"

		@property
		def display_name(self) -> str:
			return "PostgreSQL Apache AGE"

		@property
		def requires_sync(self) -> bool:
			return True

		def is_available(self):
			return True, None

		def health_check(self):
			return GraphEngineStatus(
				engine_id="apache_age",
				display_name="PostgreSQL Apache AGE",
				requires_sync=True,
				available=True,
				graph_name="usfds_graph",
			)

		def ensure_schema(self):
			return None

		def sync_batch(self, batch):
			return GraphSyncStats(nodes_synced=batch.total_nodes, edges_synced=batch.total_edges)

		def purge_project(self, project_id):
			return None

		def prepare_query(self, ctx):
			return GraphSnapshotInfo(available=True, total_nodes=1, total_edges=1)

		def query_hub_candidates(self, ctx, limit):
			return []

		def query_node(self, ctx, entity_type, entity_value):
			return None

		def query_1hop_from_user(self, ctx, user_id, allowed_types):
			return [], []

		def query_1hop_from_secondary(self, ctx, entity_type, entity_value):
			return [], []

		def query_secondary_users_risk(self, ctx, entity_type, entity_value):
			return []

	fake_engine = _FakeAgeQueueEngine()
	project_id = uuid4()
	with dependencies._session_factory() as session:
		actor_id = SqlUserRepository(session).get_by_username("admin").user_id
		_seed_network_project(session, get_storage(), actor_id, project_id, name="Queue JobId Proj")
		session.commit()

	queue_holder: dict[str, InlineJobQueue] = {}
	queue = InlineJobQueue(
		lambda: WorkerContext(
			session_factory=dependencies._session_factory,
			storage=dependencies.get_storage(),
			job_queue=queue_holder.get("q"),
			graph_engine="apache_age",
			graph_engine_override=fake_engine,
		)
	)
	queue_holder["q"] = queue
	dependencies._job_queue = queue

	app.dependency_overrides[get_active_graph_engine] = lambda: fake_engine
	try:
		# 1. Incremental sync queues 1 job with colon-free job_id
		r1 = client_queue_mode.post("/api/v1/network/sync", json={"project_id": str(project_id), "mode": "incremental"})
		assert r1.status_code == 200, r1.text
		assert r1.json()["data"]["queued"] is True
		assert len(queue.jobs) == 1

		# 2. Repeat incremental sync when already SYNCED -> returns early (queued=False), no no-op job enqueued (RISK 3)
		r2 = client_queue_mode.post("/api/v1/network/sync", json={"project_id": str(project_id), "mode": "incremental"})
		assert r2.status_code == 200, r2.text
		assert r2.json()["data"]["queued"] is False
		assert len(queue.jobs) == 1

		# 3. Two consecutive full_rebuild dispatches produce unique, colon-free BullMQ job_ids (BLOCKER 2)
		r3 = client_queue_mode.post("/api/v1/network/sync", json={"project_id": str(project_id), "mode": "full_rebuild"})
		r4 = client_queue_mode.post("/api/v1/network/sync", json={"project_id": str(project_id), "mode": "full_rebuild"})
		assert r3.status_code == 200 and r3.json()["data"]["queued"] is True
		assert r4.status_code == 200 and r4.json()["data"]["queued"] is True
		assert len(queue.jobs) == 3

		job_ids = [j["job_id"] for j in queue.jobs]
		assert all(j["queue"] == QUEUE_ANALYTICS and j["name"] == JOB_GRAPH_SYNC for j in queue.jobs)
		assert all(isinstance(jid, str) and jid and ":" not in jid for jid in job_ids)
		assert len(set(job_ids)) == 3
	finally:
		app.dependency_overrides.pop(get_active_graph_engine, None)


def test_detection_completion_triggers_non_blocking_graph_sync_in_queue_mode(client_queue_mode, server_settings, monkeypatch):
	"""ISS-066 / INV-008: Completing a DetectionJob in queue mode enqueues JOB_GRAPH_SYNC on QUEUE_ANALYTICS; sync errors never fail DetectionJob."""
	from usfds_core.services.investigation.graph_ports import (
		GraphEngineStatus,
		GraphSnapshotInfo,
		GraphSyncStats,
		IGraphEngineProvider,
	)
	from usfds_infra.database import SqlGraphSyncRepository
	from usfds_infra.job_queue import JOB_GRAPH_SYNC, QUEUE_ANALYTICS
	from usfds_server import dependencies
	from usfds_worker.handlers import WorkerContext, handle_batch_inference
	from usfds_worker.testing import InlineJobQueue

	class _FakeExternalEngine(IGraphEngineProvider):
		def __init__(self, should_fail: bool = False):
			self.should_fail = should_fail
			self.batches = []

		@property
		def engine_id(self) -> str:
			return "apache_age"

		@property
		def display_name(self) -> str:
			return "PostgreSQL Apache AGE"

		@property
		def requires_sync(self) -> bool:
			return True

		def is_available(self):
			return True, None

		def health_check(self):
			return GraphEngineStatus(
				engine_id="apache_age",
				display_name="PostgreSQL Apache AGE",
				requires_sync=True,
				available=True,
				graph_name="usfds_graph",
			)

		def ensure_schema(self):
			return None

		def sync_batch(self, batch):
			if self.should_fail:
				raise ConnectionError("Simulated AGE network outage")
			self.batches.append(batch)
			return GraphSyncStats(nodes_synced=batch.total_nodes, edges_synced=batch.total_edges)

		def purge_project(self, project_id):
			return None

		def prepare_query(self, ctx):
			return GraphSnapshotInfo(available=True, total_nodes=1, total_edges=1)

		def query_hub_candidates(self, ctx, limit):
			return []

		def query_node(self, ctx, entity_type, entity_value):
			return None

		def query_1hop_from_user(self, ctx, user_id, allowed_types):
			return [], []

		def query_1hop_from_secondary(self, ctx, entity_type, entity_value):
			return [], []

		def query_secondary_users_risk(self, ctx, entity_type, entity_value):
			return []

	# Test both (a) successful sync -> SYNCED, and (b) engine failure -> FAILED while DetectionJob stays COMPLETED
	for should_fail, expected_sync_status in ((False, "SYNCED"), (True, "FAILED")):
		fake_engine = _FakeExternalEngine(should_fail=should_fail)
		queue_ref: dict[str, InlineJobQueue] = {}

		def _make_ctx() -> WorkerContext:
			return WorkerContext(
				session_factory=dependencies._session_factory,
				storage=dependencies.get_storage(),
				job_queue=queue_ref["q"],
				graph_engine="apache_age",
				graph_sync_auto=True,
				graph_engine_override=fake_engine,
			)

		inline_q = InlineJobQueue(_make_ctx)
		queue_ref["q"] = inline_q

		project_id = uuid4()
		job_id = uuid4()
		with dependencies._session_factory() as session:
			actor_id = SqlUserRepository(session).get_by_username("admin").user_id
			SqliteProjectRepository(session).save(
				Project(project_id=project_id, user_id=actor_id, project_name=f"Queue Sync {expected_sync_status}")
			)
			input_df = pd.DataFrame([
				{
					"event_id": "EV-Q1",
					"user_id": "U-Q1",
					"timestamp": "2026-11-20T10:00:00Z",
					"amount": 400.0,
					"device_id": "DEV-Q1",
				}
			])
			input_path = get_storage().save_bytes(
				f"datasets/{project_id}/input_{job_id}.parquet",
				input_df.to_parquet(index=False),
			)
			SqliteDetectionJobRepository(session).save(
				DetectionJob(
					job_id=job_id,
					project_id=project_id,
					user_id=actor_id,
					job_name="Queue Graph Sync Test",
					input_path=input_path,
					score_threshold=0.5,
					use_rules=True,
					status=DetectionJobStatus.PENDING,
				)
			)
			session.commit()

		payload = {
			"job_id": str(job_id),
			"project_id": str(project_id),
			"input_path": input_path,
			"output_storage_path": f"datasets/{project_id}/inferences/{job_id}/predictions.parquet",
			"decision_threshold": 0.5,
			"use_rules": True,
			"active_rules": [],
			"column_mapping": {},
		}
		handle_batch_inference(_make_ctx(), payload)

		# JOB_GRAPH_SYNC must be enqueued on QUEUE_ANALYTICS with a colon-free job_id
		graph_jobs = [j for j in inline_q.jobs if j["name"] == JOB_GRAPH_SYNC]
		assert len(graph_jobs) == 1
		assert graph_jobs[0]["queue"] == QUEUE_ANALYTICS
		assert graph_jobs[0]["job_id"] and ":" not in graph_jobs[0]["job_id"]

		with dependencies._session_factory() as session:
			det_job = SqliteDetectionJobRepository(session).get_by_id(job_id)
			assert det_job is not None
			assert det_job.status == DetectionJobStatus.COMPLETED

			sync_rec = SqlGraphSyncRepository(session).get_by_key(project_id, "apache_age", job_id)
			assert sync_rec is not None
			assert sync_rec.status.value == expected_sync_status
			if should_fail:
				assert "Simulated AGE network outage" in (sync_rec.error_message or "")
			else:
				assert sync_rec.nodes_synced >= 2
				assert sync_rec.edges_synced >= 1


def test_network_graph_router_releases_oltp_session_before_graph_query(client, server_session_factory):
	"""ISS-089 / INV-008: network_graph_router closes/releases the OLTP DB transaction before entering graph_service."""
	from usfds_server.dependencies import get_db
	from usfds_server.providers.graph import get_network_graph_service

	project_id = uuid4()
	with server_session_factory() as session:
		actor_id = SqlUserRepository(session).get_by_username("admin").user_id
		_seed_network_project(session, get_storage(), actor_id, project_id, name="SessionReleaseProj")
		session.commit()

	observed_sessions: list = []
	observed_in_tx: list[tuple[str, bool]] = []

	def _spy_get_db():
		session = server_session_factory()
		observed_sessions.append(session)
		try:
			yield session
			if session.is_active:
				session.commit()
		except Exception:
			if session.is_active:
				session.rollback()
			raise
		finally:
			session.close()

	class _SpyEngine:
		requires_sync = True

	class _SpyGraphService:
		engine = _SpyEngine()

		def list_hubs(self, *args, **kwargs):
			observed_in_tx.append(("hubs", observed_sessions[-1].in_transaction()))
			return {"available": True, "hubs": [], "total_nodes": 0, "total_edges": 0, "days": kwargs.get("days", 90)}

		def get_subgraph(self, *args, **kwargs):
			observed_in_tx.append(("subgraph", observed_sessions[-1].in_transaction()))
			return {
				"available": True,
				"seed_node_id": "USER_ID:U-BLK",
				"hops": kwargs.get("hops", 2),
				"days": kwargs.get("days", 90),
				"nodes": [],
				"edges": [],
				"patterns": [],
			}

	app.dependency_overrides[get_db] = _spy_get_db
	app.dependency_overrides[get_network_graph_service] = lambda: _SpyGraphService()
	try:
		r_hubs = client.get("/api/v1/network/hubs", params={"project_id": str(project_id), "days": 90})
		assert r_hubs.status_code == 200, r_hubs.text
		r_sub = client.get(
			"/api/v1/network/subgraph",
			params={"project_id": str(project_id), "seed_type": "USER_ID", "seed_value": "U-BLK", "days": 3650},
		)
		assert r_sub.status_code == 200, r_sub.text
	finally:
		app.dependency_overrides.pop(get_db, None)
		app.dependency_overrides.pop(get_network_graph_service, None)

	assert observed_in_tx == [("hubs", False), ("subgraph", False)], (
		f"Expected OLTP transaction to be released before graph_service calls, got {observed_in_tx}"
	)


