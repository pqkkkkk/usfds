"""Streaming, zero-pandas fact normalizer shared by DuckDB and ClickHouse OLAP adapters (INV-007, INV-016, ISS-067)."""

from datetime import datetime, timezone
import json
import logging
import math
from pathlib import Path
import tempfile
from typing import Any, Iterator, Optional, Sequence

import duckdb

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.schemas.label_normalization import (
	apply_label_mapping,
	validate_label_value_mapping,
)
from usfds_core.domain.schemas.preprocessing_config import SystemColumn
from usfds_core.domain.schemas.system_metadata import resolve_canonical_column
from usfds_core.storage.base_storage import IFileStorage

logger = logging.getLogger(__name__)

DEFAULT_SYNC_BATCH_SIZE = 20_000

OPTIONAL_ENTITY_COLUMNS: tuple[str, ...] = (
	"device_id",
	"ip_address",
	"card_id",
	"merchant_id",
	"merchant_category",
)

OPTIONAL_ENTITY_ALIASES: dict[str, tuple[str, ...]] = {
	"device_id": ("device_id", "device", "device_fingerprint", "device_hash", "terminal_id"),
	"ip_address": ("ip_address", "ip", "ip_addr", "client_ip", "remote_ip"),
	"card_id": ("card_id", "cc_num", "card_number", "card_num", "pan", "card_hash", "card"),
	"merchant_id": ("merchant_id", "merchant", "merchant_name", "store_id", "vendor_id"),
	"merchant_category": ("merchant_category", "category", "mcc", "merchant_cat"),
}

FACT_SCHEMA_COLUMNS: tuple[str, ...] = (
	"job_id",
	"job_name",
	"job_created_at",
	"scanned_at",
	"model_version_id",
	"score_threshold",
	"event_id",
	"user_id",
	"tx_timestamp",
	"hour_utc",
	"amount",
	"model_score",
	"rule_action",
	"final_action",
	"is_flagged",
	"has_rule_hit",
	"has_ai_hit",
	"rule_codes",
	"dataset_label",
	"has_label_col",
	*OPTIONAL_ENTITY_COLUMNS,
)

CLICKHOUSE_FACT_COLUMNS: tuple[str, ...] = ("project_id", *FACT_SCHEMA_COLUMNS)

DUCKDB_FACT_COLUMNS_DDL = """
	job_id VARCHAR, job_name VARCHAR, job_created_at VARCHAR, scanned_at TIMESTAMP,
	model_version_id VARCHAR, score_threshold DOUBLE, event_id VARCHAR, user_id VARCHAR,
	tx_timestamp TIMESTAMP, hour_utc INTEGER, amount DOUBLE, model_score DOUBLE,
	rule_action VARCHAR, final_action VARCHAR, is_flagged INTEGER, has_rule_hit INTEGER,
	has_ai_hit INTEGER, rule_codes VARCHAR[], dataset_label INTEGER, has_label_col BOOLEAN,
	device_id VARCHAR, ip_address VARCHAR, card_id VARCHAR, merchant_id VARCHAR, merchant_category VARCHAR
"""


def create_bounded_duckdb_conn(
	threads: int = 2,
	memory_limit: str = "512MB",
	temp_directory: Optional[str] = None,
) -> duckdb.DuckDBPyConnection:
	"""Create an in-memory DuckDB connection capped in RAM/CPU with disk spill (INV-007)."""
	return duckdb.connect(
		":memory:",
		config={
			"threads": threads,
			"memory_limit": memory_limit,
			"temp_directory": temp_directory or str(Path(tempfile.gettempdir()) / "usfds_duckdb_tmp"),
		},
	)


def is_completed_job(job: DetectionJob) -> bool:
	status = job.status.value if hasattr(job.status, "value") else str(job.status)
	return status == "COMPLETED" and bool(job.output_path)


def fact_parquet_key(job: DetectionJob) -> str:
	return f"warehouse/{job.project_id}/fact_transactions/job_{job.job_id}.parquet"


def safe_float(val: Any, default: float = 0.0) -> float:
	if val is None:
		return default
	try:
		res = float(val)
		return default if not math.isfinite(res) else res
	except (ValueError, TypeError):
		return default


def parse_rule_codes(raw_val: Any) -> list[str]:
	if raw_val is None:
		return []
	if isinstance(raw_val, (list, tuple)):
		out: list[str] = []
		for item in raw_val:
			if isinstance(item, dict) and item.get("rule_code"):
				out.append(str(item["rule_code"]))
			elif isinstance(item, str) and item.strip():
				out.append(item.strip())
		return sorted(set(out))
	if isinstance(raw_val, str):
		text = raw_val.strip()
		if not text:
			return []
		try:
			parsed = json.loads(text)
			return parse_rule_codes(parsed)
		except Exception:
			return [text]
	return []


def parse_tx_timestamp(raw_ts: Any) -> Optional[datetime]:
	"""Parse raw timestamp to naive UTC datetime without pandas, or None when absent/bare number."""
	if raw_ts is None or isinstance(raw_ts, bool):
		return None
	if isinstance(raw_ts, (int, float)):
		return None
	if isinstance(raw_ts, datetime):
		dt = raw_ts
	elif isinstance(raw_ts, str):
		text = raw_ts.strip()
		if not text:
			return None
		# Reject bare numeric strings (seconds offset)
		try:
			float(text)
			return None
		except ValueError:
			pass
		dt = _parse_datetime_string(text)
		if dt is None:
			return None
	else:
		return None
	dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
	return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _parse_datetime_string(text: str) -> Optional[datetime]:
	norm = text.replace("Z", "+00:00")
	try:
		return datetime.fromisoformat(norm)
	except ValueError:
		pass
	for fmt in (
		"%Y-%m-%d %H:%M:%S",
		"%Y-%m-%d %H:%M:%S.%f",
		"%Y/%m/%d %H:%M:%S",
		"%Y-%m-%d",
		"%m/%d/%Y %H:%M:%S",
		"%d/%m/%Y %H:%M:%S",
	):
		try:
			return datetime.strptime(text, fmt)
		except ValueError:
			continue
	return None


def extract_hour_utc(raw_ts: Any) -> int:
	parsed = parse_tx_timestamp(raw_ts)
	if parsed is not None:
		return parsed.hour
	num = safe_float(raw_ts, -1.0)
	if num >= 0:
		return int((num // 3600) % 24)
	return 0


def _clean_optional_str(value: Any) -> Optional[str]:
	if value is None:
		return None
	if isinstance(value, float) and not math.isfinite(value):
		return None
	text = str(value).strip()
	if not text or text.lower() in ("nan", "none", "null"):
		return None
	return text


def resolve_optional_entity_column(columns: Sequence[str], target: str) -> Optional[str]:
	resolved = resolve_canonical_column(columns, target)
	if resolved is not None:
		return resolved
	by_lower = {col.strip().lower(): col for col in columns}
	for alias in OPTIONAL_ENTITY_ALIASES.get(target, ()):
		if alias.lower() in by_lower:
			return by_lower[alias.lower()]
	return None


def _naive_utc_dt(value: datetime) -> datetime:
	dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
	return dt.astimezone(timezone.utc).replace(tzinfo=None)


def iter_normalized_fact_batches(
	job: DetectionJob,
	file_storage: IFileStorage,
	batch_size: int = DEFAULT_SYNC_BATCH_SIZE,
) -> Iterator[list[tuple[Any, ...]]]:
	"""Stream normalized C5 fact rows from a COMPLETED job's `predictions.parquet` via bounded DuckDB (0 pandas)."""
	if not is_completed_job(job) or not file_storage.exists(job.output_path):
		return

	threshold = safe_float(job.score_threshold, 0.5)
	has_model = bool(job.model_version_id is not None or (job.summary_metrics or {}).get("has_model", True))
	raw_label_mapping = (job.summary_metrics or {}).get("label_value_mapping")
	label_value_mapping = None
	if isinstance(raw_label_mapping, dict) and raw_label_mapping:
		try:
			label_value_mapping = validate_label_value_mapping(raw_label_mapping)
		except ValueError:
			label_value_mapping = None

	job_id_str = str(job.job_id)
	created = job.created_at or datetime.now(timezone.utc)
	scanned_at_dt = _naive_utc_dt(created)
	job_name_str = job.job_name or f"Job-{job_id_str[:8]}"
	job_created_iso = created.isoformat()
	model_ver_str = str(job.model_version_id) if job.model_version_id else ""

	conn = create_bounded_duckdb_conn()
	try:
		with file_storage.open_local_path(job.output_path) as source_path:
			result = conn.execute("SELECT * FROM read_parquet(?)", [str(source_path)])
			columns = [d[0] for d in result.description]

			id_col = resolve_canonical_column(columns, SystemColumn.EVENT_ID)
			user_col = resolve_canonical_column(columns, SystemColumn.USER_ID)
			ts_col = resolve_canonical_column(columns, SystemColumn.TIMESTAMP)
			amt_col = resolve_canonical_column(columns, SystemColumn.AMOUNT)
			lbl_col = resolve_canonical_column(columns, SystemColumn.LABEL)
			entity_cols = {col: resolve_optional_entity_column(columns, col) for col in OPTIONAL_ENTITY_COLUMNS}
			has_label_col = lbl_col is not None

			row_index = 0
			while True:
				batch = result.fetchmany(max(1, batch_size))
				if not batch:
					break
				out_rows: list[tuple[Any, ...]] = []
				for values in batch:
					row_index += 1
					rec = dict(zip(columns, values))
					ev_raw = rec.get(id_col) if id_col and rec.get(id_col) is not None else f"{job_id_str}:{row_index}"
					m_score = min(
						1.0,
						max(0.0, safe_float(rec.get("model_score", rec.get("fraud_probability", 0.0)), 0.0)),
					)
					final_action = str(
						rec.get("final_action") or ("REVIEW" if rec.get("prediction") == 1 else "ALLOW")
					).upper()
					rule_action = str(rec.get("rule_action") or "ALLOW").upper()
					rule_codes = parse_rule_codes(rec.get("triggered_rules"))
					raw_ts = rec.get(ts_col) if ts_col else None
					tx_ts = parse_tx_timestamp(raw_ts)
					ds_label = -1
					if lbl_col and rec.get(lbl_col) is not None:
						mapped_lbl = apply_label_mapping(rec.get(lbl_col), label_value_mapping)
						if mapped_lbl is not None:
							ds_label = int(mapped_lbl)

					user_raw = rec.get(user_col) if user_col and rec.get(user_col) is not None else "unknown"
					amount = max(0.0, safe_float(rec.get(amt_col) if amt_col else 0.0, 0.0))
					is_flagged = 1 if final_action in ("REJECT", "REVIEW") else 0
					has_rule_hit = 1 if (rule_codes or rule_action in ("REJECT", "REVIEW")) else 0
					has_ai_hit = 1 if (has_model and m_score >= threshold) else 0

					ent_vals = tuple(
						_clean_optional_str(rec.get(src_col)) if src_col else None
						for src_col in (entity_cols[c] for c in OPTIONAL_ENTITY_COLUMNS)
					)
					out_rows.append((
						job_id_str,
						job_name_str,
						job_created_iso,
						scanned_at_dt,
						model_ver_str,
						threshold,
						str(ev_raw),
						str(user_raw),
						tx_ts,
						extract_hour_utc(raw_ts),
						amount,
						m_score,
						rule_action,
						final_action,
						is_flagged,
						has_rule_hit,
						has_ai_hit,
						rule_codes,
						ds_label,
						has_label_col,
						*ent_vals,
					))
				yield out_rows
	finally:
		conn.close()


def write_fact_parquet_no_pandas(
	job: DetectionJob,
	file_storage: IFileStorage,
	batch_size: int = DEFAULT_SYNC_BATCH_SIZE,
) -> tuple[Optional[str], int]:
	"""Write normalized fact Parquet for `job` using bounded DuckDB without pandas. Returns (key, rows_written)."""
	if not is_completed_job(job) or not file_storage.exists(job.output_path):
		return None, 0

	key = fact_parquet_key(job)
	conn = create_bounded_duckdb_conn()
	total_rows = 0
	try:
		conn.execute(f"CREATE TABLE facts_out ({DUCKDB_FACT_COLUMNS_DDL})")
		placeholders = ", ".join(["?"] * len(FACT_SCHEMA_COLUMNS))
		insert_sql = f"INSERT INTO facts_out VALUES ({placeholders})"
		for batch in iter_normalized_fact_batches(job, file_storage, batch_size=batch_size):
			if batch:
				conn.executemany(insert_sql, batch)
				total_rows += len(batch)
		with tempfile.TemporaryDirectory() as tmp_dir:
			tmp_file = Path(tmp_dir) / "fact.parquet"
			conn.execute(f"COPY facts_out TO '{tmp_file.as_posix()}' (FORMAT PARQUET)")
			file_storage.upload_file(tmp_file, key)
		return key, total_rows
	except Exception as exc:
		logger.warning("Could not write warehouse facts for job %s: %s", job.job_id, exc)
		return None, 0
	finally:
		conn.close()
