"""Pure DB-free Data Ingestion and Schema Mapping executors (P-03, INV-005, INV-016)."""
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Optional, Tuple, Union

from usfds_core.domain.entities.enums import (
	ColumnCategory,
	ColumnMlRole,
	LogicalDataType,
	PipelineStage,
	ValidationStatus,
)
from usfds_core.domain.entities.system_metadata import SystemColumnMetadata
from usfds_core.domain.schemas.artifact_output import validate_stage_outputs
from usfds_core.domain.schemas.compute_payloads import (
	DataIngestionPayload,
	DataIngestionResult,
	SchemaMappingPayload,
	SchemaMappingResult,
)
from usfds_core.domain.schemas.label_normalization import (
	build_label_parse_sql,
	validate_label_value_mapping,
)
from usfds_core.domain.schemas.preprocessing_config import SupportedTimeFormat, SystemColumn
from usfds_core.domain.schemas.system_metadata import build_non_ml_columns
from usfds_core.services.data_management.duckdb_io import (
	copy_query_to_file,
	create_utc_bounded_duckdb_connection,
	duckdb_type_to_physical_dtype,
	is_duckdb_datetime_type,
	quote_ident,
	quote_literal,
	register_file_view,
	sha256_file,
)
from usfds_core.services.data_management.profiling import DataProfilingService
from usfds_core.services.data_management.validation import (
	DataQualityReport,
	DataQualityValidationService,
)
from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator
from usfds_core.storage.base_storage import IFileStorage

ALLOWED_RAW_EXTENSIONS = {".csv", ".parquet", ".pq", ".json", ".txt"}
_FLOAT_TYPES = {"FLOAT", "FLOAT4", "FLOAT8", "DOUBLE", "REAL"}

_AUTO_TIME_FORMATS = (
	"['%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S', "
	"'%Y-%m-%d', '%Y/%m/%d %H:%M:%S', '%Y/%m/%d', "
	"'%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y', "
	"'%m/%d/%Y %H:%M:%S', '%m/%d/%Y %H:%M', '%m/%d/%Y']"
)


def not_blank_sql(col_ident: str, col_type: str) -> str:
	t_up = col_type.strip().upper()
	if t_up in _FLOAT_TYPES:
		return f"{col_ident} IS NOT NULL AND NOT isnan({col_ident}) AND trim(CAST({col_ident} AS VARCHAR)) != ''"
	return f"{col_ident} IS NOT NULL AND trim(CAST({col_ident} AS VARCHAR)) != ''"


def timestamp_parse_sql(
	col_ident: str,
	col_type: str,
	time_format: Union[SupportedTimeFormat, str],
) -> str:
	fmt_str = time_format.value if isinstance(time_format, SupportedTimeFormat) else str(time_format)
	if fmt_str == SupportedTimeFormat.EPOCH_SECONDS.value:
		num_expr = f"TRY_CAST({col_ident} AS DOUBLE)"
		return (
			f"CASE WHEN {num_expr} IS NOT NULL AND isfinite({num_expr}) "
			f"THEN CAST(to_timestamp({num_expr}) AS TIMESTAMP) ELSE NULL END"
		)
	if fmt_str == SupportedTimeFormat.EPOCH_MILLIS.value:
		num_expr = f"TRY_CAST({col_ident} AS DOUBLE)"
		return (
			f"CASE WHEN {num_expr} IS NOT NULL AND isfinite({num_expr}) "
			f"THEN CAST(to_timestamp({num_expr} / 1000.0) AS TIMESTAMP) ELSE NULL END"
		)
	if fmt_str in (SupportedTimeFormat.AUTO.value, SupportedTimeFormat.ISO8601.value):
		if is_duckdb_datetime_type(col_type):
			return f"CAST(TRY_CAST({col_ident} AS TIMESTAMPTZ) AS TIMESTAMP)"
		trimmed = f"trim(CAST({col_ident} AS VARCHAR))"
		return (
			f"CAST(COALESCE("
			f"TRY_CAST({trimmed} AS TIMESTAMPTZ), "
			f"CAST(TRY_CAST({trimmed} AS TIMESTAMP) AS TIMESTAMPTZ), "
			f"CAST(try_strptime({trimmed}, {_AUTO_TIME_FORMATS}) AS TIMESTAMPTZ)"
			f") AS TIMESTAMP)"
		)
	trimmed = f"trim(CAST({col_ident} AS VARCHAR))"
	return f"try_strptime({trimmed}, {quote_literal(fmt_str)})"


def numeric_parse_sql(col_ident: str) -> str:
	num_expr = f"TRY_CAST({col_ident} AS DOUBLE)"
	return f"CASE WHEN {num_expr} IS NOT NULL AND isfinite({num_expr}) THEN {num_expr} ELSE NULL END"


def boolean_parse_sql(col_ident: str) -> str:
	norm = f"lower(trim(CAST({col_ident} AS VARCHAR)))"
	return (
		f"CASE "
		f"WHEN {col_ident} IS NULL OR trim(CAST({col_ident} AS VARCHAR)) = '' THEN NULL "
		f"WHEN {norm} IN ('true', '1', '1.0', 'yes', 'y', 't') THEN TRUE "
		f"WHEN {norm} IN ('false', '0', '0.0', 'no', 'n', 'f') THEN FALSE "
		f"ELSE NULL END"
	)


def serialize_metadata_snapshot(active_metadata: List[SystemColumnMetadata]) -> List[Dict[str, Any]]:
	snapshot: List[Dict[str, Any]] = []
	for meta in active_metadata:
		cat_val = meta.category.value if hasattr(meta.category, "value") else str(meta.category)
		type_val = meta.logical_type.value if hasattr(meta.logical_type, "value") else str(meta.logical_type)
		role_val = meta.ml_role.value if hasattr(meta.ml_role, "value") else str(meta.ml_role)
		snapshot.append(
			{
				"column_key": meta.column_key,
				"display_name": meta.display_name,
				"category": cat_val,
				"logical_type": type_val,
				"is_required": bool(meta.is_required),
				"ml_role": role_val,
				"is_active": bool(meta.is_active),
				"aliases": list(meta.aliases or []),
			}
		)
	return snapshot


def deserialize_metadata_snapshot(snapshot: List[Dict[str, Any]]) -> List[SystemColumnMetadata]:
	items: List[SystemColumnMetadata] = []
	for raw in snapshot:
		if not isinstance(raw, dict) or not raw.get("column_key"):
			continue
		cat = raw.get("category", ColumnCategory.DOMAIN.value)
		ltype = raw.get("logical_type", LogicalDataType.STRING.value)
		role = raw.get("ml_role", ColumnMlRole.FEATURE.value)
		try:
			cat_enum = ColumnCategory(cat)
		except ValueError:
			cat_enum = ColumnCategory.DOMAIN
		try:
			ltype_enum = LogicalDataType(ltype)
		except ValueError:
			ltype_enum = LogicalDataType.STRING
		try:
			role_enum = ColumnMlRole(role)
		except ValueError:
			role_enum = ColumnMlRole.FEATURE
		items.append(
			SystemColumnMetadata(
				column_key=str(raw["column_key"]),
				display_name=str(raw.get("display_name") or raw["column_key"]),
				category=cat_enum,
				logical_type=ltype_enum,
				is_required=bool(raw.get("is_required", False)),
				ml_role=role_enum,
				is_active=bool(raw.get("is_active", True)),
				aliases=[str(a) for a in (raw.get("aliases") or [])],
			)
		)
	return items


class DataIngestionExecutor:
	"""Phase 2 pure compute executor for RAW dataset ingestion via bounded DuckDB (0 DB)."""

	def __init__(
		self,
		file_storage: IFileStorage,
		profiling_service: Optional[DataProfilingService] = None,
		schema_validator: Optional[ProjectSchemaValidator] = None,
	) -> None:
		self.file_storage = file_storage
		self.profiling_service = profiling_service or DataProfilingService()
		self.schema_validator = schema_validator or ProjectSchemaValidator()

	def _cleanup_written_output(self, storage_dest: str) -> None:
		try:
			self.file_storage.delete(storage_dest)
		except Exception:
			pass

	def execute(self, payload: DataIngestionPayload) -> DataIngestionResult:
		"""Read staged file, extract/validate schema, profile via DuckDB, and upload RAW output."""
		path_str = str(payload.source_path).strip()
		if not self.file_storage.exists(path_str):
			raise FileNotFoundError(f"Tệp nguồn không tồn tại trên hệ thống: '{payload.source_path}'")

		src_path = Path(path_str)
		ext = src_path.suffix.lower()
		src_name = src_path.name
		if ext not in ALLOWED_RAW_EXTENSIONS:
			raise ValueError(
				f"Định dạng tệp '{ext}' không được hỗ trợ. Vui lòng chọn tệp .csv, .parquet hoặc .json."
			)

		if (
			getattr(type(self.file_storage), "get_file_size", None)
			is not getattr(IFileStorage, "get_file_size", None)
			and hasattr(self.file_storage, "get_file_size")
		):
			file_size = self.file_storage.get_file_size(path_str)
			if file_size == 0:
				raise ValueError("Tệp dữ liệu rỗng (0 bytes). Vui lòng kiểm tra lại nội dung tệp.")
			if file_size > payload.max_file_size:
				raise ValueError(
					f"Kích thước tệp ({file_size} bytes) vượt quá dung lượng tối đa cho phép ({payload.max_file_size} bytes)."
				)

		storage_dest = payload.storage_dest
		validation_status = ValidationStatus.PASSED
		schema_validation_dict: Optional[Dict[str, Any]] = None
		columns: List[str] = []
		col_types: Dict[str, str] = {}
		row_count = 0
		checksum = ""
		profile_summary = None
		extracted_raw_schema: Optional[Dict[str, Any]] = None
		locked_schema_applied = False
		extra_columns_stripped = False

		try:
			with self.file_storage.open_local_path(path_str) as local_path:
				local_size = local_path.stat().st_size
				if local_size == 0:
					raise ValueError("Tệp dữ liệu rỗng (0 bytes). Vui lòng kiểm tra lại nội dung tệp.")
				if local_size > payload.max_file_size:
					raise ValueError(
						f"Kích thước tệp ({local_size} bytes) vượt quá dung lượng tối đa cho phép ({payload.max_file_size} bytes)."
					)

				expected_cols_to_strip: Optional[List[str]] = None
				conn = create_utc_bounded_duckdb_connection()
				try:
					columns, col_types = register_file_view(
						conn,
						local_path,
						view_name="raw_src",
						source_hint=path_str,
					)
					row_count = int(conn.execute('SELECT COUNT(*) FROM "raw_src"').fetchone()[0])
					if row_count == 0 or len(columns) == 0:
						raise ValueError(f"Tập dữ liệu '{src_name}' không chứa bản ghi hoặc cột nào.")

					if payload.expected_raw_schema is not None:
						val_res = self.schema_validator.validate_duckdb_view(
							conn,
							view_name="raw_src",
							raw_schema=payload.expected_raw_schema,
							allow_missing_target=payload.allow_missing_target,
						)
						if not val_res.is_valid:
							raise ValueError(" ".join(val_res.errors))

						if val_res.extra_columns:
							expected_cols_to_strip = [
								c
								for c in (payload.expected_raw_schema.get("columns", {}) or {}).keys()
								if c in col_types
							]

						if val_res.warnings:
							validation_status = ValidationStatus.WARNING
						schema_validation_dict = val_res.model_dump()
					else:
						# Extract schema even when locking is deferred/raced so Phase 3 can compare cleanly
						extracted = self.schema_validator.extract_raw_schema_from_duckdb(
							conn,
							view_name="raw_src",
							source_dataset_id=payload.dataset_id,
						)
						extracted_raw_schema = extracted.to_dict()
						if payload.should_lock_schema:
							locked_schema_applied = True
							schema_validation_dict = {
								"action": "SCHEMA_LOCKED",
								"is_valid": True,
								"warnings": [],
							}

					if expected_cols_to_strip is None:
						checksum = sha256_file(local_path)
						profile_summary = self.profiling_service.analyze_duckdb(conn, view_name="raw_src")
				finally:
					conn.close()

				if expected_cols_to_strip is not None:
					extra_columns_stripped = True
					with tempfile.TemporaryDirectory() as tmp_dir:
						filtered_path = Path(tmp_dir) / f"filtered{ext}"
						filter_conn = create_utc_bounded_duckdb_connection()
						try:
							register_file_view(
								filter_conn,
								local_path,
								view_name="raw_src",
								source_hint=path_str,
							)
							proj_sql = ", ".join(quote_ident(c) for c in expected_cols_to_strip)
							copy_query_to_file(
								filter_conn,
								f'SELECT {proj_sql} FROM "raw_src"',
								filtered_path,
								ext,
							)
						finally:
							filter_conn.close()

						if (
							getattr(type(self.file_storage), "upload_file", None)
							is not getattr(IFileStorage, "upload_file", None)
							and hasattr(self.file_storage, "upload_file")
						):
							self.file_storage.upload_file(filtered_path, storage_dest)
						elif (
							getattr(type(self.file_storage), "save_file", None)
							is not getattr(IFileStorage, "save_file", None)
							and hasattr(self.file_storage, "save_file")
						):
							self.file_storage.save_file(filtered_path, storage_dest)
						else:
							self.file_storage.save_bytes(storage_dest, filtered_path.read_bytes())
						checksum = sha256_file(filtered_path)

						profile_conn = create_utc_bounded_duckdb_connection()
						try:
							columns, col_types = register_file_view(
								profile_conn,
								filtered_path,
								view_name="raw_filtered",
								source_hint=storage_dest,
							)
							row_count = int(profile_conn.execute('SELECT COUNT(*) FROM "raw_filtered"').fetchone()[0])
							profile_summary = self.profiling_service.analyze_duckdb(
								profile_conn,
								view_name="raw_filtered",
							)
						finally:
							profile_conn.close()
				else:
					if (
						getattr(type(self.file_storage), "save_file", None)
						is not getattr(IFileStorage, "save_file", None)
						and hasattr(self.file_storage, "save_file")
					):
						self.file_storage.save_file(path_str, storage_dest)
					else:
						self.file_storage.save_bytes(storage_dest, local_path.read_bytes())
		except Exception:
			self._cleanup_written_output(storage_dest)
			raise

		assert profile_summary is not None

		output_paths = {"raw": storage_dest}
		validate_stage_outputs(PipelineStage.RAW, output_paths)

		schema_snapshot = {col: duckdb_type_to_physical_dtype(col_types[col]) for col in columns}
		val_report: Dict[str, Any] = {
			"profiling": profile_summary.to_dict(),
		}
		if schema_validation_dict is not None:
			val_report["schema_validation"] = schema_validation_dict

		status_str = validation_status.value if hasattr(validation_status, "value") else str(validation_status)
		return DataIngestionResult(
			dataset_id=payload.dataset_id,
			artifact_id=payload.artifact_id,
			storage_dest=storage_dest,
			output_paths=output_paths,
			checksum_sha256=checksum,
			schema_snapshot=schema_snapshot,
			row_count=row_count,
			column_count=len(columns),
			validation_status=status_str,
			validation_report=val_report,
			extracted_raw_schema=extracted_raw_schema,
			locked_schema_applied=locked_schema_applied,
			extra_columns_stripped=extra_columns_stripped,
		)


class SchemaMappingExecutor:
	"""Phase 2 pure compute executor for RAW -> MAPPED DuckDB transform & validation (0 DB)."""

	def __init__(
		self,
		file_storage: IFileStorage,
		validation_service: Optional[DataQualityValidationService] = None,
	) -> None:
		self.file_storage = file_storage
		self.validation_service = validation_service or DataQualityValidationService()

	def execute(self, payload: SchemaMappingPayload) -> SchemaMappingResult:
		"""Transform RAW dataset to canonical MAPPED Parquet, run quality checks, and upload."""
		mapping_config = payload.mapping_config

		mandatory_fields = {
			"event_id": mapping_config.event_id_column,
			"timestamp": mapping_config.time_column,
			"amount": mapping_config.amount_column,
			"user_id": mapping_config.user_id_column,
			"label": mapping_config.target_column,
		}
		missing_fields = [k for k, v in mandatory_fields.items() if not v or not str(v).strip()]
		if missing_fields:
			raise ValueError(
				f"Chưa ánh xạ đầy đủ 5 trường dữ liệu bắt buộc ({', '.join(missing_fields)}). "
				"Vui lòng hoàn tất trước khi lưu."
			)

		core_cols = [
			mapping_config.event_id_column,
			mapping_config.time_column,
			mapping_config.amount_column,
			mapping_config.user_id_column,
			mapping_config.target_column,
		]
		if len(set(core_cols)) < len(core_cols):
			raise ValueError("Mỗi trường chuẩn chỉ được ánh xạ tối đa với 1 cột nguồn duy nhất.")

		active_metadata = deserialize_metadata_snapshot(payload.active_metadata_snapshot)
		domain_meta_by_key: Dict[str, SystemColumnMetadata] = {
			m.column_key: m
			for m in active_metadata
			if (m.category.value if hasattr(m.category, "value") else str(m.category)) == ColumnCategory.DOMAIN.value
		}
		mapped_optional_targets = {
			str(target_col).strip()
			for target_col in mapping_config.optional_columns.values()
			if target_col and str(target_col).strip()
		}
		missing_required_domain = [
			key
			for key, meta in domain_meta_by_key.items()
			if meta.is_required and key not in mapped_optional_targets
		]
		if missing_required_domain:
			raise ValueError(
				f"Chưa ánh xạ đầy đủ trường nghiệp vụ bắt buộc ({', '.join(missing_required_domain)}). "
				"Vui lòng hoàn tất trước khi lưu."
			)

		validated_label_mapping = validate_label_value_mapping(mapping_config.label_value_mapping)

		source_path = payload.source_path
		if not source_path or not self.file_storage.exists(source_path):
			raise FileNotFoundError(f"File not found in storage at '{source_path}'.")

		storage_path = payload.output_storage_path
		checksum = ""
		schema_snapshot: Dict[str, str] = {}
		retained_columns: List[str] = []
		quality_report: Optional[DataQualityReport] = None

		with self.file_storage.open_local_path(source_path) as local_path:
			conn = create_utc_bounded_duckdb_connection(preserve_insertion_order=False)
			try:
				_, raw_types = register_file_view(
					conn,
					local_path,
					view_name="raw_src",
					source_hint=source_path,
				)

				for std_name, raw_name in mandatory_fields.items():
					if raw_name not in raw_types:
						raise ValueError(
							f"Cột nguồn '{raw_name}' ánh xạ cho '{std_name}' không tồn tại trong tập dữ liệu thô."
						)

				for raw_col in mapping_config.optional_columns.keys():
					if raw_col not in raw_types:
						raise ValueError(
							f"Cột nguồn tùy chọn '{raw_col}' không tồn tại trong tập dữ liệu thô."
						)

				select_exprs: Dict[str, str] = {}
				ratio_checks: List[Tuple[str, str, str, str]] = []

				ev_ident = quote_ident(mapping_config.event_id_column)
				select_exprs[SystemColumn.EVENT_ID.value] = f"CAST({ev_ident} AS VARCHAR)"

				ts_src = mapping_config.time_column
				ts_ident = quote_ident(ts_src)
				ts_parsed_sql = timestamp_parse_sql(ts_ident, raw_types[ts_src], mapping_config.time_format)
				select_exprs[SystemColumn.TIMESTAMP.value] = f"strftime({ts_parsed_sql}, '%Y-%m-%d %H:%M:%S')"
				ratio_checks.append(
					("TIMESTAMP", SystemColumn.TIMESTAMP.value, not_blank_sql(ts_ident, raw_types[ts_src]), ts_parsed_sql)
				)

				amt_src = mapping_config.amount_column
				amt_ident = quote_ident(amt_src)
				amt_parsed_sql = numeric_parse_sql(amt_ident)
				select_exprs[SystemColumn.AMOUNT.value] = amt_parsed_sql
				ratio_checks.append(
					("AMOUNT", SystemColumn.AMOUNT.value, not_blank_sql(amt_ident, raw_types[amt_src]), amt_parsed_sql)
				)

				uid_ident = quote_ident(mapping_config.user_id_column)
				select_exprs[SystemColumn.USER_ID.value] = f"CAST({uid_ident} AS VARCHAR)"

				lbl_src = mapping_config.target_column
				lbl_ident = quote_ident(lbl_src)
				lbl_type = raw_types[lbl_src]
				lbl_parsed_sql = build_label_parse_sql(lbl_ident, lbl_type, validated_label_mapping)
				select_exprs[SystemColumn.LABEL.value] = lbl_parsed_sql
				ratio_checks.append(
					("LABEL", SystemColumn.LABEL.value, not_blank_sql(lbl_ident, lbl_type), lbl_parsed_sql)
				)

				for raw_col, target_col in mapping_config.optional_columns.items():
					target_key = str(target_col).strip()
					col_ident = quote_ident(raw_col)
					col_type = raw_types[raw_col]
					domain_meta = domain_meta_by_key.get(target_key)
					if domain_meta is not None:
						ltype_val = (
							domain_meta.logical_type.value
							if hasattr(domain_meta.logical_type, "value")
							else str(domain_meta.logical_type).upper()
						)
						if ltype_val == LogicalDataType.NUMERIC.value:
							parsed_sql = numeric_parse_sql(col_ident)
							select_exprs[target_key] = parsed_sql
							ratio_checks.append(
								("DOMAIN_NUMERIC", target_key, not_blank_sql(col_ident, col_type), parsed_sql)
							)
						elif ltype_val == LogicalDataType.DATETIME.value:
							parsed_sql = timestamp_parse_sql(col_ident, col_type, mapping_config.time_format)
							select_exprs[target_key] = f"strftime({parsed_sql}, '%Y-%m-%d %H:%M:%S')"
							ratio_checks.append(
								("DOMAIN_DATETIME", target_key, not_blank_sql(col_ident, col_type), parsed_sql)
							)
						elif ltype_val == LogicalDataType.BOOLEAN.value:
							parsed_sql = boolean_parse_sql(col_ident)
							select_exprs[target_key] = parsed_sql
							ratio_checks.append(
								("DOMAIN_BOOLEAN", target_key, not_blank_sql(col_ident, col_type), parsed_sql)
							)
						else:
							select_exprs[target_key] = (
								f"CASE WHEN {col_ident} IS NULL THEN NULL ELSE CAST({col_ident} AS VARCHAR) END"
							)
					else:
						select_exprs[target_key] = col_ident

				if ratio_checks:
					agg_exprs: List[str] = []
					for _, _, nb_sql, p_sql in ratio_checks:
						agg_exprs.append(f"SUM(CASE WHEN {nb_sql} THEN 1 ELSE 0 END)")
						agg_exprs.append(
							f"SUM(CASE WHEN ({nb_sql}) AND ({p_sql}) IS NULL THEN 1 ELSE 0 END)"
						)
					try:
						agg_row = conn.execute(f'SELECT {", ".join(agg_exprs)} FROM "raw_src"').fetchone()
					except Exception as e:
						raise ValueError(
							f"Cột nguồn thời gian không tương thích với định dạng thời gian được chọn: {e}"
						) from e

					max_invalid = mapping_config.max_invalid_ratio_allowed
					for idx, (kind, target_key, nb_sql, p_sql) in enumerate(ratio_checks):
						non_blank_cnt = int(agg_row[idx * 2] or 0) if agg_row else 0
						invalid_cnt = int(agg_row[idx * 2 + 1] or 0) if agg_row else 0
						if kind == "LABEL":
							if invalid_cnt > 0:
								sample_rows = conn.execute(
									f'SELECT DISTINCT trim(CAST({lbl_ident} AS VARCHAR)) FROM "raw_src" '
									f"WHERE ({nb_sql}) AND ({p_sql}) IS NULL "
									f"ORDER BY 1 LIMIT 5"
								).fetchall()
								samples = [str(r[0]) for r in sample_rows if r and r[0] is not None]
								sample_text = ", ".join(repr(s) for s in samples)
								if validated_label_mapping is None:
									raise ValueError(
										f"Cột nhãn '{lbl_src}' chứa {invalid_cnt} giá trị không phải nhị phân chuẩn (0/1). "
										f"Mẫu giá trị chưa được ánh xạ: [{sample_text}]. "
										"Vui lòng cung cấp label_value_mapping tường minh."
									)
								raise ValueError(
									f"Cột nhãn '{lbl_src}' chứa {invalid_cnt} giá trị chưa nằm trong label_value_mapping. "
									f"Mẫu giá trị chưa được ánh xạ: [{sample_text}]."
								)
							continue
						if non_blank_cnt > 0:
							invalid_ratio = invalid_cnt / non_blank_cnt
							if invalid_ratio > max_invalid:
								if kind in ("TIMESTAMP", "DOMAIN_DATETIME"):
									raise ValueError(
										f"Cột nguồn thời gian không tương thích: tỷ lệ không thể chuyển đổi ({invalid_ratio * 100:.1f}%) "
										f"vượt ngưỡng cho phép ({max_invalid * 100:.1f}%)."
									)
								if kind == "AMOUNT":
									raise ValueError(
										f"Cột nguồn số tiền không tương thích với kiểu số: {invalid_ratio * 100:.1f}% giá trị không phải số "
										f"(vượt ngưỡng {max_invalid * 100:.1f}%)."
									)
								if kind == "DOMAIN_NUMERIC":
									raise ValueError(
										f"Cột nghiệp vụ '{target_key}' không tương thích kiểu NUMERIC: "
										f"{invalid_ratio * 100:.1f}% giá trị không hợp lệ (vượt ngưỡng {max_invalid * 100:.1f}%)."
									)
								if kind == "DOMAIN_BOOLEAN":
									raise ValueError(
										f"Cột nghiệp vụ '{target_key}' không tương thích kiểu BOOLEAN: "
										f"{invalid_ratio * 100:.1f}% giá trị không hợp lệ (vượt ngưỡng {max_invalid * 100:.1f}%)."
									)

				retained_columns = list(select_exprs.keys())
				select_sql = "SELECT " + ", ".join(
					f"{expr} AS {quote_ident(out_col)}" for out_col, expr in select_exprs.items()
				) + ' FROM "raw_src"'

				output_paths = {"mapped": storage_path}
				validate_stage_outputs(PipelineStage.MAPPED, output_paths)

				with tempfile.TemporaryDirectory() as tmp_dir:
					tmp_mapped = Path(tmp_dir) / "mapped.parquet"
					copy_query_to_file(conn, select_sql, tmp_mapped, ".parquet")
					checksum = sha256_file(tmp_mapped)

					out_cols, out_types = register_file_view(
						conn,
						tmp_mapped,
						view_name="mapped_out",
						source_hint=storage_path,
					)
					try:
						quality_report = self.validation_service.validate_duckdb(conn, view_name="mapped_out")
						schema_snapshot = {
							col: duckdb_type_to_physical_dtype(out_types[col]) for col in out_cols
						}
					finally:
						conn.execute('DROP VIEW IF EXISTS "mapped_out"')
					self.file_storage.upload_file(tmp_mapped, storage_path)
			except Exception as exc:
				if type(exc).__name__ == "OutOfMemoryException" or "OutOfMemoryException" in str(exc):
					raise MemoryError(
						"DuckDB hết bộ nhớ (OOM) khi ánh xạ schema trên tập dữ liệu nhiều cột. "
						"Hãy tăng USFDS_DUCKDB_MEMORY_LIMIT (mặc định 2GB) hoặc giảm số cột tùy chọn giữ lại."
					) from exc
				raise
			finally:
				conn.close()

		assert quality_report is not None

		report_dict = quality_report.to_dict()
		report_dict["column_mapping"] = mapping_config.get_full_column_mapping()
		if mapping_config.column_semantic_types:
			report_dict["column_semantic_types"] = dict(mapping_config.column_semantic_types)
		if validated_label_mapping is not None:
			report_dict["label_value_mapping"] = validated_label_mapping
		report_dict["retained_columns"] = retained_columns
		report_dict["non_ml_columns"] = sorted(build_non_ml_columns(active_metadata))
		if payload.active_metadata_snapshot:
			report_dict["metadata_snapshot"] = list(payload.active_metadata_snapshot)
		elif active_metadata:
			report_dict["metadata_snapshot"] = serialize_metadata_snapshot(active_metadata)
		if mapping_config.time_format:
			report_dict["time_format"] = str(mapping_config.time_format)

		val_status_str = (
			quality_report.validation_status.value
			if hasattr(quality_report.validation_status, "value")
			else str(quality_report.validation_status)
		)
		return SchemaMappingResult(
			dataset_id=payload.dataset_id,
			parent_artifact_id=payload.parent_artifact_id,
			artifact_id=payload.artifact_id,
			storage_path=storage_path,
			output_paths=output_paths,
			checksum_sha256=checksum,
			schema_snapshot=schema_snapshot,
			row_count=quality_report.total_rows,
			column_count=quality_report.total_columns,
			validation_status=val_status_str,
			validation_report=report_dict,
			created_by=payload.user_name,
		)


__all__ = [
	"ALLOWED_RAW_EXTENSIONS",
	"DataIngestionExecutor",
	"SchemaMappingExecutor",
	"boolean_parse_sql",
	"deserialize_metadata_snapshot",
	"not_blank_sql",
	"numeric_parse_sql",
	"serialize_metadata_snapshot",
	"timestamp_parse_sql",
]
