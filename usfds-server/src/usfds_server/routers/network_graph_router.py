"""REST API for Fraud Network Graph Link Analysis & Pluggable Graph Sync (ISS-041 / ISS-066 / SUC-19)."""
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from usfds_core.domain.entities.auth import ActorContext
from usfds_core.domain.entities.case import OPEN_STATUSES, BlacklistEntityType, CaseStatus
from usfds_core.domain.entities.enums import ProjectStatus
from usfds_core.services.auth.authz_service import AuthzService
from usfds_core.services.investigation.graph_ports import (
	GraphEngineUnavailableError,
	IGraphFactSource,
)
from usfds_core.services.investigation.graph_sync_service import GraphSyncService, filter_completed_jobs
from usfds_core.services.investigation.network_graph import (
	LiveRiskOverlay,
	NetworkGraphService,
)
from usfds_infra.database import (
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteDetectionJobRepository,
)
from usfds_infra.database.case_repositories import (
	SqliteBlacklistRepository,
	SqliteCaseRepository,
)
from usfds_infra.job_queue import JOB_GRAPH_SYNC, QUEUE_ANALYTICS
from usfds_server.config import settings
from usfds_server.dependencies import get_actor_context, get_authz_service, get_db, get_job_queue
from usfds_server.providers.graph import (
	get_graph_fact_source,
	get_graph_sync_service,
	get_network_graph_service,
)
from usfds_server.routers.investigation_router import _project
from usfds_server.schemas.base_response import ApiResponse
from usfds_server.schemas.network_graph_schemas import ExpandNodeRequest, SyncNetworkGraphRequest

router = APIRouter(prefix="/api/v1/network", tags=["Network Graph"])


def _load_overlay(session: Session, project_id: UUID) -> LiveRiskOverlay:
	blacklist_entries = SqliteBlacklistRepository(session).list_by_project(project_id)
	blacklisted = {
		(entry.entity_type.value if hasattr(entry.entity_type, "value") else str(entry.entity_type), entry.entity_value)
		for entry in blacklist_entries
		if entry.status == "ACTIVE"
	}
	cases = SqliteCaseRepository(session).list_by_project(project_id)
	open_counts: dict[str, int] = {}
	fraud_counts: dict[str, int] = {}
	user_case_ids: dict[str, list[str]] = {}
	event_case_ids: dict[str, str] = {}
	for case in cases:
		cid = str(case.case_id)
		event_case_ids[case.event_id] = cid
		user_case_ids.setdefault(case.user_id, []).append(cid)
		if case.status in OPEN_STATUSES:
			open_counts[case.user_id] = open_counts.get(case.user_id, 0) + 1
		elif case.status == CaseStatus.RESOLVED_FRAUD:
			fraud_counts[case.user_id] = fraud_counts.get(case.user_id, 0) + 1

	return LiveRiskOverlay(
		blacklisted=blacklisted,
		open_case_counts=open_counts,
		resolved_fraud_counts=fraud_counts,
		user_case_ids=user_case_ids,
		event_case_ids=event_case_ids,
	)


def _resolve_sources(
	session: Session,
	fact_source: IGraphFactSource,
	project_id: UUID,
	case_id: UUID | None,
	*,
	sync_missing_warehouse: bool = True,
) -> tuple[list, str | None]:
	jobs = SqliteDetectionJobRepository(session).list_by_project(project_id)
	completed_jobs = filter_completed_jobs(jobs)
	if completed_jobs:
		if sync_missing_warehouse:
			fact_source.sync_missing_jobs(completed_jobs)
		return completed_jobs, None

	if case_id is not None:
		case = SqliteCaseRepository(session).get_by_id(case_id)
		if case is None or case.project_id != project_id:
			raise HTTPException(404, "Case not found in this project")
		if case.dataset_artifact_id is not None:
			artifact = SqliteDatasetArtifactRepository(session).get_by_id(case.dataset_artifact_id)
			if artifact is not None and artifact.pipeline_stage != "RAW":
				dataset = SqliteDatasetRepository(session).get_by_id(artifact.dataset_id)
				if dataset is not None and dataset.project_id == project_id:
					return [], artifact.storage_path
	return [], None


@router.get("/engine-status", response_model=ApiResponse[dict])
def get_network_engine_status(
	project_id: UUID,
	session: Session = Depends(get_db),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	sync_service: GraphSyncService = Depends(get_graph_sync_service),
):
	authz.require_project_permission(actor, "case:read", project_id)
	_project(session, project_id)
	jobs = SqliteDetectionJobRepository(session).list_by_project(project_id)
	session.commit()
	session.close()
	return ApiResponse.ok(sync_service.get_engine_status(project_id, jobs))


@router.post("/sync", response_model=ApiResponse[dict])
def sync_network_graph(
	request: SyncNetworkGraphRequest,
	session: Session = Depends(get_db),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	sync_service: GraphSyncService = Depends(get_graph_sync_service),
):
	authz.require_project_permission(actor, "case:create", request.project_id)
	project = _project(session, request.project_id)
	project_status = project.status.value if hasattr(project.status, "value") else str(project.status)
	if project_status == ProjectStatus.ARCHIVED.value:
		raise HTTPException(409, "Dự án đã lưu trữ (ARCHIVED), không thể đồng bộ đồ thị.")

	ok, reason = sync_service.engine.is_available()
	if not ok:
		raise HTTPException(503, reason or f"Graph engine '{sync_service.engine.engine_id}' is unavailable.")

	jobs = SqliteDetectionJobRepository(session).list_by_project(request.project_id)
	if not sync_service.engine.requires_sync:
		return ApiResponse.ok(
			sync_service.sync_project(
				request.project_id,
				jobs,
				mode=request.mode,
				job_id=request.job_id,
			)
		)

	if settings.dispatch_backend == "queue":
		completed = filter_completed_jobs(jobs)
		try:
			targets = sync_service.select_target_jobs(
				request.project_id,
				completed,
				mode=request.mode,
				job_id=request.job_id,
			)
		except LookupError as error:
			raise HTTPException(404, str(error)) from error
		except ValueError as error:
			raise HTTPException(400, str(error)) from error

		if request.mode == "incremental" and not targets:
			return ApiResponse.ok({
				"engine_id": sync_service.engine.engine_id,
				"mode": request.mode,
				"queued": False,
				"skipped": False,
				"synced_jobs": 0,
				"nodes_synced": 0,
				"edges_synced": 0,
				"message": "Tất cả tác vụ phát hiện đã được đồng bộ vào đồ thị.",
			})

		for target in targets:
			sync_service.mark_pending(request.project_id, target.job_id)
		session.commit()

		queue = get_job_queue()
		queue.enqueue(
			QUEUE_ANALYTICS,
			JOB_GRAPH_SYNC,
			{
				"project_id": str(request.project_id),
				"mode": request.mode,
				"job_id": str(request.job_id) if request.job_id else None,
				"engine_id": sync_service.engine.engine_id,
			},
			job_id=f"graph-sync-{uuid4().hex}",
			attempts=3,
		)
		return ApiResponse.ok({
			"engine_id": sync_service.engine.engine_id,
			"mode": request.mode,
			"queued": True,
			"skipped": False,
			"synced_jobs": 0,
			"nodes_synced": 0,
			"edges_synced": 0,
			"message": "Đã đưa tác vụ đồng bộ đồ thị vào hàng đợi xử lý nền.",
		})

	try:
		result = sync_service.sync_project(
			request.project_id,
			jobs,
			mode=request.mode,
			job_id=request.job_id,
		)
		return ApiResponse.ok(result)
	except GraphEngineUnavailableError as error:
		raise HTTPException(503, str(error)) from error
	except LookupError as error:
		raise HTTPException(404, str(error)) from error
	except ValueError as error:
		raise HTTPException(400, str(error)) from error


@router.get("/hubs", response_model=ApiResponse[dict])
def list_network_hubs(
	project_id: UUID,
	days: int = Query(90, ge=1, le=3650),
	limit: int = Query(20, ge=1, le=100),
	case_id: UUID | None = None,
	session: Session = Depends(get_db),
	fact_source: IGraphFactSource = Depends(get_graph_fact_source),
	graph_service: NetworkGraphService = Depends(get_network_graph_service),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
):
	authz.require_project_permission(actor, "case:read", project_id)
	_project(session, project_id)
	jobs, artifact_path = _resolve_sources(
		session,
		fact_source,
		project_id,
		case_id,
		sync_missing_warehouse=not graph_service.engine.requires_sync,
	)
	overlay = _load_overlay(session, project_id)
	session.commit()
	session.close()
	try:
		result = graph_service.list_hubs(
			project_id, jobs, overlay=overlay, days=days, limit=limit, artifact_path=artifact_path,
		)
		return ApiResponse.ok(result)
	except GraphEngineUnavailableError as error:
		raise HTTPException(503, str(error)) from error


@router.get("/subgraph", response_model=ApiResponse[dict])
def get_network_subgraph(
	project_id: UUID,
	seed_type: BlacklistEntityType,
	seed_value: str = Query(..., min_length=1, max_length=255),
	hops: int = Query(2, ge=1, le=2),
	days: int = Query(90, ge=1, le=3650),
	entity_types: list[BlacklistEntityType] | None = Query(None),
	hide_super_nodes: bool = False,
	case_id: UUID | None = None,
	session: Session = Depends(get_db),
	fact_source: IGraphFactSource = Depends(get_graph_fact_source),
	graph_service: NetworkGraphService = Depends(get_network_graph_service),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
):
	authz.require_project_permission(actor, "case:read", project_id)
	_project(session, project_id)
	jobs, artifact_path = _resolve_sources(
		session,
		fact_source,
		project_id,
		case_id,
		sync_missing_warehouse=not graph_service.engine.requires_sync,
	)
	overlay = _load_overlay(session, project_id)
	session.commit()
	session.close()
	try:
		result = graph_service.get_subgraph(
			project_id,
			jobs,
			seed_type.value,
			seed_value,
			overlay=overlay,
			hops=hops,
			days=days,
			entity_types=[et.value for et in entity_types] if entity_types else None,
			hide_super_nodes=hide_super_nodes,
			artifact_path=artifact_path,
		)
		return ApiResponse.ok(result)
	except GraphEngineUnavailableError as error:
		raise HTTPException(503, str(error)) from error
	except ValueError as error:
		raise HTTPException(400, str(error)) from error


@router.post("/expand", response_model=ApiResponse[dict])
def expand_network_node(
	request: ExpandNodeRequest,
	session: Session = Depends(get_db),
	fact_source: IGraphFactSource = Depends(get_graph_fact_source),
	graph_service: NetworkGraphService = Depends(get_network_graph_service),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
):
	authz.require_project_permission(actor, "case:read", request.project_id)
	_project(session, request.project_id)
	jobs, artifact_path = _resolve_sources(
		session,
		fact_source,
		request.project_id,
		request.case_id,
		sync_missing_warehouse=not graph_service.engine.requires_sync,
	)
	overlay = _load_overlay(session, request.project_id)
	session.commit()
	session.close()
	try:
		result = graph_service.expand_node(
			request.project_id,
			jobs,
			request.entity_type.value,
			request.entity_value,
			request.existing_node_ids,
			overlay=overlay,
			days=request.days,
			entity_types=[et.value for et in request.entity_types] if request.entity_types else None,
			hide_super_nodes=request.hide_super_nodes,
			artifact_path=artifact_path,
		)
		return ApiResponse.ok(result)
	except GraphEngineUnavailableError as error:
		raise HTTPException(503, str(error)) from error
	except ValueError as error:
		raise HTTPException(400, str(error)) from error


@router.get("/edge-transactions", response_model=ApiResponse[dict])
def get_network_edge_transactions(
	project_id: UUID,
	user_id: str = Query(..., min_length=1, max_length=255),
	entity_type: BlacklistEntityType = Query(...),
	entity_value: str = Query(..., min_length=1, max_length=255),
	days: int = Query(90, ge=1, le=3650),
	limit: int = Query(100, ge=1, le=500),
	case_id: UUID | None = None,
	session: Session = Depends(get_db),
	fact_source: IGraphFactSource = Depends(get_graph_fact_source),
	graph_service: NetworkGraphService = Depends(get_network_graph_service),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
):
	authz.require_project_permission(actor, "case:read", project_id)
	_project(session, project_id)
	jobs, artifact_path = _resolve_sources(session, fact_source, project_id, case_id)
	overlay = _load_overlay(session, project_id)
	session.commit()
	session.close()
	try:
		result = graph_service.get_edge_transactions(
			project_id,
			jobs,
			user_id,
			entity_type.value,
			entity_value,
			overlay=overlay,
			days=days,
			limit=limit,
			artifact_path=artifact_path,
		)
		return ApiResponse.ok(result)
	except ValueError as error:
		raise HTTPException(400, str(error)) from error
