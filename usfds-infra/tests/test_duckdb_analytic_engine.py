"""M2 acceptance tests: DuckDBAnalyticEngine + SqlInsightEngine FDS metric invariants (INV-013, INV-016, ISS-067)."""

from datetime import datetime, timedelta, timezone
import json
import math
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from usfds_core.domain.entities.case import (
	AuditLog,
	BlacklistEntityType,
	Case,
	CaseStatus,
	EntityBlacklist,
)
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, RiskLevel, RuleAction
from usfds_core.domain.entities.rule import Rule, RuleVersion
from usfds_core.domain.entities.system import Project
from usfds_core.repositories.in_memory_repos import (
	InMemoryDetectionJobRepository,
	InMemoryProjectRepository,
	InMemoryRuleRepository,
	InMemoryRuleVersionRepository,
)
from usfds_core.services.insight_report.service import InsightReportService


class _MemoryCaseRepo:
	def __init__(self, cases: list[Case], logs: list[AuditLog]):
		self.cases = cases
		self.logs = logs

	def get_by_id(self, case_id):
		return next((c for c in self.cases if c.case_id == case_id), None)

	def list_by_project(self, project_id):
		return [c for c in self.cases if c.project_id == project_id]

	def list_for_entity(self, project_id, entity_type, entity_id):
		return [
			log for log in self.logs
			if log.project_id == project_id and log.entity_type == entity_type and log.entity_id == entity_id
		]


class _MemoryBlacklistRepo:
	def __init__(self, items: list[EntityBlacklist]):
		self.items = items

	def list_by_project(self, project_id):
		return [b for b in self.items if b.project_id == project_id]


def _write_parquet_no_pandas(storage, key: str, rows: list[dict]) -> None:
	table = pa.Table.from_pylist(rows)
	sink = pa.BufferOutputStream()
	pq.write_table(table, sink)
	storage.save_bytes(key, sink.getvalue().to_pybytes())


def _assert_no_non_finite(obj, path: str = "root") -> None:
	if isinstance(obj, float):
		assert math.isfinite(obj), f"Non-finite float at {path}: {obj}"
	elif isinstance(obj, dict):
		for k, v in obj.items():
			_assert_no_non_finite(v, f"{path}.{k}")
	elif isinstance(obj, list):
		for idx, v in enumerate(obj):
			_assert_no_non_finite(v, f"{path}[{idx}]")


def test_duckdb_analytic_engine_preserves_fds_metric_invariants_without_pandas(local_storage):
	"""ISS-067 / SUC-22..25 / INV-013 / INV-016: DuckDBAnalyticEngine + SqlInsightEngine preserves all FDS math invariants without pandas."""
	from usfds_infra.analytics.duckdb_engine import DuckDBAnalyticEngine

	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	rule_repo = InMemoryRuleRepository()
	rule_ver_repo = InMemoryRuleVersionRepository()

	project_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="DuckDB Adapter FDS"))

	r1 = Rule(project_id=project_id, rule_code="R_HI", name="High Value", description="High value")
	rv1 = RuleVersion(rule_id=r1.rule_id, version_number=1, condition={">=": [{"var": "amount"}, 1000]}, action=RuleAction.REJECT)
	r1.current_version_id = rv1.rule_version_id
	rule_repo.save(r1)
	rule_ver_repo.save(rv1)

	r2 = Rule(project_id=project_id, rule_code="R_NOISY", name="Noisy Rule", description="Noisy")
	rv2 = RuleVersion(rule_id=r2.rule_id, version_number=1, condition={"==": [{"var": "flag"}, 1]}, action=RuleAction.REVIEW)
	r2.current_version_id = rv2.rule_version_id
	rule_repo.save(r2)
	rule_ver_repo.save(rv2)

	# Job 1 (older scan): 20 transactions, including EV-RESCAN with old score=0.20, amount=100.0, ALLOW
	job1_id = uuid4()
	p1_rows = [
		{
			"event_id": "EV-RESCAN", "user_id": "U-RESCAN", "timestamp": "2026-11-01T02:00:00Z",
			"amount": 100.0, "model_score": 0.20, "rule_action": "ALLOW", "final_action": "ALLOW",
			"triggered_rules": "[]", "label": 0, "merchant_category": "RETAIL", "device_id": "DEV-1", "ip_address": "1.1.1.1",
		}
	]
	for i in range(19):
		is_fraud = 1 if i < 4 else 0
		score = 0.90 if is_fraud else 0.08
		action = "REJECT" if is_fraud else "ALLOW"
		p1_rows.append({
			"event_id": f"J1-{i}", "user_id": f"U1-{i}", "timestamp": f"2026-11-01T{(i % 24):02d}:00:00Z",
			"amount": 500.0 if is_fraud else 50.0, "model_score": score,
			"rule_action": "REJECT" if i == 0 else "ALLOW", "final_action": action,
			"triggered_rules": json.dumps(["R_HI"]) if i == 0 else "[]",
			"label": is_fraud, "merchant_category": "GAMBLING" if is_fraud else "RETAIL",
			"device_id": "DEV-BAD" if is_fraud else "DEV-OK", "ip_address": "2.2.2.2",
		})
	p1_key = f"datasets/{project_id}/inferences/{job1_id}/predictions.parquet"
	_write_parquet_no_pandas(local_storage, p1_key, p1_rows)
	job1 = DetectionJob(
		job_id=job1_id, project_id=project_id, job_name="Scan 1", output_path=p1_key,
		score_threshold=0.5, status=DetectionJobStatus.COMPLETED, total_records=20,
		created_at=datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc),
	)
	job_repo.save(job1)

	# Job 2 (newer scan): re-scans EV-RESCAN with score=0.95, REJECT, label=1, amount=1500.0 + 19 more rows
	job2_id = uuid4()
	p2_rows = [
		{
			"event_id": "EV-RESCAN", "user_id": "U-RESCAN", "timestamp": "2026-11-01T02:00:00Z",
			"amount": 1500.0, "model_score": 0.95, "rule_action": "REJECT", "final_action": "REJECT",
			"triggered_rules": json.dumps(["R_HI"]), "label": 1, "merchant_category": "WIRE",
			"device_id": "DEV-BAD", "ip_address": "9.9.9.9",
		}
	]
	for i in range(19):
		is_fraud = 1 if i < 3 else 0
		is_fp = (i in (3, 4))
		is_fn = (i == 2)
		score = 0.15 if is_fn else (0.85 if is_fraud else (0.65 if is_fp else 0.12))
		action = "ALLOW" if is_fn else ("REVIEW" if (is_fraud or is_fp) else "ALLOW")
		p2_rows.append({
			"event_id": f"J2-{i}", "user_id": f"U2-{i}", "timestamp": f"2026-11-10T{(i % 24):02d}:00:00Z",
			"amount": 400.0 if is_fraud else (120.0 if is_fp else 40.0), "model_score": score,
			"rule_action": "REVIEW" if is_fp else "ALLOW", "final_action": action,
			"triggered_rules": json.dumps(["R_NOISY"]) if is_fp else "[]",
			"label": is_fraud, "merchant_category": "RETAIL",
			"device_id": "DEV-OK", "ip_address": "3.3.3.3",
		})
	p2_key = f"datasets/{project_id}/inferences/{job2_id}/predictions.parquet"
	_write_parquet_no_pandas(local_storage, p2_key, p2_rows)
	job2 = DetectionJob(
		job_id=job2_id, project_id=project_id, job_name="Scan 2", output_path=p2_key,
		score_threshold=0.5, status=DetectionJobStatus.COMPLETED, total_records=20,
		created_at=datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
	)
	job_repo.save(job2)

	# Cases:
	# - J1-1 has dataset label=1, but Analyst resolves as RESOLVED_LEGITIMATE -> VERIFIED_CASE MUST override DATASET_FALLBACK
	# - EV-RESCAN resolved as RESOLVED_FRAUD
	# - EV-INTAKE is intake-only (not in Parquet) -> must still count in v_transactions
	base_t = datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc)
	cases = [
		Case(
			project_id=project_id, event_id="EV-RESCAN", user_id="U-RESCAN",
			tx_timestamp=base_t, amount=1500.0, final_action=RuleAction.REJECT,
			dataset_artifact_id=None, detection_job_id=job2_id, case_code="CASE-D-1",
			model_score=0.95, status=CaseStatus.RESOLVED_FRAUD, priority=RiskLevel.CRITICAL,
			resolution_reason="ACCOUNT_TAKEOVER", created_at=base_t,
			resolved_at=base_t + timedelta(hours=2), resolved_by="analyst_1",
		),
		Case(
			project_id=project_id, event_id="J1-1", user_id="U1-1",
			tx_timestamp=base_t, amount=500.0, final_action=RuleAction.REJECT,
			dataset_artifact_id=None, detection_job_id=job1_id, case_code="CASE-D-2",
			model_score=0.90, status=CaseStatus.RESOLVED_LEGITIMATE, priority=RiskLevel.HIGH,
			resolution_reason="CUSTOMER_CONFIRMED", created_at=base_t,
			resolved_at=base_t + timedelta(hours=10), resolved_by="analyst_1",
		),
		Case(
			project_id=project_id, event_id="J2-3", user_id="U2-3",
			tx_timestamp=base_t + timedelta(days=9), amount=120.0, final_action=RuleAction.REVIEW,
			dataset_artifact_id=None, detection_job_id=job2_id, case_code="CASE-D-3",
			model_score=0.65, status=CaseStatus.OPEN, priority=RiskLevel.MEDIUM,
			created_at=base_t + timedelta(days=9),
		),
		Case(
			project_id=project_id, event_id="EV-INTAKE", user_id="U-INTAKE",
			tx_timestamp=base_t + timedelta(days=2), amount=777.0, final_action=RuleAction.REVIEW,
			dataset_artifact_id=None, detection_job_id=None, case_code="CASE-D-4",
			model_score=0.80, status=CaseStatus.RESOLVED_FRAUD, priority=RiskLevel.CRITICAL,
			resolution_reason="VELOCITY_ATTACK", created_at=base_t + timedelta(days=2),
			resolved_at=base_t + timedelta(days=2, hours=3), resolved_by="analyst_2",
		),
	]
	bl = [
		EntityBlacklist(
			project_id=project_id, entity_type=BlacklistEntityType.USER_ID,
			entity_value="U-RESCAN", reason="ATO", created_by="analyst_1",
		)
	]

	engine = DuckDBAnalyticEngine(file_storage=local_storage)
	assert engine.engine_id == "duckdb"
	assert engine.requires_sync is False
	assert engine.is_available() == (True, None)

	service = InsightReportService(
		project_repo=project_repo,
		detection_job_repo=job_repo,
		case_repo=_MemoryCaseRepo(cases, []),
		blacklist_repo=_MemoryBlacklistRepo(bl),
		audit_repo=_MemoryCaseRepo(cases, []),
		rule_repo=rule_repo,
		rule_version_repo=rule_ver_repo,
		file_storage=local_storage,
		analytic_engine=engine,
	)

	ov = service.get_executive_overview(project_id, label_source="VERIFIED_WITH_DATASET_FALLBACK")
	eff = service.get_effectiveness_analysis(project_id, label_source="VERIFIED_WITH_DATASET_FALLBACK")
	pat = service.get_typology_and_patterns(project_id, label_source="VERIFIED_WITH_DATASET_FALLBACK")
	exec_report = service.generate_executive_audit_report(project_id)
	export_bytes, export_name, _ = service.export_report(project_id, "executive", "json")

	# 0 NaN/Infinity across all payloads + valid strict JSON
	for payload in (ov, eff, pat, exec_report):
		_assert_no_non_finite(payload)
		json.dumps(payload, allow_nan=False)
	assert export_name.endswith(".json") and len(export_bytes) > 0

	# Re-scan dedup: 20 + 20 - 1 duplicate (EV-RESCAN) + 1 intake-only (EV-INTAKE) = 40 rows
	assert ov["kpis"]["gross_scanned_count"] == 40
	# Monotonic 4-stage funnel
	funnel_counts = [s["tx_count"] for s in ov["funnel"]]
	assert len(funnel_counts) == 4
	assert funnel_counts[0] >= funnel_counts[1] >= funnel_counts[2] >= funnel_counts[3]
	# VERIFIED_CASE override: J1-1 was dataset label=1 but verified LEGIT -> counted as hard FP ($500), NOT prevented fraud
	assert ov["kpis"]["hard_false_decline_amount"] == 500.0
	assert ov["kpis"]["value_detection_rate"] is not None
	assert 0.0 <= ov["kpis"]["value_detection_rate"] <= 1.0
	assert 0.0 <= ov["kpis"]["customer_insult_rate"] <= 1.0
	assert ov["case_sla"]["mttr_p50_hours"] is not None

	# Effectiveness invariants
	assert len(eff["threshold_simulator"]["curve"]) == 19
	assert len(eff["score_calibration"]) == 10
	assert eff["score_drift"]["psi"] is not None
	assert eff["model_health"]["brier_score"] is not None
	rules_by_code = {r["rule_code"]: r for r in eff["rule_leaderboard"]}
	assert rules_by_code["R_HI"]["total_hits"] == 2  # J1-0 + latest EV-RESCAN
	assert rules_by_code["R_NOISY"]["verified_fpr"] == 1.0

	# Patterns invariants
	assert len(pat["hourly_distribution"]) == 24
	assert pat["watchlist_summary"]["matched_tx_count"] == 1  # EV-RESCAN (deduplicated)
	assert pat["watchlist_summary"]["matched_amount"] == 1500.0

	# VERIFIED_ONLY suppresses FN/TN metrics
	ov_ver = service.get_executive_overview(project_id, label_source="VERIFIED_ONLY")
	assert ov_ver["kpis"]["missed_fraud_amount"] is None
	assert ov_ver["kpis"]["value_detection_rate"] is None
	assert ov_ver["kpis"]["confirmed_fraud_loss_prevented"] == 2277.0  # EV-RESCAN ($1500) + EV-INTAKE ($777)


def test_duckdb_analytic_engine_returns_none_ks_for_single_class_labels(local_storage):
	"""Regression for BLOCKER 4 / INV-013: KS statistic returns None (never 0.0) when only one label class is present."""
	from usfds_infra.analytics.duckdb_engine import DuckDBAnalyticEngine

	for only_label in (0, 1):
		project_repo = InMemoryProjectRepository()
		job_repo = InMemoryDetectionJobRepository()
		project_id = uuid4()
		job_id = uuid4()
		mv_id = uuid4()
		project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name=f"SingleClass-{only_label}"))

		rows = [
			{
				"event_id": f"SC-{only_label}-{i}", "user_id": f"U-{i}", "timestamp": "2026-11-01T10:00:00Z",
				"amount": 100.0, "model_score": 0.1 + 0.1 * i, "rule_action": "ALLOW",
				"final_action": "REVIEW" if i >= 4 else "ALLOW", "triggered_rules": "[]", "label": only_label,
			}
			for i in range(6)
		]
		key = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
		_write_parquet_no_pandas(local_storage, key, rows)
		job_repo.save(DetectionJob(
			job_id=job_id, project_id=project_id, model_version_id=mv_id,
			job_name="Single Class Scan", output_path=key, score_threshold=0.5,
			status=DetectionJobStatus.COMPLETED, total_records=6,
		))

		service = InsightReportService(
			project_repo=project_repo,
			detection_job_repo=job_repo,
			case_repo=_MemoryCaseRepo([], []),
			blacklist_repo=_MemoryBlacklistRepo([]),
			audit_repo=_MemoryCaseRepo([], []),
			file_storage=local_storage,
			analytic_engine=DuckDBAnalyticEngine(file_storage=local_storage),
		)
		eff = service.get_effectiveness_analysis(project_id, label_source="VERIFIED_WITH_DATASET_FALLBACK")
		assert eff["model_health"]["ks_statistic"] is None
		assert len(eff["model_comparison"]) == 1
		assert eff["model_comparison"][0]["ks_statistic"] is None
