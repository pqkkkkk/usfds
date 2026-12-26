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
		if "FROM ag_catalog.ag_label" in sql:
			return [("User",), ("UserDay",), ("Device",), ("USED_DEVICE",)]
		if "ag_catalog.ag_graph" in sql:
			return [(1,)]
		if 'INSERT INTO "usfds_graph"."User"' in sql:
			rows = json.loads(params[0])
			return [(r["id"], f"8444249301997{idx}") for idx, r in enumerate(rows)]
		if 'INSERT INTO "usfds_graph"."Device"' in sql:
			rows = json.loads(params[0])
			return [(r["id"], f"11258999068426{idx}") for idx, r in enumerate(rows)]
		if "AS edge_days" in sql:
			return [("2026-11-30",)]
		if "AS edge_probe" in sql:
			return [(1,)]
		if "SELECT (" in sql and 'COUNT(*) FROM "usfds_graph"."User"' in sql:
			return [(3, 2)]
		if "HAVING COUNT(DISTINCT r.start_id) >= 2" in sql:
			if "Device" in sql:
				return [('"DEV-1"', "4", "2", "3", "0.91")]
			return []
		if "WITH user_edges AS" in sql and "USED_DEVICE" in sql:
			return [('"DEV-1"', "4", "2", "3", "0.91", "2", "1", "300.5", "0.91", '"2026-11-20T00:00:00+00:00"', '"2026-11-25T00:00:00+00:00"')]
		if "WITH edge_users AS" in sql and "r_amt" in sql:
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
	assert any('ANALYZE "usfds_graph"."User"' in s for s in sql_list)

	# Bulk SQL upsert calls for vertices and edges + final ANALYZE per touched label, and Cypher reads with bare %s
	cypher_calls = [(sql, p) for sql, p in sync_conn.executed if "cypher(" in sql]
	assert cypher_calls == []

	# 3 users with batch_size=2 -> 2 INSERT INTO "usfds_graph"."User" calls with ON CONFLICT + project_id in JSON
	user_inserts = [(sql, p) for sql, p in sync_conn.executed if 'INSERT INTO "usfds_graph"."User"' in sql]
	assert len(user_inserts) == 2
	for sql, p in user_inserts:
		assert "ON CONFLICT" in sql
		assert "ag_catalog.age_unnest(%s::ag_catalog.agtype)" in sql
		rows = json.loads(p[0])
		assert all(r["project_id"] == str(project_id) for r in rows)

	user_day_inserts = [(sql, p) for sql, p in sync_conn.executed if 'INSERT INTO "usfds_graph"."UserDay"' in sql]
	assert len(user_day_inserts) == 1
	assert json.loads(user_day_inserts[0][1][0])[0]["project_id"] == str(project_id)

	device_inserts = [(sql, p) for sql, p in sync_conn.executed if 'INSERT INTO "usfds_graph"."Device"' in sql]
	assert len(device_inserts) == 1
	assert json.loads(device_inserts[0][1][0])[0]["project_id"] == str(project_id)

	edge_inserts = [(sql, p) for sql, p in sync_conn.executed if 'INSERT INTO "usfds_graph"."USED_DEVICE"' in sql]
	assert len(edge_inserts) == 1
	assert "unnest(%s::ag_catalog.graphid[]" in edge_inserts[0][0]
	assert edge_inserts[0][1][0] == ["84442493019970"]
	assert edge_inserts[0][1][1] == ["112589990684260"]
	assert json.loads(edge_inserts[0][1][2])[0]["project_id"] == str(project_id)

	# Query hubs with days=30 -> cutoff_day = 2026-10-31 and project_id scoped
	ctx = GraphQueryContext(project_id=project_id, jobs=(), days=30)
	hubs = engine.query_hub_candidates(ctx, limit=20)
	assert len(hubs) == 1
	assert hubs[0].id == "DEV-1"
	assert hubs[0].distinct_users == 3
	assert hubs[0].max_model_score == pytest.approx(0.91)

	hub_conn = created_conns[-1]
	hub_sqls = [(sql, p) for sql, p in hub_conn.executed if "HAVING COUNT(DISTINCT r.start_id) >= 2" in sql]
	assert hub_sqls
	for sql, p in hub_sqls:
		assert "cypher(" not in sql
		assert "day_bucket" in sql
		assert "LIMIT %s" in sql
		assert p[0] == str(project_id)
		assert p[1] == str(project_id)
		assert p[2] == "2026-10-31"
		assert p[4] == 60

	# 1-hop queries parse agtype scalars accurately
	sec_nodes, sec_edges = engine.query_1hop_from_user(ctx, "U-1", ["DEVICE_ID"])
	assert len(sec_nodes) == 1 and sec_nodes[0].id == "DEV-1"
	assert len(sec_edges) == 1 and sec_edges[0].total_amount == pytest.approx(300.5)

	u_nodes, u_edges = engine.query_1hop_from_secondary(ctx, "DEVICE_ID", "DEV-1")
	assert len(u_nodes) == 1 and u_nodes[0].id == "U-1"
	assert len(u_edges) == 1 and u_edges[0].tx_count == 2

	# Purge project deletes edges before vertices, strictly scoped by project_id
	engine.purge_project(project_id)
	purge_conn = created_conns[-1]
	purge_calls = [(sql, p) for sql, p in purge_conn.executed if "DELETE FROM " in sql]
	assert [sql.split('DELETE FROM ')[1].split(' WHERE')[0] for sql, _p in purge_calls] == [
		'"usfds_graph"."USED_DEVICE"',
		'"usfds_graph"."User"',
		'"usfds_graph"."UserDay"',
		'"usfds_graph"."Device"',
	]
	assert all(p == (str(project_id),) for _sql, p in purge_calls)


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
		if "AS edge_days" in sql:
			days_all = [e["day_bucket"] for e in edges if e["project_id"] == params[0] and e["day_bucket"]]
			return [(max(days_all),)] if days_all else [(None,)]
		if "AS edge_probe" in sql:
			pid, cutoff = params[0], params[1]
			matched = [e for e in edges if e["project_id"] == pid and _in_window(e["day_bucket"], cutoff)]
			return [(1 if matched else 0,)]
		if "SELECT (" in sql and 'COUNT(*) FROM "usfds_graph"."User"' in sql:
			pid = params[0]
			cutoff = params[6]
			matched = [e for e in edges if e["project_id"] == pid and _in_window(e["day_bucket"], cutoff)]
			distinct_pairs = {(e["user_id"], e["entity_value"]) for e in matched}
			distinct_nodes = {e["user_id"] for e in matched} | {e["entity_value"] for e in matched}
			return [(len(distinct_nodes), len(distinct_pairs))]
		if "WITH user_edges AS" in sql and "USED_DEVICE" in sql:
			pid, cutoff, uid = params[0], params[1], params[5]
			u_edges = [e for e in edges if e["project_id"] == pid and e["user_id"] == uid and _in_window(e["day_bucket"], cutoff)]
			if not u_edges:
				return []
			all_dev_edges = [e for e in edges if e["project_id"] == pid and e["entity_value"] == "DEV-1" and _in_window(e["day_bucket"], cutoff)]
			return [(
				"DEV-1",
				sum(e["tx_count"] for e in all_dev_edges),
				sum(e["flagged_tx_count"] for e in all_dev_edges),
				len({e["user_id"] for e in all_dev_edges}),
				max(e["max_model_score"] for e in all_dev_edges),
				sum(e["tx_count"] for e in u_edges),
				sum(e["flagged_tx_count"] for e in u_edges),
				sum(e["total_amount"] for e in u_edges),
				max(e["max_model_score"] for e in u_edges),
				min(e["first_tx_at"] for e in u_edges),
				max(e["last_tx_at"] for e in u_edges),
			)]
		if "WITH edge_users AS" in sql and "r_amt" in sql:
			pid, cutoff, dev = params[0], params[1], params[4]
			dev_edges = [e for e in edges if e["project_id"] == pid and e["entity_value"] == dev and _in_window(e["day_bucket"], cutoff)]
			rows = []
			for uid in sorted({e["user_id"] for e in dev_edges}):
				ue = [e for e in dev_edges if e["user_id"] == uid]
				uds = [ud for ud in user_days if ud["project_id"] == pid and ud["user_id"] == uid and _in_window(ud["day_bucket"], cutoff)]
				rows.append((
					uid,
					sum(x["tx_count"] for x in uds),
					sum(x["flagged_tx_count"] for x in uds),
					sum(x["total_amount"] for x in uds),
					max(x["max_model_score"] for x in uds),
					sum(e["tx_count"] for e in ue),
					sum(e["flagged_tx_count"] for e in ue),
					sum(e["total_amount"] for e in ue),
					max(e["max_model_score"] for e in ue),
					min(e["first_tx_at"] for e in ue),
					max(e["last_tx_at"] for e in ue),
				))
			return rows
		if "WITH edge_users AS" in sql and "AS u_flg" in sql:
			pid, cutoff, dev = params[0], params[1], params[4]
			dev_edges = [e for e in edges if e["project_id"] == pid and e["entity_value"] == dev and _in_window(e["day_bucket"], cutoff)]
			rows = []
			for uid in sorted({e["user_id"] for e in dev_edges}):
				ue = [e for e in dev_edges if e["user_id"] == uid]
				uds = [ud for ud in user_days if ud["project_id"] == pid and ud["user_id"] == uid and _in_window(ud["day_bucket"], cutoff)]
				rows.append((
					uid,
					sum(x["flagged_tx_count"] for x in uds),
					sum(e["flagged_tx_count"] for e in ue),
				))
			return rows
		if "ag_catalog.ag_graph" in sql:
			return [(1,)] if graph_exists else []
		if 'FROM "usfds_graph"."UserDay" ud' in sql:
			pid, uid, cutoff = params[0], params[1], params[2]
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
		if "cypher(" not in sql:
			return [(1,)]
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


def test_apache_age_ensure_schema_creates_labels_and_gin_property_indexes():
	"""ensure_schema creates missing vertex/edge labels and GIN (properties) indexes to prevent O(N^2) MERGE scans."""
	schema_conns: list[_FakeConnection] = []

	def _schema_responder(sql: str, params: tuple):
		if "FROM ag_catalog.ag_graph" in sql:
			return []
		if "FROM ag_catalog.ag_label" in sql:
			return [("User",)]
		return []

	def _schema_factory(_conninfo: str):
		c = _FakeConnection(_schema_responder)
		schema_conns.append(c)
		return c

	engine = ApacheAgeGraphEngine(
		db_url="postgresql+psycopg://usfds:pw@localhost:5432/usfds",
		graph_name="usfds_graph",
		connection_factory=_schema_factory,
	)
	engine.ensure_schema()

	assert len(schema_conns) == 1
	executed = schema_conns[0].executed
	sqls = [sql for sql, _ in executed]
	assert any("SELECT create_graph(%s)" in s for s in sqls)
	vlabel_calls = [p[1] for s, p in executed if "SELECT create_vlabel(%s, %s)" in s]
	elabel_calls = [p[1] for s, p in executed if "SELECT create_elabel(%s, %s)" in s]
	assert "User" not in vlabel_calls  # already existed
	assert set(vlabel_calls) == {"UserDay", "Device", "IpAddress", "Card", "Merchant"}
	assert set(elabel_calls) == {"USED_DEVICE", "USED_IP", "USED_CARD", "TRANSACTED_AT"}
	unique_indexes = [s for s in sqls if "CREATE UNIQUE INDEX IF NOT EXISTS" in s]
	assert len(unique_indexes) == 10
	assert any('"uq_user_pid_id"' in s for s in unique_indexes)
	assert any('"uq_userday_pid_uid_day"' in s for s in unique_indexes)
	assert any('"uq_used_device_start_end_day"' in s for s in unique_indexes)
	pid_indexes = [s for s in sqls if 'CREATE INDEX IF NOT EXISTS "idx_' in s and '_pid"' in s]
	assert len(pid_indexes) == 4
	pid_day_indexes = [
		s for s in sqls
		if 'CREATE INDEX IF NOT EXISTS "idx_' in s
		and '_pid_day"' in s
		and '_end_pid_day"' not in s
		and '_start_pid_day"' not in s
	]
	assert len(pid_day_indexes) == 4
	end_pid_day_indexes = [s for s in sqls if 'CREATE INDEX IF NOT EXISTS "idx_' in s and '_end_pid_day"' in s]
	start_pid_day_indexes = [s for s in sqls if 'CREATE INDEX IF NOT EXISTS "idx_' in s and '_start_pid_day"' in s]
	assert len(end_pid_day_indexes) == 4
	assert len(start_pid_day_indexes) == 4
	gin_indexes = [s for s in sqls if "USING gin (properties) WITH (fastupdate = on, gin_pending_list_limit = 512)" in s]
	assert len(gin_indexes) == 10
	assert any('ON "usfds_graph"."User" USING gin (properties) WITH (fastupdate = on, gin_pending_list_limit = 512)' in s for s in gin_indexes)
	assert any('ON "usfds_graph"."USED_DEVICE" USING gin (properties) WITH (fastupdate = on, gin_pending_list_limit = 512)' in s for s in gin_indexes)


def test_apache_age_sync_batch_dedups_and_resolves_missing_vertex_graphids():
	"""sync_batch deduplicates keys before ON CONFLICT and resolves existing vertex graphids when edge batch omits vertices."""
	project_id = uuid4()
	captured: list[tuple[str, Any]] = []

	def _responder(sql: str, params: Any) -> list[tuple[Any, ...]]:
		captured.append((sql, params))
		if 'INSERT INTO "usfds_graph"."User"' in sql:
			return [("U-1", "844424930199710")]
		if 'FROM "usfds_graph"."User"' in sql and "ANY(%s::text[])" in sql:
			return [("U-EXISTING", "844424930199799")]
		if 'FROM "usfds_graph"."Device"' in sql and "ANY(%s::text[])" in sql:
			return [("DEV-EXISTING", "1125899906842699")]
		return []

	engine = ApacheAgeGraphEngine(
		db_url="postgresql://u:secret@localhost/db",
		graph_name="usfds_graph",
		connection_factory=lambda _dsn: _FakeConnection(_responder),
	)
	stats = engine.sync_batch(
		GraphSyncBatch(
			project_id=project_id,
			users=[
				GraphUserRecord(id="U-1", tx_count=1, flagged_tx_count=0, total_amount=10.0, max_model_score=0.1),
				GraphUserRecord(id="U-1", tx_count=2, flagged_tx_count=1, total_amount=20.0, max_model_score=0.5),
			],
			edges=[
				GraphEdgeRecord(
					user_id="U-EXISTING",
					entity_type="DEVICE_ID",
					entity_value="DEV-EXISTING",
					rel_type="USED_DEVICE",
					tx_count=1,
					flagged_tx_count=0,
					total_amount=10.0,
					max_model_score=0.1,
					day_bucket="2026-11-25",
				),
				GraphEdgeRecord(
					user_id="U-EXISTING",
					entity_type="DEVICE_ID",
					entity_value="DEV-EXISTING",
					rel_type="USED_DEVICE",
					tx_count=3,
					flagged_tx_count=1,
					total_amount=30.0,
					max_model_score=0.8,
					day_bucket="2026-11-25",
				),
				GraphEdgeRecord(
					user_id="U-MISSING",
					entity_type="DEVICE_ID",
					entity_value="DEV-EXISTING",
					rel_type="USED_DEVICE",
					tx_count=1,
					flagged_tx_count=0,
					total_amount=5.0,
					max_model_score=0.0,
					day_bucket="2026-11-25",
				),
			],
		)
	)
	assert stats.nodes_synced == 1
	assert stats.edges_synced == 1
	user_inserts = [(sql, p) for sql, p in captured if 'INSERT INTO "usfds_graph"."User"' in sql]
	assert len(json.loads(user_inserts[0][1][0])) == 1
	assert json.loads(user_inserts[0][1][0])[0]["tx_count"] == 2
	edge_inserts = [(sql, p) for sql, p in captured if 'INSERT INTO "usfds_graph"."USED_DEVICE"' in sql]
	assert len(edge_inserts) == 1
	assert edge_inserts[0][1][0] == ["844424930199799"]
	assert edge_inserts[0][1][1] == ["1125899906842699"]
	edge_payload = json.loads(edge_inserts[0][1][2])
	assert len(edge_payload) == 1
	assert edge_payload[0]["tx_count"] == 3


def test_age_ensure_schema_creates_end_id_and_start_id_indexes():
	"""ISS-089: ensure_schema creates B-tree endpoint indexes (end_id/start_id, project_id, day_bucket) for all edge labels."""
	conns: list[_FakeConnection] = []

	def _responder(sql: str, params: Any):
		if "FROM ag_catalog.ag_graph" in sql:
			return [(1,)]
		if "FROM ag_catalog.ag_label" in sql:
			return []
		return []

	engine = ApacheAgeGraphEngine(
		db_url="postgresql://u:pw@localhost/db",
		graph_name="usfds_graph",
		connection_factory=lambda _c: (c := _FakeConnection(_responder), conns.append(c))[0],
	)
	engine.ensure_schema()
	sqls = [sql for sql, _ in conns[0].executed]
	end_indexes = [s for s in sqls if 'CREATE INDEX IF NOT EXISTS "idx_' in s and '_end_pid_day"' in s]
	start_indexes = [s for s in sqls if 'CREATE INDEX IF NOT EXISTS "idx_' in s and '_start_pid_day"' in s]
	assert len(end_indexes) == 4
	assert len(start_indexes) == 4
	assert any("(end_id," in s for s in end_indexes)
	assert any("(start_id," in s for s in start_indexes)
	assert any("SET LOCAL statement_timeout = 55000" in s for s in sqls)


def test_age_prepare_query_uses_indexed_exists_and_hub_candidates_uses_direct_sql():
	"""ISS-089: prepare_query uses indexed EXISTS probe (no global SELECT DISTINCT sort); hub/node/1hop avoid cypher() and redundant User joins."""
	conns: list[_FakeConnection] = []

	def _responder(sql: str, params: Any):
		if "FROM ag_catalog.ag_graph" in sql:
			return [(1,)]
		if "AS edge_days" in sql:
			return [("2026-12-01",)]
		if "AS edge_probe" in sql:
			return [(1,)]
		if "SELECT (" in sql and 'COUNT(*) FROM "usfds_graph"."User"' in sql:
			return [(10, 20)]
		if "HAVING COUNT(DISTINCT r.start_id) >= 2" in sql:
			return []
		if 'FROM "usfds_graph"."Device" e' in sql:
			return [('"DEV-1"', "2", "1", "2", "0.8")]
		if "WITH user_edges AS" in sql:
			return []
		return []

	engine = ApacheAgeGraphEngine(
		db_url="postgresql://u:pw@localhost/db",
		graph_name="usfds_graph",
		connection_factory=lambda _c: (c := _FakeConnection(_responder), conns.append(c))[0],
	)
	ctx = GraphQueryContext(project_id=uuid4(), jobs=(), days=3650)

	snap = engine.prepare_query(ctx)
	assert snap.available is True
	assert (snap.total_nodes, snap.total_edges) == (10, 20)
	engine.query_hub_candidates(ctx, limit=10)
	node = engine.query_node(ctx, "DEVICE_ID", "DEV-1")
	assert node is not None and node.id == "DEV-1"
	engine.query_1hop_from_user(ctx, "U-1", ["DEVICE_ID"])

	all_sqls = [sql for c in conns for sql, _ in c.executed]
	assert not any("cypher(" in s for s in all_sqls)
	assert not any("SELECT DISTINCT start_id, end_id" in s for s in all_sqls)
	assert any("EXISTS (" in s and "LIMIT 1" in s for s in all_sqls)
	assert not any('JOIN "usfds_graph"."User" u2' in s for s in all_sqls)

