"""Wiring and 3-phase execution of `SourceIngestionService` for server (sync mode) and worker (queue mode).

DB hygiene (INV-008): phase 1 and phase 3 each use a short session; the network extraction (phase 2) holds NO session.
Auto-detect runs in a fourth short session AFTER phase 3 committed, so a queued worker can see the new RAW artifact.
"""
import logging
from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from usfds_core.domain.entities.enums import DataSourceType, IngestionRunStatus
from usfds_core.domain.entities.ingestion import IngestionRun
from usfds_core.services.auth.authz_service import AuthzService
from usfds_core.services.data_management.executor import DataIngestionExecutor
from usfds_core.services.data_management.ingestion import DatasetIngestionService
from usfds_core.services.data_management.ingestion_ports import DataSourceConnectorRegistry, ISecretCipher
from usfds_core.services.data_management.source_ingestion_service import PullExecutor, SourceIngestionService
from usfds_core.services.data_management.system_settings_service import SystemSettingsService
from usfds_core.services.inference.inference_service import InferenceService
from usfds_core.services.rule_engine.manager import RuleManager
from usfds_core.storage.base_storage import IFileStorage
from usfds_core.storage.staging import cleanup_staged_upload
from usfds_infra.database import (
	SqlDataSourceConnectionRepository,
	SqlFeatureRepository,
	SqlIngestionApiKeyRepository,
	SqlIngestionRunRepository,
	SqlIngestionScheduleRepository,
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
from usfds_infra.database.case_repositories import SqliteBlacklistRepository, SqliteCaseRepository
from usfds_infra.database.repos.auth import (
	SqlPermissionRepository,
	SqlProjectMemberRepository,
	SqlRoleRepository,
	SqlUserRepository,
)
from usfds_infra.job_queue.dispatchers import QueueBatchInferenceDispatcher

logger = logging.getLogger(__name__)


def _detection_starter(session: Session, storage: IFileStorage, job_queue: Optional[Any]):
	"""Return `starter(run) -> detection_job_id` backed by `InferenceService` on `session`."""

	def start(run: IngestionRun) -> Optional[UUID]:
		project_repo = SqliteProjectRepository(session)
		feature_repo = SqlFeatureRepository(session)
		service = InferenceService(
			file_storage=storage,
			dispatcher=QueueBatchInferenceDispatcher(job_queue) if job_queue is not None else None,
			detection_job_repo=SqliteDetectionJobRepository(session),
			project_repo=project_repo,
			dataset_repo=SqliteDatasetRepository(session),
			artifact_repo=SqliteDatasetArtifactRepository(session),
			model_repo=SqliteModelRepository(session),
			model_version_repo=SqliteModelVersionRepository(session),
			training_run_repo=SqliteTrainingRunRepository(session),
			rule_manager=RuleManager(
				rule_repo=SqliteRuleRepository(session),
				version_repo=SqliteRuleVersionRepository(session),
				project_repo=project_repo,
				feature_repo=feature_repo,
			),
			case_repo=SqliteCaseRepository(session),
			feature_repo=feature_repo,
			blacklist_repo=SqliteBlacklistRepository(session),
		)
		options = run.options
		model_version_id = options.get("model_version_id")
		job = service.start_detection_job(
			project_id=run.project_id,
			target_artifact_id=run.artifact_id,
			model_version_id=UUID(str(model_version_id)) if model_version_id else None,
			use_rules=bool(options.get("use_rules", True)),
			score_threshold=options.get("score_threshold"),
			job_name=f"auto-{options.get('schedule_name') or options.get('dataset_name') or 'ingest'}-{str(run.run_id)[:8]}",
			user_name=str(options.get("user_name") or "ingestion"),
			user_id=run.user_id,
		)
		return job.job_id

	return start


def _owner_validator(session: Session):
	"""Re-check that a run's owner is ACTIVE and still holds `dataset:create` (+ `detection:create`) on the project."""
	authz = AuthzService(
		user_repo=SqlUserRepository(session),
		role_repo=SqlRoleRepository(session),
		permission_repo=SqlPermissionRepository(session),
		member_repo=SqlProjectMemberRepository(session),
	)

	def validate(user_id: UUID, project_id: UUID, auto_detect: bool) -> None:
		actor = authz.get_actor_context(user_id)  # raises AuthenticationError for disabled users
		authz.require_project_permission(actor, "dataset:create", project_id, action="create")
		if auto_detect:
			authz.require_project_permission(actor, "detection:create", project_id, action="create")

	return validate


def build_source_ingestion_service(
	session: Session,
	storage: IFileStorage,
	cipher: ISecretCipher,
	registry: DataSourceConnectorRegistry,
	job_queue: Optional[Any] = None,
) -> SourceIngestionService:
	"""Assemble the service on one DB session. `job_queue` set => auto-detect is queued, otherwise runs inline."""
	project_repo = SqliteProjectRepository(session)
	importer = DatasetIngestionService(
		file_storage=storage,
		artifact_repo=SqliteDatasetArtifactRepository(session),
		dataset_repo=SqliteDatasetRepository(session),
		project_repo=project_repo,
	)
	return SourceIngestionService(
		connection_repo=SqlDataSourceConnectionRepository(session),
		schedule_repo=SqlIngestionScheduleRepository(session),
		run_repo=SqlIngestionRunRepository(session),
		api_key_repo=SqlIngestionApiKeyRepository(session),
		project_repo=project_repo,
		registry=registry,
		cipher=cipher,
		settings_service=SystemSettingsService(SqlSystemSettingsRepository(session)),
		dataset_importer=importer,
		file_storage=storage,
		detection_starter=_detection_starter(session, storage, job_queue),
		owner_validator=_owner_validator(session),
		rollback=session.rollback,
		release_session=session.commit,
	)


def _summary(run: IngestionRun) -> Dict[str, Any]:
	return {
		"run_id": str(run.run_id),
		"status": run.status.value,
		"dataset_id": str(run.dataset_id) if run.dataset_id else None,
		"artifact_id": str(run.artifact_id) if run.artifact_id else None,
		"rows_ingested": run.rows_ingested,
		"detection_job_id": run.result_meta.get("detection_job_id"),
		"error": run.error_message,
	}


def fail_pending_run(
	session_factory: sessionmaker,
	storage: IFileStorage,
	cipher: ISecretCipher,
	registry: DataSourceConnectorRegistry,
	run_id: UUID,
	reason: str,
) -> None:
	"""Mark a run FAILED in its own session (e.g. the enqueue failed) so it does not block its schedule."""
	with session_factory() as session:
		build_source_ingestion_service(session, storage, cipher, registry).fail_run(run_id, reason)
		session.commit()


def execute_ingestion_run(
	session_factory: sessionmaker,
	storage: IFileStorage,
	cipher: ISecretCipher,
	registry: DataSourceConnectorRegistry,
	run_id: UUID,
	job_queue: Optional[Any] = None,
) -> Dict[str, Any]:
	"""Run one IngestionRun to a terminal state. Source errors are recorded on the run (FAILED), never raised."""

	def _service(session: Session) -> SourceIngestionService:
		return build_source_ingestion_service(session, storage, cipher, registry, job_queue)

	prepared_import = None
	plan = None
	pull_result = None

	with session_factory() as session:  # phase 1: validate, mark RUNNING, decrypt secret / prepare push import
		svc = _service(session)
		run = svc.get_run(run_id)
		if run.status == IngestionRunStatus.RUNNING:  # redelivered after a worker crash: recover once it is stale
			svc.fail_if_stale(run_id)
			session.commit()
			run = svc.get_run(run_id)
		if run.status != IngestionRunStatus.PENDING:
			return _summary(run)  # redelivered / already handled
		if run.source_type == DataSourceType.PUSH_API:
			prepared_import = svc.prepare_push_import(run_id)
			run = svc.get_run(run_id)
			session.commit()
		else:
			plan = svc.begin_run(run_id)
			run = svc.get_run(run_id)
			session.commit()

	if plan is not None:
		try:  # phase 2a: network I/O with NO DB session held
			pull_result = PullExecutor(registry, storage).execute(plan)
		except Exception as exc:
			from usfds_core.services.data_management.source_ingestion_service import _scrub

			with session_factory() as session:
				run = _service(session).fail_run(run_id, _scrub(f"{type(exc).__name__}: {exc}", plan.secret))
				session.commit()
			return _summary(run)
		with session_factory() as session:  # short prepare between pull & DuckDB import
			run, prepared_import = _service(session).prepare_pull_import(run_id, pull_result, plan.staged_path)
			session.commit()
		if prepared_import is None:
			return _summary(run)

	if prepared_import is not None:
		try:  # phase 2b: DuckDB profile / schema validation / storage upload with NO DB session held
			import_result = DataIngestionExecutor(storage).execute(prepared_import.payload)
		except Exception as exc:
			with session_factory() as session:
				run = _service(session).fail_run(run_id, f"{type(exc).__name__}: {exc}")
				session.commit()
			return _summary(run)

		with session_factory() as session:  # phase 3: lock schema if first, save Dataset + RAW artifact, advance watermark
			run = _service(session).complete_import_run(
				run_id,
				prepared_import,
				import_result,
				max_watermark=pull_result.max_watermark if pull_result is not None else None,
				auto_detect=False,
			)
			session.commit()

		if run.status == IngestionRunStatus.COMPLETED:
			cleanup_staged_upload(storage, prepared_import.source_path)

	if run.status == IngestionRunStatus.COMPLETED and run.options.get("auto_detect"):
		try:
			with session_factory() as session:  # phase 4: after commit, so queued workers can see the artifact
				run = _service(session).run_auto_detect(run_id)
				session.commit()
		except Exception as exc:
			logger.warning("auto_detect phase failed for run %s: %s", run_id, exc)
	return _summary(run)


def build_ingestion_runtime(
	*,
	encryption_key: Optional[str],
	jwt_secret: str,
	auth_mode: str,
	allow_private_networks: bool,
	blocked_cidrs_csv: str,
	allow_sqlite: bool,
	own_database_urls: Any = (),
) -> tuple[ISecretCipher, DataSourceConnectorRegistry]:
	"""Build the secret cipher and connector registry from deployment settings (shared by server and worker).

	`own_database_urls` lists USFDS's own OLTP database URLs, which connectors must refuse to read (INV-004).
	In `required` auth mode a missing `USFDS_CREDENTIALS_ENCRYPTION_KEY` disables secret storage instead of
	silently deriving a key from the JWT secret.
	"""
	from usfds_infra.ingestion.factory import build_data_source_registry
	from usfds_infra.ingestion.network_guard import parse_blocked_cidrs
	from usfds_infra.security.secret_cipher import build_secret_cipher

	cipher = build_secret_cipher(
		encryption_key=encryption_key,
		fallback_secret=jwt_secret,
		require_explicit_key=str(auth_mode).lower() == "required",
	)
	registry = build_data_source_registry(
		allow_sqlite=allow_sqlite,
		allow_private_networks=allow_private_networks,
		blocked_cidrs=parse_blocked_cidrs(blocked_cidrs_csv),
		forbidden_database_urls=tuple(u for u in own_database_urls if u),
	)
	return cipher, registry
