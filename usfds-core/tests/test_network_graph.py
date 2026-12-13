"""ISS-066 / SUC-19: Engine-agnostic NetworkGraphService, GraphEngineRegistry & GraphSyncService tests."""
from datetime import datetime, timezone
from typing import Any, Optional, Sequence
from uuid import UUID, uuid4

import pytest

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, GraphSyncStatus
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.repositories.base_graph_sync_repo import IGraphSyncRepository
from usfds_core.services.investigation.graph_ports import (
	GraphEdgeRecord,
	GraphEngineRegistry,
	GraphEngineStatus,
	GraphQueryContext,
	GraphSecondaryRecord,
	GraphSnapshotInfo,
	GraphSyncBatch,
	GraphSyncStats,
	GraphUserRecord,
	GraphUserRiskBrief,
	IGraphEngineProvider,
	IGraphFactSource,
)
from usfds_core.services.investigation.graph_sync_service import GraphSyncService
from usfds_core.services.investigation.network_graph import (
	LiveRiskOverlay,
	NetworkGraphService,
)


class _FakeGraphEngine(IGraphEngineProvider):
	def __init__(
		self,
		engine_id: str = "fake",
		display_name: str = "Fake Engine",
		requires_sync: bool = False,
		available: bool = True,
		unavailable_reason: Optional[str] = None,
	):
		self._engine_id = engine_id
		self._display_name = display_name
		self._requires_sync = requires_sync
		self._available = available
		self._unavailable_reason = unavailable_reason
		self.users: dict[str, GraphUserRecord] = {}
		self.secondaries: dict[tuple[str, str], GraphSecondaryRecord] = {}
		self.edges: list[GraphEdgeRecord] = []
		self.synced_batches: list[GraphSyncBatch] = []
		self.purged_projects: list[UUID] = []
		self.schema_ensured = False

	@property
	def engine_id(self) -> str:
		return self._engine_id

	@property
	def display_name(self) -> str:
		return self._display_name

	@property
	def requires_sync(self) -> bool:
		return self._requires_sync

	def is_available(self) -> tuple[bool, Optional[str]]:
		return self._available, self._unavailable_reason

	def health_check(self) -> GraphEngineStatus:
		ok, reason = self.is_available()
		return GraphEngineStatus(
			engine_id=self._engine_id,
			display_name=self._display_name,
			requires_sync=self._requires_sync,
			available=ok,
			unavailable_reason=reason,
		)

	def ensure_schema(self) -> None:
		self.schema_ensured = True

	def sync_batch(self, batch: GraphSyncBatch) -> GraphSyncStats:
		self.synced_batches.append(batch)
		nodes = len(batch.users) + sum(len(v) for v in batch.secondary_nodes.values())
		edges = len(batch.edges)
		return GraphSyncStats(nodes_synced=nodes, edges_synced=edges)

	def purge_project(self, project_id: UUID) -> None:
		self.purged_projects.append(project_id)

	def prepare_query(self, ctx: GraphQueryContext) -> GraphSnapshotInfo:
		if not self.secondaries:
			return GraphSnapshotInfo(available=False, message="No secondary entities", total_nodes=0, total_edges=0)
		return GraphSnapshotInfo(
			available=True,
			message=None,
			total_nodes=len(self.users) + len(self.secondaries),
			total_edges=len(self.edges),
		)

	def query_hub_candidates(self, ctx: GraphQueryContext, limit: int) -> list[GraphSecondaryRecord]:
		return [
			rec for rec in self.secondaries.values()
			if rec.distinct_users >= 2 or rec.flagged_tx_count > 0
		]

	def query_node(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> Optional[GraphUserRecord | GraphSecondaryRecord]:
		if entity_type == "USER_ID":
			return self.users.get(entity_value)
		return self.secondaries.get((entity_type, entity_value))

	def query_1hop_from_user(
		self,
		ctx: GraphQueryContext,
		user_id: str,
		allowed_types: Sequence[str],
	) -> tuple[list[GraphSecondaryRecord], list[GraphEdgeRecord]]:
		allowed = set(allowed_types)
		edges = [e for e in self.edges if e.user_id == user_id and e.entity_type in allowed]
		nodes = [
			self.secondaries[(e.entity_type, e.entity_value)]
			for e in edges
			if (e.entity_type, e.entity_value) in self.secondaries
		]
		return nodes, edges

	def query_1hop_from_secondary(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> tuple[list[GraphUserRecord], list[GraphEdgeRecord]]:
		edges = [e for e in self.edges if e.entity_type == entity_type and e.entity_value == entity_value]
		nodes = [self.users[e.user_id] for e in edges if e.user_id in self.users]
		return nodes, edges

	def query_secondary_users_risk(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> list[GraphUserRiskBrief]:
		result: list[GraphUserRiskBrief] = []
		for e in self.edges:
			if e.entity_type == entity_type and e.entity_value == entity_value:
				user = self.users.get(e.user_id)
				result.append(
					GraphUserRiskBrief(
						user_id=e.user_id,
						user_flagged_tx_count=user.flagged_tx_count if user else 0,
						edge_flagged_tx_count=e.flagged_tx_count,
					)
				)
		return result


class _FakeFactSource(IGraphFactSource):
	def __init__(self):
		self.synced_missing_calls = 0
		self.extract_calls: list[tuple[UUID, Optional[UUID]]] = []
		self.edge_tx_rows: list[dict[str, Any]] = []

	def sync_missing_jobs(self, jobs: Sequence[DetectionJob]) -> None:
		self.synced_missing_calls += 1

	def extract_sync_batch(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		target_job_id: Optional[UUID] = None,
		artifact_path: Optional[str] = None,
		days: int = 0,
	) -> GraphSyncBatch:
		self.extract_calls.append((project_id, target_job_id))
		uid = f"U-{target_job_id}" if target_job_id else "U-ALL"
		return GraphSyncBatch(
			project_id=project_id,
			users=[GraphUserRecord(id=uid, tx_count=2, flagged_tx_count=1, total_amount=100.0, max_model_score=0.8)],
			secondary_nodes={
				"DEVICE_ID": [
					GraphSecondaryRecord(
						entity_type="DEVICE_ID",
						id="DEV-1",
						tx_count=2,
						flagged_tx_count=1,
						distinct_users=1,
						max_model_score=0.8,
					)
				]
			},
			edges=[
				GraphEdgeRecord(
					user_id=uid,
					entity_type="DEVICE_ID",
					entity_value="DEV-1",
					rel_type="USED_DEVICE",
					tx_count=2,
					flagged_tx_count=1,
					total_amount=100.0,
					max_model_score=0.8,
					first_tx_at="2026-11-10T10:00:00+00:00",
					last_tx_at="2026-11-10T10:05:00+00:00",
					day_bucket="2026-11-10",
				)
			],
			source_fingerprint=f"fp:{target_job_id or 'full'}",
			has_secondary_entities=True,
		)

	def query_edge_transactions(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		user_id: str,
		entity_type: str,
		entity_value: str,
		days: int = 90,
		limit: int = 100,
		artifact_path: Optional[str] = None,
	) -> tuple[bool, Optional[str], int, list[dict[str, Any]]]:
		return True, None, len(self.edge_tx_rows), list(self.edge_tx_rows[:limit])


class _FakeSyncRepo(IGraphSyncRepository):
	def __init__(self):
		self._records: dict[tuple[UUID, str, UUID], GraphSyncRecord] = {}

	def get_by_key(self, project_id: UUID, engine_id: str, detection_job_id: UUID) -> Optional[GraphSyncRecord]:
		return self._records.get((project_id, engine_id, detection_job_id))

	def list_by_project(self, project_id: UUID, engine_id: Optional[str] = None) -> list[GraphSyncRecord]:
		return [
			rec for rec in self._records.values()
			if rec.project_id == project_id and (engine_id is None or rec.engine_id == engine_id)
		]

	def list_by_engine(self, engine_id: str) -> list[GraphSyncRecord]:
		return [rec for rec in self._records.values() if rec.engine_id == engine_id]

	def fail_stale_syncing(self, engine_id: str, older_than: datetime, error_message: str) -> int:
		cnt = 0
		for rec in self._records.values():
			if rec.engine_id == engine_id and rec.status == GraphSyncStatus.SYNCING and rec.updated_at < older_than:
				rec.status = GraphSyncStatus.FAILED
				rec.error_message = error_message
				cnt += 1
		return cnt

	def upsert(self, record: GraphSyncRecord) -> GraphSyncRecord:
		key = (record.project_id, record.engine_id, record.detection_job_id)
		existing = self._records.get(key)
		if existing is not None:
			record.sync_id = existing.sync_id
			record.created_at = existing.created_at
		self._records[key] = record
		return record

	def delete_by_project(self, project_id: UUID, engine_id: Optional[str] = None) -> int:
		keys = [
			k for k in self._records
			if k[0] == project_id and (engine_id is None or k[1] == engine_id)
		]
		for k in keys:
			del self._records[k]
		return len(keys)


def test_graph_engine_registry_resolves_registered_and_rejects_unknown():
	"""ISS-066 / P-02: GraphEngineRegistry resolves registered engines case-insensitively and rejects unknown IDs."""
	registry = GraphEngineRegistry()
	eng_a = _FakeGraphEngine(engine_id="ladybug", display_name="LadybugDB")
	eng_b = _FakeGraphEngine(engine_id="apache_age", display_name="PostgreSQL Apache AGE", requires_sync=True)
	registry.register(eng_a)
	registry.register(eng_b)

	assert registry.get("ladybug") is eng_a
	assert registry.get("APACHE_AGE") is eng_b
	assert registry.get("unknown") is None
	assert registry.resolve("apache_age") is eng_b
	assert len(registry.list_engines()) == 2

	with pytest.raises(ValueError, match="unknown"):
		registry.resolve("unknown")


def test_network_graph_service_applies_live_overlay_and_patterns_independently_of_engine():
	"""ISS-066 / SUC-19: NetworkGraphService computes LiveRiskOverlay, patterns, super-node and caps via IGraphEngineProvider."""
	engine = _FakeGraphEngine(engine_id="fake")
	fact_source = _FakeFactSource()
	project_id = uuid4()

	# Seed 65 users connected to MERCH-SUPER (super-node degree > 50) + DEV-HUB (2 users, 1 blacklisted) + MERCH-RING (3 flagged users)
	for i in range(65):
		uid = f"U-{i:03d}"
		flagged = 1 if i < 5 else 0
		score = 0.9 if i < 5 else 0.1 + i * 0.001
		engine.users[uid] = GraphUserRecord(
			id=uid,
			tx_count=1,
			flagged_tx_count=flagged,
			total_amount=200.0,
			max_model_score=score,
		)
		engine.edges.append(
			GraphEdgeRecord(
				user_id=uid,
				entity_type="MERCHANT_ID",
				entity_value="MERCH-SUPER",
				rel_type="TRANSACTED_AT",
				tx_count=1,
				flagged_tx_count=flagged,
				total_amount=200.0,
				max_model_score=score,
			)
		)

	engine.secondaries[("MERCHANT_ID", "MERCH-SUPER")] = GraphSecondaryRecord(
		entity_type="MERCHANT_ID",
		id="MERCH-SUPER",
		tx_count=65,
		flagged_tx_count=5,
		distinct_users=65,
		max_model_score=0.9,
		merchant_category="RETAIL",
	)
	engine.secondaries[("DEVICE_ID", "DEV-HUB")] = GraphSecondaryRecord(
		entity_type="DEVICE_ID",
		id="DEV-HUB",
		tx_count=2,
		flagged_tx_count=0,
		distinct_users=2,
		max_model_score=0.4,
	)
	for uid in ("U-000", "U-064"):
		engine.edges.append(
			GraphEdgeRecord(
				user_id=uid,
				entity_type="DEVICE_ID",
				entity_value="DEV-HUB",
				rel_type="USED_DEVICE",
				tx_count=1,
				flagged_tx_count=0,
				total_amount=50.0,
				max_model_score=0.4,
			)
		)

	engine.secondaries[("MERCHANT_ID", "MERCH-RING")] = GraphSecondaryRecord(
		entity_type="MERCHANT_ID",
		id="MERCH-RING",
		tx_count=3,
		flagged_tx_count=3,
		distinct_users=3,
		max_model_score=0.9,
		merchant_category="CRYPTO",
	)
	for uid in ("U-000", "U-001", "U-002"):
		engine.edges.append(
			GraphEdgeRecord(
				user_id=uid,
				entity_type="MERCHANT_ID",
				entity_value="MERCH-RING",
				rel_type="TRANSACTED_AT",
				tx_count=1,
				flagged_tx_count=1,
				total_amount=500.0,
				max_model_score=0.9,
			)
		)

	overlay = LiveRiskOverlay(
		blacklisted={("USER_ID", "U-064")},
		open_case_counts={"U-063": 1},
		resolved_fraud_counts={"U-000": 1},
		user_case_ids={"U-063": ["case-63"]},
		event_case_ids={"EV-1": "case-ev-1"},
	)
	service = NetworkGraphService(engine=engine, fact_source=fact_source, super_node_degree_threshold=50)

	# 1. list_hubs detects both DEVICE_IP_CARD_HUB (via live blacklist overlay on U-064!) and MERCHANT_RING
	hubs = service.list_hubs(project_id, [], overlay=overlay, days=90, limit=20)
	assert hubs["available"] is True
	hub_by_id = {h["id"]: h for h in hubs["hubs"]}
	assert hub_by_id["DEVICE_ID:DEV-HUB"]["pattern_type"] == "DEVICE_IP_CARD_HUB"
	assert hub_by_id["MERCHANT_ID:MERCH-RING"]["pattern_type"] == "MERCHANT_RING"
	assert hub_by_id["MERCHANT_ID:MERCH-SUPER"]["is_super_node"] is True

	# 2. get_subgraph applies live overlay, hides super nodes when requested, detects patterns
	sub = service.get_subgraph(
		project_id,
		[],
		"USER_ID",
		"U-000",
		overlay=overlay,
		hops=2,
		hide_super_nodes=True,
	)
	assert sub["available"] is True
	nodes_by_id = {n["id"]: n for n in sub["nodes"]}
	assert "MERCHANT_ID:MERCH-SUPER" not in nodes_by_id
	assert nodes_by_id["USER_ID:U-000"]["risk_status"] == "CRITICAL"
	assert nodes_by_id["USER_ID:U-064"]["risk_status"] == "CRITICAL"
	assert nodes_by_id["USER_ID:U-064"]["is_blacklisted"] is True
	pattern_pairs = {(p["pattern_type"], p["node_id"]) for p in sub["patterns"]}
	assert ("DEVICE_IP_CARD_HUB", "DEVICE_ID:DEV-HUB") in pattern_pairs
	assert ("MERCHANT_RING", "MERCHANT_ID:MERCH-RING") in pattern_pairs

	# 3. expand_node caps at Top 50 and enforces 200-node canvas limit
	expanded = service.expand_node(
		project_id,
		[],
		"MERCHANT_ID",
		"MERCH-SUPER",
		existing_node_ids=["MERCHANT_ID:MERCH-SUPER"],
		overlay=overlay,
	)
	assert len(expanded["added_nodes"]) == 50
	assert expanded["truncated_neighbors"] is True
	added_ids = {n["id"] for n in expanded["added_nodes"]}
	assert "USER_ID:U-064" in added_ids
	assert "USER_ID:U-063" in added_ids

	existing_195 = ["MERCHANT_ID:MERCH-SUPER"] + [f"USER_ID:DUMMY-{i}" for i in range(194)]
	capped = service.expand_node(
		project_id,
		[],
		"MERCHANT_ID",
		"MERCH-SUPER",
		existing_node_ids=existing_195,
		overlay=overlay,
	)
	assert len(capped["added_nodes"]) == 5
	assert capped["canvas_limit_reached"] is True


def test_graph_sync_service_incremental_and_full_rebuild_updates_sync_state():
	"""ISS-066: GraphSyncService syncs only unsynced jobs in incremental mode, purges and resyncs all in full_rebuild."""
	project_id = uuid4()
	now = datetime(2026, 11, 30, tzinfo=timezone.utc)
	job1 = DetectionJob(
		job_id=uuid4(),
		project_id=project_id,
		job_name="scan-1",
		output_path="datasets/p/j1.parquet",
		score_threshold=0.5,
		status=DetectionJobStatus.COMPLETED,
		created_at=now,
	)
	job2 = DetectionJob(
		job_id=uuid4(),
		project_id=project_id,
		job_name="scan-2",
		output_path="datasets/p/j2.parquet",
		score_threshold=0.5,
		status=DetectionJobStatus.COMPLETED,
		created_at=now,
	)

	engine = _FakeGraphEngine(engine_id="apache_age", display_name="PostgreSQL Apache AGE", requires_sync=True)
	fact_source = _FakeFactSource()
	sync_repo = _FakeSyncRepo()
	sync_service = GraphSyncService(engine=engine, fact_source=fact_source, sync_repo=sync_repo)

	# First incremental sync with only job1
	res1 = sync_service.sync_project(project_id, [job1], mode="incremental")
	assert res1["synced_jobs"] == 1
	assert engine.schema_ensured is True
	assert engine.purged_projects == []
	rec1 = sync_repo.get_by_key(project_id, "apache_age", job1.job_id)
	assert rec1 is not None
	assert rec1.status == GraphSyncStatus.SYNCED
	assert rec1.nodes_synced == 2
	assert rec1.edges_synced == 1

	# Second incremental sync with [job1, job2] should ONLY sync job2
	res2 = sync_service.sync_project(project_id, [job1, job2], mode="incremental")
	assert res2["synced_jobs"] == 1
	assert fact_source.extract_calls[-1] == (project_id, job2.job_id)
	rec2 = sync_repo.get_by_key(project_id, "apache_age", job2.job_id)
	assert rec2 is not None and rec2.status == GraphSyncStatus.SYNCED

	# Third incremental sync when all are already synced -> 0 jobs synced
	res3 = sync_service.sync_project(project_id, [job1, job2], mode="incremental")
	assert res3["synced_jobs"] == 0

	# Full rebuild purges project and resyncs all completed jobs
	res_full = sync_service.sync_project(project_id, [job1, job2], mode="full_rebuild")
	assert res_full["synced_jobs"] == 2
	assert engine.purged_projects == [project_id]
	assert fact_source.extract_calls[-2:] == [(project_id, job1.job_id), (project_id, job2.job_id)]
	status = sync_service.get_engine_status(project_id, [job1, job2])
	assert status["engine_id"] == "apache_age"
	assert status["sync_summary"]["synced_jobs"] == 2
	assert status["sync_summary"]["pending_jobs"] == 0
