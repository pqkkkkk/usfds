"""System Column Metadata Management endpoints (/api/v1/system-metadata)."""
from typing import List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from usfds_core.domain.entities.auth import ActorContext
from usfds_core.domain.entities.system_metadata import SystemColumnMetadata
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.ingestion_policy import IngestionPolicyConfig
from usfds_core.services.data_management.source_ingestion_service import SourceIngestionService
from usfds_core.services.data_management.system_settings_service import SystemSettingsService
from usfds_server.providers.ingestion import get_source_ingestion_service, get_system_settings_service
from usfds_server.schemas.ingestion_api_schemas import (
	ConnectionTestResponse,
	CreateDataSourceRequest,
	DataSourceConnectionResponse,
	UpdateDataSourceRequest,
	UpdateIngestionPolicyRequest,
)
from usfds_core.services.data_management.system_metadata_service import SystemMetadataService
from usfds_core.services.feedback import LabelFeedbackConfigService
from usfds_server.providers.auth import get_actor_context, require_system_permission
from usfds_server.providers.data import get_system_metadata_service
from usfds_server.providers.feedback import get_label_feedback_config_service
from usfds_server.schemas.base_response import ApiResponse
from usfds_server.schemas.system_metadata_api_schemas import (
	CreateSystemColumnRequest,
	LabelFeedbackPolicyResponse,
	SystemColumnMetadataResponse,
	UpdateLabelFeedbackPolicyRequest,
	UpdateSystemColumnRequest,
)

router = APIRouter(prefix="/api/v1/system-metadata", tags=["System Metadata"])


def _to_response(entity: SystemColumnMetadata) -> SystemColumnMetadataResponse:
	return SystemColumnMetadataResponse(
		metadata_id=entity.metadata_id,
		column_key=entity.column_key,
		display_name=entity.display_name,
		category=entity.category.value if hasattr(entity.category, "value") else str(entity.category),
		logical_type=entity.logical_type.value if hasattr(entity.logical_type, "value") else str(entity.logical_type),
		is_required=bool(entity.is_required),
		ml_role=entity.ml_role.value if hasattr(entity.ml_role, "value") else str(entity.ml_role),
		aliases=list(entity.aliases or []),
		description=entity.description,
		is_active=bool(entity.is_active),
		display_order=int(entity.display_order),
		created_at=entity.created_at,
		updated_at=entity.updated_at,
	)


@router.get(
	"/columns",
	response_model=ApiResponse[List[SystemColumnMetadataResponse]],
	summary="List canonical system and domain column metadata",
)
def list_system_columns(
	include_inactive: bool = Query(False, description="Include inactive DOMAIN columns"),
	_actor: ActorContext = Depends(get_actor_context),
	service: SystemMetadataService = Depends(get_system_metadata_service),
) -> ApiResponse[List[SystemColumnMetadataResponse]]:
	columns = service.list_columns(include_inactive=include_inactive)
	return ApiResponse.ok(
		data=[_to_response(c) for c in columns],
		message="System column metadata retrieved successfully",
	)


@router.post(
	"/columns",
	response_model=ApiResponse[SystemColumnMetadataResponse],
	status_code=status.HTTP_201_CREATED,
	summary="Create a new DOMAIN column metadata definition",
)
def create_system_column(
	request: CreateSystemColumnRequest,
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SystemMetadataService = Depends(get_system_metadata_service),
) -> ApiResponse[SystemColumnMetadataResponse]:
	try:
		created = service.create_column(
			column_key=request.column_key,
			display_name=request.display_name,
			logical_type=request.logical_type,
			is_required=request.is_required,
			ml_role=request.ml_role,
			aliases=request.aliases,
			description=request.description,
			is_active=request.is_active,
			display_order=request.display_order,
		)
		return ApiResponse.ok(
			data=_to_response(created),
			status_code=status.HTTP_201_CREATED,
			message="System column metadata created successfully",
		)
	except ValueError as exc:
		raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.patch(
	"/columns/{metadata_id}",
	response_model=ApiResponse[SystemColumnMetadataResponse],
	summary="Update a system or domain column metadata definition",
)
def update_system_column(
	metadata_id: UUID,
	request: UpdateSystemColumnRequest,
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SystemMetadataService = Depends(get_system_metadata_service),
) -> ApiResponse[SystemColumnMetadataResponse]:
	try:
		updated = service.update_column(
			metadata_id=metadata_id,
			column_key=request.column_key,
			display_name=request.display_name,
			logical_type=request.logical_type,
			is_required=request.is_required,
			ml_role=request.ml_role,
			aliases=request.aliases,
			description=request.description,
			is_active=request.is_active,
			display_order=request.display_order,
		)
		return ApiResponse.ok(
			data=_to_response(updated),
			message="System column metadata updated successfully",
		)
	except LookupError as exc:
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
	except ValueError as exc:
		raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.delete(
	"/columns/{metadata_id}",
	response_model=ApiResponse[None],
	summary="Delete a DOMAIN column metadata definition (CORE columns cannot be deleted)",
)
def delete_system_column(
	metadata_id: UUID,
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SystemMetadataService = Depends(get_system_metadata_service),
) -> ApiResponse[None]:
	try:
		service.delete_column(metadata_id)
		return ApiResponse.ok(
			data=None,
			message="System column metadata deleted successfully",
		)
	except LookupError as exc:
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
	except ValueError as exc:
		raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# --- ISS-070: ingestion policy & external data source connections (system_admin) ---------------------------
def _ingestion_http(exc: Exception) -> HTTPException:
	if isinstance(exc, LookupError):
		return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc).strip("'\""))
	if isinstance(exc, ResourceConflictError):
		return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
	return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get(
	"/ingestion-settings",
	response_model=ApiResponse[IngestionPolicyConfig],
	summary="Get the data source ingestion policy",
)
def get_ingestion_settings(
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SystemSettingsService = Depends(get_system_settings_service),
) -> ApiResponse[IngestionPolicyConfig]:
	return ApiResponse.ok(data=service.get_ingestion_policy(), message="Ingestion policy retrieved")


@router.patch(
	"/ingestion-settings",
	response_model=ApiResponse[IngestionPolicyConfig],
	summary="Update the data source ingestion policy (partial)",
)
def update_ingestion_settings(
	request: UpdateIngestionPolicyRequest,
	actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SystemSettingsService = Depends(get_system_settings_service),
) -> ApiResponse[IngestionPolicyConfig]:
	try:
		policy = service.update_ingestion_policy(
			request.model_dump(exclude_unset=True),
			updated_by_user_id=actor.user_id,
			updated_by=actor.username,
		)
	except ValueError as e:
		raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
	return ApiResponse.ok(data=policy, message="Ingestion policy updated")


@router.get(
	"/data-sources",
	response_model=ApiResponse[List[DataSourceConnectionResponse]],
	summary="List external data source connections (secrets are never returned)",
)
def list_data_sources(
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[List[DataSourceConnectionResponse]]:
	return ApiResponse.ok(
		data=[DataSourceConnectionResponse.from_entity(c) for c in service.list_connections()],
		message="Data sources retrieved",
	)


@router.post(
	"/data-sources",
	response_model=ApiResponse[DataSourceConnectionResponse],
	status_code=status.HTTP_201_CREATED,
	summary="Create an external data source connection",
)
def create_data_source(
	request: CreateDataSourceRequest,
	actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[DataSourceConnectionResponse]:
	try:
		conn = service.create_connection(
			name=request.name,
			connector_type=request.connector_type,
			user_id=actor.user_id,
			non_secret_config=request.non_secret_config,
			secret=request.secret,
			project_id=request.project_id,
		)
	except (LookupError, ValueError) as e:
		raise _ingestion_http(e)
	return ApiResponse.ok(
		data=DataSourceConnectionResponse.from_entity(conn),
		status_code=status.HTTP_201_CREATED,
		message="Data source created",
	)


@router.patch(
	"/data-sources/{connection_id}",
	response_model=ApiResponse[DataSourceConnectionResponse],
	summary="Update a data source connection (empty secret keeps the stored one)",
)
def update_data_source(
	connection_id: UUID,
	request: UpdateDataSourceRequest,
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[DataSourceConnectionResponse]:
	try:
		conn = service.update_connection(
			connection_id,
			name=request.name,
			non_secret_config=request.non_secret_config,
			secret=request.secret,
			is_active=request.is_active,
		)
	except (LookupError, ValueError) as e:
		raise _ingestion_http(e)
	return ApiResponse.ok(data=DataSourceConnectionResponse.from_entity(conn), message="Data source updated")


@router.delete(
	"/data-sources/{connection_id}",
	response_model=ApiResponse[dict],
	summary="Delete a data source connection (409 while an enabled schedule uses it)",
)
def delete_data_source(
	connection_id: UUID,
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[dict]:
	try:
		service.delete_connection(connection_id)
	except (LookupError, ValueError) as e:
		raise _ingestion_http(e)
	return ApiResponse.ok(data={"deleted": True}, message="Data source deleted")


@router.post(
	"/data-sources/{connection_id}/test",
	response_model=ApiResponse[ConnectionTestResponse],
	summary="Test connectivity of a data source",
)
def test_data_source(
	connection_id: UUID,
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[ConnectionTestResponse]:
	try:
		result = service.test_connection(connection_id)
	except (LookupError, ValueError) as e:
		raise _ingestion_http(e)
	return ApiResponse.ok(
		data=ConnectionTestResponse(ok=result.ok, message=result.message, latency_ms=result.latency_ms),
		message="Connection tested",
	)


@router.get(
	"/label-feedback-policy",
	response_model=ApiResponse[LabelFeedbackPolicyResponse],
	summary="Get configurable Label Feedback Loop policy settings and available plugin catalogs",
)
def get_label_feedback_policy(
	_actor: ActorContext = Depends(get_actor_context),
	service: LabelFeedbackConfigService = Depends(get_label_feedback_config_service),
) -> ApiResponse[LabelFeedbackPolicyResponse]:
	payload = service.get_config_with_catalog()
	return ApiResponse.ok(
		data=LabelFeedbackPolicyResponse.model_validate(payload),
		message="Label feedback policy retrieved successfully",
	)


@router.put(
	"/label-feedback-policy",
	response_model=ApiResponse[LabelFeedbackPolicyResponse],
	summary="Update Label Feedback Loop policies and readiness thresholds (Admin only)",
)
def update_label_feedback_policy(
	request: UpdateLabelFeedbackPolicyRequest,
	actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	service: LabelFeedbackConfigService = Depends(get_label_feedback_config_service),
) -> ApiResponse[LabelFeedbackPolicyResponse]:
	try:
		updated = service.update_config(
			request.model_dump(mode="json"),
			updated_by=actor.username,
			updated_by_user_id=actor.user_id,
		)
		return ApiResponse.ok(
			data=LabelFeedbackPolicyResponse.model_validate(updated),
			message="Cập nhật chính sách phản hồi nhãn thành công",
		)
	except ValueError as exc:
		raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# --- ISS-074 Runtime Storage Engines & System Maintenance Mode ----------------------------------------------
from fastapi import Query  # noqa: E402
from usfds_core.domain.exceptions import ResourceConflictError as _ResourceConflictError  # noqa: E402
from usfds_core.domain.schemas.storage_engine_config import MaintenanceStatus as _MaintenanceStatus  # noqa: E402
from usfds_core.storage.base_storage import IFileStorage as _IFileStorage  # noqa: E402
from usfds_infra.database import session_scope as _session_scope  # noqa: E402
from usfds_server import dependencies as _server_deps  # noqa: E402
from usfds_server.config import settings as _server_settings  # noqa: E402
from usfds_server.dependencies import get_storage as _get_storage  # noqa: E402
from usfds_server.providers.storage_engines import (  # noqa: E402
	build_storage_engine_runtime_resolver as _build_storage_resolver,
)
from usfds_server.schemas.storage_engine_api_schemas import (  # noqa: E402
	MaintenanceStatusResponse,
	StartStorageMigrationRequest,
	StorageEngineTestResponse,
	StorageEnginesConfigResponse,
	TestStorageEngineConnectionRequest,
	UpdateStorageEngineConfigRequest,
)
from usfds_server.services.migration_poller import (  # noqa: E402
	build_migration_services as _build_migration_services,
	dispatch_migration_jobs as _dispatch_migration_jobs,
)


def _storage_engine_http(exc: Exception) -> HTTPException:
	if isinstance(exc, _ResourceConflictError):
		return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
	if isinstance(exc, LookupError):
		return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
	return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get(
	"/maintenance-status",
	response_model=ApiResponse[MaintenanceStatusResponse],
	summary="Get public System Maintenance Mode & storage engine migration progress (authenticated users)",
)
def get_maintenance_status(
	_actor: ActorContext = Depends(get_actor_context),
	storage: _IFileStorage = Depends(_get_storage),
) -> ApiResponse[MaintenanceStatusResponse]:
	assert _server_deps._session_factory is not None
	with _session_scope(_server_deps._session_factory) as session:
		cfg_svc, mig_svc = _build_migration_services(session, storage)
		payload = cfg_svc.get_public_maintenance_status(workload_inspector=mig_svc.workload_inspector)
	return ApiResponse.ok(
		data=MaintenanceStatusResponse.model_validate(payload),
		message="Maintenance status retrieved successfully",
	)


@router.get(
	"/storage-engines/config",
	response_model=ApiResponse[StorageEnginesConfigResponse],
	summary="Get runtime OLAP/Graph storage engine config (secrets masked) & multi-project sync overview",
)
def get_storage_engines_config(
	check_availability: bool = Query(default=False, description="When true, probe external engines outside DB session"),
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	storage: _IFileStorage = Depends(_get_storage),
) -> ApiResponse[StorageEnginesConfigResponse]:
	assert _server_deps._session_factory is not None
	olap_avail = None
	graph_avail = None
	if check_availability:
		# Phase 1: short read-only session
		with _session_scope(_server_deps._session_factory) as session:
			cfg_svc, _mig = _build_migration_services(session, storage)
			olap_cfg = cfg_svc.get_olap_settings()
			graph_cfg = cfg_svc.get_graph_settings()
		# Phase 2: probe engines with zero DB session held (INV-008)
		resolver = _build_storage_resolver(storage)
		olap_reg = resolver.build_olap_registry(olap_cfg)
		graph_reg = resolver.build_graph_registry(graph_cfg)
		olap_avail = {e.engine_id: e.is_available() for e in olap_reg.list_engines()}
		graph_avail = {e.engine_id: e.is_available() for e in graph_reg.list_engines()}

	with _session_scope(_server_deps._session_factory) as session:
		cfg_svc, mig_svc = _build_migration_services(session, storage)
		view = cfg_svc.get_admin_config_view(
			project_repo=mig_svc.project_repo,
			detection_job_repo=mig_svc.detection_job_repo,
			olap_sync_repo=mig_svc.olap_sync_repo,
			graph_sync_repo=mig_svc.graph_sync_repo,
			workload_inspector=mig_svc.workload_inspector,
			check_availability=False,
			olap_availability=olap_avail,
			graph_availability=graph_avail,
		)
	return ApiResponse.ok(
		data=StorageEnginesConfigResponse.model_validate(view),
		message="Storage engine configuration retrieved successfully",
	)


@router.patch(
	"/storage-engines/config",
	response_model=ApiResponse[StorageEnginesConfigResponse],
	summary="Update non-switching OLAP/Graph storage engine parameters & encrypted credentials",
)
def update_storage_engines_config(
	request: UpdateStorageEngineConfigRequest,
	actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	storage: _IFileStorage = Depends(_get_storage),
) -> ApiResponse[StorageEnginesConfigResponse]:
	assert _server_deps._session_factory is not None
	try:
		with _session_scope(_server_deps._session_factory) as session:
			cfg_svc, mig_svc = _build_migration_services(session, storage)
			cfg_svc.update_config(
				request.domain,
				updates=request.config,
				secret_updates=request.secret,
				updated_by_user_id=actor.user_id,
				actor_username=actor.username,
			)
			view = cfg_svc.get_admin_config_view(
				project_repo=mig_svc.project_repo,
				detection_job_repo=mig_svc.detection_job_repo,
				olap_sync_repo=mig_svc.olap_sync_repo,
				graph_sync_repo=mig_svc.graph_sync_repo,
				workload_inspector=mig_svc.workload_inspector,
				check_availability=False,
			)
	except Exception as exc:
		if isinstance(exc, (_ResourceConflictError, LookupError, ValueError)):
			raise _storage_engine_http(exc)
		raise
	return ApiResponse.ok(
		data=StorageEnginesConfigResponse.model_validate(view),
		message="Cập nhật cấu hình động cơ lưu trữ thành công",
	)


@router.post(
	"/storage-engines/test-connection",
	response_model=ApiResponse[StorageEngineTestResponse],
	summary="Test connectivity of an OLAP or Graph storage engine (3-phase DB hygiene, SSRF protected)",
)
def test_storage_engine_connection(
	request: TestStorageEngineConnectionRequest,
	_actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	storage: _IFileStorage = Depends(_get_storage),
) -> ApiResponse[StorageEngineTestResponse]:
	assert _server_deps._session_factory is not None
	try:
		# Phase 1: short read-only session to merge config + decrypt stored secrets
		with _session_scope(_server_deps._session_factory) as session:
			cfg_svc, _mig = _build_migration_services(session, storage)
			clean_id, merged, plain_secrets = cfg_svc.prepare_test_connection(
				request.domain,
				request.engine_id,
				config_patch=request.config,
				secret_patch=request.secret,
			)
		# Phase 2: network health check with ZERO DB session held
		resolver = _build_storage_resolver(storage)
		result = resolver.test_engine_connection(request.domain, clean_id, merged, plain_secrets)
	except Exception as exc:
		if isinstance(exc, (_ResourceConflictError, LookupError, ValueError)):
			raise _storage_engine_http(exc)
		raise
	return ApiResponse.ok(
		data=StorageEngineTestResponse(
			ok=result.ok,
			engine_id=result.engine_id,
			domain=result.domain,
			message=result.message,
			latency_ms=result.latency_ms,
		),
		message="Storage engine connection tested",
	)


@router.post(
	"/storage-engines/migrate",
	response_model=ApiResponse[MaintenanceStatusResponse],
	summary="Validate target engine, enter Maintenance Mode (DRAINING), and start backfill migration",
)
def start_storage_engine_migration(
	request: StartStorageMigrationRequest,
	actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	storage: _IFileStorage = Depends(_get_storage),
) -> ApiResponse[MaintenanceStatusResponse]:
	assert _server_deps._session_factory is not None
	try:
		# Phase 1: check IDLE & prepare merged target config (close session before network probe)
		with _session_scope(_server_deps._session_factory) as session:
			cfg_svc, _mig = _build_migration_services(session, storage)
			cur_state = cfg_svc.get_maintenance_state()
			if cur_state.status != _MaintenanceStatus.IDLE:
				raise _ResourceConflictError(
					f"Hệ thống đang ở trạng thái bảo trì '{cur_state.status.value}', không thể bắt đầu chuyển đổi mới."
				)
			clean_id, merged, plain_secrets = cfg_svc.prepare_test_connection(
				request.domain,
				request.target_engine_id,
				config_patch=request.config,
				secret_patch=request.secret,
			)
		# Phase 2: probe target engine with ZERO DB session held
		resolver = _build_storage_resolver(storage)
		probe = resolver.test_engine_connection(request.domain, clean_id, merged, plain_secrets)
		if not probe.ok:
			raise ValueError(f"Kiểm tra kết nối tới '{clean_id}' thất bại: {probe.message}")
		# Phase 3: persist staged config & enter DRAINING atomically
		with _session_scope(_server_deps._session_factory) as session:
			cfg_svc, mig_svc = _build_migration_services(session, storage)
			mig_svc.start_migration(
				request.domain,
				clean_id,
				config_patch=request.config,
				secret_patch=request.secret,
				sync_mode=request.sync_mode,
				include_archived=request.include_archived,
				reason=request.reason,
				updated_by_user_id=actor.user_id,
				actor_username=actor.username,
			)
			pub = cfg_svc.get_public_maintenance_status(workload_inspector=mig_svc.workload_inspector)
	except Exception as exc:
		if isinstance(exc, (_ResourceConflictError, LookupError, ValueError)):
			raise _storage_engine_http(exc)
		raise
	return ApiResponse.ok(
		data=MaintenanceStatusResponse.model_validate(pub),
		message="Hệ thống đã vào chế độ bảo trì để chuẩn bị chuyển đổi động cơ lưu trữ",
	)


@router.post(
	"/storage-engines/maintenance/retry",
	response_model=ApiResponse[MaintenanceStatusResponse],
	summary="Retry only FAILED detection jobs in the current migration",
)
def retry_storage_engine_migration(
	actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	storage: _IFileStorage = Depends(_get_storage),
) -> ApiResponse[MaintenanceStatusResponse]:
	assert _server_deps._session_factory is not None
	try:
		# Phase 1: select failed jobs & mark PENDING
		with _session_scope(_server_deps._session_factory) as session:
			cfg_svc, mig_svc = _build_migration_services(session, storage)
			plan = mig_svc.retry_migration(
				updated_by_user_id=actor.user_id,
				actor_username=actor.username,
			)
		# Phase 2: dispatch outside DB session with fresh retry job IDs
		if plan.action == "DISPATCH":
			_dispatch_migration_jobs(
				_server_deps._session_factory,
				storage,
				_server_deps.get_job_queue() if _server_settings.dispatch_backend == "queue" else None,
				_server_settings.dispatch_backend,
				plan,
				is_retry=True,
			)
		# Phase 3: reconcile status (completes cutover immediately in inline/sync test mode)
		with _session_scope(_server_deps._session_factory) as session:
			cfg_svc, mig_svc = _build_migration_services(session, storage)
			if plan.action == "DISPATCH":
				mig_svc.reconcile_migrating_progress(
					updated_by_user_id=actor.user_id,
					actor_username=actor.username,
				)
			pub = cfg_svc.get_public_maintenance_status(workload_inspector=mig_svc.workload_inspector)
	except Exception as exc:
		if isinstance(exc, (_ResourceConflictError, LookupError, ValueError)):
			raise _storage_engine_http(exc)
		raise
	return ApiResponse.ok(
		data=MaintenanceStatusResponse.model_validate(pub),
		message="Đã kích hoạt thử lại các tác vụ đồng bộ bị lỗi",
	)


@router.post(
	"/storage-engines/maintenance/cancel",
	response_model=ApiResponse[MaintenanceStatusResponse],
	summary="Cancel a DRAINING or FAILED migration, discard staged config, and restore IDLE",
)
def cancel_storage_engine_migration(
	actor: ActorContext = Depends(require_system_permission("system_metadata:manage")),
	storage: _IFileStorage = Depends(_get_storage),
) -> ApiResponse[MaintenanceStatusResponse]:
	assert _server_deps._session_factory is not None
	try:
		with _session_scope(_server_deps._session_factory) as session:
			cfg_svc, mig_svc = _build_migration_services(session, storage)
			mig_svc.cancel_migration(
				updated_by_user_id=actor.user_id,
				actor_username=actor.username,
			)
			pub = cfg_svc.get_public_maintenance_status(workload_inspector=mig_svc.workload_inspector)
	except Exception as exc:
		if isinstance(exc, (_ResourceConflictError, LookupError, ValueError)):
			raise _storage_engine_http(exc)
		raise
	return ApiResponse.ok(
		data=MaintenanceStatusResponse.model_validate(pub),
		message="Đã hủy quá trình chuyển đổi và khôi phục hệ thống về trạng thái bình thường",
	)

