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


def _sql_text(alias: str, key: str) -> str:
	return f"ag_catalog.agtype_object_field_text({alias}.properties, '{key}')"


def _sql_int(alias: str, key: str) -> str:
	return f"COALESCE(NULLIF({_sql_text(alias, key)}, '')::bigint, 0)"


def _sql_float(alias: str, key: str) -> str:
	return f"COALESCE(NULLIF({_sql_text(alias, key)}, '')::double precision, 0.0)"


def _sql_day_filter(alias: str) -> str:
	return f"(%s = '' OR COALESCE({_sql_text(alias, 'day_bucket')}, '') = '' OR {_sql_text(alias, 'day_bucket')} >= %s)"


class ApacheAgeGraphEngine(IGraphEngineProvider):
	"""Persistent PostgreSQL + Apache AGE graph engine with strict project_id isolation & daily edge buckets."""

	def __init__(
		self,
		db_url: Optional[str],
		graph_name: str = "usfds_graph",
		batch_size: int = 500,
		connection_factory: Optional[Callable[[str], Any]] = None,
		statement_timeout_ms: int = 55_000,
	):
		if not _GRAPH_NAME_RE.match(graph_name or ""):
			raise ValueError(
				f"Invalid Apache AGE graph_name '{graph_name}'. Must match ^[a-z_][a-z0-9_]{{0,62}}$."
			)
		self._db_url = db_url.strip() if db_url else None
		self._graph_name = graph_name
		self._batch_size = max(1, int(batch_size))
		self._connection_factory = connection_factory
		self._statement_timeout_ms = max(1000, int(statement_timeout_ms))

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
				cur.execute(f"SET LOCAL statement_timeout = {self._statement_timeout_ms}")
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
		vlabels = ("User", "UserDay", *(label for _col, label, _rel in SECONDARY_ENTITY_SPECS.values()))
		elabels = tuple(rel for _col, _label, rel in SECONDARY_ENTITY_SPECS.values())
		with self._open_age_connection() as conn:
			with conn.cursor() as cur:
				cur.execute("SELECT 1 FROM ag_catalog.ag_graph WHERE name = %s", (self._graph_name,))
				if cur.fetchone() is None:
					cur.execute("SELECT create_graph(%s)", (self._graph_name,))
				cur.execute(
					"SELECT l.name FROM ag_catalog.ag_label l "
					"JOIN ag_catalog.ag_graph g ON l.graph = g.graphid "
					"WHERE g.name = %s",
					(self._graph_name,),
				)
				existing_labels = {str(row[0]) for row in cur.fetchall() if row and row[0]}
				for vlabel in vlabels:
					if vlabel not in existing_labels:
						cur.execute("SELECT create_vlabel(%s, %s)", (self._graph_name, vlabel))
					if vlabel == "UserDay":
						cur.execute(
							f'CREATE UNIQUE INDEX IF NOT EXISTS "uq_userday_pid_uid_day" '
							f'ON "{self._graph_name}"."UserDay" ('
							f"ag_catalog.agtype_object_field_text(properties, 'project_id'), "
							f"ag_catalog.agtype_object_field_text(properties, 'user_id'), "
							f"ag_catalog.agtype_object_field_text(properties, 'day_bucket'))"
						)
					else:
						cur.execute(
							f'CREATE UNIQUE INDEX IF NOT EXISTS "uq_{vlabel.lower()}_pid_id" '
							f'ON "{self._graph_name}"."{vlabel}" ('
							f"ag_catalog.agtype_object_field_text(properties, 'project_id'), "
							f"ag_catalog.agtype_object_field_text(properties, 'id'))"
						)
					idx_name = f"idx_{vlabel.lower()}_props_gin"
					cur.execute(
						f'CREATE INDEX IF NOT EXISTS "{idx_name}" '
						f'ON "{self._graph_name}"."{vlabel}" USING gin (properties) WITH (fastupdate = on, gin_pending_list_limit = 512)'
					)
					cur.execute(
						f'ALTER INDEX "{self._graph_name}"."{idx_name}" SET (fastupdate = on, gin_pending_list_limit = 512)'
					)
				for elabel in elabels:
					if elabel not in existing_labels:
						cur.execute("SELECT create_elabel(%s, %s)", (self._graph_name, elabel))
					cur.execute(
						f'CREATE UNIQUE INDEX IF NOT EXISTS "uq_{elabel.lower()}_start_end_day" '
						f'ON "{self._graph_name}"."{elabel}" ('
						f"start_id, end_id, ag_catalog.agtype_object_field_text(properties, 'day_bucket'))"
					)
					cur.execute(
						f'CREATE INDEX IF NOT EXISTS "idx_{elabel.lower()}_pid" '
						f'ON "{self._graph_name}"."{elabel}" ('
						f"ag_catalog.agtype_object_field_text(properties, 'project_id'))"
					)
					cur.execute(
						f'CREATE INDEX IF NOT EXISTS "idx_{elabel.lower()}_pid_day" '
						f'ON "{self._graph_name}"."{elabel}" ('
						f"ag_catalog.agtype_object_field_text(properties, 'project_id'), "
						f"ag_catalog.agtype_object_field_text(properties, 'day_bucket'))"
					)
					cur.execute(
						f'CREATE INDEX IF NOT EXISTS "idx_{elabel.lower()}_end_pid_day" '
						f'ON "{self._graph_name}"."{elabel}" ('
						f"end_id, "
						f"ag_catalog.agtype_object_field_text(properties, 'project_id'), "
						f"ag_catalog.agtype_object_field_text(properties, 'day_bucket'))"
					)
					cur.execute(
						f'CREATE INDEX IF NOT EXISTS "idx_{elabel.lower()}_start_pid_day" '
						f'ON "{self._graph_name}"."{elabel}" ('
						f"start_id, "
						f"ag_catalog.agtype_object_field_text(properties, 'project_id'), "
						f"ag_catalog.agtype_object_field_text(properties, 'day_bucket'))"
					)
					idx_name = f"idx_{elabel.lower()}_props_gin"
					cur.execute(
						f'CREATE INDEX IF NOT EXISTS "{idx_name}" '
						f'ON "{self._graph_name}"."{elabel}" USING gin (properties) WITH (fastupdate = on, gin_pending_list_limit = 512)'
					)
					cur.execute(
						f'ALTER INDEX "{self._graph_name}"."{idx_name}" SET (fastupdate = on, gin_pending_list_limit = 512)'
					)

	def purge_project(self, project_id: UUID) -> None:
		project_id_str = str(project_id)
		elabel_set = {rel for _col, _label, rel in SECONDARY_ENTITY_SPECS.values()}
		with self._open_age_connection() as conn:
			with conn.cursor() as cur:
				cur.execute(
					"SELECT l.name FROM ag_catalog.ag_label l "
					"JOIN ag_catalog.ag_graph g ON l.graph = g.graphid "
					"WHERE g.name = %s",
					(self._graph_name,),
				)
				existing = [str(row[0]) for row in cur.fetchall() if row and row[0] and not str(row[0]).startswith("_ag_label_")]
				if not existing:
					return
				# Delete edges before vertices so endpoint references are cleared cleanly.
				edge_labels = [lbl for lbl in existing if lbl in elabel_set]
				vertex_labels = [lbl for lbl in existing if lbl not in elabel_set]
				for lbl in (*edge_labels, *vertex_labels):
					cur.execute(
						f'DELETE FROM "{self._graph_name}"."{lbl}" '
						f"WHERE ag_catalog.agtype_object_field_text(properties, 'project_id') = %s",
						(project_id_str,),
					)

	def sync_batch(self, batch: GraphSyncBatch) -> GraphSyncStats:
		project_id_str = str(batch.project_id)
		nodes_synced = 0
		edges_synced = 0
		touched_labels: list[str] = []

		dedup_users = list({u.id: u for u in batch.users}.values())
		dedup_user_days = list({(ud.user_id, ud.day_bucket): ud for ud in batch.user_days}.values())

		def _touch(lbl: str) -> None:
			if lbl not in touched_labels:
				touched_labels.append(lbl)

		with self._open_age_connection() as conn:
			with conn.cursor() as cur:
				user_gid_map: dict[str, str] = {}
				for chunk in _chunked(dedup_users, self._batch_size):
					rows_param = [
						{
							"project_id": project_id_str,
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
					cur.execute(
						f'INSERT INTO "{self._graph_name}"."User" (properties) '
						f"SELECT p FROM ag_catalog.age_unnest(%s::ag_catalog.agtype) AS p "
						f"ON CONFLICT ("
						f"ag_catalog.agtype_object_field_text(properties, 'project_id'), "
						f"ag_catalog.agtype_object_field_text(properties, 'id')"
						f") DO UPDATE SET properties = EXCLUDED.properties "
						f"RETURNING ag_catalog.agtype_object_field_text(properties, 'id'), id::text",
						(json.dumps(rows_param, ensure_ascii=False),),
					)
					for uid, gid in cur.fetchall():
						user_gid_map[str(uid)] = str(gid)
					_touch("User")
					nodes_synced += len(chunk)

				for chunk in _chunked(dedup_user_days, self._batch_size):
					rows_param = [
						{
							"project_id": project_id_str,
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
					cur.execute(
						f'INSERT INTO "{self._graph_name}"."UserDay" (properties) '
						f"SELECT p FROM ag_catalog.age_unnest(%s::ag_catalog.agtype) AS p "
						f"ON CONFLICT ("
						f"ag_catalog.agtype_object_field_text(properties, 'project_id'), "
						f"ag_catalog.agtype_object_field_text(properties, 'user_id'), "
						f"ag_catalog.agtype_object_field_text(properties, 'day_bucket')"
						f") DO UPDATE SET properties = EXCLUDED.properties",
						(json.dumps(rows_param, ensure_ascii=False),),
					)
					_touch("UserDay")

				sec_gid_map: dict[str, dict[str, str]] = {}
				for etype, (_col, label, _rel) in SECONDARY_ENTITY_SPECS.items():
					sec_gid_map[etype] = {}
					items = list({s.id: s for s in batch.secondary_nodes.get(etype, [])}.values())
					for chunk in _chunked(items, self._batch_size):
						if etype == "MERCHANT_ID":
							rows_param = [
								{
									"project_id": project_id_str,
									"id": s.id,
									"merchant_category": s.merchant_category or "",
									"tx_count": int(s.tx_count),
									"flagged_tx_count": int(s.flagged_tx_count),
									"distinct_users": int(s.distinct_users),
									"max_model_score": float(s.max_model_score),
								}
								for s in chunk
							]
						else:
							rows_param = [
								{
									"project_id": project_id_str,
									"id": s.id,
									"tx_count": int(s.tx_count),
									"flagged_tx_count": int(s.flagged_tx_count),
									"distinct_users": int(s.distinct_users),
									"max_model_score": float(s.max_model_score),
								}
								for s in chunk
							]
						cur.execute(
							f'INSERT INTO "{self._graph_name}"."{label}" (properties) '
							f"SELECT p FROM ag_catalog.age_unnest(%s::ag_catalog.agtype) AS p "
							f"ON CONFLICT ("
							f"ag_catalog.agtype_object_field_text(properties, 'project_id'), "
							f"ag_catalog.agtype_object_field_text(properties, 'id')"
							f") DO UPDATE SET properties = EXCLUDED.properties "
							f"RETURNING ag_catalog.agtype_object_field_text(properties, 'id'), id::text",
							(json.dumps(rows_param, ensure_ascii=False),),
						)
						for sid, gid in cur.fetchall():
							sec_gid_map[etype][str(sid)] = str(gid)
						_touch(label)
						nodes_synced += len(chunk)

				edges_by_type: dict[str, list[GraphEdgeRecord]] = {}
				for edge in batch.edges:
					edges_by_type.setdefault(edge.entity_type, []).append(edge)

				for etype, (_col, label, rel) in SECONDARY_ENTITY_SPECS.items():
					raw_edges = edges_by_type.get(etype, [])
					if not raw_edges:
						continue
					type_edges = list({(e.user_id, e.entity_value, e.day_bucket): e for e in raw_edges}.values())

					missing_users = list(dict.fromkeys(e.user_id for e in type_edges if e.user_id not in user_gid_map))
					if missing_users:
						cur.execute(
							f"SELECT ag_catalog.agtype_object_field_text(properties, 'id'), id::text "
							f'FROM "{self._graph_name}"."User" '
							f"WHERE ag_catalog.agtype_object_field_text(properties, 'project_id') = %s "
							f"AND ag_catalog.agtype_object_field_text(properties, 'id') = ANY(%s::text[])",
							(project_id_str, missing_users),
						)
						for uid, gid in cur.fetchall():
							user_gid_map[str(uid)] = str(gid)

					sec_map = sec_gid_map.setdefault(etype, {})
					missing_secs = list(dict.fromkeys(e.entity_value for e in type_edges if e.entity_value not in sec_map))
					if missing_secs:
						cur.execute(
							f"SELECT ag_catalog.agtype_object_field_text(properties, 'id'), id::text "
							f'FROM "{self._graph_name}"."{label}" '
							f"WHERE ag_catalog.agtype_object_field_text(properties, 'project_id') = %s "
							f"AND ag_catalog.agtype_object_field_text(properties, 'id') = ANY(%s::text[])",
							(project_id_str, missing_secs),
						)
						for sid, gid in cur.fetchall():
							sec_map[str(sid)] = str(gid)

					resolved_edges = [e for e in type_edges if e.user_id in user_gid_map and e.entity_value in sec_map]
					for chunk in _chunked(resolved_edges, self._batch_size):
						start_ids = [user_gid_map[e.user_id] for e in chunk]
						end_ids = [sec_map[e.entity_value] for e in chunk]
						rows_param = [
							{
								"project_id": project_id_str,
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
						cur.execute(
							f'INSERT INTO "{self._graph_name}"."{rel}" (start_id, end_id, properties) '
							f"SELECT s, e, p FROM unnest("
							f"%s::ag_catalog.graphid[], "
							f"%s::ag_catalog.graphid[], "
							f"ARRAY(SELECT ag_catalog.age_unnest(%s::ag_catalog.agtype))"
							f") AS t(s, e, p) "
							f"ON CONFLICT ("
							f"start_id, end_id, ag_catalog.agtype_object_field_text(properties, 'day_bucket')"
							f") DO UPDATE SET properties = EXCLUDED.properties",
							(start_ids, end_ids, json.dumps(rows_param, ensure_ascii=False)),
						)
						_touch(rel)
						edges_synced += len(chunk)

				for lbl in touched_labels:
					cur.execute(f'ANALYZE "{self._graph_name}"."{lbl}"')

		return GraphSyncStats(nodes_synced=nodes_synced, edges_synced=edges_synced)

	def _resolve_cutoff_day(self, conn: Any, project_id_str: str, days: int) -> str:
		if days <= 0:
			return ""
		elabels = tuple(rel for _col, _label, rel in SECONDARY_ENTITY_SPECS.values())
		subqueries = [
			f'(SELECT ag_catalog.agtype_object_field_text(properties, \'day_bucket\') AS day_bucket '
			f'FROM "{self._graph_name}"."{rel}" '
			f"WHERE ag_catalog.agtype_object_field_text(properties, 'project_id') = %s "
			f"AND ag_catalog.agtype_object_field_text(properties, 'day_bucket') <> '' "
			f"ORDER BY 1 DESC LIMIT 1)"
			for rel in elabels
		]
		sql = f"SELECT max(day_bucket) FROM ({' UNION ALL '.join(subqueries)}) AS edge_days"
		with conn.cursor() as cur:
			cur.execute(sql, tuple(project_id_str for _ in elabels))
			row = cur.fetchone()
		if not row or row[0] is None:
			return ""
		max_day_str = _as_str(row[0]).strip()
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
			elabels = tuple(rel for _col, _label, rel in SECONDARY_ENTITY_SPECS.values())
			vlabels = ("User", *(label for _col, label, _rel in SECONDARY_ENTITY_SPECS.values()))
			exists_branches = " UNION ALL ".join(
				f"SELECT CASE WHEN EXISTS ("
				f"SELECT 1 FROM \"{self._graph_name}\".\"{rel}\" "
				f"WHERE ag_catalog.agtype_object_field_text(properties, 'project_id') = %s "
				f"AND (%s = '' OR COALESCE(ag_catalog.agtype_object_field_text(properties, 'day_bucket'), '') = '' "
				f"OR ag_catalog.agtype_object_field_text(properties, 'day_bucket') >= %s) "
				f"LIMIT 1) THEN 1 ELSE 0 END AS has_edge"
				for rel in elabels
			)
			with conn.cursor() as cur:
				exists_params = tuple(v for _ in elabels for v in (project_id_str, cutoff_day, cutoff_day))
				cur.execute(f"SELECT COALESCE(MAX(has_edge), 0) FROM ({exists_branches}) AS edge_probe", exists_params)
				probe_row = cur.fetchone()
				has_any_edge = bool(probe_row and int(probe_row[0] or 0) > 0)
				if not has_any_edge:
					total_nodes = 0
					total_edges = 0
				else:
					edge_count_branches = " + ".join(
						f'(SELECT COUNT(*) FROM "{self._graph_name}"."{rel}" '
						f"WHERE ag_catalog.agtype_object_field_text(properties, 'project_id') = %s "
						f"AND (%s = '' OR COALESCE(ag_catalog.agtype_object_field_text(properties, 'day_bucket'), '') = '' "
						f"OR ag_catalog.agtype_object_field_text(properties, 'day_bucket') >= %s))"
						for rel in elabels
					)
					node_count_branches = " + ".join(
						f'(SELECT COUNT(*) FROM "{self._graph_name}"."{lbl}" '
						f"WHERE ag_catalog.agtype_object_field_text(properties, 'project_id') = %s)"
						for lbl in vlabels
					)
					count_sql = f"SELECT ({node_count_branches}), ({edge_count_branches})"
					count_params = tuple(project_id_str for _ in vlabels) + exists_params
					cur.execute(count_sql, count_params)
					count_row = cur.fetchone()
					total_nodes = int(count_row[0] or 0) if count_row else 0
					total_edges = int(count_row[1] or 0) if count_row else 0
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
		cap = max(int(limit) * 3, 60)
		candidates: list[GraphSecondaryRecord] = []
		with self._open_age_connection() as conn:
			cutoff_day = self._resolve_cutoff_day(conn, project_id_str, ctx.days)
			with conn.cursor() as cur:
				for etype, (_col, label, rel) in SECONDARY_ENTITY_SPECS.items():
					is_merchant = etype == "MERCHANT_ID"
					cat_select = f", COALESCE({_sql_text('e', 'merchant_category')}, '') AS merchant_category" if is_merchant else ""
					cat_group = f", {_sql_text('e', 'merchant_category')}" if is_merchant else ""
					sql = f"""
					SELECT
						{_sql_text('e', 'id')} AS e_id
						{cat_select},
						SUM({_sql_int('r', 'tx_count')}) AS tx_count,
						SUM({_sql_int('r', 'flagged_tx_count')}) AS flagged_tx_count,
						COUNT(DISTINCT r.start_id) AS distinct_users,
						MAX({_sql_float('r', 'max_model_score')}) AS max_model_score
					FROM "{self._graph_name}"."{rel}" r
					JOIN "{self._graph_name}"."{label}" e
					  ON e.id = r.end_id
					 AND {_sql_text('e', 'project_id')} = %s
					WHERE {_sql_text('r', 'project_id')} = %s
					  AND {_sql_day_filter('r')}
					GROUP BY e.id, {_sql_text('e', 'id')}{cat_group}
					HAVING COUNT(DISTINCT r.start_id) >= 2 OR SUM({_sql_int('r', 'flagged_tx_count')}) > 0
					ORDER BY flagged_tx_count DESC, distinct_users DESC, max_model_score DESC
					LIMIT %s
					"""
					cur.execute(
						sql,
						(project_id_str, project_id_str, cutoff_day, cutoff_day, cap),
					)
					rows = cur.fetchall()
					for row in rows:
						if is_merchant:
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
		candidates.sort(
			key=lambda c: (-c.flagged_tx_count, -c.distinct_users, -c.max_model_score, -c.tx_count, c.id)
		)
		return candidates[:cap]

	def query_node(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> Optional[GraphUserRecord | GraphSecondaryRecord]:
		project_id_str = str(ctx.project_id)
		with self._open_age_connection() as conn:
			cutoff_day = self._resolve_cutoff_day(conn, project_id_str, ctx.days)
			with conn.cursor() as cur:
				if entity_type == "USER_ID":
					sql = f"""
					SELECT
						{_sql_text('ud', 'user_id')} AS uid,
						SUM({_sql_int('ud', 'tx_count')}) AS tx_count,
						SUM({_sql_int('ud', 'flagged_tx_count')}) AS flagged_tx_count,
						SUM({_sql_float('ud', 'total_amount')}) AS total_amount,
						MAX({_sql_float('ud', 'max_model_score')}) AS max_model_score
					FROM "{self._graph_name}"."UserDay" ud
					WHERE {_sql_text('ud', 'project_id')} = %s
					  AND {_sql_text('ud', 'user_id')} = %s
					  AND {_sql_day_filter('ud')}
					GROUP BY {_sql_text('ud', 'user_id')}
					"""
					cur.execute(sql, (project_id_str, entity_value, cutoff_day, cutoff_day))
					r = cur.fetchone()
					if not r or r[0] is None:
						return None
					return GraphUserRecord(
						id=_as_str(r[0]),
						tx_count=_as_int(r[1]),
						flagged_tx_count=_as_int(r[2]),
						total_amount=_as_float(r[3]),
						max_model_score=_as_float(r[4]),
					)

				_col, label, rel = SECONDARY_ENTITY_SPECS[entity_type]
				is_merchant = entity_type == "MERCHANT_ID"
				cat_select = f", COALESCE({_sql_text('e', 'merchant_category')}, '') AS merchant_category" if is_merchant else ""
				cat_group = f", {_sql_text('e', 'merchant_category')}" if is_merchant else ""
				sql = f"""
				SELECT
					{_sql_text('e', 'id')} AS e_id
					{cat_select},
					SUM({_sql_int('r', 'tx_count')}) AS tx_count,
					SUM({_sql_int('r', 'flagged_tx_count')}) AS flagged_tx_count,
					COUNT(DISTINCT r.start_id) AS distinct_users,
					MAX({_sql_float('r', 'max_model_score')}) AS max_model_score
				FROM "{self._graph_name}"."{label}" e
				JOIN "{self._graph_name}"."{rel}" r
				  ON r.end_id = e.id
				 AND {_sql_text('r', 'project_id')} = %s
				 AND {_sql_day_filter('r')}
				WHERE {_sql_text('e', 'project_id')} = %s
				  AND {_sql_text('e', 'id')} = %s
				GROUP BY e.id, {_sql_text('e', 'id')}{cat_group}
				"""
				cur.execute(
					sql,
					(project_id_str, cutoff_day, cutoff_day, project_id_str, entity_value),
				)
				r = cur.fetchone()
				if not r or r[0] is None:
					return None
				if is_merchant:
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
			with conn.cursor() as cur:
				for etype in allowed_types:
					_col, label, rel = SECONDARY_ENTITY_SPECS[etype]
					is_merchant = etype == "MERCHANT_ID"
					cat_select = f", {_sql_text('e', 'merchant_category')} AS merchant_category" if is_merchant else ""
					cat_proj = ", COALESCE(ue.merchant_category, '')" if is_merchant else ""
					cat_group = ", ue.merchant_category" if is_merchant else ""
					sql = f"""
					WITH user_edges AS (
						SELECT
							e.id AS eid,
							{_sql_text('e', 'id')} AS e_id
							{cat_select},
							SUM({_sql_int('r', 'tx_count')}) AS r_tx,
							SUM({_sql_int('r', 'flagged_tx_count')}) AS r_flg,
							SUM({_sql_float('r', 'total_amount')}) AS r_amt,
							MAX({_sql_float('r', 'max_model_score')}) AS r_score,
							COALESCE(MIN({_sql_text('r', 'first_tx_at')}), '') AS r_first,
							COALESCE(MAX({_sql_text('r', 'last_tx_at')}), '') AS r_last
						FROM "{self._graph_name}"."User" u
						JOIN "{self._graph_name}"."{rel}" r
						  ON r.start_id = u.id
						 AND {_sql_text('r', 'project_id')} = %s
						 AND {_sql_day_filter('r')}
						JOIN "{self._graph_name}"."{label}" e
						  ON e.id = r.end_id
						 AND {_sql_text('e', 'project_id')} = %s
						WHERE {_sql_text('u', 'project_id')} = %s
						  AND {_sql_text('u', 'id')} = %s
						GROUP BY e.id, e.properties
					)
					SELECT
						ue.e_id
						{cat_proj},
						COALESCE(SUM({_sql_int('r2', 'tx_count')}), 0),
						COALESCE(SUM({_sql_int('r2', 'flagged_tx_count')}), 0),
						COUNT(DISTINCT r2.start_id),
						COALESCE(MAX({_sql_float('r2', 'max_model_score')}), 0.0),
						ue.r_tx, ue.r_flg, ue.r_amt, ue.r_score, ue.r_first, ue.r_last
					FROM user_edges ue
					JOIN "{self._graph_name}"."{rel}" r2
					  ON r2.end_id = ue.eid
					 AND {_sql_text('r2', 'project_id')} = %s
					 AND {_sql_day_filter('r2')}
					GROUP BY ue.eid, ue.e_id{cat_group}, ue.r_tx, ue.r_flg, ue.r_amt, ue.r_score, ue.r_first, ue.r_last
					"""
					cur.execute(
						sql,
						(
							project_id_str, cutoff_day, cutoff_day,
							project_id_str,
							project_id_str, user_id,
							project_id_str, cutoff_day, cutoff_day,
						),
					)
					rows = cur.fetchall()
					for row in rows:
						eid = _as_str(row[0])
						if is_merchant:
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
			sql = f"""
			WITH edge_users AS (
				SELECT
					{_sql_text('u', 'id')} AS uid,
					SUM({_sql_int('r', 'tx_count')}) AS r_tx,
					SUM({_sql_int('r', 'flagged_tx_count')}) AS r_flg,
					SUM({_sql_float('r', 'total_amount')}) AS r_amt,
					MAX({_sql_float('r', 'max_model_score')}) AS r_score,
					COALESCE(MIN({_sql_text('r', 'first_tx_at')}), '') AS r_first,
					COALESCE(MAX({_sql_text('r', 'last_tx_at')}), '') AS r_last
				FROM "{self._graph_name}"."{label}" e
				JOIN "{self._graph_name}"."{rel}" r
				  ON r.end_id = e.id
				 AND {_sql_text('r', 'project_id')} = %s
				 AND {_sql_day_filter('r')}
				JOIN "{self._graph_name}"."User" u ON u.id = r.start_id
				WHERE {_sql_text('e', 'project_id')} = %s
				  AND {_sql_text('e', 'id')} = %s
				GROUP BY 1
			)
			SELECT
				eu.uid,
				COALESCE(SUM({_sql_int('ud', 'tx_count')}), 0),
				COALESCE(SUM({_sql_int('ud', 'flagged_tx_count')}), 0),
				COALESCE(SUM({_sql_float('ud', 'total_amount')}), 0.0),
				COALESCE(MAX({_sql_float('ud', 'max_model_score')}), 0.0),
				eu.r_tx, eu.r_flg, eu.r_amt, eu.r_score, eu.r_first, eu.r_last
			FROM edge_users eu
			LEFT JOIN "{self._graph_name}"."UserDay" ud
			  ON {_sql_text('ud', 'project_id')} = %s
			 AND {_sql_text('ud', 'user_id')} = eu.uid
			 AND {_sql_day_filter('ud')}
			GROUP BY eu.uid, eu.r_tx, eu.r_flg, eu.r_amt, eu.r_score, eu.r_first, eu.r_last
			"""
			with conn.cursor() as cur:
				cur.execute(
					sql,
					(
						project_id_str, cutoff_day, cutoff_day,
						project_id_str, entity_value,
						project_id_str, cutoff_day, cutoff_day,
					),
				)
				rows = cur.fetchall()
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
			sql = f"""
			WITH edge_users AS (
				SELECT
					{_sql_text('u', 'id')} AS uid,
					SUM({_sql_int('r', 'flagged_tx_count')}) AS r_flg
				FROM "{self._graph_name}"."{label}" e
				JOIN "{self._graph_name}"."{rel}" r
				  ON r.end_id = e.id
				 AND {_sql_text('r', 'project_id')} = %s
				 AND {_sql_day_filter('r')}
				JOIN "{self._graph_name}"."User" u ON u.id = r.start_id
				WHERE {_sql_text('e', 'project_id')} = %s
				  AND {_sql_text('e', 'id')} = %s
				GROUP BY 1
			)
			SELECT
				eu.uid,
				COALESCE(SUM({_sql_int('ud', 'flagged_tx_count')}), 0) AS u_flg,
				eu.r_flg
			FROM edge_users eu
			LEFT JOIN "{self._graph_name}"."UserDay" ud
			  ON {_sql_text('ud', 'project_id')} = %s
			 AND {_sql_text('ud', 'user_id')} = eu.uid
			 AND {_sql_day_filter('ud')}
			GROUP BY eu.uid, eu.r_flg
			"""
			with conn.cursor() as cur:
				cur.execute(
					sql,
					(
						project_id_str, cutoff_day, cutoff_day,
						project_id_str, entity_value,
						project_id_str, cutoff_day, cutoff_day,
					),
				)
				rows = cur.fetchall()
		return [
			GraphUserRiskBrief(
				user_id=_as_str(row[0]),
				user_flagged_tx_count=_as_int(row[1]),
				edge_flagged_tx_count=_as_int(row[2]),
			)
			for row in rows
		]
