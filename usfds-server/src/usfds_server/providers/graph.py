"""FastAPI dependency providers for the pluggable Graph Engine & Graph Sync pipeline (ISS-066)."""
import logging
import threading
from typing import Any, Callable, Optional
from uuid import uuid4

from fastapi import Depends, HTTPException

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.services.investigation.graph_ports import (
	GraphEngineRegistry,
	GraphEngineUnavailableError,
	IGraphEngineProvider,
	IGraphFactSource,
)
from usfds_core.services.investigation.graph_sync_service import GraphSyncService
from usfds_core.services.investigation.network_graph import NetworkGraphService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.database import SqlGraphSyncRepository, SqliteDetectionJobRepository
from usfds_infra.graph import DuckDBGraphFactSource, build_graph_engine_registry
from usfds_infra.job_queue import JOB_GRAPH_SYNC, QUEUE_ANALYTICS
from usfds_server.config import settings
from usfds_server.dependencies import get_job_queue, get_storage
from usfds_server.providers.repos import get_graph_sync_repo

from usfds_server.providers.storage_engines import (
	build_storage_engine_runtime_resolver,
	load_server_graph_settings,
)

logger = logging.getLogger(__name__)

_REGISTRY_LOCK = threading.Lock()
_CACHED_KEY: tuple[Any, ...] | None = None
_CACHED_PAIR: tuple[GraphEngineRegistry, DuckDBGraphFactSource] | None = None


def _registry_cache_key(
	storage: IFileStorage,
	eff_settings: Any,
	resolved_age_db_url: Optional[str],
) -> tuple[Any, ...]:
	storage_loc = str(getattr(storage, "base_dir", getattr(storage, "bucket", id(storage))))
	return (
		type(storage).__name__,
		storage_loc,
		resolved_age_db_url,
		settings.db_url,
		eff_settings.apache_age.graph_name,
		eff_settings.sync_batch_size,
		eff_settings.cache_max_entries,
		eff_settings.cache_ttl_seconds,
		eff_settings.buffer_pool_mb,
		eff_settings.super_node_degree,
	)


def _get_registry_and_fact_source(
	storage: IFileStorage,
) -> tuple[GraphEngineRegistry, DuckDBGraphFactSource]:
	global _CACHED_KEY, _CACHED_PAIR
	eff = load_server_graph_settings(storage)
	resolver = build_storage_engine_runtime_resolver(storage)
	effective_age_url = resolver.resolve_age_db_url(eff)
	key = _registry_cache_key(storage, eff, effective_age_url)
	with _REGISTRY_LOCK:
		if _CACHED_PAIR is None or _CACHED_KEY != key:
			_CACHED_PAIR = build_graph_engine_registry(
				file_storage=storage,
				age_db_url=effective_age_url,
				fallback_db_url=settings.db_url,
				age_graph_name=eff.apache_age.graph_name,
				graph_sync_batch_size=eff.sync_batch_size,
				cache_max_entries=eff.cache_max_entries,
				cache_ttl_seconds=eff.cache_ttl_seconds,
				buffer_pool_mb=eff.buffer_pool_mb,
				super_node_degree_threshold=eff.super_node_degree,
			)
			_CACHED_KEY = key
		return _CACHED_PAIR


def get_graph_engine_registry(
	storage: IFileStorage = Depends(get_storage),
) -> GraphEngineRegistry:
	registry, _ = _get_registry_and_fact_source(storage)
	return registry


def get_graph_fact_source(
	storage: IFileStorage = Depends(get_storage),
) -> DuckDBGraphFactSource:
	_, fact_source = _get_registry_and_fact_source(storage)
	return fact_source


def get_active_graph_engine(
	registry: GraphEngineRegistry = Depends(get_graph_engine_registry),
) -> IGraphEngineProvider:
	eff = load_server_graph_settings(None)
	engine_id = (eff.active_engine_id or "ladybug").strip().lower()
	try:
		return registry.resolve(engine_id)
	except ValueError as exc:
		raise HTTPException(503, str(exc)) from exc


def get_network_graph_service(
	engine: IGraphEngineProvider = Depends(get_active_graph_engine),
	fact_source: IGraphFactSource = Depends(get_graph_fact_source),
) -> NetworkGraphService:
	eff = load_server_graph_settings(None)
	return NetworkGraphService(
		engine=engine,
		fact_source=fact_source,
		super_node_degree_threshold=eff.super_node_degree,
	)


def get_graph_sync_service(
	engine: IGraphEngineProvider = Depends(get_active_graph_engine),
	fact_source: IGraphFactSource = Depends(get_graph_fact_source),
	sync_repo: SqlGraphSyncRepository = Depends(get_graph_sync_repo),
) -> GraphSyncService:
	return GraphSyncService(
		engine=engine,
		fact_source=fact_source,
		sync_repo=sync_repo,
	)


def build_graph_sync_trigger(
	storage: IFileStorage,
	detection_job_repo: SqliteDetectionJobRepository,
	sync_repo: SqlGraphSyncRepository,
	engine_override: Optional[IGraphEngineProvider] = None,
) -> Callable[[DetectionJob], None]:
	"""Build a non-blocking post-inference callback that triggers graph sync when active engine requires_sync."""
	def _trigger(job: DetectionJob) -> None:
		eff = load_server_graph_settings(storage)
		if not eff.sync_auto:
			return
		registry, fact_source = _get_registry_and_fact_source(storage)
		engine = engine_override or registry.get((eff.active_engine_id or "ladybug").strip().lower())
		if engine is None or not engine.requires_sync:
			return

		sync_service = GraphSyncService(engine=engine, fact_source=fact_source, sync_repo=sync_repo)
		sync_service.mark_pending(job.project_id, job.job_id)

		if settings.dispatch_backend == "queue":
			try:
				queue = get_job_queue()
				queue.enqueue(
					QUEUE_ANALYTICS,
					JOB_GRAPH_SYNC,
					{
						"project_id": str(job.project_id),
						"mode": "incremental",
						"job_id": str(job.job_id),
						"engine_id": engine.engine_id,
					},
					job_id=f"graph-sync-{uuid4().hex}",
					attempts=3,
				)
			except Exception as exc:
				logger.warning(f"Failed to enqueue graph sync for job {job.job_id}: {exc}")
			return

		# Sync mode: execute in-process best-effort without ever failing the DetectionJob
		try:
			all_jobs = detection_job_repo.list_by_project(job.project_id)
			sync_service.sync_project(job.project_id, all_jobs, mode="incremental", job_id=job.job_id)
		except Exception as exc:
			logger.warning(f"In-process graph sync failed for job {job.job_id}: {exc}")

	return _trigger
