"""M2 acceptance tests for ApacheAgeGraphEngine (Cypher scoping, day_bucket, agtype parsing, SQLite unavailability) (ISS-066 / INV-002)."""
import json
from typing import Any
from uuid import uuid4

import pytest

from usfds_core.services.investigation.graph_ports import (
	GraphEdgeRecord,
	GraphQueryContext,
	GraphSecondaryRecord,
	GraphSyncBatch,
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
	"""ISS-066 / INV-002: AGE rejects non-Postgres URLs, validates graph_name, isolates project_id via %s::agtype, filters day_bucket, and batches UNWIND MERGE."""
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

	# 3. Fake psycopg connection capturing every statement & agtype param
	created_conns: list[_FakeConnection] = []

	def _responder(sql: str, params: Any) -> list[tuple[Any, ...]]:
		if "pg_extension" in sql:
			return [(1,)]
		if "ag_catalog.ag_graph" in sql:
			return [(1,)]
		if "max(r.day_bucket)" in sql:
			return [('"2026-11-30"',)]
		if "RETURN count(DISTINCT" in sql:
			return [("3", "2")]
		if "WHERE distinct_users >= 2 OR flagged_tx_count > 0" in sql:
			if "Device" in sql:
				return [('"DEV-1"', "4", "2", "3", "0.91")]
			return []
		if "MATCH (u:User {project_id: $project_id, id: $id})-[r:USED_DEVICE" in sql:
			return [('"DEV-1"', "4", "2", "3", "0.91", "2", "1", "300.5", "0.91", '"2026-11-20T00:00:00+00:00"', '"2026-11-25T00:00:00+00:00"')]
		if "MATCH (u:User {project_id: $project_id})-[r:USED_DEVICE" in sql and "u.total_amount" in sql:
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
	# 3 users with batch_size=2 -> 2 UNWIND User batches
	user_cyphers = [(sql, p) for sql, p in sync_conn.executed if "MERGE (u:User" in sql]
	assert len(user_cyphers) == 2
	for sql, p in user_cyphers:
		assert "%s::agtype" in sql
		payload = json.loads(p[0])
		assert payload["project_id"] == str(project_id)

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

	# Purge project scopes DETACH DELETE strictly by project_id
	engine.purge_project(project_id)
	purge_conn = created_conns[-1]
	purge_calls = [(sql, p) for sql, p in purge_conn.executed if "DETACH DELETE" in sql]
	assert len(purge_calls) == 1
	assert json.loads(purge_calls[0][1][0]) == {"project_id": str(project_id)}
