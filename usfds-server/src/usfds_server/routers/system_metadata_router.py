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
