"""DuckDB OLAP Analytic Engine Adapter (zero pandas, bounded memory, INV-007, INV-016, ISS-067)."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Optional, Sequence
from uuid import UUID

import duckdb

from usfds_core.domain.entities.case import Case
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.services.insight_report.olap_ports import (
	IAnalyticEngineProvider,
	IAnalyticQuerySession,
	ISqlDialect,
	build_case_row_records,
	render_named_params,
)
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.analytics.fact_normalizer import (
	DUCKDB_FACT_COLUMNS_DDL,
	OPTIONAL_ENTITY_COLUMNS,
	create_bounded_duckdb_conn,
	fact_parquet_key,
	is_completed_job,
	write_fact_parquet_no_pandas,
)


def _naive_utc_iso(value: datetime) -> str:
	dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
	return dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")


class DuckDBSqlDialect(ISqlDialect):
	"""SQL dialect implementation for DuckDB."""

	def format_date_day(self, col: str) -> str:
		return f"strftime({col}, '%Y-%m-%d')"

	def format_date_grain(self, col: str, grain: str) -> str:
		if grain not in ("day", "week", "month"):
			raise ValueError(f"Unsupported time grain: {grain}")
		return f"strftime(date_trunc('{grain}', {col}), '%Y-%m-%d')"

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

	def unnest_rule_codes_subquery(
		self,
		table: str,
		cols: Sequence[str],
		where: Optional[str] = None,
	) -> str:
		col_list = ", ".join(cols)
		where_sql = f" WHERE {where}" if where else ""
		return f"(SELECT unnest(rule_codes) AS code, {col_list} FROM {table}{where_sql})"


class DuckDBAnalyticQuerySession(IAnalyticQuerySession):
	"""Bounded in-memory DuckDB query session exposing `v_transactions`."""

	def __init__(self, conn: duckdb.DuckDBPyConnection, has_dataset_labels: bool):
		self._conn = conn
		self._dialect = DuckDBSqlDialect()
		self._has_dataset_labels = has_dataset_labels

	@property
	def dialect(self) -> ISqlDialect:
		return self._dialect

	@property
	def has_dataset_labels(self) -> bool:
		return self._has_dataset_labels

	def _execute(self, sql: str, params: Optional[dict[str, Any]] = None):
		if params:
			rendered = render_named_params(sql, params, lambda name, _val: f"${name}")
			return self._conn.execute(rendered, params)
		return self._conn.execute(sql)

	def fetch_one(self, sql: str, params: Optional[dict[str, Any]] = None) -> Optional[tuple[Any, ...]]:
		return self._execute(sql, params).fetchone()

	def fetch_all(self, sql: str, params: Optional[dict[str, Any]] = None) -> list[tuple[Any, ...]]:
		return self._execute(sql, params).fetchall()

	def close(self) -> None:
		self._conn.close()


class DuckDBAnalyticEngine(IAnalyticEngineProvider):
	"""Default embedded OLAP engine reading per-job Parquet facts via bounded DuckDB (0 pandas)."""

	def __init__(
		self,
		file_storage: Optional[IFileStorage] = None,
		threads: int = 2,
		memory_limit: str = "512MB",
	):
		self.file_storage = file_storage
		self.threads = threads
		self.memory_limit = memory_limit

	@property
	def engine_id(self) -> str:
		return "duckdb"

	@property
	def display_name(self) -> str:
		return "DuckDB (Parquet)"

	@property
	def requires_sync(self) -> bool:
		return False

	def is_available(self) -> tuple[bool, Optional[str]]:
		return True, None

	def ensure_schema(self) -> None:
		return None

	def sync_job_facts(self, job: DetectionJob, file_storage: IFileStorage) -> int:
		_, row_count = write_fact_parquet_no_pandas(job, file_storage)
		return row_count

	def purge_project(self, project_id: UUID) -> None:
		return None

	def _sync_missing_facts(self, jobs: Sequence[DetectionJob]) -> None:
		if self.file_storage is None:
			return
		for job in jobs:
			if is_completed_job(job) and not self.file_storage.exists(fact_parquet_key(job)):
				write_fact_parquet_no_pandas(job, self.file_storage)

	def _load_facts_table(
		self,
		conn: duckdb.DuckDBPyConnection,
		jobs: Sequence[DetectionJob],
		date_from: Optional[datetime],
		date_to: Optional[datetime],
	) -> None:
		if self.file_storage is None:
			conn.execute(f"CREATE OR REPLACE TABLE facts ({DUCKDB_FACT_COLUMNS_DDL})")
			return

		with ExitStack() as stack:
			paths = [
				str(stack.enter_context(self.file_storage.open_local_path(fact_parquet_key(job))))
				for job in jobs
				if is_completed_job(job) and self.file_storage.exists(fact_parquet_key(job))
			]
			if not paths:
				conn.execute(f"CREATE OR REPLACE TABLE facts ({DUCKDB_FACT_COLUMNS_DDL})")
				return

			dt_from = _naive_utc_iso(date_from) if date_from else None
			dt_to = _naive_utc_iso(date_to) if date_to else None
			conn.execute(
				"""
				CREATE OR REPLACE TABLE facts AS
				SELECT * EXCLUDE (_dedup_rn)
				FROM (
					SELECT
						*,
						ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY scanned_at DESC, job_id DESC) AS _dedup_rn
					FROM read_parquet(?, union_by_name = true)
					WHERE (CAST(? AS TIMESTAMP) IS NULL OR tx_timestamp >= CAST(? AS TIMESTAMP))
					  AND (CAST(? AS TIMESTAMP) IS NULL OR tx_timestamp <= CAST(? AS TIMESTAMP))
				) AS ranked
				WHERE _dedup_rn = 1
				""",
				[paths, dt_from, dt_from, dt_to, dt_to],
			)
			existing_cols = {row[0] for row in conn.execute("DESCRIBE facts").fetchall()}
			for col in OPTIONAL_ENTITY_COLUMNS:
				if col not in existing_cols:
					conn.execute(f"ALTER TABLE facts ADD COLUMN {col} VARCHAR")

	@staticmethod
	def _load_cases_table(conn: duckdb.DuckDBPyConnection, cases: Sequence[Case]) -> None:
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
		case_records = build_case_row_records(cases)
		if not case_records:
			return
		placeholders = ", ".join(["?"] * 27)
		conn.executemany(
			f"INSERT INTO v_cases VALUES ({placeholders})",
			[
				(
					r.event_id,
					r.c_user_id,
					r.c_tx_timestamp,
					r.c_hour,
					r.c_amount,
					r.c_model_score,
					r.c_final_action,
					list(r.c_rule_codes),
					r.case_id,
					r.case_status,
					r.case_priority,
					r.resolution_reason,
					r.verified_label,
					r.fb_job_id,
					r.fb_job_name,
					r.fb_job_created_at,
					r.fb_model_version_id,
					r.fb_amount,
					r.fb_model_score,
					r.fb_rule_action,
					r.fb_has_rule_hit,
					r.fb_has_ai_hit,
					r.c_device_id,
					r.c_ip_address,
					r.c_card_id,
					r.c_merchant_id,
					r.c_merchant_category,
				)
				for r in case_records
			],
		)

	@contextmanager
	def open_query_session(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		cases: Sequence[Case],
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
	) -> Iterator[IAnalyticQuerySession]:
		conn = create_bounded_duckdb_conn(threads=self.threads, memory_limit=self.memory_limit)
		try:
			self._sync_missing_facts(jobs)
			self._load_facts_table(conn, jobs, date_from=date_from, date_to=date_to)
			has_lbl_row = conn.execute("SELECT MAX(CASE WHEN has_label_col THEN 1 ELSE 0 END) FROM facts").fetchone()
			has_dataset_labels = bool(has_lbl_row and has_lbl_row[0])

			self._load_cases_table(conn, cases)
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
			yield DuckDBAnalyticQuerySession(conn, has_dataset_labels)
		finally:
			conn.close()
