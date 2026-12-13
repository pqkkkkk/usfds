"""In-server StorageMigrationPoller coordinating Maintenance Mode drain, backfill & atomic cutover (ISS-074, INV-008)."""
import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Callable, List, Optional
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from usfds_core.domain.entities.enums import DetectionJobStatus, OlapSyncStatus
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.schemas.storage_engine_config import (
	GraphStorageSettings,
	MaintenanceStatus,
	OlapStorageSettings,
	StorageEngineDomain,
	sanitize_error_message,
)
from usfds_core.services.investigation.graph_sync_service import GraphSyncService, filter_completed_jobs
from usfds_core.services.system import (
	MigrationDispatchPlan,
	StorageEngineConfigService,
	StorageMigrationService,
)
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.database import (
	SqlGraphSyncRepository,
	SqlOlapSyncRepository,
	SqlSystemSettingsRepository,
	SqliteDetectionJobRepository,
	SqliteProjectRepository,
	session_scope,
)
from usfds_infra.graph import build_graph_engine_registry
from usfds_infra.job_queue import JOB_GRAPH_SYNC, JOB_OLAP_SYNC, QUEUE_ANALYTICS
from usfds_infra.storage_engines import SqlActiveWorkloadInspector
from usfds_server.providers.storage_engines import (
	build_storage_engine_cipher,
	build_storage_engine_runtime_resolver,
)

logger = logging.getLogger("usfds_server.migration_poller")


def build_migration_services(
	session: Session,
	storage: Optional[IFileStorage],
) -> tuple[StorageEngineConfigService, StorageMigrationService]:
	cipher = build_storage_engine_cipher()
	resolver = build_storage_engine_runtime_resolver(storage)
	settings_repo = SqlSystemSettingsRepository(session)
	cfg_svc = StorageEngineConfigService(
		settings_repo=settings_repo,
		runtime_resolver=resolver,
		secret_cipher=cipher,
	)
	mig_svc = StorageMigrationService(
		config_service=cfg_svc,
		settings_repo=settings_repo,
		runtime_resolver=resolver,
		secret_cipher=cipher,
		olap_sync_repo=SqlOlapSyncRepository(session),
		graph_sync_repo=SqlGraphSyncRepository(session),
		project_repo=SqliteProjectRepository(session),
		detection_job_repo=SqliteDetectionJobRepository(session),
		workload_inspector=SqlActiveWorkloadInspector(session),
	)
	return cfg_svc, mig_svc


def _run_inline_olap_job_sync(
	session_factory: sessionmaker[Session],
	storage: IFileStorage,
	engine: Any,
	project_id: UUID,
	job_id: UUID,
) -> None:
	"""Sync a single DetectionJob in-process (for dispatch_backend='sync') using strict 3-phase DB hygiene."""
	with session_factory() as s:
		job = SqliteDetectionJobRepository(s).get_by_id(job_id)
		if job is None:
			raise LookupError(f"DetectionJob '{job_id}' not found.")
		sync_repo = SqlOlapSyncRepository(s)
		prev = sync_repo.get_by_project_engine_job(project_id, engine.engine_id, job_id)
		now = datetime.now(timezone.utc)
		attempts = (prev.attempt_count if prev else 0) + 1
		sync_repo.upsert(
			OlapSyncRecord(
				project_id=project_id,
				engine_id=engine.engine_id,
				detection_job_id=job_id,
				status=OlapSyncStatus.SYNCING,
				records_synced=prev.records_synced if prev else 0,
				source_fingerprint=str(job.output_path or ""),
				error_message=None,
				attempt_count=attempts,
				synced_at=prev.synced_at if prev else None,
				created_at=prev.created_at if prev else now,
				updated_at=now,
			)
		)
		s.commit()

	err_msg: Optional[str] = None
	rows_synced = 0
	try:
		engine.ensure_schema()
		rows_synced = int(engine.sync_job_facts(job, storage))
	except Exception as exc:
		err_msg = sanitize_error_message(str(exc))

	with session_factory() as s:
		done_at = datetime.now(timezone.utc)
		sync_repo = SqlOlapSyncRepository(s)
		sync_repo.upsert(
			OlapSyncRecord(
				project_id=project_id,
				engine_id=engine.engine_id,
				detection_job_id=job_id,
				status=OlapSyncStatus.SYNCED if err_msg is None else OlapSyncStatus.FAILED,
				records_synced=rows_synced if err_msg is None else 0,
				source_fingerprint=str(job.output_path or ""),
				error_message=err_msg,
				attempt_count=attempts,
				synced_at=done_at if err_msg is None else None,
				updated_at=done_at,
			)
		)
		s.commit()


def _run_inline_graph_job_sync(
	session_factory: sessionmaker[Session],
	storage: IFileStorage,
	engine: Any,
	fact_source: Any,
	project_id: UUID,
	job_id: UUID,
) -> None:
	"""Sync a single DetectionJob into graph engine in-process (for dispatch_backend='sync') using 3-phase hygiene."""
	with session_factory() as s:
		jobs = SqliteDetectionJobRepository(s).list_by_project(project_id)
		completed = filter_completed_jobs(jobs)
		sync_svc = GraphSyncService(
			engine=engine,
			fact_source=fact_source,
			sync_repo=SqlGraphSyncRepository(s),
		)
		targets = sync_svc.select_target_jobs(project_id, completed, mode="incremental", job_id=job_id)
		if not targets:
			return
		sync_svc.mark_jobs_syncing(project_id, targets)
		s.commit()

	try:
		job_results, _nodes, _edges = GraphSyncService.execute_sync_io(
			engine=engine,
			fact_source=fact_source,
			project_id=project_id,
			completed_jobs=completed,
			mode="incremental",
			target_jobs=targets,
			skip_purge=True,
		)
	except Exception as exc:
		with session_factory() as s:
			GraphSyncService(
				engine=engine,
				fact_source=fact_source,
				sync_repo=SqlGraphSyncRepository(s),
			).mark_jobs_failed(project_id, targets, sanitize_error_message(str(exc)))
			s.commit()
		return

	with session_factory() as s:
		GraphSyncService(
			engine=engine,
			fact_source=fact_source,
			sync_repo=SqlGraphSyncRepository(s),
		).mark_jobs_synced(project_id, job_results)
		s.commit()


def dispatch_migration_jobs(
	session_factory: sessionmaker[Session],
	storage: IFileStorage,
	job_queue: Optional[Any],
	dispatch_backend: str,
	plan: MigrationDispatchPlan,
	*,
	is_retry: bool = False,
) -> int:
	"""Phase 2 (no DB session open): purge once if full_rebuild & dispatch 1 sync task per DetectionJob."""
	state = plan.state
	if state.domain is None or not state.target_engine_id or not state.staged_config or not plan.jobs:
		return 0

	resolver = build_storage_engine_runtime_resolver(storage)
	backend = (dispatch_backend or "sync").strip().lower()
	is_olap = state.domain == StorageEngineDomain.OLAP
	target_engine_id = state.target_engine_id

	# Resolve staged target engine for purge (full_rebuild) or inline execution
	target_olap_engine = None
	target_graph_engine = None
	target_fact_source = None
	try:
		if is_olap:
			eff_olap = OlapStorageSettings.model_validate(state.staged_config)
			target_olap_engine = resolver.build_olap_registry(eff_olap).resolve(target_engine_id)
		else:
			eff_graph = GraphStorageSettings.model_validate(state.staged_config)
			eff_age_url = resolver.resolve_age_db_url(eff_graph)
			reg, fact_source = build_graph_engine_registry(
				file_storage=storage,
				age_db_url=eff_age_url,
				fallback_db_url=resolver._primary_db_url,
				age_graph_name=eff_graph.apache_age.graph_name,
				graph_sync_batch_size=eff_graph.sync_batch_size,
				cache_max_entries=eff_graph.cache_max_entries,
				cache_ttl_seconds=eff_graph.cache_ttl_seconds,
				buffer_pool_mb=eff_graph.buffer_pool_mb,
				super_node_degree_threshold=eff_graph.super_node_degree,
			)
			target_graph_engine = reg.resolve(target_engine_id)
			target_fact_source = fact_source

		if state.sync_mode == "full_rebuild" and not state.purge_completed:
			unique_projects = list(
				dict.fromkeys(
					(UUID(ref["project_id"]) for ref in state.target_job_refs)
					if state.target_job_refs
					else (pid for pid, _jid in plan.jobs)
				)
			)
			if is_olap and target_olap_engine is not None:
				target_olap_engine.ensure_schema()
				for pid in unique_projects:
					target_olap_engine.purge_project(pid)
			elif target_graph_engine is not None:
				target_graph_engine.ensure_schema()
				for pid in unique_projects:
					target_graph_engine.purge_project(pid)
			with session_scope(session_factory) as s:
				_cfg, mig_svc = build_migration_services(s, storage)
				mig_svc.mark_purge_completed(expected_migration_id=state.migration_id)
	except Exception as exc:
		logger.error("Storage migration Phase 2 setup/purge failed: %s", exc, exc_info=True)
		with session_scope(session_factory) as s:
			_cfg, mig_svc = build_migration_services(s, storage)
			mig_svc.fail_migration(sanitize_error_message(str(exc)), expected_migration_id=state.migration_id)
		return 0

	dispatched = 0
	for pid, jid in plan.jobs:
		try:
			if backend == "queue" and job_queue is not None:
				job_name = JOB_OLAP_SYNC if is_olap else JOB_GRAPH_SYNC
				bullmq_id = (
					f"mig-{state.migration_id}-{jid}-r-{uuid4().hex[:8]}"
					if is_retry
					else f"mig-{state.migration_id}-{jid}"
				)
				job_queue.enqueue(
					QUEUE_ANALYTICS,
					job_name,
					{
						"project_id": str(pid),
						"mode": state.sync_mode,
						"job_id": str(jid),
						"engine_id": target_engine_id,
						"use_staged_config": True,
						"allow_archived": bool(state.include_archived),
						"skip_purge": True,
						"migration_id": state.migration_id,
					},
					job_id=bullmq_id,
					attempts=1,
				)
				dispatched += 1
			else:
				if is_olap and target_olap_engine is not None:
					_run_inline_olap_job_sync(session_factory, storage, target_olap_engine, pid, jid)
				elif target_graph_engine is not None and target_fact_source is not None:
					_run_inline_graph_job_sync(session_factory, storage, target_graph_engine, target_fact_source, pid, jid)
				dispatched += 1
		except Exception as exc:
			logger.error("Failed to dispatch migration job %s/%s: %s", pid, jid, exc, exc_info=True)
			with session_scope(session_factory) as s:
				_cfg, mig_svc = build_migration_services(s, storage)
				mig_svc.fail_migration(
					sanitize_error_message(f"Không thể điều phối tác vụ đồng bộ {jid}: {exc}"),
					expected_migration_id=state.migration_id,
				)
			return dispatched
	return dispatched


class StorageMigrationPoller:
	"""Periodically drives Maintenance Mode drain -> per-job fan-out -> reconciliation -> cutover."""

	def __init__(
		self,
		session_factory_getter: Callable[[], Optional[sessionmaker[Session]]],
		storage_getter: Callable[[], Optional[IFileStorage]],
		job_queue_getter: Callable[[], Optional[Any]],
		dispatch_backend_getter: Callable[[], str],
		interval_seconds: float = 3.0,
	) -> None:
		self._get_session_factory = session_factory_getter
		self._get_storage = storage_getter
		self._get_job_queue = job_queue_getter
		self._get_dispatch_backend = dispatch_backend_getter
		self.interval_seconds = max(0.5, float(interval_seconds))
		self._task: Optional[asyncio.Task[None]] = None
		self._stop_event: Optional[asyncio.Event] = None

	def poll_once(self) -> int:
		session_factory = self._get_session_factory()
		storage = self._get_storage()
		if session_factory is None or storage is None:
			return 0

		dispatch_plan: Optional[MigrationDispatchPlan] = None
		should_reconcile = False

		# Phase 1: short DB session
		with session_scope(session_factory) as session:
			cfg_svc, mig_svc = build_migration_services(session, storage)
			state = cfg_svc.get_maintenance_state()
			if state.status in (MaintenanceStatus.IDLE, MaintenanceStatus.FAILED):
				return 0
			if state.status == MaintenanceStatus.DRAINING:
				dispatch_plan = mig_svc.evaluate_drain_and_plan()
				if dispatch_plan.action != "DISPATCH":
					return 0
				should_reconcile = True
			elif state.status == MaintenanceStatus.MIGRATING:
				should_reconcile = True

		# Phase 2: no DB session held
		dispatched = 0
		if dispatch_plan is not None and dispatch_plan.action == "DISPATCH":
			dispatched = dispatch_migration_jobs(
				session_factory,
				storage,
				self._get_job_queue(),
				self._get_dispatch_backend(),
				dispatch_plan,
				is_retry=False,
			)

		# Phase 3: short DB session to reconcile progress & promote atomically when finished
		if should_reconcile:
			with session_scope(session_factory) as session:
				_cfg, mig_svc = build_migration_services(session, storage)
				mig_svc.reconcile_migrating_progress()

		return dispatched

	async def _run_loop(self) -> None:
		assert self._stop_event is not None
		while not self._stop_event.is_set():
			try:
				await asyncio.to_thread(self.poll_once)
			except asyncio.CancelledError:
				break
			except Exception as exc:
				logger.warning("StorageMigrationPoller iteration error: %s", exc)
			try:
				await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
			except asyncio.TimeoutError:
				continue

	def start(self) -> None:
		if self._task is not None and not self._task.done():
			return
		self._stop_event = asyncio.Event()
		self._task = asyncio.create_task(self._run_loop(), name="usfds-storage-migration-poller")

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
