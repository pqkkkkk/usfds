"""In-server background poller for remote training runs (ISS-009).

Runs as a lightweight asyncio.Task inside FastAPI lifespan so remote compute
providers work without requiring usfds-worker or BullMQ.

DB connection pool hygiene:
- Phase 1: open a short `session_scope` to list RUNNING runs with `external_job_id`,
  copy lightweight metadata tuples, then close the session (returning the connection to the pool).
- Phase 2: call `provider.poll()` over the network with NO DB session held.
- Phase 3: only when a terminal status is returned, open a second short `session_scope`
  to apply the atomic, idempotent state transition and register ModelVersion.
"""
import asyncio
from datetime import datetime, timezone
import logging
import threading
from typing import Callable, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from usfds_core.domain.entities.enums import TrainingRunStatus
from usfds_core.domain.schemas.training_payload import RemoteTrainingJobSpec
from usfds_core.services.training.dispatchers.local_dispatcher import SynchronousRunDispatcher
from usfds_core.services.training.providers.base_provider import RemoteProviderRegistry
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.database import (
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteModelRepository,
	SqliteModelVersionRepository,
	SqliteTrainingRunRepository,
	session_scope,
)

logger = logging.getLogger("usfds_server.remote_poller")

_active_poller: Optional["RemoteTrainingPoller"] = None


def set_active_remote_poller(poller: Optional["RemoteTrainingPoller"]) -> None:
	global _active_poller
	_active_poller = poller


def notify_remote_poller() -> None:
	"""Wake the active RemoteTrainingPoller immediately after a PENDING remote run is committed."""
	if _active_poller is not None:
		_active_poller.wake()


class RemoteTrainingPoller:
	"""Periodically submits PENDING remote runs and polls RUNNING remote TrainingRuns without usfds-worker."""

	def __init__(
		self,
		session_factory_getter: Callable[[], Optional[sessionmaker[Session]]],
		provider_registry_getter: Callable[[], Optional[RemoteProviderRegistry]],
		interval_seconds: float = 15.0,
		poll_timeout_seconds: float = 5.0,
		storage_getter: Optional[Callable[[], Optional[IFileStorage]]] = None,
	):
		self._get_session_factory = session_factory_getter
		self._get_provider_registry = provider_registry_getter
		self._get_storage = storage_getter
		self.interval_seconds = max(0.5, float(interval_seconds))
		self.poll_timeout_seconds = max(0.5, float(poll_timeout_seconds))
		self._task: Optional[asyncio.Task[None]] = None
		self._submit_task: Optional[asyncio.Task[None]] = None
		self._stop_event: Optional[asyncio.Event] = None
		self._wake_event: Optional[asyncio.Event] = None
		self._loop: Optional[asyncio.AbstractEventLoop] = None
		self._submitting_lock = threading.Lock()
		self._submitting_run_ids: Set[UUID] = set()

	def wake(self) -> None:
		if self._loop is not None and self._wake_event is not None:
			try:
				self._loop.call_soon_threadsafe(self._wake_event.set)
			except RuntimeError:
				pass

	def submit_pending_once(self) -> int:
		"""Submit PENDING remote runs whose external_job_id is NULL. Returns count attempted."""
		session_factory = self._get_session_factory()
		registry = self._get_provider_registry()
		storage = self._get_storage() if self._get_storage is not None else None
		if session_factory is None or registry is None or storage is None:
			return 0

		# Phase 1: short read-only session to snapshot PENDING remote runs and claim them in-memory
		targets: List[Tuple[UUID, str, str]] = []
		with session_scope(session_factory) as session:
			pending_runs = SqliteTrainingRunRepository(session).list_pending_remote_runs()
			for run in pending_runs:
				meta = run.compute_metadata if isinstance(run.compute_metadata, dict) else {}
				provider_id = meta.get("provider") or run.compute_target
				spec_path = meta.get("spec_storage_path")
				if not provider_id or not spec_path:
					continue
				with self._submitting_lock:
					if run.run_id in self._submitting_run_ids:
						continue
					self._submitting_run_ids.add(run.run_id)
				targets.append((run.run_id, str(provider_id), str(spec_path)))

		if not targets:
			return 0

		attempted = 0
		for run_id, provider_id, spec_path in targets:
			external_job_id: Optional[str] = None
			error_message: Optional[str] = None
			meta_updates: dict = {}
			try:
				provider = registry.get(provider_id)
				if provider is None:
					raise ValueError(f"Remote compute provider '{provider_id}' is not registered.")
				# Phase 2: fetch spec & call provider.submit() with NO DB session held
				raw_spec = storage.read_bytes(spec_path)
				job_spec = RemoteTrainingJobSpec.model_validate_json(raw_spec.decode("utf-8"))
				if not job_spec.metadata.get("spec_get_url"):
					gen_url = getattr(storage, "generate_presigned_download_url", None)
					if callable(gen_url):
						resolved_url = gen_url(spec_path, expires_in=14400)
						if resolved_url:
							job_spec.metadata["spec_get_url"] = str(resolved_url)
				external_job_id = provider.submit(job_spec)
				for key in ("effective_resource_tier", "gpu_fallback_reason"):
					if key in job_spec.metadata:
						meta_updates[key] = job_spec.metadata[key]
				attempted += 1
			except Exception as exc:
				attempted += 1
				error_message = str(exc) or type(exc).__name__
				logger.warning(
					"Async remote submit failed for run %s (provider=%s): %s",
					run_id,
					provider_id,
					error_message,
				)
			finally:
				with self._submitting_lock:
					self._submitting_run_ids.discard(run_id)

			# Phase 3: short transactional write session to record RUNNING or FAILED
			try:
				with session_scope(session_factory) as session:
					repo = SqliteTrainingRunRepository(session)
					run = repo.get_by_id_for_update(run_id)
					if run is None or run.status != TrainingRunStatus.PENDING or run.external_job_id is not None:
						continue
					meta = dict(run.compute_metadata) if isinstance(run.compute_metadata, dict) else {}
					if external_job_id is not None:
						run.status = TrainingRunStatus.RUNNING
						run.external_job_id = external_job_id
						run.started_at = datetime.now(timezone.utc)
						meta.update(meta_updates)
						meta["submission_state"] = "SUBMITTED"
						run.compute_metadata = meta
					else:
						run.status = TrainingRunStatus.FAILED
						run.error_message = error_message
						run.completed_at = datetime.now(timezone.utc)
						meta["submission_state"] = "FAILED"
						run.compute_metadata = meta
					repo.save(run)
			except Exception as exc:
				logger.error(
					"Failed to persist async submit result for run %s: %s",
					run_id,
					exc,
					exc_info=True,
				)

		return attempted

	def poll_once(self) -> int:
		"""Run a single poll pass across all active remote runs. Returns number of runs polled."""
		session_factory = self._get_session_factory()
		registry = self._get_provider_registry()
		if session_factory is None or registry is None:
			return 0

		# Phase 1: short read-only session to snapshot active remote runs
		pending_targets: List[Tuple[UUID, str, str]] = []
		with session_scope(session_factory) as session:
			active_runs = SqliteTrainingRunRepository(session).list_active_remote_runs()
			for run in active_runs:
				if not run.external_job_id:
					continue
				provider_id = None
				if isinstance(run.compute_metadata, dict):
					provider_id = run.compute_metadata.get("provider")
				provider_id = provider_id or run.compute_target
				if provider_id:
					pending_targets.append((run.run_id, run.external_job_id, str(provider_id)))

		if not pending_targets:
			return 0

		polled_count = 0
		for run_id, external_job_id, provider_id in pending_targets:
			provider = registry.get(provider_id)
			if provider is None:
				continue

			# Phase 2: network poll with NO DB session held
			try:
				remote_status = provider.poll(
					external_job_id,
					timeout_seconds=self.poll_timeout_seconds,
				)
				polled_count += 1
			except Exception as exc:
				logger.warning(
					"Remote poll failed for run %s (provider=%s, external_job_id=%s): %s",
					run_id,
					provider_id,
					external_job_id,
					exc,
				)
				continue

			if remote_status.state in ("PENDING", "RUNNING"):
				continue

			# Phase 3: short transactional write session to apply terminal status atomically
			try:
				with session_scope(session_factory) as session:
					service = TrainingOrchestrationService(
						dispatcher=SynchronousRunDispatcher(executor_func=lambda _p: None),
						training_run_repo=SqliteTrainingRunRepository(session),
						model_version_repo=SqliteModelVersionRepository(session),
						model_repo=SqliteModelRepository(session),
						dataset_artifact_repo=SqliteDatasetArtifactRepository(session),
						dataset_repo=SqliteDatasetRepository(session),
						provider_registry=registry,
					)
					service.apply_remote_status(run_id, remote_status)
			except Exception as exc:
				logger.error(
					"Failed to persist remote training status for run %s: %s",
					run_id,
					exc,
					exc_info=True,
				)

		return polled_count

	async def _run_submit_loop(self) -> None:
		assert self._stop_event is not None and self._wake_event is not None
		while not self._stop_event.is_set():
			self._wake_event.clear()
			try:
				await asyncio.to_thread(self.submit_pending_once)
			except asyncio.CancelledError:
				break
			except Exception as exc:
				logger.warning("RemoteTrainingPoller submit iteration error: %s", exc)
			if self._stop_event.is_set():
				break
			wait_stop = asyncio.create_task(self._stop_event.wait())
			wait_wake = asyncio.create_task(self._wake_event.wait())
			try:
				done, pending = await asyncio.wait(
					{wait_stop, wait_wake},
					timeout=self.interval_seconds,
					return_when=asyncio.FIRST_COMPLETED,
				)
				for task in pending:
					task.cancel()
			except asyncio.CancelledError:
				wait_stop.cancel()
				wait_wake.cancel()
				break

	async def _run_loop(self) -> None:
		assert self._stop_event is not None
		while not self._stop_event.is_set():
			try:
				await asyncio.to_thread(self.poll_once)
			except asyncio.CancelledError:
				break
			except Exception as exc:
				logger.warning("RemoteTrainingPoller iteration error: %s", exc)
			try:
				await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
			except asyncio.TimeoutError:
				continue

	def start(self) -> None:
		if self._task is not None and not self._task.done():
			return
		self._loop = asyncio.get_running_loop()
		self._stop_event = asyncio.Event()
		self._wake_event = asyncio.Event()
		self._task = asyncio.create_task(self._run_loop(), name="usfds-remote-training-poller")
		self._submit_task = asyncio.create_task(self._run_submit_loop(), name="usfds-remote-training-submitter")

	async def stop(self) -> None:
		if self._stop_event is not None:
			self._stop_event.set()
		for t in (self._submit_task, self._task):
			if t is not None:
				t.cancel()
				try:
					await t
				except asyncio.CancelledError:
					pass
		self._submit_task = None
		self._task = None
		self._wake_event = None
		self._loop = None
