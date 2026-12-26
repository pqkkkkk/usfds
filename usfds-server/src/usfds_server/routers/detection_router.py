import json
import math
import shutil
import tempfile
from pathlib import Path
from typing import List, Optional
from uuid import UUID
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
import pandas as pd
from sqlalchemy.orm import Session

from usfds_core.domain.entities.auth import ActorContext
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.repositories.base_user_repo import IUserRepository
from usfds_core.services.auth.authz_service import AuthzService
from usfds_core.services.inference.inference_service import InferenceService
from usfds_core.services.project_management.project_service import ProjectManagementService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.storage.local_storage import LocalFileStorage
from usfds_server.dependencies import get_actor_context, get_authz_service, get_db, get_project_management_service, get_storage, get_inference_service
from usfds_server.providers.auth import get_user_repo
from usfds_server.routers.investigation_router import _project, _source_frame, get_actor, ingest_request
from usfds_server.schemas.investigation_api_schemas import CaseIntakeRequest, TransactionSnapshot
from usfds_server.schemas.base_response import ApiResponse, CursorPage, ResourceOwnerDto
from usfds_server.schemas.pagination import (
	DEFAULT_PAGE_LIMIT,
	MAX_PAGE_LIMIT,
	paginate_cursor,
	resolve_owners,
)
from usfds_server.schemas.detection_api_schemas import (
	DetectionJobResponse,
	DetectionJobResultsResponse,
	DetectionTransactionRecordResponse,
	SendToInvestigationRequest,
	StartDetectionJobRequest,
	TriggeredRuleDetailResponse,
)

router = APIRouter(prefix="/api/v1/detection", tags=["Detection & Inference"])


def _to_job_response(
	job: DetectionJob,
	owner: Optional[ResourceOwnerDto] = None,
) -> DetectionJobResponse:
	status_str = (
		job.status.value
		if hasattr(job.status, "value")
		else str(job.status)
	)
	return DetectionJobResponse(
		job_id=job.job_id,
		project_id=job.project_id,
		user_id=job.user_id,
		owner=owner,
		deployment_id=job.deployment_id,
		target_artifact_id=job.target_artifact_id,
		model_version_id=job.model_version_id,
		job_name=job.job_name,
		input_path=job.input_path,
		output_path=job.output_path,
		score_threshold=job.score_threshold,
		use_rules=job.use_rules,
		decision_policy=job.decision_policy,
		status=status_str,
		total_records=job.total_records,
		fraud_records=job.fraud_records,
		fraud_rate=job.fraud_rate,
		summary_metrics=job.summary_metrics,
		execution_time_seconds=job.execution_time_seconds,
		error_message=job.error_message,
		created_by=job.created_by,
		created_at=job.created_at,
		started_at=job.started_at,
		completed_at=job.completed_at,
	)


@router.get(
	"/jobs",
	response_model=ApiResponse[CursorPage[DetectionJobResponse]],
	summary="List batch detection jobs for a project with cursor pagination (SUC-19)",
)
def list_detection_jobs(
	project_id: UUID = Query(..., description="Project ID to query detection jobs for"),
	job_status: Optional[str] = Query(None, alias="status", description="Optional status filter"),
	limit: int = Query(DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
	cursor: Optional[str] = Query(None, description="Opaque pagination cursor"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InferenceService = Depends(get_inference_service),
	user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[CursorPage[DetectionJobResponse]]:
	owner_filter = authz.resolve_project_list_owner(actor, "detection:read", project_id)
	jobs = [
		j
		for j in service.list_detection_jobs(project_id=project_id, status=job_status)
		if owner_filter is None or j.user_id == owner_filter
	]
	page_items, next_cursor = paginate_cursor(
		jobs,
		limit=limit,
		cursor=cursor,
		key_fn=lambda j: j.job_id,
	)
	owners = resolve_owners(user_repo, (j.user_id for j in page_items))
	return ApiResponse.ok(
		data=CursorPage(
			items=[_to_job_response(j, owner=owners.get(j.user_id)) for j in page_items],
			nextCursor=next_cursor,
		),
		message=f"Retrieved {len(page_items)} detection jobs",
	)


@router.post(
	"/jobs",
	response_model=ApiResponse[DetectionJobResponse],
	status_code=status.HTTP_201_CREATED,
	summary="Start a hybrid batch detection job on a RAW artifact or direct file path (SUC-15)",
)
def start_detection_job(
	request: StartDetectionJobRequest,
	idempotency_key_header: Optional[str] = Header(default=None, alias="Idempotency-Key"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InferenceService = Depends(get_inference_service),
	pm_service: ProjectManagementService = Depends(get_project_management_service),
	user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[DetectionJobResponse]:
	authz.require_project_permission(actor, "detection:create", request.project_id, action="create")
	if request.save_as_project_default:
		authz.require_project_scope(actor, "project:update", request.project_id)
		try:
			existing_proj, _ = pm_service.get_project_with_stats(request.project_id)
		except LookupError as e:
			raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
		authz.require_project_permission(
			actor,
			"project:update",
			request.project_id,
			owner_id=existing_proj.user_id,
			action="mutate",
		)
	effective_idempotency_key = (
		idempotency_key_header.strip()
		if idempotency_key_header and idempotency_key_header.strip()
		else request.idempotency_key
	)
	try:
		job = service.start_detection_job(
			project_id=request.project_id,
			target_artifact_id=request.target_artifact_id,
			input_file_path=request.input_file_path,
			model_version_id=request.model_version_id,
			use_rules=request.use_rules,
			score_threshold=request.score_threshold,
			decision_policy=request.decision_policy,
			save_as_project_default=request.save_as_project_default,
			job_name=request.job_name,
			user_name=actor.username,
			user_id=actor.user_id,
			idempotency_key=effective_idempotency_key,
		)
		owner = resolve_owners(user_repo, [job.user_id]).get(job.user_id)
		return ApiResponse.ok(
			data=_to_job_response(job, owner=owner),
			status_code=status.HTTP_201_CREATED,
			message=f"Detection job '{job.job_name}' completed with status {job.status}",
		)
	except FileNotFoundError as e:
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
	except ResourceConflictError as e:
		raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
	except ValueError as e:
		err_msg = str(e)
		code = status.HTTP_404_NOT_FOUND if "not found" in err_msg.lower() else status.HTTP_400_BAD_REQUEST
		raise HTTPException(status_code=code, detail=err_msg)


@router.get(
	"/jobs/{job_id}",
	response_model=ApiResponse[DetectionJobResponse],
	summary="Get detection job details and summary metrics by ID (SUC-16, SUC-19)",
)
def get_detection_job(
	job_id: UUID,
	project_id: UUID = Query(..., description="Project ID"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InferenceService = Depends(get_inference_service),
	user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[DetectionJobResponse]:
	authz.require_project_scope(actor, "detection:read", project_id)
	try:
		job = service.get_detection_job(job_id)
		if job.project_id != project_id:
			raise HTTPException(
				status_code=status.HTTP_404_NOT_FOUND,
				detail=f"DetectionJob '{job_id}' not found in project '{project_id}'.",
			)
		authz.require_project_permission(actor, "detection:read", project_id, owner_id=job.user_id)
		owner = resolve_owners(user_repo, [job.user_id]).get(job.user_id)
		return ApiResponse.ok(
			data=_to_job_response(job, owner=owner),
			message="Detection job retrieved successfully",
		)
	except ValueError as e:
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.get(
	"/jobs/{job_id}/results",
	response_model=ApiResponse[DetectionJobResultsResponse],
	summary="Query transaction detection results, score distribution, and rule breakdown (SUC-16)",
)
def get_detection_job_results(
	job_id: UUID,
	project_id: UUID = Query(..., description="Project ID"),
	action_filter: Optional[str] = Query(
		None,
		description="Filter by decision: FLAGGED | REJECT | REVIEW | ALLOW",
	),
	rule_code: Optional[str] = Query(None, description="Filter by triggered rule_code"),
	search: Optional[str] = Query(None, description="Search by event_id or user_id"),
	min_score: Optional[float] = Query(None, ge=0.0, le=1.0),
	max_score: Optional[float] = Query(None, ge=0.0, le=1.0),
	limit: int = Query(200, ge=1, le=2000),
	offset: int = Query(0, ge=0),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InferenceService = Depends(get_inference_service),
	user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[DetectionJobResultsResponse]:
	authz.require_project_scope(actor, "detection:read", project_id)
	try:
		job = service.get_detection_job(job_id)
		if job.project_id != project_id:
			raise HTTPException(
				status_code=status.HTTP_404_NOT_FOUND,
				detail=f"DetectionJob '{job_id}' not found in project '{project_id}'.",
			)
		authz.require_project_permission(actor, "detection:read", project_id, owner_id=job.user_id)
		res = service.get_detection_job_results(
			job_id=job_id,
			action_filter=action_filter,
			rule_code=rule_code,
			search=search,
			min_score=min_score,
			max_score=max_score,
			limit=limit,
			offset=offset,
		)
		tx_items = [
			DetectionTransactionRecordResponse(
				row_index=tx["row_index"],
				event_id=tx["event_id"],
				user_id=tx["user_id"],
				timestamp=tx["timestamp"],
				amount=tx["amount"],
				model_score=tx["model_score"],
				model_scores_breakdown=tx.get("model_scores_breakdown") or [],
				rule_risk_score=tx.get("rule_risk_score"),
				unified_risk_score=tx.get("unified_risk_score"),
				watchlist_hit=tx.get("watchlist_hit") if isinstance(tx.get("watchlist_hit"), dict) else None,
				decision_trace=tx.get("decision_trace") if isinstance(tx.get("decision_trace"), dict) else None,
				triggered_rules=tx.get("triggered_rules") or [],
				triggered_rule_details=[
					TriggeredRuleDetailResponse(**d) for d in (tx.get("triggered_rule_details") or [])
				],
				rule_action=tx["rule_action"],
				final_action=tx["final_action"],
				is_flagged=tx["is_flagged"],
				case_id=tx.get("case_id"),
				features=tx.get("features", {}),
			)
			for tx in res["transactions"]
		]
		job_entity = res["job"]
		owner = resolve_owners(user_repo, [job_entity.user_id]).get(job_entity.user_id)
		payload = DetectionJobResultsResponse(
			job=_to_job_response(job_entity, owner=owner),
			total_filtered=res["total_filtered"],
			transactions=tx_items,
			summary_metrics=res.get("summary_metrics") or {},
		)
		return ApiResponse.ok(
			data=payload,
			message=f"Retrieved {len(tx_items)} detection records (of {res['total_filtered']} matching)",
		)
	except ValueError as e:
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
	except FileNotFoundError as e:
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.get(
	"/jobs/{job_id}/export",
	summary="Export detection job results as CSV or Parquet (SUC-16)",
)
def export_detection_job_results(
	job_id: UUID,
	project_id: UUID = Query(..., description="Project ID"),
	file_format: str = Query("csv", description="Export format: csv | parquet"),
	only_flagged: bool = Query(False, description="Export only flagged (REJECT + REVIEW) transactions"),
	presigned: bool = Query(False, description="Return a presigned download URL when backed by S3"),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: InferenceService = Depends(get_inference_service),
	storage: IFileStorage = Depends(get_storage),
):
	authz.require_project_scope(actor, "detection:export", project_id)
	try:
		job = service.get_detection_job(job_id)
		if job.project_id != project_id:
			raise HTTPException(
				status_code=status.HTTP_404_NOT_FOUND,
				detail=f"DetectionJob '{job_id}' not found in project '{project_id}'.",
			)
		authz.require_project_permission(actor, "detection:export", project_id, owner_id=job.user_id)
		if presigned and file_format.strip().lower() == "parquet" and not only_flagged:
			if job.output_path and storage.exists(job.output_path):
				safe_name = (job.job_name or str(job.job_id)).replace(" ", "_")
				filename = f"{safe_name}_results.parquet"
				dl_url = storage.generate_presigned_download_url(job.output_path, filename=filename)
				if dl_url:
					return ApiResponse.ok(
						data={"download_url": dl_url, "filename": filename, "object_key": job.output_path},
						message="Detection results export ready",
					)

		# [26-11-22] ISS-012: DuckDB writes the export to a temp file that is streamed / uploaded, never held in memory.
		tmp_dir = Path(tempfile.mkdtemp(prefix="usfds_export_"))
		keep_tmp_dir = False
		try:
			export_file = tmp_dir / "export"
			filename, media_type = service.export_detection_job_results_to_file(
				job_id=job_id,
				dest_path=export_file,
				file_format=file_format,
				only_flagged=only_flagged,
			)
			if presigned:
				export_key = f"exports/detection/{job_id}/{filename}"
				storage.upload_file(export_file, export_key)
				dl_url = storage.generate_presigned_download_url(export_key, filename=filename)
				if dl_url:
					return ApiResponse.ok(
						data={"download_url": dl_url, "filename": filename, "object_key": export_key},
						message="Detection results export ready",
					)
			keep_tmp_dir = True
			return FileResponse(
				export_file,
				media_type=media_type,
				filename=filename,
				background=BackgroundTask(shutil.rmtree, tmp_dir, ignore_errors=True),
			)
		finally:
			if not keep_tmp_dir:
				shutil.rmtree(tmp_dir, ignore_errors=True)
	except (ValueError, FileNotFoundError) as e:
		raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


def _parse_json_cell(val, default):
	if val is None or (isinstance(val, float) and math.isnan(val)):
		return default
	if isinstance(val, str):
		txt = val.strip()
		if not txt:
			return default
		try:
			return json.loads(txt)
		except Exception:
			return default
	if hasattr(val, "tolist"):
		return val.tolist()
	return val


def _finite_float_or_none(val):
	if val is None:
		return None
	try:
		num = float(val)
		return num if math.isfinite(num) else None
	except (TypeError, ValueError):
		return None


def build_case_intake_from_job(
	session: Session,
	storage: LocalFileStorage,
	project,
	job: DetectionJob,
	event_ids: List[str],
) -> tuple[CaseIntakeRequest, pd.DataFrame]:
	"""Build a CaseIntakeRequest from selected flagged events of a completed DetectionJob."""
	frame = _source_frame(session, storage, job.project_id, None, job.job_id, event_ids=list(event_ids))
	frame["event_id"] = frame["event_id"].astype(str)
	counts = frame["event_id"].value_counts()
	indexed = frame.set_index("event_id", drop=False)
	has_models = bool(
		job.model_version_id
		or (isinstance(job.decision_policy, dict) and job.decision_policy.get("models"))
	)
	transactions = []
	for event_id in dict.fromkeys(event_ids):
		if counts.get(event_id, 0) != 1:
			raise HTTPException(400, f"Event {event_id} must exist exactly once in the job output")
		row = indexed.loc[event_id]
		if row.get("final_action") not in {"REVIEW", "REJECT"}:
			raise HTTPException(400, f"Event {event_id} is not flagged")
		details = row.get("triggered_rule_details", "[]")
		details = json.loads(details) if isinstance(details, str) else list(details)
		rules = []
		for detail in details:
			if detail["action"] not in {"REVIEW", "REJECT"}:
				continue
			copied = dict(detail)
			copied.pop("risk_weight", None)
			copied.setdefault("trigger_reason", " AND ".join(copied.get("matched_clauses", [])) or f"{copied['rule_code']} matched at detection time")
			rules.append(copied)
		attributes = row.get("raw_attributes")
		if isinstance(attributes, str):
			attributes = json.loads(attributes)
		if not isinstance(attributes, dict):
			attributes = {name: _snapshot_value(row[name]) for name in (project.raw_schema or {}).get("columns", {}) if name in row}
		contributions = row.get("feature_contributions", "[]")
		contributions = json.loads(contributions) if isinstance(contributions, str) else list(contributions)
		breakdown = _parse_json_cell(row.get("model_scores_breakdown"), [])
		rule_risk_score = _finite_float_or_none(row.get("rule_risk_score"))
		unified_risk_score = _finite_float_or_none(row.get("unified_risk_score"))
		watchlist_hit = _parse_json_cell(row.get("watchlist_hit"), None)
		decision_trace = _parse_json_cell(row.get("decision_trace"), None)
		has_evidence = bool(breakdown or rule_risk_score is not None or unified_risk_score is not None or watchlist_hit or decision_trace)
		decision_evidence = (
			{
				"model_scores_breakdown": breakdown if isinstance(breakdown, list) else [],
				"rule_risk_score": rule_risk_score,
				"unified_risk_score": unified_risk_score,
				"watchlist_hit": watchlist_hit if isinstance(watchlist_hit, dict) else None,
				"decision_trace": decision_trace if isinstance(decision_trace, dict) else {},
			}
			if has_evidence
			else None
		)
		transactions.append(TransactionSnapshot.model_validate({
			"event_id": event_id, "user_id": str(row["user_id"]), "timestamp": pd.to_datetime(row["timestamp"], utc=True).isoformat(),
			"amount": float(row["amount"]), "model_score": float(row["model_score"]) if has_models else None,
			"final_action": row["final_action"], "triggered_rules": rules, "feature_contributions": contributions, "attributes": attributes,
			"decision_evidence": decision_evidence,
		}))
	payload = CaseIntakeRequest(project_id=job.project_id, detection_job_id=job.job_id, model_version_id=job.model_version_id, transactions=transactions)
	return payload, frame


@router.post(
	"/jobs/{job_id}/send-to-investigation",
	response_model=ApiResponse[dict],
	status_code=status.HTTP_201_CREATED,
	summary="Dispatch selected transactions from a detection job to Investigation Cases (SUC-16)",
)
def send_to_investigation(
	job_id: UUID,
	request: SendToInvestigationRequest,
	service: InferenceService = Depends(get_inference_service),
	session: Session = Depends(get_db),
	storage: LocalFileStorage = Depends(get_storage),
	actor_ctx: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
) -> ApiResponse[dict]:
	try:
		job = service.get_detection_job(job_id)
		authz.require_project_permission(actor_ctx, "case:create", job.project_id, action="create")
		project = _project(session, job.project_id, True)
		payload, frame = build_case_intake_from_job(session, storage, project, job, request.event_ids)
		result = ingest_request(payload, session, storage, actor_ctx.username, request.analyst_notes, source_rows=frame)
		return ApiResponse.ok(
			data=result,
			status_code=status.HTTP_201_CREATED,
			message=f"Created {result['accepted_count']} investigation cases",
		)
	except ValueError as e:
		err_msg = str(e)
		code = status.HTTP_404_NOT_FOUND if "not found" in err_msg.lower() else status.HTTP_400_BAD_REQUEST
		raise HTTPException(status_code=code, detail=err_msg)


def _snapshot_value(value):
	if isinstance(value, (dict, list)):
		return value
	if pd.isna(value):
		return None
	if hasattr(value, "isoformat"):
		return value.isoformat()
	if hasattr(value, "item"):
		value = value.item()
	if isinstance(value, float) and not math.isfinite(value):
		raise ValueError("Non-finite source value")
	return value


__all__ = ["router"]
