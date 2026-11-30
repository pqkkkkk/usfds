"""Bounded DuckDB + PyArrow Graph Fact Source (0 pandas) (ISS-066 / INV-007 / INV-016)."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from typing import Any, Optional, Sequence
from uuid import UUID

import duckdb
import pyarrow as pa

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.schemas.preprocessing_config import SystemColumn
from usfds_core.domain.schemas.system_metadata import resolve_canonical_column
from usfds_core.services.investigation.graph_ports import (
	GraphEdgeRecord,
	GraphSecondaryRecord,
	GraphSyncBatch,
	GraphUserDayRecord,
	GraphUserRecord,
	IGraphFactSource,
	MISSING_ENTITY_MESSAGE,
	SECONDARY_ENTITY_SPECS,
)
from usfds_core.services.warehouse.project_warehouse import (
	OPTIONAL_ENTITY_COLUMNS,
	ProjectWarehouse,
	create_bounded_duckdb_connection,
	resolve_optional_entity_column,
)
from usfds_core.storage.base_storage import IFileStorage


def _ident(name: str) -> str:
	return '"' + name.replace('"', '""') + '"'


def _literal(value: str) -> str:
	return "'" + str(value).replace("'", "''") + "'"


def _parse_datetime(value: Any) -> Optional[datetime]:
	if value is None:
		return None
	if isinstance(value, datetime):
		return value
	text = str(value).strip()
	if not text:
		return None
	if text.endswith("Z"):
		text = text[:-1] + "+00:00"
	try:
		return datetime.fromisoformat(text)
	except ValueError:
		return None


def _format_utc_iso(value: Any) -> str:
	dt = _parse_datetime(value)
	if dt is None:
		return ""
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=timezone.utc)
	return dt.astimezone(timezone.utc).isoformat()


def _parse_rule_codes_cell(value: Any) -> list[str]:
	if value is None:
		return []
	if isinstance(value, (list, tuple)):
		return [str(v) for v in value if str(v).strip()]
	if isinstance(value, str):
		text = value.strip()
		if not text:
			return []
		try:
			parsed = json.loads(text)
			if isinstance(parsed, list):
				return [str(v) for v in parsed if str(v).strip()]
		except json.JSONDecodeError:
			pass
		return [text]
	return []


def _completed_jobs(jobs: Sequence[DetectionJob]) -> list[DetectionJob]:
	completed: list[DetectionJob] = []
	for job in jobs:
		status = job.status.value if hasattr(job.status, "value") else str(job.status)
		if status == "COMPLETED" and job.output_path:
			completed.append(job)
	return completed


def _source_fingerprint_tuple(jobs: Sequence[DetectionJob], artifact_path: Optional[str]) -> tuple[Any, ...]:
	completed = _completed_jobs(jobs)
	if completed:
		return (
			"warehouse",
			tuple(
				sorted(
					(
						str(j.job_id),
						str(j.output_path),
						ts.isoformat() if (ts := getattr(j, "completed_at", None) or getattr(j, "created_at", None)) else "",
					)
					for j in completed
				)
			),
		)
	if artifact_path:
		return ("artifact", artifact_path)
	return ("empty",)


def _source_fingerprint_hash(jobs: Sequence[DetectionJob], artifact_path: Optional[str]) -> str:
	payload = json.dumps(_source_fingerprint_tuple(jobs, artifact_path), sort_keys=True)
	return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:64]


def _cast_arrow_table(table: pa.Table, schema: pa.Schema) -> pa.Table:
	if table.num_rows == 0:
		return pa.Table.from_pylist([], schema=schema)
	arrays = []
	for field in schema:
		col = table[field.name]
		if pa.types.is_string(field.type):
			col = col.cast(pa.string())
		elif pa.types.is_int64(field.type):
			col = col.cast(pa.int64())
		elif pa.types.is_float64(field.type):
			col = col.cast(pa.float64())
		arrays.append(col)
	return pa.Table.from_arrays(arrays, schema=schema)


USER_ARROW_SCHEMA = pa.schema([
	("id", pa.string()),
	("tx_count", pa.int64()),
	("flagged_tx_count", pa.int64()),
	("total_amount", pa.float64()),
	("max_model_score", pa.float64()),
	("first_tx_at", pa.string()),
	("last_tx_at", pa.string()),
])

SECONDARY_ARROW_SCHEMA = pa.schema([
	("id", pa.string()),
	("tx_count", pa.int64()),
	("flagged_tx_count", pa.int64()),
	("distinct_users", pa.int64()),
	("max_model_score", pa.float64()),
])

MERCHANT_ARROW_SCHEMA = pa.schema([
	("id", pa.string()),
	("merchant_category", pa.string()),
	("tx_count", pa.int64()),
	("flagged_tx_count", pa.int64()),
	("distinct_users", pa.int64()),
	("max_model_score", pa.float64()),
])

REL_ARROW_SCHEMA = pa.schema([
	("from", pa.string()),
	("to", pa.string()),
	("tx_count", pa.int64()),
	("flagged_tx_count", pa.int64()),
	("total_amount", pa.float64()),
	("max_model_score", pa.float64()),
	("first_tx_at", pa.string()),
	("last_tx_at", pa.string()),
])


class DuckDBGraphFactSource(IGraphFactSource):
	"""Reads deduplicated ProjectWarehouse/artifact facts via bounded DuckDB and PyArrow (0 pandas)."""

	def __init__(self, file_storage: IFileStorage):
		self.file_storage = file_storage

	@staticmethod
	def source_fingerprint_tuple(jobs: Sequence[DetectionJob], artifact_path: Optional[str]) -> tuple[Any, ...]:
		return _source_fingerprint_tuple(jobs, artifact_path)

	def sync_missing_jobs(self, jobs: Sequence[DetectionJob]) -> None:
		completed = _completed_jobs(jobs)
		if completed:
			ProjectWarehouse(self.file_storage).sync_missing_jobs(completed)

	def _load_window_facts(
		self,
		conn: duckdb.DuckDBPyConnection,
		jobs: Sequence[DetectionJob],
		days: int,
		artifact_path: Optional[str],
	) -> bool:
		"""Materialize deduplicated `window_facts` inside `conn`. Returns False if no source data exists."""
		completed = _completed_jobs(jobs)
		if completed:
			ProjectWarehouse(self.file_storage).load_fact_table(conn, completed, table="raw_facts")
		elif artifact_path:
			if not self.file_storage.exists(artifact_path):
				return False
			with self.file_storage.open_local_path(artifact_path) as local_path:
				reader = (
					f"read_csv_auto({_literal(local_path.as_posix())})"
					if artifact_path.lower().endswith(".csv")
					else f"read_parquet({_literal(local_path.as_posix())})"
				)
				cols = [row[0] for row in conn.execute(f"DESCRIBE SELECT * FROM {reader}").fetchall()]
				ev_col = resolve_canonical_column(cols, SystemColumn.EVENT_ID)
				user_col = resolve_canonical_column(cols, SystemColumn.USER_ID)
				ts_col = resolve_canonical_column(cols, SystemColumn.TIMESTAMP)
				amt_col = resolve_canonical_column(cols, SystemColumn.AMOUNT)
				if not all((ev_col, user_col, ts_col, amt_col)):
					raise ValueError("Artifact lacks canonical event_id/user_id/timestamp/amount columns")

				ts_ident = _ident(ts_col)  # type: ignore[arg-type]
				score_col = resolve_canonical_column(cols, "model_score") or resolve_canonical_column(cols, "fraud_probability")
				action_col = resolve_canonical_column(cols, "final_action")
				rules_col = resolve_canonical_column(cols, "triggered_rules")

				projections = [
					"'' AS job_id",
					f"CAST({_ident(ev_col)} AS VARCHAR) AS event_id",  # type: ignore[arg-type]
					f"CAST({_ident(user_col)} AS VARCHAR) AS user_id",  # type: ignore[arg-type]
					f"COALESCE(TRY_CAST({ts_ident} AS TIMESTAMPTZ) AT TIME ZONE 'UTC', TRY_CAST({ts_ident} AS TIMESTAMP)) AS tx_timestamp",
					f"COALESCE(TRY_CAST({_ident(amt_col)} AS DOUBLE), 0.0) AS amount",  # type: ignore[arg-type]
					(
						f"COALESCE(TRY_CAST({_ident(score_col)} AS DOUBLE), 0.0) AS model_score"
						if score_col
						else "0.0 AS model_score"
					),
					(
						f"UPPER(COALESCE(CAST({_ident(action_col)} AS VARCHAR), 'ALLOW')) AS final_action"
						if action_col
						else "'ALLOW' AS final_action"
					),
					(
						f"CASE WHEN UPPER(COALESCE(CAST({_ident(action_col)} AS VARCHAR), '')) IN ('REJECT', 'REVIEW') THEN 1 ELSE 0 END AS is_flagged"
						if action_col
						else "0 AS is_flagged"
					),
					(
						f"CAST({_ident(rules_col)} AS VARCHAR) AS rule_codes"
						if rules_col
						else "CAST([] AS VARCHAR[]) AS rule_codes"
					),
				]
				for col in OPTIONAL_ENTITY_COLUMNS:
					resolved = resolve_optional_entity_column(cols, col)
					if resolved:
						projections.append(f"CAST({_ident(resolved)} AS VARCHAR) AS {col}")
					else:
						projections.append(f"CAST(NULL AS VARCHAR) AS {col}")

				conn.execute(
					f"""
					CREATE OR REPLACE TABLE raw_facts AS
					SELECT {', '.join(projections)}
					FROM {reader}
					QUALIFY row_number() OVER (PARTITION BY event_id ORDER BY tx_timestamp DESC NULLS LAST) = 1
					"""
				)
		else:
			return False

		total_rows = int(conn.execute("SELECT COUNT(*) FROM raw_facts").fetchone()[0])
		if total_rows == 0:
			return False

		max_ts = conn.execute("SELECT MAX(tx_timestamp) FROM raw_facts WHERE tx_timestamp IS NOT NULL").fetchone()[0]
		if days > 0 and max_ts is not None:
			parsed_max = _parse_datetime(max_ts)
			if parsed_max is not None:
				cutoff = (parsed_max - timedelta(days=days)).replace(tzinfo=None).isoformat(sep=" ")
				conn.execute(
					f"""
					CREATE OR REPLACE TEMP VIEW window_facts AS
					SELECT *
					FROM raw_facts
					WHERE user_id IS NOT NULL
					  AND TRIM(CAST(user_id AS VARCHAR)) <> ''
					  AND (tx_timestamp IS NULL OR tx_timestamp >= CAST({_literal(cutoff)} AS TIMESTAMP))
					"""
				)
				return True

		conn.execute(
			"""
			CREATE OR REPLACE TEMP VIEW window_facts AS
			SELECT *
			FROM raw_facts
			WHERE user_id IS NOT NULL
			  AND TRIM(CAST(user_id AS VARCHAR)) <> ''
			"""
		)
		return True

	def extract_window_arrow_tables(
		self,
		jobs: Sequence[DetectionJob],
		days: int,
		artifact_path: Optional[str] = None,
	) -> tuple[bool, Optional[str], Optional[pa.Table], dict[str, pa.Table], dict[str, pa.Table]]:
		"""Extract PyArrow tables for in-memory LadybugDB ingestion (0 pandas)."""
		duck = create_bounded_duckdb_connection()
		try:
			has_rows = self._load_window_facts(duck, jobs, days, artifact_path)
			if not has_rows:
				return (
					False,
					"Chưa có dữ liệu giao dịch đã hoàn tất để dựng đồ thị mạng lưới.",
					None,
					{},
					{},
				)

			secondary_count = int(
				duck.execute(
					"""
					SELECT COUNT(*) FROM window_facts
					WHERE (device_id IS NOT NULL AND TRIM(device_id) <> '')
					   OR (ip_address IS NOT NULL AND TRIM(ip_address) <> '')
					   OR (card_id IS NOT NULL AND TRIM(card_id) <> '')
					   OR (merchant_id IS NOT NULL AND TRIM(merchant_id) <> '')
					"""
				).fetchone()[0]
			)
			if secondary_count == 0:
				return False, MISSING_ENTITY_MESSAGE, None, {}, {}

			user_table = _cast_arrow_table(
				duck.execute(
					"""
					SELECT
						TRIM(CAST(user_id AS VARCHAR)) AS id,
						CAST(COUNT(*) AS BIGINT) AS tx_count,
						CAST(COALESCE(SUM(is_flagged), 0) AS BIGINT) AS flagged_tx_count,
						CAST(COALESCE(SUM(amount), 0.0) AS DOUBLE) AS total_amount,
						CAST(COALESCE(MAX(model_score), 0.0) AS DOUBLE) AS max_model_score,
						COALESCE(CAST(MIN(tx_timestamp) AS VARCHAR), '') AS first_tx_at,
						COALESCE(CAST(MAX(tx_timestamp) AS VARCHAR), '') AS last_tx_at
					FROM window_facts
					GROUP BY 1
					"""
				).to_arrow_table(),
				USER_ARROW_SCHEMA,
			)

			sec_tables: dict[str, pa.Table] = {}
			rel_tables: dict[str, pa.Table] = {}
			for etype, (col, _node_table, rel_table) in SECONDARY_ENTITY_SPECS.items():
				if etype == "MERCHANT_ID":
					sec_raw = duck.execute(
						f"""
						SELECT
							TRIM(CAST({col} AS VARCHAR)) AS id,
							COALESCE(
								ARG_MAX(NULLIF(TRIM(CAST(merchant_category AS VARCHAR)), ''), CASE WHEN merchant_category IS NOT NULL AND TRIM(CAST(merchant_category AS VARCHAR)) <> '' THEN 1 ELSE 0 END),
								''
							) AS merchant_category,
							CAST(COUNT(*) AS BIGINT) AS tx_count,
							CAST(COALESCE(SUM(is_flagged), 0) AS BIGINT) AS flagged_tx_count,
							CAST(COUNT(DISTINCT TRIM(CAST(user_id AS VARCHAR))) AS BIGINT) AS distinct_users,
							CAST(COALESCE(MAX(model_score), 0.0) AS DOUBLE) AS max_model_score
						FROM window_facts
						WHERE {col} IS NOT NULL AND TRIM(CAST({col} AS VARCHAR)) <> ''
						GROUP BY 1
						"""
					).to_arrow_table()
					sec_tables[etype] = _cast_arrow_table(sec_raw, MERCHANT_ARROW_SCHEMA)
				else:
					sec_raw = duck.execute(
						f"""
						SELECT
							TRIM(CAST({col} AS VARCHAR)) AS id,
							CAST(COUNT(*) AS BIGINT) AS tx_count,
							CAST(COALESCE(SUM(is_flagged), 0) AS BIGINT) AS flagged_tx_count,
							CAST(COUNT(DISTINCT TRIM(CAST(user_id AS VARCHAR))) AS BIGINT) AS distinct_users,
							CAST(COALESCE(MAX(model_score), 0.0) AS DOUBLE) AS max_model_score
						FROM window_facts
						WHERE {col} IS NOT NULL AND TRIM(CAST({col} AS VARCHAR)) <> ''
						GROUP BY 1
						"""
					).to_arrow_table()
					sec_tables[etype] = _cast_arrow_table(sec_raw, SECONDARY_ARROW_SCHEMA)

				rel_raw = duck.execute(
					f"""
					SELECT
						TRIM(CAST(user_id AS VARCHAR)) AS "from",
						TRIM(CAST({col} AS VARCHAR)) AS "to",
						CAST(COUNT(*) AS BIGINT) AS tx_count,
						CAST(COALESCE(SUM(is_flagged), 0) AS BIGINT) AS flagged_tx_count,
						CAST(COALESCE(SUM(amount), 0.0) AS DOUBLE) AS total_amount,
						CAST(COALESCE(MAX(model_score), 0.0) AS DOUBLE) AS max_model_score,
						COALESCE(CAST(MIN(tx_timestamp) AS VARCHAR), '') AS first_tx_at,
						COALESCE(CAST(MAX(tx_timestamp) AS VARCHAR), '') AS last_tx_at
					FROM window_facts
					WHERE {col} IS NOT NULL AND TRIM(CAST({col} AS VARCHAR)) <> ''
					GROUP BY 1, 2
					"""
				).to_arrow_table()
				rel_tables[rel_table] = _cast_arrow_table(rel_raw, REL_ARROW_SCHEMA)

			return True, None, user_table, sec_tables, rel_tables
		finally:
			duck.close()

	def extract_sync_batch(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		target_job_id: Optional[UUID] = None,
		artifact_path: Optional[str] = None,
		days: int = 0,
	) -> GraphSyncBatch:
		"""Extract deduplicated users, secondary entities, and daily edge buckets for idempotent overwrite sync."""
		fingerprint = _source_fingerprint_hash(jobs, artifact_path)
		duck = create_bounded_duckdb_connection()
		try:
			has_rows = self._load_window_facts(duck, jobs, days=days, artifact_path=artifact_path)
			if not has_rows:
				return GraphSyncBatch(
					project_id=project_id,
					source_fingerprint=fingerprint,
					has_secondary_entities=False,
				)

			secondary_count = int(
				duck.execute(
					"""
					SELECT COUNT(*) FROM window_facts
					WHERE (device_id IS NOT NULL AND TRIM(device_id) <> '')
					   OR (ip_address IS NOT NULL AND TRIM(ip_address) <> '')
					   OR (card_id IS NOT NULL AND TRIM(card_id) <> '')
					   OR (merchant_id IS NOT NULL AND TRIM(merchant_id) <> '')
					"""
				).fetchone()[0]
			)
			if secondary_count == 0:
				return GraphSyncBatch(
					project_id=project_id,
					source_fingerprint=fingerprint,
					has_secondary_entities=False,
				)

			# Materialize daily-bucketed deduplicated facts once for consistent aggregation.
			duck.execute(
				"""
				CREATE OR REPLACE TEMP VIEW bucketed_facts AS
				SELECT
					*,
					TRIM(CAST(user_id AS VARCHAR)) AS clean_user_id,
					CASE
						WHEN tx_timestamp IS NOT NULL THEN strftime(CAST(tx_timestamp AS TIMESTAMP), '%Y-%m-%d')
						ELSE ''
					END AS day_bucket
				FROM window_facts
				"""
			)

			target_job_str = str(target_job_id) if target_job_id is not None else None
			if target_job_str is not None:
				duck.execute(
					"""
					CREATE OR REPLACE TEMP TABLE affected_users AS
					SELECT DISTINCT clean_user_id AS id
					FROM bucketed_facts
					WHERE CAST(job_id AS VARCHAR) = ?
					""",
					[target_job_str],
				)
				user_rows = duck.execute(
					"""
					SELECT
						b.clean_user_id AS id,
						CAST(COUNT(*) AS BIGINT) AS tx_count,
						CAST(COALESCE(SUM(b.is_flagged), 0) AS BIGINT) AS flagged_tx_count,
						CAST(COALESCE(SUM(b.amount), 0.0) AS DOUBLE) AS total_amount,
						CAST(COALESCE(MAX(b.model_score), 0.0) AS DOUBLE) AS max_model_score,
						COALESCE(CAST(MIN(b.tx_timestamp) AS VARCHAR), '') AS first_tx_at,
						COALESCE(CAST(MAX(b.tx_timestamp) AS VARCHAR), '') AS last_tx_at
					FROM bucketed_facts b
					INNER JOIN affected_users a ON a.id = b.clean_user_id
					GROUP BY 1
					"""
				).fetchall()
			else:
				user_rows = duck.execute(
					"""
					SELECT
						clean_user_id AS id,
						CAST(COUNT(*) AS BIGINT) AS tx_count,
						CAST(COALESCE(SUM(is_flagged), 0) AS BIGINT) AS flagged_tx_count,
						CAST(COALESCE(SUM(amount), 0.0) AS DOUBLE) AS total_amount,
						CAST(COALESCE(MAX(model_score), 0.0) AS DOUBLE) AS max_model_score,
						COALESCE(CAST(MIN(tx_timestamp) AS VARCHAR), '') AS first_tx_at,
						COALESCE(CAST(MAX(tx_timestamp) AS VARCHAR), '') AS last_tx_at
					FROM bucketed_facts
					GROUP BY 1
					"""
				).fetchall()

			users = [
				GraphUserRecord(
					id=str(row[0]),
					tx_count=int(row[1]),
					flagged_tx_count=int(row[2]),
					total_amount=float(row[3]),
					max_model_score=float(row[4]),
					first_tx_at=str(row[5] or ""),
					last_tx_at=str(row[6] or ""),
				)
				for row in user_rows
			]

			if target_job_str is not None:
				duck.execute(
					"""
					CREATE OR REPLACE TEMP TABLE affected_user_days AS
					SELECT DISTINCT clean_user_id AS user_id, day_bucket
					FROM bucketed_facts
					WHERE CAST(job_id AS VARCHAR) = ?
					""",
					[target_job_str],
				)
				user_day_rows = duck.execute(
					"""
					SELECT
						b.clean_user_id AS user_id,
						b.day_bucket AS day_bucket,
						CAST(COUNT(*) AS BIGINT) AS tx_count,
						CAST(COALESCE(SUM(b.is_flagged), 0) AS BIGINT) AS flagged_tx_count,
						CAST(COALESCE(SUM(b.amount), 0.0) AS DOUBLE) AS total_amount,
						CAST(COALESCE(MAX(b.model_score), 0.0) AS DOUBLE) AS max_model_score,
						COALESCE(CAST(MIN(b.tx_timestamp) AS VARCHAR), '') AS first_tx_at,
						COALESCE(CAST(MAX(b.tx_timestamp) AS VARCHAR), '') AS last_tx_at
					FROM bucketed_facts b
					INNER JOIN affected_user_days a
						ON a.user_id = b.clean_user_id
					   AND a.day_bucket = b.day_bucket
					GROUP BY 1, 2
					"""
				).fetchall()
			else:
				user_day_rows = duck.execute(
					"""
					SELECT
						clean_user_id AS user_id,
						day_bucket,
						CAST(COUNT(*) AS BIGINT) AS tx_count,
						CAST(COALESCE(SUM(is_flagged), 0) AS BIGINT) AS flagged_tx_count,
						CAST(COALESCE(SUM(amount), 0.0) AS DOUBLE) AS total_amount,
						CAST(COALESCE(MAX(model_score), 0.0) AS DOUBLE) AS max_model_score,
						COALESCE(CAST(MIN(tx_timestamp) AS VARCHAR), '') AS first_tx_at,
						COALESCE(CAST(MAX(tx_timestamp) AS VARCHAR), '') AS last_tx_at
					FROM bucketed_facts
					GROUP BY 1, 2
					"""
				).fetchall()

			user_days = [
				GraphUserDayRecord(
					user_id=str(row[0]),
					day_bucket=str(row[1] or ""),
					tx_count=int(row[2]),
					flagged_tx_count=int(row[3]),
					total_amount=float(row[4]),
					max_model_score=float(row[5]),
					first_tx_at=str(row[6] or ""),
					last_tx_at=str(row[7] or ""),
				)
				for row in user_day_rows
			]

			secondary_nodes: dict[str, list[GraphSecondaryRecord]] = {}
			edges: list[GraphEdgeRecord] = []

			for etype, (col, _node_table, rel_table) in SECONDARY_ENTITY_SPECS.items():
				if target_job_str is not None:
					duck.execute(
						f"""
						CREATE OR REPLACE TEMP TABLE affected_sec AS
						SELECT DISTINCT TRIM(CAST({col} AS VARCHAR)) AS id
						FROM bucketed_facts
						WHERE CAST(job_id AS VARCHAR) = ?
						  AND {col} IS NOT NULL
						  AND TRIM(CAST({col} AS VARCHAR)) <> ''
						""",
						[target_job_str],
					)
					sec_join = f"INNER JOIN affected_sec s ON s.id = TRIM(CAST(b.{col} AS VARCHAR))"
				else:
					sec_join = ""

				if etype == "MERCHANT_ID":
					sec_rows = duck.execute(
						f"""
						SELECT
							TRIM(CAST(b.{col} AS VARCHAR)) AS id,
							COALESCE(
								ARG_MAX(NULLIF(TRIM(CAST(b.merchant_category AS VARCHAR)), ''), CASE WHEN b.merchant_category IS NOT NULL AND TRIM(CAST(b.merchant_category AS VARCHAR)) <> '' THEN 1 ELSE 0 END),
								''
							) AS merchant_category,
							CAST(COUNT(*) AS BIGINT) AS tx_count,
							CAST(COALESCE(SUM(b.is_flagged), 0) AS BIGINT) AS flagged_tx_count,
							CAST(COUNT(DISTINCT b.clean_user_id) AS BIGINT) AS distinct_users,
							CAST(COALESCE(MAX(b.model_score), 0.0) AS DOUBLE) AS max_model_score
						FROM bucketed_facts b
						{sec_join}
						WHERE b.{col} IS NOT NULL AND TRIM(CAST(b.{col} AS VARCHAR)) <> ''
						GROUP BY 1
						"""
					).fetchall()
					secondary_nodes[etype] = [
						GraphSecondaryRecord(
							entity_type=etype,
							id=str(row[0]),
							merchant_category=str(row[1]) if row[1] else None,
							tx_count=int(row[2]),
							flagged_tx_count=int(row[3]),
							distinct_users=int(row[4]),
							max_model_score=float(row[5]),
						)
						for row in sec_rows
					]
				else:
					sec_rows = duck.execute(
						f"""
						SELECT
							TRIM(CAST(b.{col} AS VARCHAR)) AS id,
							CAST(COUNT(*) AS BIGINT) AS tx_count,
							CAST(COALESCE(SUM(b.is_flagged), 0) AS BIGINT) AS flagged_tx_count,
							CAST(COUNT(DISTINCT b.clean_user_id) AS BIGINT) AS distinct_users,
							CAST(COALESCE(MAX(b.model_score), 0.0) AS DOUBLE) AS max_model_score
						FROM bucketed_facts b
						{sec_join}
						WHERE b.{col} IS NOT NULL AND TRIM(CAST(b.{col} AS VARCHAR)) <> ''
						GROUP BY 1
						"""
					).fetchall()
					secondary_nodes[etype] = [
						GraphSecondaryRecord(
							entity_type=etype,
							id=str(row[0]),
							tx_count=int(row[1]),
							flagged_tx_count=int(row[2]),
							distinct_users=int(row[3]),
							max_model_score=float(row[4]),
						)
						for row in sec_rows
					]

				if target_job_str is not None:
					duck.execute(
						f"""
						CREATE OR REPLACE TEMP TABLE affected_edge_buckets AS
						SELECT DISTINCT
							clean_user_id AS user_id,
							TRIM(CAST({col} AS VARCHAR)) AS entity_value,
							day_bucket
						FROM bucketed_facts
						WHERE CAST(job_id AS VARCHAR) = ?
						  AND {col} IS NOT NULL
						  AND TRIM(CAST({col} AS VARCHAR)) <> ''
						""",
						[target_job_str],
					)
					edge_rows = duck.execute(
						f"""
						SELECT
							b.clean_user_id AS user_id,
							TRIM(CAST(b.{col} AS VARCHAR)) AS entity_value,
							b.day_bucket AS day_bucket,
							CAST(COUNT(*) AS BIGINT) AS tx_count,
							CAST(COALESCE(SUM(b.is_flagged), 0) AS BIGINT) AS flagged_tx_count,
							CAST(COALESCE(SUM(b.amount), 0.0) AS DOUBLE) AS total_amount,
							CAST(COALESCE(MAX(b.model_score), 0.0) AS DOUBLE) AS max_model_score,
							COALESCE(CAST(MIN(b.tx_timestamp) AS VARCHAR), '') AS first_tx_at,
							COALESCE(CAST(MAX(b.tx_timestamp) AS VARCHAR), '') AS last_tx_at
						FROM bucketed_facts b
						INNER JOIN affected_edge_buckets a
							ON a.user_id = b.clean_user_id
						   AND a.entity_value = TRIM(CAST(b.{col} AS VARCHAR))
						   AND a.day_bucket = b.day_bucket
						WHERE b.{col} IS NOT NULL AND TRIM(CAST(b.{col} AS VARCHAR)) <> ''
						GROUP BY 1, 2, 3
						"""
					).fetchall()
				else:
					edge_rows = duck.execute(
						f"""
						SELECT
							clean_user_id AS user_id,
							TRIM(CAST({col} AS VARCHAR)) AS entity_value,
							day_bucket,
							CAST(COUNT(*) AS BIGINT) AS tx_count,
							CAST(COALESCE(SUM(is_flagged), 0) AS BIGINT) AS flagged_tx_count,
							CAST(COALESCE(SUM(amount), 0.0) AS DOUBLE) AS total_amount,
							CAST(COALESCE(MAX(model_score), 0.0) AS DOUBLE) AS max_model_score,
							COALESCE(CAST(MIN(tx_timestamp) AS VARCHAR), '') AS first_tx_at,
							COALESCE(CAST(MAX(tx_timestamp) AS VARCHAR), '') AS last_tx_at
						FROM bucketed_facts
						WHERE {col} IS NOT NULL AND TRIM(CAST({col} AS VARCHAR)) <> ''
						GROUP BY 1, 2, 3
						"""
					).fetchall()

				for row in edge_rows:
					edges.append(
						GraphEdgeRecord(
							user_id=str(row[0]),
							entity_type=etype,
							entity_value=str(row[1]),
							rel_type=rel_table,
							day_bucket=str(row[2] or ""),
							tx_count=int(row[3]),
							flagged_tx_count=int(row[4]),
							total_amount=float(row[5]),
							max_model_score=float(row[6]),
							first_tx_at=str(row[7] or ""),
							last_tx_at=str(row[8] or ""),
						)
					)

			return GraphSyncBatch(
				project_id=project_id,
				users=users,
				user_days=user_days,
				secondary_nodes=secondary_nodes,
				edges=edges,
				source_fingerprint=fingerprint,
				has_secondary_entities=True,
			)
		finally:
			duck.close()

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
		col_name, _table, _rel = SECONDARY_ENTITY_SPECS[entity_type]
		duck = create_bounded_duckdb_connection()
		try:
			has_rows = self._load_window_facts(duck, jobs, days, artifact_path)
			if not has_rows:
				return False, "Chưa có dữ liệu giao dịch cho cạnh liên kết này.", 0, []

			where_sql = (
				f"TRIM(CAST(user_id AS VARCHAR)) = ? "
				f"AND {col_name} IS NOT NULL "
				f"AND TRIM(CAST({col_name} AS VARCHAR)) = ?"
			)
			params = [user_id, entity_value]
			total = int(duck.execute(f"SELECT COUNT(*) FROM window_facts WHERE {where_sql}", params).fetchone()[0])
			rows = duck.execute(
				f"""
				SELECT
					CAST(event_id AS VARCHAR) AS event_id,
					CAST(job_id AS VARCHAR) AS job_id,
					TRIM(CAST(user_id AS VARCHAR)) AS user_id,
					tx_timestamp,
					CAST(amount AS DOUBLE) AS amount,
					CAST(model_score AS DOUBLE) AS model_score,
					CAST(final_action AS VARCHAR) AS final_action,
					CAST(is_flagged AS INTEGER) AS is_flagged,
					rule_codes
				FROM window_facts
				WHERE {where_sql}
				ORDER BY is_flagged DESC, tx_timestamp DESC NULLS LAST, event_id ASC
				LIMIT ?
				""",
				[*params, max(1, int(limit))],
			).fetchall()
		finally:
			duck.close()

		transactions = []
		for ev_id, j_id, uid, ts_val, amt, m_score, action, is_flg, r_codes in rows:
			transactions.append({
				"event_id": str(ev_id),
				"job_id": str(j_id) if j_id else "",
				"user_id": str(uid),
				"tx_timestamp": _format_utc_iso(ts_val),
				"amount": float(amt),
				"model_score": float(m_score),
				"final_action": str(action),
				"is_flagged": bool(is_flg),
				"rule_codes": _parse_rule_codes_cell(r_codes),
			})

		return True, None, total, transactions
