"""OLAP Engine Synchronization & Status Domain Service (ISS-067)."""

from datetime import datetime, timedelta, timezone
import logging
from typing import Optional
from uuid import UUID

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus, OlapSyncStatus, ProjectStatus
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.base_olap_sync_repo import IOlapSyncRepository
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.services.insight_report.olap_ports import (
	AnalyticEngineUnavailableError,
	IAnalyticEngineProvider,
	OlapEngineStatus,
	OlapSyncResult,
)
from usfds_core.storage.base_storage import IFileStorage

logger = logging.getLogger(__name__)


def _is_completed_job(job: DetectionJob) -> bool:
	status = job.status.value if hasattr(job.status, "value") else str(job.status)
	return status == DetectionJobStatus.COMPLETED.value and bool(job.output_path)


def _job_fingerprint(job: DetectionJob) -> str:
	return str(job.output_path or "")


class OlapSyncService:
	"""Coordinates synchronization of COMPLETED DetectionJobs into the active OLAP engine."""

	def __init__(
		self,
		analytic_engine: IAnalyticEngineProvider,
		olap_sync_repo: Optional[IOlapSyncRepository] = None,
		detection_job_repo: Optional[IDetectionJobRepository] = None,
		project_repo: Optional[IProjectRepository] = None,
		file_storage: Optional[IFileStorage] = None,
	):
		self.analytic_engine = analytic_engine
		self.olap_sync_repo = olap_sync_repo
		self.detection_job_repo = detection_job_repo
		self.project_repo = project_repo
		self.file_storage = file_storage

	def _validate_project(self, project_id: UUID, *, allow_archived: bool = True) -> None:
		if not self.project_repo:
			return
		project = self.project_repo.get_by_id(project_id)
		if not project:
			raise LookupError(f"Project '{project_id}' not found.")
		if not allow_archived:
			status_val = project.status.value if hasattr(project.status, "value") else str(project.status)
			if status_val == ProjectStatus.ARCHIVED.value:
				raise ResourceConflictError(
					f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể đồng bộ OLAP."
				)

	def _require_available(self) -> None:
		ok, reason = self.analytic_engine.is_available()
		if not ok:
			raise AnalyticEngineUnavailableError(
				reason or f"OLAP analytic engine '{self.analytic_engine.engine_id}' is not available."
			)

	def validate_sync_preconditions(
		self,
		project_id: UUID,
		mode: str = "incremental",
		*,
		allow_archived: bool = False,
	) -> None:
		"""Public precondition check for manual or queued sync: active project, valid mode, available engine."""
		self._validate_project(project_id, allow_archived=allow_archived)
		norm_mode = (mode or "incremental").strip().lower()
		if norm_mode not in ("incremental", "full_rebuild"):
			raise ValueError(f"Unsupported OLAP sync mode '{mode}'. Expected 'incremental' or 'full_rebuild'.")
		self._require_available()

	def recover_stale_syncing(self, timeout_minutes: int = 30) -> int:
		"""Transition stale SYNCING records older than `timeout_minutes` back to FAILED."""
		if self.olap_sync_repo is None or not self.analytic_engine.requires_sync:
			return 0
		cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(1, int(timeout_minutes)))
		return self.olap_sync_repo.fail_stale_syncing(
			self.analytic_engine.engine_id,
			cutoff,
			f"Tác vụ đồng bộ OLAP bị quá thời gian chờ ({timeout_minutes} phút).",
		)

	def get_engine_status(self, project_id: UUID) -> OlapEngineStatus:
		"""Return safe engine readiness and per-project sync counters (never includes secrets)."""
		self._validate_project(project_id, allow_archived=True)
		available, unavailable_reason = self.analytic_engine.is_available()

		all_jobs = self.detection_job_repo.list_by_project(project_id) if self.detection_job_repo else []
		completed_jobs = [j for j in all_jobs if _is_completed_job(j)]

		if not self.analytic_engine.requires_sync:
			return OlapEngineStatus(
				engine_id=self.analytic_engine.engine_id,
				display_name=self.analytic_engine.display_name,
				available=available,
				unavailable_reason=unavailable_reason,
				requires_sync=False,
				total_completed_jobs=len(completed_jobs),
				synced_jobs=len(completed_jobs),
				pending_jobs=0,
				syncing_jobs=0,
				failed_jobs=0,
				total_records_synced=sum(int(j.total_records or 0) for j in completed_jobs),
				last_synced_at=max((j.completed_at or j.created_at for j in completed_jobs), default=None),
			)

		records = (
			self.olap_sync_repo.list_by_project(project_id, engine_id=self.analytic_engine.engine_id)
			if self.olap_sync_repo
			else []
		)
		by_job = {r.detection_job_id: r for r in records}

		synced_jobs = 0
		pending_jobs = 0
		syncing_jobs = 0
		failed_jobs = 0
		total_records_synced = 0
		last_synced_at: Optional[datetime] = None

		for job in completed_jobs:
			rec = by_job.get(job.job_id)
			if rec is None:
				pending_jobs += 1
				continue
			st = rec.status.value if hasattr(rec.status, "value") else str(rec.status)
			if st == OlapSyncStatus.SYNCED.value:
				synced_jobs += 1
				total_records_synced += int(rec.records_synced or 0)
				if rec.synced_at is not None and (last_synced_at is None or rec.synced_at > last_synced_at):
					last_synced_at = rec.synced_at
			elif st == OlapSyncStatus.SYNCING.value:
				syncing_jobs += 1
			elif st == OlapSyncStatus.FAILED.value:
				failed_jobs += 1
			else:
				pending_jobs += 1

		return OlapEngineStatus(
			engine_id=self.analytic_engine.engine_id,
			display_name=self.analytic_engine.display_name,
			available=available,
			unavailable_reason=unavailable_reason,
			requires_sync=True,
			total_completed_jobs=len(completed_jobs),
			synced_jobs=synced_jobs,
			pending_jobs=pending_jobs,
			syncing_jobs=syncing_jobs,
			failed_jobs=failed_jobs,
			total_records_synced=total_records_synced,
			last_synced_at=last_synced_at,
		)

	def mark_job_pending(self, job: DetectionJob) -> Optional[OlapSyncRecord]:
		"""Upsert a PENDING sync state row prior to background queue dispatch."""
		if not self.analytic_engine.requires_sync or self.olap_sync_repo is None:
			return None
		existing = self.olap_sync_repo.get_by_project_engine_job(
			job.project_id, self.analytic_engine.engine_id, job.job_id
		)
		record = OlapSyncRecord(
			project_id=job.project_id,
			engine_id=self.analytic_engine.engine_id,
			detection_job_id=job.job_id,
			status=OlapSyncStatus.PENDING,
			records_synced=existing.records_synced if existing else 0,
			source_fingerprint=_job_fingerprint(job),
			error_message=None,
			attempt_count=existing.attempt_count if existing else 0,
			synced_at=existing.synced_at if existing else None,
			updated_at=datetime.now(timezone.utc),
		)
		return self.olap_sync_repo.upsert(record)

	def sync_job(self, job: DetectionJob) -> OlapSyncRecord:
		"""Synchronize a single COMPLETED DetectionJob into the configured OLAP engine."""
		self._require_available()
		if not self.file_storage:
			raise ValueError("FileStorage is required to sync OLAP facts.")

		existing = (
			self.olap_sync_repo.get_by_project_engine_job(
				job.project_id, self.analytic_engine.engine_id, job.job_id
			)
			if self.olap_sync_repo
			else None
		)
		attempts = (existing.attempt_count if existing else 0) + 1
		now = datetime.now(timezone.utc)
		syncing_rec = OlapSyncRecord(
			project_id=job.project_id,
			engine_id=self.analytic_engine.engine_id,
			detection_job_id=job.job_id,
			status=OlapSyncStatus.SYNCING,
			records_synced=existing.records_synced if existing else 0,
			source_fingerprint=_job_fingerprint(job),
			error_message=None,
			attempt_count=attempts,
			synced_at=existing.synced_at if existing else None,
			updated_at=now,
		)
		if self.olap_sync_repo:
			self.olap_sync_repo.upsert(syncing_rec)

		try:
			self.analytic_engine.ensure_schema()
			rows_synced = int(self.analytic_engine.sync_job_facts(job, self.file_storage))
			done_at = datetime.now(timezone.utc)
			synced_rec = OlapSyncRecord(
				project_id=job.project_id,
				engine_id=self.analytic_engine.engine_id,
				detection_job_id=job.job_id,
				status=OlapSyncStatus.SYNCED,
				records_synced=rows_synced,
				source_fingerprint=_job_fingerprint(job),
				error_message=None,
				attempt_count=attempts,
				synced_at=done_at,
				updated_at=done_at,
			)
			if self.olap_sync_repo:
				return self.olap_sync_repo.upsert(synced_rec)
			return synced_rec
		except Exception as exc:
			fail_at = datetime.now(timezone.utc)
			from usfds_core.domain.schemas.storage_engine_config import sanitize_error_message

			failed_rec = OlapSyncRecord(
				project_id=job.project_id,
				engine_id=self.analytic_engine.engine_id,
				detection_job_id=job.job_id,
				status=OlapSyncStatus.FAILED,
				records_synced=0,
				source_fingerprint=_job_fingerprint(job),
				error_message=sanitize_error_message(str(exc)),
				attempt_count=attempts,
				synced_at=existing.synced_at if existing else None,
				updated_at=fail_at,
			)
			if self.olap_sync_repo:
				self.olap_sync_repo.upsert(failed_rec)
			raise

	def prepare_queue_sync(
		self,
		project_id: UUID,
		mode: str = "incremental",
		job_id: Optional[UUID] = None,
		*,
		allow_archived: bool = False,
	) -> tuple[bool, list[DetectionJob]]:
		"""Validate preconditions, select target jobs, and mark them PENDING before async queue enqueue."""
		self.validate_sync_preconditions(project_id, mode=mode, allow_archived=allow_archived)
		if not self.analytic_engine.requires_sync:
			return False, []
		norm_mode = (mode or "incremental").strip().lower()
		all_jobs = self.detection_job_repo.list_by_project(project_id) if self.detection_job_repo else []
		completed_jobs = [j for j in all_jobs if _is_completed_job(j)]

		if job_id is not None:
			matched = [j for j in completed_jobs if j.job_id == job_id]
			if not matched:
				raise LookupError(f"Completed DetectionJob '{job_id}' not found in project '{project_id}'.")
			target_jobs = matched
		elif norm_mode == "full_rebuild":
			target_jobs = completed_jobs
		else:
			existing_by_job = (
				{
					r.detection_job_id: r
					for r in self.olap_sync_repo.list_by_project(project_id, engine_id=self.analytic_engine.engine_id)
				}
				if self.olap_sync_repo
				else {}
			)
			target_jobs = []
			for job in completed_jobs:
				rec = existing_by_job.get(job.job_id)
				if rec is None:
					target_jobs.append(job)
					continue
				st = rec.status.value if hasattr(rec.status, "value") else str(rec.status)
				if st != OlapSyncStatus.SYNCED.value or (rec.source_fingerprint and rec.source_fingerprint != _job_fingerprint(job)):
					target_jobs.append(job)

		for job in target_jobs:
			self.mark_job_pending(job)
		return True, target_jobs

	def sync_project(
		self,
		project_id: UUID,
		mode: str = "incremental",
		job_id: Optional[UUID] = None,
		*,
		allow_archived: bool = False,
		skip_purge: bool = False,
	) -> OlapSyncResult:
		"""Run incremental or full_rebuild sync for a project (blocks ARCHIVED projects with 409 unless allow_archived=True)."""
		self._validate_project(project_id, allow_archived=allow_archived)
		norm_mode = (mode or "incremental").strip().lower()
		if norm_mode not in ("incremental", "full_rebuild"):
			raise ValueError(f"Unsupported OLAP sync mode '{mode}'. Expected 'incremental' or 'full_rebuild'.")

		self._require_available()

		if not self.analytic_engine.requires_sync:
			return OlapSyncResult(
				project_id=str(project_id),
				engine_id=self.analytic_engine.engine_id,
				mode=norm_mode,
				requires_sync=False,
			)

		all_jobs = self.detection_job_repo.list_by_project(project_id) if self.detection_job_repo else []
		completed_jobs = [j for j in all_jobs if _is_completed_job(j)]

		if job_id is not None:
			matched = [j for j in completed_jobs if j.job_id == job_id]
			if not matched:
				raise LookupError(f"Completed DetectionJob '{job_id}' not found in project '{project_id}'.")
			target_jobs = matched
		elif norm_mode == "full_rebuild":
			if not skip_purge:
				self.analytic_engine.ensure_schema()
				self.analytic_engine.purge_project(project_id)
				if self.olap_sync_repo:
					self.olap_sync_repo.delete_by_project(project_id, engine_id=self.analytic_engine.engine_id)
			target_jobs = completed_jobs
		else:
			existing_records = (
				self.olap_sync_repo.list_by_project(project_id, engine_id=self.analytic_engine.engine_id)
				if self.olap_sync_repo
				else []
			)
			existing_by_job = {r.detection_job_id: r for r in existing_records}
			target_jobs = []
			for job in completed_jobs:
				rec = existing_by_job.get(job.job_id)
				if rec is None:
					target_jobs.append(job)
					continue
				st = rec.status.value if hasattr(rec.status, "value") else str(rec.status)
				if st != OlapSyncStatus.SYNCED.value or (
					rec.source_fingerprint and rec.source_fingerprint != _job_fingerprint(job)
				):
					target_jobs.append(job)

		result = OlapSyncResult(
			project_id=str(project_id),
			engine_id=self.analytic_engine.engine_id,
			mode=norm_mode,
			requires_sync=True,
			jobs_targeted=len(target_jobs),
		)
		for job in target_jobs:
			try:
				rec = self.sync_job(job)
				result.jobs_synced += 1
				result.records_synced += int(rec.records_synced or 0)
			except Exception as exc:
				from usfds_core.domain.schemas.storage_engine_config import sanitize_error_message

				safe_err = sanitize_error_message(str(exc))
				logger.warning("OLAP sync failed for job %s (engine=%s): %s", job.job_id, self.analytic_engine.engine_id, safe_err)
				result.jobs_failed += 1
				result.errors.append(f"{job.job_id}: {safe_err}")
		return result
