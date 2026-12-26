from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware
import uvicorn
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

from usfds_core.domain.entities.auth import AuthenticationError, PermissionDeniedError
from usfds_core.domain.schemas.storage_engine_config import MaintenanceStatus
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.database import SqlSystemSettingsRepository, session_scope
from usfds_infra.job_queue import QueueWaitTimeoutError
from usfds_infra.storage.local_storage import LocalFileStorage
from usfds_infra.storage_engines import read_maintenance_state
from usfds_server.config import settings
from usfds_server.dependencies import (
    get_db,
    get_storage,
    setup_infrastructure,
    teardown_infrastructure,
)

from usfds_server.routers.investigation_router import blacklist_router, router as investigation_router
from usfds_server.routers import network_graph_router
from usfds_server.routers import (
	auth_router,
	dataset_router,
	detection_router,
	feature_router,
	ingestion_router,
	insight_report_router,
	project_router,
	rbac_router,
	rule_router,
	storage_router,
	system_metadata_router,
	training_router,
	user_router,
)
from usfds_server.schemas.base_response import ApiResponse

from usfds_server.services.feedback_poller import LabelFeedbackPoller
from usfds_server.services.migration_poller import StorageMigrationPoller
from usfds_server.services.remote_poller import RemoteTrainingPoller
from usfds_server.services.ingestion_scheduler import IngestionSchedulerPoller
from usfds_server.providers.ingestion import get_ingestion_runtime, ingestion_job_queue
from usfds_server.providers.training import get_remote_provider_registry
from usfds_server import dependencies as _server_deps


def _read_current_maintenance_state():
    factory = _server_deps._session_factory
    if factory is None:
        return None
    with session_scope(factory) as session:
        return read_maintenance_state(SqlSystemSettingsRepository(session))


def _is_maintenance_allowlisted(path: str) -> bool:
    if not path.startswith("/api/v1/"):
        return True
    if path == "/api/v1/auth" or path.startswith("/api/v1/auth/"):
        return True
    if path == "/api/v1/system-metadata/maintenance-status":
        return True
    if path == "/api/v1/system-metadata/storage-engines" or path.startswith("/api/v1/system-metadata/storage-engines/"):
        return True
    if path == "/api/v1/system-metadata/maintenance" or path.startswith("/api/v1/system-metadata/maintenance/"):
        return True
    return False


class MaintenanceModeMiddleware(BaseHTTPMiddleware):
    """Block business endpoints with 503 while System Maintenance Mode is active (DRAINING/MIGRATING/FAILED)."""

    async def dispatch(self, request: Request, call_next):
        if request.method != "OPTIONS" and not _is_maintenance_allowlisted(request.url.path):
            m_state = await run_in_threadpool(_read_current_maintenance_state)
            if m_state is not None and m_state.status != MaintenanceStatus.IDLE:
                msg = (
                    "Hệ thống đang ở chế độ bảo trì chuyển đổi động cơ lưu trữ "
                    f"({m_state.status.value}: {m_state.target_engine_id or ''}). Vui lòng thử lại sau."
                )
                return JSONResponse(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    headers={"Retry-After": "30"},
                    content=ApiResponse(
                        success=False,
                        statusCode=status.HTTP_503_SERVICE_UNAVAILABLE,
                        data={
                            "maintenance_status": m_state.status.value,
                            "domain": m_state.domain.value if m_state.domain is not None else None,
                            "target_engine_id": m_state.target_engine_id,
                        },
                        message=msg,
                        error=msg,
                    ).model_dump(by_alias=True),
                )
        return await call_next(request)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Initialize DB tables and Storage directories
    setup_infrastructure()
    remote_poller: RemoteTrainingPoller | None = None
    if settings.remote_poller_enabled:
        from usfds_server.services.remote_poller import set_active_remote_poller

        remote_poller = RemoteTrainingPoller(
            session_factory_getter=lambda: _server_deps._session_factory,
            provider_registry_getter=lambda: get_remote_provider_registry(get_storage()),
            storage_getter=get_storage,
            interval_seconds=settings.remote_poll_interval_seconds,
        )
        remote_poller.start()
        set_active_remote_poller(remote_poller)
    ingestion_poller: IngestionSchedulerPoller | None = None
    if settings.ingestion_scheduler_enabled:
        ingestion_poller = IngestionSchedulerPoller(
            session_factory_getter=lambda: _server_deps._session_factory,
            storage_getter=get_storage,
            runtime_getter=get_ingestion_runtime,
            job_queue_getter=ingestion_job_queue,
            interval_seconds=settings.ingestion_scheduler_tick_seconds,
        )
        ingestion_poller.start()
    feedback_poller: LabelFeedbackPoller | None = None
    if settings.feedback_poller_enabled:
        feedback_poller = LabelFeedbackPoller(
            session_factory_getter=lambda: _server_deps._session_factory,
            storage_getter=lambda: get_storage(),
            job_queue_getter=lambda: _server_deps.get_job_queue(),
            dispatch_backend_getter=lambda: settings.dispatch_backend,
            interval_seconds=settings.feedback_poll_interval_seconds,
        )
        feedback_poller.start()
    migration_poller: StorageMigrationPoller | None = None
    if settings.maintenance_poller_enabled:
        migration_poller = StorageMigrationPoller(
            session_factory_getter=lambda: _server_deps._session_factory,
            storage_getter=lambda: get_storage(),
            job_queue_getter=lambda: _server_deps.get_job_queue(),
            dispatch_backend_getter=lambda: settings.dispatch_backend,
            interval_seconds=settings.maintenance_poll_interval_seconds,
        )
        migration_poller.start()
    yield
    # Shutdown: Stop background pollers and clean up connections
    if migration_poller is not None:
        await migration_poller.stop()
    if feedback_poller is not None:
        await feedback_poller.stop()
    if ingestion_poller is not None:
        await ingestion_poller.stop()
    if remote_poller is not None:
        from usfds_server.services.remote_poller import set_active_remote_poller

        set_active_remote_poller(None)
        await remote_poller.stop()
    teardown_infrastructure()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Backend API server for USFDS desktop and local environments.",
    lifespan=lifespan,
)

def build_cors_options(cors_origins: str) -> tuple[list[str], bool]:
    """Parse comma-separated CORS origins; disable credentials when wildcard '*' is used (ISS-014)."""
    origins = [origin.strip() for origin in (cors_origins or "").split(",") if origin.strip()]
    if not origins or "*" in origins:
        return ["*"], False
    return origins, True


_cors_origins, _cors_allow_credentials = build_cors_options(settings.cors_origins)

# Register MaintenanceModeMiddleware BEFORE CORSMiddleware so CORS runs outermost and attaches headers to 503 responses.
app.add_middleware(MaintenanceModeMiddleware)

# Enable CORS for desktop and web clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content=ApiResponse.fail(
            error=exc.detail if isinstance(exc.detail, str) else str(exc.detail),
            status_code=exc.status_code,
        ).model_dump(by_alias=True),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    error_msg = "; ".join(
        f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in exc.errors()
    )
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content=ApiResponse.fail(
            error=error_msg,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            message="Request validation error",
        ).model_dump(by_alias=True),
    )


@app.exception_handler(AuthenticationError)
async def auth_exception_handler(request: Request, exc: AuthenticationError):
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content=ApiResponse.fail(
            error=str(exc),
            status_code=status.HTTP_401_UNAUTHORIZED,
            message="Unauthorized",
        ).model_dump(by_alias=True),
    )


@app.exception_handler(PermissionDeniedError)
async def permission_exception_handler(request: Request, exc: PermissionDeniedError):
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content=ApiResponse.fail(
            error=str(exc),
            status_code=status.HTTP_403_FORBIDDEN,
            message="Forbidden",
        ).model_dump(by_alias=True),
    )


@app.exception_handler(QueueWaitTimeoutError)
async def queue_timeout_exception_handler(request: Request, exc: QueueWaitTimeoutError):
    message = (
        "Tác vụ quá thời gian chờ và đã bị hủy, vui lòng thử lại"
        if exc.cancelled
        else "Tác vụ vẫn đang chạy nền, vui lòng tải lại danh sách sau ít phút"
    )
    return JSONResponse(
        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        content=ApiResponse(
            success=False,
            statusCode=status.HTTP_504_GATEWAY_TIMEOUT,
            data={"job_id": exc.job_id},
            message=message,
            error=message,
        ).model_dump(by_alias=True),
    )


# Register routers
app.include_router(auth_router.router)
app.include_router(user_router.router)
app.include_router(rbac_router.router)
app.include_router(project_router)
# ISS-070: must precede dataset_router so static paths (/sources, /ingest/*) win over `/{dataset_id}`.
app.include_router(ingestion_router.router)
app.include_router(dataset_router)
app.include_router(rule_router)
app.include_router(training_router)
app.include_router(investigation_router)
app.include_router(blacklist_router)
app.include_router(network_graph_router.router)
app.include_router(detection_router)
app.include_router(insight_report_router)
app.include_router(storage_router)
app.include_router(system_metadata_router.router)
app.include_router(feature_router.router)
app.include_router(feature_router.feature_set_router)


@app.get("/health", tags=["System"])
@app.get("/api/health", tags=["System"])
def health_check(
    db: Session = Depends(get_db),
    storage: IFileStorage = Depends(get_storage),
) -> Dict[str, Any]:
    """Health check endpoint validating the database connection and file storage backend."""
    db_type = db.get_bind().dialect.name
    database: Dict[str, Any] = {"status": "connected", "type": db_type}
    try:
        db.execute(text("SELECT 1")).scalar()
        if db_type == "sqlite":
            database["path"] = settings.db_path
            database["journal_mode"] = str(db.execute(text("PRAGMA journal_mode;")).scalar()).upper()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database check failed: {e}")

    if isinstance(storage, LocalFileStorage):
        storage_accessible = storage.base_dir.is_dir()
        storage_info: Dict[str, Any] = {"type": "local_filesystem", "base_dir": str(storage.base_dir)}
    else:
        storage_accessible = bool(getattr(storage, "ping", lambda: True)())
        storage_info = {"type": "s3", "bucket": getattr(storage, "bucket", None)}

    return {
        "status": "healthy",
        "app": settings.app_name,
        "version": settings.app_version,
        "database": database,
        "storage": {"status": "ready" if storage_accessible else "error", **storage_info},
    }


def run_server():
    """CLI Entrypoint to start the server."""
    uvicorn.run(
        "usfds_server.api:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    run_server()
