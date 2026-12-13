import base64
from datetime import datetime
from typing import Any, Literal, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from usfds_core.domain.entities.auth import ActorContext
from usfds_core.domain.entities.custom_report import CustomReport
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.services.auth.authz_service import AuthzService
from usfds_core.services.insight_report.custom_report.spec import validate_spec
from usfds_core.services.insight_report.olap_ports import AnalyticEngineUnavailableError, OlapSyncResult
from usfds_core.services.insight_report.olap_sync_service import OlapSyncService
from usfds_core.services.insight_report.service import InsightReportService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.job_queue import JOB_INSIGHT_REPORT, JOB_OLAP_SYNC, QUEUE_ANALYTICS
from usfds_server.config import settings
from usfds_server.dependencies import (
	get_actor_context,
	get_authz_service,
	get_db,
	get_insight_report_service,
	get_job_queue,
	get_olap_sync_service,
	get_storage,
)
from usfds_server.schemas.base_response import ApiResponse
from usfds_server.schemas.insight_report_api_schemas import SyncOlapEngineRequest
from usfds_server.schemas.custom_report_api_schemas import (
	CustomReportQueryRequest,
	CustomReportResponse,
	CustomReportSaveRequest,
)

router = APIRouter(prefix="/api/v1/reports", tags=["Insight & Report"])


def _parse_job_ids(job_ids_csv: Optional[str]) -> Optional[list[UUID]]:
	if not job_ids_csv or not job_ids_csv.strip():
		return None
	result: list[UUID] = []
	for token in job_ids_csv.split(","):
		clean = token.strip()
		if not clean:
			continue
		try:
			result.append(UUID(clean))
		except ValueError as err:
			raise HTTPException(
				status_code=status.HTTP_400_BAD_REQUEST,
				detail=f"Invalid job_id UUID '{clean}' in job_ids filter.",
			) from err
	return result or None


_REPORT_METHODS = {
	"overview": "get_executive_overview",
	"effectiveness": "get_effectiveness_analysis",
	"patterns": "get_typology_and_patterns",
	"executive_summary": "generate_executive_audit_report",
	"export": "export_report",
	"custom_query": "run_custom_report",
}


def _jsonable(value: Any) -> Any:
	if isinstance(value, datetime):
		return value.isoformat()
	if isinstance(value, UUID):
		return str(value)
	if isinstance(value, list):
		return [_jsonable(v) for v in value]
	return value


def _report(service: InsightReportService, operation: str, **params: Any) -> Any:
	"""Run an Insight & Report computation in-process, or on the analytics worker queue (ISS-012).

	Authorization stays in the router; only the heavy DuckDB computation moves to the worker.
	"""
	if settings.dispatch_backend != "queue":
		return getattr(service, _REPORT_METHODS[operation])(**params)
	result = get_job_queue().enqueue_and_wait(
		QUEUE_ANALYTICS,
		JOB_INSIGHT_REPORT,
		{"operation": operation, "params": {k: _jsonable(v) for k, v in params.items()}},
		job_id=f"report-{uuid4()}",
		timeout_seconds=settings.analytics_wait_timeout_seconds,
		attempts=3,
	)
	if operation == "export":
		return base64.b64decode(result["content_base64"]), result["filename"], result["media_type"]
	return result


def _handle_service_error(err: Exception) -> None:
	if isinstance(err, AnalyticEngineUnavailableError):
		raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(err)) from err
	if isinstance(err, ResourceConflictError):
		raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(err)) from err
	if isinstance(err, LookupError):
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(err)) from err
	if isinstance(err, ValueError):
		raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(err)) from err
	raise err


@router.get(
	"/engine-status",
	response_model=ApiResponse[dict[str, Any]],
	summary="Get active OLAP analytic engine status and per-project sync summary (ISS-067)",
)
def get_olap_engine_status(
	project_id: UUID = Query(..., description="Active Project ID"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	sync_service: OlapSyncService = Depends(get_olap_sync_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:read", project_id)
	try:
		status_dto = sync_service.get_engine_status(project_id)
		return ApiResponse.ok(data=status_dto.to_dict(), message="OLAP engine status retrieved successfully")
	except (AnalyticEngineUnavailableError, ResourceConflictError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.post(
	"/sync",
	response_model=ApiResponse[dict[str, Any]],
	summary="Trigger manual incremental or full_rebuild OLAP synchronization for a project (ISS-067)",
)
def sync_olap_engine(
	payload: SyncOlapEngineRequest,
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	sync_service: OlapSyncService = Depends(get_olap_sync_service),
	db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:create", payload.project_id, action="create")
	try:
		if settings.dispatch_backend == "queue":
			requires_sync, target_jobs = sync_service.prepare_queue_sync(
				payload.project_id,
				mode=payload.mode,
				job_id=payload.job_id,
			)
			if not requires_sync:
				return ApiResponse.ok(
					data=OlapSyncResult(
						project_id=str(payload.project_id),
						engine_id=sync_service.analytic_engine.engine_id,
						mode=payload.mode,
						requires_sync=False,
					).to_dict(),
					message="Động cơ OLAP hiện tại không cần đồng bộ thủ công",
				)
			if payload.mode == "incremental" and not target_jobs:
				return ApiResponse.ok(
					data={
						"project_id": str(payload.project_id),
						"engine_id": sync_service.analytic_engine.engine_id,
						"mode": payload.mode,
						"requires_sync": True,
						"queued": False,
						"job_id": None,
						"jobs_targeted": 0,
						"jobs_synced": 0,
						"jobs_failed": 0,
						"records_synced": 0,
						"errors": [],
					},
					message="Tất cả phiên phát hiện đã được đồng bộ OLAP",
				)
			db.commit()
			job_id_str = f"olap-sync-{uuid4()}"
			get_job_queue().enqueue(
				QUEUE_ANALYTICS,
				JOB_OLAP_SYNC,
				{
					"project_id": str(payload.project_id),
					"mode": payload.mode,
					"job_id": str(payload.job_id) if payload.job_id else None,
					"engine_id": sync_service.analytic_engine.engine_id,
				},
				job_id=job_id_str,
				attempts=3,
			)
			data = {
				"project_id": str(payload.project_id),
				"engine_id": sync_service.analytic_engine.engine_id,
				"mode": payload.mode,
				"requires_sync": True,
				"queued": True,
				"job_id": job_id_str,
				"jobs_targeted": len(target_jobs),
				"jobs_synced": 0,
				"jobs_failed": 0,
				"records_synced": 0,
				"errors": [],
			}
			return ApiResponse.ok(data=data, message="Đã đưa tác vụ đồng bộ OLAP vào hàng đợi")
		data = sync_service.sync_project(
			project_id=payload.project_id,
			mode=payload.mode,
			job_id=payload.job_id,
		).to_dict()
		return ApiResponse.ok(data=data, message="OLAP engine sync completed")
	except (AnalyticEngineUnavailableError, ResourceConflictError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.get(
	"/overview",
	response_model=ApiResponse[dict[str, Any]],
	summary="SUC-22: Executive Financial & Case Operations Dashboard",
)
def get_executive_overview(
	project_id: UUID = Query(..., description="Active Project ID"),
	job_ids: Optional[str] = Query(None, description="Comma-separated DetectionJob IDs filter"),
	date_from: Optional[datetime] = Query(None, description="Optional ISO start timestamp"),
	date_to: Optional[datetime] = Query(None, description="Optional ISO end timestamp"),
	label_source: Literal["VERIFIED_ONLY", "VERIFIED_WITH_DATASET_FALLBACK"] = Query(
		"VERIFIED_WITH_DATASET_FALLBACK",
		description="Ground-truth label source mode (BR-IR-02)",
	),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:read", project_id)
	try:
		parsed_jobs = _parse_job_ids(job_ids)
		data = _report(
			service, "overview",
			project_id=project_id,
			job_ids=parsed_jobs,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		return ApiResponse.ok(data=data, message="Executive overview computed successfully")
	except (AnalyticEngineUnavailableError, ResourceConflictError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.get(
	"/effectiveness",
	response_model=ApiResponse[dict[str, Any]],
	summary="SUC-23: Rule & Model Ground-Truth Performance Analysis",
)
def get_effectiveness_analysis(
	project_id: UUID = Query(..., description="Active Project ID"),
	job_ids: Optional[str] = Query(None, description="Comma-separated DetectionJob IDs filter"),
	model_version_id: Optional[UUID] = Query(None, description="Optional ModelVersion ID filter"),
	date_from: Optional[datetime] = Query(None, description="Optional ISO start timestamp"),
	date_to: Optional[datetime] = Query(None, description="Optional ISO end timestamp"),
	label_source: Literal["VERIFIED_ONLY", "VERIFIED_WITH_DATASET_FALLBACK"] = Query(
		"VERIFIED_WITH_DATASET_FALLBACK",
		description="Ground-truth label source mode (BR-IR-02)",
	),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:read", project_id)
	try:
		parsed_jobs = _parse_job_ids(job_ids)
		data = _report(
			service, "effectiveness",
			project_id=project_id,
			job_ids=parsed_jobs,
			model_version_id=model_version_id,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		return ApiResponse.ok(data=data, message="Rule & Model effectiveness computed successfully")
	except (AnalyticEngineUnavailableError, ResourceConflictError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.get(
	"/patterns",
	response_model=ApiResponse[dict[str, Any]],
	summary="SUC-24: Fraud Typologies & Temporal-Behavioral Patterns",
)
def get_typology_and_patterns(
	project_id: UUID = Query(..., description="Active Project ID"),
	job_ids: Optional[str] = Query(None, description="Comma-separated DetectionJob IDs filter"),
	date_from: Optional[datetime] = Query(None, description="Optional ISO start timestamp"),
	date_to: Optional[datetime] = Query(None, description="Optional ISO end timestamp"),
	label_source: Literal["VERIFIED_ONLY", "VERIFIED_WITH_DATASET_FALLBACK"] = Query(
		"VERIFIED_WITH_DATASET_FALLBACK",
		description="Ground-truth label source mode (BR-IR-02)",
	),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:read", project_id)
	try:
		parsed_jobs = _parse_job_ids(job_ids)
		data = _report(
			service, "patterns",
			project_id=project_id,
			job_ids=parsed_jobs,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
		)
		return ApiResponse.ok(data=data, message="Fraud typologies and patterns computed successfully")
	except (AnalyticEngineUnavailableError, ResourceConflictError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.get(
	"/sar/{case_id}",
	response_model=ApiResponse[dict[str, Any]],
	summary="SUC-25: Generate 5-section SAR Dossier preview for a Case (BR-IR-03)",
)
def get_sar_dossier(
	case_id: UUID,
	project_id: UUID = Query(..., description="Active Project ID"),
	prepared_by: Optional[str] = Query(None, description="Name/ID of report preparer"),
	reviewer_notes: str = Query("", description="Optional compliance reviewer notes"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:create", project_id, action="create")
	try:
		data = service.generate_sar_dossier(
			project_id=project_id,
			case_id=case_id,
			prepared_by=prepared_by or actor.username,
			reviewer_notes=reviewer_notes,
		)
		return ApiResponse.ok(data=data, message="SAR Dossier generated successfully")
	except (AnalyticEngineUnavailableError, ResourceConflictError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.get(
	"/executive-summary",
	response_model=ApiResponse[dict[str, Any]],
	summary="SUC-25: Generate Executive Fraud & Policy Audit Report preview",
)
def get_executive_audit_report(
	project_id: UUID = Query(..., description="Active Project ID"),
	job_ids: Optional[str] = Query(None, description="Comma-separated DetectionJob IDs filter"),
	date_from: Optional[datetime] = Query(None, description="Optional ISO start timestamp"),
	date_to: Optional[datetime] = Query(None, description="Optional ISO end timestamp"),
	label_source: Literal["VERIFIED_ONLY", "VERIFIED_WITH_DATASET_FALLBACK"] = Query(
		"VERIFIED_WITH_DATASET_FALLBACK",
	),
	prepared_by: Optional[str] = Query(None, description="Name/ID of report preparer"),
	reviewer_notes: str = Query("", description="Optional compliance reviewer notes"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:create", project_id, action="create")
	try:
		parsed_jobs = _parse_job_ids(job_ids)
		data = _report(
			service, "executive_summary",
			project_id=project_id,
			job_ids=parsed_jobs,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
			prepared_by=prepared_by or actor.username,
			reviewer_notes=reviewer_notes,
		)
		return ApiResponse.ok(data=data, message="Executive Audit Report generated successfully")
	except (AnalyticEngineUnavailableError, ResourceConflictError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.get(
	"/export",
	summary="SUC-25: Download SAR Dossier or Executive Audit Report (.md, .json, .csv, .html)",
)
def export_compliance_report(
	project_id: UUID = Query(..., description="Active Project ID"),
	report_type: Literal["sar", "executive"] = Query(..., description="Report template: sar | executive"),
	file_format: Literal["md", "json", "csv", "html"] = Query("md", description="Output file format"),
	case_id: Optional[UUID] = Query(None, description="Case ID (required when report_type == 'sar')"),
	job_ids: Optional[str] = Query(None, description="Comma-separated DetectionJob IDs filter"),
	date_from: Optional[datetime] = Query(None),
	date_to: Optional[datetime] = Query(None),
	label_source: Literal["VERIFIED_ONLY", "VERIFIED_WITH_DATASET_FALLBACK"] = Query(
		"VERIFIED_WITH_DATASET_FALLBACK",
	),
	prepared_by: Optional[str] = Query(None),
	reviewer_notes: str = Query(""),
	presigned: bool = Query(False, description="Return a presigned download URL when backed by S3"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
	storage: IFileStorage = Depends(get_storage),
) -> Any:
	authz.require_project_permission(actor, "report:export", project_id)
	try:
		parsed_jobs = _parse_job_ids(job_ids)
		file_bytes, filename, media_type = _report(
			service, "export",
			project_id=project_id,
			report_type=report_type,
			file_format=file_format,
			case_id=case_id,
			job_ids=parsed_jobs,
			date_from=date_from,
			date_to=date_to,
			label_source=label_source,
			prepared_by=prepared_by or actor.username,
			reviewer_notes=reviewer_notes,
		)
		if presigned:
			export_key = f"exports/reports/{project_id}/{filename}"
			storage.save_bytes(export_key, file_bytes)
			dl_url = storage.generate_presigned_download_url(export_key, filename=filename)
			if dl_url:
				return ApiResponse.ok(
					data={"download_url": dl_url, "filename": filename, "object_key": export_key},
					message="Compliance report export ready",
				)
		return Response(
			content=file_bytes,
			media_type=media_type,
			headers={"Content-Disposition": f'attachment; filename="{filename}"'},
		)
	except (AnalyticEngineUnavailableError, ResourceConflictError, LookupError, ValueError) as err:
		_handle_service_error(err)


# ==========================================
# ISS-069: Custom report builder (semantic layer over v_transactions)
# `/custom/catalog` and `/custom/query` are declared before `/custom/{custom_report_id}` on purpose.
# ==========================================

def _to_custom_report_response(report: CustomReport) -> CustomReportResponse:
	return CustomReportResponse(
		custom_report_id=report.custom_report_id,
		project_id=report.project_id,
		owner_id=report.owner_id,
		name=report.name,
		description=report.description,
		spec=report.spec,
		spec_version=report.spec_version,
		created_at=report.created_at,
		updated_at=report.updated_at,
	)


@router.get(
	"/custom/catalog",
	response_model=ApiResponse[dict[str, Any]],
	summary="ISS-069: Catalog of measures, dimensions, chart types and limits for the custom report builder",
)
def get_custom_report_catalog(
	project_id: UUID = Query(..., description="Active Project ID"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:read", project_id)
	return ApiResponse.ok(data=service.get_custom_report_catalog(), message="Custom report catalog")


@router.post(
	"/custom/query",
	response_model=ApiResponse[dict[str, Any]],
	summary="ISS-069: Run a custom report spec on the project's fact warehouse",
)
def run_custom_report(
	request: CustomReportQueryRequest,
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_permission(actor, "report:read", request.project_id)
	try:
		validate_spec(request.spec)  # pure: reject bad specs with 400 before anything is queued
		data = _report(
			service, "custom_query",
			project_id=request.project_id,
			spec=request.spec,
			job_ids=request.job_ids,
			date_from=request.date_from,
			date_to=request.date_to,
			label_source=request.label_source,
		)
		return ApiResponse.ok(data=data, message="Custom report computed successfully")
	except (AnalyticEngineUnavailableError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.get(
	"/custom",
	response_model=ApiResponse[list[CustomReportResponse]],
	summary="ISS-069: List saved custom reports of a project",
)
def list_custom_reports(
	project_id: UUID = Query(..., description="Active Project ID"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[list[CustomReportResponse]]:
	owner_filter = authz.resolve_project_list_owner(actor, "report:read", project_id)
	reports = [_to_custom_report_response(r) for r in service.list_custom_reports(project_id, owner_id=owner_filter)]
	return ApiResponse.ok(data=reports, message="Saved custom reports")


@router.get(
	"/custom/{custom_report_id}",
	response_model=ApiResponse[CustomReportResponse],
	summary="ISS-069: Get a saved custom report",
)
def get_custom_report(
	custom_report_id: UUID,
	project_id: UUID = Query(..., description="Active Project ID"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[CustomReportResponse]:
	authz.require_project_scope(actor, "report:read", project_id)
	try:
		report = service.get_custom_report(project_id, custom_report_id)
		authz.require_project_permission(actor, "report:read", project_id, owner_id=report.owner_id)
		return ApiResponse.ok(data=_to_custom_report_response(report), message="Saved custom report")
	except (AnalyticEngineUnavailableError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.post(
	"/custom",
	response_model=ApiResponse[CustomReportResponse],
	status_code=status.HTTP_201_CREATED,
	summary="ISS-069: Save a custom report",
)
def create_custom_report(
	request: CustomReportSaveRequest,
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[CustomReportResponse]:
	authz.require_project_permission(actor, "report:create", request.project_id, action="create")
	try:
		report = service.create_custom_report(
			project_id=request.project_id,
			owner_id=actor.user_id,
			name=request.name,
			description=request.description,
			spec=request.spec,
		)
		return ApiResponse.ok(
			data=_to_custom_report_response(report),
			message="Custom report saved",
			status_code=status.HTTP_201_CREATED,
		)
	except (AnalyticEngineUnavailableError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.put(
	"/custom/{custom_report_id}",
	response_model=ApiResponse[CustomReportResponse],
	summary="ISS-069: Update a saved custom report",
)
def update_custom_report(
	custom_report_id: UUID,
	request: CustomReportSaveRequest,
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[CustomReportResponse]:
	authz.require_project_scope(actor, "report:create", request.project_id)
	try:
		existing = service.get_custom_report(request.project_id, custom_report_id)
		authz.require_project_permission(
			actor, "report:create", request.project_id, owner_id=existing.owner_id, action="mutate"
		)
		report = service.update_custom_report(
			project_id=request.project_id,
			custom_report_id=custom_report_id,
			name=request.name,
			description=request.description,
			spec=request.spec,
		)
		return ApiResponse.ok(data=_to_custom_report_response(report), message="Custom report updated")
	except (AnalyticEngineUnavailableError, LookupError, ValueError) as err:
		_handle_service_error(err)


@router.delete(
	"/custom/{custom_report_id}",
	response_model=ApiResponse[dict[str, Any]],
	summary="ISS-069: Delete a saved custom report (configuration only; not a lineage resource)",
)
def delete_custom_report(
	custom_report_id: UUID,
	project_id: UUID = Query(..., description="Active Project ID"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InsightReportService = Depends(get_insight_report_service),
) -> ApiResponse[dict[str, Any]]:
	authz.require_project_scope(actor, "report:create", project_id)
	try:
		existing = service.get_custom_report(project_id, custom_report_id)
		authz.require_project_permission(
			actor, "report:create", project_id, owner_id=existing.owner_id, action="mutate"
		)
		service.delete_custom_report(project_id, custom_report_id)
		return ApiResponse.ok(data={"custom_report_id": str(custom_report_id)}, message="Custom report deleted")
	except (AnalyticEngineUnavailableError, LookupError, ValueError) as err:
		_handle_service_error(err)


__all__ = ["router"]
