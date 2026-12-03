"""Pluggable OLAP Analytic Engine ports, SQL dialect abstraction, and registry (P-02, P-04, ISS-067)."""

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import re
from typing import Any, Callable, Optional, Sequence
from uuid import UUID

from usfds_core.domain.entities.case import Case
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.storage.base_storage import IFileStorage

_NAMED_PARAM_RE = re.compile(r":([a-zA-Z_][a-zA-Z0-9_]*)")


class AnalyticEngineUnavailableError(RuntimeError):
	"""Raised when the configured OLAP analytic engine is not configured, missing driver, or unreachable (HTTP 503)."""


def _safe_float_value(val: Any, default: float = 0.0) -> float:
	if val is None:
		return default
	try:
		res = float(val)
		return default if not math.isfinite(res) else res
	except (ValueError, TypeError):
		return default


def _extract_case_hour_utc(raw_ts: Any) -> int:
	if raw_ts is None:
		return 0
	if isinstance(raw_ts, datetime):
		dt = raw_ts if raw_ts.tzinfo else raw_ts.replace(tzinfo=timezone.utc)
		return dt.astimezone(timezone.utc).hour
	if isinstance(raw_ts, str):
		text = raw_ts.strip()
		if not text:
			return 0
		try:
			dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
			dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
			return dt.astimezone(timezone.utc).hour
		except ValueError:
			pass
	num = _safe_float_value(raw_ts, -1.0)
	if num >= 0:
		return int((num // 3600) % 24)
	return 0


def render_named_params(
	sql: str,
	params: Optional[dict[str, Any]],
	formatter: Callable[[str, Any], str],
) -> str:
	"""Replace `:name` placeholders outside SQL single-quoted string literals using `formatter(name, value)`."""
	if not params:
		return sql
	out: list[str] = []
	i = 0
	n = len(sql)
	while i < n:
		ch = sql[i]
		if ch == "'":
			j = i + 1
			while j < n:
				if sql[j] == "'":
					if j + 1 < n and sql[j + 1] == "'":
						j += 2
						continue
					j += 1
					break
				j += 1
			out.append(sql[i:j])
			i = j
			continue
		if ch == ":":
			if i > 0 and sql[i - 1] == ":":
				out.append(ch)
				i += 1
				continue
			match = _NAMED_PARAM_RE.match(sql, i)
			if match and match.group(1) in params:
				name = match.group(1)
				out.append(formatter(name, params[name]))
				i = match.end()
				continue
		out.append(ch)
		i += 1
	return "".join(out)


@dataclass(frozen=True)
class CaseRowRecord:
	"""Precomputed OLTP Case row exposed to OLAP query sessions as temporary table `v_cases`."""

	event_id: str
	c_user_id: str
	c_tx_timestamp: Optional[datetime]
	c_hour: int
	c_amount: float
	c_model_score: Optional[float]
	c_final_action: str
	c_rule_codes: tuple[str, ...]
	case_id: str
	case_status: str
	case_priority: str
	resolution_reason: str
	verified_label: Optional[int]
	fb_job_id: str
	fb_job_name: str
	fb_job_created_at: str
	fb_model_version_id: str
	fb_amount: float
	fb_model_score: float
	fb_rule_action: str
	fb_has_rule_hit: int
	fb_has_ai_hit: int
	c_device_id: Optional[str]
	c_ip_address: Optional[str]
	c_card_id: Optional[str]
	c_merchant_id: Optional[str]
	c_merchant_category: Optional[str]


def build_case_row_records(cases: Sequence[Case]) -> list[CaseRowRecord]:
	"""Precompute unique per-event CaseRowRecords (last case wins per event_id) without pandas."""
	cases_by_event = {str(c.event_id): c for c in cases}
	records: list[CaseRowRecord] = []
	for ev_id, case in cases_by_event.items():
		codes = tuple(sorted(set(str(code) for code in case.triggered_rule_codes if code)))
		m_score = _safe_float_value(case.model_score, 0.0) if case.model_score is not None else 0.0
		has_rule_hit = 1 if codes else 0
		tx_ts_naive: Optional[datetime] = None
		if case.tx_timestamp is not None:
			dt = case.tx_timestamp if case.tx_timestamp.tzinfo else case.tx_timestamp.replace(tzinfo=timezone.utc)
			tx_ts_naive = dt.astimezone(timezone.utc).replace(tzinfo=None)
		attrs = case.attributes or {}
		records.append(CaseRowRecord(
			event_id=ev_id,
			c_user_id=str(case.user_id),
			c_tx_timestamp=tx_ts_naive,
			c_hour=_extract_case_hour_utc(case.tx_timestamp),
			c_amount=float(case.amount),
			c_model_score=float(case.model_score) if case.model_score is not None else None,
			c_final_action=case.final_action.value,
			c_rule_codes=codes,
			case_id=str(case.case_id),
			case_status=case.status.value,
			case_priority=case.priority.value,
			resolution_reason=case.resolution_reason or "",
			verified_label=case.verified_label,
			fb_job_id=str(case.detection_job_id) if case.detection_job_id else "case-intake",
			fb_job_name=f"Case Intake ({case.created_at.strftime('%Y-%m-%d')})",
			fb_job_created_at=case.created_at.isoformat(),
			fb_model_version_id=str(case.model_version_id) if case.model_version_id else "",
			fb_amount=max(0.0, _safe_float_value(case.amount, 0.0)),
			fb_model_score=m_score,
			fb_rule_action=case.final_action.value if has_rule_hit else "ALLOW",
			fb_has_rule_hit=has_rule_hit,
			fb_has_ai_hit=1 if (case.model_score is not None and m_score >= 0.5) else (1 if not has_rule_hit else 0),
			c_device_id=str(attrs.get("device_id") or "").strip() or None,
			c_ip_address=str(attrs.get("ip_address") or "").strip() or None,
			c_card_id=str(attrs.get("card_id") or "").strip() or None,
			c_merchant_id=str(attrs.get("merchant_id") or "").strip() or None,
			c_merchant_category=str(attrs.get("merchant_category") or "").strip() or None,
		))
	return records


@dataclass
class OlapEngineStatus:
	"""Safe engine & sync status DTO exposed by GET /api/v1/reports/engine-status (never includes credentials)."""

	engine_id: str
	display_name: str
	available: bool
	unavailable_reason: Optional[str] = None
	requires_sync: bool = False
	total_completed_jobs: int = 0
	synced_jobs: int = 0
	pending_jobs: int = 0
	syncing_jobs: int = 0
	failed_jobs: int = 0
	total_records_synced: int = 0
	last_synced_at: Optional[datetime] = None

	def to_dict(self) -> dict[str, Any]:
		return {
			"engine_id": self.engine_id,
			"display_name": self.display_name,
			"available": self.available,
			"unavailable_reason": self.unavailable_reason,
			"requires_sync": self.requires_sync,
			"sync_summary": {
				"total_completed_jobs": self.total_completed_jobs,
				"synced_jobs": self.synced_jobs,
				"pending_jobs": self.pending_jobs,
				"syncing_jobs": self.syncing_jobs,
				"failed_jobs": self.failed_jobs,
				"total_records_synced": self.total_records_synced,
				"last_synced_at": self.last_synced_at.isoformat() if self.last_synced_at else None,
			},
		}


@dataclass
class OlapSyncResult:
	"""Result DTO returned by POST /api/v1/reports/sync and OlapSyncService.sync_project."""

	project_id: str
	engine_id: str
	mode: str
	requires_sync: bool
	queued: bool = False
	jobs_targeted: int = 0
	jobs_synced: int = 0
	jobs_failed: int = 0
	records_synced: int = 0
	errors: list[str] = field(default_factory=list)

	def to_dict(self) -> dict[str, Any]:
		return {
			"project_id": self.project_id,
			"engine_id": self.engine_id,
			"mode": self.mode,
			"requires_sync": self.requires_sync,
			"queued": self.queued,
			"jobs_targeted": self.jobs_targeted,
			"jobs_synced": self.jobs_synced,
			"jobs_failed": self.jobs_failed,
			"records_synced": self.records_synced,
			"errors": list(self.errors),
		}


class ISqlDialect(ABC):
	"""Dialect primitives isolating SQL syntax differences across DuckDB, ClickHouse, BigQuery, Databricks."""

	@abstractmethod
	def format_date_day(self, col: str) -> str:
		"""Format timestamp column as YYYY-MM-DD string."""
		pass

	@abstractmethod
	def format_date_grain(self, col: str, grain: str) -> str:
		"""Truncate timestamp column to `grain` ('day' | 'week' | 'month') and format as YYYY-MM-DD string."""
		pass

	@abstractmethod
	def format_date_grain(self, col: str, grain: str) -> str:
		"""Format timestamp column truncated to day, week, or month as YYYY-MM-DD string."""
		pass

	@abstractmethod
	def cast_float(self, expr: str) -> str:
		"""Cast SQL expression to 64-bit floating point."""
		pass

	@abstractmethod
	def cast_str(self, expr: str) -> str:
		"""Cast SQL expression to string/varchar."""
		pass

	@abstractmethod
	def cast_int(self, expr: str) -> str:
		"""Cast SQL expression to integer."""
		pass

	@abstractmethod
	def safe_cast_timestamp(self, expr: str) -> str:
		"""Safely parse string/timestamp expression to timestamp or NULL."""
		pass

	@abstractmethod
	def array_length(self, col: str) -> str:
		"""Return length of a string array column (0 for empty)."""
		pass

	@abstractmethod
	def array_first(self, col: str) -> str:
		"""Return first element (1-based) of a string array column."""
		pass

	@abstractmethod
	def unnest_rule_codes_subquery(
		self,
		table: str,
		cols: Sequence[str],
		where: Optional[str] = None,
	) -> str:
		"""Return parenthesized subquery exploding `rule_codes` into column `code` alongside `cols`."""
		pass

	def bool_any_expr(self, col: str) -> str:
		"""Portable boolean-OR aggregate returning 1 if any row has col true, else 0."""
		return f"MAX(CASE WHEN {col} THEN 1 ELSE 0 END)"


class IAnalyticQuerySession(ABC):
	"""Scoped OLAP query session exposing a project-isolated `v_transactions` relation."""

	@property
	@abstractmethod
	def dialect(self) -> ISqlDialect:
		pass

	@property
	@abstractmethod
	def has_dataset_labels(self) -> bool:
		pass

	@abstractmethod
	def fetch_one(self, sql: str, params: Optional[dict[str, Any]] = None) -> Optional[tuple[Any, ...]]:
		"""Execute query with portable `:name` placeholders and return first row or None."""
		pass

	@abstractmethod
	def fetch_all(self, sql: str, params: Optional[dict[str, Any]] = None) -> list[tuple[Any, ...]]:
		"""Execute query with portable `:name` placeholders and return all rows."""
		pass

	def close(self) -> None:
		pass


class IInsightEngine(ABC):
	"""Top-level port for Insight & Report analytics (allows future non-SQL engines alongside SqlInsightEngine)."""

	@property
	@abstractmethod
	def dialect(self) -> ISqlDialect:
		pass

	@abstractmethod
	def compute_executive_overview(self) -> dict[str, Any]:
		pass

	@abstractmethod
	def compute_effectiveness_analysis(self) -> dict[str, Any]:
		pass

	@abstractmethod
	def compute_typology_and_patterns(self) -> dict[str, Any]:
		pass

	@abstractmethod
	def execute_custom_query(self, sql: str, params: Optional[dict[str, Any]] = None) -> list[tuple[Any, ...]]:
		pass


class IAnalyticEngineProvider(ABC):
	"""Port for a pluggable OLAP engine adapter (DuckDB, ClickHouse, BigQuery, Databricks)."""

	@property
	@abstractmethod
	def engine_id(self) -> str:
		"""Stable lowercase identifier (e.g. 'duckdb', 'clickhouse')."""
		pass

	@property
	@abstractmethod
	def display_name(self) -> str:
		"""Human-readable label for UI display."""
		pass

	@property
	@abstractmethod
	def requires_sync(self) -> bool:
		"""True for external push-synced engines (ClickHouse); False for on-demand Parquet readers (DuckDB)."""
		pass

	@abstractmethod
	def is_available(self) -> tuple[bool, Optional[str]]:
		"""Return (True, None) if configured and usable, else (False, reason)."""
		pass

	def health_check(self) -> tuple[bool, Optional[str]]:
		"""Check runtime readiness/connectivity (defaults to is_available)."""
		return self.is_available()

	@abstractmethod
	def ensure_schema(self) -> None:
		"""Idempotently create backing schema/tables."""
		pass

	@abstractmethod
	def sync_job_facts(self, job: DetectionJob, file_storage: IFileStorage) -> int:
		"""Push normalized fact rows for a COMPLETED DetectionJob into the engine. Returns row count synced."""
		pass

	@abstractmethod
	def purge_project(self, project_id: UUID) -> None:
		"""Delete all stored OLAP fact rows belonging to project_id."""
		pass

	@abstractmethod
	def open_query_session(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		cases: Sequence[Case],
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
	) -> AbstractContextManager[IAnalyticQuerySession]:
		"""Open a scoped query session exposing `v_transactions` for SqlInsightEngine."""
		pass


class AnalyticEngineRegistry:
	"""In-process registry mapping engine_id -> IAnalyticEngineProvider (P-02)."""

	def __init__(self) -> None:
		self._engines: dict[str, IAnalyticEngineProvider] = {}

	def register(self, engine: IAnalyticEngineProvider) -> None:
		self._engines[engine.engine_id.strip().lower()] = engine

	def get(self, engine_id: str) -> Optional[IAnalyticEngineProvider]:
		if not engine_id:
			return None
		return self._engines.get(engine_id.strip().lower())

	def resolve(self, engine_id: str) -> IAnalyticEngineProvider:
		engine = self.get(engine_id)
		if engine is None:
			known = ", ".join(sorted(self._engines.keys())) or "(none)"
			raise ValueError(f"Unknown OLAP analytic engine '{engine_id}'. Registered engines: {known}.")
		return engine

	def list_engines(self) -> list[IAnalyticEngineProvider]:
		return list(self._engines.values())
