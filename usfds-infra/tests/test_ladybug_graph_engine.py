"""M2 acceptance tests for LadybugGraphEngine (PyArrow, 0 pandas) & DuckDBGraphFactSource (ISS-066 / SUC-19)."""
from datetime import datetime, timedelta, timezone
import io
import json
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus
from usfds_core.services.investigation.network_graph import LiveRiskOverlay, NetworkGraphService
from usfds_core.services.warehouse.project_warehouse import ProjectWarehouse
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.graph.fact_source import DuckDBGraphFactSource
from usfds_infra.graph.ladybug_engine import LadybugGraphEngine


class _MemoryStorage(IFileStorage):
	def __init__(self):
		self.files: dict[str, bytes] = {}

	def save_bytes(self, file_path, data):
		self.files[file_path] = data
		return file_path

	def read_bytes(self, file_path):
		return self.files[file_path]

	def exists(self, file_path):
		return file_path in self.files


def _to_parquet_bytes(rows: list[dict]) -> bytes:
	table = pa.Table.from_pylist(rows)
	buf = io.BytesIO()
	pq.write_table(table, buf)
	return buf.getvalue()


def _make_job(project_id, storage: _MemoryStorage, rows: list[dict], created_at: datetime, name: str = "scan") -> DetectionJob:
	job_id = uuid4()
	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.save_bytes(path, _to_parquet_bytes(rows))
	job = DetectionJob(
		job_id=job_id,
		project_id=project_id,
		job_name=name,
		output_path=path,
		score_threshold=0.5,
		status=DetectionJobStatus.COMPLETED,
		created_at=created_at,
	)
	ProjectWarehouse(storage).write_job_facts(job)
	return job


def _tx(
	event_id: str,
	user_id: str,
	*,
	ts: str = "2026-11-10T10:00:00Z",
	amount: float = 250.0,
	score: float = 0.1,
	final_action: str = "ALLOW",
	device_id: str | None = None,
	ip_address: str | None = None,
	card_id: str | None = None,
	merchant_id: str | None = None,
	merchant_category: str | None = None,
	rules: list[str] | None = None,
) -> dict:
	return {
		"event_id": event_id,
		"user_id": user_id,
		"timestamp": ts,
		"amount": amount,
		"model_score": score,
		"rule_action": "REJECT" if rules else "ALLOW",
		"final_action": final_action,
		"triggered_rules": json.dumps(rules or []),
		"device_id": device_id,
		"ip_address": ip_address,
		"card_id": card_id,
		"merchant_id": merchant_id,
		"merchant_category": merchant_category,
	}


def test_ladybug_graph_engine_parity_with_pyarrow_no_pandas():
	"""ISS-066 / SUC-19: LadybugGraphEngine + DuckDBGraphFactSource preserve 1/2-hop, patterns, cache, dedup, days window & artifact fallback with 0 pandas."""
	storage = _MemoryStorage()
	fact_source = DuckDBGraphFactSource(storage)
	engine = LadybugGraphEngine(fact_source=fact_source, super_node_degree_threshold=50)
	service = NetworkGraphService(engine=engine, fact_source=fact_source, super_node_degree_threshold=50)

	project_id = uuid4()
	t0 = datetime(2026, 11, 10, tzinfo=timezone.utc)
	rows_job1 = [
		_tx("E1", "U1", ts="2026-11-10T10:00:00Z", score=0.20, final_action="ALLOW", device_id="DEV-HUB", ip_address="10.0.0.1"),
		_tx("E2", "U2", ts="2026-11-10T10:05:00Z", score=0.25, final_action="ALLOW", device_id="DEV-HUB"),
		_tx("E3", "U3", ts="2026-11-10T10:10:00Z", score=0.30, final_action="ALLOW", device_id="DEV-HUB"),
		_tx("E4", "U1", ts="2026-11-10T10:15:00Z", score=0.88, final_action="REVIEW", merchant_id="MERCH-RING", merchant_category="CRYPTO"),
		_tx("E5", "U4", ts="2026-11-10T10:20:00Z", score=0.91, final_action="REJECT", merchant_id="MERCH-RING", merchant_category="CRYPTO"),
		_tx("E6", "U5", ts="2026-11-10T10:25:00Z", score=0.84, final_action="REVIEW", merchant_id="MERCH-RING", merchant_category="CRYPTO"),
		# Old transaction outside 30-day window
		_tx("E-OLD", "U1", ts="2026-08-01T10:00:00Z", score=0.90, final_action="REJECT", card_id="CARD-OLD"),
	]
	job1 = _make_job(project_id, storage, rows_job1, t0, name="j1")

	# Re-scan E1 with higher score and REJECT + rule code
	rows_job2 = [
		_tx("E1", "U1", ts="2026-11-10T10:00:00Z", score=0.92, final_action="REJECT", device_id="DEV-HUB", ip_address="10.0.0.1", rules=["R_VEL"]),
	]
	job2 = _make_job(project_id, storage, rows_job2, t0 + timedelta(hours=1), name="j2")

	# 1. Subgraph with 30-day window excludes CARD-OLD and deduplicates E1
	sub_30 = service.get_subgraph(project_id, [job1, job2], "USER_ID", "U1", hops=2, days=30)
	assert sub_30["available"] is True
	node_ids_30 = {n["id"] for n in sub_30["nodes"]}
	assert "CARD_ID:CARD-OLD" not in node_ids_30
	assert {"USER_ID:U1", "DEVICE_ID:DEV-HUB", "MERCHANT_ID:MERCH-RING", "USER_ID:U2", "USER_ID:U4"}.issubset(node_ids_30)
	pattern_pairs = {(p["pattern_type"], p["node_id"]) for p in sub_30["patterns"]}
	assert ("DEVICE_IP_CARD_HUB", "DEVICE_ID:DEV-HUB") in pattern_pairs
	assert ("MERCHANT_RING", "MERCHANT_ID:MERCH-RING") in pattern_pairs

	# 2. Cache hit on repeat call, cache rebuild when days changes to 180 (includes CARD-OLD)
	builds_after_first = engine.cache_builds
	hits_after_first = engine.cache_hits
	service.list_hubs(project_id, [job1, job2], days=30)
	assert engine.cache_builds == builds_after_first
	assert engine.cache_hits == hits_after_first + 1

	sub_180 = service.get_subgraph(project_id, [job1, job2], "USER_ID", "U1", hops=1, days=180)
	assert "CARD_ID:CARD-OLD" in {n["id"] for n in sub_180["nodes"]}
	assert engine.cache_builds == builds_after_first + 1

	# 3. Edge transactions dedup E1 -> latest job2 wins + overlay case_id
	overlay = LiveRiskOverlay(event_case_ids={"E1": "case-uuid-1"})
	edge_res = service.get_edge_transactions(project_id, [job1, job2], "U1", "DEVICE_ID", "DEV-HUB", overlay=overlay, days=90)
	assert edge_res["available"] is True
	assert edge_res["total"] == 1
	assert edge_res["transactions"][0]["job_id"] == str(job2.job_id)
	assert edge_res["transactions"][0]["model_score"] == pytest.approx(0.92)
	assert edge_res["transactions"][0]["case_id"] == "case-uuid-1"
	assert edge_res["transactions"][0]["rule_codes"] == ["R_VEL"]

	# 4. Artifact fallback when project has no COMPLETED DetectionJob
	p_legacy = uuid4()
	artifact_key = f"datasets/{p_legacy}/mapped.parquet"
	storage.save_bytes(
		artifact_key,
		_to_parquet_bytes([
			{"event_id": "A1", "user_id": "U-LEG-1", "timestamp": "2026-11-01T00:00:00Z", "amount": 200.0, "device": "DEV-LEG"},
			{"event_id": "A2", "user_id": "U-LEG-2", "timestamp": "2026-11-02T00:00:00Z", "amount": 300.0, "device": "DEV-LEG"},
		]),
	)
	fallback_sub = service.get_subgraph(p_legacy, [], "USER_ID", "U-LEG-1", hops=2, artifact_path=artifact_key)
	assert fallback_sub["available"] is True
	assert {"USER_ID:U-LEG-1", "DEVICE_ID:DEV-LEG", "USER_ID:U-LEG-2"}.issubset({n["id"] for n in fallback_sub["nodes"]})


def test_fact_source_extract_sync_batch_deduplicates_rescan_across_daily_buckets():
	"""ISS-066: Re-scanning EV-1 on the same day produces tx_count=1, flagged_tx_count=1 (never double-counted)."""
	storage = _MemoryStorage()
	fact_source = DuckDBGraphFactSource(storage)
	project_id = uuid4()
	t0 = datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc)

	job1 = _make_job(
		project_id,
		storage,
		[
			_tx("EV-1", "U1", ts="2026-11-10T09:00:00Z", amount=100.0, score=0.15, final_action="ALLOW", device_id="DEV-1"),
			_tx("EV-OTHER", "U9", ts="2026-11-09T09:00:00Z", amount=50.0, score=0.10, final_action="ALLOW", device_id="DEV-9"),
		],
		t0,
		name="scan-1",
	)
	job2 = _make_job(
		project_id,
		storage,
		[
			_tx("EV-1", "U1", ts="2026-11-10T09:00:00Z", amount=100.0, score=0.95, final_action="REJECT", device_id="DEV-1"),
		],
		t0 + timedelta(hours=2),
		name="scan-2",
	)

	batch = fact_source.extract_sync_batch(project_id, [job1, job2], target_job_id=job2.job_id)
	assert batch.project_id == project_id
	assert batch.has_secondary_entities is True
	# Incremental batch only includes affected user U1 and affected DEV-1 bucket
	assert [u.id for u in batch.users] == ["U1"]
	assert batch.users[0].tx_count == 1
	assert batch.users[0].flagged_tx_count == 1
	assert len(batch.user_days) == 1
	assert batch.user_days[0].user_id == "U1"
	assert batch.user_days[0].day_bucket == "2026-11-10"
	assert batch.user_days[0].tx_count == 1
	assert batch.user_days[0].flagged_tx_count == 1

	dev_edges = [e for e in batch.edges if e.user_id == "U1" and e.entity_type == "DEVICE_ID" and e.entity_value == "DEV-1"]
	assert len(dev_edges) == 1
	assert dev_edges[0].day_bucket == "2026-11-10"
	assert dev_edges[0].tx_count == 1
	assert dev_edges[0].flagged_tx_count == 1
	assert dev_edges[0].max_model_score == pytest.approx(0.95)
