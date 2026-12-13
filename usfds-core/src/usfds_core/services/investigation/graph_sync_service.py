"""Coordinator service for Graph Engine status and incremental/full_rebuild synchronization (ISS-066)."""
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Sequence
from uuid import UUID

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import GraphSyncStatus
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.domain.schemas.storage_engine_config import sanitize_error_message
from usfds_core.repositories.base_graph_sync_repo import IGraphSyncRepository
from usfds_core.services.investigation.graph_ports import (
	GraphEngineUnavailableError,
	GraphSyncStats,
	IGraphEngineProvider,
	IGraphFactSource,
)


def filter_completed_jobs(jobs: Sequence[DetectionJob]) -> list[DetectionJob]:
	completed: list[DetectionJob] = []
	for job in jobs:
		status = job.status.value if hasattr(job.status, "value") else str(job.status)
		if status == "COMPLETED" and job.output_path:
			completed.append(job)
	return completed


class GraphSyncService:
	"""Coordinates incremental and full_rebuild synchronization from ProjectWarehouse into an IGraphEngineProvider."""

	def __init__(
		self,
		engine: IGraphEngineProvider,
		fact_source: IGraphFactSource,
		sync_repo: IGraphSyncRepository,
	):
		self.engine = engine
		self.fact_source = fact_source
		self.sync_repo = sync_repo

	def recover_stale_syncing(self, timeout_minutes: int = 30) -> int:
		"""Transition stale SYNCING records older than `timeout_minutes` back to FAILED."""
		if not self.engine.requires_sync:
			return 0
		cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(1, int(timeout_minutes)))
		return self.sync_repo.fail_stale_syncing(
			self.engine.engine_id,
			cutoff,
			f"Tác vụ đồng bộ đồ thị bị quá thời gian chờ ({timeout_minutes} phút).",
		)

	def get_engine_status(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
	) -> dict[str, Any]:
		status = self.engine.health_check()
		completed = filter_completed_jobs(jobs)
		total_completed = len(completed)

		if not status.requires_sync:
			return {
				"engine_id": status.engine_id,
				"display_name": status.display_name,
				"requires_sync": False,
				"available": status.available,
				"unavailable_reason": status.unavailable_reason,
				"graph_name": status.graph_name,
				"sync_summary": {
					"total_completed_jobs": total_completed,
					"synced_jobs": total_completed,
					"pending_jobs": 0,
					"syncing_jobs": 0,
					"failed_jobs": 0,
					"last_synced_at": None,
					"total_nodes_synced": 0,
					"total_edges_synced": 0,
				},
			}

		records = self.sync_repo.list_by_project(project_id, engine_id=status.engine_id)
		by_job_id = {rec.detection_job_id: rec for rec in records}

		synced_jobs = 0
		pending_jobs = 0
		syncing_jobs = 0
		failed_jobs = 0
		last_synced_at: Optional[datetime] = None
		total_nodes_synced = 0
		total_edges_synced = 0

		for job in completed:
			rec = by_job_id.get(job.job_id)
			if rec is None or rec.status == GraphSyncStatus.PENDING:
				pending_jobs += 1
			elif rec.status == GraphSyncStatus.SYNCING:
				syncing_jobs += 1
			elif rec.status == GraphSyncStatus.FAILED:
				failed_jobs += 1
			elif rec.status == GraphSyncStatus.SYNCED:
				synced_jobs += 1
				total_nodes_synced = max(total_nodes_synced, int(rec.nodes_synced))
				total_edges_synced = max(total_edges_synced, int(rec.edges_synced))
				if rec.synced_at is not None and (last_synced_at is None or rec.synced_at > last_synced_at):
					last_synced_at = rec.synced_at

		return {
			"engine_id": status.engine_id,
			"display_name": status.display_name,
			"requires_sync": True,
			"available": status.available,
			"unavailable_reason": status.unavailable_reason,
			"graph_name": status.graph_name,
			"sync_summary": {
				"total_completed_jobs": total_completed,
				"synced_jobs": synced_jobs,
				"pending_jobs": pending_jobs,
				"syncing_jobs": syncing_jobs,
				"failed_jobs": failed_jobs,
				"last_synced_at": last_synced_at.isoformat() if last_synced_at else None,
				"total_nodes_synced": total_nodes_synced,
				"total_edges_synced": total_edges_synced,
			},
		}

	def mark_pending(
		self,
		project_id: UUID,
		detection_job_id: UUID,
	) -> Optional[GraphSyncRecord]:
		if not self.engine.requires_sync:
			return None
		existing = self.sync_repo.get_by_key(project_id, self.engine.engine_id, detection_job_id)
		now = datetime.now(timezone.utc)
		record = GraphSyncRecord(
			project_id=project_id,
			engine_id=self.engine.engine_id,
			detection_job_id=detection_job_id,
			status=GraphSyncStatus.PENDING,
			nodes_synced=existing.nodes_synced if existing else 0,
			edges_synced=existing.edges_synced if existing else 0,
			source_fingerprint=existing.source_fingerprint if existing else None,
			error_message=None,
			attempt_count=existing.attempt_count if existing else 0,
			synced_at=existing.synced_at if existing else None,
			created_at=existing.created_at if existing else now,
			updated_at=now,
		)
		if existing is not None:
			record.sync_id = existing.sync_id
		return self.sync_repo.upsert(record)

	def select_target_jobs(
		self,
		project_id: UUID,
		completed_jobs: Sequence[DetectionJob],
		mode: str,
		job_id: Optional[UUID] = None,
	) -> list[DetectionJob]:
		if mode not in ("incremental", "full_rebuild"):
			raise ValueError(f"Unsupported sync mode '{mode}'. Expected 'incremental' or 'full_rebuild'.")
		if job_id is not None:
			matched = [j for j in completed_jobs if j.job_id == job_id]
			if not matched:
				raise LookupError(f"Completed DetectionJob '{job_id}' not found in project '{project_id}'.")
			return matched
		if mode == "full_rebuild":
			return list(completed_jobs)
		records = self.sync_repo.list_by_project(project_id, engine_id=self.engine.engine_id)
		synced_ids = {rec.detection_job_id for rec in records if rec.status == GraphSyncStatus.SYNCED}
		return [job for job in completed_jobs if job.job_id not in synced_ids]

	def mark_jobs_syncing(
		self,
		project_id: UUID,
		target_jobs: Sequence[DetectionJob],
	) -> None:
		now = datetime.now(timezone.utc)
		for job in target_jobs:
			existing = self.sync_repo.get_by_key(project_id, self.engine.engine_id, job.job_id)
			record = GraphSyncRecord(
				project_id=project_id,
				engine_id=self.engine.engine_id,
				detection_job_id=job.job_id,
				status=GraphSyncStatus.SYNCING,
				nodes_synced=existing.nodes_synced if existing else 0,
				edges_synced=existing.edges_synced if existing else 0,
				source_fingerprint=existing.source_fingerprint if existing else None,
				error_message=None,
				attempt_count=(existing.attempt_count if existing else 0) + 1,
				synced_at=existing.synced_at if existing else None,
				created_at=existing.created_at if existing else now,
				updated_at=now,
			)
			if existing is not None:
				record.sync_id = existing.sync_id
			self.sync_repo.upsert(record)

	def mark_jobs_synced(
		self,
		project_id: UUID,
		job_results: Sequence[tuple[DetectionJob, GraphSyncStats, str]],
	) -> None:
		now = datetime.now(timezone.utc)
		for job, stats, fingerprint in job_results:
			existing = self.sync_repo.get_by_key(project_id, self.engine.engine_id, job.job_id)
			record = GraphSyncRecord(
				project_id=project_id,
				engine_id=self.engine.engine_id,
				detection_job_id=job.job_id,
				status=GraphSyncStatus.SYNCED,
				nodes_synced=int(stats.nodes_synced),
				edges_synced=int(stats.edges_synced),
				source_fingerprint=fingerprint or (existing.source_fingerprint if existing else None),
				error_message=None,
				attempt_count=existing.attempt_count if existing else 1,
				synced_at=now,
				created_at=existing.created_at if existing else now,
				updated_at=now,
			)
			if existing is not None:
				record.sync_id = existing.sync_id
			self.sync_repo.upsert(record)

	def mark_jobs_failed(
		self,
		project_id: UUID,
		target_jobs: Sequence[DetectionJob],
		error_message: str,
	) -> None:
		now = datetime.now(timezone.utc)
		for job in target_jobs:
			existing = self.sync_repo.get_by_key(project_id, self.engine.engine_id, job.job_id)
			record = GraphSyncRecord(
				project_id=project_id,
				engine_id=self.engine.engine_id,
				detection_job_id=job.job_id,
				status=GraphSyncStatus.FAILED,
				nodes_synced=existing.nodes_synced if existing else 0,
				edges_synced=existing.edges_synced if existing else 0,
				source_fingerprint=existing.source_fingerprint if existing else None,
				error_message=sanitize_error_message(error_message),
				attempt_count=existing.attempt_count if existing else 1,
				synced_at=existing.synced_at if existing else None,
				created_at=existing.created_at if existing else now,
				updated_at=now,
			)
			if existing is not None:
				record.sync_id = existing.sync_id
			self.sync_repo.upsert(record)

	@staticmethod
	def execute_sync_io(
		engine: IGraphEngineProvider,
		fact_source: IGraphFactSource,
		project_id: UUID,
		completed_jobs: Sequence[DetectionJob],
		mode: str,
		target_jobs: Sequence[DetectionJob],
		*,
		skip_purge: bool = False,
	) -> tuple[list[tuple[DetectionJob, GraphSyncStats, str]], int, int]:
		"""Pure Phase-2 I/O helper (no DB session): sync warehouse facts + push per-job batches to external graph engine."""
		ok, reason = engine.is_available()
		if not ok:
			raise GraphEngineUnavailableError(
				reason or f"Graph engine '{engine.engine_id}' is currently unavailable."
			)

		engine.ensure_schema()
		if completed_jobs:
			fact_source.sync_missing_jobs(completed_jobs)

		if mode == "full_rebuild" and not skip_purge:
			engine.purge_project(project_id)

		if not completed_jobs:
			return [], 0, 0

		jobs_to_sync = list(target_jobs) if target_jobs else list(completed_jobs)
		results: list[tuple[DetectionJob, GraphSyncStats, str]] = []
		total_nodes = 0
		total_edges = 0
		for target in jobs_to_sync:
			batch = fact_source.extract_sync_batch(project_id, completed_jobs, target_job_id=target.job_id)
			stats = engine.sync_batch(batch)
			results.append((target, stats, batch.source_fingerprint))
			total_nodes += stats.nodes_synced
			total_edges += stats.edges_synced
		return results, total_nodes, total_edges

	def sync_project(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		mode: str = "incremental",
		job_id: Optional[UUID] = None,
	) -> dict[str, Any]:
		if mode not in ("incremental", "full_rebuild"):
			raise ValueError(f"Unsupported sync mode '{mode}'. Expected 'incremental' or 'full_rebuild'.")

		ok, reason = self.engine.is_available()
		if not ok:
			raise GraphEngineUnavailableError(
				reason or f"Graph engine '{self.engine.engine_id}' is currently unavailable."
			)

		if not self.engine.requires_sync:
			return {
				"engine_id": self.engine.engine_id,
				"mode": mode,
				"queued": False,
				"skipped": True,
				"synced_jobs": 0,
				"nodes_synced": 0,
				"edges_synced": 0,
				"message": f"Graph engine '{self.engine.display_name}' builds graphs on demand and does not require sync.",
			}

		completed_jobs = filter_completed_jobs(jobs)
		target_jobs = self.select_target_jobs(project_id, completed_jobs, mode=mode, job_id=job_id)

		if mode == "incremental" and not target_jobs:
			return {
				"engine_id": self.engine.engine_id,
				"mode": mode,
				"queued": False,
				"skipped": False,
				"synced_jobs": 0,
				"nodes_synced": 0,
				"edges_synced": 0,
				"message": "Tất cả tác vụ phát hiện đã được đồng bộ vào đồ thị.",
			}

		if mode == "full_rebuild" and not completed_jobs:
			self.engine.ensure_schema()
			self.engine.purge_project(project_id)
			self.sync_repo.delete_by_project(project_id, engine_id=self.engine.engine_id)
			return {
				"engine_id": self.engine.engine_id,
				"mode": mode,
				"queued": False,
				"skipped": False,
				"synced_jobs": 0,
				"nodes_synced": 0,
				"edges_synced": 0,
				"message": "Đã xóa dữ liệu đồ thị của dự án (chưa có tác vụ phát hiện hoàn tất).",
			}

		self.mark_jobs_syncing(project_id, target_jobs)
		try:
			job_results, nodes_synced, edges_synced = self.execute_sync_io(
				engine=self.engine,
				fact_source=self.fact_source,
				project_id=project_id,
				completed_jobs=completed_jobs,
				mode=mode,
				target_jobs=target_jobs,
			)
		except Exception as exc:
			self.mark_jobs_failed(project_id, target_jobs, str(exc))
			raise

		self.mark_jobs_synced(project_id, job_results)
		return {
			"engine_id": self.engine.engine_id,
			"mode": mode,
			"queued": False,
			"skipped": False,
			"synced_jobs": len(job_results),
			"nodes_synced": nodes_synced,
			"edges_synced": edges_synced,
			"message": f"Đã đồng bộ {len(job_results)} tác vụ vào {self.engine.display_name}.",
		}
