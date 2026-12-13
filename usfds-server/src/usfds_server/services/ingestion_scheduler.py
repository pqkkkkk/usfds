"""In-server Auto-Pull scheduler (ISS-070), modelled on `RemoteTrainingPoller`.

Each tick:
- Phase 1: one short DB session atomically claims due schedules and creates their `IngestionRun` rows (commit, close).
- Phase 2: with NO DB session held, each PENDING run is enqueued as `JOB_SOURCE_INGESTION` (queue mode) or executed
  inline (sync/desktop mode).

Multiple server replicas can run this loop: `claim_due_schedules` is a compare-and-set, so one cycle is created once.
The loop only does work when `ingestion.policy.scheduler_enabled` is true (checked inside the service).
"""
import asyncio
import logging
from typing import Any, Callable, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from usfds_core.domain.entities.enums import IngestionRunStatus
from usfds_core.domain.schemas.storage_engine_config import MaintenanceStatus
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.database import SqlSystemSettingsRepository
from usfds_infra.ingestion.runner import build_source_ingestion_service, execute_ingestion_run, fail_pending_run
from usfds_infra.job_queue import JOB_SOURCE_INGESTION, QUEUE_DATA_PIPELINE
from usfds_infra.storage_engines import read_maintenance_state

logger = logging.getLogger("usfds_server.ingestion_scheduler")


class IngestionSchedulerPoller:
	"""Periodically creates and dispatches runs for due Auto-Pull schedules."""

	def __init__(
		self,
		session_factory_getter: Callable[[], Optional[sessionmaker[Session]]],
		storage_getter: Callable[[], IFileStorage],
		runtime_getter: Callable[[], tuple],
		job_queue_getter: Callable[[], Optional[Any]],
		interval_seconds: float = 30.0,
	):
		self._get_session_factory = session_factory_getter
		self._get_storage = storage_getter
		self._get_runtime = runtime_getter
		self._get_job_queue = job_queue_getter
		self.interval_seconds = max(0.5, float(interval_seconds))
		self._task: Optional[asyncio.Task[None]] = None
		self._stop_event: Optional[asyncio.Event] = None

	def poll_once(self) -> int:
		"""Run one tick. Returns the number of runs dispatched."""
		session_factory = self._get_session_factory()
		if session_factory is None:
			return 0
		storage = self._get_storage()
		cipher, registry = self._get_runtime()
		job_queue = self._get_job_queue()

		pending: List[UUID] = []
		with session_factory() as session:  # Phase 1
			m_state = read_maintenance_state(SqlSystemSettingsRepository(session))
			if m_state.status != MaintenanceStatus.IDLE:
				logger.debug("Skipping IngestionSchedulerPoller tick during Maintenance Mode (%s)", m_state.status.value)
				return 0
			service = build_source_ingestion_service(session, storage, cipher, registry, job_queue)
			runs = service.dispatch_due_schedules()
			session.commit()
			pending = [r.run_id for r in runs if r.status == IngestionRunStatus.PENDING]

		for run_id in pending:  # Phase 2: no DB session held
			try:
				if job_queue is not None:
					job_queue.enqueue(
						QUEUE_DATA_PIPELINE,
						JOB_SOURCE_INGESTION,
						{"run_id": str(run_id)},
						job_id=f"ingest-run-{run_id}",
						attempts=1,
					)
				else:
					execute_ingestion_run(session_factory, storage, cipher, registry, run_id, None)
			except Exception as exc:
				logger.error("Failed to dispatch ingestion run %s: %s", run_id, exc, exc_info=True)
				try:  # a PENDING run that was never enqueued would block its schedule until the stale timeout
					fail_pending_run(session_factory, storage, cipher, registry, run_id, f"Không thể đưa lượt nạp vào hàng đợi: {exc}")
				except Exception as inner:
					logger.error("Failed to mark ingestion run %s FAILED: %s", run_id, inner)
		return len(pending)

	async def _run_loop(self) -> None:
		assert self._stop_event is not None
		while not self._stop_event.is_set():
			try:
				await asyncio.to_thread(self.poll_once)
			except asyncio.CancelledError:
				break
			except Exception as exc:
				logger.warning("IngestionSchedulerPoller iteration error: %s", exc)
			try:
				await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
			except asyncio.TimeoutError:
				continue

	def start(self) -> None:
		if self._task is not None and not self._task.done():
			return
		self._stop_event = asyncio.Event()
		self._task = asyncio.create_task(self._run_loop(), name="usfds-ingestion-scheduler")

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
