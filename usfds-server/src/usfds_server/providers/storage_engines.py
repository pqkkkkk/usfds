"""FastAPI dependency providers & dynamic config loaders for OLAP/Graph storage engines (ISS-074)."""
from typing import Optional

from fastapi import Depends
from sqlalchemy.orm import Session

from usfds_core.domain.schemas.storage_engine_config import (
	GraphStorageSettings,
	OlapStorageSettings,
)
from usfds_core.services.data_management.ingestion_ports import ISecretCipher
from usfds_core.services.system import (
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
from usfds_infra.security.secret_cipher import build_secret_cipher
from usfds_infra.storage_engines import (
	SqlActiveWorkloadInspector,
	StorageEngineRuntimeResolver,
	load_effective_graph_settings,
	load_effective_olap_settings,
)
from usfds_server import dependencies as _server_deps
from usfds_server.config import settings
from usfds_server.dependencies import get_db, get_storage
from usfds_server.providers.repos import (
	get_detection_job_repo,
	get_graph_sync_repo,
	get_olap_sync_repo,
	get_project_repo,
	get_system_settings_repo,
)


def build_storage_engine_cipher() -> ISecretCipher:
	return build_secret_cipher(
		encryption_key=settings.credentials_encryption_key,
		fallback_secret=settings.jwt_secret,
		require_explicit_key=(settings.auth_mode == "required"),
	)


def build_storage_engine_runtime_resolver(
	storage: Optional[IFileStorage] = None,
) -> StorageEngineRuntimeResolver:
	return StorageEngineRuntimeResolver(
		secret_cipher=build_storage_engine_cipher(),
		file_storage=storage,
		primary_db_url=settings.db_url,
		auth_mode=settings.auth_mode,
		has_encryption_key=bool(settings.credentials_encryption_key),
		dispatch_backend=settings.dispatch_backend,
		allow_private_networks=settings.ingestion_allow_private_networks,
		allow_loopback=settings.storage_engine_allow_loopback,
		blocked_cidrs_csv=settings.ingestion_blocked_cidrs,
		olap_engine=settings.olap_engine,
		clickhouse_host=settings.clickhouse_host,
		clickhouse_port=settings.clickhouse_port,
		clickhouse_user=settings.clickhouse_user,
		clickhouse_password=settings.clickhouse_password,
		clickhouse_database=settings.clickhouse_database,
		clickhouse_secure=settings.clickhouse_secure,
		olap_sync_batch_size=settings.olap_sync_batch_size,
		olap_sync_auto=settings.olap_sync_auto,
		graph_engine=settings.graph_engine,
		age_db_url=settings.age_db_url,
		age_graph_name=settings.age_graph_name,
		graph_sync_batch_size=settings.graph_sync_batch_size,
		graph_sync_auto=settings.graph_sync_auto,
		graph_cache_max_entries=settings.graph_cache_max_entries,
		graph_cache_ttl_seconds=settings.graph_cache_ttl_seconds,
		graph_buffer_pool_mb=settings.graph_buffer_pool_mb,
		graph_super_node_degree=settings.graph_super_node_degree,
	)


def load_server_olap_settings(
	storage: Optional[IFileStorage] = None,
) -> OlapStorageSettings:
	resolver = build_storage_engine_runtime_resolver(storage)
	factory = _server_deps._session_factory
	if factory is None:
		return resolver.get_olap_env_defaults()
	with session_scope(factory) as session:
		return load_effective_olap_settings(SqlSystemSettingsRepository(session), resolver)


def load_server_graph_settings(
	storage: Optional[IFileStorage] = None,
) -> GraphStorageSettings:
	resolver = build_storage_engine_runtime_resolver(storage)
	factory = _server_deps._session_factory
	if factory is None:
		return resolver.get_graph_env_defaults()
	with session_scope(factory) as session:
		return load_effective_graph_settings(SqlSystemSettingsRepository(session), resolver)


def get_active_workload_inspector(
	session: Session = Depends(get_db),
) -> SqlActiveWorkloadInspector:
	return SqlActiveWorkloadInspector(session)


def get_storage_engine_config_service(
	settings_repo: SqlSystemSettingsRepository = Depends(get_system_settings_repo),
	storage: IFileStorage = Depends(get_storage),
) -> StorageEngineConfigService:
	return StorageEngineConfigService(
		settings_repo=settings_repo,
		runtime_resolver=build_storage_engine_runtime_resolver(storage),
		secret_cipher=build_storage_engine_cipher(),
	)


def get_storage_migration_service(
	config_service: StorageEngineConfigService = Depends(get_storage_engine_config_service),
	settings_repo: SqlSystemSettingsRepository = Depends(get_system_settings_repo),
	olap_sync_repo: SqlOlapSyncRepository = Depends(get_olap_sync_repo),
	graph_sync_repo: SqlGraphSyncRepository = Depends(get_graph_sync_repo),
	project_repo: SqliteProjectRepository = Depends(get_project_repo),
	detection_job_repo: SqliteDetectionJobRepository = Depends(get_detection_job_repo),
	workload_inspector: SqlActiveWorkloadInspector = Depends(get_active_workload_inspector),
	storage: IFileStorage = Depends(get_storage),
) -> StorageMigrationService:
	return StorageMigrationService(
		config_service=config_service,
		settings_repo=settings_repo,
		runtime_resolver=build_storage_engine_runtime_resolver(storage),
		secret_cipher=build_storage_engine_cipher(),
		olap_sync_repo=olap_sync_repo,
		graph_sync_repo=graph_sync_repo,
		project_repo=project_repo,
		detection_job_repo=detection_job_repo,
		workload_inspector=workload_inspector,
	)
