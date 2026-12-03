"""Embedded in-memory LadybugDB Graph Engine adapter using PyArrow (0 pandas) (ISS-066 / P-04 / INV-016)."""
from collections import OrderedDict
from dataclasses import dataclass
import threading
import time
from typing import Any, Optional, Sequence
from uuid import UUID

import ladybug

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
from usfds_infra.graph.fact_source import DuckDBGraphFactSource


@dataclass
class _GraphCacheEntry:
	db: Optional[ladybug.Database]
	available: bool
	message: Optional[str]
	total_nodes: int
	total_edges: int
	built_at: float
	source_fingerprint: tuple[Any, ...]


class LadybugGraphEngine(IGraphEngineProvider):
	"""On-demand in-memory LadybugDB (:memory:) adapter with LRU + TTL cache (0 pandas)."""

	def __init__(
		self,
		fact_source: DuckDBGraphFactSource,
		cache_max_entries: int = 4,
		cache_ttl_seconds: int = 600,
		buffer_pool_mb: int = 256,
		super_node_degree_threshold: int = 50,
	):
		self.fact_source = fact_source
		self.cache_max_entries = max(1, int(cache_max_entries))
		self.cache_ttl_seconds = max(1, int(cache_ttl_seconds))
		self.buffer_pool_mb = max(32, int(buffer_pool_mb))
		self.super_node_degree_threshold = max(1, int(super_node_degree_threshold))
		self._lock = threading.RLock()
		self._cache: OrderedDict[tuple[str, tuple[Any, ...], int], _GraphCacheEntry] = OrderedDict()
		self.cache_hits = 0
		self.cache_builds = 0

	@property
	def engine_id(self) -> str:
		return "ladybug"

	@property
	def display_name(self) -> str:
		return "LadybugDB (In-Memory)"

	@property
	def requires_sync(self) -> bool:
		return False

	def is_available(self) -> tuple[bool, Optional[str]]:
		return True, None

	def health_check(self) -> GraphEngineStatus:
		ok, reason = self.is_available()
		return GraphEngineStatus(
			engine_id=self.engine_id,
			display_name=self.display_name,
			requires_sync=self.requires_sync,
			available=ok,
			unavailable_reason=reason,
			graph_name=":memory:",
		)

	def ensure_schema(self) -> None:
		return None

	def sync_batch(self, batch: GraphSyncBatch) -> GraphSyncStats:
		return GraphSyncStats(nodes_synced=0, edges_synced=0)

	def purge_project(self, project_id: UUID) -> None:
		pid = str(project_id)
		with self._lock:
			stale_keys = [key for key in self._cache if key[0] == pid]
			for key in stale_keys:
				self._cache.pop(key, None)

	def _build_entry(self, ctx: GraphQueryContext, fingerprint: tuple[Any, ...]) -> _GraphCacheEntry:
		available, message, user_table, sec_tables, rel_tables = self.fact_source.extract_window_arrow_tables(
			ctx.jobs, ctx.days, ctx.artifact_path
		)
		if not available or user_table is None:
			return _GraphCacheEntry(
				db=None,
				available=False,
				message=message,
				total_nodes=0,
				total_edges=0,
				built_at=time.monotonic(),
				source_fingerprint=fingerprint,
			)

		db = ladybug.Database(":memory:", buffer_pool_size=self.buffer_pool_mb * 1024 * 1024)
		lconn = ladybug.Connection(db)
		try:
			lconn.execute(
				"CREATE NODE TABLE User("
				"id STRING, tx_count INT64, flagged_tx_count INT64, "
				"total_amount DOUBLE, max_model_score DOUBLE, first_tx_at STRING, last_tx_at STRING, "
				"PRIMARY KEY (id))"
			)
			lconn.execute(
				"CREATE NODE TABLE Device("
				"id STRING, tx_count INT64, flagged_tx_count INT64, distinct_users INT64, max_model_score DOUBLE, "
				"PRIMARY KEY (id))"
			)
			lconn.execute(
				"CREATE NODE TABLE IpAddress("
				"id STRING, tx_count INT64, flagged_tx_count INT64, distinct_users INT64, max_model_score DOUBLE, "
				"PRIMARY KEY (id))"
			)
			lconn.execute(
				"CREATE NODE TABLE Card("
				"id STRING, tx_count INT64, flagged_tx_count INT64, distinct_users INT64, max_model_score DOUBLE, "
				"PRIMARY KEY (id))"
			)
			lconn.execute(
				"CREATE NODE TABLE Merchant("
				"id STRING, merchant_category STRING, tx_count INT64, flagged_tx_count INT64, distinct_users INT64, max_model_score DOUBLE, "
				"PRIMARY KEY (id))"
			)
			for _col, node_table, rel_table in SECONDARY_ENTITY_SPECS.values():
				lconn.execute(
					f"CREATE REL TABLE {rel_table}("
					f"FROM User TO {node_table}, "
					"tx_count INT64, flagged_tx_count INT64, total_amount DOUBLE, "
					"max_model_score DOUBLE, first_tx_at STRING, last_tx_at STRING)"
				)

			if user_table.num_rows > 0:
				lconn.execute("COPY User FROM user_table")

			total_nodes = int(user_table.num_rows)
			total_edges = 0
			for etype, (_col, node_table, rel_table) in SECONDARY_ENTITY_SPECS.items():
				sec_table = sec_tables[etype]
				if sec_table.num_rows > 0:
					lconn.execute(f"COPY {node_table} FROM sec_table")
					total_nodes += int(sec_table.num_rows)
				rel_table_arrow = rel_tables[rel_table]
				if rel_table_arrow.num_rows > 0:
					lconn.execute(f"COPY {rel_table} FROM rel_table_arrow")
					total_edges += int(rel_table_arrow.num_rows)
		finally:
			lconn.close()

		return _GraphCacheEntry(
			db=db,
			available=True,
			message=None,
			total_nodes=total_nodes,
			total_edges=total_edges,
			built_at=time.monotonic(),
			source_fingerprint=fingerprint,
		)

	def _get_or_build_entry(self, ctx: GraphQueryContext) -> _GraphCacheEntry:
		fingerprint = self.fact_source.source_fingerprint_tuple(ctx.jobs, ctx.artifact_path)
		key = (str(ctx.project_id), fingerprint, int(ctx.days))
		now = time.monotonic()
		with self._lock:
			existing = self._cache.get(key)
			if existing is not None:
				if (now - existing.built_at) <= self.cache_ttl_seconds:
					self._cache.move_to_end(key)
					self.cache_hits += 1
					return existing
				self._cache.pop(key, None)

			entry = self._build_entry(ctx, fingerprint)
			self.cache_builds += 1
			if len(self._cache) >= self.cache_max_entries:
				self._cache.popitem(last=False)
			self._cache[key] = entry
			return entry

	def _get_cached_db(self, ctx: GraphQueryContext) -> Optional[ladybug.Database]:
		fingerprint = self.fact_source.source_fingerprint_tuple(ctx.jobs, ctx.artifact_path)
		key = (str(ctx.project_id), fingerprint, int(ctx.days))
		with self._lock:
			existing = self._cache.get(key)
			if existing is not None and (time.monotonic() - existing.built_at) <= self.cache_ttl_seconds:
				return existing.db
		entry = self._get_or_build_entry(ctx)
		return entry.db

	def prepare_query(self, ctx: GraphQueryContext) -> GraphSnapshotInfo:
		entry = self._get_or_build_entry(ctx)
		return GraphSnapshotInfo(
			available=entry.available and entry.db is not None,
			message=entry.message,
			total_nodes=entry.total_nodes,
			total_edges=entry.total_edges,
		)

	def query_hub_candidates(self, ctx: GraphQueryContext, limit: int) -> list[GraphSecondaryRecord]:
		db = self._get_cached_db(ctx)
		if db is None:
			return []
		candidates: list[GraphSecondaryRecord] = []
		lconn = ladybug.Connection(db)
		try:
			for etype, (_col, table, _rel) in SECONDARY_ENTITY_SPECS.items():
				if etype == "MERCHANT_ID":
					rows = lconn.execute(
						f"MATCH (e:{table}) WHERE e.distinct_users >= 2 OR e.flagged_tx_count > 0 "
						"RETURN e.id, e.merchant_category, e.tx_count, e.flagged_tx_count, e.distinct_users, e.max_model_score"
					).get_all()
					for row in rows:
						candidates.append(
							GraphSecondaryRecord(
								entity_type=etype,
								id=str(row[0]),
								merchant_category=str(row[1]) if row[1] else None,
								tx_count=int(row[2]),
								flagged_tx_count=int(row[3]),
								distinct_users=int(row[4]),
								max_model_score=float(row[5]),
							)
						)
				else:
					rows = lconn.execute(
						f"MATCH (e:{table}) WHERE e.distinct_users >= 2 OR e.flagged_tx_count > 0 "
						"RETURN e.id, e.tx_count, e.flagged_tx_count, e.distinct_users, e.max_model_score"
					).get_all()
					for row in rows:
						candidates.append(
							GraphSecondaryRecord(
								entity_type=etype,
								id=str(row[0]),
								tx_count=int(row[1]),
								flagged_tx_count=int(row[2]),
								distinct_users=int(row[3]),
								max_model_score=float(row[4]),
							)
						)
		finally:
			lconn.close()
		return candidates

	def query_node(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> Optional[GraphUserRecord | GraphSecondaryRecord]:
		db = self._get_cached_db(ctx)
		if db is None:
			return None
		lconn = ladybug.Connection(db)
		try:
			if entity_type == "USER_ID":
				rows = lconn.execute(
					"MATCH (u:User {id: $id}) "
					"RETURN u.id, u.tx_count, u.flagged_tx_count, u.total_amount, u.max_model_score",
					{"id": entity_value},
				).get_all()
				if not rows:
					return None
				r = rows[0]
				return GraphUserRecord(
					id=str(r[0]),
					tx_count=int(r[1]),
					flagged_tx_count=int(r[2]),
					total_amount=float(r[3]),
					max_model_score=float(r[4]),
				)

			_col, table, _rel = SECONDARY_ENTITY_SPECS[entity_type]
			if entity_type == "MERCHANT_ID":
				rows = lconn.execute(
					f"MATCH (e:{table} {{id: $id}}) "
					"RETURN e.id, e.merchant_category, e.tx_count, e.flagged_tx_count, e.distinct_users, e.max_model_score",
					{"id": entity_value},
				).get_all()
				if not rows:
					return None
				r = rows[0]
				return GraphSecondaryRecord(
					entity_type=entity_type,
					id=str(r[0]),
					merchant_category=str(r[1]) if r[1] else None,
					tx_count=int(r[2]),
					flagged_tx_count=int(r[3]),
					distinct_users=int(r[4]),
					max_model_score=float(r[5]),
				)

			rows = lconn.execute(
				f"MATCH (e:{table} {{id: $id}}) "
				"RETURN e.id, e.tx_count, e.flagged_tx_count, e.distinct_users, e.max_model_score",
				{"id": entity_value},
			).get_all()
			if not rows:
				return None
			r = rows[0]
			return GraphSecondaryRecord(
				entity_type=entity_type,
				id=str(r[0]),
				tx_count=int(r[1]),
				flagged_tx_count=int(r[2]),
				distinct_users=int(r[3]),
				max_model_score=float(r[4]),
			)
		finally:
			lconn.close()

	def query_1hop_from_user(
		self,
		ctx: GraphQueryContext,
		user_id: str,
		allowed_types: Sequence[str],
	) -> tuple[list[GraphSecondaryRecord], list[GraphEdgeRecord]]:
		db = self._get_cached_db(ctx)
		if db is None:
			return [], []
		nodes: list[GraphSecondaryRecord] = []
		edges: list[GraphEdgeRecord] = []
		lconn = ladybug.Connection(db)
		try:
			for etype in allowed_types:
				_col, table, rel = SECONDARY_ENTITY_SPECS[etype]
				if etype == "MERCHANT_ID":
					rows = lconn.execute(
						f"MATCH (u:User {{id: $id}})-[r:{rel}]->(e:{table}) "
						"RETURN e.id, e.merchant_category, e.tx_count, e.flagged_tx_count, e.distinct_users, e.max_model_score, "
						"r.tx_count, r.flagged_tx_count, r.total_amount, r.max_model_score, r.first_tx_at, r.last_tx_at",
						{"id": user_id},
					).get_all()
					for row in rows:
						nodes.append(
							GraphSecondaryRecord(
								entity_type=etype,
								id=str(row[0]),
								merchant_category=str(row[1]) if row[1] else None,
								tx_count=int(row[2]),
								flagged_tx_count=int(row[3]),
								distinct_users=int(row[4]),
								max_model_score=float(row[5]),
							)
						)
						edges.append(
							GraphEdgeRecord(
								user_id=user_id,
								entity_type=etype,
								entity_value=str(row[0]),
								rel_type=rel,
								tx_count=int(row[6]),
								flagged_tx_count=int(row[7]),
								total_amount=float(row[8]),
								max_model_score=float(row[9]),
								first_tx_at=str(row[10]),
								last_tx_at=str(row[11]),
							)
						)
				else:
					rows = lconn.execute(
						f"MATCH (u:User {{id: $id}})-[r:{rel}]->(e:{table}) "
						"RETURN e.id, e.tx_count, e.flagged_tx_count, e.distinct_users, e.max_model_score, "
						"r.tx_count, r.flagged_tx_count, r.total_amount, r.max_model_score, r.first_tx_at, r.last_tx_at",
						{"id": user_id},
					).get_all()
					for row in rows:
						nodes.append(
							GraphSecondaryRecord(
								entity_type=etype,
								id=str(row[0]),
								tx_count=int(row[1]),
								flagged_tx_count=int(row[2]),
								distinct_users=int(row[3]),
								max_model_score=float(row[4]),
							)
						)
						edges.append(
							GraphEdgeRecord(
								user_id=user_id,
								entity_type=etype,
								entity_value=str(row[0]),
								rel_type=rel,
								tx_count=int(row[5]),
								flagged_tx_count=int(row[6]),
								total_amount=float(row[7]),
								max_model_score=float(row[8]),
								first_tx_at=str(row[9]),
								last_tx_at=str(row[10]),
							)
						)
		finally:
			lconn.close()
		return nodes, edges

	def query_1hop_from_secondary(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> tuple[list[GraphUserRecord], list[GraphEdgeRecord]]:
		db = self._get_cached_db(ctx)
		if db is None:
			return [], []
		_col, table, rel = SECONDARY_ENTITY_SPECS[entity_type]
		nodes: list[GraphUserRecord] = []
		edges: list[GraphEdgeRecord] = []
		lconn = ladybug.Connection(db)
		try:
			rows = lconn.execute(
				f"MATCH (u:User)-[r:{rel}]->(e:{table} {{id: $id}}) "
				"RETURN u.id, u.tx_count, u.flagged_tx_count, u.total_amount, u.max_model_score, "
				"r.tx_count, r.flagged_tx_count, r.total_amount, r.max_model_score, r.first_tx_at, r.last_tx_at",
				{"id": entity_value},
			).get_all()
			for row in rows:
				uid = str(row[0])
				nodes.append(
					GraphUserRecord(
						id=uid,
						tx_count=int(row[1]),
						flagged_tx_count=int(row[2]),
						total_amount=float(row[3]),
						max_model_score=float(row[4]),
					)
				)
				edges.append(
					GraphEdgeRecord(
						user_id=uid,
						entity_type=entity_type,
						entity_value=entity_value,
						rel_type=rel,
						tx_count=int(row[5]),
						flagged_tx_count=int(row[6]),
						total_amount=float(row[7]),
						max_model_score=float(row[8]),
						first_tx_at=str(row[9]),
						last_tx_at=str(row[10]),
					)
				)
		finally:
			lconn.close()
		return nodes, edges

	def query_secondary_users_risk(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> list[GraphUserRiskBrief]:
		db = self._get_cached_db(ctx)
		if db is None:
			return []
		_col, table, rel = SECONDARY_ENTITY_SPECS[entity_type]
		lconn = ladybug.Connection(db)
		try:
			rows = lconn.execute(
				f"MATCH (u:User)-[r:{rel}]->(e:{table} {{id: $id}}) "
				"RETURN u.id, u.flagged_tx_count, r.flagged_tx_count",
				{"id": entity_value},
			).get_all()
			return [
				GraphUserRiskBrief(
					user_id=str(uid),
					user_flagged_tx_count=int(u_flg),
					edge_flagged_tx_count=int(r_flg),
				)
				for uid, u_flg, r_flg in rows
			]
		finally:
			lconn.close()
