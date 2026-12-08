"""Bounded DuckDB adapter implementing ILabelFeedbackMaterializer (P-04, INV-007, INV-016).

Strictly ZERO `pandas` imports or `.df()` calls anywhere in this module.
"""
from contextlib import ExitStack
import csv
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional, Sequence
from uuid import UUID

from usfds_core.domain.entities.case import Case, FeedbackCaseRecord, OPEN_STATUSES
from usfds_core.domain.entities.enums import LogicalDataType
from usfds_core.domain.entities.feedback import FeedbackPolicyConfig
from usfds_core.domain.entities.system_metadata import SystemColumnMetadata
from usfds_core.domain.schemas.label_normalization import build_label_parse_sql, validate_label_value_mapping
from usfds_core.domain.schemas.preprocessing_config import NON_ML_COLUMNS, SupportedTimeFormat, SystemColumn
from usfds_core.domain.schemas.system_metadata import build_non_ml_columns, resolve_canonical_column
from usfds_core.services.data_management.duckdb_io import (
	copy_query_to_file,
	create_utc_bounded_duckdb_connection,
	duckdb_type_to_physical_dtype,
	quote_ident,
	quote_literal,
	register_file_view,
	sha256_file,
)
from usfds_core.services.data_management.mapping import DataMappingService
from usfds_core.services.data_management.validation import DataQualityValidationService
from usfds_core.services.feedback.policies import FeedbackStats
from usfds_core.services.feedback.ports import (
	CombineMappedResult,
	CombineSourceSpec,
	FeedbackColumnContext,
	ILabelFeedbackMaterializer,
	MaterializedFeedbackResult,
)
from usfds_core.storage.base_storage import IFileStorage

_ACTION_SEVERITY_SQL = (
	"CASE "
	"WHEN final_action = 'REJECT' THEN 0 "
	"WHEN final_action = 'REVIEW' THEN 1 "
	"WHEN final_action = 'ALLOW' THEN 2 "
	"ELSE 3 END"
)


def _norm_utc_naive(dt: Optional[datetime]) -> datetime:
	if dt is None:
		return datetime.now(timezone.utc).replace(tzinfo=None)
	if dt.tzinfo is None:
		return dt
	return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _norm_case_sort_key(case: Case | FeedbackCaseRecord) -> tuple[datetime, datetime, int, str]:
	upd = _norm_utc_naive(case.updated_at or case.created_at)
	cre = _norm_utc_naive(case.created_at)
	return (upd, cre, int(case.version or 1), str(case.case_id))


def _dedup_cases_to_csv(cases: Sequence[Case | FeedbackCaseRecord], csv_path: Path) -> int:
	latest_by_event: Dict[str, Case] = {}
	for c in cases:
		ev = str(c.event_id or "").strip()
		if not ev:
			continue
		existing = latest_by_event.get(ev)
		if existing is None or _norm_case_sort_key(c) >= _norm_case_sort_key(existing):
			latest_by_event[ev] = c

	with csv_path.open("w", encoding="utf-8", newline="") as fh:
		writer = csv.writer(fh)
		writer.writerow(["event_id", "case_status", "verified_label"])
		for ev, c in latest_by_event.items():
			status_str = c.status.value if hasattr(c.status, "value") else str(c.status)
			lbl_str = "" if c.verified_label is None else str(c.verified_label)
			writer.writerow([ev, status_str, lbl_str])
	return len(latest_by_event)


def _normalize_time_format(time_format: Optional[str]) -> str:
	raw = str(time_format or SupportedTimeFormat.AUTO.value).strip()
	low = raw.lower()
	if low in (
		SupportedTimeFormat.AUTO.value,
		SupportedTimeFormat.EPOCH_SECONDS.value,
		SupportedTimeFormat.EPOCH_MILLIS.value,
		SupportedTimeFormat.ISO8601.value,
	):
		return low
	return raw or SupportedTimeFormat.AUTO.value


def _ts_parse_sql(col_ident: str, col_type: str, time_format: str = "auto") -> str:
	return DataMappingService._timestamp_parse_sql(
		col_ident,
		col_type or "VARCHAR",
		_normalize_time_format(time_format),
	)


def _numeric_parse_sql(col_name: str, col_type: str) -> str:
	q = quote_ident(col_name)
	t_up = (col_type or "").upper()
	if any(k in t_up for k in ("DOUBLE", "FLOAT", "DECIMAL", "NUMERIC", "REAL", "INT", "BIGINT")):
		return f"TRY_CAST({q} AS DOUBLE)"
	cleaned = f"NULLIF(REPLACE(REPLACE(TRIM(CAST({q} AS VARCHAR)), ',', ''), ' ', ''), '')"
	return f"TRY_CAST({cleaned} AS DOUBLE)"


def _boolean_parse_sql(col_name: str) -> str:
	return DataMappingService._boolean_parse_sql(quote_ident(col_name))


def _resolve_combined_column_type(types_across_sources: Sequence[str], col_name: str) -> Optional[str]:
	if col_name == SystemColumn.LABEL.value:
		return "INTEGER"
	if col_name == SystemColumn.AMOUNT.value:
		return "DOUBLE"
	if col_name == SystemColumn.TIMESTAMP.value:
		return "VARCHAR"
	if col_name in (SystemColumn.EVENT_ID.value, SystemColumn.USER_ID.value):
		return "VARCHAR"
	norm = [str(t or "VARCHAR").strip().upper() for t in types_across_sources]
	if len(set(norm)) <= 1:
		return None
	numeric_tokens = ("INT", "BIGINT", "SMALLINT", "TINYINT", "HUGEINT", "DOUBLE", "FLOAT", "REAL", "DECIMAL", "NUMERIC")
	if all(any(tok in t for tok in numeric_tokens) for t in norm):
		return "DOUBLE"
	return "VARCHAR"


def _upload_parquet_file(storage: IFileStorage, local_path: Path, dest_path: str) -> None:
	if (
		getattr(type(storage), "upload_file", None)
		is not getattr(IFileStorage, "upload_file", None)
		and hasattr(storage, "upload_file")
	):
		storage.upload_file(local_path, dest_path)
	elif (
		getattr(type(storage), "save_file", None)
		is not getattr(IFileStorage, "save_file", None)
		and hasattr(storage, "save_file")
	):
		storage.save_file(local_path, dest_path)
	else:
		storage.save_bytes(dest_path, local_path.read_bytes())


class DuckDBLabelFeedbackMaterializer(ILabelFeedbackMaterializer):
	"""Executes bounded-memory DuckDB labeling, C1 MAPPED artifact generation, and dataset combining."""

	def __init__(
		self,
		file_storage: IFileStorage,
		validation_service: Optional[DataQualityValidationService] = None,
	) -> None:
		self.file_storage = file_storage
		self.validation_service = validation_service or DataQualityValidationService()

	def materialize_feedback_mapped(
		self,
		dataset_id: UUID,
		planned_artifact_id: UUID,
		raw_path: str,
		predictions_path: str,
		detection_job_id: UUID,
		detection_completed_at: Optional[datetime],
		cases: Sequence[Case | FeedbackCaseRecord],
		column_ctx: FeedbackColumnContext,
		policy_config: FeedbackPolicyConfig,
		previous_fingerprint: Optional[str] = None,
		previous_mapped_path: Optional[str] = None,
		now: Optional[datetime] = None,
	) -> MaterializedFeedbackResult:
		del detection_job_id
		now_naive = _norm_utc_naive(now)
		det_naive = _norm_utc_naive(detection_completed_at or now)
		now_lit = quote_literal(now_naive.strftime("%Y-%m-%d %H:%M:%S.%f"))
		det_lit = quote_literal(det_naive.strftime("%Y-%m-%d %H:%M:%S.%f"))

		with tempfile.TemporaryDirectory() as tmp_dir:
			tmp_root = Path(tmp_dir)
			cases_csv = tmp_root / "cases.csv"
			num_cases = _dedup_cases_to_csv(cases, cases_csv)

			with ExitStack() as stack:
				raw_local = stack.enter_context(self.file_storage.open_local_path(raw_path))
				pred_local = stack.enter_context(self.file_storage.open_local_path(predictions_path))
				prev_local: Optional[Path] = None
				if previous_mapped_path and self.file_storage.exists(previous_mapped_path):
					prev_local = stack.enter_context(self.file_storage.open_local_path(previous_mapped_path))

				conn = create_utc_bounded_duckdb_connection()
				try:
					raw_cols, raw_types = register_file_view(
						conn, raw_local, view_name="raw_src", source_hint=raw_path
					)
					pred_desc = conn.execute(
						f"DESCRIBE SELECT * FROM read_parquet({quote_literal(pred_local.as_posix())})"
					).fetchall()
					pred_cols = [str(r[0]) for r in pred_desc]
					conn.execute(
						f"CREATE VIEW pred_src AS SELECT * FROM read_parquet({quote_literal(pred_local.as_posix())})"
					)

					conn.execute(
						"CREATE TEMP TABLE cases_dedup (event_id VARCHAR, case_status VARCHAR, verified_label VARCHAR)"
					)
					if num_cases > 0:
						conn.execute(
							"INSERT INTO cases_dedup "
							"SELECT CAST(event_id AS VARCHAR), CAST(case_status AS VARCHAR), CAST(verified_label AS VARCHAR) "
							f"FROM read_csv({quote_literal(cases_csv.as_posix())}, header=true, all_varchar=true, nullstr='')"
						)

					# Deduplicate predictions per event_id prioritizing REJECT > REVIEW > ALLOW
					pred_ev_col = resolve_canonical_column(pred_cols, SystemColumn.EVENT_ID)
					if pred_ev_col is None:
						conn.execute(
							"CREATE VIEW pred_dedup AS SELECT CAST(NULL AS VARCHAR) AS event_id, 'ALLOW' AS final_action WHERE FALSE"
						)
					else:
						fallback_act = (
							"CASE WHEN TRY_CAST(\"prediction\" AS BIGINT) = 1 THEN 'REVIEW' ELSE 'ALLOW' END"
							if "prediction" in pred_cols
							else "'ALLOW'"
						)
						act_expr = (
							f"UPPER(COALESCE(NULLIF(TRIM(CAST(\"final_action\" AS VARCHAR)), ''), {fallback_act}))"
							if "final_action" in pred_cols
							else f"UPPER({fallback_act})"
						)
						pred_ev_expr = f"NULLIF(TRIM(CAST({quote_ident(pred_ev_col)} AS VARCHAR)), '')"
						conn.execute(
							"CREATE VIEW pred_dedup AS "
							"SELECT event_id, final_action FROM ("
							f"SELECT {pred_ev_expr} AS event_id, {act_expr} AS final_action, "
							f"ROW_NUMBER() OVER (PARTITION BY {pred_ev_expr} ORDER BY "
							f"CASE WHEN {act_expr} = 'REJECT' THEN 0 WHEN {act_expr} = 'REVIEW' THEN 1 WHEN {act_expr} = 'ALLOW' THEN 2 ELSE 3 END ASC"
							") AS rn "
							f"FROM pred_src WHERE {pred_ev_expr} IS NOT NULL"
							") WHERE rn = 1"
						)

					if column_ctx.event_id_column not in raw_cols:
						raise ValueError(
							f"Cột event_id '{column_ctx.event_id_column}' không tồn tại trong RAW artifact."
						)

					if column_ctx.time_column not in raw_cols:
						raise ValueError(
							f"Cột thời gian '{column_ctx.time_column}' không tồn tại trong RAW artifact."
						)
					raw_ev_key = f"NULLIF(TRIM(CAST(r.{quote_ident(column_ctx.event_id_column)} AS VARCHAR)), '')"
					ts_col_ident = f"r.{quote_ident(column_ctx.time_column)}"
					ts_col_type = raw_types.get(column_ctx.time_column, "VARCHAR")
					ts_sql = _ts_parse_sql(ts_col_ident, ts_col_type, column_ctx.time_format)
					ts_not_blank = DataMappingService._not_blank_sql(ts_col_ident, ts_col_type)
					ts_chk = conn.execute(
						f"SELECT SUM(CASE WHEN {ts_not_blank} THEN 1 ELSE 0 END), "
						f"SUM(CASE WHEN ({ts_not_blank}) AND ({ts_sql}) IS NULL THEN 1 ELSE 0 END) "
						"FROM raw_src r"
					).fetchone()
					ts_non_blank = int(ts_chk[0] or 0) if ts_chk else 0
					ts_invalid = int(ts_chk[1] or 0) if ts_chk else 0
					if ts_non_blank > 0 and (ts_invalid / ts_non_blank) > 0.05:
						raise ValueError(
							f"Cột thời gian '{column_ctx.time_column}' có {ts_invalid}/{ts_non_blank} giá trị không thể chuyển đổi theo định dạng '{_normalize_time_format(column_ctx.time_format)}'."
						)

					verified_cond = "UPPER(COALESCE(c.case_status, '')) IN ('RESOLVED_FRAUD', 'RESOLVED_LEGITIMATE')"
					verified_label_sql = (
						"CASE "
						"WHEN UPPER(COALESCE(c.verified_label, '')) IN ('FRAUD', '1', 'TRUE', 'POSITIVE') THEN 1 "
						"WHEN UPPER(COALESCE(c.verified_label, '')) IN ('LEGITIMATE', 'LEGIT', '0', 'FALSE', 'NEGATIVE') THEN 0 "
						"WHEN UPPER(COALESCE(c.case_status, '')) = 'RESOLVED_FRAUD' THEN 1 "
						"ELSE 0 END"
					)
					open_vals_sql = ", ".join(quote_literal(s.value.upper()) for s in OPEN_STATUSES)
					open_cond = f"UPPER(COALESCE(c.case_status, '')) IN ({open_vals_sql})"
					flagged_unsent_cond = "COALESCE(p.final_action, 'ALLOW') IN ('REJECT', 'REVIEW')"

					unflagged_policy = str(policy_config.unflagged_policy or "assume_legit_after_maturity").strip()
					if unflagged_policy == "assume_legit_after_maturity":
						maturity_days = int(policy_config.unflagged_params.get("maturity_days", 0))
						maturity_ref = str(policy_config.unflagged_params.get("maturity_reference", "tx_timestamp"))
						if maturity_ref == "job_completed_at":
							ref_ts_sql = f"TIMESTAMP {det_lit}"
						else:
							ref_ts_sql = ts_sql
						mat_expr = f"({ref_ts_sql} + INTERVAL '{maturity_days}' DAY)"
						if maturity_days <= 0:
							allow_group_sql = "'ALLOW_MATURED'"
							allow_label_sql = "0"
							unmatured_at_sql = "CAST(NULL AS TIMESTAMP)"
						else:
							allow_group_sql = f"CASE WHEN {mat_expr} IS NOT NULL AND {mat_expr} <= TIMESTAMP {now_lit} THEN 'ALLOW_MATURED' ELSE 'ALLOW_UNMATURED' END"
							allow_label_sql = f"CASE WHEN {mat_expr} IS NOT NULL AND {mat_expr} <= TIMESTAMP {now_lit} THEN 0 ELSE CAST(NULL AS INTEGER) END"
							unmatured_at_sql = f"CASE WHEN {mat_expr} IS NULL OR {mat_expr} <= TIMESTAMP {now_lit} THEN CAST(NULL AS TIMESTAMP) ELSE {mat_expr} END"
					elif unflagged_policy == "verified_only":
						allow_group_sql = "'ALLOW_UNMATURED'"
						allow_label_sql = "CAST(NULL AS INTEGER)"
						unmatured_at_sql = "CAST(NULL AS TIMESTAMP)"
					elif unflagged_policy == "dataset_fallback_only":
						fb_col = column_ctx.fallback_label_column
						if fb_col and fb_col in raw_cols:
							fb_ident = f"r.{quote_ident(fb_col)}"
							fb_type = raw_types.get(fb_col, "VARCHAR")
							validated_fb_map = validate_label_value_mapping(column_ctx.label_value_mapping)
							fb_parsed = build_label_parse_sql(fb_ident, fb_type, validated_fb_map)
							fb_not_blank = DataMappingService._not_blank_sql(fb_ident, fb_type)
							invalid_fb_cnt = conn.execute(
								f"SELECT COUNT(*) FROM raw_src r "
								f"LEFT JOIN cases_dedup c ON {raw_ev_key} = NULLIF(TRIM(c.event_id), '') "
								f"LEFT JOIN pred_dedup p ON {raw_ev_key} = p.event_id "
								f"WHERE NOT ({verified_cond}) AND NOT ({open_cond}) AND NOT ({flagged_unsent_cond}) "
								f"AND ({fb_not_blank}) AND ({fb_parsed}) IS NULL"
							).fetchone()[0]
							if int(invalid_fb_cnt or 0) > 0:
								raise ValueError(
									f"Cột nhãn dự phòng '{fb_col}' chứa {int(invalid_fb_cnt)} giá trị không hợp lệ theo chuẩn nhãn nhị phân (0/1) trong chế độ dataset_fallback_only."
								)
							allow_group_sql = f"CASE WHEN ({fb_parsed}) IS NOT NULL THEN 'FALLBACK_LABELED' ELSE 'ALLOW_UNMATURED' END"
							allow_label_sql = f"({fb_parsed})"
							unmatured_at_sql = "CAST(NULL AS TIMESTAMP)"
						else:
							allow_group_sql = "'ALLOW_UNMATURED'"
							allow_label_sql = "CAST(NULL AS INTEGER)"
							unmatured_at_sql = "CAST(NULL AS TIMESTAMP)"
					else:
						raise ValueError(f"Unflagged policy '{unflagged_policy}' chưa được Materializer hỗ trợ.")

					group_case_sql = (
						f"CASE "
						f"WHEN {verified_cond} THEN (CASE WHEN ({verified_label_sql}) = 1 THEN 'VERIFIED_FRAUD' ELSE 'VERIFIED_LEGIT' END) "
						f"WHEN {open_cond} THEN 'OPEN_CASE' "
						f"WHEN {flagged_unsent_cond} THEN 'FLAGGED_UNSENT' "
						f"ELSE {allow_group_sql} END"
					)
					final_label_sql = (
						f"CASE "
						f"WHEN {verified_cond} THEN ({verified_label_sql}) "
						f"WHEN {open_cond} THEN CAST(NULL AS INTEGER) "
						f"WHEN {flagged_unsent_cond} THEN CAST(NULL AS INTEGER) "
						f"ELSE {allow_label_sql} END"
					)

					conn.execute(
						f"CREATE VIEW classified_raw AS "
						f"SELECT r.*, {raw_ev_key} AS __fb_event_key, "
						f"({group_case_sql}) AS __fb_group, "
						f"({final_label_sql}) AS __fb_label, "
						f"({unmatured_at_sql}) AS __fb_next_maturity_at "
						f"FROM raw_src r "
						f"LEFT JOIN cases_dedup c ON {raw_ev_key} = NULLIF(TRIM(c.event_id), '') "
						f"LEFT JOIN pred_dedup p ON {raw_ev_key} = p.event_id"
					)

					stat_row = conn.execute(
						"SELECT "
						"COUNT(*) AS total_raw_rows, "
						"COALESCE(SUM(CASE WHEN __fb_group = 'VERIFIED_FRAUD' THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_group = 'VERIFIED_LEGIT' THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_group = 'OPEN_CASE' THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_group = 'FLAGGED_UNSENT' THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_group = 'ALLOW_MATURED' THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_group = 'ALLOW_UNMATURED' THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_group = 'FALLBACK_LABELED' THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_label IS NOT NULL THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_label = 1 THEN 1 ELSE 0 END), 0), "
						"COALESCE(SUM(CASE WHEN __fb_label = 0 THEN 1 ELSE 0 END), 0), "
						"MIN(__fb_next_maturity_at) "
						"FROM classified_raw"
					).fetchone()

					(
						total_raw_rows,
						verified_fraud_cnt,
						verified_legit_cnt,
						open_case_cnt,
						flagged_unsent_cnt,
						allow_matured_cnt,
						allow_unmatured_cnt,
						fallback_labeled_cnt,
						total_labeled_rows,
						positive_cnt,
						negative_cnt,
						min_maturity_ts,
					) = stat_row

					next_maturity_dt: Optional[datetime] = None
					if isinstance(min_maturity_ts, datetime):
						next_maturity_dt = (
							min_maturity_ts.replace(tzinfo=timezone.utc)
							if min_maturity_ts.tzinfo is None
							else min_maturity_ts.astimezone(timezone.utc)
						)

					# Streaming SHA-256 fingerprint over sorted (event_key, label) pairs (0 full-frame RAM load)
					fp_hasher = hashlib.sha256()
					fp_hasher.update(f"policy={unflagged_policy}|".encode("utf-8"))
					cur = conn.execute(
						"SELECT COALESCE(__fb_event_key, ''), CAST(__fb_label AS INTEGER) "
						"FROM classified_raw WHERE __fb_label IS NOT NULL "
						"ORDER BY 1 ASC, 2 ASC"
					)
					while True:
						chunk = cur.fetchmany(10000)
						if not chunk:
							break
						for ev_val, lbl_val in chunk:
							fp_hasher.update(f"{ev_val}={lbl_val};".encode("utf-8"))
					label_fingerprint = fp_hasher.hexdigest()

					base_stats = FeedbackStats(
						has_completed_detection_job=True,
						validation_status="PENDING",
						total_raw_rows=int(total_raw_rows or 0),
						verified_fraud_count=int(verified_fraud_cnt or 0),
						verified_legit_count=int(verified_legit_cnt or 0),
						open_case_count=int(open_case_cnt or 0),
						flagged_unsent_count=int(flagged_unsent_cnt or 0),
						allow_matured_count=int(allow_matured_cnt or 0),
						allow_unmatured_count=int(allow_unmatured_cnt or 0),
						fallback_labeled_count=int(fallback_labeled_cnt or 0),
						total_labeled_rows=int(total_labeled_rows or 0),
						positive_count=int(positive_cnt or 0),
						negative_count=int(negative_cnt or 0),
					)

					if previous_fingerprint and label_fingerprint == previous_fingerprint and prev_local is not None:
						return MaterializedFeedbackResult(
							skipped_identical=True,
							label_fingerprint=label_fingerprint,
							stats=base_stats,
							next_maturity_at=next_maturity_dt,
							delta={"added": 0, "relabeled": 0, "revoked": 0},
						)

					# Compute label delta against previous MAPPED artifact (if present)
					delta = {
						"added": int(total_labeled_rows or 0),
						"relabeled": 0,
						"revoked": 0,
					}
					if prev_local is not None:
						prev_cols_desc = conn.execute(
							f"DESCRIBE SELECT * FROM read_parquet({quote_literal(prev_local.as_posix())})"
						).fetchall()
						prev_col_names = {str(r[0]) for r in prev_cols_desc}
						if "event_id" in prev_col_names and "label" in prev_col_names:
							conn.execute(
								"CREATE TEMP TABLE prev_labels AS "
								"SELECT NULLIF(TRIM(CAST(event_id AS VARCHAR)), '') AS event_key, "
								"CAST(TRY_CAST(label AS BIGINT) AS INTEGER) AS prev_label "
								f"FROM read_parquet({quote_literal(prev_local.as_posix())}) "
								"WHERE label IS NOT NULL"
							)
							d_row = conn.execute(
								"WITH cur_labels AS ("
								"SELECT __fb_event_key AS event_key, CAST(__fb_label AS INTEGER) AS cur_label "
								"FROM classified_raw WHERE __fb_label IS NOT NULL"
								") "
								"SELECT "
								"COALESCE(SUM(CASE WHEN p.prev_label IS NULL AND c.cur_label IS NOT NULL THEN 1 ELSE 0 END), 0), "
								"COALESCE(SUM(CASE WHEN p.prev_label IS NOT NULL AND c.cur_label IS NOT NULL AND p.prev_label != c.cur_label THEN 1 ELSE 0 END), 0), "
								"COALESCE(SUM(CASE WHEN p.prev_label IS NOT NULL AND c.cur_label IS NULL THEN 1 ELSE 0 END), 0) "
								"FROM prev_labels p FULL OUTER JOIN cur_labels c ON p.event_key = c.event_key"
							).fetchone()
							delta = {
								"added": int(d_row[0] or 0),
								"relabeled": int(d_row[1] or 0),
								"revoked": int(d_row[2] or 0),
							}

					# Project canonical standardized MAPPED output view
					sem_by_key = {str(k): str(v) for k, v in (column_ctx.column_semantic_types or {}).items()}
					meta_type_by_key = {
						m.column_key: str(m.logical_type.value if hasattr(m.logical_type, "value") else m.logical_type)
						for m in (column_ctx.active_metadata or [])
					}
					out_ts_parsed = _ts_parse_sql(
						quote_ident(column_ctx.time_column),
						raw_types.get(column_ctx.time_column, "VARCHAR"),
						column_ctx.time_format,
					)
					select_exprs: Dict[str, str] = {
						SystemColumn.EVENT_ID.value: f"CAST({quote_ident(column_ctx.event_id_column)} AS VARCHAR)",
						SystemColumn.USER_ID.value: f"CAST({quote_ident(column_ctx.user_id_column)} AS VARCHAR)",
						SystemColumn.TIMESTAMP.value: f"strftime({out_ts_parsed}, '%Y-%m-%d %H:%M:%S')",
						SystemColumn.AMOUNT.value: _numeric_parse_sql(
							column_ctx.amount_column,
							raw_types.get(column_ctx.amount_column, "VARCHAR"),
						),
						SystemColumn.LABEL.value: "CAST(__fb_label AS INTEGER)",
					}
					col_mapping: Dict[str, str] = {
						column_ctx.event_id_column: SystemColumn.EVENT_ID.value,
						column_ctx.user_id_column: SystemColumn.USER_ID.value,
						column_ctx.time_column: SystemColumn.TIMESTAMP.value,
						column_ctx.amount_column: SystemColumn.AMOUNT.value,
					}
					if column_ctx.fallback_label_column and column_ctx.fallback_label_column in raw_cols:
						col_mapping[column_ctx.fallback_label_column] = SystemColumn.LABEL.value

					for raw_col, target_col in (column_ctx.optional_columns or {}).items():
						if raw_col not in raw_cols or target_col in select_exprs:
							continue
						sem_type = sem_by_key.get(target_col) or meta_type_by_key.get(target_col) or ""
						if sem_type == LogicalDataType.NUMERIC.value:
							expr = _numeric_parse_sql(raw_col, raw_types.get(raw_col, "VARCHAR"))
						elif sem_type == LogicalDataType.DATETIME.value:
							dt_parsed = _ts_parse_sql(
								quote_ident(raw_col),
								raw_types.get(raw_col, "VARCHAR"),
								column_ctx.time_format,
							)
							expr = f"strftime({dt_parsed}, '%Y-%m-%d %H:%M:%S')"
						elif sem_type == LogicalDataType.BOOLEAN.value:
							expr = _boolean_parse_sql(raw_col)
						else:
							expr = quote_ident(raw_col)
						select_exprs[target_col] = expr
						col_mapping[raw_col] = target_col

					retained_columns = list(select_exprs.keys())
					select_sql = (
						"SELECT "
						+ ", ".join(f"{expr} AS {quote_ident(out_col)}" for out_col, expr in select_exprs.items())
						+ " FROM classified_raw WHERE __fb_label IS NOT NULL"
					)

					tmp_mapped = tmp_root / "mapped.parquet"
					copy_query_to_file(conn, select_sql, tmp_mapped, ".parquet")
					checksum = sha256_file(tmp_mapped)

					storage_path = f"datasets/{dataset_id}/mapped/{planned_artifact_id}/mapped.parquet"
					_upload_parquet_file(self.file_storage, tmp_mapped, storage_path)

					out_cols, out_types = register_file_view(
						conn, tmp_mapped, view_name="mapped_out", source_hint=storage_path
					)
					quality_report = self.validation_service.validate_duckdb(conn, view_name="mapped_out")
					schema_snapshot = {
						col: duckdb_type_to_physical_dtype(out_types[col]) for col in out_cols
					}
				finally:
					conn.close()

		resolved_sem_types: Dict[str, str] = {}
		for col_key in retained_columns:
			if col_key in sem_by_key:
				resolved_sem_types[col_key] = sem_by_key[col_key]
			elif col_key in meta_type_by_key:
				resolved_sem_types[col_key] = meta_type_by_key[col_key]

		report_dict = quality_report.to_dict()
		report_dict["column_mapping"] = col_mapping
		report_dict["column_semantic_types"] = resolved_sem_types
		if column_ctx.label_value_mapping is not None:
			report_dict["label_value_mapping"] = dict(column_ctx.label_value_mapping)
		report_dict["retained_columns"] = retained_columns
		active_meta_list = list(column_ctx.active_metadata or [])
		report_dict["non_ml_columns"] = sorted(
			build_non_ml_columns(active_meta_list) if active_meta_list else list(NON_ML_COLUMNS)
		)
		if active_meta_list:
			report_dict["metadata_snapshot"] = DataMappingService._serialize_metadata_snapshot(active_meta_list)
		if column_ctx.time_format:
			report_dict["time_format"] = str(column_ctx.time_format)

		final_stats = FeedbackStats(
			has_completed_detection_job=True,
			validation_status=quality_report.validation_status,
			total_raw_rows=base_stats.total_raw_rows,
			verified_fraud_count=base_stats.verified_fraud_count,
			verified_legit_count=base_stats.verified_legit_count,
			open_case_count=base_stats.open_case_count,
			flagged_unsent_count=base_stats.flagged_unsent_count,
			allow_matured_count=base_stats.allow_matured_count,
			allow_unmatured_count=base_stats.allow_unmatured_count,
			fallback_labeled_count=base_stats.fallback_labeled_count,
			total_labeled_rows=base_stats.total_labeled_rows,
			positive_count=base_stats.positive_count,
			negative_count=base_stats.negative_count,
		)

		return MaterializedFeedbackResult(
			skipped_identical=False,
			label_fingerprint=label_fingerprint,
			stats=final_stats,
			next_maturity_at=next_maturity_dt,
			delta=delta,
			storage_path=storage_path,
			checksum_sha256=checksum,
			schema_snapshot=schema_snapshot,
			row_count=quality_report.total_rows,
			column_count=quality_report.total_columns,
			validation_status=quality_report.validation_status,
			validation_report=report_dict,
		)

	def combine_mapped_artifacts(
		self,
		new_dataset_id: UUID,
		new_artifact_id: UUID,
		sources: Sequence[CombineSourceSpec],
		active_metadata: Sequence[SystemColumnMetadata],
	) -> CombineMappedResult:
		if len(sources) < 2:
			raise ValueError("Cần ít nhất 2 nguồn MAPPED để gộp tập dữ liệu.")

		core_required = [
			SystemColumn.EVENT_ID.value,
			SystemColumn.USER_ID.value,
			SystemColumn.TIMESTAMP.value,
			SystemColumn.AMOUNT.value,
			SystemColumn.LABEL.value,
		]

		with tempfile.TemporaryDirectory() as tmp_dir:
			tmp_root = Path(tmp_dir)
			with ExitStack() as stack:
				conn = create_utc_bounded_duckdb_connection()
				try:
					source_cols_list: List[List[str]] = []
					source_types_list: List[Dict[str, str]] = []
					local_paths: List[Path] = []
					for spec in sources:
						lp = stack.enter_context(self.file_storage.open_local_path(spec.mapped_path))
						local_paths.append(lp)
						desc = conn.execute(
							f"DESCRIBE SELECT * FROM read_parquet({quote_literal(lp.as_posix())})"
						).fetchall()
						source_cols_list.append([str(r[0]) for r in desc])
						source_types_list.append({str(r[0]): str(r[1]) for r in desc})

					common_set = set(source_cols_list[0])
					for cols in source_cols_list[1:]:
						common_set &= set(cols)

					missing_req = [c for c in core_required if c not in common_set]
					if missing_req:
						raise ValueError(
							f"Các tập dữ liệu thiếu cột chuẩn chung ({', '.join(missing_req)}) để gộp."
						)

					common_cols = [c for c in source_cols_list[0] if c in common_set]
					col_select = ", ".join(quote_ident(c) for c in common_cols)
					cast_targets = {
						c: _resolve_combined_column_type([st[c] for st in source_types_list], c)
						for c in common_cols
					}

					union_parts: List[str] = []
					for idx, (spec, lp, src_types) in enumerate(zip(sources, local_paths, source_types_list)):
						# Prefer INFERENCE verified datasets (priority 0) over TRAINING (priority 1), then newest artifact_created_at, then source index
						priority = 0 if str(spec.dataset_purpose).upper() == "INFERENCE" else 1
						created_us = int(_norm_utc_naive(spec.artifact_created_at).timestamp() * 1_000_000) if spec.artifact_created_at else 0
						src_exprs: List[str] = []
						for c in common_cols:
							q = quote_ident(c)
							target_t = cast_targets[c]
							src_t_up = src_types.get(c, "").upper()
							if c == SystemColumn.TIMESTAMP.value and ("TIMESTAMP" in src_t_up or src_t_up == "DATE"):
								src_exprs.append(f"strftime(TRY_CAST({q} AS TIMESTAMP), '%Y-%m-%d %H:%M:%S') AS {q}")
							elif target_t is not None:
								src_exprs.append(f"TRY_CAST({q} AS {target_t}) AS {q}")
							else:
								src_exprs.append(q)
						union_parts.append(
							f"SELECT {', '.join(src_exprs)}, {priority} AS __src_priority, {created_us}::BIGINT AS __src_created_at, {idx} AS __src_idx "
							f"FROM read_parquet({quote_literal(lp.as_posix())})"
						)

					union_sql = " UNION ALL ".join(union_parts)
					combined_sql = (
						f"SELECT {col_select} FROM ("
						f"SELECT *, ROW_NUMBER() OVER ("
						f"PARTITION BY CAST(event_id AS VARCHAR) "
						f"ORDER BY __src_priority ASC, __src_created_at DESC, __src_idx DESC"
						f") AS __rn FROM ({union_sql})"
						f") WHERE __rn = 1"
					)

					tmp_combined = tmp_root / "mapped.parquet"
					copy_query_to_file(conn, combined_sql, tmp_combined, ".parquet")
					checksum = sha256_file(tmp_combined)

					storage_path = f"datasets/{new_dataset_id}/mapped/{new_artifact_id}/mapped.parquet"
					_upload_parquet_file(self.file_storage, tmp_combined, storage_path)

					out_cols, out_types = register_file_view(
						conn, tmp_combined, view_name="combined_out", source_hint=storage_path
					)
					quality_report = self.validation_service.validate_duckdb(conn, view_name="combined_out")
					schema_snapshot = {
						col: duckdb_type_to_physical_dtype(out_types[col]) for col in out_cols
					}
				finally:
					conn.close()

		# Merge raw->canonical column_mapping, semantic types, label_value_mapping & time_format from source reports
		merged_col_mapping: Dict[str, str] = {}
		sem_types: Dict[str, str] = {}
		label_value_mapping: Optional[Dict[str, int]] = None
		time_format = "auto"
		common_col_set = set(common_cols)
		for spec in sources:
			vr = spec.validation_report or {}
			if isinstance(vr.get("column_mapping"), dict):
				for raw_k, std_v in vr["column_mapping"].items():
					std_str = str(std_v)
					raw_str = str(raw_k)
					if std_str in common_col_set and raw_str not in merged_col_mapping:
						merged_col_mapping[raw_str] = std_str
			if isinstance(vr.get("column_semantic_types"), dict):
				for k, v in vr["column_semantic_types"].items():
					if k in common_col_set and k not in sem_types:
						sem_types[str(k)] = str(v)
			if label_value_mapping is None and isinstance(vr.get("label_value_mapping"), dict):
				label_value_mapping = {str(k): int(v) for k, v in vr["label_value_mapping"].items()}
			if vr.get("time_format"):
				time_format = _normalize_time_format(str(vr["time_format"]))

		mapped_targets = set(merged_col_mapping.values())
		for c in common_cols:
			if c not in mapped_targets and c not in merged_col_mapping:
				merged_col_mapping[c] = c

		active_meta_list = list(active_metadata or [])
		meta_type_by_key = {
			m.column_key: str(m.logical_type.value if hasattr(m.logical_type, "value") else m.logical_type)
			for m in active_meta_list
		}
		for c in common_cols:
			if c not in sem_types and c in meta_type_by_key:
				sem_types[c] = meta_type_by_key[c]

		report_dict = quality_report.to_dict()
		report_dict["column_mapping"] = merged_col_mapping
		report_dict["column_semantic_types"] = sem_types
		if label_value_mapping is not None:
			report_dict["label_value_mapping"] = label_value_mapping
		report_dict["retained_columns"] = list(common_cols)
		report_dict["non_ml_columns"] = sorted(
			build_non_ml_columns(active_meta_list) if active_meta_list else list(NON_ML_COLUMNS)
		)
		if active_meta_list:
			report_dict["metadata_snapshot"] = DataMappingService._serialize_metadata_snapshot(active_meta_list)
		report_dict["time_format"] = time_format
		report_dict["source_dataset_ids"] = [str(s.dataset_id) for s in sources]

		return CombineMappedResult(
			storage_path=storage_path,
			checksum_sha256=checksum,
			schema_snapshot=schema_snapshot,
			row_count=quality_report.total_rows,
			column_count=quality_report.total_columns,
			validation_status=quality_report.validation_status,
			validation_report=report_dict,
		)


__all__ = ["DuckDBLabelFeedbackMaterializer"]
