"""PostgreSQL + Apache AGE Graph Engine adapter using dedicated psycopg sessions (ISS-066 / INV-002 / INV-004)."""
from contextlib import contextmanager
from datetime import date, timedelta
import json
import re
from typing import Any, Callable, Iterator, Optional, Sequence
from uuid import UUID

from usfds_core.services.investigation.graph_ports import (
	GraphEdgeRecord,
	GraphEngineStatus,
	GraphQueryContext,
	GraphSecondaryRecord,
	GraphSnapshotInfo,
	GraphSyncBatch,
	GraphSyncStats,
	GraphUserRecord,
	GraphUserRiskBrief,
	IGraphEngineProvider,
	SECONDARY_ENTITY_SPECS,
)
from usfds_infra.database.engine import to_psycopg_conninfo

_GRAPH_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_URL_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@")
_AGTYPE_SUFFIX_RE = re.compile(r"::[a-z_]+$")


def _sanitize_error_message(raw: Any) -> str:
	text = str(raw or "")
	return _URL_CRED_RE.sub(r"\1***@", text)


def _is_postgres_url(db_url: Optional[str]) -> bool:
	if not db_url:
		return False
	lower = db_url.strip().lower()
	return lower.startswith("postgresql://") or lower.startswith("postgresql+") or lower.startswith("postgres://")


def _parse_agtype(value: Any) -> Any:
	if value is None:
		return None
	if isinstance(value, (int, float, bool, dict, list)):
		return value
	text = str(value).strip()
	if not text:
		return ""
	cleaned = _AGTYPE_SUFFIX_RE.sub("", text)
	try:
		return json.loads(cleaned)
	except json.JSONDecodeError:
		return cleaned


def _as_int(value: Any, default: int = 0) -> int:
	parsed = _parse_agtype(value)
	if parsed is None or parsed == "":
		return default
	return int(parsed)


def _as_float(value: Any, default: float = 0.0) -> float:
	parsed = _parse_agtype(value)
	if parsed is None or parsed == "":
		return default
	return float(parsed)


def _as_str(value: Any, default: str = "") -> str:
	parsed = _parse_agtype(value)
	if parsed is None:
		return default
	return str(parsed)


def _chunked(items: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
	step = max(1, int(size))
	for idx in range(0, len(items), step):
		yield items[idx : idx + step]


class ApacheAgeGraphEngine(IGraphEngineProvider):
	"""Persistent PostgreSQL + Apache AGE graph engine with strict project_id isolation & daily edge buckets."""

	def __init__(
		self,
		db_url: Optional[str],
		graph_name: str = "usfds_graph",
		batch_size: int = 500,
		connection_factory: Optional[Callable[[str], Any]] = None,
	):
		if not _GRAPH_NAME_RE.match(graph_name or ""):
			raise ValueError(
				f"Invalid Apache AGE graph_name '{graph_name}'. Must match ^[a-z_][a-z0-9_]{{0,62}}$."
			)
		self._db_url = db_url.strip() if db_url else None
		self._graph_name = graph_name
		self._batch_size = max(1, int(batch_size))
		self._connection_factory = connection_factory

	@property
	def engine_id(self) -> str:
		return "apache_age"

	@property
	def display_name(self) -> str:
		return "PostgreSQL Apache AGE"

	@property
	def requires_sync(self) -> bool:
		return True

	@property
	def graph_name(self) -> str:
		return self._graph_name

	def _connect_raw(self) -> Any:
		if not _is_postgres_url(self._db_url):
			raise RuntimeError(
				"Apache AGE yêu cầu kết nối PostgreSQL (USFDS_AGE_DB_URL hoặc USFDS_DB_URL)."
			)
		assert self._db_url is not None
		conninfo = to_psycopg_conninfo(self._db_url)
		try:
			if self._connection_factory is not None:
				return self._connection_factory(conninfo)
			import psycopg

			return psycopg.connect(conninfo)
		except Exception as exc:
			# INV-004: strip any embedded DSN credentials before propagating to callers/sync state.
			raise RuntimeError(_sanitize_error_message(exc)) from None

	@contextmanager
	def _open_age_connection(self) -> Iterator[Any]:
		"""Open a dedicated psycopg connection and set AGE search_path strictly on that session only."""
		conn = self._connect_raw()
		try:
			with conn.cursor() as cur:
				cur.execute("LOAD 'age'")
				cur.execute('SET search_path = ag_catalog, "$user", public')
			yield conn
			conn.commit()
		except Exception as exc:
			try:
				conn.rollback()
			except Exception:
				pass
			sanitized = _sanitize_error_message(exc)
			if sanitized != str(exc):
				raise RuntimeError(sanitized) from None
			raise
		finally:
			conn.close()

	def _exec_cypher(
		self,
		conn: Any,
		cypher_body: str,
		params: dict[str, Any],
		columns: Sequence[str],
	) -> list[tuple[Any, ...]]:
		col_defs = ", ".join(f"{col} agtype" for col in columns)
		# Apache AGE 1.7.0 requires a bare PostgreSQL Param (%s) for the 3rd argument (never %s::agtype).
		sql = (
			f"SELECT * FROM cypher('{self._graph_name}', $$ {cypher_body} $$, %s) "
			f"AS ({col_defs})"
		)
		payload = json.dumps(params, ensure_ascii=False)
		with conn.cursor() as cur:
			cur.execute(sql, (payload,))
			return cur.fetchall()

	def is_available(self) -> tuple[bool, Optional[str]]:
		if not _is_postgres_url(self._db_url):
			return (
				False,
				"Apache AGE yêu cầu kết nối PostgreSQL (USFDS_AGE_DB_URL hoặc USFDS_DB_URL).",
			)
		try:
			with self._open_age_connection() as conn:
				with conn.cursor() as cur:
					cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'age'")
					row = cur.fetchone()
					if row is None:
						return (
							False,
							"PostgreSQL chưa bật extension 'age' (chạy CREATE EXTENSION age).",
						)
			return True, None
		except Exception as exc:
			return False, f"Không thể kết nối Apache AGE: {_sanitize_error_message(exc)}"

	def health_check(self) -> GraphEngineStatus:
		ok, reason = self.is_available()
		return GraphEngineStatus(
			engine_id=self.engine_id,
			display_name=self.display_name,
			requires_sync=self.requires_sync,
			available=ok,
			unavailable_reason=reason,
			graph_name=self._graph_name,
		)

	def ensure_schema(self) -> None:
		with self._open_age_connection() as conn:
			with conn.cursor() as cur:
				cur.execute("SELECT 1 FROM ag_catalog.ag_graph WHERE name = %s", (self._graph_name,))
				if cur.fetchone() is None:
					cur.execute("SELECT create_graph(%s)", (self._graph_name,))

	def purge_project(self, project_id: UUID) -> None:
		with self._open_age_connection() as conn:
			self._exec_cypher(
				conn,
				"""
				MATCH (n {project_id: $project_id})
				DETACH DELETE n
				RETURN count(n)
				""",
				{"project_id": str(project_id)},
				columns=("deleted_count",),
			)

	def sync_batch(self, batch: GraphSyncBatch) -> GraphSyncStats:
		project_id_str = str(batch.project_id)
		nodes_synced = 0
		edges_synced = 0

		with self._open_age_connection() as conn:
			for chunk in _chunked(batch.users, self._batch_size):
				rows_param = [
					{
						"id": u.id,
						"tx_count": int(u.tx_count),
						"flagged_tx_count": int(u.flagged_tx_count),
						"total_amount": float(u.total_amount),
						"max_model_score": float(u.max_model_score),
						"first_tx_at": u.first_tx_at,
						"last_tx_at": u.last_tx_at,
					}
					for u in chunk
				]
				self._exec_cypher(
					conn,
					"""
					UNWIND $rows AS row
					MERGE (u:User {project_id: $project_id, id: row.id})
					SET u.tx_count = row.tx_count,
					    u.flagged_tx_count = row.flagged_tx_count,
					    u.total_amount = row.total_amount,
					    u.max_model_score = row.max_model_score,
					    u.first_tx_at = row.first_tx_at,
					    u.last_tx_at = row.last_tx_at
					RETURN count(u)
					""",
					{"project_id": project_id_str, "rows": rows_param},
					columns=("cnt",),
				)
				nodes_synced += len(chunk)

			for chunk in _chunked(batch.user_days, self._batch_size):
				rows_param = [
					{
						"user_id": ud.user_id,
						"day_bucket": ud.day_bucket,
						"tx_count": int(ud.tx_count),
						"flagged_tx_count": int(ud.flagged_tx_count),
						"total_amount": float(ud.total_amount),
						"max_model_score": float(ud.max_model_score),
						"first_tx_at": ud.first_tx_at,
						"last_tx_at": ud.last_tx_at,
					}
					for ud in chunk
				]
				self._exec_cypher(
					conn,
					"""
					UNWIND $rows AS row
					MERGE (ud:UserDay {project_id: $project_id, user_id: row.user_id, day_bucket: row.day_bucket})
					SET ud.tx_count = row.tx_count,
					    ud.flagged_tx_count = row.flagged_tx_count,
					    ud.total_amount = row.total_amount,
					    ud.max_model_score = row.max_model_score,
					    ud.first_tx_at = row.first_tx_at,
					    ud.last_tx_at = row.last_tx_at
					RETURN count(ud)
					""",
					{"project_id": project_id_str, "rows": rows_param},
					columns=("cnt",),
				)

			for etype, (_col, label, _rel) in SECONDARY_ENTITY_SPECS.items():
				items = batch.secondary_nodes.get(etype, [])
				for chunk in _chunked(items, self._batch_size):
					if etype == "MERCHANT_ID":
						rows_param = [
							{
								"id": s.id,
								"merchant_category": s.merchant_category or "",
								"tx_count": int(s.tx_count),
								"flagged_tx_count": int(s.flagged_tx_count),
								"distinct_users": int(s.distinct_users),
								"max_model_score": float(s.max_model_score),
							}
							for s in chunk
						]
						cypher = f"""
						UNWIND $rows AS row
						MERGE (e:{label} {{project_id: $project_id, id: row.id}})
						SET e.merchant_category = row.merchant_category,
						    e.tx_count = row.tx_count,
						    e.flagged_tx_count = row.flagged_tx_count,
						    e.distinct_users = row.distinct_users,
						    e.max_model_score = row.max_model_score
						RETURN count(e)
						"""
					else:
						rows_param = [
							{
								"id": s.id,
								"tx_count": int(s.tx_count),
								"flagged_tx_count": int(s.flagged_tx_count),
								"distinct_users": int(s.distinct_users),
								"max_model_score": float(s.max_model_score),
							}
							for s in chunk
						]
						cypher = f"""
						UNWIND $rows AS row
						MERGE (e:{label} {{project_id: $project_id, id: row.id}})
						SET e.tx_count = row.tx_count,
						    e.flagged_tx_count = row.flagged_tx_count,
						    e.distinct_users = row.distinct_users,
						    e.max_model_score = row.max_model_score
						RETURN count(e)
						"""
					self._exec_cypher(
						conn,
						cypher,
						{"project_id": project_id_str, "rows": rows_param},
						columns=("cnt",),
					)
					nodes_synced += len(chunk)

			edges_by_type: dict[str, list[GraphEdgeRecord]] = {}
			for edge in batch.edges:
				edges_by_type.setdefault(edge.entity_type, []).append(edge)

			for etype, (_col, label, rel) in SECONDARY_ENTITY_SPECS.items():
				type_edges = edges_by_type.get(etype, [])
				for chunk in _chunked(type_edges, self._batch_size):
					rows_param = [
						{
							"user_id": e.user_id,
							"entity_value": e.entity_value,
							"day_bucket": e.day_bucket,
							"tx_count": int(e.tx_count),
							"flagged_tx_count": int(e.flagged_tx_count),
							"total_amount": float(e.total_amount),
							"max_model_score": float(e.max_model_score),
							"first_tx_at": e.first_tx_at,
							"last_tx_at": e.last_tx_at,
						}
						for e in chunk
					]
					self._exec_cypher(
						conn,
						f"""
						UNWIND $rows AS row
						MATCH (u:User {{project_id: $project_id, id: row.user_id}})
						MATCH (e:{label} {{project_id: $project_id, id: row.entity_value}})
						MERGE (u)-[r:{rel} {{project_id: $project_id, day_bucket: row.day_bucket}}]->(e)
						SET r.tx_count = row.tx_count,
						    r.flagged_tx_count = row.flagged_tx_count,
						    r.total_amount = row.total_amount,
						    r.max_model_score = row.max_model_score,
						    r.first_tx_at = row.first_tx_at,
						    r.last_tx_at = row.last_tx_at
						RETURN count(r)
						""",
						{"project_id": project_id_str, "rows": rows_param},
						columns=("cnt",),
					)
					edges_synced += len(chunk)

		return GraphSyncStats(nodes_synced=nodes_synced, edges_synced=edges_synced)

	def _resolve_cutoff_day(self, conn: Any, project_id_str: str, days: int) -> str:
		if days <= 0:
			return ""
		rows = self._exec_cypher(
			conn,
			"""
			MATCH (:User {project_id: $project_id})-[r {project_id: $project_id}]->()
			WHERE r.day_bucket IS NOT NULL AND r.day_bucket <> ''
			RETURN max(r.day_bucket)
			""",
			{"project_id": project_id_str},
			columns=("max_day",),
		)
		if not rows or rows[0][0] is None:
			return ""
		max_day_str = _as_str(rows[0][0]).strip()
		if not max_day_str:
			return ""
		try:
			max_d = date.fromisoformat(max_day_str[:10])
		except ValueError:
			return ""
		return (max_d - timedelta(days=int(days))).isoformat()

	def prepare_query(self, ctx: GraphQueryContext) -> GraphSnapshotInfo:
		project_id_str = str(ctx.project_id)
		with self._open_age_connection() as conn:
			with conn.cursor() as cur:
				cur.execute("SELECT 1 FROM ag_catalog.ag_graph WHERE name = %s", (self._graph_name,))
				if cur.fetchone() is None:
					return GraphSnapshotInfo(
						available=False,
						message=(
							f"Đồ thị Apache AGE '{self._graph_name}' chưa được khởi tạo. "
							"Hãy chạy phát hiện hoặc nhấn 'Đồng bộ đồ thị' để tạo và nạp dữ liệu."
						),
						total_nodes=0,
						total_edges=0,
					)
			cutoff_day = self._resolve_cutoff_day(conn, project_id_str, ctx.days)
			rows = self._exec_cypher(
				conn,
				"""
				MATCH (u:User {project_id: $project_id})-[r {project_id: $project_id}]->(e {project_id: $project_id})
				WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
				WITH DISTINCT u, e
				RETURN count(DISTINCT u) + count(DISTINCT e), count(*)
				""",
				{"project_id": project_id_str, "cutoff_day": cutoff_day},
				columns=("total_nodes", "total_edges"),
			)
		total_nodes = _as_int(rows[0][0]) if rows else 0
		total_edges = _as_int(rows[0][1]) if rows else 0
		if total_edges == 0:
			if ctx.artifact_path and not ctx.jobs:
				msg = (
					"Apache AGE chỉ hiển thị dữ liệu từ các tác vụ phát hiện đã đồng bộ. "
					"Hãy chạy phát hiện hoặc nhấn 'Đồng bộ đồ thị' để nạp dữ liệu vào Apache AGE."
				)
			else:
				msg = (
					"Chưa có dữ liệu đồ thị được đồng bộ vào Apache AGE cho dự án này. "
					"Hãy chạy phát hiện hoặc nhấn 'Đồng bộ đồ thị'."
				)
			return GraphSnapshotInfo(available=False, message=msg, total_nodes=0, total_edges=0)
		return GraphSnapshotInfo(
			available=True,
			message=None,
			total_nodes=total_nodes,
			total_edges=total_edges,
		)

	def query_hub_candidates(self, ctx: GraphQueryContext, limit: int) -> list[GraphSecondaryRecord]:
		project_id_str = str(ctx.project_id)
		candidates: list[GraphSecondaryRecord] = []
		with self._open_age_connection() as conn:
			cutoff_day = self._resolve_cutoff_day(conn, project_id_str, ctx.days)
			for etype, (_col, label, rel) in SECONDARY_ENTITY_SPECS.items():
				if etype == "MERCHANT_ID":
					rows = self._exec_cypher(
						conn,
						f"""
						MATCH (u:User {{project_id: $project_id}})-[r:{rel} {{project_id: $project_id}}]->(e:{label} {{project_id: $project_id}})
						WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
						WITH e, count(DISTINCT u.id) AS distinct_users, sum(r.tx_count) AS tx_count, sum(r.flagged_tx_count) AS flagged_tx_count, max(r.max_model_score) AS max_model_score
						WHERE distinct_users >= 2 OR flagged_tx_count > 0
						RETURN e.id, e.merchant_category, tx_count, flagged_tx_count, distinct_users, max_model_score
						""",
						{"project_id": project_id_str, "cutoff_day": cutoff_day},
						columns=("id", "merchant_category", "tx_count", "flagged_tx_count", "distinct_users", "max_model_score"),
					)
					for row in rows:
						cat = _as_str(row[1])
						candidates.append(
							GraphSecondaryRecord(
								entity_type=etype,
								id=_as_str(row[0]),
								merchant_category=cat or None,
								tx_count=_as_int(row[2]),
								flagged_tx_count=_as_int(row[3]),
								distinct_users=_as_int(row[4]),
								max_model_score=_as_float(row[5]),
							)
						)
				else:
					rows = self._exec_cypher(
						conn,
						f"""
						MATCH (u:User {{project_id: $project_id}})-[r:{rel} {{project_id: $project_id}}]->(e:{label} {{project_id: $project_id}})
						WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
						WITH e, count(DISTINCT u.id) AS distinct_users, sum(r.tx_count) AS tx_count, sum(r.flagged_tx_count) AS flagged_tx_count, max(r.max_model_score) AS max_model_score
						WHERE distinct_users >= 2 OR flagged_tx_count > 0
						RETURN e.id, tx_count, flagged_tx_count, distinct_users, max_model_score
						""",
						{"project_id": project_id_str, "cutoff_day": cutoff_day},
						columns=("id", "tx_count", "flagged_tx_count", "distinct_users", "max_model_score"),
					)
					for row in rows:
						candidates.append(
							GraphSecondaryRecord(
								entity_type=etype,
								id=_as_str(row[0]),
								tx_count=_as_int(row[1]),
								flagged_tx_count=_as_int(row[2]),
								distinct_users=_as_int(row[3]),
								max_model_score=_as_float(row[4]),
							)
						)
		return candidates

	def query_node(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> Optional[GraphUserRecord | GraphSecondaryRecord]:
		project_id_str = str(ctx.project_id)
		with self._open_age_connection() as conn:
			cutoff_day = self._resolve_cutoff_day(conn, project_id_str, ctx.days)
			if entity_type == "USER_ID":
				rows = self._exec_cypher(
					conn,
					"""
					MATCH (ud:UserDay {project_id: $project_id, user_id: $id})
					WHERE $cutoff_day = '' OR ud.day_bucket = '' OR ud.day_bucket >= $cutoff_day
					RETURN ud.user_id, sum(ud.tx_count), sum(ud.flagged_tx_count), sum(ud.total_amount), max(ud.max_model_score)
					""",
					{"project_id": project_id_str, "id": entity_value, "cutoff_day": cutoff_day},
					columns=("id", "tx_count", "flagged_tx_count", "total_amount", "max_model_score"),
				)
				if not rows or rows[0][0] is None:
					return None
				r = rows[0]
				return GraphUserRecord(
					id=_as_str(r[0]),
					tx_count=_as_int(r[1]),
					flagged_tx_count=_as_int(r[2]),
					total_amount=_as_float(r[3]),
					max_model_score=_as_float(r[4]),
				)

			_col, label, rel = SECONDARY_ENTITY_SPECS[entity_type]
			if entity_type == "MERCHANT_ID":
				rows = self._exec_cypher(
					conn,
					f"""
					MATCH (u:User {{project_id: $project_id}})-[r:{rel} {{project_id: $project_id}}]->(e:{label} {{project_id: $project_id, id: $id}})
					WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
					RETURN e.id, e.merchant_category, sum(r.tx_count), sum(r.flagged_tx_count), count(DISTINCT u.id), max(r.max_model_score)
					""",
					{"project_id": project_id_str, "id": entity_value, "cutoff_day": cutoff_day},
					columns=("id", "merchant_category", "tx_count", "flagged_tx_count", "distinct_users", "max_model_score"),
				)
				if not rows or rows[0][0] is None:
					return None
				r = rows[0]
				cat = _as_str(r[1])
				return GraphSecondaryRecord(
					entity_type=entity_type,
					id=_as_str(r[0]),
					merchant_category=cat or None,
					tx_count=_as_int(r[2]),
					flagged_tx_count=_as_int(r[3]),
					distinct_users=_as_int(r[4]),
					max_model_score=_as_float(r[5]),
				)

			rows = self._exec_cypher(
				conn,
				f"""
				MATCH (u:User {{project_id: $project_id}})-[r:{rel} {{project_id: $project_id}}]->(e:{label} {{project_id: $project_id, id: $id}})
				WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
				RETURN e.id, sum(r.tx_count), sum(r.flagged_tx_count), count(DISTINCT u.id), max(r.max_model_score)
				""",
				{"project_id": project_id_str, "id": entity_value, "cutoff_day": cutoff_day},
				columns=("id", "tx_count", "flagged_tx_count", "distinct_users", "max_model_score"),
			)
			if not rows or rows[0][0] is None:
				return None
			r = rows[0]
			return GraphSecondaryRecord(
				entity_type=entity_type,
				id=_as_str(r[0]),
				tx_count=_as_int(r[1]),
				flagged_tx_count=_as_int(r[2]),
				distinct_users=_as_int(r[3]),
				max_model_score=_as_float(r[4]),
			)

	def query_1hop_from_user(
		self,
		ctx: GraphQueryContext,
		user_id: str,
		allowed_types: Sequence[str],
	) -> tuple[list[GraphSecondaryRecord], list[GraphEdgeRecord]]:
		project_id_str = str(ctx.project_id)
		nodes: list[GraphSecondaryRecord] = []
		edges: list[GraphEdgeRecord] = []
		with self._open_age_connection() as conn:
			cutoff_day = self._resolve_cutoff_day(conn, project_id_str, ctx.days)
			for etype in allowed_types:
				_col, label, rel = SECONDARY_ENTITY_SPECS[etype]
				if etype == "MERCHANT_ID":
					rows = self._exec_cypher(
						conn,
						f"""
						MATCH (u:User {{project_id: $project_id, id: $id}})-[r:{rel} {{project_id: $project_id}}]->(e:{label} {{project_id: $project_id}})
						WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
						WITH e,
						     sum(r.tx_count) AS r_tx,
						     sum(r.flagged_tx_count) AS r_flg,
						     sum(r.total_amount) AS r_amt,
						     max(r.max_model_score) AS r_score,
						     min(r.first_tx_at) AS r_first,
						     max(r.last_tx_at) AS r_last
						MATCH (u2:User {{project_id: $project_id}})-[r2:{rel} {{project_id: $project_id}}]->(e)
						WHERE $cutoff_day = '' OR r2.day_bucket = '' OR r2.day_bucket >= $cutoff_day
						RETURN e.id, e.merchant_category,
						       sum(r2.tx_count), sum(r2.flagged_tx_count), count(DISTINCT u2.id), max(r2.max_model_score),
						       r_tx, r_flg, r_amt, r_score, r_first, r_last
						""",
						{"project_id": project_id_str, "id": user_id, "cutoff_day": cutoff_day},
						columns=(
							"id", "merchant_category", "e_tx", "e_flg", "e_users", "e_score",
							"r_tx", "r_flg", "r_amt", "r_score", "r_first", "r_last",
						),
					)
					for row in rows:
						eid = _as_str(row[0])
						cat = _as_str(row[1])
						nodes.append(
							GraphSecondaryRecord(
								entity_type=etype,
								id=eid,
								merchant_category=cat or None,
								tx_count=_as_int(row[2]),
								flagged_tx_count=_as_int(row[3]),
								distinct_users=_as_int(row[4]),
								max_model_score=_as_float(row[5]),
							)
						)
						edges.append(
							GraphEdgeRecord(
								user_id=user_id,
								entity_type=etype,
								entity_value=eid,
								rel_type=rel,
								tx_count=_as_int(row[6]),
								flagged_tx_count=_as_int(row[7]),
								total_amount=_as_float(row[8]),
								max_model_score=_as_float(row[9]),
								first_tx_at=_as_str(row[10]),
								last_tx_at=_as_str(row[11]),
							)
						)
				else:
					rows = self._exec_cypher(
						conn,
						f"""
						MATCH (u:User {{project_id: $project_id, id: $id}})-[r:{rel} {{project_id: $project_id}}]->(e:{label} {{project_id: $project_id}})
						WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
						WITH e,
						     sum(r.tx_count) AS r_tx,
						     sum(r.flagged_tx_count) AS r_flg,
						     sum(r.total_amount) AS r_amt,
						     max(r.max_model_score) AS r_score,
						     min(r.first_tx_at) AS r_first,
						     max(r.last_tx_at) AS r_last
						MATCH (u2:User {{project_id: $project_id}})-[r2:{rel} {{project_id: $project_id}}]->(e)
						WHERE $cutoff_day = '' OR r2.day_bucket = '' OR r2.day_bucket >= $cutoff_day
						RETURN e.id,
						       sum(r2.tx_count), sum(r2.flagged_tx_count), count(DISTINCT u2.id), max(r2.max_model_score),
						       r_tx, r_flg, r_amt, r_score, r_first, r_last
						""",
						{"project_id": project_id_str, "id": user_id, "cutoff_day": cutoff_day},
						columns=(
							"id", "e_tx", "e_flg", "e_users", "e_score",
							"r_tx", "r_flg", "r_amt", "r_score", "r_first", "r_last",
						),
					)
					for row in rows:
						eid = _as_str(row[0])
						nodes.append(
							GraphSecondaryRecord(
								entity_type=etype,
								id=eid,
								tx_count=_as_int(row[1]),
								flagged_tx_count=_as_int(row[2]),
								distinct_users=_as_int(row[3]),
								max_model_score=_as_float(row[4]),
							)
						)
						edges.append(
							GraphEdgeRecord(
								user_id=user_id,
								entity_type=etype,
								entity_value=eid,
								rel_type=rel,
								tx_count=_as_int(row[5]),
								flagged_tx_count=_as_int(row[6]),
								total_amount=_as_float(row[7]),
								max_model_score=_as_float(row[8]),
								first_tx_at=_as_str(row[9]),
								last_tx_at=_as_str(row[10]),
							)
						)
		return nodes, edges

	def query_1hop_from_secondary(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> tuple[list[GraphUserRecord], list[GraphEdgeRecord]]:
		project_id_str = str(ctx.project_id)
		_col, label, rel = SECONDARY_ENTITY_SPECS[entity_type]
		nodes: list[GraphUserRecord] = []
		edges: list[GraphEdgeRecord] = []
		with self._open_age_connection() as conn:
			cutoff_day = self._resolve_cutoff_day(conn, project_id_str, ctx.days)
			rows = self._exec_cypher(
				conn,
				f"""
				MATCH (u:User {{project_id: $project_id}})-[r:{rel} {{project_id: $project_id}}]->(e:{label} {{project_id: $project_id, id: $id}})
				WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
				WITH u,
				     sum(r.tx_count) AS r_tx,
				     sum(r.flagged_tx_count) AS r_flg,
				     sum(r.total_amount) AS r_amt,
				     max(r.max_model_score) AS r_score,
				     min(r.first_tx_at) AS r_first,
				     max(r.last_tx_at) AS r_last
				MATCH (ud:UserDay {{project_id: $project_id, user_id: u.id}})
				WHERE $cutoff_day = '' OR ud.day_bucket = '' OR ud.day_bucket >= $cutoff_day
				RETURN u.id,
				       sum(ud.tx_count), sum(ud.flagged_tx_count), sum(ud.total_amount), max(ud.max_model_score),
				       r_tx, r_flg, r_amt, r_score, r_first, r_last
				""",
				{"project_id": project_id_str, "id": entity_value, "cutoff_day": cutoff_day},
				columns=(
					"id", "u_tx", "u_flg", "u_amt", "u_score",
					"r_tx", "r_flg", "r_amt", "r_score", "r_first", "r_last",
				),
			)
			for row in rows:
				uid = _as_str(row[0])
				nodes.append(
					GraphUserRecord(
						id=uid,
						tx_count=_as_int(row[1]),
						flagged_tx_count=_as_int(row[2]),
						total_amount=_as_float(row[3]),
						max_model_score=_as_float(row[4]),
					)
				)
				edges.append(
					GraphEdgeRecord(
						user_id=uid,
						entity_type=entity_type,
						entity_value=entity_value,
						rel_type=rel,
						tx_count=_as_int(row[5]),
						flagged_tx_count=_as_int(row[6]),
						total_amount=_as_float(row[7]),
						max_model_score=_as_float(row[8]),
						first_tx_at=_as_str(row[9]),
						last_tx_at=_as_str(row[10]),
					)
				)
		return nodes, edges

	def query_secondary_users_risk(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> list[GraphUserRiskBrief]:
		project_id_str = str(ctx.project_id)
		_col, label, rel = SECONDARY_ENTITY_SPECS[entity_type]
		with self._open_age_connection() as conn:
			cutoff_day = self._resolve_cutoff_day(conn, project_id_str, ctx.days)
			rows = self._exec_cypher(
				conn,
				f"""
				MATCH (u:User {{project_id: $project_id}})-[r:{rel} {{project_id: $project_id}}]->(e:{label} {{project_id: $project_id, id: $id}})
				WHERE $cutoff_day = '' OR r.day_bucket = '' OR r.day_bucket >= $cutoff_day
				WITH u, sum(r.flagged_tx_count) AS r_flg
				MATCH (ud:UserDay {{project_id: $project_id, user_id: u.id}})
				WHERE $cutoff_day = '' OR ud.day_bucket = '' OR ud.day_bucket >= $cutoff_day
				RETURN u.id, sum(ud.flagged_tx_count), r_flg
				""",
				{"project_id": project_id_str, "id": entity_value, "cutoff_day": cutoff_day},
				columns=("uid", "u_flg", "r_flg"),
			)
		return [
			GraphUserRiskBrief(
				user_id=_as_str(row[0]),
				user_flagged_tx_count=_as_int(row[1]),
				edge_flagged_tx_count=_as_int(row[2]),
			)
			for row in rows
		]
