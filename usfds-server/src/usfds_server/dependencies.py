from typing import Generator
from uuid import UUID
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker
from usfds_core.domain.entities.enums import ExecutionType
from usfds_core.domain.entities.model import Model
from usfds_core.services.training.models.builtin_catalog import BUILTIN_MODEL_CATALOG, get_builtin_spec
from usfds_core.storage.base_storage import IFileStorage

from usfds_infra.database import (
	SqliteModelRepository,
	close_db,
	create_session_factory,
	create_postgres_engine,
	create_sqlite_engine,
	init_db,
)
from usfds_infra.job_queue import BullMQJobQueue
from usfds_infra.storage.local_storage import LocalFileStorage
from usfds_infra.storage.s3_storage import S3FileStorage
from usfds_server.config import settings

# Global singletons managed during application lifecycle
_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None
_storage: IFileStorage | None = None
_job_queue: BullMQJobQueue | None = None


SYSTEM_USER_ID = UUID("00000000-0000-0000-0000-000000000000")
BUILTIN_RANDOM_FOREST_ID = get_builtin_spec("random_forest").model_id
BUILTIN_XGBOOST_ID = get_builtin_spec("xgboost").model_id


def seed_builtin_models(session_factory: sessionmaker[Session]) -> None:
    """Pre-seed system-provided built-in models from the single catalog (P-02, ISS-068); idempotent by model_id."""
    builtins = [
        Model(
            model_id=spec.model_id,
            model_name=spec.model_name,
            user_id=None,
            display_name=spec.display_name,
            description=spec.description,
            execution_type=ExecutionType.BUILTIN,
            default_hyperparameters=dict(spec.default_hyperparameters),
            hyperparameter_schema=dict(spec.hyperparameter_schema),
        )
        for spec in BUILTIN_MODEL_CATALOG
    ]

    with session_factory() as session:
        repo = SqliteModelRepository(session)
        for m in builtins:
            existing = repo.get_by_id(m.model_id)
            if existing is None:
                repo.save(m)
            else:
                existing.display_name = m.display_name
                existing.description = m.description
                existing.default_hyperparameters = m.default_hyperparameters
                existing.hyperparameter_schema = m.hyperparameter_schema
                repo.save(existing)
        session.commit()


def _build_storage() -> IFileStorage:
    """Create the configured file storage backend ('local' or 's3')."""
    if settings.storage_backend == "s3":
        return S3FileStorage(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            public_endpoint_url=settings.s3_public_endpoint_url,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
            region=settings.s3_region,
        )
    return LocalFileStorage(base_dir=settings.storage_dir)


def get_job_queue() -> BullMQJobQueue:
    """Producer for the BullMQ queue (requires PostgreSQL via USFDS_DB_URL)."""
    global _job_queue
    if _job_queue is None:
        if not settings.db_url:
            raise RuntimeError("USFDS_DISPATCH_BACKEND=queue requires USFDS_DB_URL (PostgreSQL).")
        _job_queue = BullMQJobQueue(settings.db_url, schema=settings.bullmq_schema)
    return _job_queue


def setup_infrastructure() -> tuple[Engine, IFileStorage]:
    """Initialize database engine, run table schema creation, pre-seed built-in models, and initialize storage."""
    global _engine, _session_factory, _storage

    # 1. Setup database: PostgreSQL when USFDS_DB_URL is set, otherwise SQLite with WAL mode
    if settings.db_url:
        _engine = create_postgres_engine(db_url=settings.db_url, echo=settings.db_echo)
    else:
        _engine = create_sqlite_engine(db_path=settings.db_path, echo=settings.db_echo)
    _session_factory = create_session_factory(_engine)
    init_db(_engine)
    seed_builtin_models(_session_factory)
    from usfds_infra.database.seed_features import seed_feature_catalog
    from usfds_infra.database.seed_rbac import seed_rbac
    from usfds_infra.database.seed_system_metadata import seed_system_metadata
    from usfds_infra.security import PasswordHasher
    with _session_factory() as session:
        seed_rbac(
            session,
            bootstrap_username=settings.bootstrap_admin_username,
            bootstrap_password_hash=PasswordHasher().hash(settings.bootstrap_admin_password),
        )
        seed_system_metadata(session)
        seed_feature_catalog(session)
        session.commit()

    # 2. Setup file storage (local filesystem or S3-compatible)
    _storage = _build_storage()

    return _engine, _storage


def teardown_infrastructure() -> None:
    """Close and dispose of database connections and forget every lifecycle singleton.

    Resetting all globals (not only the engine) prevents a restarted app, e.g. a new TestClient,
    from reusing a session factory bound to a disposed engine or storage rooted at a stale directory.
    """
    global _engine, _session_factory, _storage, _job_queue
    if _engine is not None:
        close_db(_engine)
        _engine = None
    _session_factory = None
    _storage = None
    _job_queue = None


def get_storage() -> IFileStorage:
    """FastAPI dependency to retrieve the active file storage instance."""
    global _storage
    if _storage is None:
        _storage = _build_storage()
    return _storage


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency to yield a database session per request."""
    global _session_factory
    if _session_factory is None:
        setup_infrastructure()

    assert _session_factory is not None
    session = _session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# --- Providers (append-only hot spot) ---------------------------------------------------------------------
# Repository getters: usfds_server/providers/repos.py. Service providers: usfds_server/providers/<domain>.py.
# Imported at the bottom on purpose: providers import get_db / get_storage / get_job_queue from this module.
from usfds_server.providers.repos import (  # noqa: E402
	get_artifact_repo,
	get_case_repo,
	get_dataset_repo,
	get_detection_job_repo,
	get_feature_repo,
	get_feature_set_repo,
	get_graph_sync_repo,
	get_label_feedback_job_repo,
	get_model_repo,
	get_model_version_repo,
	get_olap_sync_repo,
	get_project_repo,
	get_rule_repo,
	get_rule_version_repo,
	get_system_metadata_repo,
	get_system_settings_repo,
	get_training_run_repo,
)
from usfds_server.providers.project import get_project_management_service  # noqa: E402
from usfds_server.providers.feature import get_feature_management_service  # noqa: E402
from usfds_server.providers.data import get_data_management_service, get_system_metadata_service  # noqa: E402
from usfds_server.providers.feedback import (  # noqa: E402
	get_label_feedback_config_service,
	get_label_feedback_sync_service,
)
from usfds_server.providers.rule import get_rule_executor, get_rule_manager  # noqa: E402
from usfds_server.providers.training import get_training_service  # noqa: E402
from usfds_server.providers.detection import get_inference_service  # noqa: E402
from usfds_server.providers.insight import (  # noqa: E402
	get_active_analytic_engine,
	get_analytic_engine_registry,
	get_insight_report_service,
	get_olap_sync_service,
)
from usfds_server.providers.auth import (  # noqa: E402
	get_actor_context,
	get_auth_service,
	get_authz_service,
	get_current_user,
	require_system_permission,
)
from usfds_server.providers.storage_engines import (  # noqa: E402
	get_active_workload_inspector,
	get_storage_engine_config_service,
	get_storage_migration_service,
)

__all__ = [
	"setup_infrastructure",
	"teardown_infrastructure",
	"get_storage",
	"get_job_queue",
	"get_db",
	"get_project_repo",
	"get_dataset_repo",
	"get_artifact_repo",
	"get_rule_repo",
	"get_rule_version_repo",
	"get_model_repo",
	"get_model_version_repo",
	"get_training_run_repo",
	"get_detection_job_repo",
    "get_case_repo",
	"get_project_management_service",
	"get_rule_manager",
	"get_rule_executor",
	"get_data_management_service",
	"get_training_service",
	"get_inference_service",
	"get_insight_report_service",
	"get_olap_sync_repo",
	"get_olap_sync_service",
	"get_active_analytic_engine",
	"get_analytic_engine_registry",
	"get_system_metadata_repo",
	"get_system_metadata_service",
	"get_system_settings_repo",
	"get_label_feedback_job_repo",
	"get_label_feedback_config_service",
	"get_label_feedback_sync_service",
	"get_graph_sync_repo",
	"get_active_workload_inspector",
	"get_storage_engine_config_service",
	"get_storage_migration_service",
]
