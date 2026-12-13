"""Synchronous job handlers. Each opens its own DB session so that the worker never shares state between jobs."""

import base64
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import (
	DataClassification,
	DetectionJobStatus,
	GraphSyncStatus,
	OlapSyncStatus,
	ProjectStatus,
	RuleAction,
	TrainingRunStatus,
)
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.compute_payloads import RuleBacktestPayload
from usfds_core.domain.schemas.inference_payload import BatchInferencePayload
from usfds_core.domain.schemas.model_plugin import ModelPluginManifest
from usfds_core.domain.schemas.preprocessing_config import (
	DataMappingConfig,
	FeatureEngineeringConfig,
)
from usfds_core.domain.schemas.storage_engine_config import MaintenanceStatus, sanitize_error_message
from usfds_core.domain.schemas.training_payload import TrainingRunPayload
from usfds_core.services.data_management.executor import DataIngestionExecutor, SchemaMappingExecutor
from usfds_core.services.data_management.service import DataManagementService
from usfds_core.services.feedback import LabelFeedbackConfigService, LabelFeedbackSyncService
from usfds_core.services.inference.executor import BatchInferenceExecutor
from usfds_core.services.inference.inference_service import InferenceService
from usfds_core.services.insight_report.olap_ports import (
	AnalyticEngineUnavailableError,
	IAnalyticEngineProvider,
	OlapSyncResult,
)
from usfds_core.services.insight_report.olap_sync_service import OlapSyncService
from usfds_core.services.insight_report.service import InsightReportService
from usfds_core.services.investigation.graph_ports import IGraphEngineProvider
from usfds_core.services.investigation.graph_sync_service import GraphSyncService, filter_completed_jobs
from usfds_core.services.preprocessing.executor import FeatureEngineeringExecutor
from usfds_core.services.project_management.project_service import ProjectManagementService
from usfds_core.services.rule_engine.executor import RuleExecutor
from usfds_core.services.rule_engine.manager import RuleManager
from usfds_core.services.training.executor import TrainingRunExecutor
from usfds_core.services.training.plugins.executor import PluginDryRunExecutor
from usfds_core.services.training.plugins.register import ModelPluginRegistrationService
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.services.warehouse.project_warehouse import ProjectWarehouse
from usfds_core.storage.base_storage import IFileStorage
from usfds_core.storage.staging import cleanup_staged_upload
from usfds_infra.analytics import DuckDBAnalyticEngine
from usfds_infra.database import (
	SqlCustomReportRepository,
	SqlFeatureRepository,
	SqlFeatureSetRepository,
	SqlGraphSyncRepository,
	SqlLabelFeedbackJobRepository,
	SqlOlapSyncRepository,
	SqlSystemColumnMetadataRepository,
	SqlSystemSettingsRepository,
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteDetectionJobRepository,
	SqliteModelRepository,
	SqliteModelVersionRepository,
	SqliteProjectRepository,
	SqliteRuleRepository,
	SqliteRuleVersionRepository,
	SqliteTrainingRunRepository,
)
from usfds_infra.database.case_repositories import SqliteAuditRepository, SqliteBlacklistRepository, SqliteCaseRepository
from usfds_infra.feedback import DuckDBLabelFeedbackMaterializer
from usfds_infra.graph import DuckDBGraphFactSource, build_graph_engine_registry
from usfds_infra.ingestion.runner import build_ingestion_runtime, execute_ingestion_run
from usfds_infra.job_queue import JOB_GRAPH_SYNC, JOB_OLAP_SYNC, QUEUE_ANALYTICS
from usfds_infra.security.secret_cipher import build_secret_cipher
from usfds_infra.storage_engines import (
	StorageEngineRuntimeResolver,
	is_active_migration,
	load_effective_graph_settings,
	load_effective_olap_settings,
	read_maintenance_state,
)

logger = logging.getLogger(__name__)


@dataclass
class WorkerContext:
	session_factory: sessionmaker[Session]
	storage: IFileStorage
	analytic_engine: Optional[IAnalyticEngineProvider] = None
	job_queue: Optional[Any] = None
	graph_engine: str = "ladybug"
	age_db_url: Optional[str] = None
	db_url: Optional[str] = None
	age_graph_name: str = "usfds_graph"
	graph_sync_batch_size: int = 500
	graph_sync_auto: bool = True
	graph_engine_override: Optional[IGraphEngineProvider] = None
	olap_engine: str = "duckdb"
	clickhouse_host: str = ""
	clickhouse_port: int = 8123
	clickhouse_user: str = "default"
	clickhouse_password: str = ""
	clickhouse_database: str = "usfds"
	clickhouse_secure: bool = False
	olap_sync_batch_size: int = 20_000
	olap_sync_auto: bool = True
	# Data source ingestion (ISS-070): must mirror the server's settings so secrets decrypt identically.
	credentials_encryption_key: Optional[str] = None
	jwt_secret: str = "dev-insecure-usfds-jwt-secret-change-in-prod"
	auth_mode: str = "local_auto"
	ingestion_allow_private_networks: bool = True
	ingestion_blocked_cidrs: str = "169.254.0.0/16,fe80::/10,127.0.0.0/8"
	ingestion_allow_sqlite: bool = False
	storage_engine_allow_loopback: bool = False
	clickhouse_client_factory: Optional[Callable[[Optional[str]], Any]] = None


def _build_worker_runtime_resolver(ctx: WorkerContext) -> StorageEngineRuntimeResolver:
	cipher = build_secret_cipher(
		encryption_key=ctx.credentials_encryption_key,
		fallback_secret=ctx.jwt_secret,
		require_explicit_key=(str(ctx.auth_mode or "local_auto").strip().lower() == "required"),
	)
	return StorageEngineRuntimeResolver(
		secret_cipher=cipher,
		file_storage=ctx.storage,
		primary_db_url=ctx.db_url,
		auth_mode=ctx.auth_mode,
		has_encryption_key=bool(ctx.credentials_encryption_key),
		allow_private_networks=ctx.ingestion_allow_private_networks,
		allow_loopback=ctx.storage_engine_allow_loopback,
		blocked_cidrs_csv=ctx.ingestion_blocked_cidrs,
		olap_engine=ctx.olap_engine,
		clickhouse_host=ctx.clickhouse_host,
		clickhouse_port=ctx.clickhouse_port,
		clickhouse_user=ctx.clickhouse_user,
		clickhouse_password=ctx.clickhouse_password,
		clickhouse_database=ctx.clickhouse_database,
		clickhouse_secure=ctx.clickhouse_secure,
		olap_sync_batch_size=ctx.olap_sync_batch_size,
		olap_sync_auto=ctx.olap_sync_auto,
		graph_engine=ctx.graph_engine,
		age_db_url=ctx.age_db_url,
		age_graph_name=ctx.age_graph_name,
		graph_sync_batch_size=ctx.graph_sync_batch_size,
		graph_sync_auto=ctx.graph_sync_auto,
		clickhouse_client_factory=ctx.clickhouse_client_factory,
	)


def _resolve_worker_graph_engine(
	ctx: WorkerContext,
	session: Optional[Session] = None,
	engine_id_override: Optional[str] = None,
	use_staged_config: bool = False,
) -> tuple[IGraphEngineProvider, DuckDBGraphFactSource]:
	resolver = _build_worker_runtime_resolver(ctx)
	settings_repo = SqlSystemSettingsRepository(session) if session is not None else None
	eff = load_effective_graph_settings(settings_repo, resolver, use_staged=use_staged_config)
	registry, fact_source = build_graph_engine_registry(
		file_storage=ctx.storage,
		age_db_url=resolver.resolve_age_db_url(eff),
		fallback_db_url=ctx.db_url,
		age_graph_name=eff.apache_age.graph_name,
		graph_sync_batch_size=eff.sync_batch_size,
		cache_max_entries=eff.cache_max_entries,
		cache_ttl_seconds=eff.cache_ttl_seconds,
		buffer_pool_mb=eff.buffer_pool_mb,
		super_node_degree_threshold=eff.super_node_degree,
	)
	clean_override = engine_id_override.strip().lower() if engine_id_override else None
	if ctx.graph_engine_override is not None and not use_staged_config:
		if clean_override is None or ctx.graph_engine_override.engine_id == clean_override:
			return ctx.graph_engine_override, fact_source
	engine_id = clean_override or eff.active_engine_id or "ladybug"
	return registry.resolve(engine_id), fact_source


def _resolve_worker_analytic_engine(
	ctx: WorkerContext,
	session: Optional[Session] = None,
	engine_id_override: Optional[str] = None,
	use_staged_config: bool = False,
) -> IAnalyticEngineProvider:
	clean_override = engine_id_override.strip().lower() if engine_id_override else None
	if ctx.analytic_engine is not None and not use_staged_config:
		if clean_override is None or ctx.analytic_engine.engine_id == clean_override:
			return ctx.analytic_engine
	resolver = _build_worker_runtime_resolver(ctx)
	settings_repo = SqlSystemSettingsRepository(session) if session is not None else None
	eff = load_effective_olap_settings(settings_repo, resolver, use_staged=use_staged_config)
	registry = resolver.build_olap_registry(eff)
	engine_id = clean_override or eff.active_engine_id or "duckdb"
	return registry.resolve(engine_id)


def _build_data_management_service(session: Session, storage: IFileStorage) -> DataManagementService:
	dataset_repo = SqliteDatasetRepository(session)
	artifact_repo = SqliteDatasetArtifactRepository(session)
	project_repo = SqliteProjectRepository(session)
	rule_repo = SqliteRuleRepository(session)
	feedback_job_repo = SqlLabelFeedbackJobRepository(session)
	project_service = ProjectManagementService(
		project_repo=project_repo,
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		rule_repo=rule_repo,
		detection_job_repo=SqliteDetectionJobRepository(session),
		training_run_repo=SqliteTrainingRunRepository(session),
		file_storage=storage,
	)
	return DataManagementService(
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		file_storage=storage,
		project_repo=project_repo,
		project_service=project_service,
		metadata_repo=SqlSystemColumnMetadataRepository(session),
		feature_repo=SqlFeatureRepository(session),
		feature_set_repo=SqlFeatureSetRepository(session),
		feedback_job_repo=feedback_job_repo,
	)


def _build_training_service(
	session: Session,
	storage: IFileStorage,
	*,
	include_plugin_registry: bool = False,
) -> TrainingOrchestrationService:
	model_repo = SqliteModelRepository(session)
	plugin_registry = (
		ModelPluginRegistrationService(model_repo=model_repo, file_storage=storage)
		if include_plugin_registry
		else None
	)
	return TrainingOrchestrationService(
		dispatcher=None,  # type: ignore[arg-type]  # worker never dispatches
		training_run_repo=SqliteTrainingRunRepository(session),
		model_version_repo=SqliteModelVersionRepository(session),
		model_repo=model_repo,
		dataset_artifact_repo=SqliteDatasetArtifactRepository(session),
		dataset_repo=SqliteDatasetRepository(session),
		project_repo=SqliteProjectRepository(session),
		detection_job_repo=SqliteDetectionJobRepository(session),
		file_storage=storage,
		plugin_registry=plugin_registry,
	)


_TERMINAL_RUN_STATUSES = (TrainingRunStatus.COMPLETED, TrainingRunStatus.FAILED, TrainingRunStatus.CANCELLED)
_TERMINAL_JOB_STATUSES = (DetectionJobStatus.COMPLETED, DetectionJobStatus.FAILED, DetectionJobStatus.CANCELLED)


def _mark_training_run_failed(ctx: WorkerContext, run_id: UUID, error_message: str) -> None:
	with ctx.session_factory() as session:
		run_repo = SqliteTrainingRunRepository(session)
		failed_run = run_repo.get_by_id(run_id)
		if failed_run and failed_run.status in (TrainingRunStatus.PENDING, TrainingRunStatus.RUNNING):
			failed_run.status = TrainingRunStatus.FAILED
			failed_run.error_message = error_message
			failed_run.completed_at = datetime.now(timezone.utc)
			run_repo.save(failed_run)
			session.commit()


def _mark_detection_job_failed(ctx: WorkerContext, job_id: UUID, error_message: str) -> None:
	with ctx.session_factory() as session:
		job_repo = SqliteDetectionJobRepository(session)
		failed_job = job_repo.get_by_id(job_id)
		if failed_job and failed_job.status in (DetectionJobStatus.PENDING, DetectionJobStatus.RUNNING):
			failed_job.status = DetectionJobStatus.FAILED
			failed_job.error_message = error_message
			failed_job.completed_at = datetime.now(timezone.utc)
			job_repo.save(failed_job)
			session.commit()


def handle_training_run(ctx: WorkerContext, data: Dict[str, Any]) -> None:
	"""Execute a training run with 3-phase DB hygiene (0 OLTP sessions during Phase 2 compute)."""
	payload = TrainingRunPayload.model_validate(data)
	logger.info(f"Executing training run {payload.run_id}")

	# Phase 1: short OLTP session — terminal check & mark PENDING -> RUNNING
	with ctx.session_factory() as session:
		run_repo = SqliteTrainingRunRepository(session)
		existing_run = run_repo.get_by_id(payload.run_id)
		if existing_run and existing_run.status in _TERMINAL_RUN_STATUSES:
			logger.info(f"Training run {payload.run_id} already {existing_run.status}; skipping redelivered job")
			return
		if existing_run and existing_run.status == TrainingRunStatus.PENDING:
			existing_run.status = TrainingRunStatus.RUNNING
			existing_run.started_at = datetime.now(timezone.utc)
			run_repo.save(existing_run)
			session.commit()

	# Phase 2: pure DB-free compute (0 OLTP sessions)
	try:
		result = TrainingRunExecutor(file_storage=ctx.storage, notifier=None).run(payload)
	except Exception as exc:
		_mark_training_run_failed(ctx, payload.run_id, str(exc))
		raise

	# Phase 3: short OLTP session — persist completion / failure result
	with ctx.session_factory() as session:
		service = _build_training_service(session, ctx.storage)
		try:
			service.handle_training_completion(result)
			session.commit()
		except Exception as exc:
			session.rollback()
			run_repo = SqliteTrainingRunRepository(session)
			failed_run = run_repo.get_by_id(payload.run_id)
			if failed_run and failed_run.status in (TrainingRunStatus.PENDING, TrainingRunStatus.RUNNING):
				failed_run.status = TrainingRunStatus.FAILED
				failed_run.error_message = str(exc)
				failed_run.completed_at = datetime.now(timezone.utc)
				run_repo.save(failed_run)
				session.commit()
			raise


def handle_batch_inference(ctx: WorkerContext, data: Dict[str, Any]) -> None:
	"""Execute a batch detection job with 3-phase DB hygiene (0 OLTP sessions during Phase 2 compute)."""
	payload = BatchInferencePayload.model_validate(data)
	logger.info(f"Executing batch inference job {payload.job_id}")
	completed_jobs_to_sync: List[DetectionJob] = []

	# Phase 1: short OLTP session — terminal check, mark RUNNING, and enrich warehouse metadata
	with ctx.session_factory() as session:
		resolver = _build_worker_runtime_resolver(ctx)
		eff_olap = load_effective_olap_settings(SqlSystemSettingsRepository(session), resolver)
		engine = _resolve_worker_analytic_engine(ctx, session)
		should_olap_sync = bool(eff_olap.sync_auto and engine.requires_sync)

		job_repo = SqliteDetectionJobRepository(session)
		existing_job = job_repo.get_by_id(payload.job_id)
		if existing_job and existing_job.status in _TERMINAL_JOB_STATUSES:
			logger.info(f"Batch inference job {payload.job_id} already {existing_job.status}; skipping redelivered job")
			return
		if existing_job and existing_job.status == DetectionJobStatus.PENDING:
			existing_job.status = DetectionJobStatus.RUNNING
			existing_job.started_at = datetime.now(timezone.utc)
			job_repo.save(existing_job)
			session.commit()

		updates: Dict[str, Any] = {}
		if not payload.warehouse_fact_path:
			updates["warehouse_fact_path"] = (
				ProjectWarehouse.fact_key(existing_job)
				if existing_job is not None
				else f"warehouse/{payload.project_id}/fact_transactions/job_{payload.job_id}.parquet"
			)
		if not payload.job_name and existing_job is not None and existing_job.job_name:
			updates["job_name"] = existing_job.job_name
		if not payload.job_created_at and existing_job is not None and existing_job.created_at is not None:
			updates["job_created_at"] = existing_job.created_at.isoformat()
		if payload.label_value_mapping is None and existing_job is not None and isinstance(existing_job.summary_metrics, dict):
			lvm = existing_job.summary_metrics.get("label_value_mapping")
			if isinstance(lvm, dict) and lvm:
				updates["label_value_mapping"] = dict(lvm)
		if updates:
			payload = payload.model_copy(update=updates)

	# Phase 2: pure DB-free scoring & non-blocking warehouse fact write (0 OLTP sessions)
	try:
		result = BatchInferenceExecutor(file_storage=ctx.storage, notifier=None).run(payload)
	except Exception as exc:
		_mark_detection_job_failed(ctx, payload.job_id, str(exc))
		raise

	# Phase 3: short OLTP session — persist job result (skip inline warehouse write; handled in Phase 2/fallback)
	completed_job: Optional[DetectionJob] = None
	with ctx.session_factory() as session:
		job_repo = SqliteDetectionJobRepository(session)
		service = InferenceService(
			file_storage=ctx.storage,
			detection_job_repo=job_repo,
			project_repo=SqliteProjectRepository(session),
			dataset_repo=SqliteDatasetRepository(session),
			artifact_repo=SqliteDatasetArtifactRepository(session),
			model_repo=SqliteModelRepository(session),
			model_version_repo=SqliteModelVersionRepository(session),
			training_run_repo=SqliteTrainingRunRepository(session),
			rule_manager=RuleManager(
				rule_repo=SqliteRuleRepository(session),
				version_repo=SqliteRuleVersionRepository(session),
				project_repo=SqliteProjectRepository(session),
				feature_repo=SqlFeatureRepository(session),
			),
			case_repo=SqliteCaseRepository(session),
			feature_repo=SqlFeatureRepository(session),
			on_olap_sync=completed_jobs_to_sync.append if should_olap_sync else None,
		)
		try:
			completed_job = service.handle_job_completion(result, allow_inline_warehouse_write=False)
			session.commit()
			refreshed = job_repo.get_by_id(payload.job_id)
			if refreshed is not None:
				completed_job = refreshed
		except Exception as exc:
			session.rollback()
			failed_job = job_repo.get_by_id(payload.job_id)
			if failed_job and failed_job.status in (DetectionJobStatus.PENDING, DetectionJobStatus.RUNNING):
				failed_job.status = DetectionJobStatus.FAILED
				failed_job.error_message = str(exc)
				failed_job.completed_at = datetime.now(timezone.utc)
				job_repo.save(failed_job)
				session.commit()
			raise

	# Post-commit non-blocking warehouse fallback if Phase 2 skipped or failed writing facts
	if (
		completed_job is not None
		and completed_job.status == DetectionJobStatus.COMPLETED
		and not getattr(result, "warehouse_facts_written", False)
	):
		try:
			ProjectWarehouse(ctx.storage).write_job_facts(completed_job)
		except Exception as wh_err:
			logger.warning(f"Post-commit warehouse fallback failed for job {completed_job.job_id}: {wh_err}")

	# Post-completion non-blocking graph sync trigger (ISS-066 / INV-008): never fails DetectionJob.
	if completed_job is not None and completed_job.status == DetectionJobStatus.COMPLETED:
		try:
			graph_engine = None
			with ctx.session_factory() as sync_session:
				g_resolver = _build_worker_runtime_resolver(ctx)
				eff_graph = load_effective_graph_settings(SqlSystemSettingsRepository(sync_session), g_resolver)
				if eff_graph.sync_auto:
					graph_engine, fact_source = _resolve_worker_graph_engine(ctx, sync_session)
					if graph_engine.requires_sync:
						GraphSyncService(
							engine=graph_engine,
							fact_source=fact_source,
							sync_repo=SqlGraphSyncRepository(sync_session),
						).mark_pending(completed_job.project_id, completed_job.job_id)
						sync_session.commit()
			if graph_engine is not None and graph_engine.requires_sync:
				sync_payload = {
					"project_id": str(completed_job.project_id),
					"mode": "incremental",
					"job_id": str(completed_job.job_id),
					"engine_id": graph_engine.engine_id,
				}
				if ctx.job_queue is not None:
					ctx.job_queue.enqueue(
						QUEUE_ANALYTICS,
						JOB_GRAPH_SYNC,
						sync_payload,
						job_id=f"graph-sync-{uuid4().hex}",
						attempts=3,
					)
				else:
					handle_graph_sync(ctx, sync_payload)
		except Exception as graph_err:
			logger.warning(f"Post-inference graph sync trigger failed for job {payload.job_id}: {graph_err}")

	# Post-commit non-blocking OLAP sync trigger (never fails completed DetectionJob, INV-008 / ISS-067)
	for olap_job in completed_jobs_to_sync:
		try:
			with ctx.session_factory() as sync_session:
				OlapSyncService(
					analytic_engine=engine,
					olap_sync_repo=SqlOlapSyncRepository(sync_session),
					detection_job_repo=SqliteDetectionJobRepository(sync_session),
					project_repo=SqliteProjectRepository(sync_session),
					file_storage=ctx.storage,
				).mark_job_pending(olap_job)
				sync_session.commit()
			if ctx.job_queue is not None:
				ctx.job_queue.enqueue(
					QUEUE_ANALYTICS,
					JOB_OLAP_SYNC,
					{
						"project_id": str(olap_job.project_id),
						"mode": "incremental",
						"job_id": str(olap_job.job_id),
						"engine_id": engine.engine_id,
						"raise_on_failure": True,
					},
					job_id=f"olap-sync-{olap_job.job_id}",
					attempts=3,
				)
			else:
				handle_olap_sync(
					ctx,
					{
						"project_id": str(olap_job.project_id),
						"mode": "incremental",
						"job_id": str(olap_job.job_id),
						"engine_id": engine.engine_id,
					},
				)
		except Exception as olap_err:
			logger.warning(f"Post-inference OLAP sync trigger failed for job {olap_job.job_id}: {olap_err}")


def handle_dataset_ingestion(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Execute dataset ingestion and profiling with 3-phase DB hygiene (0 OLTP sessions during Phase 2)."""
	logger.info(f"Executing dataset ingestion for '{data.get('dataset_name')}'")
	classification: Optional[DataClassification] = None
	raw_cls = data.get("data_classification")
	if raw_cls:
		try:
			classification = DataClassification(raw_cls)
		except ValueError:
			classification = DataClassification.INTERNAL

	project_id = UUID(str(data["project_id"])) if data.get("project_id") else None
	user_id = UUID(str(data["user_id"])) if data.get("user_id") else None

	# Phase 1: short OLTP session — validate inputs, project & pre-plan IDs
	with ctx.session_factory() as session:
		service = _build_data_management_service(session, ctx.storage)
		prepared = service.prepare_import_dataset(
			file_path=str(data["file_path"]),
			dataset_name=str(data["dataset_name"]),
			display_name=data.get("display_name"),
			description=data.get("description"),
			project_id=project_id,
			user_id=user_id,
			contains_pii=bool(data.get("contains_pii", False)),
			data_classification=classification,
			user_name=str(data.get("user_name") or "system"),
		)

	# Phase 2: pure DB-free DuckDB ingestion & profiling (never deletes staged upload)
	result = DataIngestionExecutor(ctx.storage).execute(prepared.payload)

	# Phase 3: short OLTP commit (with raw_schema FOR UPDATE lock) -> post-commit staging cleanup
	try:
		with ctx.session_factory() as session:
			service = _build_data_management_service(session, ctx.storage)
			dataset, artifact = service.finalize_import_dataset(prepared, result, cleanup_staging=False)
			session.commit()
	except Exception:
		for key in {result.storage_dest, f"datasets/{result.dataset_id}"}:
			if key:
				try:
					ctx.storage.delete(key)
				except Exception:
					pass
		raise

	cleanup_staged_upload(ctx.storage, prepared.source_path)
	return {
		"dataset_id": str(dataset.dataset_id),
		"artifact_id": str(artifact.artifact_id),
	}


def handle_source_ingestion(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Run one IngestionRun (SQL / external S3 pull or Banking Push payload) to a terminal state (ISS-070).

	Source errors are recorded on the run (FAILED) and returned in the summary; they are not raised, so BullMQ does
	not retry a deterministic failure. A redelivered job for a finished run is a no-op. 3-phase DB hygiene: the
	network extraction holds no DB session (INV-008).
	"""
	run_id = UUID(str(data["run_id"]))
	logger.info(f"Executing source ingestion run {run_id}")
	cipher, registry = build_ingestion_runtime(
		encryption_key=ctx.credentials_encryption_key,
		jwt_secret=ctx.jwt_secret,
		auth_mode=ctx.auth_mode,
		allow_private_networks=ctx.ingestion_allow_private_networks,
		blocked_cidrs_csv=ctx.ingestion_blocked_cidrs,
		allow_sqlite=ctx.ingestion_allow_sqlite,
		own_database_urls=(ctx.db_url,),
	)
	return execute_ingestion_run(ctx.session_factory, ctx.storage, cipher, registry, run_id, ctx.job_queue)


def handle_schema_mapping(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Execute schema mapping and quality validation with 3-phase DB hygiene (0 OLTP sessions in Phase 2)."""
	dataset_id = UUID(str(data["dataset_id"]))
	mapping_config = DataMappingConfig.model_validate(data["mapping_config"])
	user_name = str(data.get("user_name", "system"))
	logger.info(f"Executing schema mapping for dataset {dataset_id}")

	# Phase 1: short OLTP session — validate dataset, RAW artifact & pre-plan MAPPED path
	with ctx.session_factory() as session:
		payload = _build_data_management_service(session, ctx.storage).prepare_map_schema(
			dataset_id=dataset_id,
			mapping_config=mapping_config,
			user_name=user_name,
		)

	# Phase 2: pure DB-free DuckDB mapping & validation
	result = SchemaMappingExecutor(ctx.storage).execute(payload)

	# Phase 3: short OLTP session — persist immutable MAPPED artifact (cleanup orphan file on error)
	try:
		with ctx.session_factory() as session:
			artifact = _build_data_management_service(session, ctx.storage).finalize_map_schema(result)
			session.commit()
	except Exception:
		for key in {result.storage_path, *result.output_paths.values()}:
			if key:
				try:
					ctx.storage.delete(key)
				except Exception:
					pass
		raise

	return {
		"dataset_id": str(dataset_id),
		"artifact_id": str(artifact.artifact_id),
	}


def handle_feature_engineering(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Execute feature engineering, train/test splitting, and balancing with 3-phase DB hygiene (0 OLTP sessions in Phase 2)."""
	dataset_id = UUID(str(data["dataset_id"]))
	config = FeatureEngineeringConfig.model_validate(data["config"])
	user_name = str(data.get("user_name", "system"))
	logger.info(f"Executing feature engineering for dataset {dataset_id}")

	# Phase 1: short OLTP session — validate dataset, resolve Feature DAG & pre-plan output path
	with ctx.session_factory() as session:
		plan = _build_data_management_service(session, ctx.storage).prepare_feature_engineering(
			dataset_id=dataset_id,
			config=config,
			user_name=user_name,
		)

	# Phase 2: pure DB-free feature engineering & temporal split
	result = FeatureEngineeringExecutor(ctx.storage).execute(plan.payload)

	# Phase 3: short OLTP session — persist FEATURE_ENGINEERED artifact & feature links
	try:
		with ctx.session_factory() as session:
			artifact = _build_data_management_service(session, ctx.storage).finalize_feature_engineering(plan, result)
			session.commit()
	except Exception:
		for key in {result.storage_path, *result.output_paths.values()}:
			if key:
				try:
					ctx.storage.delete(key)
				except Exception:
					pass
		raise

	return {
		"dataset_id": str(dataset_id),
		"artifact_id": str(artifact.artifact_id),
	}


def handle_plugin_dry_run(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Validate (AST + subprocess dry-run) and register a custom model plugin with 3-phase DB hygiene."""
	logger.info("Executing model plugin validation and dry-run")
	zip_bytes: Optional[bytes] = None
	if data.get("zip_base64"):
		b64_str = str(data["zip_base64"]).strip()
		if "," in b64_str and b64_str.startswith("data:"):
			b64_str = b64_str.split(",", 1)[1]
		zip_bytes = base64.b64decode(b64_str)

	project_id = UUID(str(data["project_id"])) if data.get("project_id") else None
	manifest_override: Optional[ModelPluginManifest] = None
	if data.get("manifest_override"):
		manifest_override = ModelPluginManifest.model_validate(data["manifest_override"])

	# Phase 1: short OLTP session — validate project & pre-allocate model_id/entrypoint_uri
	with ctx.session_factory() as session:
		service = _build_training_service(session, ctx.storage, include_plugin_registry=True)
		plan = service.prepare_plugin_registration(
			model_artifact_path=data.get("model_artifact_path"),
			user_id=data.get("user_id"),
			project_id=project_id,
			manifest_override=manifest_override,
			zip_bytes=zip_bytes,
		)

	# Phase 2: pure DB-free AST check + subprocess dry-run + packaging (never deletes staged zip)
	executor = PluginDryRunExecutor(file_storage=ctx.storage)
	if plan.local_plugin_dir is not None:
		result = executor.validate_and_package_directory(plan.local_plugin_dir, plan.payload)
	else:
		result = executor.execute(plan.payload)

	# Phase 3: short OLTP session — persist Model metadata -> post-commit staging cleanup
	try:
		with ctx.session_factory() as session:
			service = _build_training_service(session, ctx.storage, include_plugin_registry=True)
			model = service.finalize_plugin_registration(plan, result, cleanup_staging=False)
			session.commit()
	except Exception:
		if result.is_valid and result.entrypoint_uri:
			try:
				ctx.storage.delete(result.entrypoint_uri)
			except Exception:
				pass
		raise

	if plan.staged_zip_path:
		cleanup_staged_upload(ctx.storage, plan.staged_zip_path)

	return {"model_id": str(model.model_id)}


def handle_rule_backtest(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Execute historical dataset backtest of a rule or ad-hoc JsonLogic condition with 2-phase DB hygiene."""
	artifact_id = UUID(str(data["dataset_artifact_id"]))
	logger.info(f"Executing rule backtest on artifact {artifact_id}")

	# Phase 1: short OLTP session — fetch DatasetArtifact paths & label mapping, then close session
	with ctx.session_factory() as session:
		artifact = SqliteDatasetArtifactRepository(session).get_by_id(artifact_id)
		if not artifact:
			raise LookupError(f"DatasetArtifact '{artifact_id}' not found")

		output_paths = artifact.output_paths or {}
		if output_paths.get("train") and output_paths.get("test"):
			artifact_paths = [str(output_paths["train"]), str(output_paths["test"])]
		else:
			primary_path = (
				output_paths.get("mapped")
				or output_paths.get("raw")
				or output_paths.get("train")
				or artifact.storage_path
			)
			if not primary_path:
				raise FileNotFoundError(f"DatasetArtifact '{artifact_id}' has no storage path")
			artifact_paths = [str(primary_path)]

		label_value_mapping = data.get("label_value_mapping")
		if label_value_mapping is None and isinstance(artifact.validation_report, dict):
			lvm = artifact.validation_report.get("label_value_mapping")
			if isinstance(lvm, dict) and lvm:
				label_value_mapping = {str(k): int(v) for k, v in lvm.items()}

	raw_action = data.get("action") or RuleAction.REVIEW.value
	action = RuleAction(raw_action) if not isinstance(raw_action, RuleAction) else raw_action

	bt_payload = RuleBacktestPayload(
		dataset_artifact_id=str(artifact_id),
		artifact_paths=artifact_paths,
		condition=data["condition"],
		action=action.value if hasattr(action, "value") else str(action),
		rule_id=data.get("rule_id"),
		rule_version_id=data.get("rule_version_id"),
		version_number=int(data.get("version_number", 1)),
		rule_code=str(data.get("rule_code", "AD_HOC")),
		rule_name=str(data.get("rule_name", "Ad-hoc Rule")),
		target_column=data.get("target_column"),
		amount_column=data.get("amount_column"),
		max_samples=int(data.get("max_samples", 50)),
		feature_definitions=data.get("feature_definitions"),
		label_value_mapping=label_value_mapping,
	)

	# Phase 2: pure DB-free backtest over storage paths
	bt_result = RuleExecutor().backtest_from_storage(bt_payload, ctx.storage)
	res_dict = asdict(bt_result)
	res_dict["action"] = str(bt_result.action.value if hasattr(bt_result.action, "value") else bt_result.action)
	return res_dict


_INSIGHT_OPERATIONS = {
	"overview": "get_executive_overview",
	"effectiveness": "get_effectiveness_analysis",
	"patterns": "get_typology_and_patterns",
	"executive_summary": "generate_executive_audit_report",
	"export": "export_report",
	"custom_query": "run_custom_report",
}


def handle_insight_report(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Compute an Insight & Report result with 2-phase DB hygiene (0 OLTP sessions during OLAP compute)."""
	operation = data.get("operation")
	if operation not in _INSIGHT_OPERATIONS:
		raise ValueError(f"Unknown insight report operation '{operation}'")
	params = dict(data.get("params") or {})
	for key in ("date_from", "date_to"):
		if params.get(key):
			params[key] = datetime.fromisoformat(params[key])
	for key in ("project_id", "case_id", "model_version_id"):
		if params.get(key):
			params[key] = UUID(str(params[key]))
	if params.get("job_ids"):
		params["job_ids"] = [UUID(str(j)) for j in params["job_ids"]]

	logger.info(f"Executing insight report '{operation}' for project {params.get('project_id')}")
	analytic_engine: Optional[IAnalyticEngineProvider] = None
	query_ctx = None
	sar_ctx = None

	# Phase 1: short OLTP session — resolve active OLAP engine & prepare OLTP-free snapshot context
	with ctx.session_factory() as session:
		analytic_engine = _resolve_worker_analytic_engine(ctx, session)
		service = InsightReportService(
			project_repo=SqliteProjectRepository(session),
			detection_job_repo=SqliteDetectionJobRepository(session),
			case_repo=SqliteCaseRepository(session),
			blacklist_repo=SqliteBlacklistRepository(session),
			audit_repo=SqliteAuditRepository(session),
			rule_repo=SqliteRuleRepository(session),
			rule_version_repo=SqliteRuleVersionRepository(session),
			file_storage=ctx.storage,
			model_version_repo=SqliteModelVersionRepository(session),
			model_repo=SqliteModelRepository(session),
			analytic_engine=analytic_engine,
			custom_report_repo=SqlCustomReportRepository(session),
		)
		if operation == "export":
			rtype = str(params.get("report_type") or "").strip().upper()
			if rtype in ("SAR", "SAR_DOSSIER"):
				if params.get("case_id") is None:
					raise ValueError("case_id is required when exporting a SAR Dossier.")
				sar_ctx = service.prepare_sar_context(
					project_id=params["project_id"],
					case_id=params["case_id"],
				)
			elif rtype in ("EXECUTIVE", "EXECUTIVE_AUDIT_REPORT"):
				InsightReportService._require_analytic_engine(analytic_engine)
				query_ctx = service.prepare_query_context(
					project_id=params["project_id"],
					job_ids=params.get("job_ids"),
					date_from=params.get("date_from"),
					date_to=params.get("date_to"),
					label_source=params.get("label_source", "VERIFIED_WITH_DATASET_FALLBACK"),
				)
			else:
				raise ValueError(f"Unsupported report_type '{params.get('report_type')}'. Expected 'sar' or 'executive'.")
		else:
			InsightReportService._require_analytic_engine(analytic_engine)
			query_ctx = service.prepare_query_context(
				project_id=params["project_id"],
				job_ids=params.get("job_ids"),
				model_version_id=params.get("model_version_id"),
				date_from=params.get("date_from"),
				date_to=params.get("date_to"),
				label_source=params.get("label_source", "VERIFIED_WITH_DATASET_FALLBACK"),
			)

	# Phase 2: pure OLAP compute / report formatting (0 OLTP sessions)
	phase2_params = {
		k: v
		for k, v in params.items()
		if k not in ("project_id", "case_id", "job_ids", "model_version_id", "date_from", "date_to", "label_source")
	}
	result = InsightReportService.execute_prepared_report(
		operation,
		analytic_engine,
		query_ctx=query_ctx,
		sar_ctx=sar_ctx,
		**phase2_params,
	)
	if operation == "export":
		file_bytes, filename, media_type = result
		return {"content_base64": base64.b64encode(file_bytes).decode("ascii"), "filename": filename, "media_type": media_type}
	return result


_CANCELLED_MIGRATION_SYNC_MSG = "Đợt chuyển đổi đã bị hủy trong khi đang đồng bộ."


def _check_or_clear_cancelled_graph_phase3(
	session: Session,
	*,
	migration_id: Optional[str],
	project_id: UUID,
	engine_id: str,
	target_jobs: List[DetectionJob],
	phase1_attempts: Dict[UUID, int],
) -> bool:
	"""Verify migration_id still owns active MIGRATING state; clear own SYNCING rows if cancelled to IDLE/DRAINING."""
	if not migration_id:
		return True
	m_state = read_maintenance_state(SqlSystemSettingsRepository(session), for_update=True)
	if m_state.status == MaintenanceStatus.MIGRATING and str(m_state.migration_id or "") == str(migration_id):
		return True
	if m_state.status in (MaintenanceStatus.IDLE, MaintenanceStatus.DRAINING) and target_jobs:
		g_repo = SqlGraphSyncRepository(session)
		now_cancel = datetime.now(timezone.utc)
		changed = False
		for j in target_jobs:
			expected_attempt = phase1_attempts.get(j.job_id)
			if expected_attempt is None:
				continue
			existing = g_repo.get_by_key(project_id, engine_id, j.job_id)
			if (
				existing is not None
				and existing.status == GraphSyncStatus.SYNCING
				and existing.attempt_count == expected_attempt
			):
				g_repo.upsert(
					GraphSyncRecord(
						sync_id=existing.sync_id,
						project_id=project_id,
						engine_id=engine_id,
						detection_job_id=j.job_id,
						status=GraphSyncStatus.FAILED,
						nodes_synced=existing.nodes_synced,
						edges_synced=existing.edges_synced,
						source_fingerprint=existing.source_fingerprint,
						error_message=_CANCELLED_MIGRATION_SYNC_MSG,
						attempt_count=existing.attempt_count,
						synced_at=existing.synced_at,
						created_at=existing.created_at,
						updated_at=now_cancel,
					)
				)
				changed = True
		if changed:
			session.commit()
	return False


def _check_or_clear_cancelled_olap_phase3(
	session: Session,
	*,
	migration_id: Optional[str],
	project_id: UUID,
	engine_id: str,
	targeted: List[tuple[DetectionJob, int]],
) -> bool:
	"""Verify migration_id still owns active MIGRATING state; clear own SYNCING rows if cancelled to IDLE/DRAINING."""
	if not migration_id:
		return True
	m_state = read_maintenance_state(SqlSystemSettingsRepository(session), for_update=True)
	if m_state.status == MaintenanceStatus.MIGRATING and str(m_state.migration_id or "") == str(migration_id):
		return True
	if m_state.status in (MaintenanceStatus.IDLE, MaintenanceStatus.DRAINING) and targeted:
		o_repo = SqlOlapSyncRepository(session)
		now_cancel = datetime.now(timezone.utc)
		changed = False
		for j, expected_attempt in targeted:
			existing = o_repo.get_by_project_engine_job(project_id, engine_id, j.job_id)
			if (
				existing is not None
				and existing.status == OlapSyncStatus.SYNCING
				and existing.attempt_count == expected_attempt
			):
				o_repo.upsert(
					OlapSyncRecord(
						sync_id=existing.sync_id,
						project_id=project_id,
						engine_id=engine_id,
						detection_job_id=j.job_id,
						status=OlapSyncStatus.FAILED,
						records_synced=existing.records_synced,
						source_fingerprint=existing.source_fingerprint,
						error_message=_CANCELLED_MIGRATION_SYNC_MSG,
						attempt_count=existing.attempt_count,
						synced_at=existing.synced_at,
						created_at=existing.created_at,
						updated_at=now_cancel,
					)
				)
				changed = True
		if changed:
			session.commit()
	return False


def handle_graph_sync(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Synchronize deduplicated project facts into the configured external Graph Engine with 3-phase DB hygiene (ISS-066 / INV-008)."""
	project_id = UUID(str(data["project_id"]))
	mode = str(data.get("mode") or "incremental")
	raw_job_id = data.get("job_id")
	job_id = UUID(str(raw_job_id)) if raw_job_id else None
	engine_id_override = data.get("engine_id")
	use_staged_config = bool(data.get("use_staged_config", False))
	allow_archived = bool(data.get("allow_archived", False))
	skip_purge = bool(data.get("skip_purge", False))
	migration_id = data.get("migration_id")
	phase1_graph_attempts: Dict[UUID, int] = {}

	# Phase 1: short OLTP DB session to resolve engine, check ARCHIVED, recover stale SYNCING, & mark target jobs SYNCING.
	try:
		with ctx.session_factory() as session:
			settings_repo = SqlSystemSettingsRepository(session)
			if not is_active_migration(settings_repo, migration_id, for_update=True):
				return {
					"engine_id": str(engine_id_override or ""),
					"mode": mode,
					"skipped": True,
					"synced_jobs": 0,
					"nodes_synced": 0,
					"edges_synced": 0,
				}
			resolver = _build_worker_runtime_resolver(ctx)
			eff_graph = load_effective_graph_settings(
				settings_repo,
				resolver,
				use_staged=use_staged_config,
			)
			engine, fact_source = _resolve_worker_graph_engine(
				ctx,
				session,
				engine_id_override=engine_id_override,
				use_staged_config=use_staged_config,
			)
			if not engine.requires_sync:
				return {
					"engine_id": engine.engine_id,
					"mode": mode,
					"skipped": True,
					"synced_jobs": 0,
					"nodes_synced": 0,
					"edges_synced": 0,
				}

			project = SqliteProjectRepository(session).get_by_id(project_id)
			if not project:
				raise LookupError(f"Project '{project_id}' not found.")
			proj_status = project.status.value if hasattr(project.status, "value") else str(project.status)
			if proj_status == ProjectStatus.ARCHIVED.value and not allow_archived:
				raise ResourceConflictError(
					f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể đồng bộ đồ thị."
				)

			jobs = SqliteDetectionJobRepository(session).list_by_project(project_id)
			completed_jobs = filter_completed_jobs(jobs)
			sync_svc = GraphSyncService(
				engine=engine,
				fact_source=fact_source,
				sync_repo=SqlGraphSyncRepository(session),
			)
			timeout_min = max(1, int(eff_graph.stale_sync_timeout_minutes or 30))
			recovered_stale = sync_svc.recover_stale_syncing(timeout_min)
			target_jobs = sync_svc.select_target_jobs(project_id, completed_jobs, mode=mode, job_id=job_id)
			if mode == "incremental" and not target_jobs:
				if recovered_stale:
					session.commit()
				return {
					"engine_id": engine.engine_id,
					"mode": mode,
					"skipped": False,
					"synced_jobs": 0,
					"nodes_synced": 0,
					"edges_synced": 0,
				}
			if target_jobs:
				sync_svc.mark_jobs_syncing(project_id, target_jobs)
				for j in target_jobs:
					rec = sync_svc.sync_repo.get_by_key(project_id, engine.engine_id, j.job_id)
					if rec is not None:
						phase1_graph_attempts[j.job_id] = rec.attempt_count
			session.commit()
	except Exception as exc:
		if job_id is not None and engine_id_override:
			clean_eng = str(engine_id_override).strip().lower()
			err_text = sanitize_error_message(str(exc))
			try:
				with ctx.session_factory() as fail_session:
					if is_active_migration(
						SqlSystemSettingsRepository(fail_session),
						migration_id,
						for_update=True,
					):
						g_repo = SqlGraphSyncRepository(fail_session)
						prev = g_repo.get_by_key(project_id, clean_eng, job_id)
						now_fail = datetime.now(timezone.utc)
						g_repo.upsert(
							GraphSyncRecord(
								sync_id=prev.sync_id if prev else uuid4(),
								project_id=project_id,
								engine_id=clean_eng,
								detection_job_id=job_id,
								status=GraphSyncStatus.FAILED,
								nodes_synced=prev.nodes_synced if prev else 0,
								edges_synced=prev.edges_synced if prev else 0,
								source_fingerprint=prev.source_fingerprint if prev else None,
								error_message=err_text,
								attempt_count=(prev.attempt_count if prev else 0) + 1,
								synced_at=prev.synced_at if prev else None,
								created_at=prev.created_at if prev else now_fail,
								updated_at=now_fail,
							)
						)
						fail_session.commit()
			except Exception as mark_err:
				logger.warning(f"Could not persist Phase 1 FAILED graph sync record for {job_id}: {mark_err}")
		raise

	# Phase 2: pure S3 / DuckDB / Apache AGE I/O — zero OLTP DB session held open.
	try:
		job_results, nodes_synced, edges_synced = GraphSyncService.execute_sync_io(
			engine=engine,
			fact_source=fact_source,
			project_id=project_id,
			completed_jobs=completed_jobs,
			mode=mode,
			target_jobs=target_jobs,
			skip_purge=skip_purge,
		)
	except Exception as exc:
		# Phase 3 (error): open short DB session to record FAILED status (fenced by migration_id).
		with ctx.session_factory() as session:
			if migration_id and not _check_or_clear_cancelled_graph_phase3(
				session,
				migration_id=str(migration_id),
				project_id=project_id,
				engine_id=engine.engine_id,
				target_jobs=target_jobs,
				phase1_attempts=phase1_graph_attempts,
			):
				return {
					"engine_id": engine.engine_id,
					"mode": mode,
					"skipped": True,
					"synced_jobs": 0,
					"nodes_synced": 0,
					"edges_synced": 0,
				}
			sync_svc = GraphSyncService(
				engine=engine,
				fact_source=fact_source,
				sync_repo=SqlGraphSyncRepository(session),
			)
			if target_jobs:
				sync_svc.mark_jobs_failed(project_id, target_jobs, sanitize_error_message(str(exc)))
			session.commit()
		raise

	# Phase 3 (success): open short DB session to record SYNCED counts & timestamp (fenced by migration_id).
	with ctx.session_factory() as session:
		if migration_id and not _check_or_clear_cancelled_graph_phase3(
			session,
			migration_id=str(migration_id),
			project_id=project_id,
			engine_id=engine.engine_id,
			target_jobs=target_jobs,
			phase1_attempts=phase1_graph_attempts,
		):
			return {
				"engine_id": engine.engine_id,
				"mode": mode,
				"skipped": True,
				"synced_jobs": 0,
				"nodes_synced": 0,
				"edges_synced": 0,
			}
		sync_repo = SqlGraphSyncRepository(session)
		sync_svc = GraphSyncService(
			engine=engine,
			fact_source=fact_source,
			sync_repo=sync_repo,
		)
		if mode == "full_rebuild" and not completed_jobs and not skip_purge:
			sync_repo.delete_by_project(project_id, engine_id=engine.engine_id)
		else:
			sync_svc.mark_jobs_synced(project_id, job_results)
		session.commit()

	return {
		"engine_id": engine.engine_id,
		"mode": mode,
		"skipped": False,
		"synced_jobs": len(job_results),
		"nodes_synced": nodes_synced,
		"edges_synced": edges_synced,
	}


def handle_olap_sync(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Synchronize DetectionJob facts into the configured external OLAP engine with 3-phase DB hygiene (INV-008, ISS-067)."""
	project_id = UUID(str(data["project_id"]))
	mode = str(data.get("mode") or "incremental").strip().lower()
	if mode not in ("incremental", "full_rebuild"):
		raise ValueError(f"Unsupported OLAP sync mode '{mode}'. Expected 'incremental' or 'full_rebuild'.")
	job_id = UUID(str(data["job_id"])) if data.get("job_id") else None
	raise_on_failure = bool(data.get("raise_on_failure", False))
	engine_id_override = data.get("engine_id")
	use_staged_config = bool(data.get("use_staged_config", False))
	allow_archived = bool(data.get("allow_archived", False))
	skip_purge = bool(data.get("skip_purge", False))
	migration_id = data.get("migration_id")

	# Phase 1: short DB session — resolve engine, validate project, recover stale SYNCING, mark SYNCING, then CLOSE session before I/O
	targeted: List[tuple[DetectionJob, int]] = []
	try:
		with ctx.session_factory() as session:
			settings_repo = SqlSystemSettingsRepository(session)
			if not is_active_migration(settings_repo, migration_id, for_update=True):
				return OlapSyncResult(
					project_id=str(project_id),
					engine_id=str(engine_id_override or ""),
					mode=mode,
					requires_sync=False,
				).to_dict()
			resolver = _build_worker_runtime_resolver(ctx)
			eff_olap = load_effective_olap_settings(
				settings_repo,
				resolver,
				use_staged=use_staged_config,
			)
			engine = _resolve_worker_analytic_engine(
				ctx,
				session,
				engine_id_override=engine_id_override,
				use_staged_config=use_staged_config,
			)
			if not engine.requires_sync:
				return OlapSyncResult(
					project_id=str(project_id),
					engine_id=engine.engine_id,
					mode=mode,
					requires_sync=False,
				).to_dict()

			project = SqliteProjectRepository(session).get_by_id(project_id)
			if not project:
				raise LookupError(f"Project '{project_id}' not found.")
			proj_status = project.status.value if hasattr(project.status, "value") else str(project.status)
			if proj_status == ProjectStatus.ARCHIVED.value and not allow_archived:
				raise ResourceConflictError(
					f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể đồng bộ OLAP."
				)

			all_jobs = SqliteDetectionJobRepository(session).list_by_project(project_id)
			completed_jobs = [
				j for j in all_jobs
				if (j.status.value if hasattr(j.status, "value") else str(j.status)) == DetectionJobStatus.COMPLETED.value
				and bool(j.output_path)
			]
			sync_repo = SqlOlapSyncRepository(session)
			timeout_min = max(1, int(eff_olap.stale_sync_timeout_minutes or 30))
			cutoff = datetime.now(timezone.utc) - timedelta(minutes=timeout_min)
			sync_repo.fail_stale_syncing(
				engine.engine_id,
				cutoff,
				f"Tác vụ đồng bộ OLAP quá hạn ({timeout_min} phút trong trạng thái SYNCING).",
			)
			existing_by_job = {
				r.detection_job_id: r
				for r in sync_repo.list_by_project(project_id, engine_id=engine.engine_id)
			}

			if job_id is not None:
				matched = [j for j in completed_jobs if j.job_id == job_id]
				if not matched:
					raise LookupError(f"Completed DetectionJob '{job_id}' not found in project '{project_id}'.")
				target_jobs = matched
			elif mode == "full_rebuild":
				target_jobs = completed_jobs
			else:
				target_jobs = []
				for j in completed_jobs:
					rec = existing_by_job.get(j.job_id)
					if rec is None:
						target_jobs.append(j)
						continue
					st = rec.status.value if hasattr(rec.status, "value") else str(rec.status)
					if st != OlapSyncStatus.SYNCED.value or (rec.source_fingerprint and rec.source_fingerprint != str(j.output_path)):
						target_jobs.append(j)

			now = datetime.now(timezone.utc)
			for j in target_jobs:
				prev = existing_by_job.get(j.job_id)
				attempts = 1 if (mode == "full_rebuild" and job_id is None) else ((prev.attempt_count if prev else 0) + 1)
				sync_repo.upsert(OlapSyncRecord(
					project_id=project_id,
					engine_id=engine.engine_id,
					detection_job_id=j.job_id,
					status=OlapSyncStatus.SYNCING,
					records_synced=prev.records_synced if prev else 0,
					source_fingerprint=str(j.output_path or ""),
					error_message=None,
					attempt_count=attempts,
					synced_at=prev.synced_at if prev else None,
					created_at=prev.created_at if prev else now,
					updated_at=now,
				))
				targeted.append((j, attempts))
			session.commit()
	except Exception as exc:
		if job_id is not None and engine_id_override:
			clean_eng = str(engine_id_override).strip().lower()
			err_text = sanitize_error_message(str(exc))
			try:
				with ctx.session_factory() as fail_session:
					if is_active_migration(
						SqlSystemSettingsRepository(fail_session),
						migration_id,
						for_update=True,
					):
						o_repo = SqlOlapSyncRepository(fail_session)
						prev = o_repo.get_by_project_engine_job(project_id, clean_eng, job_id)
						now_fail = datetime.now(timezone.utc)
						o_repo.upsert(
							OlapSyncRecord(
								project_id=project_id,
								engine_id=clean_eng,
								detection_job_id=job_id,
								status=OlapSyncStatus.FAILED,
								records_synced=prev.records_synced if prev else 0,
								source_fingerprint=prev.source_fingerprint if prev else None,
								error_message=err_text,
								attempt_count=(prev.attempt_count if prev else 0) + 1,
								synced_at=prev.synced_at if prev else None,
								created_at=prev.created_at if prev else now_fail,
								updated_at=now_fail,
							)
						)
						fail_session.commit()
			except Exception as mark_err:
				logger.warning(f"Could not persist Phase 1 FAILED OLAP sync record for {job_id}: {mark_err}")
		raise

	# Phase 2: NO DB session open — check engine availability & stream facts to external OLAP engine
	ok, reason = engine.is_available()
	if not ok:
		unavail_msg = sanitize_error_message(reason or f"OLAP analytic engine '{engine.engine_id}' is not available.")
		if migration_id or targeted:
			with ctx.session_factory() as fail_session:
				if migration_id and not _check_or_clear_cancelled_olap_phase3(
					fail_session,
					migration_id=str(migration_id),
					project_id=project_id,
					engine_id=engine.engine_id,
					targeted=targeted,
				):
					return OlapSyncResult(
						project_id=str(project_id),
						engine_id=engine.engine_id,
						mode=mode,
						requires_sync=False,
					).to_dict()
				if targeted:
					fail_repo = SqlOlapSyncRepository(fail_session)
					done_at = datetime.now(timezone.utc)
					for j, attempts in targeted:
						fail_repo.upsert(OlapSyncRecord(
							project_id=project_id,
							engine_id=engine.engine_id,
							detection_job_id=j.job_id,
							status=OlapSyncStatus.FAILED,
							records_synced=0,
							source_fingerprint=str(j.output_path or ""),
							error_message=unavail_msg,
							attempt_count=attempts,
							updated_at=done_at,
						))
					fail_session.commit()
		raise AnalyticEngineUnavailableError(unavail_msg)

	outcomes: List[tuple[DetectionJob, int, Optional[int], Optional[str]]] = []
	purged_ok = False
	setup_error: Optional[str] = None
	try:
		engine.ensure_schema()
		if mode == "full_rebuild" and job_id is None and not skip_purge:
			engine.purge_project(project_id)
			purged_ok = True
	except Exception as exc:
		setup_error = sanitize_error_message(str(exc))
		logger.warning(f"Worker OLAP sync setup failed for project {project_id} (engine={engine.engine_id}): {setup_error}")
		for j, attempts in targeted:
			outcomes.append((j, attempts, None, setup_error))

	if setup_error is None:
		for j, attempts in targeted:
			try:
				rows_synced = int(engine.sync_job_facts(j, ctx.storage))
				outcomes.append((j, attempts, rows_synced, None))
			except Exception as exc:
				err_str = sanitize_error_message(str(exc))
				logger.warning(f"Worker OLAP sync failed for job {j.job_id} (engine={engine.engine_id}): {err_str}")
				outcomes.append((j, attempts, None, err_str))

	# Phase 3: short DB session — persist final SYNCED / FAILED state (fenced by migration_id)
	result = OlapSyncResult(
		project_id=str(project_id),
		engine_id=engine.engine_id,
		mode=mode,
		requires_sync=True,
		jobs_targeted=len(targeted),
	)
	if setup_error is not None and not targeted:
		result.errors.append(setup_error)
	with ctx.session_factory() as session:
		if migration_id and not _check_or_clear_cancelled_olap_phase3(
			session,
			migration_id=str(migration_id),
			project_id=project_id,
			engine_id=engine.engine_id,
			targeted=targeted,
		):
			return OlapSyncResult(
				project_id=str(project_id),
				engine_id=engine.engine_id,
				mode=mode,
				requires_sync=False,
			).to_dict()
		sync_repo = SqlOlapSyncRepository(session)
		if mode == "full_rebuild" and job_id is None and purged_ok and not skip_purge:
			sync_repo.delete_by_project(project_id, engine_id=engine.engine_id)
		for j, attempts, rows_synced, err_msg in outcomes:
			done_at = datetime.now(timezone.utc)
			if err_msg is None:
				sync_repo.upsert(OlapSyncRecord(
					project_id=project_id,
					engine_id=engine.engine_id,
					detection_job_id=j.job_id,
					status=OlapSyncStatus.SYNCED,
					records_synced=rows_synced or 0,
					source_fingerprint=str(j.output_path or ""),
					error_message=None,
					attempt_count=attempts,
					synced_at=done_at,
					updated_at=done_at,
				))
				result.jobs_synced += 1
				result.records_synced += rows_synced or 0
			else:
				sync_repo.upsert(OlapSyncRecord(
					project_id=project_id,
					engine_id=engine.engine_id,
					detection_job_id=j.job_id,
					status=OlapSyncStatus.FAILED,
					records_synced=0,
					source_fingerprint=str(j.output_path or ""),
					error_message=sanitize_error_message(err_msg),
					attempt_count=attempts,
					updated_at=done_at,
				))
				result.jobs_failed += 1
				result.errors.append(f"{j.job_id}: {sanitize_error_message(err_msg)}")
		session.commit()

	if raise_on_failure and (result.jobs_failed > 0 or setup_error is not None):
		raise RuntimeError(result.errors[0] if result.errors else (setup_error or "OLAP sync failed"))
	return result.to_dict()


def _build_feedback_sync_service(session: Session, ctx: WorkerContext) -> LabelFeedbackSyncService:
	return LabelFeedbackSyncService(
		dataset_repo=SqliteDatasetRepository(session),
		artifact_repo=SqliteDatasetArtifactRepository(session),
		feedback_job_repo=SqlLabelFeedbackJobRepository(session),
		config_service=LabelFeedbackConfigService(SqlSystemSettingsRepository(session)),
		file_storage=ctx.storage,
		materializer=DuckDBLabelFeedbackMaterializer(ctx.storage),
		detection_job_repo=SqliteDetectionJobRepository(session),
		case_repo=SqliteCaseRepository(session),
		audit_repo=SqliteAuditRepository(session),
		metadata_repo=SqlSystemColumnMetadataRepository(session),
		model_version_repo=SqliteModelVersionRepository(session),
		training_run_repo=SqliteTrainingRunRepository(session),
		project_repo=SqliteProjectRepository(session),
	)


def handle_label_feedback_sync(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Execute a queued LabelFeedbackJob with strict 3-phase DB hygiene (INV-008)."""
	job_id = UUID(str(data["job_id"]))

	# Phase 1: short session -> mark RUNNING and capture detached snapshot
	with ctx.session_factory() as session:
		svc = _build_feedback_sync_service(session, ctx)
		try:
			prep_ctx = svc.prepare_execution(job_id)
			session.commit()
		except Exception as exc:
			svc.record_execution_failure(job_id, exc, mark_failed_on_transient=False)
			session.commit()
			raise

	if prep_ctx is None:
		return {"job_id": str(job_id), "status": "SKIPPED_TERMINAL"}

	# Phase 2 & 3: bounded DuckDB materialization WITHOUT open DB session, then short commit session
	try:
		materializer = DuckDBLabelFeedbackMaterializer(ctx.storage)
		result = materializer.materialize_feedback_mapped(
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
		with ctx.session_factory() as session:
			svc = _build_feedback_sync_service(session, ctx)
			finalized = svc.finalize_execution(prep_ctx, result)
			session.commit()
			status_str = finalized.status.value if hasattr(finalized.status, "value") else str(finalized.status)
			return {
				"job_id": str(finalized.job_id),
				"status": status_str,
				"result_artifact_id": str(finalized.result_artifact_id) if finalized.result_artifact_id else None,
			}
	except Exception as exc:
		with ctx.session_factory() as err_session:
			svc = _build_feedback_sync_service(err_session, ctx)
			svc.record_execution_failure(job_id, exc, mark_failed_on_transient=False)
			err_session.commit()
		raise


def handle_dataset_combine(ctx: WorkerContext, data: Dict[str, Any]) -> Dict[str, Any]:
	"""Execute Combine Datasets job on QUEUE_DATA_PIPELINE with 3-phase DB hygiene (INV-008)."""
	with ctx.session_factory() as session:
		svc = _build_feedback_sync_service(session, ctx)
		prep = svc.prepare_combine(
			project_id=UUID(str(data["project_id"])),
			dataset_ids=[UUID(str(x)) for x in data["dataset_ids"]],
			dataset_name=str(data["dataset_name"]),
			actor_user_id=UUID(str(data["user_id"])),
			actor_name=str(data.get("user_name") or "system"),
			display_name=data.get("display_name"),
			description=data.get("description"),
		)
	combined = DuckDBLabelFeedbackMaterializer(ctx.storage).combine_mapped_artifacts(
		new_dataset_id=prep.new_dataset_id,
		new_artifact_id=prep.new_artifact_id,
		sources=prep.sources,
		active_metadata=prep.active_metadata,
	)
	with ctx.session_factory() as session:
		svc = _build_feedback_sync_service(session, ctx)
		new_ds, new_art = svc.finalize_combine(prep, combined)
		session.commit()
		return {
			"dataset_id": str(new_ds.dataset_id),
			"artifact_id": str(new_art.artifact_id),
		}

