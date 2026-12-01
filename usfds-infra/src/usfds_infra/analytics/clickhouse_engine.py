"""ClickHouse OLAP Analytic Engine Adapter (push/materialized sync, zero pandas, lazy clickhouse-connect, ISS-067)."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib
import importlib.util
import re
from typing import Any, Callable, Iterator, Optional, Sequence
from uuid import UUID, uuid4

from usfds_core.domain.entities.case import Case
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.services.insight_report.olap_ports import (
	AnalyticEngineUnavailableError,
	IAnalyticEngineProvider,
	IAnalyticQuerySession,
	ISqlDialect,
	build_case_row_records,
	render_named_params,
)
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.analytics.fact_normalizer import (
	CLICKHOUSE_FACT_COLUMNS,
	DEFAULT_SYNC_BATCH_SIZE,
	iter_normalized_fact_batches,
)

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_UNSET: Any = object()

_V_CASES_COLUMNS: tuple[str, ...] = (
	"event_id",
	"c_user_id",
	"c_tx_timestamp",
	"c_hour",
	"c_amount",
	"c_model_score",
	"c_final_action",
	"c_rule_codes",
	"case_id",
	"case_status",
	"case_priority",
	"resolution_reason",
	"verified_label",
	"fb_job_id",
	"fb_job_name",
	"fb_job_created_at",
	"fb_model_version_id",
	"fb_amount",
	"fb_model_score",
	"fb_rule_action",
	"fb_has_rule_hit",
	"fb_has_ai_hit",
	"c_device_id",
	"c_ip_address",
	"c_card_id",
	"c_merchant_id",
	"c_merchant_category",
)


def _validate_identifier(name: str, field_name: str) -> str:
	cleaned = (name or "").strip()
	if not _SAFE_IDENT_RE.match(cleaned):
		raise ValueError(f"Invalid ClickHouse identifier for {field_name}: '{name}'.")
	return cleaned


def _ch_param_type(value: Any) -> str:
	if isinstance(value, bool):
		return "UInt8"
	if isinstance(value, int):
		return "Int64"
	if isinstance(value, float):
		return "Float64"
	if isinstance(value, datetime):
		return "DateTime64(3, 'UTC')"
	return "String"


def _format_ch_datetime(dt: datetime) -> str:
	utc = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
	return utc.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


@dataclass(frozen=True)
class ClickHouseConfig:
	"""Deployment-level ClickHouse connection configuration (from USFDS_CLICKHOUSE_* env vars)."""

	host: str = ""
	port: int = 8123
	username: str = "default"
	password: str = ""
	database: str = "usfds"
	secure: bool = False
	batch_size: int = DEFAULT_SYNC_BATCH_SIZE
	connect_timeout: int = 5
	send_receive_timeout: int = 60


class ClickHouseSqlDialect(ISqlDialect):
	"""SQL dialect implementation for ClickHouse."""

	def format_date_day(self, col: str) -> str:
		return f"formatDateTime({col}, '%Y-%m-%d')"

	def format_date_grain(self, col: str, grain: str) -> str:
		if grain == "day":
			return f"formatDateTime(toStartOfDay({col}), '%Y-%m-%d')"
		if grain == "week":
			return f"formatDateTime(toStartOfWeek({col}, 1), '%Y-%m-%d')"
		if grain == "month":
			return f"formatDateTime(toStartOfMonth({col}), '%Y-%m-%d')"
		raise ValueError(f"Unsupported time grain: {grain}")

	def cast_float(self, expr: str) -> str:
		return f"CAST({expr} AS Float64)"

	def cast_str(self, expr: str) -> str:
		return f"toString({expr})"

	def cast_int(self, expr: str) -> str:
		return f"CAST({expr} AS Int64)"

	def safe_cast_timestamp(self, expr: str) -> str:
		return f"parseDateTime64BestEffortOrNull(toString({expr}), 3, 'UTC')"

	def array_length(self, col: str) -> str:
		return f"length({col})"

	def array_first(self, col: str) -> str:
		return f"arrayElement({col}, 1)"

	def unnest_rule_codes_subquery(
		self,
		table: str,
		cols: Sequence[str],
		where: Optional[str] = None,
	) -> str:
		col_list = ", ".join(cols)
		where_sql = f" WHERE {where}" if where else ""
		return f"(SELECT code, {col_list} FROM {table} ARRAY JOIN rule_codes AS code{where_sql})"

	def bool_any_expr(self, col: str) -> str:
		return f"MAX(CASE WHEN {col} != 0 THEN 1 ELSE 0 END)"


class ClickHouseAnalyticQuerySession(IAnalyticQuerySession):
	"""ClickHouse HTTP session-scoped query runner (dedicated session_id with TEMPORARY TABLEs)."""

	def __init__(self, client: Any, has_dataset_labels: bool):
		self._client = client
		self._dialect = ClickHouseSqlDialect()
		self._has_dataset_labels = has_dataset_labels

	@property
	def dialect(self) -> ISqlDialect:
		return self._dialect

	@property
	def has_dataset_labels(self) -> bool:
		return self._has_dataset_labels

	def _query(self, sql: str, params: Optional[dict[str, Any]] = None) -> list[tuple[Any, ...]]:
		if params:
			rendered = render_named_params(
				sql,
				params,
				lambda name, val: f"{{{name}:{_ch_param_type(val)}}}",
			)
			res = self._client.query(rendered, parameters=params)
		else:
			res = self._client.query(sql)
		return [tuple(row) for row in (getattr(res, "result_rows", None) or [])]

	def fetch_one(self, sql: str, params: Optional[dict[str, Any]] = None) -> Optional[tuple[Any, ...]]:
		rows = self._query(sql, params)
		return rows[0] if rows else None

	def fetch_all(self, sql: str, params: Optional[dict[str, Any]] = None) -> list[tuple[Any, ...]]:
		return self._query(sql, params)

	def close(self) -> None:
		if hasattr(self._client, "close"):
			self._client.close()


class ClickHouseAnalyticEngine(IAnalyticEngineProvider):
	"""External OLAP engine adapter backed by ClickHouse ReplacingMergeTree (0 pandas, lazy driver import)."""

	def __init__(
		self,
		config: Optional[ClickHouseConfig] = None,
		client_factory: Optional[Callable[[Optional[str]], Any]] = None,
	):
		self.config = config or ClickHouseConfig()
		self._client_factory = client_factory

	@property
	def engine_id(self) -> str:
		return "clickhouse"

	@property
	def display_name(self) -> str:
		return "ClickHouse"

	@property
	def requires_sync(self) -> bool:
		return True

	def _database_name(self) -> str:
		return _validate_identifier(self.config.database or "usfds", "database")

	def _fact_table_fqn(self) -> str:
		return f"{self._database_name()}.fact_transactions"

	def is_available(self) -> tuple[bool, Optional[str]]:
		if not (self.config.host or "").strip():
			return False, "USFDS_CLICKHOUSE_HOST chưa được cấu hình."
		if self._client_factory is None and importlib.util.find_spec("clickhouse_connect") is None:
			return False, "Chưa cài đặt driver 'clickhouse-connect'."
		return True, None

	def _create_client(self, session_id: Optional[str] = None, *, database: Any = _UNSET) -> Any:
		ok, reason = self.is_available()
		if not ok:
			raise AnalyticEngineUnavailableError(reason or "ClickHouse engine is unavailable.")
		if self._client_factory is not None:
			return self._client_factory(session_id)
		clickhouse_connect = importlib.import_module("clickhouse_connect")
		kwargs: dict[str, Any] = {
			"host": self.config.host,
			"port": int(self.config.port),
			"username": self.config.username,
			"password": self.config.password,
			"secure": bool(self.config.secure),
			"connect_timeout": int(self.config.connect_timeout),
			"send_receive_timeout": int(self.config.send_receive_timeout),
		}
		if database is _UNSET:
			kwargs["database"] = self._database_name()
		elif database is not None:
			kwargs["database"] = database
		if session_id:
			kwargs["session_id"] = session_id
		try:
			return clickhouse_connect.get_client(**kwargs)
		except Exception as exc:
			raise AnalyticEngineUnavailableError("Không thể kết nối ClickHouse.") from exc

	def health_check(self) -> tuple[bool, Optional[str]]:
		ok, reason = self.is_available()
		if not ok:
			return False, reason
		client = None
		try:
			client = self._create_client()
			client.query("SELECT 1")
			return True, None
		except Exception:
			return False, "Không thể kết nối ClickHouse."
		finally:
			if client is not None and hasattr(client, "close"):
				client.close()

	def ensure_schema(self) -> None:
		db = self._database_name()
		table = self._fact_table_fqn()
		# Connect without binding to `{db}` yet so fresh ClickHouse instances don't fail with UNKNOWN_DATABASE (Code 81).
		client = self._create_client(database=None)
		try:
			client.command(f"CREATE DATABASE IF NOT EXISTS {db}")
			client.command(f"""
				CREATE TABLE IF NOT EXISTS {table} (
					project_id String,
					job_id String,
					job_name String,
					job_created_at String,
					scanned_at DateTime64(3, 'UTC'),
					model_version_id String,
					score_threshold Float64,
					event_id String,
					user_id String,
					tx_timestamp Nullable(DateTime64(3, 'UTC')),
					hour_utc Int32,
					amount Float64,
					model_score Float64,
					rule_action String,
					final_action String,
					is_flagged UInt8,
					has_rule_hit UInt8,
					has_ai_hit UInt8,
					rule_codes Array(String),
					dataset_label Int8,
					has_label_col UInt8,
					device_id Nullable(String),
					ip_address Nullable(String),
					card_id Nullable(String),
					merchant_id Nullable(String),
					merchant_category Nullable(String)
				)
				ENGINE = ReplacingMergeTree(scanned_at)
				PARTITION BY (project_id, toYYYYMM(coalesce(tx_timestamp, toDateTime64(0, 3, 'UTC'))))
				ORDER BY (project_id, event_id, job_id)
			""")
		finally:
			if hasattr(client, "close"):
				client.close()

	def sync_job_facts(self, job: DetectionJob, file_storage: IFileStorage) -> int:
		table = self._fact_table_fqn()
		project_id_str = str(job.project_id)
		batch_size = max(1, int(self.config.batch_size or DEFAULT_SYNC_BATCH_SIZE))
		client = self._create_client()
		total_rows = 0
		try:
			for batch in iter_normalized_fact_batches(job, file_storage, batch_size=batch_size):
				if not batch:
					continue
				ch_rows = [
					(
						project_id_str,
						row[0],
						row[1],
						row[2],
						row[3],
						row[4],
						row[5],
						row[6],
						row[7],
						row[8],
						row[9],
						row[10],
						row[11],
						row[12],
						row[13],
						row[14],
						row[15],
						row[16],
						row[17],
						row[18],
						1 if row[19] else 0,
						row[20],
						row[21],
						row[22],
						row[23],
						row[24],
					)
					for row in batch
				]
				client.insert(table, ch_rows, column_names=list(CLICKHOUSE_FACT_COLUMNS))
				total_rows += len(ch_rows)
			return total_rows
		finally:
			if hasattr(client, "close"):
				client.close()

	def purge_project(self, project_id: UUID) -> None:
		table = self._fact_table_fqn()
		client = self._create_client()
		try:
			client.command(
				f"ALTER TABLE {table} DELETE WHERE project_id = {{project_id:String}} SETTINGS mutations_sync = 1",
				parameters={"project_id": str(project_id)},
			)
		finally:
			if hasattr(client, "close"):
				client.close()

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
		session_id = f"usfds_{uuid4().hex}"
		client = self._create_client(session_id=session_id)
		table = self._fact_table_fqn()
		try:
			# 1. Create temporary table v_cases scoped to this ClickHouse session
			client.command("""
				CREATE TEMPORARY TABLE v_cases (
					event_id String,
					c_user_id String,
					c_tx_timestamp Nullable(DateTime64(3, 'UTC')),
					c_hour Int32,
					c_amount Float64,
					c_model_score Nullable(Float64),
					c_final_action String,
					c_rule_codes Array(String),
					case_id String,
					case_status String,
					case_priority String,
					resolution_reason String,
					verified_label Nullable(Int8),
					fb_job_id String,
					fb_job_name String,
					fb_job_created_at String,
					fb_model_version_id String,
					fb_amount Float64,
					fb_model_score Float64,
					fb_rule_action String,
					fb_has_rule_hit UInt8,
					fb_has_ai_hit UInt8,
					c_device_id Nullable(String),
					c_ip_address Nullable(String),
					c_card_id Nullable(String),
					c_merchant_id Nullable(String),
					c_merchant_category Nullable(String)
				) ENGINE = Memory
			""")
			case_records = build_case_row_records(cases)
			if case_records:
				client.insert(
					"v_cases",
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
					column_names=list(_V_CASES_COLUMNS),
				)

			# 2. Build parameterized project_id + job_id + date filters
			where_clauses = ["project_id = {project_id:String}"]
			params: dict[str, Any] = {"project_id": str(project_id)}

			job_ids = [str(j.job_id) for j in jobs]
			if job_ids:
				job_placeholders = []
				for idx, jid in enumerate(job_ids):
					pname = f"job_id_{idx}"
					job_placeholders.append(f"{{{pname}:String}}")
					params[pname] = jid
				where_clauses.append(f"job_id IN ({', '.join(job_placeholders)})")
			else:
				where_clauses.append("1 = 0")

			if date_from is not None:
				where_clauses.append("tx_timestamp >= parseDateTime64BestEffort({date_from:String}, 3, 'UTC')")
				params["date_from"] = _format_ch_datetime(date_from)
			if date_to is not None:
				where_clauses.append("tx_timestamp <= parseDateTime64BestEffort({date_to:String}, 3, 'UTC')")
				params["date_to"] = _format_ch_datetime(date_to)

			where_sql = " AND ".join(where_clauses)

			# 3. Check whether any fact row in scope has dataset labels
			lbl_res = client.query(
				f"SELECT MAX(CASE WHEN has_label_col != 0 THEN 1 ELSE 0 END) FROM {table} WHERE {where_sql}",
				parameters=params,
			)
			lbl_rows = getattr(lbl_res, "result_rows", None) or []
			has_dataset_labels = bool(lbl_rows and lbl_rows[0] and lbl_rows[0][0])

			# 4. Materialize session-scoped `v_facts` first (ClickHouse WITH CTEs only scope to the first UNION ALL branch)
			client.command(
				f"""
				CREATE TEMPORARY TABLE v_facts ENGINE = Memory AS
				SELECT
					job_id, job_name, job_created_at, scanned_at, model_version_id, score_threshold,
					event_id, user_id, tx_timestamp, hour_utc, amount, model_score,
					rule_action, final_action, is_flagged, has_rule_hit, has_ai_hit,
					rule_codes, dataset_label, has_label_col,
					device_id, ip_address, card_id, merchant_id, merchant_category
				FROM (
					SELECT
						job_id, job_name, job_created_at, scanned_at, model_version_id, score_threshold,
						event_id, user_id, tx_timestamp, hour_utc, amount, model_score,
						rule_action, final_action, is_flagged, has_rule_hit, has_ai_hit,
						rule_codes, dataset_label, has_label_col,
						device_id, ip_address, card_id, merchant_id, merchant_category,
						ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY scanned_at DESC, job_id DESC) AS _dedup_rn
					FROM {table}
					WHERE {where_sql}
				) AS deduped
				WHERE _dedup_rn = 1
				""",
				parameters=params,
			)

			# 5. Materialize `v_transactions` joining `v_facts` with real-time `v_cases` (safe for join_use_nulls = 0 or 1)
			fallback_int = 1 if str(label_source).upper() != "VERIFIED_ONLY" else 0
			client.command(
				f"""
				CREATE TEMPORARY TABLE v_transactions ENGINE = Memory AS
				SELECT
					f.job_id AS job_id,
					f.job_name AS job_name,
					f.job_created_at AS job_created_at,
					f.model_version_id AS model_version_id,
					f.score_threshold AS score_threshold,
					f.event_id AS event_id,
					if(coalesce(c.event_id, '') != '', coalesce(c.c_user_id, f.user_id), f.user_id) AS user_id,
					coalesce(c.c_tx_timestamp, f.tx_timestamp) AS tx_timestamp,
					if(coalesce(c.event_id, '') != '', coalesce(c.c_hour, f.hour_utc), f.hour_utc) AS hour_utc,
					if(coalesce(c.event_id, '') != '', coalesce(c.c_amount, f.amount), f.amount) AS amount,
					coalesce(c.c_model_score, f.model_score) AS model_score,
					f.rule_action AS rule_action,
					if(coalesce(c.event_id, '') != '', coalesce(c.c_final_action, f.final_action), f.final_action) AS final_action,
					if(coalesce(c.event_id, '') != '', toUInt8(1), f.is_flagged) AS is_flagged,
					if(length(coalesce(c.c_rule_codes, emptyArrayString())) > 0, toUInt8(1), f.has_rule_hit) AS has_rule_hit,
					f.has_ai_hit AS has_ai_hit,
					arraySort(arrayDistinct(arrayConcat(f.rule_codes, coalesce(c.c_rule_codes, emptyArrayString())))) AS rule_codes,
					if(coalesce(c.event_id, '') != '', toUInt8(1), toUInt8(0)) AS has_case,
					coalesce(c.case_id, '') AS case_id,
					coalesce(c.case_status, '') AS case_status,
					coalesce(c.case_priority, '') AS case_priority,
					coalesce(c.resolution_reason, '') AS resolution_reason,
					coalesce(c.verified_label, toInt8(-1)) AS verified_label,
					f.dataset_label AS dataset_label,
					CASE
						WHEN c.verified_label IS NOT NULL THEN toInt8(c.verified_label)
						WHEN {fallback_int} = 1 AND f.dataset_label != -1 THEN toInt8(f.dataset_label)
						ELSE toInt8(-1)
					END AS effective_label,
					CASE
						WHEN c.verified_label IS NOT NULL THEN 'VERIFIED_CASE'
						WHEN {fallback_int} = 1 AND f.dataset_label != -1 THEN 'DATASET_FALLBACK'
						ELSE 'UNVERIFIED'
					END AS label_origin,
					nullIf(trimBoth(coalesce(f.device_id, c.c_device_id, '')), '') AS device_id,
					nullIf(trimBoth(coalesce(f.ip_address, c.c_ip_address, '')), '') AS ip_address,
					nullIf(trimBoth(coalesce(f.card_id, c.c_card_id, '')), '') AS card_id,
					nullIf(trimBoth(coalesce(f.merchant_id, c.c_merchant_id, '')), '') AS merchant_id,
					nullIf(trimBoth(coalesce(f.merchant_category, c.c_merchant_category, '')), '') AS merchant_category
				FROM v_facts f
				LEFT JOIN v_cases c ON c.event_id = f.event_id
				UNION ALL
				SELECT
					c.fb_job_id, c.fb_job_name, c.fb_job_created_at, c.fb_model_version_id, toFloat64(0.5), c.event_id,
					c.c_user_id, c.c_tx_timestamp, c.c_hour, c.fb_amount, c.fb_model_score, c.fb_rule_action, c.c_final_action,
					toUInt8(1), c.fb_has_rule_hit, c.fb_has_ai_hit, c.c_rule_codes,
					toUInt8(1), c.case_id, c.case_status, c.case_priority, c.resolution_reason,
					coalesce(c.verified_label, toInt8(-1)), toInt8(-1), coalesce(c.verified_label, toInt8(-1)),
					if(c.verified_label IS NOT NULL, 'VERIFIED_CASE', 'UNVERIFIED'),
					nullIf(trimBoth(coalesce(c.c_device_id, '')), ''),
					nullIf(trimBoth(coalesce(c.c_ip_address, '')), ''),
					nullIf(trimBoth(coalesce(c.c_card_id, '')), ''),
					nullIf(trimBoth(coalesce(c.c_merchant_id, '')), ''),
					nullIf(trimBoth(coalesce(c.c_merchant_category, '')), '')
				FROM v_cases c
				WHERE c.event_id NOT IN (SELECT event_id FROM v_facts)
				"""
			)
			yield ClickHouseAnalyticQuerySession(client, has_dataset_labels)
		finally:
			if hasattr(client, "close"):
				client.close()
