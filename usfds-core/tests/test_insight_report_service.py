from contextlib import contextmanager
from datetime import datetime, timezone
import io
import json
from typing import Optional
from uuid import uuid4

import pandas as pd
import pytest

from usfds_core.domain.entities.case import (
	AuditLog,
	BlacklistEntityType,
	Case,
	CaseStatus,
	EntityBlacklist,
)
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, RiskLevel, RuleAction, RuleStatus
from usfds_core.domain.entities.rule import Rule, RuleVersion
from usfds_core.domain.entities.system import Project
from usfds_core.repositories.in_memory_repos import (
	InMemoryDetectionJobRepository,
	InMemoryProjectRepository,
	InMemoryRuleRepository,
	InMemoryRuleVersionRepository,
)
from usfds_core.services.insight_report.engine import AMOUNT_BRACKET_SPECS
from usfds_core.services.insight_report.olap_ports import (
	IAnalyticEngineProvider,
	IAnalyticQuerySession,
	ISqlDialect,
	build_case_row_records,
	render_named_params,
)
from usfds_core.services.insight_report.service import InsightReportService
from usfds_core.services.warehouse.project_warehouse import ProjectWarehouse, create_bounded_duckdb_connection
from usfds_core.storage.base_storage import IFileStorage


class _TestDuckDBDialect(ISqlDialect):
	def format_date_day(self, col: str) -> str:
		return f"strftime({col}, '%Y-%m-%d')"

	def format_date_grain(self, col: str, grain: str) -> str:
		if grain not in ("day", "week", "month"):
			raise ValueError(f"Unsupported time grain: {grain}")
		return f"strftime(date_trunc('{grain}', {col}), '%Y-%m-%d')"

	def cast_float(self, expr: str) -> str:
		return f"CAST({expr} AS DOUBLE)"

	def cast_str(self, expr: str) -> str:
		return f"CAST({expr} AS VARCHAR)"

	def cast_int(self, expr: str) -> str:
		return f"CAST({expr} AS INTEGER)"

	def safe_cast_timestamp(self, expr: str) -> str:
		return f"TRY_CAST({expr} AS TIMESTAMP)"

	def array_length(self, col: str) -> str:
		return f"COALESCE(len({col}), 0)"

	def array_first(self, col: str) -> str:
		return f"list_extract({col}, 1)"

	def unnest_rule_codes_subquery(self, table: str, cols, where=None) -> str:
		col_list = ", ".join(cols)
		where_sql = f" WHERE {where}" if where else ""
		return f"(SELECT unnest(rule_codes) AS code, {col_list} FROM {table}{where_sql})"


class _TestDuckDBSession(IAnalyticQuerySession):
	def __init__(self, conn, has_dataset_labels: bool):
		self._conn = conn
		self._dialect = _TestDuckDBDialect()
		self._has_dataset_labels = has_dataset_labels

	@property
	def dialect(self) -> ISqlDialect:
		return self._dialect

	@property
	def has_dataset_labels(self) -> bool:
		return self._has_dataset_labels

	def _exec(self, sql: str, params=None):
		if params:
			rendered = render_named_params(sql, params, lambda name, _val: f"${name}")
			return self._conn.execute(rendered, params)
		return self._conn.execute(sql)

	def fetch_one(self, sql: str, params=None):
		return self._exec(sql, params).fetchone()

	def fetch_all(self, sql: str, params=None):
		return self._exec(sql, params).fetchall()

	def close(self) -> None:
		self._conn.close()


class _TestDuckDBAnalyticEngine(IAnalyticEngineProvider):
	"""Lightweight in-core test adapter backed by ProjectWarehouse + bounded DuckDB."""

	def __init__(self, file_storage: IFileStorage):
		self._storage = file_storage

	@property
	def engine_id(self) -> str:
		return "duckdb"

	@property
	def display_name(self) -> str:
		return "DuckDB (Test)"

	@property
	def requires_sync(self) -> bool:
		return False

	def is_available(self):
		return True, None

	def ensure_schema(self) -> None:
		pass

	def sync_job_facts(self, job, file_storage) -> int:
		ProjectWarehouse(file_storage).write_job_facts(job)
		return int(job.total_records or 0)

	def purge_project(self, project_id) -> None:
		pass

	@contextmanager
	def open_query_session(
		self,
		project_id,
		jobs,
		cases,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
		date_from=None,
		date_to=None,
	):
		conn = create_bounded_duckdb_connection()
		try:
			warehouse = ProjectWarehouse(self._storage)
			warehouse.sync_missing_jobs(jobs)
			warehouse.load_fact_table(conn, jobs, date_from=date_from, date_to=date_to, table="facts")
			has_lbl_row = conn.execute("SELECT MAX(CASE WHEN has_label_col THEN 1 ELSE 0 END) FROM facts").fetchone()
			has_dataset_labels = bool(has_lbl_row and has_lbl_row[0])

			conn.execute("""
				CREATE OR REPLACE TABLE v_cases (
					event_id VARCHAR, c_user_id VARCHAR, c_tx_timestamp TIMESTAMP, c_hour INTEGER, c_amount DOUBLE, c_model_score DOUBLE,
					c_final_action VARCHAR, c_rule_codes VARCHAR[], case_id VARCHAR, case_status VARCHAR,
					case_priority VARCHAR, resolution_reason VARCHAR, verified_label INTEGER,
					fb_job_id VARCHAR, fb_job_name VARCHAR, fb_job_created_at VARCHAR, fb_model_version_id VARCHAR,
					fb_amount DOUBLE, fb_model_score DOUBLE, fb_rule_action VARCHAR, fb_has_rule_hit INTEGER, fb_has_ai_hit INTEGER,
					c_device_id VARCHAR, c_ip_address VARCHAR, c_card_id VARCHAR, c_merchant_id VARCHAR, c_merchant_category VARCHAR
				)
			""")
			case_rows = build_case_row_records(cases)
			if case_rows:
				conn.executemany(
					"INSERT INTO v_cases VALUES (" + ", ".join(["?"] * 27) + ")",
					[
						(
							r.event_id, r.c_user_id, r.c_tx_timestamp, r.c_hour, r.c_amount, r.c_model_score,
							r.c_final_action, list(r.c_rule_codes), r.case_id, r.case_status,
							r.case_priority, r.resolution_reason, r.verified_label,
							r.fb_job_id, r.fb_job_name, r.fb_job_created_at, r.fb_model_version_id,
							r.fb_amount, r.fb_model_score, r.fb_rule_action, r.fb_has_rule_hit, r.fb_has_ai_hit,
							r.c_device_id, r.c_ip_address, r.c_card_id, r.c_merchant_id, r.c_merchant_category,
						)
						for r in case_rows
					],
				)

			fallback = str(label_source).upper() != "VERIFIED_ONLY"
			conn.execute(f"""
				CREATE OR REPLACE TABLE v_transactions AS
				SELECT
					f.job_id, f.job_name, f.job_created_at, f.model_version_id, f.score_threshold, f.event_id,
					COALESCE(c.c_user_id, f.user_id) AS user_id,
					COALESCE(c.c_tx_timestamp, f.tx_timestamp) AS tx_timestamp,
					COALESCE(c.c_hour, f.hour_utc) AS hour_utc,
					COALESCE(c.c_amount, f.amount) AS amount,
					COALESCE(c.c_model_score, f.model_score) AS model_score,
					f.rule_action,
					COALESCE(c.c_final_action, f.final_action) AS final_action,
					CASE WHEN c.event_id IS NOT NULL THEN 1 ELSE f.is_flagged END AS is_flagged,
					CASE WHEN COALESCE(len(c.c_rule_codes), 0) > 0 THEN 1 ELSE f.has_rule_hit END AS has_rule_hit,
					f.has_ai_hit,
					list_sort(list_distinct(list_concat(
						COALESCE(f.rule_codes, []::VARCHAR[]), COALESCE(c.c_rule_codes, []::VARCHAR[])
					))) AS rule_codes,
					CASE WHEN c.event_id IS NULL THEN 0 ELSE 1 END AS has_case,
					COALESCE(c.case_id, '') AS case_id,
					COALESCE(c.case_status, '') AS case_status,
					COALESCE(c.case_priority, '') AS case_priority,
					COALESCE(c.resolution_reason, '') AS resolution_reason,
					COALESCE(c.verified_label, -1) AS verified_label,
					f.dataset_label AS dataset_label,
					CASE
						WHEN c.verified_label IS NOT NULL THEN c.verified_label
						WHEN {fallback} AND f.dataset_label <> -1 THEN f.dataset_label
						ELSE -1
					END AS effective_label,
					CASE
						WHEN c.verified_label IS NOT NULL THEN 'VERIFIED_CASE'
						WHEN {fallback} AND f.dataset_label <> -1 THEN 'DATASET_FALLBACK'
						ELSE 'UNVERIFIED'
					END AS label_origin,
					NULLIF(TRIM(COALESCE(f.device_id, c.c_device_id, '')), '') AS device_id,
					NULLIF(TRIM(COALESCE(f.ip_address, c.c_ip_address, '')), '') AS ip_address,
					NULLIF(TRIM(COALESCE(f.card_id, c.c_card_id, '')), '') AS card_id,
					NULLIF(TRIM(COALESCE(f.merchant_id, c.c_merchant_id, '')), '') AS merchant_id,
					NULLIF(TRIM(COALESCE(f.merchant_category, c.c_merchant_category, '')), '') AS merchant_category
				FROM facts f
				LEFT JOIN v_cases c ON c.event_id = f.event_id
				UNION ALL
				SELECT
					c.fb_job_id, c.fb_job_name, c.fb_job_created_at, c.fb_model_version_id, CAST(0.5 AS DOUBLE), c.event_id,
					c.c_user_id, c.c_tx_timestamp, c.c_hour, c.fb_amount, c.fb_model_score, c.fb_rule_action, c.c_final_action,
					1, c.fb_has_rule_hit, c.fb_has_ai_hit, c.c_rule_codes,
					1, c.case_id, c.case_status, c.case_priority, c.resolution_reason,
					COALESCE(c.verified_label, -1), -1, COALESCE(c.verified_label, -1),
					CASE WHEN c.verified_label IS NOT NULL THEN 'VERIFIED_CASE' ELSE 'UNVERIFIED' END,
					NULLIF(TRIM(COALESCE(c.c_device_id, '')), ''),
					NULLIF(TRIM(COALESCE(c.c_ip_address, '')), ''),
					NULLIF(TRIM(COALESCE(c.c_card_id, '')), ''),
					NULLIF(TRIM(COALESCE(c.c_merchant_id, '')), ''),
					NULLIF(TRIM(COALESCE(c.c_merchant_category, '')), '')
				FROM v_cases c
				WHERE c.event_id NOT IN (SELECT event_id FROM facts)
			""")
			yield _TestDuckDBSession(conn, has_dataset_labels)
		finally:
			conn.close()


class _MemoryStorage(IFileStorage):
	def __init__(self):
		self.files: dict[str, bytes] = {}

	def save_bytes(self, path: str, data: bytes) -> str:
		self.files[path] = data
		return path

	def exists(self, path: str) -> bool:
		return path in self.files

	def read_bytes(self, path: str) -> bytes:
		return self.files[path]


class _MemoryCaseStore:
	def __init__(self):
		self.cases: list[Case] = []
		self.blacklist: list[EntityBlacklist] = []
		self.logs: list[AuditLog] = []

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


def test_insight_report_end_to_end_metrics_and_sar_export():
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	rule_repo = InMemoryRuleRepository()
	rule_ver_repo = InMemoryRuleVersionRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()

	project_id = uuid4()
	other_project_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="E-Commerce FDS"))
	project_repo.save(Project(project_id=other_project_id, user_id=uuid4(), project_name="Other Project"))

	# Register 2 rules: R_HIGH_VAL (high precision) and R_NOISY (high FPR)
	r1 = Rule(project_id=project_id, rule_code="R_HIGH_VAL", name="High Value Wire", description="High value")
	rv1 = RuleVersion(rule_id=r1.rule_id, version_number=1, condition={">=": [{"var": "amount"}, 2500]}, action=RuleAction.REJECT)
	r1.current_version_id = rv1.rule_version_id
	rule_repo.save(r1)
	rule_ver_repo.save(rv1)

	r2 = Rule(project_id=project_id, rule_code="R_NOISY", name="Noisy Promo Rule", description="Noisy")
	rv2 = RuleVersion(rule_id=r2.rule_id, version_number=1, condition={"==": [{"var": "promo"}, 1]}, action=RuleAction.REVIEW)
	r2.current_version_id = rv2.rule_version_id
	rule_repo.save(r2)
	rule_ver_repo.save(rv2)

	# Create a completed DetectionJob with 5 scanned transactions in parquet
	job_id = uuid4()
	model_ver_id = uuid4()
	parquet_path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	df = pd.DataFrame([
		# TX-1: AI-Exclusive Fraud ($500, hour 02:00, score 0.92, no rule, verified fraud)
		{
			"event_id": "TX-1", "user_id": "U-FRAUD", "timestamp": "2026-11-01T02:15:00Z",
			"amount": 500.0, "model_score": 0.92, "rule_action": "ALLOW", "final_action": "REVIEW",
			"is_flagged": 1, "triggered_rules": "[]", "label": 1,
		},
		# TX-2: Consensus Fraud ($3000, hour 03:00, score 0.88 + R_HIGH_VAL, verified fraud)
		{
			"event_id": "TX-2", "user_id": "U-FRAUD", "timestamp": "2026-11-01T03:10:00Z",
			"amount": 3000.0, "model_score": 0.88, "rule_action": "REJECT", "final_action": "REJECT",
			"is_flagged": 1, "triggered_rules": json.dumps(["R_HIGH_VAL"]), "label": 1,
		},
		# TX-3: Rule-Exclusive False Positive ($120, hour 14:00, score 0.15 + R_NOISY, verified legit)
		{
			"event_id": "TX-3", "user_id": "U-GOOD", "timestamp": "2026-11-01T14:00:00Z",
			"amount": 120.0, "model_score": 0.15, "rule_action": "REVIEW", "final_action": "REVIEW",
			"is_flagged": 1, "triggered_rules": json.dumps(["R_NOISY"]), "label": 0,
		},
		# TX-4: Unverified in Case Queue, but dataset label=1 ($8.0 micro card-testing, rule R_HIGH_VAL)
		{
			"event_id": "TX-4", "user_id": "U-CARDTEST", "timestamp": "2026-11-01T02:45:00Z",
			"amount": 8.0, "model_score": 0.30, "rule_action": "REJECT", "final_action": "REJECT",
			"is_flagged": 1, "triggered_rules": json.dumps(["R_HIGH_VAL"]), "label": 1,
		},
		# TX-5: Legitimate ALLOW transaction ($50, hour 10:00)
		{
			"event_id": "TX-5", "user_id": "U-CLEAN", "timestamp": "2026-11-01T10:00:00Z",
			"amount": 50.0, "model_score": 0.04, "rule_action": "ALLOW", "final_action": "ALLOW",
			"is_flagged": 0, "triggered_rules": "[]", "label": 0,
		},
	])
	buf = io.BytesIO()
	df.to_parquet(buf, index=False)
	storage.files[parquet_path] = buf.getvalue()

	job_repo.save(DetectionJob(
		job_id=job_id,
		project_id=project_id,
		model_version_id=model_ver_id,
		job_name="Nov Batch Scan",
		output_path=parquet_path,
		score_threshold=0.5,
		status=DetectionJobStatus.COMPLETED,
		total_records=5,
		fraud_records=4,
	))

	# Create 3 Investigation Cases (for TX-1, TX-2, TX-3) + 1 Case in other project (BR-IR-01 test)
	c1 = Case(
		project_id=project_id, event_id="TX-1", user_id="U-FRAUD",
		tx_timestamp=datetime(2026, 11, 1, 2, 15, tzinfo=timezone.utc), amount=500.0,
		final_action=RuleAction.REVIEW, dataset_artifact_id=None, detection_job_id=job_id,
		model_version_id=model_ver_id, case_code="CASE-2026-0001", model_score=0.92,
		triggered_rules=[], feature_contributions=[{"feature_name": "velocity_1h", "feature_value": 9, "shap_value": 0.45}],
		attributes={"country": "US", "channel": "WEB"}, status=CaseStatus.RESOLVED_FRAUD,
		priority=RiskLevel.CRITICAL, priority_score=85.0, resolution_reason="VELOCITY_ATTACK",
		resolution_summary="Confirmed velocity burst from same device",
		resolved_at=datetime(2026, 11, 1, 4, 0, tzinfo=timezone.utc), resolved_by="local-analyst",
	)
	c2 = Case(
		project_id=project_id, event_id="TX-2", user_id="U-FRAUD",
		tx_timestamp=datetime(2026, 11, 1, 3, 10, tzinfo=timezone.utc), amount=3000.0,
		final_action=RuleAction.REJECT, dataset_artifact_id=None, detection_job_id=job_id,
		model_version_id=model_ver_id, case_code="CASE-2026-0002", model_score=0.88,
		triggered_rules=[{"rule_id": str(r1.rule_id), "rule_version_id": str(rv1.rule_version_id), "rule_code": "R_HIGH_VAL", "rule_name": "High Value Wire", "version_number": 1, "action": "REJECT", "matched_clauses": ["amount >= 2500"]}],
		status=CaseStatus.RESOLVED_FRAUD, priority=RiskLevel.CRITICAL, priority_score=92.0,
		resolution_reason="ACCOUNT_TAKEOVER", resolution_summary="Confirmed ATO wire transfer",
		resolved_at=datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc), resolved_by="local-analyst",
	)
	c3 = Case(
		project_id=project_id, event_id="TX-3", user_id="U-GOOD",
		tx_timestamp=datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc), amount=120.0,
		final_action=RuleAction.REVIEW, dataset_artifact_id=None, detection_job_id=job_id,
		model_version_id=model_ver_id, case_code="CASE-2026-0003", model_score=0.15,
		triggered_rules=[{"rule_id": str(r2.rule_id), "rule_version_id": str(rv2.rule_version_id), "rule_code": "R_NOISY", "rule_name": "Noisy Promo Rule", "version_number": 1, "action": "REVIEW", "matched_clauses": ["promo == 1"]}],
		status=CaseStatus.RESOLVED_LEGITIMATE, priority=RiskLevel.LOW, priority_score=22.0,
		resolution_reason="OVERLY_STRICT_RULE", resolution_summary="Customer used valid holiday promo",
		resolved_at=datetime(2026, 11, 1, 15, 0, tzinfo=timezone.utc), resolved_by="local-analyst",
	)
	c_other = Case(
		project_id=other_project_id, event_id="TX-999", user_id="U-OTHER",
		tx_timestamp=datetime.now(timezone.utc), amount=99999.0, final_action=RuleAction.REJECT,
		dataset_artifact_id=None, status=CaseStatus.RESOLVED_FRAUD,
	)
	case_store.cases.extend([c1, c2, c3, c_other])

	case_store.logs.append(AuditLog(
		project_id=project_id, entity_type="CASE", entity_id=str(c2.case_id),
		action="RESOLVE_FRAUD", actor="local-analyst", note="Confirmed ATO wire transfer",
	))
	bl_entry = EntityBlacklist(
		project_id=project_id, entity_type=BlacklistEntityType.USER_ID, entity_value="U-FRAUD",
		reason="Confirmed ATO wire transfer", created_by="local-analyst", source_case_id=c2.case_id,
	)

	service = InsightReportService(
		project_repo=project_repo,
		detection_job_repo=job_repo,
		case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([bl_entry]),
		audit_repo=case_store,
		rule_repo=rule_repo,
		rule_version_repo=rule_ver_repo,
		file_storage=storage,
		analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)

	# 1. SUC-22: Overview with VERIFIED_ONLY vs VERIFIED_WITH_DATASET_FALLBACK (BR-IR-02) & BR-IR-01 isolation
	ov_verified = service.get_executive_overview(project_id, label_source="VERIFIED_ONLY")
	assert ov_verified["kpis"]["gross_scanned_volume"] == 3678.0
	assert ov_verified["kpis"]["amount_at_risk"] == 3628.0
	assert ov_verified["kpis"]["confirmed_fraud_loss_prevented"] == 3500.0  # TX-1 ($500) + TX-2 ($3000)
	assert ov_verified["kpis"]["false_positive_friction_volume"] == 120.0   # TX-3 ($120)
	assert ov_verified["kpis"]["total_cases"] == 3

	ov_fallback = service.get_executive_overview(project_id, label_source="VERIFIED_WITH_DATASET_FALLBACK")
	assert ov_fallback["kpis"]["confirmed_fraud_loss_prevented"] == 3508.0  # Includes TX-4 ($8 dataset fallback)
	assert len(ov_fallback["funnel"]) == 4

	# 2. SUC-23: Effectiveness Analysis (AI-Exclusive vs Rule-Exclusive vs Overlap + Rule Leaderboard)
	eff = service.get_effectiveness_analysis(project_id, label_source="VERIFIED_WITH_DATASET_FALLBACK")
	attr = eff["attribution"]
	assert attr["total_caught_fraud_count"] == 3
	segments = {s["segment"]: s for s in attr["segments"]}
	assert segments["AI_EXCLUSIVE"]["fraud_count"] == 1        # TX-1
	assert segments["CONSENSUS_OVERLAP"]["fraud_count"] == 1   # TX-2
	assert segments["RULE_EXCLUSIVE"]["fraud_count"] == 1      # TX-4

	rules_by_code = {r["rule_code"]: r for r in eff["rule_leaderboard"]}
	assert rules_by_code["R_HIGH_VAL"]["policy_health_tag"] == "HIGH_VALUE"
	assert rules_by_code["R_NOISY"]["policy_health_tag"] == "NOISY"
	assert rules_by_code["R_NOISY"]["verified_fpr"] == 1.0
	assert len(eff["threshold_simulator"]["curve"]) == 19

	# 3. SUC-24: Typology & Temporal-Behavioral Patterns
	pat = service.get_typology_and_patterns(project_id)
	assert pat["watchlist_summary"]["active_blacklist_count"] == 1
	assert pat["top_flagged_subjects"][0]["user_id"] == "U-FRAUD"
	assert pat["top_flagged_subjects"][0]["is_blacklisted"] is True
	brackets = {b["bracket_id"]: b for b in pat["amount_brackets"]}
	assert brackets["MICRO"]["flagged_count"] == 1       # TX-4 ($8)
	assert brackets["HIGH_VALUE"]["flagged_count"] == 1  # TX-2 ($3000)

	# 4. SUC-25: SAR Dossier & Export (BR-IR-03)
	sar = service.generate_sar_dossier(project_id, c2.case_id, prepared_by="auditor-1", reviewer_notes="Escalate to FinCEN")
	assert sar["section_1_identification"]["case_code"] == "CASE-2026-0002"
	assert sar["section_5_mitigation_and_audit"]["is_subject_blacklisted"] is True
	assert len(sar["section_5_mitigation_and_audit"]["audit_trail"]) == 1

	md_bytes, md_name, _ = service.export_report(project_id, "sar", "md", case_id=c2.case_id)
	assert md_name.endswith(".md") and b"CASE-2026-0002" in md_bytes
	csv_bytes, csv_name, _ = service.export_report(project_id, "executive", "csv")
	assert csv_name.endswith(".csv") and b"R_HIGH_VAL" in csv_bytes

	with pytest.raises(LookupError):
		service.generate_sar_dossier(project_id, c_other.case_id)


def test_insight_report_filters_by_tx_timestamp_on_warehouse_without_pandas(monkeypatch):
	def _blocked(*args, **kwargs):
		raise AssertionError("pd.read_parquet must not be used (ISS-012)")

	monkeypatch.setattr(pd, "read_parquet", _blocked)

	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	project_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="TS Filter"))

	job_id = uuid4()
	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	rows = [
		{"event_id": "OCT-1", "user_id": "U1", "timestamp": "2026-10-05T10:00:00Z", "amount": 100.0, "model_score": 0.9,
		 "rule_action": "ALLOW", "final_action": "REVIEW", "triggered_rules": "[]", "label": 1},
		{"event_id": "NOV-1", "user_id": "U2", "timestamp": "2026-11-10T10:00:00Z", "amount": 200.0, "model_score": 0.8,
		 "rule_action": "REJECT", "final_action": "REJECT", "triggered_rules": json.dumps(["R_X"]), "label": 1},
		{"event_id": "NOV-2", "user_id": "U3", "timestamp": "2026-11-20T10:00:00Z", "amount": 50.0, "model_score": 0.1,
		 "rule_action": "ALLOW", "final_action": "ALLOW", "triggered_rules": "[]", "label": 0},
		{"event_id": "DEC-1", "user_id": "U4", "timestamp": "2026-12-02T10:00:00Z", "amount": 400.0, "model_score": 0.95,
		 "rule_action": "ALLOW", "final_action": "REVIEW", "triggered_rules": "[]", "label": 1},
	]
	buf = io.BytesIO()
	pd.DataFrame(rows).to_parquet(buf, index=False)
	storage.files[path] = buf.getvalue()
	# The job itself ran in January: filtering by job date would hide everything below.
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="Jan Scan", output_path=path, score_threshold=0.5,
		status=DetectionJobStatus.COMPLETED, created_at=datetime(2027, 1, 5, tzinfo=timezone.utc),
	))
	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([]), audit_repo=case_store, file_storage=storage, analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)
	window = {"date_from": datetime(2026, 11, 1, tzinfo=timezone.utc), "date_to": datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc)}

	ov = service.get_executive_overview(project_id, **window)
	assert ov["kpis"]["gross_scanned_volume"] == 250.0  # NOV-1 + NOV-2 only
	assert ov["kpis"]["amount_at_risk"] == 200.0

	eff = service.get_effectiveness_analysis(project_id, **window)
	assert {r["rule_code"]: r["total_hits"] for r in eff["rule_leaderboard"]} == {"R_X": 1}

	pat = service.get_typology_and_patterns(project_id, **window)
	assert sum(b["flagged_count"] for b in pat["amount_brackets"]) == 1

	assert service.get_executive_overview(project_id)["kpis"]["gross_scanned_volume"] == 750.0
	assert any(k.startswith(f"warehouse/{project_id}/fact_transactions/") for k in storage.files)


def test_sar_dossier_omits_assigned_to_and_uses_resolved_by():
	"""ISS-045: SAR dossier identification omits assigned_to and reports resolved_by."""
	from usfds_core.services.insight_report.report_builder import ComplianceReportBuilder

	project_id = uuid4()
	case = Case(
		project_id=project_id,
		event_id="EV-SAR-1",
		user_id="U-SAR-1",
		tx_timestamp=datetime(2026, 11, 20, 14, 0, tzinfo=timezone.utc),
		amount=500.0,
		final_action=RuleAction.REJECT,
		dataset_artifact_id=None,
		case_code="CASE-2026-SAR1",
		model_score=0.92,
		status=CaseStatus.RESOLVED_FRAUD,
		priority=RiskLevel.CRITICAL,
		priority_score=90.0,
		resolution_reason="OTHER_FRAUD",
		resolution_summary="Confirmed fraudulent activity by investigation",
		resolved_at=datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc),
		resolved_by="analyst1",
	)
	dossier = ComplianceReportBuilder.build_sar_dossier(
		project_id=str(project_id),
		project_name="SAR Test",
		case=case,
		related_cases=[],
		audit_logs=[],
		blacklist_entries=[],
	)
	s1 = dossier["section_1_identification"]
	assert "assigned_to" not in s1
	assert s1["resolved_by"] == "analyst1"

	md = ComplianceReportBuilder.format_sar_markdown(dossier)
	assert "Assigned / Resolved" not in md
	assert "Resolved Analyst:" in md and "analyst1" in md


def _make_parquet_bytes(rows: list[dict]) -> bytes:
	buf = io.BytesIO()
	pd.DataFrame(rows).to_parquet(buf, index=False)
	return buf.getvalue()


def test_overview_missed_fraud_vdr_bps_and_insult_rate_separation():
	"""SUC-22, ISS-046: Missed Fraud/VDR/bps, Customer Insult Rate FP/(TN+FP), and REJECT vs REVIEW friction separation."""
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	project_id = uuid4()
	job_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="VDR & Insult"))

	rows = []
	# 10 TP REJECT ($500 each = $5,000)
	for i in range(10):
		rows.append({
			"event_id": f"TP-REJ-{i}", "user_id": f"U-TP-{i}", "timestamp": "2026-11-01T10:00:00Z",
			"amount": 500.0, "model_score": 0.95, "rule_action": "REJECT", "final_action": "REJECT",
			"is_flagged": 1, "triggered_rules": json.dumps(["R1"]), "label": 1,
		})
	# 10 TP REVIEW ($300 each = $3,000) -> total TP$ = $8,000
	for i in range(10):
		rows.append({
			"event_id": f"TP-REV-{i}", "user_id": f"U-TP-{i}", "timestamp": "2026-11-01T11:00:00Z",
			"amount": 300.0, "model_score": 0.70, "rule_action": "ALLOW", "final_action": "REVIEW",
			"is_flagged": 1, "triggered_rules": "[]", "label": 1,
		})
	# 5 FN ALLOW ($400 each = $2,000 missed fraud) -> VDR = 8000 / 10000 = 0.80
	for i in range(5):
		rows.append({
			"event_id": f"FN-{i}", "user_id": f"U-FN-{i}", "timestamp": "2026-11-01T12:00:00Z",
			"amount": 400.0, "model_score": 0.20, "rule_action": "ALLOW", "final_action": "ALLOW",
			"is_flagged": 0, "triggered_rules": "[]", "label": 1,
		})
	# 5 FP REJECT ($200 each = $1,000 hard false decline)
	for i in range(5):
		rows.append({
			"event_id": f"FP-REJ-{i}", "user_id": f"U-FP-R-{i}", "timestamp": "2026-11-01T13:00:00Z",
			"amount": 200.0, "model_score": 0.85, "rule_action": "REJECT", "final_action": "REJECT",
			"is_flagged": 1, "triggered_rules": json.dumps(["R1"]), "label": 0,
		})
	# 10 FP REVIEW ($100 each = $1,000 soft review friction) -> total FP = 15 ($2,000)
	for i in range(10):
		rows.append({
			"event_id": f"FP-REV-{i}", "user_id": f"U-FP-V-{i}", "timestamp": "2026-11-01T14:00:00Z",
			"amount": 100.0, "model_score": 0.60, "rule_action": "ALLOW", "final_action": "REVIEW",
			"is_flagged": 1, "triggered_rules": "[]", "label": 0,
		})
	# 60 TN ALLOW ($100 each = $6,000) -> TN+FP = 75, Gross$ = 5000+3000+2000+1000+1000+6000 = $18,000
	for i in range(60):
		rows.append({
			"event_id": f"TN-{i}", "user_id": f"U-TN-{i}", "timestamp": "2026-11-01T15:00:00Z",
			"amount": 100.0, "model_score": 0.05, "rule_action": "ALLOW", "final_action": "ALLOW",
			"is_flagged": 0, "triggered_rules": "[]", "label": 0,
		})
	assert len(rows) == 100

	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.files[path] = _make_parquet_bytes(rows)
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="Overview 100",
		output_path=path, score_threshold=0.5, status=DetectionJobStatus.COMPLETED,
	))
	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([]), audit_repo=case_store, file_storage=storage, analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)

	ov = service.get_executive_overview(project_id, label_source="VERIFIED_WITH_DATASET_FALLBACK")
	kpis = ov["kpis"]
	assert kpis["gross_scanned_count"] == 100
	assert kpis["gross_scanned_volume"] == 18000.0
	assert kpis["confirmed_fraud_loss_prevented"] == 8000.0
	assert kpis["missed_fraud_amount"] == 2000.0
	assert kpis["missed_fraud_count"] == 5
	assert kpis["value_detection_rate"] == pytest.approx(0.8, abs=1e-4)
	assert kpis["net_fraud_loss_bps"] == pytest.approx((2000.0 / 18000.0) * 10000.0, abs=0.05)
	# Customer Insult Rate = FP / (TN + FP) = 15 / 75 = 0.20 (NOT 15 / 35)
	assert kpis["customer_insult_rate"] == pytest.approx(15.0 / 75.0, abs=1e-4)
	assert kpis["insult_rate"] == pytest.approx(15.0 / 75.0, abs=1e-4)
	assert kpis["hard_false_decline_amount"] == 1000.0
	assert kpis["hard_false_decline_count"] == 5
	assert kpis["soft_review_friction_amount"] == 1000.0
	assert kpis["soft_review_friction_count"] == 10


def test_overview_verified_only_returns_null_for_fn_tn_metrics_and_monotonic_funnel():
	"""SUC-22, BR-IR-02, BR-IR-04: VERIFIED_ONLY returns None for FN/TN metrics and 4-stage funnel is strictly monotonic."""
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	project_id = uuid4()
	job_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="Verified Only"))

	rows = []
	for i in range(100):
		is_flagged = 1 if i < 10 else 0
		rows.append({
			"event_id": f"EV-{i}", "user_id": f"U-{i}", "timestamp": "2026-11-01T10:00:00Z",
			"amount": 100.0, "model_score": 0.8 if is_flagged else 0.1,
			"rule_action": "ALLOW", "final_action": "REVIEW" if is_flagged else "ALLOW",
			"is_flagged": is_flagged, "triggered_rules": "[]", "label": 1 if i < 15 else 0,
		})

	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.files[path] = _make_parquet_bytes(rows)
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="Monotonic Job",
		output_path=path, score_threshold=0.5, status=DetectionJobStatus.COMPLETED,
	))

	# 4 cases created (EV-0..3), 2 closed (EV-0 fraud, EV-1 legit)
	for i in range(4):
		status = CaseStatus.OPEN
		verified_at = None
		if i == 0:
			status = CaseStatus.RESOLVED_FRAUD
			verified_at = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
		elif i == 1:
			status = CaseStatus.RESOLVED_LEGITIMATE
			verified_at = datetime(2026, 11, 1, 13, 0, tzinfo=timezone.utc)
		case_store.cases.append(Case(
			project_id=project_id, event_id=f"EV-{i}", user_id=f"U-{i}",
			tx_timestamp=datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc), amount=100.0,
			final_action=RuleAction.REVIEW, dataset_artifact_id=None, detection_job_id=job_id,
			status=status, resolved_at=verified_at,
		))

	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([]), audit_repo=case_store, file_storage=storage, analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)
	ov = service.get_executive_overview(project_id, label_source="VERIFIED_ONLY")
	kpis = ov["kpis"]
	assert kpis["ground_truth_coverage"] == "FLAGGED_ONLY"
	assert kpis["missed_fraud_amount"] is None
	assert kpis["value_detection_rate"] is None
	assert kpis["net_fraud_loss_bps"] is None
	assert kpis["customer_insult_rate"] is None

	funnel_counts = [stage["tx_count"] for stage in ov["funnel"]]
	assert funnel_counts == [100, 10, 4, 2]
	assert funnel_counts[0] >= funnel_counts[1] >= funnel_counts[2] >= funnel_counts[3]


def test_overview_case_sla_mttr_aging_and_daily_trends():
	"""SUC-22, BR-IR-05, ISS-046: Case SLA/MTTR/Aging/Analyst stats and daily financial trends by tx_timestamp."""
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	project_id = uuid4()
	job_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="SLA & Trends"))

	rows = [
		{"event_id": "D1-1", "user_id": "U1", "timestamp": "2026-11-01T08:00:00Z", "amount": 200.0,
		 "model_score": 0.9, "rule_action": "ALLOW", "final_action": "REJECT", "triggered_rules": "[]", "label": 1},
		{"event_id": "D2-1", "user_id": "U2", "timestamp": "2026-11-02T09:00:00Z", "amount": 150.0,
		 "model_score": 0.8, "rule_action": "ALLOW", "final_action": "REVIEW", "triggered_rules": "[]", "label": 0},
		{"event_id": "D3-1", "user_id": "U3", "timestamp": "2026-11-03T10:00:00Z", "amount": 500.0,
		 "model_score": 0.1, "rule_action": "ALLOW", "final_action": "ALLOW", "triggered_rules": "[]", "label": 1},
		{"event_id": "D3-2", "user_id": "U4", "timestamp": "2026-11-03T12:00:00Z", "amount": 300.0,
		 "model_score": 0.85, "rule_action": "ALLOW", "final_action": "REVIEW", "triggered_rules": "[]", "label": 1},
	]
	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.files[path] = _make_parquet_bytes(rows)
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="Multi-day Scan",
		output_path=path, score_threshold=0.5, status=DetectionJobStatus.COMPLETED,
	))

	base_t = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
	from datetime import timedelta
	case_store.cases.extend([
		# 2h resolution on CRITICAL (<= 4h -> within SLA)
		Case(
			project_id=project_id, event_id="D1-1", user_id="U1", tx_timestamp=base_t, amount=200.0,
			final_action=RuleAction.REJECT, dataset_artifact_id=None, detection_job_id=job_id,
			status=CaseStatus.RESOLVED_FRAUD, priority=RiskLevel.CRITICAL,
			created_at=base_t, resolved_at=base_t + timedelta(hours=2), resolved_by="analyst_a",
		),
		# 6h resolution on CRITICAL (> 4h -> SLA breach)
		Case(
			project_id=project_id, event_id="D2-1", user_id="U2", tx_timestamp=base_t + timedelta(days=1), amount=150.0,
			final_action=RuleAction.REVIEW, dataset_artifact_id=None, detection_job_id=job_id,
			status=CaseStatus.RESOLVED_LEGITIMATE, priority=RiskLevel.CRITICAL,
			created_at=base_t, resolved_at=base_t + timedelta(hours=6), resolved_by="analyst_a",
		),
		# 30h resolution on HIGH (> 24h -> SLA breach)
		Case(
			project_id=project_id, event_id="D3-2", user_id="U4", tx_timestamp=base_t + timedelta(days=2), amount=300.0,
			final_action=RuleAction.REVIEW, dataset_artifact_id=None, detection_job_id=job_id,
			status=CaseStatus.RESOLVED_FRAUD, priority=RiskLevel.HIGH,
			created_at=base_t, resolved_at=base_t + timedelta(hours=30), resolved_by="analyst_b",
		),
		# 80h resolution on MEDIUM (> 72h -> SLA breach)
		Case(
			project_id=project_id, event_id="D4-1", user_id="U5", tx_timestamp=base_t + timedelta(days=2), amount=100.0,
			final_action=RuleAction.REVIEW, dataset_artifact_id=None, detection_job_id=job_id,
			status=CaseStatus.RESOLVED_FRAUD, priority=RiskLevel.MEDIUM,
			created_at=base_t, resolved_at=base_t + timedelta(hours=80), resolved_by="analyst_b",
		),
	])

	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([]), audit_repo=case_store, file_storage=storage, analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)
	ov = service.get_executive_overview(project_id)

	sla = ov["case_sla"]
	# Sorted durations: [2, 6, 30, 80] -> P50 = 18.0
	assert sla["mttr_p50_hours"] == pytest.approx(18.0, abs=0.1)
	assert sla["mttr_p90_hours"] >= 60.0
	assert sla["sla_breach_count"] == 3
	assert sla["sla_breach_rate"] == pytest.approx(0.75, abs=1e-4)
	assert len(sla["aging_buckets"]) == 4
	analysts = {a["analyst"]: a for a in sla["analyst_stats"]}
	assert set(analysts.keys()) == {"analyst_a", "analyst_b"}
	assert analysts["analyst_a"]["resolved_count"] == 2
	assert analysts["analyst_b"]["sla_breach_count"] == 2

	trends = ov["financial_trends"]
	assert len(trends) == 3
	assert all(pt["granularity"] == "DAY" for pt in trends)
	assert [pt["date"] for pt in trends] == ["2026-11-01", "2026-11-02", "2026-11-03"]


def test_effectiveness_rule_unique_catch_far_small_sample_and_fp_fn_samples():
	"""SUC-23, BR-IR-04, ISS-046: Rule Unique Catch, FAR, Small Sample flag (n<30), and FP/FN samples."""
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	rule_repo = InMemoryRuleRepository()
	rule_ver_repo = InMemoryRuleVersionRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	project_id = uuid4()
	job_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="Rule Unique Catch"))

	r_unique = Rule(project_id=project_id, rule_code="R_UNIQUE", name="Unique Rule", description="Unique")
	rv_u = RuleVersion(rule_id=r_unique.rule_id, version_number=1, condition={">": [{"var": "amount"}, 100]}, action=RuleAction.REJECT)
	r_unique.current_version_id = rv_u.rule_version_id
	rule_repo.save(r_unique)
	rule_ver_repo.save(rv_u)

	r_red = Rule(project_id=project_id, rule_code="R_REDUNDANT", name="Redundant Rule", description="Redundant")
	rv_r = RuleVersion(rule_id=r_red.rule_id, version_number=1, condition={">": [{"var": "amount"}, 10]}, action=RuleAction.REVIEW)
	r_red.current_version_id = rv_r.rule_version_id
	rule_repo.save(r_red)
	rule_ver_repo.save(rv_r)

	rows = [
		# Unique catch by R_UNIQUE only (score 0.2 < 0.5, label=1)
		{"event_id": "EV-U1", "user_id": "U1", "timestamp": "2026-11-01T10:00:00Z", "amount": 900.0,
		 "model_score": 0.20, "rule_action": "REJECT", "final_action": "REJECT",
		 "triggered_rules": json.dumps(["R_UNIQUE"]), "label": 1},
		# Overlaps with AI (score 0.9 >= 0.5, label=1) -> NOT unique catch for R_REDUNDANT
		{"event_id": "EV-R-TP", "user_id": "U2", "timestamp": "2026-11-01T11:00:00Z", "amount": 500.0,
		 "model_score": 0.90, "rule_action": "REVIEW", "final_action": "REVIEW",
		 "triggered_rules": json.dumps(["R_REDUNDANT"]), "label": 1},
		# 3 FPs from R_REDUNDANT
		{"event_id": "EV-R-FP1", "user_id": "U3", "timestamp": "2026-11-01T12:00:00Z", "amount": 50.0,
		 "model_score": 0.10, "rule_action": "REVIEW", "final_action": "REVIEW",
		 "triggered_rules": json.dumps(["R_REDUNDANT"]), "label": 0},
		{"event_id": "EV-R-FP2", "user_id": "U4", "timestamp": "2026-11-01T13:00:00Z", "amount": 60.0,
		 "model_score": 0.15, "rule_action": "REVIEW", "final_action": "REVIEW",
		 "triggered_rules": json.dumps(["R_REDUNDANT"]), "label": 0},
		{"event_id": "EV-R-FP3", "user_id": "U5", "timestamp": "2026-11-01T14:00:00Z", "amount": 70.0,
		 "model_score": 0.20, "rule_action": "REVIEW", "final_action": "REVIEW",
		 "triggered_rules": json.dumps(["R_REDUNDANT"]), "label": 0},
		# 1 System FN (missed fraud)
		{"event_id": "EV-FN-1", "user_id": "U6", "timestamp": "2026-11-01T15:00:00Z", "amount": 1200.0,
		 "model_score": 0.12, "rule_action": "ALLOW", "final_action": "ALLOW",
		 "triggered_rules": "[]", "label": 1},
	]
	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.files[path] = _make_parquet_bytes(rows)
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="Rule Eval",
		output_path=path, score_threshold=0.5, status=DetectionJobStatus.COMPLETED,
	))

	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([]), audit_repo=case_store,
		rule_repo=rule_repo, rule_version_repo=rule_ver_repo, file_storage=storage, analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)
	eff = service.get_effectiveness_analysis(project_id)
	by_code = {r["rule_code"]: r for r in eff["rule_leaderboard"]}

	assert by_code["R_UNIQUE"]["unique_catch_count"] == 1
	assert by_code["R_UNIQUE"]["unique_catch_amount"] == 900.0
	assert by_code["R_UNIQUE"]["is_small_sample"] is True

	assert by_code["R_REDUNDANT"]["unique_catch_count"] == 0
	assert by_code["R_REDUNDANT"]["unique_catch_amount"] == 0.0
	assert by_code["R_REDUNDANT"]["false_alert_rate"] == pytest.approx(3.0 / 4.0, abs=1e-4)
	assert by_code["R_REDUNDANT"]["is_small_sample"] is True
	assert len(by_code["R_REDUNDANT"]["fp_samples"]) == 3
	assert [s["event_id"] for s in eff["fn_samples"]] == ["EV-FN-1"]


def test_effectiveness_calibration_lift_ks_psi_and_dual_threshold_simulator():
	"""SUC-23, ISS-046: Calibration (equal_width/equal_count), Brier/ECE/KS, Lift/Gain, PSI drift, Dual-Threshold Simulator."""
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	project_id = uuid4()
	job_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="Model Health & Drift"))

	rows = []
	# Period 1 (30 txs): low scores for legit, high for some fraud
	for i in range(30):
		is_fraud = 1 if i >= 24 else 0
		score = 0.85 if is_fraud else round(0.05 + (i % 5) * 0.03, 2)
		action = "REJECT" if score >= 0.8 else "ALLOW"
		rows.append({
			"event_id": f"P1-{i}", "user_id": f"U1-{i}",
			"timestamp": f"2026-11-01T{i % 24:02d}:00:00Z",
			"amount": 250.0 if is_fraud else 50.0,
			"model_score": score, "rule_action": "ALLOW", "final_action": action,
			"triggered_rules": "[]", "label": is_fraud,
		})
	# Period 2 (30 txs): clear distribution shift toward higher scores
	for i in range(30):
		is_fraud = 1 if i >= 18 else 0
		score = 0.92 if is_fraud else round(0.55 + (i % 5) * 0.07, 2)
		action = "REJECT" if score >= 0.8 else ("REVIEW" if score >= 0.5 else "ALLOW")
		rows.append({
			"event_id": f"P2-{i}", "user_id": f"U2-{i}",
			"timestamp": f"2026-11-10T{i % 24:02d}:00:00Z",
			"amount": 300.0 if is_fraud else 60.0,
			"model_score": score, "rule_action": "REVIEW" if i == 0 else "ALLOW",
			"final_action": "REVIEW" if (i == 0 and action == "ALLOW") else action,
			"triggered_rules": json.dumps(["R_SPIKE"]) if i == 0 else "[]",
			"label": is_fraud,
		})

	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.files[path] = _make_parquet_bytes(rows)
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="Drift 60",
		output_path=path, score_threshold=0.5, status=DetectionJobStatus.COMPLETED,
	))

	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([]), audit_repo=case_store, file_storage=storage, analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)
	eff = service.get_effectiveness_analysis(project_id)

	# Calibration modes & reliability fields (TN is NOT counted as FP in lowest bin)
	ew = eff["score_calibration_modes"]["equal_width"]
	ec = eff["score_calibration_modes"]["equal_count"]
	assert len(ew) == 10 and len(ec) >= 5
	low_bin = ew[0]
	assert "mean_predicted_score" in low_bin and "observed_fraud_rate" in low_bin
	assert low_bin["legit_count"] > 0
	assert low_bin["false_positive_count"] == 0

	mh = eff["model_health"]
	assert mh["brier_score"] is not None and 0.0 <= mh["brier_score"] <= 1.0
	assert mh["ece"] is not None and 0.0 <= mh["ece"] <= 1.0
	assert mh["ks_statistic"] is not None and mh["ks_statistic"] > 0.3

	# Lift & Gain curve
	lift = eff["lift_gain_curve"]
	assert [pt["top_pct"] for pt in lift] == [1, 2, 5, 10, 20, 30, 50, 100]
	assert lift[-1]["gain_count_pct"] == pytest.approx(1.0, abs=1e-4)

	# PSI Drift
	drift = eff["score_drift"]
	assert drift["psi"] is not None and drift["psi"] > 0.25
	assert drift["status"] == "SIGNIFICANT_SHIFT"

	# Dual-threshold simulator for both hybrid and model_only
	sim = eff["threshold_simulator"]
	assert len(sim["curve"]) == 19
	assert "hybrid" in sim["curve"][0] and "model_only" in sim["curve"][0]
	assert "hybrid" in sim["recommendations"] and "model_only" in sim["recommendations"]
	# At identical thresholds, hybrid review/flagged count >= model_only when rules hit
	pt_80 = next(p for p in sim["curve"] if abs(p["threshold"] - 0.8) < 0.01)
	assert pt_80["hybrid"]["flagged_count"] >= pt_80["model_only"]["flagged_count"]


def test_patterns_consistent_24h_segments_true_user_totals_and_watchlist_impact():
	"""SUC-24, BR-IR-04, ISS-046: Consistent 24h rates, multi-dim segment hit-rate, true user total_tx_count, watchlist impact."""
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	project_id = uuid4()
	job_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="Segments & Watchlist"))

	rows = [
		# U1 has 5 transactions: 2 flagged (1 fraud, 1 FP), 3 unflagged legit
		{"event_id": "U1-1", "user_id": "U1", "timestamp": "2026-11-01T02:00:00Z", "amount": 500.0,
		 "model_score": 0.9, "rule_action": "ALLOW", "final_action": "REJECT", "triggered_rules": "[]",
		 "label": 1, "merchant_category": "GAMBLING", "device_id": "DEV-BAD", "ip_address": "1.2.3.4"},
		{"event_id": "U1-2", "user_id": "U1", "timestamp": "2026-11-01T02:30:00Z", "amount": 100.0,
		 "model_score": 0.6, "rule_action": "ALLOW", "final_action": "REVIEW", "triggered_rules": "[]",
		 "label": 0, "merchant_category": "RETAIL", "device_id": "DEV-BAD", "ip_address": "1.2.3.4"},
		{"event_id": "U1-3", "user_id": "U1", "timestamp": "2026-11-01T10:00:00Z", "amount": 40.0,
		 "model_score": 0.1, "rule_action": "ALLOW", "final_action": "ALLOW", "triggered_rules": "[]",
		 "label": 0, "merchant_category": "RETAIL", "device_id": "DEV-OK", "ip_address": "5.6.7.8"},
		{"event_id": "U1-4", "user_id": "U1", "timestamp": "2026-11-01T10:15:00Z", "amount": 30.0,
		 "model_score": 0.1, "rule_action": "ALLOW", "final_action": "ALLOW", "triggered_rules": "[]",
		 "label": 0, "merchant_category": "RETAIL", "device_id": "DEV-OK", "ip_address": "5.6.7.8"},
		{"event_id": "U1-5", "user_id": "U1", "timestamp": "2026-11-01T10:30:00Z", "amount": 20.0,
		 "model_score": 0.1, "rule_action": "ALLOW", "final_action": "ALLOW", "triggered_rules": "[]",
		 "label": 0, "merchant_category": "RETAIL", "device_id": "DEV-OK", "ip_address": "5.6.7.8"},
		# Hour 14: 1 flagged FP, 0 confirmed fraud -> confirmed_fraud_rate MUST be 0.0, flagged_rate = 1.0
		{"event_id": "U2-1", "user_id": "U2", "timestamp": "2026-11-01T14:00:00Z", "amount": 80.0,
		 "model_score": 0.65, "rule_action": "ALLOW", "final_action": "REVIEW", "triggered_rules": "[]",
		 "label": 0, "merchant_category": "RETAIL", "device_id": "DEV-OK", "ip_address": "9.9.9.9"},
	]
	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.files[path] = _make_parquet_bytes(rows)
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="Patterns Scan",
		output_path=path, score_threshold=0.5, status=DetectionJobStatus.COMPLETED,
	))

	bl = EntityBlacklist(
		project_id=project_id, entity_type=BlacklistEntityType.USER_ID,
		entity_value="U1", reason="Repeat fraud", created_by="analyst",
	)
	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([bl]), audit_repo=case_store, file_storage=storage, analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)
	pat = service.get_typology_and_patterns(project_id)

	hour_14 = pat["hourly_distribution"][14]
	assert hour_14["confirmed_fraud_rate"] == 0.0
	assert hour_14["flagged_rate"] == 1.0

	seg = pat["segment_analytics"]
	assert seg["amount_brackets"]["available"] is True
	assert seg["merchant_category"]["available"] is True
	assert seg["device_id"]["available"] is True
	assert seg["ip_address"]["available"] is True
	gambling = next(i for i in seg["merchant_category"]["items"] if i["segment_value"] == "GAMBLING")
	assert gambling["hit_rate"] == 1.0
	assert gambling["detection_rate"] == 1.0
	assert gambling["missed_fraud_amount"] == 0.0
	assert gambling["lift"] > 1.0
	assert gambling["is_small_sample"] is True

	u1_sub = next(s for s in pat["top_flagged_subjects"] if s["user_id"] == "U1")
	assert u1_sub["total_tx_count"] == 5
	assert u1_sub["flagged_tx_count"] == 2
	assert pat["watchlist_summary"]["matched_tx_count"] == 5
	assert pat["watchlist_summary"]["matched_amount"] == 690.0


def test_compliance_html_export_renders_structured_report_without_raw_pre():
	"""SUC-25, BR-IR-03, ISS-046: HTML export renders structured tables and @media print for SAR and Executive."""
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	project_id = uuid4()
	job_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="HTML Export Audit"))

	rows = [
		{"event_id": "E1", "user_id": "U1", "timestamp": "2026-11-01T10:00:00Z", "amount": 500.0,
		 "model_score": 0.9, "rule_action": "REJECT", "final_action": "REJECT",
		 "triggered_rules": json.dumps(["R1"]), "label": 1},
		{"event_id": "E2", "user_id": "U2", "timestamp": "2026-11-01T11:00:00Z", "amount": 100.0,
		 "model_score": 0.1, "rule_action": "ALLOW", "final_action": "ALLOW",
		 "triggered_rules": "[]", "label": 1},
	]
	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.files[path] = _make_parquet_bytes(rows)
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="HTML Scan",
		output_path=path, score_threshold=0.5, status=DetectionJobStatus.COMPLETED,
	))
	case = Case(
		project_id=project_id, event_id="E1", user_id="U1",
		tx_timestamp=datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc),
		amount=500.0, final_action=RuleAction.REJECT, dataset_artifact_id=None,
		detection_job_id=job_id, case_code="CASE-HTML-01", model_score=0.9,
		status=CaseStatus.RESOLVED_FRAUD, priority=RiskLevel.CRITICAL,
		resolution_reason="ACCOUNT_TAKEOVER", resolution_summary="Verified fraud",
		resolved_at=datetime(2026, 11, 1, 11, 0, tzinfo=timezone.utc), resolved_by="auditor",
	)
	case_store.cases.append(case)
	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([]), audit_repo=case_store, file_storage=storage, analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)

	exec_html, _, exec_mime = service.export_report(project_id, "executive", "html")
	exec_text = exec_html.decode("utf-8")
	assert "text/html" in exec_mime
	assert "<table" in exec_text
	assert "@media print" in exec_text
	assert "<pre>" not in exec_text
	assert "VDR" in exec_text and "Missed Fraud" in exec_text and "PSI" in exec_text

	sar_html, _, sar_mime = service.export_report(project_id, "sar", "html", case_id=case.case_id)
	sar_text = sar_html.decode("utf-8")
	assert "text/html" in sar_mime
	assert "<table" in sar_text
	assert "@media print" in sar_text
	assert "<pre>" not in sar_text
	assert "CASE-HTML-01" in sar_text


def test_analytic_engine_registry_resolves_and_rejects_unknown():
	"""ISS-067 / P-02: AnalyticEngineRegistry resolves registered engines and raises ValueError for unknown ids."""
	from contextlib import nullcontext
	from usfds_core.services.insight_report.olap_ports import (
		AnalyticEngineRegistry,
		IAnalyticEngineProvider,
	)

	class _FakeEngine(IAnalyticEngineProvider):
		def __init__(self, eid: str, name: str, sync: bool = False):
			self._eid = eid
			self._name = name
			self._sync = sync

		@property
		def engine_id(self) -> str:
			return self._eid

		@property
		def display_name(self) -> str:
			return self._name

		@property
		def requires_sync(self) -> bool:
			return self._sync

		def is_available(self):
			return True, None

		def ensure_schema(self) -> None:
			pass

		def sync_job_facts(self, job, file_storage) -> int:
			return 0

		def purge_project(self, project_id) -> None:
			pass

		def open_query_session(self, project_id, jobs, cases, label_source="VERIFIED_WITH_DATASET_FALLBACK", date_from=None, date_to=None):
			return nullcontext(None)

	registry = AnalyticEngineRegistry()
	duck = _FakeEngine("duckdb", "DuckDB", sync=False)
	ch = _FakeEngine("clickhouse", "ClickHouse", sync=True)
	registry.register(duck)
	registry.register(ch)

	assert registry.get("duckdb") is duck
	assert registry.get("ClickHouse") is ch
	assert registry.get("bigquery") is None
	assert registry.resolve("duckdb") is duck
	assert registry.resolve("clickhouse") is ch
	with pytest.raises(ValueError, match="Unknown OLAP analytic engine"):
		registry.resolve("bigquery")


def test_olap_sync_service_incremental_and_full_rebuild_updates_state():
	"""ISS-067: Incremental sync pushes only unsynced jobs; full_rebuild purges project and reloads all jobs."""
	from contextlib import nullcontext
	from usfds_core.domain.entities.enums import OlapSyncStatus
	from usfds_core.domain.entities.olap_sync import OlapSyncRecord
	from usfds_core.repositories.base_olap_sync_repo import IOlapSyncRepository
	from usfds_core.services.insight_report.olap_ports import IAnalyticEngineProvider
	from usfds_core.services.insight_report.olap_sync_service import OlapSyncService

	class _InMemoryOlapSyncRepo(IOlapSyncRepository):
		def __init__(self):
			self._rows: dict[tuple, OlapSyncRecord] = {}

		def upsert(self, record: OlapSyncRecord) -> OlapSyncRecord:
			key = (record.project_id, record.engine_id, record.detection_job_id)
			existing = self._rows.get(key)
			if existing is not None:
				record.sync_id = existing.sync_id
				record.created_at = existing.created_at
			self._rows[key] = record
			return record

		def get_by_project_engine_job(self, project_id, engine_id: str, detection_job_id):
			return self._rows.get((project_id, engine_id, detection_job_id))

		def list_by_project(self, project_id, engine_id=None):
			return [
				r for r in self._rows.values()
				if r.project_id == project_id and (engine_id is None or r.engine_id == engine_id)
			]

		def list_by_engine(self, engine_id: str):
			return [r for r in self._rows.values() if r.engine_id == engine_id]

		def fail_stale_syncing(self, engine_id: str, older_than, error_message: str) -> int:
			cnt = 0
			for r in self._rows.values():
				if r.engine_id == engine_id and r.status == OlapSyncStatus.SYNCING and r.updated_at < older_than:
					r.status = OlapSyncStatus.FAILED
					r.error_message = error_message
					cnt += 1
			return cnt

		def delete_by_project(self, project_id, engine_id=None) -> int:
			keys = [
				k for k in self._rows
				if k[0] == project_id and (engine_id is None or k[1] == engine_id)
			]
			for k in keys:
				del self._rows[k]
			return len(keys)

	class _FakePushEngine(IAnalyticEngineProvider):
		def __init__(self):
			self.synced_job_ids: list = []
			self.purged_projects: list = []
			self.schema_ensured = 0

		@property
		def engine_id(self) -> str:
			return "clickhouse"

		@property
		def display_name(self) -> str:
			return "ClickHouse"

		@property
		def requires_sync(self) -> bool:
			return True

		def is_available(self):
			return True, None

		def ensure_schema(self) -> None:
			self.schema_ensured += 1

		def sync_job_facts(self, job, file_storage) -> int:
			self.synced_job_ids.append(job.job_id)
			return int(job.total_records or 10)

		def purge_project(self, project_id) -> None:
			self.purged_projects.append(project_id)

		def open_query_session(self, project_id, jobs, cases, label_source="VERIFIED_WITH_DATASET_FALLBACK", date_from=None, date_to=None):
			return nullcontext(None)

	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	sync_repo = _InMemoryOlapSyncRepo()
	storage = _MemoryStorage()
	engine = _FakePushEngine()

	project_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="OLAP Sync Test"))

	job1 = DetectionJob(
		job_id=uuid4(), project_id=project_id, job_name="Job 1",
		output_path=f"datasets/{project_id}/inferences/j1/predictions.parquet",
		score_threshold=0.5, status=DetectionJobStatus.COMPLETED, total_records=25,
	)
	job2 = DetectionJob(
		job_id=uuid4(), project_id=project_id, job_name="Job 2",
		output_path=f"datasets/{project_id}/inferences/j2/predictions.parquet",
		score_threshold=0.5, status=DetectionJobStatus.COMPLETED, total_records=40,
	)
	job_repo.save(job1)
	job_repo.save(job2)

	# Pre-mark job1 as already SYNCED with matching fingerprint
	sync_repo.upsert(OlapSyncRecord(
		project_id=project_id,
		engine_id="clickhouse",
		detection_job_id=job1.job_id,
		status=OlapSyncStatus.SYNCED,
		records_synced=25,
		source_fingerprint=job1.output_path,
	))

	svc = OlapSyncService(
		analytic_engine=engine,
		olap_sync_repo=sync_repo,
		detection_job_repo=job_repo,
		project_repo=project_repo,
		file_storage=storage,
	)

	# 1. Incremental sync should only push job2
	inc_res = svc.sync_project(project_id, mode="incremental")
	assert inc_res.jobs_targeted == 1
	assert inc_res.jobs_synced == 1
	assert inc_res.records_synced == 40
	assert engine.synced_job_ids == [job2.job_id]
	assert engine.purged_projects == []

	rec2 = sync_repo.get_by_project_engine_job(project_id, "clickhouse", job2.job_id)
	assert rec2 is not None and rec2.status == OlapSyncStatus.SYNCED and rec2.records_synced == 40

	# 2. Full rebuild should purge project and reload both jobs
	engine.synced_job_ids.clear()
	full_res = svc.sync_project(project_id, mode="full_rebuild")
	assert engine.purged_projects == [project_id]
	assert full_res.jobs_targeted == 2
	assert full_res.jobs_synced == 2
	assert full_res.records_synced == 65
	assert set(engine.synced_job_ids) == {job1.job_id, job2.job_id}

	status = svc.get_engine_status(project_id)
	assert status.engine_id == "clickhouse"
	assert status.available is True
	assert status.synced_jobs == 2
	assert status.pending_jobs == 0
	assert status.total_records_synced == 65


def _custom_report_service(rows_by_job: dict[str, list[dict]], cases: Optional[list[Case]] = None):
	"""Builds an InsightReportService over in-memory storage with one COMPLETED job per entry of `rows_by_job`."""
	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	storage = _MemoryStorage()
	case_store = _MemoryCaseStore()
	case_store.cases.extend(cases or [])
	project_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="Custom Report"))
	for job_name, rows in rows_by_job.items():
		job_id = uuid4()
		path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
		storage.files[path] = _make_parquet_bytes(rows)
		job_repo.save(DetectionJob(
			job_id=job_id, project_id=project_id, job_name=job_name,
			output_path=path, score_threshold=0.5, status=DetectionJobStatus.COMPLETED,
		))
	service = InsightReportService(
		project_repo=project_repo, detection_job_repo=job_repo, case_repo=case_store,
		blacklist_repo=_MemoryBlacklistRepo([]), audit_repo=case_store, file_storage=storage,
		analytic_engine=_TestDuckDBAnalyticEngine(storage),
	)
	return service, project_id


def _tx(event_id: str, amount: float, final_action: str = "ALLOW", label=None, hour: int = 10, flagged: int = 0) -> dict:
	if flagged and final_action == "ALLOW":
		final_action = "REVIEW"  # the warehouse derives is_flagged from the final action
	return {
		"event_id": event_id, "user_id": f"U-{event_id}", "timestamp": f"2026-11-01T{hour:02d}:00:00Z",
		"amount": amount, "model_score": 0.5, "rule_action": "ALLOW", "final_action": final_action,
		"is_flagged": flagged, "triggered_rules": "[]", "label": label,
	}


def test_custom_report_group_by_matches_hand_computed_totals():
	"""ISS-069, C5: group-by totals equal hand-computed values and the same event scanned by 2 jobs counts once."""
	e3 = _tx("E3", 200.0, "REVIEW", label=0, flagged=1)
	service, project_id = _custom_report_service({
		"Job A": [_tx("E1", 50.0, label=0), _tx("E2", 100.0, label=0), e3, _tx("E4", 300.0, "REVIEW", label=1, flagged=1)],
		"Job B": [e3, _tx("E5", 1000.0, "REJECT", label=1, flagged=1)],
	})
	result = service.run_custom_report(project_id, {
		"measures": ["tx_count", "total_amount"], "dimensions": ["final_action"], "chart_type": "BAR",
	})
	by_action = {r["final_action"]: r for r in result["rows"]}
	assert by_action["ALLOW"]["tx_count"] == 2 and by_action["ALLOW"]["total_amount"] == 150.0
	assert by_action["REVIEW"]["tx_count"] == 2 and by_action["REVIEW"]["total_amount"] == 500.0
	assert by_action["REJECT"]["tx_count"] == 1 and by_action["REJECT"]["total_amount"] == 1000.0
	assert sum(r["tx_count"] for r in result["rows"]) == 5  # E3 deduplicated by event_id
	assert [c["key"] for c in result["columns"]] == ["final_action", "tx_count", "total_amount"]
	assert result["truncated"] is False

	kpi = service.run_custom_report(project_id, {"measures": ["tx_count", "flag_rate"], "dimensions": [], "chart_type": "KPI"})
	assert kpi["rows"][0]["tx_count"] == 5
	assert kpi["rows"][0]["flag_rate"] == pytest.approx(3 / 5)


def test_custom_report_label_measures_stay_in_unit_interval_and_skip_unverified():
	"""INV-013, BR-IR-04: label-based rates ignore unlabeled rows, stay in [0,1] or null, and flag small samples."""
	rows = [_tx("S1", 5.0, label=1, flagged=1), _tx("S2", 6.0, label=0, flagged=1)]
	rows += [_tx(f"S-U{i}", 7.0, label=None) for i in range(3)]  # MICRO band: 2 labeled + 3 unlabeled
	rows += [_tx(f"M-U{i}", 50.0, label=None) for i in range(3)]  # SMALL band: all unlabeled
	rows += [_tx(f"L{i}", 600.0, label=1 if i < 15 else 0, flagged=1) for i in range(30)]  # LARGE band: n = 30, all flagged
	service, project_id = _custom_report_service({"Job": rows})
	result = service.run_custom_report(project_id, {
		"measures": ["labeled_fraud_rate", "verified_precision"], "dimensions": ["amount_band"], "chart_type": "BAR",
	})
	labels = {band_id: label for band_id, label, _, _ in AMOUNT_BRACKET_SPECS}
	by_band = {r["amount_band"]: r for r in result["rows"]}
	micro, small, large = by_band[labels["MICRO"]], by_band[labels["SMALL"]], by_band[labels["LARGE"]]

	assert micro["labeled_fraud_rate"] == pytest.approx(0.5)  # 1 / 2 labeled, unlabeled rows excluded
	assert micro["is_small_sample"] is True
	assert small["labeled_fraud_rate"] is None and small["verified_precision"] is None
	assert large["labeled_fraud_rate"] == pytest.approx(0.5)
	assert large["verified_precision"] == pytest.approx(0.5)  # 15 of 30 flagged rows are fraud
	assert large["is_small_sample"] is False
	for row in result["rows"]:
		for key in ("labeled_fraud_rate", "verified_precision"):
			assert row[key] is None or 0.0 <= row[key] <= 1.0


def test_custom_report_respects_label_source_verified_only():
	"""BR-IR-02: VERIFIED_ONLY ignores dataset labels when no case exists."""
	service, project_id = _custom_report_service({"Job": [_tx("A", 10.0, label=1), _tx("B", 20.0, label=0)]})
	spec = {"measures": ["confirmed_fraud_count", "labeled_fraud_rate"], "dimensions": [], "chart_type": "KPI"}
	fallback = service.run_custom_report(project_id, spec, label_source="VERIFIED_WITH_DATASET_FALLBACK")
	assert fallback["rows"][0]["confirmed_fraud_count"] == 1
	verified_only = service.run_custom_report(project_id, spec, label_source="VERIFIED_ONLY")
	assert verified_only["rows"][0]["confirmed_fraud_count"] == 0
	assert verified_only["rows"][0]["labeled_fraud_rate"] is None
	assert verified_only["label_source"] == "VERIFIED_ONLY"


def test_custom_report_marks_truncated_when_rows_exceed_limit():
	"""INV-007: the engine returns at most `limit` rows and reports truncation."""
	service, project_id = _custom_report_service({"Job": [_tx(f"H{h}", 10.0, hour=h) for h in range(8)]})
	result = service.run_custom_report(project_id, {
		"measures": ["tx_count"], "dimensions": ["hour_utc"], "chart_type": "LINE", "limit": 5,
	})
	assert len(result["rows"]) == 5
	assert result["truncated"] is True
	assert result["row_limit"] == 5


def test_custom_report_unknown_project_raises_lookup_error():
	service, _ = _custom_report_service({})
	with pytest.raises(LookupError):
		service.run_custom_report(uuid4(), {"measures": ["tx_count"], "dimensions": [], "chart_type": "KPI"})


def test_custom_report_filters_run_through_duckdb_including_not_in_and_tx_date():
	"""Review gap: filters (in / not_in / tx_date at day grain) execute against v_transactions with bound parameters."""
	service, project_id = _custom_report_service({"Job": [
		_tx("F1", 10.0, "ALLOW"), _tx("F2", 20.0, "REVIEW", flagged=1), _tx("F3", 30.0, "REJECT", flagged=1),
	]})
	base = {"measures": ["tx_count"], "dimensions": [], "chart_type": "KPI"}
	only_review = service.run_custom_report(project_id, {**base, "filters": [{"dimension": "final_action", "op": "in", "values": ["REVIEW"]}]})
	assert only_review["rows"][0]["tx_count"] == 1
	not_allow = service.run_custom_report(project_id, {**base, "filters": [{"dimension": "final_action", "op": "not_in", "values": ["ALLOW"]}]})
	assert not_allow["rows"][0]["tx_count"] == 2
	by_day = service.run_custom_report(project_id, {**base, "time_grain": "week", "filters": [{"dimension": "tx_date", "op": "eq", "values": ["2026-11-01"]}]})
	assert by_day["rows"][0]["tx_count"] == 3
	no_match = service.run_custom_report(project_id, {**base, "filters": [{"dimension": "tx_date", "op": "eq", "values": ["2030-01-01"]}]})
	assert no_match["rows"][0]["tx_count"] == 0
