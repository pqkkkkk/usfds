"""Orchestration service for Label Feedback Loop synchronization, promotion, and dataset combining (ISS-070)."""
from dataclasses import dataclass
from datetime import datetime, timezone
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID, uuid4

from usfds_core.domain.entities.case import AuditLog, Case, FeedbackCaseRecord
from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import (
	DataClassification,
	DatasetPurpose,
	DatasetStatus,
	DetectionJobStatus,
	FeedbackJobStatus,
	FeedbackTriggerSource,
	PipelineStage,
	ProjectStatus,
	TrainingReadiness,
	ValidationStatus,
)
from usfds_core.domain.entities.feedback import FeedbackPolicyConfig, LabelFeedbackJob
from usfds_core.domain.entities.system_metadata import SystemColumnMetadata
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.preprocessing_config import SystemColumn
from usfds_core.domain.schemas.system_metadata import (
	CORE_COLUMN_KEYS,
	DEFAULT_SYSTEM_COLUMN_ALIASES,
	build_default_system_columns,
)
from usfds_core.repositories.base_case_repo import IAuditRepository, ICaseRepository
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_dataset_repo import IDatasetRepository
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.base_feedback_repo import ILabelFeedbackJobRepository
from usfds_core.repositories.base_model_version_repo import IModelVersionRepository
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.repositories.base_system_metadata_repo import ISystemColumnMetadataRepository
from usfds_core.repositories.base_training_run_repo import ITrainingRunRepository
from usfds_core.services.feedback.config_service import LabelFeedbackConfigService
from usfds_core.services.feedback.policies import (
	FeedbackStats,
	ReadinessDecision,
	evaluate_hard_ml_gates,
	evaluate_readiness,
)
from usfds_core.services.feedback.ports import (
	CombineMappedResult,
	CombineSourceSpec,
	FeedbackColumnContext,
	ILabelFeedbackMaterializer,
	MaterializedFeedbackResult,
)
from usfds_core.storage.base_storage import IFileStorage

NON_RETRYABLE_FEEDBACK_ERRORS = (
	ValueError,
	LookupError,
	FileNotFoundError,
	TypeError,
	MemoryError,
	ResourceConflictError,
)
_TERMINAL_FEEDBACK_JOB_STATUSES = (
	FeedbackJobStatus.COMPLETED.value,
	FeedbackJobStatus.SKIPPED.value,
	FeedbackJobStatus.FAILED.value,
	FeedbackJobStatus.CANCELLED.value,
)


def _norm_utc(dt: Optional[datetime]) -> datetime:
	if dt is None:
		return datetime.min.replace(tzinfo=timezone.utc)
	if dt.tzinfo is None:
		return dt.replace(tzinfo=timezone.utc)
	return dt.astimezone(timezone.utc)


_CLASSIFICATION_RANK: Dict[str, int] = {
	DataClassification.PUBLIC.value: 0,
	DataClassification.INTERNAL.value: 1,
	DataClassification.CONFIDENTIAL.value: 2,
	DataClassification.RESTRICTED.value: 3,
}


@dataclass(frozen=True)
class PreparedFeedbackSyncContext:
	"""Detached Phase-1 snapshot needed by Phase-2 DuckDB materialization without holding a DB session (INV-008)."""
	job: LabelFeedbackJob
	dataset: Dataset
	raw_artifact: DatasetArtifact
	detection_job: DetectionJob
	raw_path: str
	predictions_path: str
	planned_artifact_id: UUID
	column_context: FeedbackColumnContext
	policy_config: FeedbackPolicyConfig
	cases: List[Case | FeedbackCaseRecord]
	previous_fingerprint: Optional[str]
	previous_artifact_id: Optional[UUID]
	previous_mapped_path: Optional[str]
	has_previous_sync: bool
	started_monotonic: float


@dataclass(frozen=True)
class PreparedCombineContext:
	"""Detached Phase-1 snapshot needed by Phase-2 DuckDB combine_mapped_artifacts without holding a DB session (INV-008)."""
	project_id: UUID
	clean_name: str
	display_name: str
	description: Optional[str]
	actor_user_id: UUID
	actor_name: str
	new_dataset_id: UUID
	new_artifact_id: UUID
	sources: List[CombineSourceSpec]
	active_metadata: List[SystemColumnMetadata]
	contains_pii: bool
	data_classification: DataClassification


class LabelFeedbackSyncService:
	"""Coordinates automated & manual label feedback synchronization, readiness promotion, and dataset combining."""

	def __init__(
		self,
		dataset_repo: IDatasetRepository,
		artifact_repo: IDatasetArtifactRepository,
		feedback_job_repo: ILabelFeedbackJobRepository,
		config_service: LabelFeedbackConfigService,
		file_storage: IFileStorage,
		materializer: Optional[ILabelFeedbackMaterializer] = None,
		detection_job_repo: Optional[IDetectionJobRepository] = None,
		case_repo: Optional[ICaseRepository] = None,
		audit_repo: Optional[IAuditRepository] = None,
		metadata_repo: Optional[ISystemColumnMetadataRepository] = None,
		model_version_repo: Optional[IModelVersionRepository] = None,
		training_run_repo: Optional[ITrainingRunRepository] = None,
		project_repo: Optional[IProjectRepository] = None,
	) -> None:
		self.dataset_repo = dataset_repo
		self.artifact_repo = artifact_repo
		self.feedback_job_repo = feedback_job_repo
		self.config_service = config_service
		self.file_storage = file_storage
		self.materializer = materializer
		self.detection_job_repo = detection_job_repo
		self.case_repo = case_repo
		self.audit_repo = audit_repo
		self.metadata_repo = metadata_repo
		self.model_version_repo = model_version_repo
		self.training_run_repo = training_run_repo
		self.project_repo = project_repo

	@staticmethod
	def _enum_str(value: Any) -> str:
		return str(value.value if hasattr(value, "value") else value)

	def _require_writable_project(self, project_id: UUID) -> None:
		if self.project_repo is None:
			return
		project = self.project_repo.get_by_id(project_id)
		if project is None:
			raise LookupError(f"Không tìm thấy dự án '{project_id}'.")
		if self._enum_str(project.status) == ProjectStatus.ARCHIVED.value:
			raise ResourceConflictError(
				f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể thực hiện thao tác ghi."
			)

	def _require_active_inference_dataset(self, dataset: Dataset) -> None:
		if self._enum_str(dataset.status) == DatasetStatus.ARCHIVED.value:
			raise ResourceConflictError(
				f"Tập dữ liệu '{dataset.dataset_name}' đang ở trạng thái ARCHIVED."
			)
		if self._enum_str(dataset.dataset_purpose) != DatasetPurpose.INFERENCE.value:
			raise ResourceConflictError(
				f"Tập dữ liệu '{dataset.dataset_name}' là tập huấn luyện ({dataset.dataset_purpose}), "
				"chỉ hỗ trợ đồng bộ phản hồi nhãn trên tập INFERENCE."
			)

	def list_jobs(self, dataset_id: UUID, project_id: UUID, limit: int = 20) -> List[LabelFeedbackJob]:
		dataset = self.dataset_repo.get_by_id(dataset_id)
		if dataset is None or dataset.project_id != project_id:
			raise LookupError(f"Dataset '{dataset_id}' không tồn tại trong dự án '{project_id}'.")
		return self.feedback_job_repo.list_by_dataset(dataset_id, limit=limit)

	def create_sync_job(
		self,
		dataset_id: UUID,
		project_id: UUID,
		trigger_source: FeedbackTriggerSource = FeedbackTriggerSource.MANUAL,
		actor_name: str = "system",
		source_watermark: Optional[str] = None,
	) -> LabelFeedbackJob:
		dataset = self.dataset_repo.get_by_id(dataset_id)
		if dataset is None or dataset.project_id != project_id:
			raise LookupError(f"Dataset '{dataset_id}' không tồn tại trong dự án '{project_id}'.")
		self._require_writable_project(project_id)
		self._require_active_inference_dataset(dataset)

		resolved_wm = source_watermark
		if not resolved_wm:
			_, policy_updated_at, _ = self.config_service.get_config_record()
			wm_map = self.feedback_job_repo.compute_dataset_watermarks([dataset], policy_updated_at)
			snap = wm_map.get(dataset.dataset_id)
			resolved_wm = snap.source_watermark if snap else f"manual-{uuid4()}"

		job = LabelFeedbackJob(
			job_id=uuid4(),
			project_id=project_id,
			dataset_id=dataset_id,
			trigger_source=trigger_source,
			status=FeedbackJobStatus.PENDING,
			source_watermark=resolved_wm,
			planned_artifact_id=uuid4(),
			created_by=actor_name or "system",
			created_at=datetime.now(timezone.utc),
		)
		return self.feedback_job_repo.create_active_job(job)

	def _find_latest_completed_detection_job(
		self,
		project_id: UUID,
		dataset_artifacts: Sequence[DatasetArtifact],
	) -> Optional[DetectionJob]:
		if self.detection_job_repo is None:
			return None
		raw_ids = {
			art.artifact_id
			for art in dataset_artifacts
			if self._enum_str(art.pipeline_stage) == PipelineStage.RAW.value
		}
		candidates = [
			j
			for j in self.detection_job_repo.list_by_project(project_id)
			if self._enum_str(j.status) == DetectionJobStatus.COMPLETED.value
			and j.target_artifact_id in raw_ids
			and bool(j.output_path)
		]
		if not candidates:
			return None
		return max(
			candidates,
			key=lambda j: (_norm_utc(j.completed_at or j.created_at), _norm_utc(j.created_at), str(j.job_id)),
		)

	@staticmethod
	def _extract_mapping_from_report(
		report: Optional[Dict[str, Any]],
	) -> Optional[Tuple[Dict[str, str], Dict[str, str], str, Optional[Dict[str, int]]]]:
		if not isinstance(report, dict):
			return None
		col_map = report.get("column_mapping")
		if not isinstance(col_map, dict) or not col_map:
			return None
		sem = report.get("column_semantic_types")
		sem_dict = {str(k): str(v) for k, v in sem.items()} if isinstance(sem, dict) else {}
		time_fmt = str(report.get("time_format") or "auto")
		lvm_raw = report.get("label_value_mapping")
		lvm: Optional[Dict[str, int]] = None
		if isinstance(lvm_raw, dict) and lvm_raw:
			lvm = {str(k): int(v) for k, v in lvm_raw.items()}
		return {str(k): str(v) for k, v in col_map.items()}, sem_dict, time_fmt, lvm

	def _trace_mapping_from_artifact_chain(
		self,
		start_artifact_id: UUID,
	) -> Optional[Tuple[Dict[str, str], Dict[str, str], str, Optional[Dict[str, int]]]]:
		curr_id: Optional[UUID] = start_artifact_id
		visited: set[UUID] = set()
		while curr_id is not None and curr_id not in visited:
			visited.add(curr_id)
			art = self.artifact_repo.get_by_id(curr_id)
			if art is None:
				break
			extracted = self._extract_mapping_from_report(art.validation_report)
			if extracted is not None:
				return extracted
			curr_id = art.parent_artifact_id
		return None

	def _resolve_column_context(
		self,
		project_id: UUID,
		raw_artifact: DatasetArtifact,
		dataset_artifacts: Sequence[DatasetArtifact],
		detection_job: DetectionJob,
	) -> FeedbackColumnContext:
		active_metadata: List[SystemColumnMetadata] = (
			self.metadata_repo.list_all(include_inactive=False)
			if self.metadata_repo is not None
			else build_default_system_columns()
		)
		raw_cols = list((raw_artifact.schema_snapshot or {}).keys())
		raw_lower = {c.lower(): c for c in raw_cols}

		def _match_raw_col(name: Optional[str]) -> Optional[str]:
			if not name:
				return None
			if not raw_cols:
				return name
			if name in raw_cols:
				return name
			return raw_lower.get(name.lower())

		extracted = None
		# 1. ModelVersion lineage from the DetectionJob
		if detection_job.model_version_id and self.model_version_repo and self.training_run_repo:
			mv = self.model_version_repo.get_by_id(detection_job.model_version_id)
			if mv and mv.run_id:
				links = self.training_run_repo.get_linked_datasets(mv.run_id)
				for link in links:
					extracted = self._trace_mapping_from_artifact_chain(link.dataset_artifact_id)
					if extracted is not None:
						break

		# 2. Latest MAPPED artifact in same dataset, then same project
		if extracted is None:
			own_mapped = sorted(
				[a for a in dataset_artifacts if self._enum_str(a.pipeline_stage) == PipelineStage.MAPPED.value],
				key=lambda a: _norm_utc(a.created_at),
				reverse=True,
			)
			for art in own_mapped:
				extracted = self._extract_mapping_from_report(art.validation_report)
				if extracted is not None:
					break

		if extracted is None:
			proj_datasets = sorted(
				self.dataset_repo.list_by_project(project_id, include_archived=False),
				key=lambda d: _norm_utc(d.created_at),
				reverse=True,
			)
			for ds in proj_datasets:
				mapped_arts = sorted(
					[
						a
						for a in self.artifact_repo.list_by_dataset(ds.dataset_id)
						if self._enum_str(a.pipeline_stage) == PipelineStage.MAPPED.value
					],
					key=lambda a: _norm_utc(a.created_at),
					reverse=True,
				)
				for art in mapped_arts:
					extracted = self._extract_mapping_from_report(art.validation_report)
					if extracted is not None:
						break
				if extracted is not None:
					break

		event_col: Optional[str] = None
		user_col: Optional[str] = None
		time_col: Optional[str] = None
		amount_col: Optional[str] = None
		fallback_label_col: Optional[str] = None
		optional_columns: Dict[str, str] = {}
		semantic_types: Dict[str, str] = {}
		time_format = "auto"
		label_value_mapping: Optional[Dict[str, int]] = None

		if extracted is not None:
			col_map, sem_dict, time_format, label_value_mapping = extracted
			semantic_types = dict(sem_dict)
			for src_raw, std_target in col_map.items():
				matched_raw = _match_raw_col(src_raw)
				if matched_raw is None:
					continue
				if std_target == SystemColumn.EVENT_ID.value:
					event_col = matched_raw
				elif std_target == SystemColumn.USER_ID.value:
					user_col = matched_raw
				elif std_target == SystemColumn.TIMESTAMP.value:
					time_col = matched_raw
				elif std_target == SystemColumn.AMOUNT.value:
					amount_col = matched_raw
				elif std_target == SystemColumn.LABEL.value:
					fallback_label_col = matched_raw
				else:
					optional_columns[matched_raw] = std_target

		# 3. Resolve missing core columns (or full auto-resolution when no MAPPED artifact exists in project)
		alias_candidates: Dict[str, List[str]] = {k: list(v) for k, v in DEFAULT_SYSTEM_COLUMN_ALIASES.items()}
		for meta in active_metadata:
			existing = alias_candidates.setdefault(meta.column_key, [])
			for cand in [meta.column_key, *(meta.aliases or [])]:
				if cand and cand not in existing:
					existing.append(cand)

		def _resolve_by_aliases(key: str) -> Optional[str]:
			for cand in alias_candidates.get(key, [key]):
				matched = _match_raw_col(cand)
				if matched is not None:
					return matched
			return None

		if event_col is None:
			event_col = _resolve_by_aliases(SystemColumn.EVENT_ID.value)
		if user_col is None:
			user_col = _resolve_by_aliases(SystemColumn.USER_ID.value)
		if time_col is None:
			time_col = _resolve_by_aliases(SystemColumn.TIMESTAMP.value)
		if amount_col is None:
			amount_col = _resolve_by_aliases(SystemColumn.AMOUNT.value)
		if fallback_label_col is None:
			fallback_label_col = _resolve_by_aliases(SystemColumn.LABEL.value)

		missing_core = [
			name
			for name, col in (
				("event_id", event_col),
				("user_id", user_col),
				("timestamp", time_col),
				("amount", amount_col),
			)
			if not col
		]
		if missing_core:
			raise ValueError(
				f"Không thể tự động ánh xạ các cột lõi ({', '.join(missing_core)}) từ RAW schema của tập dữ liệu."
			)

		# Preserve domain/optional columns from raw_cols that were not already mapped (handles combined datasets or partial mappings)
		if raw_cols:
			used_raw = {event_col, user_col, time_col, amount_col}
			if fallback_label_col:
				used_raw.add(fallback_label_col)
			used_raw.update(optional_columns.keys())
			mapped_targets = set(optional_columns.values())
			for meta in active_metadata:
				if meta.column_key in CORE_COLUMN_KEYS or meta.column_key in mapped_targets:
					continue
				matched_domain = _resolve_by_aliases(meta.column_key)
				if matched_domain and matched_domain not in used_raw:
					optional_columns[matched_domain] = meta.column_key
					used_raw.add(matched_domain)
					mapped_targets.add(meta.column_key)
			if extracted is None:
				for raw_col in raw_cols:
					if raw_col not in used_raw:
						optional_columns[raw_col] = raw_col

		return FeedbackColumnContext(
			event_id_column=str(event_col),
			user_id_column=str(user_col),
			time_column=str(time_col),
			amount_column=str(amount_col),
			optional_columns=optional_columns,
			column_semantic_types=semantic_types,
			time_format=time_format,
			fallback_label_column=fallback_label_col,
			label_value_mapping=label_value_mapping,
			active_metadata=active_metadata,
		)

	def prepare_execution(self, job_id: UUID) -> Optional[PreparedFeedbackSyncContext]:
		"""Phase 1: Load DB snapshot, mark job RUNNING, and detach from DB session before DuckDB I/O."""
		job = self.feedback_job_repo.get_by_id(job_id)
		if job is None:
			raise LookupError(f"Không tìm thấy LabelFeedbackJob '{job_id}'.")
		if self._enum_str(job.status) in _TERMINAL_FEEDBACK_JOB_STATUSES:
			return None

		now = datetime.now(timezone.utc)
		planned_id = job.planned_artifact_id or uuid4()
		job.planned_artifact_id = planned_id
		job.status = FeedbackJobStatus.RUNNING
		job.started_at = job.started_at or now
		job.error_message = None
		job = self.feedback_job_repo.save(job)

		dataset = self.dataset_repo.get_by_id(job.dataset_id)
		if dataset is None:
			raise LookupError(f"Dataset '{job.dataset_id}' không tồn tại.")
		self._require_active_inference_dataset(dataset)

		artifacts = self.artifact_repo.list_by_dataset(dataset.dataset_id)
		det_job = self._find_latest_completed_detection_job(dataset.project_id, artifacts)
		if det_job is None or not det_job.output_path:
			raise ValueError(
				"Tập dữ liệu Inference chưa có tác vụ phát hiện hoàn tất (DetectionJob COMPLETED) để phản hồi nhãn."
			)
		if not self.file_storage.exists(det_job.output_path):
			raise FileNotFoundError(f"Không tìm thấy tệp dự đoán tại '{det_job.output_path}'.")

		raw_art: Optional[DatasetArtifact] = None
		if det_job.target_artifact_id is not None:
			candidate = self.artifact_repo.get_by_id(det_job.target_artifact_id)
			if (
				candidate is not None
				and candidate.dataset_id == dataset.dataset_id
				and self._enum_str(candidate.pipeline_stage) == PipelineStage.RAW.value
			):
				raw_art = candidate
		if raw_art is None:
			raw_art = next(
				(a for a in artifacts if self._enum_str(a.pipeline_stage) == PipelineStage.RAW.value),
				None,
			)
		if raw_art is None:
			raise ValueError(f"Không tìm thấy RAW artifact cho dataset '{dataset.dataset_id}'.")

		raw_path = (raw_art.output_paths or {}).get("raw") or raw_art.storage_path
		if not raw_path or not self.file_storage.exists(raw_path):
			raise FileNotFoundError(f"Không tìm thấy tệp dữ liệu thô tại '{raw_path}'.")

		policy_config = self.config_service.get_config()
		column_ctx = self._resolve_column_context(
			project_id=dataset.project_id,
			raw_artifact=raw_art,
			dataset_artifacts=artifacts,
			detection_job=det_job,
		)
		cases = self.case_repo.list_feedback_records_by_project(dataset.project_id) if self.case_repo is not None else []
		prev_completed = self.feedback_job_repo.get_latest_completed_by_dataset(dataset.dataset_id)

		prev_fingerprint: Optional[str] = None
		prev_art_id: Optional[UUID] = None
		prev_mapped_path: Optional[str] = None
		has_previous_sync = prev_completed is not None
		if prev_completed is not None and prev_completed.result_artifact_id is not None:
			prev_art = self.artifact_repo.get_by_id(prev_completed.result_artifact_id)
			if prev_art is not None:
				candidate_mapped = (prev_art.output_paths or {}).get("mapped") or prev_art.storage_path
				if candidate_mapped and self.file_storage.exists(candidate_mapped):
					prev_fingerprint = prev_completed.label_fingerprint
					prev_art_id = prev_art.artifact_id
					prev_mapped_path = candidate_mapped

		return PreparedFeedbackSyncContext(
			job=job,
			dataset=dataset,
			raw_artifact=raw_art,
			detection_job=det_job,
			raw_path=raw_path,
			predictions_path=det_job.output_path,
			planned_artifact_id=planned_id,
			column_context=column_ctx,
			policy_config=policy_config,
			cases=cases,
			previous_fingerprint=prev_fingerprint,
			previous_artifact_id=prev_art_id,
			previous_mapped_path=prev_mapped_path,
			has_previous_sync=has_previous_sync,
			started_monotonic=time.monotonic(),
		)

	def execute_prepared(self, ctx: PreparedFeedbackSyncContext) -> MaterializedFeedbackResult:
		"""Phase 2: Bounded DuckDB + IFileStorage execution with zero open DB session."""
		if self.materializer is None:
			raise RuntimeError("ILabelFeedbackMaterializer chưa được cấu hình cho LabelFeedbackSyncService.")
		return self.materializer.materialize_feedback_mapped(
			dataset_id=ctx.dataset.dataset_id,
			planned_artifact_id=ctx.planned_artifact_id,
			raw_path=ctx.raw_path,
			predictions_path=ctx.predictions_path,
			detection_job_id=ctx.detection_job.job_id,
			detection_completed_at=ctx.detection_job.completed_at or ctx.detection_job.created_at,
			cases=ctx.cases,
			column_ctx=ctx.column_context,
			policy_config=ctx.policy_config,
			previous_fingerprint=ctx.previous_fingerprint,
			previous_mapped_path=ctx.previous_mapped_path,
			now=datetime.now(timezone.utc),
		)

	def finalize_execution(
		self,
		ctx: PreparedFeedbackSyncContext,
		result: MaterializedFeedbackResult,
	) -> LabelFeedbackJob:
		"""Phase 3: Persist immutable MAPPED artifact (unless SKIPPED), update training_readiness, and finalize job."""
		now = datetime.now(timezone.utc)
		duration = round(max(0.0, time.monotonic() - ctx.started_monotonic), 3)
		decision: ReadinessDecision = evaluate_readiness(result.stats, ctx.policy_config)

		dataset = self.dataset_repo.get_by_id(ctx.dataset.dataset_id) or ctx.dataset
		if not (result.skipped_identical and ctx.previous_artifact_id is not None):
			dataset.training_readiness = (
				TrainingReadiness.READY if decision.is_ready else TrainingReadiness.PENDING_LABELS
			)
			dataset.updated_at = now
			self.dataset_repo.save(dataset)

		job = self.feedback_job_repo.get_by_id(ctx.job.job_id) or ctx.job
		summary_payload: Dict[str, Any] = {
			**result.stats.to_dict(),
			"delta": dict(result.delta),
			"hard_gate_passed": decision.hard_gate_passed,
			"policy_passed": decision.policy_passed,
			"is_ready": decision.is_ready,
			"failed_reasons": list(decision.failed_reasons),
			"detection_job_id": str(ctx.detection_job.job_id),
		}

		if result.skipped_identical and ctx.previous_artifact_id is not None:
			job.status = FeedbackJobStatus.SKIPPED
			job.result_artifact_id = ctx.previous_artifact_id
		else:
			if not result.storage_path:
				raise RuntimeError("Materializer không trả về storage_path cho bản ghi MAPPED mới.")
			report_dict = dict(result.validation_report or {})
			report_dict["feedback_summary"] = summary_payload

			artifact = DatasetArtifact(
				artifact_id=ctx.planned_artifact_id,
				dataset_id=dataset.dataset_id,
				parent_artifact_id=ctx.raw_artifact.artifact_id,
				pipeline_stage=PipelineStage.MAPPED,
				change_type="LABEL_FEEDBACK_RESYNC" if ctx.has_previous_sync else "LABEL_FEEDBACK_SYNC",
				storage_path=result.storage_path,
				output_paths={"mapped": result.storage_path},
				checksum_sha256=result.checksum_sha256,
				schema_snapshot=result.schema_snapshot,
				row_count=result.row_count,
				column_count=result.column_count,
				validation_status=result.validation_status,
				validation_report=report_dict,
				created_by=job.created_by or "system",
				created_at=now,
			)
			self.artifact_repo.save(artifact)
			job.status = FeedbackJobStatus.COMPLETED
			job.result_artifact_id = artifact.artifact_id

		job.label_fingerprint = result.label_fingerprint
		job.policy_snapshot = ctx.policy_config.to_dict()
		job.summary = summary_payload
		job.next_maturity_at = result.next_maturity_at
		job.error_message = None
		job.completed_at = now
		job.duration_seconds = duration
		return self.feedback_job_repo.save(job)

	def record_execution_failure(
		self,
		job_id: UUID,
		exc: Exception,
		mark_failed_on_transient: bool = True,
	) -> None:
		"""Record failure metadata; keep status=RUNNING on transient queue errors so BullMQ can retry while holding lock."""
		job = self.feedback_job_repo.get_by_id(job_id)
		if job is None or self._enum_str(job.status) in _TERMINAL_FEEDBACK_JOB_STATUSES:
			return
		is_non_retryable = isinstance(exc, NON_RETRYABLE_FEEDBACK_ERRORS)
		job.error_message = str(exc)
		if mark_failed_on_transient or is_non_retryable:
			job.status = FeedbackJobStatus.FAILED
			job.completed_at = datetime.now(timezone.utc)
		self.feedback_job_repo.save(job)

	def execute_job(self, job_id: UUID, mark_failed_on_transient: bool = True) -> Optional[LabelFeedbackJob]:
		"""Execute a LabelFeedbackJob synchronously within the current service wiring."""
		try:
			ctx = self.prepare_execution(job_id)
			if ctx is None:
				return self.feedback_job_repo.get_by_id(job_id)
			result = self.execute_prepared(ctx)
			return self.finalize_execution(ctx, result)
		except Exception as exc:
			self.record_execution_failure(job_id, exc, mark_failed_on_transient=mark_failed_on_transient)
			raise

	def promote_readiness(
		self,
		dataset_id: UUID,
		project_id: UUID,
		reason: str,
		actor_name: str,
	) -> Tuple[Dataset, LabelFeedbackJob]:
		"""Manually promote a PENDING_LABELS INFERENCE dataset to READY if Hard ML Gates pass."""
		dataset = self.dataset_repo.get_by_id(dataset_id)
		if dataset is None or dataset.project_id != project_id:
			raise LookupError(f"Dataset '{dataset_id}' không tồn tại trong dự án '{project_id}'.")
		self._require_writable_project(project_id)
		self._require_active_inference_dataset(dataset)

		reason_clean = (reason or "").strip()
		if len(reason_clean) < 10:
			raise ValueError("Lý do mở khóa huấn luyện thủ công phải có tối thiểu 10 ký tự.")

		policy_config = self.config_service.get_config()
		if not policy_config.allow_manual_promote:
			raise ResourceConflictError(
				"Chính sách hệ thống hiện đang tắt chức năng mở khóa huấn luyện thủ công (allow_manual_promote=false)."
			)

		active_job = self.feedback_job_repo.get_active_by_dataset(dataset_id)
		if active_job is not None:
			raise ResourceConflictError(
				"Không thể mở khóa thủ công khi tập dữ liệu đang có tiến trình đồng bộ nhãn PENDING/RUNNING."
			)

		artifacts = self.artifact_repo.list_by_dataset(dataset_id)
		mapped_arts = sorted(
			[a for a in artifacts if self._enum_str(a.pipeline_stage) == PipelineStage.MAPPED.value],
			key=lambda a: _norm_utc(a.created_at),
			reverse=True,
		)
		if not mapped_arts:
			raise ResourceConflictError(
				"Tập dữ liệu chưa có bản MAPPED nào được đồng bộ nhãn để mở khóa huấn luyện."
			)
		latest_mapped = mapped_arts[0]
		report = latest_mapped.validation_report or {}
		fb_sum = report.get("feedback_summary") if isinstance(report.get("feedback_summary"), dict) else {}
		latest_job = self.feedback_job_repo.get_latest_completed_by_dataset(dataset_id)

		has_det = self._find_latest_completed_detection_job(project_id, artifacts) is not None
		stats = FeedbackStats(
			has_completed_detection_job=bool(fb_sum.get("has_completed_detection_job", has_det)),
			validation_status=latest_mapped.validation_status or ValidationStatus.PENDING,
			total_raw_rows=int(fb_sum.get("total_raw_rows", latest_mapped.row_count or 0)),
			verified_fraud_count=int(fb_sum.get("verified_fraud_count", 0)),
			verified_legit_count=int(fb_sum.get("verified_legit_count", 0)),
			open_case_count=int(fb_sum.get("open_case_count", 0)),
			flagged_unsent_count=int(fb_sum.get("flagged_unsent_count", 0)),
			allow_matured_count=int(fb_sum.get("allow_matured_count", 0)),
			allow_unmatured_count=int(fb_sum.get("allow_unmatured_count", 0)),
			fallback_labeled_count=int(fb_sum.get("fallback_labeled_count", 0)),
			total_labeled_rows=int(fb_sum.get("total_labeled_rows", latest_mapped.row_count or 0)),
			positive_count=int(fb_sum.get("positive_count", 0)),
			negative_count=int(fb_sum.get("negative_count", 0)),
		)
		hard_failures = evaluate_hard_ml_gates(stats, policy_config)
		if hard_failures:
			raise ResourceConflictError(
				"Không đạt điều kiện ML tối thiểu để mở khóa thủ công: " + " ".join(hard_failures)
			)

		now = datetime.now(timezone.utc)
		dataset.training_readiness = TrainingReadiness.READY
		dataset.updated_at = now
		saved_ds = self.dataset_repo.save(dataset)

		summary_payload = {
			**stats.to_dict(),
			"hard_gate_passed": True,
			"policy_passed": bool(fb_sum.get("policy_passed", False)),
			"is_ready": True,
			"failed_reasons": [],
			"promoted_manually": True,
			"promote_reason": reason_clean,
		}
		promote_job = LabelFeedbackJob(
			job_id=uuid4(),
			project_id=project_id,
			dataset_id=dataset_id,
			trigger_source=FeedbackTriggerSource.MANUAL_PROMOTE,
			status=FeedbackJobStatus.COMPLETED,
			source_watermark=latest_job.source_watermark if latest_job else f"manual-promote-{uuid4().hex[:8]}",
			planned_artifact_id=latest_mapped.artifact_id,
			result_artifact_id=latest_mapped.artifact_id,
			label_fingerprint=latest_job.label_fingerprint if latest_job else None,
			policy_snapshot=policy_config.to_dict(),
			summary=summary_payload,
			next_maturity_at=latest_job.next_maturity_at if latest_job else None,
			created_by=actor_name or "system",
			created_at=now,
			started_at=now,
			completed_at=now,
			duration_seconds=0.0,
		)
		saved_job = self.feedback_job_repo.save(promote_job)

		if self.audit_repo is not None:
			self.audit_repo.append(
				AuditLog(
					project_id=project_id,
					entity_type="DATASET",
					entity_id=str(dataset_id),
					action="PROMOTE_TRAINING_READINESS",
					actor=actor_name or "system",
					note=reason_clean,
					details={
						"dataset_id": str(dataset_id),
						"artifact_id": str(latest_mapped.artifact_id),
						"feedback_job_id": str(saved_job.job_id),
						"stats": stats.to_dict(),
					},
				)
			)

		return saved_ds, saved_job

	def prepare_combine(
		self,
		project_id: UUID,
		dataset_ids: Sequence[UUID],
		dataset_name: str,
		actor_user_id: UUID,
		actor_name: str = "system",
		display_name: Optional[str] = None,
		description: Optional[str] = None,
	) -> PreparedCombineContext:
		"""Phase 1 (short DB session): Validate sources and collect detached specs for combine_mapped_artifacts."""
		self._require_writable_project(project_id)

		unique_ids: List[UUID] = []
		for ds_id in dataset_ids:
			if ds_id not in unique_ids:
				unique_ids.append(ds_id)
		if len(unique_ids) < 2:
			raise ValueError("Cần chọn tối thiểu 2 tập dữ liệu khác nhau để gộp.")

		clean_name = (dataset_name or "").strip()
		if not clean_name:
			raise ValueError("Tên tập dữ liệu gộp (dataset_name) không được để trống.")
		if len(clean_name) > 100:
			clean_name = clean_name[:100]
		if self.dataset_repo.get_by_name(project_id, clean_name) is not None:
			raise ValueError(f"Tên tập dữ liệu '{clean_name}' đã tồn tại trong dự án.")

		sources: List[CombineSourceSpec] = []
		contains_pii = False
		strictest_cls = DataClassification.PUBLIC
		strictest_rank = -1
		for ds_id in unique_ids:
			ds = self.dataset_repo.get_by_id(ds_id)
			if ds is None or ds.project_id != project_id:
				raise LookupError(f"Dataset '{ds_id}' không tồn tại trong dự án '{project_id}'.")
			if self._enum_str(ds.status) == DatasetStatus.ARCHIVED.value:
				raise ResourceConflictError(f"Không thể gộp tập dữ liệu đang lưu trữ '{ds.dataset_name}'.")
			if self._enum_str(ds.training_readiness) != TrainingReadiness.READY.value:
				raise ResourceConflictError(
					f"Tập dữ liệu '{ds.dataset_name}' chưa sẵn sàng huấn luyện (PENDING_LABELS)."
				)
			if ds.contains_pii:
				contains_pii = True
			ds_cls_str = self._enum_str(ds.data_classification) or DataClassification.INTERNAL.value
			rank = _CLASSIFICATION_RANK.get(ds_cls_str, 1)
			if rank > strictest_rank:
				strictest_rank = rank
				try:
					strictest_cls = DataClassification(ds_cls_str)
				except ValueError:
					strictest_cls = DataClassification.INTERNAL

			arts = self.artifact_repo.list_by_dataset(ds_id)
			mapped_arts = sorted(
				[a for a in arts if self._enum_str(a.pipeline_stage) == PipelineStage.MAPPED.value],
				key=lambda a: _norm_utc(a.created_at),
				reverse=True,
			)
			valid_mapped = next(
				(a for a in mapped_arts if self._enum_str(a.validation_status) != ValidationStatus.FAILED.value),
				None,
			)
			if valid_mapped is None:
				raise ResourceConflictError(
					f"Tập dữ liệu '{ds.dataset_name}' chưa có phiên bản MAPPED hợp lệ để gộp."
				)
			mapped_path = (valid_mapped.output_paths or {}).get("mapped") or valid_mapped.storage_path
			if not mapped_path or not self.file_storage.exists(mapped_path):
				raise FileNotFoundError(f"Không tìm thấy tệp MAPPED của tập dữ liệu '{ds.dataset_name}'.")

			vr = dict(valid_mapped.validation_report or {})
			retained = [str(c) for c in (vr.get("retained_columns") or [])]
			sources.append(
				CombineSourceSpec(
					dataset_id=ds.dataset_id,
					dataset_name=ds.dataset_name,
					dataset_purpose=self._enum_str(ds.dataset_purpose),
					artifact_id=valid_mapped.artifact_id,
					mapped_path=mapped_path,
					retained_columns=retained,
					validation_report=vr,
					artifact_created_at=valid_mapped.created_at,
				)
			)

		active_metadata: List[SystemColumnMetadata] = (
			self.metadata_repo.list_all(include_inactive=False)
			if self.metadata_repo is not None
			else build_default_system_columns()
		)
		return PreparedCombineContext(
			project_id=project_id,
			clean_name=clean_name,
			display_name=(display_name.strip() if display_name and display_name.strip() else clean_name),
			description=description.strip() if description and description.strip() else None,
			actor_user_id=actor_user_id,
			actor_name=actor_name or "system",
			new_dataset_id=uuid4(),
			new_artifact_id=uuid4(),
			sources=sources,
			active_metadata=active_metadata,
			contains_pii=contains_pii,
			data_classification=strictest_cls if strictest_rank >= 0 else DataClassification.INTERNAL,
		)

	def execute_prepared_combine(self, prep: PreparedCombineContext) -> CombineMappedResult:
		"""Phase 2 (no open DB session): Run bounded DuckDB union + deduplication + storage upload."""
		if self.materializer is None:
			raise RuntimeError("ILabelFeedbackMaterializer chưa được cấu hình để gộp tập dữ liệu.")
		return self.materializer.combine_mapped_artifacts(
			new_dataset_id=prep.new_dataset_id,
			new_artifact_id=prep.new_artifact_id,
			sources=prep.sources,
			active_metadata=prep.active_metadata,
		)

	def finalize_combine(
		self,
		prep: PreparedCombineContext,
		combined: CombineMappedResult,
	) -> Tuple[Dataset, DatasetArtifact]:
		"""Phase 3 (short DB session): Persist combined Dataset + MAPPED DatasetArtifact."""
		now = datetime.now(timezone.utc)
		source_meta = {
			"source_type": "COMBINED",
			"source_dataset_ids": [str(s.dataset_id) for s in prep.sources],
			"source_artifact_ids": [str(s.artifact_id) for s in prep.sources],
			"source_dataset_names": [s.dataset_name for s in prep.sources],
		}
		new_dataset = Dataset(
			dataset_id=prep.new_dataset_id,
			project_id=prep.project_id,
			user_id=prep.actor_user_id,
			dataset_name=prep.clean_name,
			display_name=prep.display_name,
			description=prep.description,
			contains_pii=prep.contains_pii,
			data_classification=prep.data_classification,
			dataset_purpose=DatasetPurpose.TRAINING,
			training_readiness=TrainingReadiness.READY,
			source_metadata=source_meta,
			status=DatasetStatus.ACTIVE,
			created_at=now,
			updated_at=now,
		)
		new_artifact = DatasetArtifact(
			artifact_id=prep.new_artifact_id,
			dataset_id=prep.new_dataset_id,
			parent_artifact_id=None,
			pipeline_stage=PipelineStage.MAPPED,
			change_type="COMBINED_DATASETS",
			storage_path=combined.storage_path,
			output_paths={"mapped": combined.storage_path},
			checksum_sha256=combined.checksum_sha256,
			schema_snapshot=combined.schema_snapshot,
			row_count=combined.row_count,
			column_count=combined.column_count,
			validation_status=combined.validation_status,
			validation_report=combined.validation_report,
			created_by=prep.actor_name,
			created_at=now,
		)

		try:
			saved_ds = self.dataset_repo.save(new_dataset)
			saved_art = self.artifact_repo.save(new_artifact)
		except Exception:
			try:
				self.file_storage.delete(f"datasets/{prep.new_dataset_id}")
			except Exception:
				pass
			raise

		return saved_ds, saved_art

	def combine_datasets(
		self,
		project_id: UUID,
		dataset_ids: Sequence[UUID],
		dataset_name: str,
		actor_user_id: UUID,
		actor_name: str = "system",
		display_name: Optional[str] = None,
		description: Optional[str] = None,
	) -> Tuple[Dataset, DatasetArtifact]:
		"""Combine >= 2 ACTIVE READY datasets (at MAPPED stage) into a new TRAINING READY dataset."""
		if self.materializer is None:
			raise RuntimeError("ILabelFeedbackMaterializer chưa được cấu hình để gộp tập dữ liệu.")
		prep = self.prepare_combine(
			project_id=project_id,
			dataset_ids=dataset_ids,
			dataset_name=dataset_name,
			actor_user_id=actor_user_id,
			actor_name=actor_name,
			display_name=display_name,
			description=description,
		)
		combined = self.execute_prepared_combine(prep)
		return self.finalize_combine(prep, combined)


__all__ = [
	"LabelFeedbackSyncService",
	"NON_RETRYABLE_FEEDBACK_ERRORS",
	"PreparedCombineContext",
	"PreparedFeedbackSyncContext",
]
