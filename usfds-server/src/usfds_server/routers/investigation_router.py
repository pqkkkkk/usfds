import io
from dataclasses import asdict
from typing import Literal
from uuid import UUID

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from usfds_core.domain.entities.auth import ActorContext
from usfds_core.services.inference.prediction_results import fetch_prediction_events
from usfds_core.domain.entities.case import Case, CaseStatus, EntityBlacklist
from usfds_core.domain.entities.enums import RiskLevel, RuleAction
from usfds_core.repositories.base_case_repo import CaseConflictError
from usfds_core.services.auth.authz_service import AuthzService
from usfds_core.services.investigation.behavior_profile import (
	build_behavior_profile_from_storage_file,
	build_behavior_profile_from_warehouse,
	build_rule_draft,
)
from usfds_core.services.investigation.case_service import BlacklistService, CaseService, rule_feedback
from usfds_core.services.warehouse.project_warehouse import ProjectWarehouse
from usfds_infra.database import SqliteDatasetArtifactRepository, SqliteDatasetRepository, SqliteDetectionJobRepository, SqliteProjectRepository
from usfds_core.services.inference.executor import prepare_and_validate_input
from usfds_infra.database.case_repositories import SqliteAuditRepository, SqliteBlacklistRepository, SqliteCaseRepository
from usfds_infra.storage.local_storage import LocalFileStorage
from usfds_server.dependencies import get_actor_context, get_authz_service, get_db, get_storage
from usfds_server.schemas.base_response import ApiResponse
from usfds_server.schemas.investigation_api_schemas import (
	AddBlacklistRequest, BulkBlacklistRequest, BulkCaseIntakeRequest,
	CaseActionRequest, CaseIntakeRequest, CaseResponse,
	NoteRequest, RemoveBlacklistRequest, ResolveCaseRequest,
)


router = APIRouter(prefix="/api/v1/cases", tags=["Investigation"])
blacklist_router = APIRouter(prefix="/api/v1/blacklist", tags=["Blacklist"])


def get_actor(actor: ActorContext = Depends(get_actor_context)) -> str:
	return actor.username


def _service(session: Session) -> CaseService:
	return CaseService(SqliteCaseRepository(session), SqliteAuditRepository(session), SqliteBlacklistRepository(session))


def _project(session: Session, project_id: UUID, writable: bool = False):
	project = SqliteProjectRepository(session).get_by_id(project_id)
	if project is None:
		raise HTTPException(404, "Project not found")
	if writable and project.status == "ARCHIVED":
		raise HTTPException(400, "Archived projects cannot be changed")
	return project


def _artifact(session: Session, storage: LocalFileStorage, project_id: UUID, artifact_id: UUID) -> pd.DataFrame:
	artifact = SqliteDatasetArtifactRepository(session).get_by_id(artifact_id)
	if artifact is None:
		raise HTTPException(404, "Dataset artifact not found")
	dataset = SqliteDatasetRepository(session).get_by_id(artifact.dataset_id)
	if dataset is None or dataset.project_id != project_id:
		raise HTTPException(400, "Dataset artifact does not belong to this project")
	if artifact.pipeline_stage == "RAW":
		raise HTTPException(400, "Intake needs an artifact with canonical mapped columns")
	try:
		raw = io.BytesIO(storage.read_bytes(artifact.storage_path))
		frame = pd.read_csv(raw) if artifact.storage_path.lower().endswith(".csv") else pd.read_parquet(raw)
	except FileNotFoundError as error:
		raise HTTPException(404, "Dataset artifact file is unavailable") from error
	if not {"event_id", "user_id", "timestamp", "amount"}.issubset(frame.columns):
		raise HTTPException(400, "Artifact lacks canonical event_id/user_id/timestamp/amount columns")
	return frame


def _source_frame(session: Session, storage: LocalFileStorage, project_id: UUID, artifact_id: UUID | None, job_id: UUID | None, event_ids: list[str] | None = None) -> pd.DataFrame:
	if job_id is None:
		if artifact_id is None:
			raise HTTPException(400, "A source artifact or detection job is required")
		return _artifact(session, storage, project_id, artifact_id)
	job = SqliteDetectionJobRepository(session).get_by_id(job_id)
	if job is None or job.project_id != project_id:
		raise HTTPException(404, "Detection job not found in this project")
	if job.status != "COMPLETED" or not job.output_path:
		raise HTTPException(400, "Detection job must be completed before investigation")
	try:
		if event_ids is None:
			frame = pd.read_parquet(io.BytesIO(storage.read_bytes(job.output_path)))
		else:
			# [26-11-22] ISS-012: read only the requested events with DuckDB instead of the whole file.
			frame = fetch_prediction_events(storage, job.output_path, event_ids)
	except FileNotFoundError as error:
		raise HTTPException(404, "Detection output is unavailable") from error
	frame = prepare_and_validate_input(frame, {})
	if not {"event_id", "user_id", "timestamp", "amount"}.issubset(frame.columns):
		raise HTTPException(400, "Detection output lacks required transaction context")
	return frame


def _error(error: Exception):
	if isinstance(error, CaseConflictError):
		raise HTTPException(409, str(error)) from error
	if isinstance(error, LookupError):
		raise HTTPException(404, str(error)) from error
	if isinstance(error, ValueError):
		raise HTTPException(400, str(error)) from error
	raise error


def ingest_request(request: CaseIntakeRequest, session: Session, storage: LocalFileStorage, actor: str, analyst_notes: str | None = None, source_rows: pd.DataFrame | None = None):
	_project(session, request.project_id, True)
	# `source_rows`: rows already read by the caller (e.g. send-to-investigation) so the file is not read twice (ISS-012).
	frame = source_rows if source_rows is not None else _source_frame(session, storage, request.project_id, request.dataset_artifact_id, request.detection_job_id, [t.event_id for t in request.transactions])
	frame = frame.assign(event_id=frame["event_id"].astype(str))
	indexed = frame.set_index("event_id")
	counts = frame["event_id"].value_counts()
	cases = []
	for transaction in request.transactions:
		if counts.get(transaction.event_id, 0) != 1:
			raise HTTPException(400, f"Event {transaction.event_id} must exist exactly once in the artifact")
		row = indexed.loc[transaction.event_id]
		try:
			matches = str(row["user_id"]) == transaction.user_id and float(row["amount"]) == transaction.amount and pd.to_datetime(row["timestamp"], utc=True) == pd.Timestamp(transaction.timestamp)
		except (ValueError, TypeError):
			matches = False
		if not matches:
			raise HTTPException(400, f"Snapshot differs from artifact for event {transaction.event_id}")
		cases.append(Case(
			request.project_id, transaction.event_id, transaction.user_id, transaction.timestamp, transaction.amount,
			RuleAction(transaction.final_action), request.dataset_artifact_id, model_score=transaction.model_score,
			detection_job_id=request.detection_job_id, model_version_id=request.model_version_id,
			triggered_rules=[rule.model_dump(mode="json") for rule in transaction.triggered_rules],
			feature_contributions=[feature.model_dump(mode="json") for feature in transaction.feature_contributions], attributes=transaction.attributes,
			decision_evidence=transaction.decision_evidence,
		))
	try:
		result = _service(session).intake(cases, actor)
		if analyst_notes and analyst_notes.strip():
			for case_id in result["created_case_ids"]:
				_service(session).add_note(request.project_id, UUID(case_id), actor, analyst_notes)
		return result
	except (ValueError, LookupError) as error:
		_error(error)


@router.get("", response_model=ApiResponse[dict])
def list_cases(project_id: UUID, status: CaseStatus | None = None, priority: RiskLevel | None = None,
		q: str = "", user_id: str | None = None,
		rule_code: str | None = None, min_score: float | None = Query(None, ge=0, le=1), max_score: float | None = Query(None, ge=0, le=1),
		min_amount: float | None = Query(None, ge=0), max_amount: float | None = Query(None, ge=0),
		sort: Literal["priority", "amount", "created"] = "priority", page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=200),
		session: Session = Depends(get_db),
		actor: ActorContext = Depends(get_actor_context),
		authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor, "case:read", project_id)
	_project(session, project_id)
	if min_score is not None and max_score is not None and min_score > max_score or min_amount is not None and max_amount is not None and min_amount > max_amount:
		raise HTTPException(400, "Filter range is inverted")
	items, total = SqliteCaseRepository(session).search(project_id, {"status": status, "priority": priority,
		"q": q, "user_id": user_id, "rule_code": rule_code,
		"min_score": min_score, "max_score": max_score, "min_amount": min_amount, "max_amount": max_amount}, sort, page, size)
	return ApiResponse.ok({"items": [CaseResponse.model_validate(item).model_dump(mode="json") for item in items], "total": total, "page": page, "size": size})


@router.get("/kpis", response_model=ApiResponse[dict])
def kpis(project_id: UUID, session: Session = Depends(get_db), actor: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor, "case:read", project_id)
	_project(session, project_id)
	return ApiResponse.ok(SqliteCaseRepository(session).kpis(project_id))


@router.get("/rule-feedback", response_model=ApiResponse[list[dict]])
def feedback(project_id: UUID, session: Session = Depends(get_db), actor: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor, "case:read", project_id)
	_project(session, project_id)
	return ApiResponse.ok(rule_feedback(SqliteCaseRepository(session).list_by_project(project_id)))


@router.get("/{case_id}", response_model=ApiResponse[CaseResponse])
def get_case(case_id: UUID, project_id: UUID, session: Session = Depends(get_db), actor: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor, "case:read", project_id)
	try:
		return ApiResponse.ok(CaseResponse.model_validate(_service(session).get(project_id, case_id)))
	except LookupError as error:
		_error(error)


def _workbench_profile(session: Session, storage: LocalFileStorage, project_id: UUID, case: Case, days: int) -> dict:
	jobs = SqliteDetectionJobRepository(session).list_by_project(project_id)
	completed_jobs = [
		job for job in jobs
		if (job.status.value if hasattr(job.status, "value") else str(job.status)) == "COMPLETED" and job.output_path
	]
	if completed_jobs and (case.detection_job_id is not None or case.dataset_artifact_id is None):
		warehouse = ProjectWarehouse(storage)
		warehouse.sync_missing_jobs(completed_jobs)
		return build_behavior_profile_from_warehouse(warehouse, completed_jobs, case, days=days)
	if case.dataset_artifact_id is not None:
		artifact = SqliteDatasetArtifactRepository(session).get_by_id(case.dataset_artifact_id)
		if artifact is None:
			return {"available": False, "message": "Dataset artifact not found", "timeline": [], "comparison": []}
		dataset = SqliteDatasetRepository(session).get_by_id(artifact.dataset_id)
		if dataset is None or dataset.project_id != project_id:
			return {"available": False, "message": "Dataset artifact does not belong to this project", "timeline": [], "comparison": []}
		if artifact.pipeline_stage == "RAW":
			return {"available": False, "message": "Intake needs an artifact with canonical mapped columns", "timeline": [], "comparison": []}
		try:
			return build_behavior_profile_from_storage_file(storage, artifact.storage_path, case, days=days)
		except (FileNotFoundError, ValueError) as error:
			detail = "Dataset artifact file is unavailable" if isinstance(error, FileNotFoundError) else str(error)
			return {"available": False, "message": detail, "timeline": [], "comparison": []}
	return {"available": False, "message": "No completed detection warehouse facts available", "timeline": [], "comparison": []}


@router.get("/{case_id}/workbench", response_model=ApiResponse[dict])
def workbench(case_id: UUID, project_id: UUID, days: Literal["30", "90"] = "30", session: Session = Depends(get_db), storage: LocalFileStorage = Depends(get_storage), actor: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor, "case:read", project_id)
	try:
		case = _service(session).get(project_id, case_id)
		profile = _workbench_profile(session, storage, project_id, case, int(days))
		related, related_total = SqliteCaseRepository(session).search(project_id, {"user_id": case.user_id}, "created", 1, 200)
		blocked = any(entry.status == "ACTIVE" and entry.entity_type == "USER_ID" and entry.entity_value == case.user_id for entry in SqliteBlacklistRepository(session).list_by_project(project_id))
		return ApiResponse.ok({"case": CaseResponse.model_validate(case).model_dump(mode="json"), "profile": profile,
			"subject_status": "BLOCKED" if blocked else "ACTIVE", "related_cases": [CaseResponse.model_validate(item).model_dump(mode="json") for item in related if item.case_id != case_id],
			"related_total": max(0, related_total - 1), "audit_logs": jsonable_encoder([asdict(log) for log in SqliteAuditRepository(session).list_for_entity(project_id, "CASE", str(case_id))])})
	except (ValueError, LookupError) as error:
		_error(error)


@router.get("/{case_id}/rule-draft", response_model=ApiResponse[dict])
def draft(case_id: UUID, project_id: UUID, session: Session = Depends(get_db), actor: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor, "case:read", project_id)
	try:
		project = _project(session, project_id)
		return ApiResponse.ok(build_rule_draft(_service(session).get(project_id, case_id), project.raw_schema))
	except (ValueError, LookupError) as error:
		_error(error)


@router.post("/{case_id}/notes", response_model=ApiResponse[bool])
def add_note(case_id: UUID, project_id: UUID, request: NoteRequest, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "case:manual_review", project_id, action="mutate")
	_project(session, project_id, True)
	try:
		_service(session).add_note(project_id, case_id, actor_ctx.username, request.note)
		return ApiResponse.ok(True)
	except (ValueError, LookupError) as error:
		_error(error)


def _mutate(case_id: UUID, project_id: UUID, request: CaseActionRequest, action: str, session: Session, actor: str,
		reason: str = "", block_entities=None):
	_project(session, project_id, True)
	try:
		case = _service(session).update(project_id, case_id, request.expected_version, action, actor,
			reason=reason, summary=request.summary, block_entities=block_entities)
		return ApiResponse.ok({"case": CaseResponse.model_validate(case).model_dump(mode="json")})
	except (ValueError, LookupError) as error:
		_error(error)


# DEPRECATED [26-11-22] ISS-045: POST /{case_id}/claim (Assign/Claim flow) removed.


@router.post("/{case_id}/pending-customer", response_model=ApiResponse[dict])
def pending(case_id: UUID, project_id: UUID, request: CaseActionRequest, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "case:manual_review", project_id, action="mutate")
	return _mutate(case_id, project_id, request, "pending-customer", session, actor_ctx.username)


@router.post("/{case_id}/escalate", response_model=ApiResponse[dict])
def escalate(case_id: UUID, project_id: UUID, request: CaseActionRequest, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "case:escalate", project_id, action="mutate")
	return _mutate(case_id, project_id, request, "escalate", session, actor_ctx.username)


@router.post("/{case_id}/reopen", response_model=ApiResponse[dict])
def reopen(case_id: UUID, project_id: UUID, request: CaseActionRequest, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "case:reopen", project_id, action="mutate")
	return _mutate(case_id, project_id, request, "reopen", session, actor_ctx.username)


@router.post("/{case_id}/resolve", response_model=ApiResponse[dict])
def resolve(case_id: UUID, project_id: UUID, request: ResolveCaseRequest, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "case:manual_review", project_id, action="mutate")
	return _mutate(case_id, project_id, request, "resolve-fraud" if request.verdict == "FRAUD" else "resolve-legitimate", session, actor_ctx.username,
		reason=request.reason, block_entities=[(entity.entity_type, entity.entity_value) for entity in request.block_entities])


@blacklist_router.get("", response_model=ApiResponse[list[dict]])
def list_blacklist(project_id: UUID, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "case:read", project_id)
	_project(session, project_id)
	return ApiResponse.ok(jsonable_encoder([asdict(entry) for entry in SqliteBlacklistRepository(session).list_by_project(project_id)]))


@blacklist_router.post("", status_code=201, response_model=ApiResponse[dict])
def add_blacklist(request: AddBlacklistRequest, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "blacklist:manage", request.project_id, action="mutate")
	_project(session, request.project_id, True)
	try:
		if request.source_case_id:
			_service(session).get(request.project_id, request.source_case_id)
		entry = BlacklistService(SqliteBlacklistRepository(session), SqliteAuditRepository(session)).add(EntityBlacklist(
			request.project_id, request.entity_type, request.entity_value, request.reason, actor_ctx.username, source_case_id=request.source_case_id))
		return ApiResponse.ok(jsonable_encoder(asdict(entry)), status_code=201)
	except (ValueError, LookupError) as error:
		_error(error)


@blacklist_router.post("/{blacklist_id}/remove", response_model=ApiResponse[dict])
def remove_blacklist(blacklist_id: UUID, project_id: UUID, request: RemoveBlacklistRequest, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "blacklist:manage", project_id, action="mutate")
	_project(session, project_id, True)
	try:
		entry = BlacklistService(SqliteBlacklistRepository(session), SqliteAuditRepository(session)).remove(project_id, blacklist_id, actor_ctx.username, request.reason)
		return ApiResponse.ok(jsonable_encoder(asdict(entry)))
	except (ValueError, LookupError) as error:
		_error(error)


@blacklist_router.post("/bulk", status_code=201, response_model=ApiResponse[dict])
def bulk_add_blacklist(request: BulkBlacklistRequest, session: Session = Depends(get_db), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	authz.require_project_permission(actor_ctx, "blacklist:manage", request.project_id, action="mutate")
	_project(session, request.project_id, True)
	try:
		if request.source_case_id:
			_service(session).get(request.project_id, request.source_case_id)
		service = BlacklistService(SqliteBlacklistRepository(session), SqliteAuditRepository(session))
		added, skipped = [], []
		seen: set[tuple[str, str]] = set()
		for item in request.entities:
			value = item.entity_value.strip()
			key = (item.entity_type.value, value)
			if not value or key in seen:
				continue
			seen.add(key)
			try:
				entry = service.add(EntityBlacklist(
					request.project_id, item.entity_type, value, request.reason,
					actor_ctx.username, source_case_id=request.source_case_id,
				))
				added.append(jsonable_encoder(asdict(entry)))
			except CaseConflictError:
				skipped.append({"entity_type": item.entity_type.value, "entity_value": value, "reason": "already_blacklisted"})
		return ApiResponse.ok(
			{"added": added, "skipped": skipped, "added_count": len(added), "skipped_count": len(skipped)},
			status_code=201,
		)
	except (ValueError, LookupError) as error:
		_error(error)


@router.post("/bulk-intake", status_code=201, response_model=ApiResponse[dict])
def bulk_intake_cases(request: BulkCaseIntakeRequest, session: Session = Depends(get_db), storage: LocalFileStorage = Depends(get_storage), actor_ctx: ActorContext = Depends(get_actor_context), authz: AuthzService = Depends(get_authz_service)):
	from usfds_server.routers.detection_router import build_case_intake_from_job

	authz.require_project_permission(actor_ctx, "case:create", request.project_id, action="create")
	project = _project(session, request.project_id, True)

	grouped: dict[UUID, list[str]] = {}
	seen: set[tuple[UUID, str]] = set()
	for item in request.items:
		ev_id = item.event_id.strip()
		if not ev_id or (item.detection_job_id, ev_id) in seen:
			continue
		seen.add((item.detection_job_id, ev_id))
		grouped.setdefault(item.detection_job_id, []).append(ev_id)

	if not grouped:
		raise HTTPException(400, "At least one valid detection event is required")

	job_repo = SqliteDetectionJobRepository(session)
	created_case_ids: list[str] = []
	skipped_event_ids: list[str] = []
	for job_id, event_ids in grouped.items():
		job = job_repo.get_by_id(job_id)
		if job is None or job.project_id != request.project_id:
			raise HTTPException(404, "Detection job not found in this project")
		status_val = job.status.value if hasattr(job.status, "value") else str(job.status)
		if status_val != "COMPLETED" or not job.output_path:
			raise HTTPException(400, "Detection job must be completed before investigation")
		payload, frame = build_case_intake_from_job(session, storage, project, job, event_ids)
		res = ingest_request(payload, session, storage, actor_ctx.username, request.analyst_notes, source_rows=frame)
		created_case_ids.extend(res["created_case_ids"])
		skipped_event_ids.extend(res["skipped_event_ids"])

	return ApiResponse.ok(
		{
			"created_case_ids": created_case_ids,
			"accepted_count": len(created_case_ids),
			"skipped_event_ids": skipped_event_ids,
		},
		status_code=201,
	)