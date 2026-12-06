"""SQLAlchemy repositories for SystemConfig and append-only LabelFeedbackJob (ISS-070)."""
from datetime import datetime, timezone
import hashlib
from typing import Dict, List, Optional, Sequence
from uuid import UUID

from sqlalchemy import case as sa_case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from usfds_core.domain.entities.dataset import Dataset
from usfds_core.domain.entities.enums import (
	DetectionJobStatus,
	FeedbackJobStatus,
	FeedbackTriggerSource,
	PipelineStage,
)
from usfds_core.domain.entities.feedback import (
	DatasetWatermarkSnapshot,
	LabelFeedbackJob,
	SystemConfig,
)
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.repositories.base_feedback_repo import (
	ILabelFeedbackJobRepository,
	ISystemConfigRepository,
)
from usfds_infra.database.case_models import CaseModel
from usfds_infra.database.repos.model import SqliteTrainingRunRepository
from usfds_infra.database.tables.dataset import DatasetArtifactModel
from usfds_infra.database.tables.detection import DetectionJobModel
from usfds_infra.database.tables.feedback import LabelFeedbackJobModel, SystemConfigModel

_ACTIVE_FEEDBACK_STATUSES = (
	FeedbackJobStatus.PENDING.value,
	FeedbackJobStatus.RUNNING.value,
)
_COMPLETED_FEEDBACK_STATUSES = (
	FeedbackJobStatus.COMPLETED.value,
	FeedbackJobStatus.SKIPPED.value,
)


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
	if dt is None:
		return None
	if dt.tzinfo is None:
		return dt.replace(tzinfo=timezone.utc)
	return dt.astimezone(timezone.utc)


class SqlSystemConfigRepository(ISystemConfigRepository):
	"""SQLAlchemy repository for key/value `system_configs`."""

	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(model: SystemConfigModel) -> SystemConfig:
		return SystemConfig(
			config_id=UUID(model.config_id),
			config_key=model.config_key,
			category=model.category,
			config_value=dict(model.config_value or {}),
			description=model.description,
			updated_by=model.updated_by,
			created_at=_utc(model.created_at) or datetime.now(timezone.utc),
			updated_at=_utc(model.updated_at) or datetime.now(timezone.utc),
		)

	def get_by_key(self, config_key: str) -> Optional[SystemConfig]:
		stmt = select(SystemConfigModel).where(SystemConfigModel.config_key == config_key)
		model = self.session.execute(stmt).scalar_one_or_none()
		return self._to_entity(model) if model else None

	def save(self, config: SystemConfig) -> SystemConfig:
		model = self.session.get(SystemConfigModel, str(config.config_id))
		if model is None:
			model = self.session.execute(
				select(SystemConfigModel).where(SystemConfigModel.config_key == config.config_key)
			).scalar_one_or_none()
		sanitized_val = SqliteTrainingRunRepository._sanitize_json(dict(config.config_value or {}))
		now = datetime.now(timezone.utc)
		if model is None:
			model = SystemConfigModel(
				config_id=str(config.config_id),
				config_key=config.config_key,
				category=config.category,
				config_value=sanitized_val,
				description=config.description,
				updated_by=config.updated_by,
				created_at=_utc(config.created_at) or now,
				updated_at=_utc(config.updated_at) or now,
			)
			self.session.add(model)
		else:
			model.category = config.category
			model.config_value = sanitized_val
			model.description = config.description
			model.updated_by = config.updated_by
			model.updated_at = _utc(config.updated_at) or now
		self.session.flush()
		return self._to_entity(model)

	def list_by_category(self, category: str) -> List[SystemConfig]:
		stmt = (
			select(SystemConfigModel)
			.where(SystemConfigModel.category == category)
			.order_by(SystemConfigModel.config_key.asc())
		)
		models = self.session.execute(stmt).scalars().all()
		return [self._to_entity(m) for m in models]


class SqlLabelFeedbackJobRepository(ILabelFeedbackJobRepository):
	"""SQLAlchemy repository for append-only `label_feedback_jobs`."""

	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _enum_str(val: object) -> str:
		return str(val.value if hasattr(val, "value") else val)

	@staticmethod
	def _to_entity(model: LabelFeedbackJobModel) -> LabelFeedbackJob:
		trig: FeedbackTriggerSource | str
		try:
			trig = FeedbackTriggerSource(model.trigger_source)
		except ValueError:
			trig = model.trigger_source

		st: FeedbackJobStatus | str
		try:
			st = FeedbackJobStatus(model.status)
		except ValueError:
			st = model.status

		return LabelFeedbackJob(
			job_id=UUID(model.job_id),
			project_id=UUID(model.project_id),
			dataset_id=UUID(model.dataset_id),
			trigger_source=trig,
			status=st,
			source_watermark=model.source_watermark,
			planned_artifact_id=UUID(model.planned_artifact_id) if model.planned_artifact_id else None,
			result_artifact_id=UUID(model.result_artifact_id) if model.result_artifact_id else None,
			label_fingerprint=model.label_fingerprint,
			policy_snapshot=dict(model.policy_snapshot) if model.policy_snapshot is not None else None,
			summary=dict(model.summary) if model.summary is not None else None,
			next_maturity_at=_utc(model.next_maturity_at),
			error_message=model.error_message,
			created_by=model.created_by,
			created_at=_utc(model.created_at) or datetime.now(timezone.utc),
			started_at=_utc(model.started_at),
			completed_at=_utc(model.completed_at),
			duration_seconds=model.duration_seconds,
		)

	def save(self, job: LabelFeedbackJob) -> LabelFeedbackJob:
		model = self.session.get(LabelFeedbackJobModel, str(job.job_id))
		trig_str = self._enum_str(job.trigger_source)
		status_str = self._enum_str(job.status)
		policy_snap = (
			SqliteTrainingRunRepository._sanitize_json(job.policy_snapshot)
			if job.policy_snapshot is not None
			else None
		)
		summary_json = (
			SqliteTrainingRunRepository._sanitize_json(job.summary)
			if job.summary is not None
			else None
		)
		if model is None:
			model = LabelFeedbackJobModel(
				job_id=str(job.job_id),
				project_id=str(job.project_id),
				dataset_id=str(job.dataset_id),
				trigger_source=trig_str,
				status=status_str,
				source_watermark=job.source_watermark,
				planned_artifact_id=str(job.planned_artifact_id) if job.planned_artifact_id else None,
				result_artifact_id=str(job.result_artifact_id) if job.result_artifact_id else None,
				label_fingerprint=job.label_fingerprint,
				policy_snapshot=policy_snap,
				summary=summary_json,
				next_maturity_at=_utc(job.next_maturity_at),
				error_message=job.error_message,
				created_by=job.created_by,
				created_at=_utc(job.created_at) or datetime.now(timezone.utc),
				started_at=_utc(job.started_at),
				completed_at=_utc(job.completed_at),
				duration_seconds=job.duration_seconds,
			)
			self.session.add(model)
		else:
			model.trigger_source = trig_str
			model.status = status_str
			model.source_watermark = job.source_watermark
			model.planned_artifact_id = str(job.planned_artifact_id) if job.planned_artifact_id else None
			model.result_artifact_id = str(job.result_artifact_id) if job.result_artifact_id else None
			model.label_fingerprint = job.label_fingerprint
			model.policy_snapshot = policy_snap
			model.summary = summary_json
			model.next_maturity_at = _utc(job.next_maturity_at)
			model.error_message = job.error_message
			model.started_at = _utc(job.started_at)
			model.completed_at = _utc(job.completed_at)
			model.duration_seconds = job.duration_seconds
		self.session.flush()
		return self._to_entity(model)

	def create_active_job(self, job: LabelFeedbackJob) -> LabelFeedbackJob:
		try:
			with self.session.begin_nested():
				return self.save(job)
		except IntegrityError as exc:
			raise ResourceConflictError(
				"Tập dữ liệu hiện đang có tiến trình đồng bộ phản hồi nhãn đang chờ hoặc đang chạy."
			) from exc

	def get_by_id(self, job_id: UUID) -> Optional[LabelFeedbackJob]:
		model = self.session.get(LabelFeedbackJobModel, str(job_id))
		return self._to_entity(model) if model else None

	def get_active_by_dataset(self, dataset_id: UUID) -> Optional[LabelFeedbackJob]:
		stmt = (
			select(LabelFeedbackJobModel)
			.where(
				LabelFeedbackJobModel.dataset_id == str(dataset_id),
				LabelFeedbackJobModel.status.in_(_ACTIVE_FEEDBACK_STATUSES),
			)
			.order_by(LabelFeedbackJobModel.created_at.desc(), LabelFeedbackJobModel.job_id.desc())
			.limit(1)
		)
		model = self.session.execute(stmt).scalar_one_or_none()
		return self._to_entity(model) if model else None

	def get_latest_by_dataset(self, dataset_id: UUID) -> Optional[LabelFeedbackJob]:
		stmt = (
			select(LabelFeedbackJobModel)
			.where(LabelFeedbackJobModel.dataset_id == str(dataset_id))
			.order_by(LabelFeedbackJobModel.created_at.desc(), LabelFeedbackJobModel.job_id.desc())
			.limit(1)
		)
		model = self.session.execute(stmt).scalar_one_or_none()
		return self._to_entity(model) if model else None

	def get_latest_completed_by_dataset(self, dataset_id: UUID) -> Optional[LabelFeedbackJob]:
		stmt = (
			select(LabelFeedbackJobModel)
			.where(
				LabelFeedbackJobModel.dataset_id == str(dataset_id),
				LabelFeedbackJobModel.status.in_(_COMPLETED_FEEDBACK_STATUSES),
			)
			.order_by(
				LabelFeedbackJobModel.completed_at.desc(),
				LabelFeedbackJobModel.created_at.desc(),
				LabelFeedbackJobModel.job_id.desc(),
			)
			.limit(1)
		)
		model = self.session.execute(stmt).scalar_one_or_none()
		return self._to_entity(model) if model else None

	def list_by_dataset(self, dataset_id: UUID, limit: int = 20) -> List[LabelFeedbackJob]:
		stmt = (
			select(LabelFeedbackJobModel)
			.where(LabelFeedbackJobModel.dataset_id == str(dataset_id))
			.order_by(LabelFeedbackJobModel.created_at.desc(), LabelFeedbackJobModel.job_id.desc())
			.limit(max(1, int(limit)))
		)
		models = self.session.execute(stmt).scalars().all()
		return [self._to_entity(m) for m in models]

	def list_latest_by_datasets(self, dataset_ids: Sequence[UUID]) -> Dict[UUID, LabelFeedbackJob]:
		if not dataset_ids:
			return {}
		str_ids = list({str(did) for did in dataset_ids})
		ranked = select(
			LabelFeedbackJobModel.job_id.label("job_id"),
			func.row_number()
			.over(
				partition_by=LabelFeedbackJobModel.dataset_id,
				order_by=(
					LabelFeedbackJobModel.created_at.desc(),
					LabelFeedbackJobModel.job_id.desc(),
				),
			)
			.label("rn"),
		).where(LabelFeedbackJobModel.dataset_id.in_(str_ids)).subquery()

		stmt = select(LabelFeedbackJobModel).where(
			LabelFeedbackJobModel.job_id.in_(select(ranked.c.job_id).where(ranked.c.rn == 1))
		)
		models = self.session.execute(stmt).scalars().all()
		return {UUID(m.dataset_id): self._to_entity(m) for m in models}

	def compute_dataset_watermarks(
		self,
		datasets: Sequence[Dataset],
		policy_updated_at: Optional[datetime],
	) -> Dict[UUID, DatasetWatermarkSnapshot]:
		if not datasets:
			return {}

		ds_ids = [str(ds.dataset_id) for ds in datasets]
		proj_ids = list({str(ds.project_id) for ds in datasets})
		policy_ts = _utc(policy_updated_at)

		# 1. Aggregate ground-truth investigation state per project (single lightweight query)
		case_stmt = (
			select(
				CaseModel.project_id,
				func.count(CaseModel.case_id),
				func.max(CaseModel.updated_at),
				func.coalesce(func.sum(CaseModel.version), 0),
				func.coalesce(func.sum(sa_case((CaseModel.status == "RESOLVED_FRAUD", 1), else_=0)), 0),
				func.coalesce(func.sum(sa_case((CaseModel.status == "RESOLVED_LEGITIMATE", 1), else_=0)), 0),
			)
			.where(CaseModel.project_id.in_(proj_ids))
			.group_by(CaseModel.project_id)
		)
		case_by_proj: Dict[str, tuple[int, Optional[datetime], int, int, int]] = {}
		for proj_id_str, cnt, max_upd, ver_sum, fraud_cnt, legit_cnt in self.session.execute(case_stmt).all():
			case_by_proj[str(proj_id_str)] = (
				int(cnt or 0),
				_utc(max_upd),
				int(ver_sum or 0),
				int(fraud_cnt or 0),
				int(legit_cnt or 0),
			)

		# 2. Fetch COMPLETED detection jobs linked to each dataset's RAW artifact(s)
		det_stmt = (
			select(
				DatasetArtifactModel.dataset_id,
				DetectionJobModel.job_id,
				DetectionJobModel.completed_at,
				DetectionJobModel.created_at,
			)
			.join(
				DatasetArtifactModel,
				DetectionJobModel.target_artifact_id == DatasetArtifactModel.artifact_id,
			)
			.where(
				DatasetArtifactModel.dataset_id.in_(ds_ids),
				DatasetArtifactModel.pipeline_stage == PipelineStage.RAW.value,
				DetectionJobModel.status == DetectionJobStatus.COMPLETED.value,
				DetectionJobModel.output_path.is_not(None),
			)
			.order_by(
				func.coalesce(DetectionJobModel.completed_at, DetectionJobModel.created_at).desc(),
				DetectionJobModel.created_at.desc(),
				DetectionJobModel.job_id.desc(),
			)
		)
		det_counts: Dict[str, int] = {}
		det_latest: Dict[str, tuple[UUID, Optional[datetime]]] = {}
		det_max_dt: Dict[str, Optional[datetime]] = {}
		for ds_id_str, job_id_str, comp_dt, created_dt in self.session.execute(det_stmt).all():
			key = str(ds_id_str)
			eff_dt = _utc(comp_dt or created_dt)
			det_counts[key] = det_counts.get(key, 0) + 1
			if key not in det_latest:
				det_latest[key] = (UUID(str(job_id_str)), eff_dt)
				det_max_dt[key] = eff_dt
			elif eff_dt is not None and (det_max_dt[key] is None or eff_dt > det_max_dt[key]):
				det_max_dt[key] = eff_dt

		snapshots: Dict[UUID, DatasetWatermarkSnapshot] = {}
		for ds in datasets:
			ds_key = str(ds.dataset_id)
			proj_key = str(ds.project_id)
			case_cnt, case_dt, ver_sum, fraud_cnt, legit_cnt = case_by_proj.get(
				proj_key, (0, None, 0, 0, 0)
			)
			det_cnt = det_counts.get(ds_key, 0)
			latest_det_info = det_latest.get(ds_key)
			latest_det_id = latest_det_info[0] if latest_det_info else None
			det_dt = det_max_dt.get(ds_key)

			candidates = [dt for dt in (det_dt, case_dt, policy_ts) if dt is not None]
			last_change = max(candidates) if candidates else None

			raw_wm = "|".join(
				[
					ds_key,
					str(latest_det_id or ""),
					str(det_cnt),
					det_dt.isoformat() if det_dt else "",
					str(case_cnt),
					str(ver_sum),
					str(fraud_cnt),
					str(legit_cnt),
					case_dt.isoformat() if case_dt else "",
					policy_ts.isoformat() if policy_ts else "",
				]
			)
			wm_hash = hashlib.sha256(raw_wm.encode("utf-8")).hexdigest()[:32]
			snapshots[ds.dataset_id] = DatasetWatermarkSnapshot(
				dataset_id=ds.dataset_id,
				project_id=ds.project_id,
				source_watermark=wm_hash,
				last_change_at=last_change,
				completed_jobs_count=det_cnt,
				latest_detection_job_id=latest_det_id,
			)
		return snapshots


__all__ = ["SqlLabelFeedbackJobRepository", "SqlSystemConfigRepository"]
