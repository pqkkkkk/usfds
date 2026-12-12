"""Background poller for closed-loop Label Feedback synchronization (ISS-070, INV-008).

Follows 3-phase DB connection pool hygiene mirroring RemoteTrainingPoller:
- Phase 1: short `session_scope` computes watermarks (`compute_dataset_watermarks`), skips active locks,
  skips repeat terminal FAILED watermarks, enforces debounce/maturity, claims active job via `create_active_job`.
- Phase 2: NO DB session open while enqueueing to `QUEUE_DATA_PIPELINE` (`attempts=3`) or running
  bounded DuckDB materialization in `sync` mode (`prepare` -> `materialize` -> `finalize`).
"""
import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Callable, List, Optional, Tuple
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from usfds_core.domain.entities.enums import (
	DatasetPurpose,
	FeedbackJobStatus,
	FeedbackTriggerSource,
	ProjectStatus,
)
from usfds_core.domain.entities.feedback import LabelFeedbackJob
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.storage_engine_config import MaintenanceStatus
from usfds_core.services.feedback import LabelFeedbackConfigService, LabelFeedbackSyncService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.database import (
	SqlLabelFeedbackJobRepository,
	SqlSystemColumnMetadataRepository,
	SqlSystemSettingsRepository,
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteDetectionJobRepository,
	SqliteModelVersionRepository,
	SqliteProjectRepository,
	SqliteTrainingRunRepository,
	session_scope,
)
from usfds_infra.database.case_repositories import SqliteAuditRepository, SqliteCaseRepository
from usfds_infra.feedback import DuckDBLabelFeedbackMaterializer
from usfds_infra.job_queue import JOB_LABEL_FEEDBACK_SYNC, QUEUE_DATA_PIPELINE
from usfds_infra.storage_engines import read_maintenance_state

logger = logging.getLogger("usfds_server.feedback_poller")


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
	if dt is None:
		return None
	if dt.tzinfo is None:
		return dt.replace(tzinfo=timezone.utc)
	return dt.astimezone(timezone.utc)


class LabelFeedbackPoller:
	"""Periodically scans INFERENCE datasets for new investigation labels, policy updates, or matured ALLOW rows."""

	def __init__(
		self,
		session_factory_getter: Callable[[], Optional[sessionmaker[Session]]],
		storage_getter: Callable[[], Optional[IFileStorage]],
		job_queue_getter: Callable[[], Optional[Any]],
		dispatch_backend_getter: Callable[[], str],
		interval_seconds: float = 30.0,
	) -> None:
		self._get_session_factory = session_factory_getter
		self._get_storage = storage_getter
		self._get_job_queue = job_queue_getter
		self._get_dispatch_backend = dispatch_backend_getter
		self.interval_seconds = max(0.5, float(interval_seconds))
		self._task: Optional[asyncio.Task[None]] = None
		self._stop_event: Optional[asyncio.Event] = None

	@staticmethod
	def _build_sync_service(session: Session, storage: IFileStorage) -> LabelFeedbackSyncService:
		return LabelFeedbackSyncService(
			dataset_repo=SqliteDatasetRepository(session),
			artifact_repo=SqliteDatasetArtifactRepository(session),
			feedback_job_repo=SqlLabelFeedbackJobRepository(session),
			config_service=LabelFeedbackConfigService(SqlSystemSettingsRepository(session)),
			file_storage=storage,
			materializer=DuckDBLabelFeedbackMaterializer(storage),
			detection_job_repo=SqliteDetectionJobRepository(session),
			case_repo=SqliteCaseRepository(session),
			audit_repo=SqliteAuditRepository(session),
			metadata_repo=SqlSystemColumnMetadataRepository(session),
			model_version_repo=SqliteModelVersionRepository(session),
			training_run_repo=SqliteTrainingRunRepository(session),
			project_repo=SqliteProjectRepository(session),
		)

	def poll_once(self) -> int:
		"""Run one watermark evaluation pass across active INFERENCE datasets. Returns count dispatched."""
		session_factory = self._get_session_factory()
		storage = self._get_storage()
		if session_factory is None or storage is None:
			return 0

		now_utc = datetime.now(timezone.utc)
		enqueued_targets: List[Tuple[UUID, UUID]] = []

		# Phase 1: short read/claim session to compute watermarks & create active PENDING jobs
		with session_scope(session_factory) as session:
			settings_repo = SqlSystemSettingsRepository(session)
			m_state = read_maintenance_state(settings_repo)
			if m_state.status != MaintenanceStatus.IDLE:
				logger.debug("Skipping LabelFeedbackPoller tick during Maintenance Mode (%s)", m_state.status.value)
				return 0
			ds_repo = SqliteDatasetRepository(session)
			proj_repo = SqliteProjectRepository(session)
			fb_repo = SqlLabelFeedbackJobRepository(session)
			cfg_svc = LabelFeedbackConfigService(settings_repo)
			policy_cfg, policy_updated_at, _ = cfg_svc.get_config_record()

			inf_datasets = ds_repo.list_all(
				purpose=DatasetPurpose.INFERENCE,
				include_archived=False,
			)
			if not inf_datasets:
				return 0

			wm_map = fb_repo.compute_dataset_watermarks(inf_datasets, policy_updated_at)
			latest_map = fb_repo.list_latest_by_datasets([ds.dataset_id for ds in inf_datasets])

			for ds in inf_datasets:
				snap = wm_map.get(ds.dataset_id)
				if snap is None or snap.completed_jobs_count <= 0:
					continue

				proj = proj_repo.get_by_id(ds.project_id)
				if proj is not None:
					proj_status = proj.status.value if hasattr(proj.status, "value") else str(proj.status)
					if proj_status == ProjectStatus.ARCHIVED.value:
						continue

				latest_job = latest_map.get(ds.dataset_id)
				latest_status: Optional[str] = None
				if latest_job is not None:
					latest_status = (
						latest_job.status.value
						if hasattr(latest_job.status, "value")
						else str(latest_job.status)
					)
					if latest_status in (FeedbackJobStatus.PENDING.value, FeedbackJobStatus.RUNNING.value):
						continue

				maturity_at = _utc(latest_job.next_maturity_at) if latest_job else None
				maturity_due = maturity_at is not None and maturity_at <= now_utc
				if maturity_due and maturity_at is not None:
					effective_wm = f"{snap.source_watermark}|mat:{int(maturity_at.timestamp())}"
				else:
					effective_wm = snap.source_watermark

				if latest_job is not None:
					base_latest_wm = latest_job.source_watermark.split("|mat:", 1)[0]
					if latest_status == FeedbackJobStatus.FAILED.value and (
						latest_job.source_watermark == effective_wm or base_latest_wm == snap.source_watermark
					):
						# Avoid infinite retry loop on permanently failing watermark (manual Sync Now remains allowed)
						continue

					wm_changed = latest_job.source_watermark != effective_wm
					if not wm_changed and not maturity_due:
						continue

					last_change = _utc(snap.last_change_at)
					if wm_changed and not maturity_due and policy_cfg.debounce_seconds > 0 and last_change is not None:
						if (now_utc - last_change).total_seconds() < policy_cfg.debounce_seconds:
							continue

				new_job = LabelFeedbackJob(
					job_id=uuid4(),
					project_id=ds.project_id,
					dataset_id=ds.dataset_id,
					trigger_source=FeedbackTriggerSource.AUTO_POLLER,
					status=FeedbackJobStatus.PENDING,
					source_watermark=effective_wm,
					planned_artifact_id=uuid4(),
					created_by="poller",
					created_at=now_utc,
				)
				try:
					created = fb_repo.create_active_job(new_job)
					enqueued_targets.append((created.job_id, ds.dataset_id))
				except ResourceConflictError:
					continue

		if not enqueued_targets:
			return 0

		# Phase 2: dispatch WITHOUT any open DB session
		backend = (self._get_dispatch_backend() or "sync").strip().lower()
		dispatched = 0
		if backend == "queue":
			job_queue = self._get_job_queue()
			if job_queue is None:
				logger.warning("LabelFeedbackPoller in queue mode has no job_queue configured")
				return 0
			for job_id, _ds_id in enqueued_targets:
				try:
					job_queue.enqueue(
						QUEUE_DATA_PIPELINE,
						JOB_LABEL_FEEDBACK_SYNC,
						{"job_id": str(job_id)},
						job_id=str(job_id),
						attempts=3,
						backoff_ms=5000,
					)
					dispatched += 1
				except Exception as exc:
					logger.error("Failed to enqueue LabelFeedbackJob %s: %s", job_id, exc)
					try:
						with session_scope(session_factory) as err_s:
							self._build_sync_service(err_s, storage).record_execution_failure(
								job_id, exc, mark_failed_on_transient=True
							)
					except Exception:
						pass
			return dispatched

		# Sync mode: 3-phase DB hygiene around DuckDB materialization
		materializer = DuckDBLabelFeedbackMaterializer(storage)
		for job_id, _ds_id in enqueued_targets:
			try:
				with session_scope(session_factory) as s1:
					prep_ctx = self._build_sync_service(s1, storage).prepare_execution(job_id)
				if prep_ctx is None:
					continue
				mat_res = materializer.materialize_feedback_mapped(
					dataset_id=prep_ctx.dataset.dataset_id,
					planned_artifact_id=prep_ctx.planned_artifact_id,
					raw_path=prep_ctx.raw_path,
					predictions_path=prep_ctx.predictions_path,
					detection_job_id=prep_ctx.detection_job.job_id,
					detection_completed_at=prep_ctx.detection_job.completed_at or prep_ctx.detection_job.created_at,
					cases=prep_ctx.cases,
					column_ctx=prep_ctx.column_context,
					policy_config=prep_ctx.policy_config,
					previous_fingerprint=prep_ctx.previous_fingerprint,
					previous_mapped_path=prep_ctx.previous_mapped_path,
					now=datetime.now(timezone.utc),
				)
				with session_scope(session_factory) as s3:
					self._build_sync_service(s3, storage).finalize_execution(prep_ctx, mat_res)
				dispatched += 1
			except Exception as exc:
				logger.error("Sync execution failed for LabelFeedbackJob %s: %s", job_id, exc, exc_info=True)
				try:
					with session_scope(session_factory) as err_s:
						self._build_sync_service(err_s, storage).record_execution_failure(
							job_id, exc, mark_failed_on_transient=True
						)
				except Exception:
					pass

		return dispatched

	async def _run_loop(self) -> None:
		assert self._stop_event is not None
		while not self._stop_event.is_set():
			try:
				await asyncio.to_thread(self.poll_once)
			except asyncio.CancelledError:
				break
			except Exception as exc:
				logger.warning("LabelFeedbackPoller iteration error: %s", exc)
			try:
				await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
			except asyncio.TimeoutError:
				continue

	def start(self) -> None:
		if self._task is not None and not self._task.done():
			return
		self._stop_event = asyncio.Event()
		self._task = asyncio.create_task(self._run_loop(), name="usfds-label-feedback-poller")

	async def stop(self) -> None:
		if self._stop_event is not None:
			self._stop_event.set()
		if self._task is not None:
			self._task.cancel()
			try:
				await self._task
			except asyncio.CancelledError:
				pass
			self._task = None


__all__ = ["LabelFeedbackPoller"]
