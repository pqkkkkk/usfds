import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
import signal
import sys
from typing import Any, Callable, Dict, Set
from uuid import UUID, uuid4

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from usfds_core.domain.entities.enums import (
	DetectionJobStatus,
	FeedbackJobStatus,
	GraphSyncStatus,
	IngestionRunStatus,
	OlapSyncStatus,
	TrainingRunStatus,
)
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.storage_engine_config import sanitize_error_message
from usfds_infra.analytics import ClickHouseConfig, build_analytic_engine_registry
from usfds_core.storage.staging import cleanup_staged_upload
from usfds_infra.database import (
	SqlGraphSyncRepository,
	SqlIngestionRunRepository,
	SqlLabelFeedbackJobRepository,
	SqlOlapSyncRepository,
	SqlSystemSettingsRepository,
	SqliteDetectionJobRepository,
	SqliteTrainingRunRepository,
	create_postgres_engine,
	create_session_factory,
)
from usfds_infra.job_queue import (
	JOB_BATCH_INFERENCE,
	JOB_DATASET_COMBINE,
	JOB_DATASET_INGESTION,
	JOB_FEATURE_ENGINEERING,
	JOB_GRAPH_SYNC,
	JOB_INSIGHT_REPORT,
	JOB_LABEL_FEEDBACK_SYNC,
	JOB_OLAP_SYNC,
	JOB_PLUGIN_DRY_RUN,
	JOB_RULE_BACKTEST,
	JOB_SCHEMA_MAPPING,
	JOB_SOURCE_INGESTION,
	JOB_TRAINING_RUN,
	QUEUE_ANALYTICS,
	QUEUE_BATCH_INFERENCE,
	QUEUE_DATA_PIPELINE,
	QUEUE_TRAINING,
	BullMQJobQueue,
	build_bullmq_opts,
)
from usfds_infra.storage.s3_storage import S3FileStorage
from usfds_infra.storage_engines import is_active_migration

from usfds_worker.config import WorkerSettings
from usfds_worker.handlers import (
	WorkerContext,
	handle_batch_inference,
	handle_dataset_combine,
	handle_dataset_ingestion,
	handle_feature_engineering,
	handle_graph_sync,
	handle_insight_report,
	handle_label_feedback_sync,
	handle_olap_sync,
	handle_plugin_dry_run,
	handle_rule_backtest,
	handle_schema_mapping,
	handle_source_ingestion,
	handle_training_run,
)

logger = logging.getLogger("usfds_worker")

HandlerFn = Callable[[WorkerContext, Dict[str, Any]], Any]

TRAINING_QUEUE_HANDLERS: Dict[str, HandlerFn] = {
	JOB_TRAINING_RUN: handle_training_run,
	JOB_PLUGIN_DRY_RUN: handle_plugin_dry_run,
}

BATCH_INFERENCE_QUEUE_HANDLERS: Dict[str, HandlerFn] = {
	JOB_BATCH_INFERENCE: handle_batch_inference,
	JOB_RULE_BACKTEST: handle_rule_backtest,
}

DATA_PIPELINE_QUEUE_HANDLERS: Dict[str, HandlerFn] = {
	JOB_DATASET_INGESTION: handle_dataset_ingestion,
	JOB_SCHEMA_MAPPING: handle_schema_mapping,
	JOB_FEATURE_ENGINEERING: handle_feature_engineering,
	JOB_SOURCE_INGESTION: handle_source_ingestion,
	JOB_LABEL_FEEDBACK_SYNC: handle_label_feedback_sync,
	JOB_DATASET_COMBINE: handle_dataset_combine,
}

ANALYTICS_QUEUE_HANDLERS: Dict[str, HandlerFn] = {
	JOB_INSIGHT_REPORT: handle_insight_report,
	JOB_GRAPH_SYNC: handle_graph_sync,
	JOB_OLAP_SYNC: handle_olap_sync,
}

_QUEUE_NAME_BY_KEY = {
	"training": QUEUE_TRAINING,
	"batch_inference": QUEUE_BATCH_INFERENCE,
	"data_pipeline": QUEUE_DATA_PIPELINE,
	"analytics": QUEUE_ANALYTICS,
}


def selected_queue_names(settings: WorkerSettings) -> list[str]:
	"""BullMQ queue names this worker process listens on (USFDS_WORKER_QUEUES)."""
	return [_QUEUE_NAME_BY_KEY[key] for key in settings.enabled_queues]


NON_RETRYABLE_ERRORS = (ValueError, LookupError, FileNotFoundError, TypeError, MemoryError, ResourceConflictError)


def _make_processor(
	ctx: WorkerContext,
	handler_or_map: HandlerFn | Dict[str, HandlerFn],
	default_handler: HandlerFn | None = None,
):
	async def processor(job, token):
		if callable(handler_or_map):
			target_handler = handler_or_map
		else:
			job_name = getattr(job, "name", None)
			target_handler = handler_or_map.get(job_name) or default_handler
			if target_handler is None:
				raise ValueError(f"Unknown job name '{job_name}'")
		try:
			# Executors are CPU-bound and blocking: keep them off the event loop so BullMQ can renew job locks.
			return await asyncio.to_thread(target_handler, ctx, job.data)
		except Exception as e:
			# Preserve exception type prefix in failedReason for BullMQJobQueue.enqueue_and_wait()
			message = f"{type(e).__name__}: {e}"
			if isinstance(e, NON_RETRYABLE_ERRORS):
				# Deterministic business/input errors: retrying cannot help (ISS-021).
				from bullmq import UnrecoverableError

				raise UnrecoverableError(message) from e
			raise RuntimeError(message) from e

	return processor


_TERMINAL_SYNC_JOB_NAMES = (
	JOB_TRAINING_RUN,
	JOB_BATCH_INFERENCE,
	JOB_SOURCE_INGESTION,
	JOB_LABEL_FEEDBACK_SYNC,
	JOB_OLAP_SYNC,
	JOB_GRAPH_SYNC,
)

_TERMINAL_FAILED_LISTENER_QUEUES = (
	QUEUE_TRAINING,
	QUEUE_BATCH_INFERENCE,
	QUEUE_DATA_PIPELINE,
	QUEUE_ANALYTICS,
)


def _is_terminal_job_failure(job: Any, err: Any = None) -> bool:
	"""Return True only when BullMQ failed the job terminally (stalled exhaustion, UnrecoverableError, or finishedOn set)."""
	if getattr(job, "deferredFailure", None):
		return True
	if getattr(job, "finishedOn", None):
		return True
	if err is not None:
		try:
			from bullmq import UnrecoverableError

			if isinstance(err, UnrecoverableError):
				return True
		except Exception:
			pass
		if type(err).__name__ == "UnrecoverableError":
			return True
	return False


def _sync_terminal_failed_job_to_db(ctx: WorkerContext, job: Any, err: Any = None) -> bool:
	"""Mark PENDING/RUNNING/SYNCING jobs FAILED when BullMQ fails a job terminally (ISS-061, ISS-070, ISS-074)."""
	job_name = getattr(job, "name", None)
	if job_name not in _TERMINAL_SYNC_JOB_NAMES:
		return False
	if not _is_terminal_job_failure(job, err):
		return False

	data = getattr(job, "data", None) or {}
	reason = sanitize_error_message(
		str(
			getattr(job, "deferredFailure", None)
			or getattr(job, "failedReason", None)
			or err
			or "Worker job failed"
		)
	)

	if job_name in (JOB_OLAP_SYNC, JOB_GRAPH_SYNC):
		if not isinstance(data, dict):
			return False
		raw_proj_id = data.get("project_id")
		raw_det_job_id = data.get("job_id")
		engine_id = str(data.get("engine_id") or "").strip().lower()
		migration_id = data.get("migration_id")
		if not raw_proj_id or not raw_det_job_id or not engine_id:
			return False
		try:
			proj_uuid = UUID(str(raw_proj_id))
			det_job_uuid = UUID(str(raw_det_job_id))
		except (ValueError, TypeError):
			logger.warning(f"Ignoring terminal failure sync for '{job_name}' with invalid project/job UUID.")
			return False

		now = datetime.now(timezone.utc)
		with ctx.session_factory() as session:
			if migration_id and not is_active_migration(
				SqlSystemSettingsRepository(session),
				str(migration_id),
				for_update=True,
			):
				logger.info(
					f"Ignoring terminal failure sync for stale/cancelled migration '{migration_id}' ({job_name} {proj_uuid}/{engine_id}/{det_job_uuid})."
				)
				return False
			if job_name == JOB_OLAP_SYNC:
				olap_repo = SqlOlapSyncRepository(session)
				existing_olap = olap_repo.get_by_project_engine_job(proj_uuid, engine_id, det_job_uuid)
				if existing_olap is None or existing_olap.status in (OlapSyncStatus.PENDING, OlapSyncStatus.SYNCING):
					olap_repo.upsert(
						OlapSyncRecord(
							project_id=proj_uuid,
							engine_id=engine_id,
							detection_job_id=det_job_uuid,
							status=OlapSyncStatus.FAILED,
							records_synced=existing_olap.records_synced if existing_olap else 0,
							source_fingerprint=existing_olap.source_fingerprint if existing_olap else None,
							error_message=reason,
							attempt_count=(existing_olap.attempt_count if existing_olap else 0) + 1,
							synced_at=existing_olap.synced_at if existing_olap else None,
							created_at=existing_olap.created_at if existing_olap else now,
							updated_at=now,
						)
					)
					session.commit()
					logger.warning(f"Marked OLAP sync {proj_uuid}/{engine_id}/{det_job_uuid} FAILED after terminal BullMQ failure.")
					return True
				return False

			graph_repo = SqlGraphSyncRepository(session)
			existing_graph = graph_repo.get_by_key(proj_uuid, engine_id, det_job_uuid)
			if existing_graph is None or existing_graph.status in (GraphSyncStatus.PENDING, GraphSyncStatus.SYNCING):
				graph_repo.upsert(
					GraphSyncRecord(
						sync_id=existing_graph.sync_id if existing_graph else uuid4(),
						project_id=proj_uuid,
						engine_id=engine_id,
						detection_job_id=det_job_uuid,
						status=GraphSyncStatus.FAILED,
						nodes_synced=existing_graph.nodes_synced if existing_graph else 0,
						edges_synced=existing_graph.edges_synced if existing_graph else 0,
						source_fingerprint=existing_graph.source_fingerprint if existing_graph else None,
						error_message=reason,
						attempt_count=(existing_graph.attempt_count if existing_graph else 0) + 1,
						synced_at=existing_graph.synced_at if existing_graph else None,
						created_at=existing_graph.created_at if existing_graph else now,
						updated_at=now,
					)
				)
				session.commit()
				logger.warning(f"Marked Graph sync {proj_uuid}/{engine_id}/{det_job_uuid} FAILED after terminal BullMQ failure.")
				return True
			return False

	raw_id = (
		(data.get("run_id") if isinstance(data, dict) else None)
		if job_name in (JOB_TRAINING_RUN, JOB_SOURCE_INGESTION)
		else (data.get("job_id") if isinstance(data, dict) else None)
	) or getattr(job, "id", None)
	try:
		target_uuid = UUID(str(raw_id))
	except (ValueError, TypeError):
		logger.warning(f"Ignoring terminal failure sync for '{job_name}' with non-UUID id '{raw_id}'")
		return False

	with ctx.session_factory() as session:
		if job_name == JOB_TRAINING_RUN:
			run_repo = SqliteTrainingRunRepository(session)
			run = run_repo.get_by_id(target_uuid)
			if run and run.status in (TrainingRunStatus.PENDING, TrainingRunStatus.RUNNING):
				run.status = TrainingRunStatus.FAILED
				run.error_message = reason
				run.completed_at = datetime.now(timezone.utc)
				run_repo.save(run)
				session.commit()
				logger.warning(f"Marked TrainingRun {target_uuid} FAILED after terminal BullMQ failure: {reason}")
				return True
		elif job_name == JOB_SOURCE_INGESTION:
			ingestion_repo = SqlIngestionRunRepository(session)
			ing_run = ingestion_repo.get_by_id(target_uuid)
			if ing_run and ing_run.status in (IngestionRunStatus.PENDING, IngestionRunStatus.RUNNING):
				ing_run.status = IngestionRunStatus.FAILED
				ing_run.error_message = reason[:2000]
				ing_run.finished_at = datetime.now(timezone.utc)
				ingestion_repo.save(ing_run)
				session.commit()
				cleanup_staged_upload(
					ctx.storage,
					ing_run.staged_path or f"uploads/source_ingest/{ing_run.project_id}/{ing_run.run_id}/data.parquet",
				)
				logger.warning(f"Marked IngestionRun {target_uuid} FAILED after terminal BullMQ failure: {reason}")
				return True
		elif job_name == JOB_BATCH_INFERENCE:
			job_repo = SqliteDetectionJobRepository(session)
			det_job = job_repo.get_by_id(target_uuid)
			if det_job and det_job.status in (DetectionJobStatus.PENDING, DetectionJobStatus.RUNNING):
				det_job.status = DetectionJobStatus.FAILED
				det_job.error_message = reason
				det_job.completed_at = datetime.now(timezone.utc)
				job_repo.save(det_job)
				session.commit()
				logger.warning(f"Marked DetectionJob {target_uuid} FAILED after terminal BullMQ failure: {reason}")
				return True
		elif job_name == JOB_LABEL_FEEDBACK_SYNC:
			fb_repo = SqlLabelFeedbackJobRepository(session)
			fb_job = fb_repo.get_by_id(target_uuid)
			if fb_job and fb_job.status in (FeedbackJobStatus.PENDING, FeedbackJobStatus.RUNNING):
				fb_job.status = FeedbackJobStatus.FAILED
				fb_job.error_message = reason
				fb_job.completed_at = datetime.now(timezone.utc)
				fb_repo.save(fb_job)
				session.commit()
				logger.warning(f"Marked LabelFeedbackJob {target_uuid} FAILED after terminal BullMQ failure: {reason}")
				return True
	return False


def _make_failed_listener(
	ctx: WorkerContext,
	pending_tasks: Set[asyncio.Task[Any]],
) -> Callable[..., None]:
	"""Build a BullMQ Worker 'failed' event listener that syncs terminal stalled/failed jobs to DB (ISS-061)."""
	def on_failed(job: Any, err: Any = None) -> None:
		job_name = getattr(job, "name", None)
		if job_name not in _TERMINAL_SYNC_JOB_NAMES:
			return
		if not _is_terminal_job_failure(job, err):
			return

		async def _run_sync() -> None:
			try:
				await asyncio.to_thread(_sync_terminal_failed_job_to_db, ctx, job, err)
			except Exception as sync_err:
				logger.exception(
					f"Failed to sync terminal failure for job '{job_name}' ({getattr(job, 'id', None)}): {sync_err}"
				)

		try:
			loop = asyncio.get_running_loop()
		except RuntimeError:
			_sync_terminal_failed_job_to_db(ctx, job, err)
			return
		task = loop.create_task(_run_sync())
		pending_tasks.add(task)
		task.add_done_callback(pending_tasks.discard)

	return on_failed


async def _serve(settings: WorkerSettings) -> None:
	from bullmq import Worker

	engine = create_postgres_engine(settings.db_url)
	storage = S3FileStorage(
		bucket=settings.s3_bucket,
		endpoint_url=settings.s3_endpoint_url,
		access_key=settings.s3_access_key,
		secret_key=settings.s3_secret_key,
		region=settings.s3_region,
	)
	ctx = WorkerContext(
		session_factory=create_session_factory(engine),
		storage=storage,
		analytic_engine=None,
		job_queue=BullMQJobQueue(settings.db_url, schema=settings.bullmq_schema),
		graph_engine=settings.graph_engine,
		age_db_url=settings.age_db_url,
		db_url=settings.db_url,
		age_graph_name=settings.age_graph_name,
		graph_sync_batch_size=settings.graph_sync_batch_size,
		graph_sync_auto=settings.graph_sync_auto,
		olap_engine=settings.olap_engine,
		clickhouse_host=settings.clickhouse_host,
		clickhouse_port=settings.clickhouse_port,
		clickhouse_user=settings.clickhouse_user,
		clickhouse_password=settings.clickhouse_password,
		clickhouse_database=settings.clickhouse_database,
		clickhouse_secure=settings.clickhouse_secure,
		olap_sync_batch_size=settings.olap_sync_batch_size,
		olap_sync_auto=settings.olap_sync_auto,
		credentials_encryption_key=settings.credentials_encryption_key,
		jwt_secret=settings.jwt_secret,
		auth_mode=settings.auth_mode,
		ingestion_allow_private_networks=settings.ingestion_allow_private_networks,
		ingestion_blocked_cidrs=settings.ingestion_blocked_cidrs,
		ingestion_allow_sqlite=settings.ingestion_allow_sqlite,
		storage_engine_allow_loopback=settings.storage_engine_allow_loopback,
	)
	opts = {
		**build_bullmq_opts(settings.db_url, settings.bullmq_schema),
		"concurrency": settings.concurrency,
		"lockDuration": settings.lock_duration_ms,
	}
	# DEPRECATED [26-11-22] ISS-012: fixed 3-worker list replaced by processors map filtered by USFDS_WORKER_QUEUES.
	# workers = [
	# 	Worker(
	# 		QUEUE_TRAINING,
	# 		_make_processor(ctx, TRAINING_QUEUE_HANDLERS, default_handler=handle_training_run),
	# 		opts,
	# 	),
	# 	Worker(
	# 		QUEUE_BATCH_INFERENCE,
	# 		_make_processor(ctx, BATCH_INFERENCE_QUEUE_HANDLERS, default_handler=handle_batch_inference),
	# 		opts,
	# 	),
	# 	Worker(
	# 		QUEUE_DATA_PIPELINE,
	# 		_make_processor(ctx, DATA_PIPELINE_QUEUE_HANDLERS),
	# 		opts,
	# 	),
	# ]
	# logger.info(
	# 	f"usfds-worker listening on {QUEUE_TRAINING}, {QUEUE_BATCH_INFERENCE}, {QUEUE_DATA_PIPELINE}"
	# )
	processors = {
		QUEUE_TRAINING: _make_processor(ctx, TRAINING_QUEUE_HANDLERS, default_handler=handle_training_run),
		QUEUE_BATCH_INFERENCE: _make_processor(ctx, BATCH_INFERENCE_QUEUE_HANDLERS, default_handler=handle_batch_inference),
		QUEUE_DATA_PIPELINE: _make_processor(ctx, DATA_PIPELINE_QUEUE_HANDLERS),
		QUEUE_ANALYTICS: _make_processor(ctx, ANALYTICS_QUEUE_HANDLERS),
	}
	queue_names = selected_queue_names(settings)
	pending_failure_sync_tasks: Set[asyncio.Task[Any]] = set()
	failed_listener = _make_failed_listener(ctx, pending_failure_sync_tasks)
	workers = []
	for name in queue_names:
		queue_opts = {
			**opts,
			"concurrency": (
				settings.batch_inference_concurrency
				if name == QUEUE_BATCH_INFERENCE
				else settings.concurrency
			),
		}
		worker = Worker(name, processors[name], queue_opts)
		if name in _TERMINAL_FAILED_LISTENER_QUEUES:
			worker.on("failed", failed_listener)
		workers.append(worker)
	logger.info(f"usfds-worker listening on {', '.join(queue_names)}")

	stop = asyncio.Event()
	loop = asyncio.get_running_loop()
	for sig in (signal.SIGINT, signal.SIGTERM):
		try:
			loop.add_signal_handler(sig, stop.set)
		except NotImplementedError:
			signal.signal(sig, lambda *_args: loop.call_soon_threadsafe(stop.set))
	await stop.wait()

	logger.info("Shutting down usfds-worker...")
	await asyncio.gather(*(w.close() for w in workers))
	if pending_failure_sync_tasks:
		await asyncio.gather(*list(pending_failure_sync_tasks), return_exceptions=True)
	engine.dispose()


def run_worker() -> None:
	"""CLI entrypoint: `usfds-worker`."""
	logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
	loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
	asyncio.run(_serve(WorkerSettings.from_env()), loop_factory=loop_factory)


if __name__ == "__main__":
	run_worker()
