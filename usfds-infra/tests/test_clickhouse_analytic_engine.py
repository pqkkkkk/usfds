"""M2 acceptance tests: ClickHouseAnalyticEngine DDL, dialect, scoping, sync & unavailable behavior (ISS-067)."""

from datetime import datetime, timezone
import json
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from usfds_core.domain.entities.case import Case, CaseStatus
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, RiskLevel, RuleAction
from usfds_core.services.insight_report.engine import SqlInsightEngine


class _FakeQueryResult:
	def __init__(self, result_rows):
		self.result_rows = result_rows


class _FakeClickHouseClient:
	"""Captures DDL commands, batch inserts, and parameterized queries for ClickHouse contract verification."""

	def __init__(self, session_id: str | None = None):
		self.session_id = session_id
		self.commands: list[tuple[str, dict | None]] = []
		self.inserts: list[tuple[str, list, list[str]]] = []
		self.queries: list[tuple[str, dict | None]] = []
		self.closed = False

	def command(self, sql: str, parameters: dict | None = None):
		self.commands.append((sql, parameters))
		return None

	def insert(self, table: str, data: list, column_names: list[str] | None = None):
		self.inserts.append((table, list(data), list(column_names or [])))

	def query(self, sql: str, parameters: dict | None = None):
		self.queries.append((sql, parameters))
		normalized = " ".join(sql.split()).upper()
		if "SELECT COUNT(*) FROM V_TRANSACTIONS WHERE TX_TIMESTAMP IS NOT NULL" in normalized:
			return _FakeQueryResult([(2,)])
		if "MAX(CASE WHEN HAS_LABEL_COL" in normalized:
			return _FakeQueryResult([(1,)])
		if "GROSS_COUNT" in normalized and "UNFLAGGED_KNOWN_COUNT" in normalized:
			return _FakeQueryResult([(2, 600.0, 1, 500.0, 1, 0, 1, 500.0, 0, 0.0, 0, 0.0, 0, 0.0, 0, 0.0, 1, 100.0, 1)])
		if "DAY_KEY" in normalized:
			return _FakeQueryResult([("2026-11-01", 2, 600.0, 1, 1, 500.0, 0.0, 0.0, 0.0)])
		if "TOTAL_CAUGHT" in normalized:
			return _FakeQueryResult([(1, 500.0, 0, 0.0, 0, 0.0, 1, 500.0)])
		if "ARRAY JOIN RULE_CODES" in normalized and "RANKED_FP" not in normalized:
			return _FakeQueryResult([("R1", 1, 1, 0, 0, 500.0, 0.0, "REJECT")])
		if "ARRAYELEMENT(RULE_CODES, 1)" in normalized:
			return _FakeQueryResult([])
		if "RANKED_FP" in normalized:
			return _FakeQueryResult([])
		if "FROM V_TRANSACTIONS WHERE IS_FLAGGED = 0 AND EFFECTIVE_LABEL = 1" in normalized:
			return _FakeQueryResult([])
		if "MEAN_PRED_VERIFIED" in normalized and "BUCKET_ID" in normalized:
			return _FakeQueryResult([(1, 0.1, 0.9, 2, 2, 1, 1, 0, 0, 500.0, 0.0, 0.5, 0.5)])
		if "MEAN_PRED_VERIFIED" in normalized:
			return _FakeQueryResult([(0, 0, 0, 0, 0, 0, 0.0, 0.0, float("nan"), float("nan"))])
		if "(MODEL_SCORE - EFFECTIVE_LABEL) * (MODEL_SCORE - EFFECTIVE_LABEL)" in normalized and "MV_ID" not in normalized:
			return _FakeQueryResult([(0.01, 2)])
		if "CUM_POS" in normalized:
			return _FakeQueryResult([(1.0,)])
		if "TOTAL_FRAUD_CNT" in normalized:
			return _FakeQueryResult([(2, 1, 500.0)])
		if "ROW_NUMBER() OVER (ORDER BY MODEL_SCORE DESC" in normalized:
			return _FakeQueryResult([(1, 1, 500.0), (2, 0, 100.0)])
		if "SELECT COUNT(*) FROM V_TRANSACTIONS" == normalized:
			return _FakeQueryResult([(2,)])
		if "MO_FLG_CNT" in normalized:
			return _FakeQueryResult([(1, 1, 500.0, 0, 0.0, 1, 1, 500.0, 0, 0.0, 1, 1, 500.0, 0, 0.0)])
		if "BASELINE_FP" in normalized:
			return _FakeQueryResult([(2, 1, 500.0, 0)])
		if "MV_ID" in normalized:
			return _FakeQueryResult([])
		if "HOUR_UTC" in normalized:
			return _FakeQueryResult([(2, 2, 1, 1, 600.0, 500.0)])
		if "HAVING COALESCE(SUM" in normalized:
			return _FakeQueryResult([("U1", 1, 1, 1, 0, 500.0, 500.0, 0.95)])
		if "SELECT COUNT(*) FROM V_TRANSACTIONS WHERE " in normalized:
			return _FakeQueryResult([(0,)])
		return _FakeQueryResult([(2, 1, 1, 0, 0, 1, 600.0, 500.0, 500.0, 0.0)])

	def close(self):
		self.closed = True


def test_clickhouse_analytic_engine_dialect_ddl_scoping_and_unavailable(local_storage, monkeypatch):
	"""ISS-067 / INV-002 / INV-016: ClickHouseAnalyticEngine unavailable check, ReplacingMergeTree DDL, dialect, session v_cases, project_id scoping."""
	from usfds_infra.analytics.clickhouse_engine import (
		ClickHouseAnalyticEngine,
		ClickHouseConfig,
		ClickHouseSqlDialect,
	)

	# 1. Unavailable when host missing
	unconfigured = ClickHouseAnalyticEngine(config=ClickHouseConfig(host=""))
	ok, reason = unconfigured.is_available()
	assert ok is False
	assert reason is not None and "USFDS_CLICKHOUSE_HOST" in reason

	# 2. Unavailable when clickhouse_connect driver not installed
	monkeypatch.setattr("importlib.util.find_spec", lambda name: None if name == "clickhouse_connect" else object())
	missing_driver = ClickHouseAnalyticEngine(config=ClickHouseConfig(host="ch.internal"))
	ok_drv, reason_drv = missing_driver.is_available()
	assert ok_drv is False
	assert reason_drv is not None and "clickhouse-connect" in reason_drv

	# 3. Dialect primitives produce native ClickHouse SQL (null-safe toString for cast_str)
	dialect = ClickHouseSqlDialect()
	assert dialect.format_date_day("tx_timestamp") == "formatDateTime(tx_timestamp, '%Y-%m-%d')"
	assert dialect.cast_float("x") == "CAST(x AS Float64)"
	assert dialect.cast_str("x") == "toString(x)"
	assert dialect.cast_int("x") == "CAST(x AS Int64)"
	assert "parseDateTime64BestEffortOrNull(toString(" in dialect.safe_cast_timestamp("job_created_at")
	assert dialect.array_length("rule_codes") == "length(rule_codes)"
	assert dialect.array_first("rule_codes") == "arrayElement(rule_codes, 1)"
	unnested = dialect.unnest_rule_codes_subquery("v_transactions", ("amount",), where="is_flagged = 1")
	assert "ARRAY JOIN rule_codes AS code" in unnested and "WHERE is_flagged = 1" in unnested

	# 4. Contract tests with fake client factory
	created_clients: list[_FakeClickHouseClient] = []

	def _factory(session_id: str | None = None):
		client = _FakeClickHouseClient(session_id=session_id)
		created_clients.append(client)
		return client

	engine = ClickHouseAnalyticEngine(
		config=ClickHouseConfig(host="localhost", port=8123, database="usfds_test", batch_size=2),
		client_factory=_factory,
	)
	assert engine.engine_id == "clickhouse"
	assert engine.requires_sync is True
	assert engine.is_available() == (True, None)

	# ensure_schema emits ReplacingMergeTree(scanned_at) with project_id partitioning
	engine.ensure_schema()
	ddl_sql = "\n".join(cmd for cmd, _ in created_clients[-1].commands)
	assert "ReplacingMergeTree(scanned_at)" in ddl_sql
	assert "PARTITION BY (project_id" in ddl_sql
	assert "ORDER BY (project_id, event_id, job_id)" in ddl_sql

	# sync_job_facts streams batches with project_id column (0 pandas)
	project_id = uuid4()
	job_id = uuid4()
	parquet_key = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	rows = [
		{
			"event_id": f"EV-{i}", "user_id": f"U-{i}", "timestamp": "2026-11-01T02:00:00Z",
			"amount": 100.0 * (i + 1), "model_score": 0.9 if i == 0 else 0.1,
			"rule_action": "REJECT" if i == 0 else "ALLOW",
			"final_action": "REJECT" if i == 0 else "ALLOW",
			"triggered_rules": json.dumps(["R1"]) if i == 0 else "[]", "label": 1 if i == 0 else 0,
		}
		for i in range(3)
	]
	sink = pa.BufferOutputStream()
	pq.write_table(pa.Table.from_pylist(rows), sink)
	local_storage.save_bytes(parquet_key, sink.getvalue().to_pybytes())

	job = DetectionJob(
		job_id=job_id, project_id=project_id, job_name="CH Sync Job",
		output_path=parquet_key, score_threshold=0.5,
		status=DetectionJobStatus.COMPLETED, total_records=3,
	)
	synced_count = engine.sync_job_facts(job, local_storage)
	assert synced_count == 3
	sync_client = created_clients[-1]
	# batch_size=2 -> 2 insert batches (2 rows + 1 row), each scoped by project_id
	assert len(sync_client.inserts) == 2
	assert sync_client.inserts[0][2][0] == "project_id"
	assert all(r[0] == str(project_id) for batch in sync_client.inserts for r in batch[1])

	# open_query_session creates scoped session_id, TEMPORARY TABLE v_cases & v_transactions, parameterized project_id
	case = Case(
		project_id=project_id, event_id="EV-0", user_id="U-0",
		tx_timestamp=datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc), amount=500.0,
		final_action=RuleAction.REJECT, dataset_artifact_id=None, detection_job_id=job_id,
		model_score=0.9, status=CaseStatus.RESOLVED_FRAUD, priority=RiskLevel.CRITICAL,
		resolution_reason="ACCOUNT_TAKEOVER",
	)
	with engine.open_query_session(project_id=project_id, jobs=[job], cases=[case]) as session:
		sess_client = created_clients[-1]
		assert sess_client.session_id is not None and sess_client.session_id.startswith("usfds_")
		all_cmds = "\n".join(sql for sql, _ in sess_client.commands)
		assert "CREATE TEMPORARY TABLE v_cases" in all_cmds
		assert "CREATE TEMPORARY TABLE v_facts" in all_cmds
		assert "CREATE TEMPORARY TABLE v_transactions" in all_cmds
		assert "WITH facts AS" not in all_cmds
		assert "coalesce(c.event_id, '') != ''" in all_cmds
		assert "project_id = {project_id:String}" in all_cmds
		assert "ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY scanned_at DESC, job_id DESC)" in all_cmds
		# v_cases populated via insert
		assert any(tbl == "v_cases" and len(data) == 1 for tbl, data, _ in sess_client.inserts)

		# Run SqlInsightEngine end-to-end against ClickHouse session (verifying NaN sanitization & dialect)
		sql_engine = SqlInsightEngine(session=session, jobs=[job], cases=[case])
		ov = sql_engine.compute_executive_overview()
		eff = sql_engine.compute_effectiveness_analysis()
		pat = sql_engine.compute_typology_and_patterns()
		json.dumps({"ov": ov, "eff": eff, "pat": pat}, allow_nan=False)

		# Verify all queries executed through ClickHouseSqlDialect contain NO DuckDB-only syntax
		for q_sql, _ in sess_client.queries:
			q_upper = q_sql.upper()
			assert "QUALIFY " not in q_upper
			assert "NTILE(" not in q_upper
			assert "STRFTIME(" not in q_upper
			assert "FROM_JSON(" not in q_upper
			assert "LIST_EXTRACT(" not in q_upper
			assert "UNNEST(" not in q_upper
	assert sess_client.closed is True

	# purge_project uses parameterized project_id delete
	engine.purge_project(project_id)
	purge_sql, purge_params = created_clients[-1].commands[-1]
	assert "DELETE WHERE project_id = {project_id:String}" in purge_sql
	assert purge_params == {"project_id": str(project_id)}


def test_clickhouse_get_client_passes_top_level_session_id_and_omits_database_on_ensure_schema(monkeypatch):
	"""Regression for BLOCKER 3: clickhouse_connect.get_client receives top-level session_id and omits target db during ensure_schema()."""
	from types import SimpleNamespace
	from usfds_infra.analytics.clickhouse_engine import ClickHouseAnalyticEngine, ClickHouseConfig

	captured_calls: list[dict] = []

	def _fake_get_client(**kwargs):
		captured_calls.append(dict(kwargs))
		return _FakeClickHouseClient(session_id=kwargs.get("session_id"))

	fake_module = SimpleNamespace(get_client=_fake_get_client)
	monkeypatch.setattr("importlib.util.find_spec", lambda name: object() if name == "clickhouse_connect" else None)
	monkeypatch.setattr("importlib.import_module", lambda name: fake_module if name == "clickhouse_connect" else None)

	engine = ClickHouseAnalyticEngine(
		config=ClickHouseConfig(host="ch.local", port=8123, database="fresh_usfds_db")
	)

	# 1. ensure_schema() must connect without pre-binding to fresh_usfds_db
	engine.ensure_schema()
	assert len(captured_calls) == 1
	assert "database" not in captured_calls[0]
	assert "session_id" not in captured_calls[0]

	# 2. open_query_session() must pass session_id as a top-level kwarg (NOT nested in settings) and bind database
	with engine.open_query_session(project_id=uuid4(), jobs=[], cases=[]):
		pass
	assert len(captured_calls) == 2
	sess_kwargs = captured_calls[1]
	assert sess_kwargs.get("database") == "fresh_usfds_db"
	assert isinstance(sess_kwargs.get("session_id"), str) and sess_kwargs["session_id"].startswith("usfds_")
	assert "settings" not in sess_kwargs or "session_id" not in (sess_kwargs.get("settings") or {})
