"""Insight & Report Domain Service (SUC-22, SUC-23, SUC-24, SUC-25)."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
from typing import Any, Iterator, Optional
from uuid import UUID

from usfds_core.domain.entities.case import AuditLog, Case, EntityBlacklist
from usfds_core.domain.entities.custom_report import CustomReport
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.entities.rule import Rule, RuleVersion
from usfds_core.repositories.base_case_repo import (
	IAuditRepository,
	IBlacklistRepository,
	ICaseRepository,
)
from usfds_core.repositories.base_custom_report_repo import ICustomReportRepository
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.base_model_repo import IModelRepository
from usfds_core.repositories.base_model_version_repo import IModelVersionRepository, format_model_version_label
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.repositories.base_rule_repo import IRuleRepository, IRuleVersionRepository
from usfds_core.services.insight_report.custom_report.catalog import (
	AMOUNT_BAND_LABELS,
	SMALL_SAMPLE_THRESHOLD,
	UNKNOWN_DIMENSION_LABEL,
	describe_catalog,
)
from usfds_core.services.insight_report.custom_report.compiler import compile_spec
from usfds_core.services.insight_report.custom_report.spec import validate_spec
from usfds_core.services.insight_report.engine import SqlInsightEngine
from usfds_core.services.insight_report.olap_ports import (
	AnalyticEngineUnavailableError,
	IAnalyticEngineProvider,
	IInsightEngine,
)
from usfds_core.services.insight_report.report_builder import ComplianceReportBuilder
from usfds_core.storage.base_storage import IFileStorage


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
	if dt is None:
		return None
	return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


@dataclass
class PreparedInsightContext:
	"""OLTP-free snapshot prepared in Phase 1 for Phase 2 OLAP execution."""

	project_id: UUID
	project_name: str
	completed_jobs: list[DetectionJob]
	filtered_jobs: list[DetectionJob]
	filtered_cases: list[Case]
	rules_with_ver: list[tuple[Rule, Optional[RuleVersion]]]
	blacklist_entries: list[EntityBlacklist]
	model_labels: dict[str, dict[str, str]]
	date_from: Optional[datetime] = None
	date_to: Optional[datetime] = None
	label_source: str = "VERIFIED_WITH_DATASET_FALLBACK"


@dataclass
class PreparedSarContext:
	"""OLTP-free SAR dossier snapshot prepared in Phase 1."""

	project_id: UUID
	project_name: str
	case: Case
	related_cases: list[Case] = field(default_factory=list)
	audit_logs: list[AuditLog] = field(default_factory=list)
	blacklist_entries: list[EntityBlacklist] = field(default_factory=list)


class InsightReportService:
	"""Orchestrates cross-lifecycle Fraud Insights, Policy Attribution, and SAR/Executive Reporting."""

	def __init__(
		self,
		project_repo: Optional[IProjectRepository] = None,
		detection_job_repo: Optional[IDetectionJobRepository] = None,
		case_repo: Optional[ICaseRepository] = None,
		blacklist_repo: Optional[IBlacklistRepository] = None,
		audit_repo: Optional[IAuditRepository] = None,
		rule_repo: Optional[IRuleRepository] = None,
		rule_version_repo: Optional[IRuleVersionRepository] = None,
		file_storage: Optional[IFileStorage] = None,
		model_version_repo: Optional[IModelVersionRepository] = None,
		model_repo: Optional[IModelRepository] = None,
		analytic_engine: Optional[IAnalyticEngineProvider] = None,
		custom_report_repo: Optional[ICustomReportRepository] = None,
	):
		self.project_repo = project_repo
		self.detection_job_repo = detection_job_repo
		self.case_repo = case_repo
		self.blacklist_repo = blacklist_repo
		self.audit_repo = audit_repo
		self.rule_repo = rule_repo
		self.rule_version_repo = rule_version_repo
		self.file_storage = file_storage
		self.model_version_repo = model_version_repo
		self.model_repo = model_repo
		self.analytic_engine = analytic_engine
		self.custom_report_repo = custom_report_repo

	def _validate_project(self, project_id: UUID) -> str:
		if not self.project_repo:
			return f"Project-{str(project_id)[:8]}"
		project = self.project_repo.get_by_id(project_id)
		if not project:
			raise LookupError(f"Project '{project_id}' not found.")
		return project.project_name

	def _collect_scoped_data(
		self,
		project_id: UUID,
		job_ids: Optional[list[UUID]] = None,
		model_version_id: Optional[UUID] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
	) -> tuple[
		list[DetectionJob],
		list[DetectionJob],
		list[Case],
		list[tuple[Rule, Optional[RuleVersion]]],
		list[EntityBlacklist],
	]:
		"""Enforces BR-IR-01 project isolation and applies optional job/date/model filters."""
		self._validate_project(project_id)

		all_jobs = (
			self.detection_job_repo.list_by_project(project_id)
			if self.detection_job_repo
			else []
		)
		completed_jobs = [
			j for j in all_jobs
			if (j.status.value if hasattr(j.status, "value") else str(j.status)) == "COMPLETED"
		]
		all_cases = (
			self.case_repo.list_by_project(project_id)
			if self.case_repo
			else []
		)

		job_id_set = {str(jid) for jid in job_ids} if job_ids else None
		model_ver_str = str(model_version_id) if model_version_id else None
		dt_from = _ensure_utc(date_from)
		dt_to = _ensure_utc(date_to)

		filtered_jobs: list[DetectionJob] = []
		for j in completed_jobs:
			if job_id_set is not None and str(j.job_id) not in job_id_set:
				continue
			if model_ver_str is not None and str(j.model_version_id or "") != model_ver_str:
				continue
			# DEPRECATED [26-11-22] ISS-012: date_from/date_to now filter by transaction time (tx_timestamp) in the engine.
			# j_dt = _ensure_utc(j.created_at)
			# if dt_from and j_dt and j_dt < dt_from:
			# 	continue
			# if dt_to and j_dt and j_dt > dt_to:
			# 	continue
			filtered_jobs.append(j)

		filtered_cases: list[Case] = []
		for c in all_cases:
			if job_id_set is not None and str(c.detection_job_id or "") not in job_id_set:
				continue
			if model_ver_str is not None and str(c.model_version_id or "") != model_ver_str:
				continue
			c_dt = _ensure_utc(c.tx_timestamp)  # [26-11-22] ISS-012: by transaction time, like the facts
			if dt_from and c_dt and c_dt < dt_from:
				continue
			if dt_to and c_dt and c_dt > dt_to:
				continue
			filtered_cases.append(c)

		rules_with_versions: list[tuple[Rule, Optional[RuleVersion]]] = []
		if self.rule_repo:
			for r in self.rule_repo.list_by_project(project_id):
				ver: Optional[RuleVersion] = None
				if self.rule_version_repo:
					if r.current_version_id:
						ver = self.rule_version_repo.get_by_id(r.current_version_id)
					if ver is None:
						ver = self.rule_version_repo.get_latest_version(r.rule_id)
				rules_with_versions.append((r, ver))

		blacklist_entries = (
			self.blacklist_repo.list_by_project(project_id)
			if self.blacklist_repo
			else []
		)

		return completed_jobs, filtered_jobs, filtered_cases, rules_with_versions, blacklist_entries

	def _resolve_model_labels(
		self,
		jobs: list[DetectionJob],
		cases: list[Case],
	) -> dict[str, dict[str, str]]:
		"""Resolve human-readable model name & semver for every model_version_id in scope."""
		version_ids: set[UUID] = set()
		for j in jobs:
			if j.model_version_id:
				version_ids.add(j.model_version_id)
		for c in cases:
			if c.model_version_id:
				version_ids.add(c.model_version_id)
		labels: dict[str, dict[str, str]] = {}
		model_cache: dict[UUID, str] = {}
		for vid in version_ids:
			vid_str = str(vid)
			mv = self.model_version_repo.get_by_id(vid) if self.model_version_repo else None
			if mv is None:
				labels[vid_str] = {
					"model_version_id": vid_str,
					"model_name": f"Model-{vid_str[:8]}",
					"semver": "",
					"display_label": f"Model-{vid_str[:8]}",
				}
				continue
			if mv.model_id not in model_cache:
				model_obj = self.model_repo.get_by_id(mv.model_id) if self.model_repo else None
				model_name = (
					(model_obj.display_name or model_obj.model_name)
					if model_obj
					else f"Model-{str(mv.model_id)[:8]}"
				)
				model_cache[mv.model_id] = model_name
			m_name = model_cache[mv.model_id]
			ver_label = format_model_version_label(mv.semver)
			labels[vid_str] = {
				"model_version_id": vid_str,
				"model_name": m_name,
				"semver": ver_label,
				"display_label": f"{m_name} {ver_label}",
			}
		return labels

	@staticmethod
	def _require_analytic_engine(analytic_engine: Optional[IAnalyticEngineProvider]) -> IAnalyticEngineProvider:
		if analytic_engine is None:
			raise AnalyticEngineUnavailableError("OLAP analytic engine provider is not configured.")
		ok, reason = analytic_engine.is_available()
		if not ok:
			raise AnalyticEngineUnavailableError(
				reason or f"OLAP analytic engine '{analytic_engine.engine_id}' is not available."
			)
		return analytic_engine

	def prepare_query_context(
		self,
		project_id: UUID,
		job_ids: Optional[list[UUID]] = None,
		model_version_id: Optional[UUID] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
	) -> PreparedInsightContext:
		"""Phase 1 (short OLTP read): gather scoped jobs, cases, rules, blacklist & model labels."""
		project_name = self._validate_project(project_id)
		completed_jobs, filtered_jobs, filtered_cases, rules_with_ver, blacklist_entries = self._collect_scoped_data(
			project_id=project_id,
			job_ids=job_ids,
			model_version_id=model_version_id,
			date_from=date_from,
			date_to=date_to,
		)
		model_labels = self._resolve_model_labels(filtered_jobs, filtered_cases)
		return PreparedInsightContext(
			project_id=project_id,
			project_name=project_name,
			completed_jobs=completed_jobs,
			filtered_jobs=filtered_jobs,
			filtered_cases=filtered_cases,
			rules_with_ver=rules_with_ver,
			blacklist_entries=blacklist_entries,
			model_labels=model_labels,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)

	def prepare_sar_context(
		self,
		project_id: UUID,
		case_id: UUID,
	) -> PreparedSarContext:
		"""Phase 1 (short OLTP read): gather SAR dossier case, related cases, audit logs & blacklist."""
		project_name = self._validate_project(project_id)
		if not self.case_repo:
			raise ValueError("CaseRepository is not configured.")
		case = self.case_repo.get_by_id(case_id)
		if not case or case.project_id != project_id:
			raise LookupError(f"Case '{case_id}' not found in project '{project_id}'.")

		all_project_cases = self.case_repo.list_by_project(project_id)
		audit_logs = (
			self.audit_repo.list_for_entity(project_id, "CASE", str(case_id))
			if self.audit_repo
			else []
		)
		blacklist_entries = (
			self.blacklist_repo.list_by_project(project_id)
			if self.blacklist_repo
			else []
		)
		return PreparedSarContext(
			project_id=project_id,
			project_name=project_name,
			case=case,
			related_cases=all_project_cases,
			audit_logs=audit_logs,
			blacklist_entries=blacklist_entries,
		)

	@classmethod
	@contextmanager
	def _open_engine_for_context(
		cls,
		ctx: PreparedInsightContext,
		analytic_engine: Optional[IAnalyticEngineProvider],
	) -> Iterator[IInsightEngine]:
		provider = cls._require_analytic_engine(analytic_engine)
		with provider.open_query_session(
			project_id=ctx.project_id,
			jobs=ctx.filtered_jobs,
			cases=ctx.filtered_cases,
			label_source=ctx.label_source,
			date_from=ctx.date_from,
			date_to=ctx.date_to,
		) as session:
			yield SqlInsightEngine(
				session=session,
				jobs=ctx.filtered_jobs,
				cases=ctx.filtered_cases,
				rules=ctx.rules_with_ver,
				blacklist=ctx.blacklist_entries,
				label_source=ctx.label_source,
				model_labels=ctx.model_labels,
			)

	@staticmethod
	def build_sar_from_context(
		ctx: PreparedSarContext,
		prepared_by: str = "local-analyst",
		reviewer_notes: str = "",
	) -> dict[str, Any]:
		"""Phase 2 (OLTP-free): format SAR dossier from pre-fetched snapshot."""
		dossier = ComplianceReportBuilder.build_sar_dossier(
			project_id=str(ctx.project_id),
			project_name=ctx.project_name,
			case=ctx.case,
			related_cases=ctx.related_cases,
			audit_logs=ctx.audit_logs,
			blacklist_entries=ctx.blacklist_entries,
			prepared_by=prepared_by,
			reviewer_notes=reviewer_notes,
		)
		dossier["markdown_preview"] = ComplianceReportBuilder.format_sar_markdown(dossier)
		return dossier

	@contextmanager
	def _open_engine(
		self,
		project_id: UUID,
		job_ids: Optional[list[UUID]] = None,
		model_version_id: Optional[UUID] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
	) -> Iterator[tuple[IInsightEngine, list[DetectionJob]]]:
		self._require_analytic_engine(self.analytic_engine)
		ctx = self.prepare_query_context(
			project_id=project_id,
			job_ids=job_ids,
			model_version_id=model_version_id,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		with self._open_engine_for_context(ctx, self.analytic_engine) as engine:
			yield engine, ctx.completed_jobs

	def get_executive_overview(
		self,
		project_id: UUID,
		job_ids: Optional[list[UUID]] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
	) -> dict[str, Any]:
		"""SUC-22: Executive Financial & Case Operations Dashboard."""
		self._require_analytic_engine(self.analytic_engine)
		ctx = self.prepare_query_context(
			project_id=project_id,
			job_ids=job_ids,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		return self.execute_prepared_report("overview", self.analytic_engine, query_ctx=ctx)

	def get_effectiveness_analysis(
		self,
		project_id: UUID,
		job_ids: Optional[list[UUID]] = None,
		model_version_id: Optional[UUID] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
	) -> dict[str, Any]:
		"""SUC-23: Rule & Model Ground-Truth Performance Analysis."""
		self._require_analytic_engine(self.analytic_engine)
		ctx = self.prepare_query_context(
			project_id=project_id,
			job_ids=job_ids,
			model_version_id=model_version_id,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		return self.execute_prepared_report("effectiveness", self.analytic_engine, query_ctx=ctx)

	def get_typology_and_patterns(
		self,
		project_id: UUID,
		job_ids: Optional[list[UUID]] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
	) -> dict[str, Any]:
		"""SUC-24: Fraud Typologies & Temporal-Behavioral Patterns."""
		self._require_analytic_engine(self.analytic_engine)
		ctx = self.prepare_query_context(
			project_id=project_id,
			job_ids=job_ids,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		return self.execute_prepared_report("patterns", self.analytic_engine, query_ctx=ctx)

	def get_custom_report_catalog(self) -> dict[str, Any]:
		"""ISS-069: static catalog of governed measures / dimensions / limits for the report builder."""
		return describe_catalog()

	def run_custom_report(
		self,
		project_id: UUID,
		spec: dict[str, Any],
		job_ids: Optional[list[UUID]] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
	) -> dict[str, Any]:
		"""ISS-069: validate a user spec, compile it to a bound query and run it on the scoped `v_transactions`."""
		validate_spec(spec)
		self._require_analytic_engine(self.analytic_engine)
		ctx = self.prepare_query_context(
			project_id=project_id,
			job_ids=job_ids,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		return self.execute_prepared_report("custom_query", self.analytic_engine, query_ctx=ctx, spec=spec)

	@staticmethod
	def _custom_dimension_value(key: str, value: Any, model_labels: dict[str, dict[str, str]]) -> Any:
		if value is None:
			return UNKNOWN_DIMENSION_LABEL
		if key == "amount_band":
			return AMOUNT_BAND_LABELS.get(str(value), str(value))
		if key == "model_version":
			return model_labels.get(str(value), {}).get("display_label", str(value))
		return value

	def _require_custom_report_repo(self) -> ICustomReportRepository:
		if self.custom_report_repo is None:
			raise RuntimeError("custom_report_repo is not configured for InsightReportService.")
		return self.custom_report_repo

	def list_custom_reports(self, project_id: UUID, owner_id: Optional[UUID] = None) -> list[CustomReport]:
		return self._require_custom_report_repo().list_by_project(project_id, owner_id=owner_id)

	def get_custom_report(self, project_id: UUID, custom_report_id: UUID) -> CustomReport:
		report = self._require_custom_report_repo().get_by_id(project_id, custom_report_id)
		if report is None:
			raise LookupError(f"Báo cáo tùy chỉnh '{custom_report_id}' không tồn tại trong dự án.")
		return report

	@staticmethod
	def _clean_custom_report_fields(name: str, description: Optional[str], spec: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
		clean_name = (name or "").strip()
		if not 1 <= len(clean_name) <= 255:
			raise ValueError("Tên báo cáo phải từ 1 đến 255 ký tự.")
		clean_description = (description or "").strip()
		if len(clean_description) > 2000:
			raise ValueError("Mô tả báo cáo tối đa 2000 ký tự.")
		return clean_name, clean_description, validate_spec(spec).to_dict()

	def create_custom_report(
		self,
		project_id: UUID,
		owner_id: UUID,
		name: str,
		spec: dict[str, Any],
		description: Optional[str] = None,
	) -> CustomReport:
		repo = self._require_custom_report_repo()
		self._validate_project(project_id)
		clean_name, clean_description, clean_spec = self._clean_custom_report_fields(name, description, spec)
		if repo.get_by_name(project_id, clean_name):
			raise ResourceConflictError(f"Báo cáo tùy chỉnh '{clean_name}' đã tồn tại trong dự án.")
		return repo.save(CustomReport(
			project_id=project_id, owner_id=owner_id, name=clean_name, spec=clean_spec, description=clean_description,
		))

	def update_custom_report(
		self,
		project_id: UUID,
		custom_report_id: UUID,
		name: str,
		spec: dict[str, Any],
		description: Optional[str] = None,
	) -> CustomReport:
		repo = self._require_custom_report_repo()
		report = self.get_custom_report(project_id, custom_report_id)
		clean_name, clean_description, clean_spec = self._clean_custom_report_fields(name, description, spec)
		clash = repo.get_by_name(project_id, clean_name)
		if clash and clash.custom_report_id != report.custom_report_id:
			raise ResourceConflictError(f"Báo cáo tùy chỉnh '{clean_name}' đã tồn tại trong dự án.")
		report.name, report.description, report.spec = clean_name, clean_description, clean_spec
		report.updated_at = datetime.now(timezone.utc)
		return repo.save(report)

	def delete_custom_report(self, project_id: UUID, custom_report_id: UUID) -> None:
		if not self._require_custom_report_repo().delete(project_id, custom_report_id):
			raise LookupError(f"Báo cáo tùy chỉnh '{custom_report_id}' không tồn tại trong dự án.")

	@classmethod
	def execute_prepared_report(
		cls,
		operation: str,
		analytic_engine: Optional[IAnalyticEngineProvider] = None,
		*,
		query_ctx: Optional[PreparedInsightContext] = None,
		sar_ctx: Optional[PreparedSarContext] = None,
		**params: Any,
	) -> Any:
		"""Phase 2 (OLTP-free): execute an insight operation or compliance export over prepared snapshots."""
		if operation == "overview":
			if query_ctx is None:
				raise ValueError("query_ctx is required for 'overview'.")
			with cls._open_engine_for_context(query_ctx, analytic_engine) as engine:
				overview = engine.compute_executive_overview()
				overview["available_jobs"] = [
					{
						"job_id": str(j.job_id),
						"job_name": j.job_name or f"Job-{str(j.job_id)[:8]}",
						"model_version_id": str(j.model_version_id) if j.model_version_id else None,
						"total_records": j.total_records or 0,
						"fraud_records": j.fraud_records or 0,
						"score_threshold": j.score_threshold,
						"created_at": j.created_at.isoformat(),
					}
					for j in query_ctx.completed_jobs
				]
				return overview

		if operation == "effectiveness":
			if query_ctx is None:
				raise ValueError("query_ctx is required for 'effectiveness'.")
			with cls._open_engine_for_context(query_ctx, analytic_engine) as engine:
				return engine.compute_effectiveness_analysis()

		if operation == "patterns":
			if query_ctx is None:
				raise ValueError("query_ctx is required for 'patterns'.")
			with cls._open_engine_for_context(query_ctx, analytic_engine) as engine:
				return engine.compute_typology_and_patterns()

		if operation == "custom_query":
			if query_ctx is None:
				raise ValueError("query_ctx is required for 'custom_query'.")
			parsed = validate_spec(params["spec"])
			with cls._open_engine_for_context(query_ctx, analytic_engine) as engine:
				query = compile_spec(parsed, dialect=engine.dialect)
				raw_rows = engine.execute_custom_query(query.sql, query.params)
				names = [c["key"] for c in query.columns] + list(query.sample_columns.keys())
				dimension_keys = [c["key"] for c in query.columns if c["kind"] == "dimension"]
				rows: list[dict[str, Any]] = []
				for raw in raw_rows[: query.row_limit]:
					record = dict(zip(names, raw))
					is_small_sample = False
					for alias in query.sample_columns:
						sample_size = record.pop(alias)
						is_small_sample = is_small_sample or (sample_size or 0) < SMALL_SAMPLE_THRESHOLD
					for key in dimension_keys:
						record[key] = cls._custom_dimension_value(key, record[key], engine.model_labels)
					for key, value in record.items():
						if isinstance(value, float):
							record[key] = round(value, 6) if math.isfinite(value) else None
					record["is_small_sample"] = is_small_sample
					rows.append(record)
				return {
					"columns": query.columns,
					"rows": rows,
					"truncated": len(raw_rows) > query.row_limit,
					"row_limit": query.row_limit,
					"label_source": engine.label_source,
					"generated_at": datetime.now(timezone.utc).isoformat(),
				}

		if operation == "executive_summary":
			if query_ctx is None:
				raise ValueError("query_ctx is required for 'executive_summary'.")
			prepared_by = str(params.get("prepared_by") or "local-analyst")
			reviewer_notes = str(params.get("reviewer_notes") or "")
			with cls._open_engine_for_context(query_ctx, analytic_engine) as engine:
				overview = engine.compute_executive_overview()
				effectiveness = engine.compute_effectiveness_analysis()
				patterns = engine.compute_typology_and_patterns()
			report = ComplianceReportBuilder.build_executive_audit_report(
				project_id=str(query_ctx.project_id),
				project_name=query_ctx.project_name,
				overview=overview,
				effectiveness=effectiveness,
				patterns=patterns,
				prepared_by=prepared_by,
				reviewer_notes=reviewer_notes,
			)
			report["markdown_preview"] = ComplianceReportBuilder.format_executive_markdown(report)
			return report

		if operation == "export":
			report_type = str(params.get("report_type") or "")
			rtype = report_type.strip().upper()
			file_format = str(params.get("file_format") or "md")
			prepared_by = str(params.get("prepared_by") or "local-analyst")
			reviewer_notes = str(params.get("reviewer_notes") or "")
			if rtype in ("SAR", "SAR_DOSSIER"):
				if sar_ctx is None:
					raise ValueError("case_id is required when exporting a SAR Dossier.")
				payload = cls.build_sar_from_context(
					sar_ctx,
					prepared_by=prepared_by,
					reviewer_notes=reviewer_notes,
				)
			elif rtype in ("EXECUTIVE", "EXECUTIVE_AUDIT_REPORT"):
				payload = cls.execute_prepared_report(
					"executive_summary",
					analytic_engine,
					query_ctx=query_ctx,
					prepared_by=prepared_by,
					reviewer_notes=reviewer_notes,
				)
			else:
				raise ValueError(f"Unsupported report_type '{report_type}'. Expected 'sar' or 'executive'.")

			export_payload = {k: v for k, v in payload.items() if k != "markdown_preview"}
			return ComplianceReportBuilder.format_report_export(export_payload, file_format=file_format)

		raise ValueError(f"Unknown insight report operation '{operation}'")

	def generate_sar_dossier(
		self,
		project_id: UUID,
		case_id: UUID,
		prepared_by: str = "local-analyst",
		reviewer_notes: str = "",
	) -> dict[str, Any]:
		"""SUC-25 (Template 1): Generates a 5-section Suspicious Activity Report (SAR) Dossier (BR-IR-03)."""
		ctx = self.prepare_sar_context(project_id=project_id, case_id=case_id)
		return self.build_sar_from_context(ctx, prepared_by=prepared_by, reviewer_notes=reviewer_notes)

	def generate_executive_audit_report(
		self,
		project_id: UUID,
		job_ids: Optional[list[UUID]] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
		prepared_by: str = "local-analyst",
		reviewer_notes: str = "",
	) -> dict[str, Any]:
		"""SUC-25 (Template 2): Generates an Executive Fraud & Policy Audit Report."""
		ctx = self.prepare_query_context(
			project_id=project_id,
			job_ids=job_ids,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		return self.execute_prepared_report(
			"executive_summary",
			self.analytic_engine,
			query_ctx=ctx,
			prepared_by=prepared_by,
			reviewer_notes=reviewer_notes,
		)

	def export_report(
		self,
		project_id: UUID,
		report_type: str,
		file_format: str = "md",
		case_id: Optional[UUID] = None,
		job_ids: Optional[list[UUID]] = None,
		date_from: Optional[datetime] = None,
		date_to: Optional[datetime] = None,
		label_source: str = "VERIFIED_WITH_DATASET_FALLBACK",
		prepared_by: str = "local-analyst",
		reviewer_notes: str = "",
	) -> tuple[bytes, str, str]:
		"""Exports a SAR Dossier or Executive Audit Report as (.md, .json, .csv, .html) bytes."""
		rtype = report_type.strip().upper()
		if rtype in ("SAR", "SAR_DOSSIER"):
			if case_id is None:
				raise ValueError("case_id is required when exporting a SAR Dossier.")
			sar_ctx = self.prepare_sar_context(project_id=project_id, case_id=case_id)
			return self.execute_prepared_report(
				"export",
				self.analytic_engine,
				sar_ctx=sar_ctx,
				report_type=report_type,
				file_format=file_format,
				prepared_by=prepared_by,
				reviewer_notes=reviewer_notes,
			)
		if rtype in ("EXECUTIVE", "EXECUTIVE_AUDIT_REPORT"):
			query_ctx = self.prepare_query_context(
				project_id=project_id,
				job_ids=job_ids,
				date_from=date_from,
				date_to=date_to,
				label_source=label_source,
			)
			return self.execute_prepared_report(
				"export",
				self.analytic_engine,
				query_ctx=query_ctx,
				report_type=report_type,
				file_format=file_format,
				prepared_by=prepared_by,
				reviewer_notes=reviewer_notes,
			)
		raise ValueError(f"Unsupported report_type '{report_type}'. Expected 'sar' or 'executive'.")


__all__ = [
	"InsightReportService",
	"PreparedInsightContext",
	"PreparedSarContext",
]

