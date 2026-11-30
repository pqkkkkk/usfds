"""M2 acceptance & regression tests for ApacheAgeGraphEngine (ISS-066 / INV-002 / INV-004)."""
import json
from typing import Any
from uuid import uuid4

import pytest

from usfds_core.services.investigation.graph_ports import (
	GraphEdgeRecord,
	GraphQueryContext,
	GraphSecondaryRecord,
	GraphSyncBatch,
	GraphUserDayRecord,
	GraphUserRecord,
)
from usfds_infra.graph.apache_age_engine import ApacheAgeGraphEngine


class _FakeCursor:
	def __init__(self, conn: "_FakeConnection"):
		self._conn = conn
		self._rows: list[tuple[Any, ...]] = []

	def __enter__(self):
		return self

	def __exit__(self, exc_type, exc, tb):
		return False

	def execute(self, sql: str, params: Any = None):
		self._conn.executed.append((sql, params))
		self._rows = self._conn.responder(sql, params)
		return self

	def fetchall(self):
		return list(self._rows)

	def fetchone(self):
		return self._rows[0] if self._rows else None


class _FakeConnection:
	def __init__(self, responder):
		self.responder = responder
		self.executed: list[tuple[str, Any]] = []
		self.committed = False
		self.rolled_back = False
		self.closed = False

	def cursor(self):
		return _FakeCursor(self)

	def commit(self):
		self.committed = True

	def rollback(self):
		self.rolled_back = True

	def close(self):
		self.closed = True


def test_apache_age_engine_cypher_scoping_day_bucket_and_unavailable_on_sqlite():
	"""ISS-066 / INV-002: AGE rejects non-Postgres URLs, validates graph_name, uses bare %s Param (no ::agtype), isolates project_id, filters day_bucket, and batches UNWIND MERGE."""
	# 1. Unavailable on SQLite or missing DB URL
	sqlite_engine = ApacheAgeGraphEngine(db_url=None, graph_name="usfds_graph")
	ok, reason = sqlite_engine.is_available()
	assert ok is False
	assert reason is not None and "PostgreSQL" in reason

	sqlite_url_engine = ApacheAgeGraphEngine(db_url="sqlite:///local.db", graph_name="usfds_graph")
	ok2, _ = sqlite_url_engine.is_available()
	assert ok2 is False

	# 2. Invalid graph_name is rejected against injection
	with pytest.raises(ValueError, match="Invalid Apache AGE graph_name"):
		ApacheAgeGraphEngine(db_url="postgresql://u:secret@localhost/db", graph_name="bad; DROP TABLE users;--")

	# 3. Fake psycopg connection capturing every statement & bare %s param
	created_conns: list[_FakeConnection] = []

	def _responder(sql: str, params: Any) -> list[tuple[Any, ...]]:
		if "pg_extension" in sql:
			return [(1,)]
		if "ag_catalog.ag_graph" in sql:
			return [(1,)]
		if "max(r.day_bucket)" in sql:
			return [('"2026-11-30"',)]
		if "WITH DISTINCT u, e" in sql:
			return [("3", "2")]
		if "WHERE distinct_users >= 2 OR flagged_tx_count > 0" in sql:
			if "Device" in sql:
				return [('"DEV-1"', "4", "2", "3", "0.91")]
			return []
		if "MATCH (u2:User" in sql and "USED_DEVICE" in sql:
			return [('"DEV-1"', "4", "2", "3", "0.91", "2", "1", "300.5", "0.91", '"2026-11-20T00:00:00+00:00"', '"2026-11-25T00:00:00+00:00"')]
		if "MATCH (ud:UserDay" in sql and "r_tx" in sql:
			return [('"U-1"', "5", "2", "900.0", "0.91", "2", "1", "300.5", "0.91", '"2026-11-20T00:00:00+00:00"', '"2026-11-25T00:00:00+00:00"')]
		return [("1",)]

	def _factory(conninfo: str):
		assert conninfo.startswith("postgresql://")
		conn = _FakeConnection(_responder)
		created_conns.append(conn)
		return conn

	engine = ApacheAgeGraphEngine(
		db_url="postgresql+psycopg://usfds:supersecret@localhost:5432/usfds",
		graph_name="usfds_graph",
		batch_size=2,
		connection_factory=_factory,
	)

	# Available check passes and never leaks DB URL or password in health_check
	ok_pg, reason_pg = engine.is_available()
	assert ok_pg is True
	assert reason_pg is None
	health = engine.health_check()
	assert health.available is True
	assert health.engine_id == "apache_age"
	assert health.requires_sync is True
	assert "supersecret" not in str(health)

	# Ensure dedicated connection executes LOAD 'age' and SET search_path
	project_id = uuid4()
	batch = GraphSyncBatch(
		project_id=project_id,
		users=[
			GraphUserRecord(id="U-1", tx_count=2, flagged_tx_count=1, total_amount=200.0, max_model_score=0.9),
			GraphUserRecord(id="U-2", tx_count=1, flagged_tx_count=0, total_amount=50.0, max_model_score=0.2),
			GraphUserRecord(id="U-3", tx_count=1, flagged_tx_count=0, total_amount=75.0, max_model_score=0.1),
		],
		user_days=[
			GraphUserDayRecord(user_id="U-1", day_bucket="2026-11-25", tx_count=2, flagged_tx_count=1, total_amount=200.0, max_model_score=0.9),
		],
		secondary_nodes={
			"DEVICE_ID": [
				GraphSecondaryRecord(entity_type="DEVICE_ID", id="DEV-1", tx_count=4, flagged_tx_count=2, distinct_users=3, max_model_score=0.91)
			]
		},
		edges=[
			GraphEdgeRecord(
				user_id="U-1",
				entity_type="DEVICE_ID",
				entity_value="DEV-1",
				rel_type="USED_DEVICE",
				tx_count=2,
				flagged_tx_count=1,
				total_amount=200.0,
				max_model_score=0.9,
				first_tx_at="2026-11-20T00:00:00+00:00",
				last_tx_at="2026-11-25T00:00:00+00:00",
				day_bucket="2026-11-25",
			)
		],
	)

	stats = engine.sync_batch(batch)
	assert stats.nodes_synced == 4
	assert stats.edges_synced == 1

	sync_conn = created_conns[-1]
	assert sync_conn.committed is True
	assert sync_conn.closed is True
	sql_list = [sql for sql, _ in sync_conn.executed]
	assert any("LOAD 'age'" in s for s in sql_list)
	assert any('SET search_path = ag_catalog, "$user", public' in s for s in sql_list)

	# BLOCKER 1: AGE 1.7.0 requires bare %s (NOT %s::agtype) for the 3rd argument of cypher()
	cypher_calls = [(sql, p) for sql, p in sync_conn.executed if "cypher(" in sql]
	assert cypher_calls
	for sql, _p in cypher_calls:
		assert ", %s)" in sql
		assert "::agtype" not in sql

	# 3 users with batch_size=2 -> 2 UNWIND User batches + 1 UNWIND UserDay batch
	user_cyphers = [(sql, p) for sql, p in sync_conn.executed if "MERGE (u:User" in sql]
	assert len(user_cyphers) == 2
	for sql, p in user_cyphers:
		assert ", %s)" in sql
		assert "::agtype" not in sql
		payload = json.loads(p[0])
		assert payload["project_id"] == str(project_id)

	user_day_cyphers = [(sql, p) for sql, p in sync_conn.executed if "MERGE (ud:UserDay" in sql]
	assert len(user_day_cyphers) == 1
	assert json.loads(user_day_cyphers[0][1][0])["project_id"] == str(project_id)

	# Query hubs with days=30 -> cutoff_day = 2026-10-31 and project_id scoped
	ctx = GraphQueryContext(project_id=project_id, jobs=(), days=30)
	hubs = engine.query_hub_candidates(ctx, limit=20)
	assert len(hubs) == 1
	assert hubs[0].id == "DEV-1"
	assert hubs[0].distinct_users == 3
	assert hubs[0].max_model_score == pytest.approx(0.91)

	hub_conn = created_conns[-1]
	hub_cyphers = [(sql, p) for sql, p in hub_conn.executed if "WHERE distinct_users >= 2 OR flagged_tx_count > 0" in sql]
	assert hub_cyphers
	for sql, p in hub_cyphers:
		assert ", %s)" in sql
		assert "::agtype" not in sql
		assert "day_bucket >= $cutoff_day" in sql
		payload = json.loads(p[0])
		assert payload["project_id"] == str(project_id)
		assert payload["cutoff_day"] == "2026-10-31"

	# 1-hop queries parse agtype scalars accurately
	sec_nodes, sec_edges = engine.query_1hop_from_user(ctx, "U-1", ["DEVICE_ID"])
	assert len(sec_nodes) == 1 and sec_nodes[0].id == "DEV-1"
	assert len(sec_edges) == 1 and sec_edges[0].total_amount == pytest.approx(300.5)

	u_nodes, u_edges = engine.query_1hop_from_secondary(ctx, "DEVICE_ID", "DEV-1")
	assert len(u_nodes) == 1 and u_nodes[0].id == "U-1"
	assert len(u_edges) == 1 and u_edges[0].tx_count == 2

	# Purge project scopes DETACH DELETE strictly by project_id (removes User, UserDay, secondary vertices & edges)
	engine.purge_project(project_id)
	purge_conn = created_conns[-1]
	purge_calls = [(sql, p) for sql, p in purge_conn.executed if "DETACH DELETE" in sql]
	assert len(purge_calls) == 1
	assert "::agtype" not in purge_calls[0][0]
	assert json.loads(purge_calls[0][1][0]) == {"project_id": str(project_id)}


def test_apache_age_windowed_queries_exclude_pre_window_transactions_and_handle_missing_graph():
	"""ISS-066 / BLOCKER 3 + RISK 1 & 2: Windowed queries filter UserDay & incoming edges by cutoff_day, prepare_query handles missing graph & distinct logical edges, and DSN secrets are redacted on error."""
	project_id = uuid4()

	# Stateful mini-store simulating AGE rows across 2 days:
	# - 2026-08-01 (stale, outside days=30): U-1 had 1 flagged tx on DEV-1, U-OLD also used DEV-1
	# - 2026-11-25 (in-window): U-1 had 1 clean tx on DEV-1 (amount=120, score=0.15)
	# - 2026-11-24 (in-window): U-1 had 1 clean tx on DEV-1 (amount=80, score=0.10) -> 2 daily buckets for same logical edge (U-1, DEV-1)
	graph_exists = False
	user_days = [
		{"project_id": str(project_id), "user_id": "U-1", "day_bucket": "2026-08-01", "tx_count": 1, "flagged_tx_count": 1, "total_amount": 900.0, "max_model_score": 0.99},
		{"project_id": str(project_id), "user_id": "U-1", "day_bucket": "2026-11-24", "tx_count": 1, "flagged_tx_count": 0, "total_amount": 80.0, "max_model_score": 0.10},
		{"project_id": str(project_id), "user_id": "U-1", "day_bucket": "2026-11-25", "tx_count": 1, "flagged_tx_count": 0, "total_amount": 120.0, "max_model_score": 0.15},
		{"project_id": str(project_id), "user_id": "U-OLD", "day_bucket": "2026-08-01", "tx_count": 1, "flagged_tx_count": 1, "total_amount": 500.0, "max_model_score": 0.95},
	]
	edges = [
		{"project_id": str(project_id), "user_id": "U-1", "entity_value": "DEV-1", "day_bucket": "2026-08-01", "tx_count": 1, "flagged_tx_count": 1, "total_amount": 900.0, "max_model_score": 0.99, "first_tx_at": "2026-08-01T00:00:00Z", "last_tx_at": "2026-08-01T00:00:00Z"},
		{"project_id": str(project_id), "user_id": "U-OLD", "entity_value": "DEV-1", "day_bucket": "2026-08-01", "tx_count": 1, "flagged_tx_count": 1, "total_amount": 500.0, "max_model_score": 0.95, "first_tx_at": "2026-08-01T00:00:00Z", "last_tx_at": "2026-08-01T00:00:00Z"},
		{"project_id": str(project_id), "user_id": "U-1", "entity_value": "DEV-1", "day_bucket": "2026-11-24", "tx_count": 1, "flagged_tx_count": 0, "total_amount": 80.0, "max_model_score": 0.10, "first_tx_at": "2026-11-24T00:00:00Z", "last_tx_at": "2026-11-24T00:00:00Z"},
		{"project_id": str(project_id), "user_id": "U-1", "entity_value": "DEV-1", "day_bucket": "2026-11-25", "tx_count": 1, "flagged_tx_count": 0, "total_amount": 120.0, "max_model_score": 0.15, "first_tx_at": "2026-11-25T00:00:00Z", "last_tx_at": "2026-11-25T00:00:00Z"},
	]

	def _in_window(day_bucket: str, cutoff: str) -> bool:
		return cutoff == "" or day_bucket == "" or day_bucket >= cutoff

	def _responder(sql: str, params: Any) -> list[tuple[Any, ...]]:
		if "ag_catalog.ag_graph" in sql:
			return [(1,)] if graph_exists else []
		if "cypher(" not in sql:
			return [(1,)]
		assert ", %s)" in sql and "::agtype" not in sql
		p = json.loads(params[0])
		pid = p["project_id"]
		cutoff = p.get("cutoff_day", "")

		if "max(r.day_bucket)" in sql:
			days_all = [e["day_bucket"] for e in edges if e["project_id"] == pid and e["day_bucket"]]
			return [(json.dumps(max(days_all)),)] if days_all else [(None,)]

		if "WITH DISTINCT u, e" in sql:
			matched = [e for e in edges if e["project_id"] == pid and _in_window(e["day_bucket"], cutoff)]
			distinct_pairs = {(e["user_id"], e["entity_value"]) for e in matched}
			distinct_nodes = {e["user_id"] for e in matched} | {e["entity_value"] for e in matched}
			return [(str(len(distinct_nodes)), str(len(distinct_pairs)))]

		# query_node("USER_ID") -> uses :UserDay filtered by cutoff_day
		if "MATCH (ud:UserDay {project_id: $project_id, user_id: $id})" in sql:
			uid = p["id"]
			uds = [ud for ud in user_days if ud["project_id"] == pid and ud["user_id"] == uid and _in_window(ud["day_bucket"], cutoff)]
			if not uds:
				return []
			return [(
				json.dumps(uid),
				str(sum(x["tx_count"] for x in uds)),
				str(sum(x["flagged_tx_count"] for x in uds)),
				str(sum(x["total_amount"] for x in uds)),
				str(max(x["max_model_score"] for x in uds)),
			)]

		# query_1hop_from_user -> uses r2 incoming edges filtered by cutoff_day
		if "MATCH (u2:User" in sql and "USED_DEVICE" in sql:
			uid = p["id"]
			u_edges = [e for e in edges if e["project_id"] == pid and e["user_id"] == uid and _in_window(e["day_bucket"], cutoff)]
			if not u_edges:
				return []
			all_dev_edges = [e for e in edges if e["project_id"] == pid and e["entity_value"] == "DEV-1" and _in_window(e["day_bucket"], cutoff)]
			return [(
				json.dumps("DEV-1"),
				str(sum(e["tx_count"] for e in all_dev_edges)),
				str(sum(e["flagged_tx_count"] for e in all_dev_edges)),
				str(len({e["user_id"] for e in all_dev_edges})),
				str(max(e["max_model_score"] for e in all_dev_edges)),
				str(sum(e["tx_count"] for e in u_edges)),
				str(sum(e["flagged_tx_count"] for e in u_edges)),
				str(sum(e["total_amount"] for e in u_edges)),
				str(max(e["max_model_score"] for e in u_edges)),
				json.dumps(min(e["first_tx_at"] for e in u_edges)),
				json.dumps(max(e["last_tx_at"] for e in u_edges)),
			)]

		# query_1hop_from_secondary -> joins :UserDay filtered by cutoff_day
		if "MATCH (ud:UserDay" in sql and "r_tx" in sql:
			dev = p["id"]
			dev_edges = [e for e in edges if e["project_id"] == pid and e["entity_value"] == dev and _in_window(e["day_bucket"], cutoff)]
			rows = []
			for uid in sorted({e["user_id"] for e in dev_edges}):
				ue = [e for e in dev_edges if e["user_id"] == uid]
				uds = [ud for ud in user_days if ud["project_id"] == pid and ud["user_id"] == uid and _in_window(ud["day_bucket"], cutoff)]
				rows.append((
					json.dumps(uid),
					str(sum(x["tx_count"] for x in uds)),
					str(sum(x["flagged_tx_count"] for x in uds)),
					str(sum(x["total_amount"] for x in uds)),
					str(max(x["max_model_score"] for x in uds)),
					str(sum(e["tx_count"] for e in ue)),
					str(sum(e["flagged_tx_count"] for e in ue)),
					str(sum(e["total_amount"] for e in ue)),
					str(max(e["max_model_score"] for e in ue)),
					json.dumps(min(e["first_tx_at"] for e in ue)),
					json.dumps(max(e["last_tx_at"] for e in ue)),
				))
			return rows

		# query_secondary_users_risk -> joins :UserDay filtered by cutoff_day
		if "MATCH (ud:UserDay" in sql and "RETURN u.id, sum(ud.flagged_tx_count), r_flg" in sql:
			dev = p["id"]
			dev_edges = [e for e in edges if e["project_id"] == pid and e["entity_value"] == dev and _in_window(e["day_bucket"], cutoff)]
			rows = []
			for uid in sorted({e["user_id"] for e in dev_edges}):
				ue = [e for e in dev_edges if e["user_id"] == uid]
				uds = [ud for ud in user_days if ud["project_id"] == pid and ud["user_id"] == uid and _in_window(ud["day_bucket"], cutoff)]
				rows.append((
					json.dumps(uid),
					str(sum(x["flagged_tx_count"] for x in uds)),
					str(sum(e["flagged_tx_count"] for e in ue)),
				))
			return rows

		return []

	engine = ApacheAgeGraphEngine(
		db_url="postgresql+psycopg://usfds:pw@localhost:5432/usfds",
		graph_name="usfds_graph",
		connection_factory=lambda _c: _FakeConnection(_responder),
	)
	ctx_30 = GraphQueryContext(project_id=project_id, jobs=(), days=30)

	# RISK 2: Missing ag_graph returns available=False cleanly (never raises 500)
	snap_missing = engine.prepare_query(ctx_30)
	assert snap_missing.available is False
	assert "chưa được khởi tạo" in (snap_missing.message or "")

	# Once graph exists, prepare_query counts 1 distinct logical edge (U-1 -> DEV-1), NOT 2 daily buckets
	graph_exists = True
	snap_live = engine.prepare_query(ctx_30)
	assert snap_live.available is True
	assert snap_live.total_nodes == 2
	assert snap_live.total_edges == 1

	# BLOCKER 3: Windowed query_node(USER_ID) excludes 2026-08-01 stale flagged tx!
	u_node = engine.query_node(ctx_30, "USER_ID", "U-1")
	assert u_node is not None
	assert u_node.tx_count == 2
	assert u_node.flagged_tx_count == 0
	assert u_node.total_amount == pytest.approx(200.0)
	assert u_node.max_model_score == pytest.approx(0.15)
	assert engine.query_node(ctx_30, "USER_ID", "U-OLD") is None

	# BLOCKER 3: Windowed query_1hop_from_user computes DEV-1 distinct_users=1, flagged=0 (excludes U-OLD from August!)
	sec_nodes, sec_edges = engine.query_1hop_from_user(ctx_30, "U-1", ["DEVICE_ID"])
	assert len(sec_nodes) == 1
	assert sec_nodes[0].distinct_users == 1
	assert sec_nodes[0].tx_count == 2
	assert sec_nodes[0].flagged_tx_count == 0
	assert len(sec_edges) == 1 and sec_edges[0].tx_count == 2

	# BLOCKER 3: Windowed query_1hop_from_secondary & query_secondary_users_risk exclude stale August flagged tx
	u_nodes, _ = engine.query_1hop_from_secondary(ctx_30, "DEVICE_ID", "DEV-1")
	assert len(u_nodes) == 1
	assert u_nodes[0].id == "U-1"
	assert u_nodes[0].flagged_tx_count == 0
	assert u_nodes[0].total_amount == pytest.approx(200.0)

	risks = engine.query_secondary_users_risk(ctx_30, "DEVICE_ID", "DEV-1")
	assert len(risks) == 1
	assert risks[0].user_id == "U-1"
	assert risks[0].user_flagged_tx_count == 0
	assert risks[0].edge_flagged_tx_count == 0

	# RISK 1: Connection errors during sync_batch redact DSN passwords before propagating (INV-004)
	def _failing_factory(conninfo: str):
		raise ConnectionError(f"failed to connect to {conninfo}")

	failing_engine = ApacheAgeGraphEngine(
		db_url="postgresql+psycopg://usfds:ultra_secret_42@localhost:5432/usfds",
		graph_name="usfds_graph",
		connection_factory=_failing_factory,
	)
	with pytest.raises(RuntimeError) as exc_info:
		failing_engine.sync_batch(GraphSyncBatch(project_id=project_id))
	assert "ultra_secret_42" not in str(exc_info.value)
	assert "***@" in str(exc_info.value)
