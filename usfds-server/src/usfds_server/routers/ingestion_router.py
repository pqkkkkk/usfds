"""Pluggable data source ingestion endpoints under /api/v1/datasets (ISS-070).

Pull, Auto-Pull schedules, Banking Push API, runs and Push API keys. Every route converges on
`DatasetIngestionService.import_dataset`; heavy work runs in `usfds-worker` (queue mode) or inline (sync mode).
"""
import tempfile
from pathlib import Path
from typing import List, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from usfds_core.domain.entities.auth import ActorContext
from usfds_core.domain.entities.ingestion import IngestionRun
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.services.auth.authz_service import AuthzService
from usfds_core.services.data_management.source_ingestion_service import SourceIngestionService
from usfds_core.services.data_management.system_settings_service import SystemSettingsService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.ingestion.runner import execute_ingestion_run, fail_pending_run
from usfds_infra.job_queue import JOB_SOURCE_INGESTION, QUEUE_DATA_PIPELINE
from usfds_server import dependencies as server_deps
from usfds_server.config import settings
from usfds_server.dependencies import get_db, get_job_queue, get_storage
from usfds_server.providers.auth import get_actor_context, get_authz_service
from usfds_server.providers.ingestion import (
	PushAuthContext,
	get_ingestion_runtime,
	get_push_auth_context,
	get_source_ingestion_service,
	get_system_settings_service,
)
from usfds_server.schemas.base_response import ApiResponse
from usfds_server.schemas.ingestion_api_schemas import (
	CreateApiKeyRequest,
	CreatedApiKeyResponse,
	CreateScheduleRequest,
	DataSourceConnectionResponse,
	IngestionApiKeyResponse,
	IngestionRunResponse,
	IngestionScheduleResponse,
	PreviewRequest,
	PreviewResponse,
	PullRequest,
	SourceResourceResponse,
	UpdateScheduleRequest,
)

router = APIRouter(prefix="/api/v1/datasets", tags=["Data Source Ingestion"])

PUSH_CHUNK_BYTES = 1024 * 1024
ALLOWED_PUSH_EXTENSIONS = {".csv", ".parquet", ".pq", ".json", ".txt"}
_NDJSON_EXTENSIONS = {".ndjson", ".jsonl"}
_EXT_BY_CONTENT_TYPE = {
	"text/csv": ".csv",
	"application/csv": ".csv",
	"application/json": ".json",
	"application/x-ndjson": ".json",
	"application/ndjson": ".json",
	"application/parquet": ".parquet",
	"application/vnd.apache.parquet": ".parquet",
}
_TRUE = {"1", "true", "yes", "on"}


def _http(exc: Exception) -> HTTPException:
	if isinstance(exc, LookupError):
		return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc).strip("'\""))
	if isinstance(exc, ResourceConflictError):
		return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
	return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _dispatch_run(run: IngestionRun, db: Session, service: SourceIngestionService, storage: IFileStorage) -> IngestionRun:
	"""Commit the run row first (so a worker can see it), then enqueue it or execute it inline (sync mode)."""
	db.commit()
	cipher, registry = get_ingestion_runtime()
	assert server_deps._session_factory is not None
	if settings.dispatch_backend == "queue":
		try:
			get_job_queue().enqueue(
				QUEUE_DATA_PIPELINE,
				JOB_SOURCE_INGESTION,
				{"run_id": str(run.run_id)},
				job_id=f"ingest-run-{run.run_id}",
				attempts=1,
			)
		except Exception as exc:  # a PENDING run that was never enqueued would block its schedule
			fail_pending_run(server_deps._session_factory, storage, cipher, registry, run.run_id, f"Không thể đưa lượt nạp vào hàng đợi: {exc}")
			raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Không thể đưa lượt nạp vào hàng đợi; vui lòng thử lại.")
		return run
	execute_ingestion_run(server_deps._session_factory, storage, cipher, registry, run.run_id, None)
	db.expire_all()
	return service.get_run(run.run_id)


def _require_detection(authz: AuthzService, actor: ActorContext, project_id: UUID, auto_detect: bool) -> None:
	if auto_detect:
		authz.require_project_permission(actor, "detection:create", project_id, action="create")


def _run_options(req: PullRequest, actor: ActorContext) -> dict:
	return {
		"dataset_name": req.dataset_name,
		"display_name": req.display_name,
		"description": req.description,
		"contains_pii": req.contains_pii,
		"data_classification": req.data_classification,
		"auto_detect": req.auto_detect,
		"model_version_id": str(req.model_version_id) if req.model_version_id else None,
		"use_rules": req.use_rules,
		"score_threshold": req.score_threshold,
		"user_name": actor.username,
	}


# --------------------------------------------------------------------------- sources (read-only for projects)
@router.get("/sources", response_model=ApiResponse[List[DataSourceConnectionResponse]], summary="List active data source connections usable by a project")
def list_sources(
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[List[DataSourceConnectionResponse]]:
	authz.require_project_scope(actor, "dataset:read", project_id)
	items = service.list_connections(project_id=project_id, active_only=True)
	return ApiResponse.ok(data=[DataSourceConnectionResponse.from_entity(c) for c in items], message="Data sources retrieved")


@router.get("/sources/{connection_id}/resources", response_model=ApiResponse[List[SourceResourceResponse]], summary="List pullable tables / objects of a data source")
def list_source_resources(
	connection_id: UUID,
	project_id: UUID = Query(...),
	name_filter: Optional[str] = Query(None),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[List[SourceResourceResponse]]:
	authz.require_project_scope(actor, "dataset:read", project_id)
	try:
		items = service.list_resources(connection_id, project_id, name_filter)
	except (LookupError, ValueError) as e:
		raise _http(e)
	return ApiResponse.ok(
		data=[SourceResourceResponse(name=i.name, kind=i.kind, detail=i.detail) for i in items],
		message="Resources retrieved",
	)


@router.post("/sources/{connection_id}/preview", response_model=ApiResponse[PreviewResponse], summary="Preview up to 50 rows of a source resource")
def preview_source(
	connection_id: UUID,
	req: PreviewRequest,
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[PreviewResponse]:
	authz.require_project_scope(actor, "dataset:read", project_id)
	try:
		result = service.preview(connection_id, project_id, req.resource_spec, limit=req.limit)
	except (LookupError, ValueError) as e:
		raise _http(e)
	return ApiResponse.ok(
		data=PreviewResponse(columns=result.columns, rows=result.rows, truncated=result.truncated),
		message="Preview retrieved",
	)


# --------------------------------------------------------------------------- pull
@router.post("/ingest/pull", response_model=ApiResponse[IngestionRunResponse], status_code=status.HTTP_202_ACCEPTED, summary="Pull a table / object from an external source into a new Dataset")
def pull_dataset(
	req: PullRequest,
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
	storage: IFileStorage = Depends(get_storage),
	db: Session = Depends(get_db),
) -> ApiResponse[IngestionRunResponse]:
	authz.require_project_permission(actor, "dataset:create", req.project_id, action="create")
	_require_detection(authz, actor, req.project_id, req.auto_detect)
	try:
		run = service.trigger_pull(
			project_id=req.project_id,
			user_id=actor.user_id,
			connection_id=req.connection_id,
			resource_spec=req.resource_spec,
			options=_run_options(req, actor),
			watermark_column=req.watermark_column,
			watermark_type=req.watermark_type,
			watermark_from=req.watermark_from,
			watermark_to=req.watermark_to,
		)
		run = _dispatch_run(run, db, service, storage)
	except (LookupError, ValueError) as e:
		raise _http(e)
	return ApiResponse.ok(data=IngestionRunResponse.from_entity(run), status_code=status.HTTP_202_ACCEPTED, message="Ingestion run accepted")


# --------------------------------------------------------------------------- push
def _truthy(value: Optional[str], default: bool = False) -> bool:
	return default if value is None else str(value).strip().lower() in _TRUE


def _resolve_extension(filename: str, content_type: str) -> str:
	ext = Path(filename).suffix.lower()
	if ext in _NDJSON_EXTENSIONS:
		return ".json"
	if not ext:
		ext = _EXT_BY_CONTENT_TYPE.get(content_type, "")
	if ext not in ALLOWED_PUSH_EXTENSIONS:
		raise HTTPException(
			status_code=status.HTTP_400_BAD_REQUEST,
			detail=f"Định dạng '{ext or content_type}' không được hỗ trợ. Hỗ trợ: csv, parquet, json/ndjson.",
		)
	return ext


@router.post("/ingest/push", response_model=ApiResponse[IngestionRunResponse], status_code=status.HTTP_202_ACCEPTED, summary="Banking Push API: stream a batch file (multipart or raw body) into a new Dataset")
async def push_dataset(
	request: Request,
	response: Response,
	ctx: PushAuthContext = Depends(get_push_auth_context),
	settings_service: SystemSettingsService = Depends(get_system_settings_service),
	storage: IFileStorage = Depends(get_storage),
	db: Session = Depends(get_db),
) -> ApiResponse[IngestionRunResponse]:
	"""Multipart: `file` + form fields. Raw body: `X-Filename`, `X-Project-Id`, `X-Dataset-Name`, `X-Auto-Detect`, ...
	Both accept `Idempotency-Key`. The body is streamed to a temp file in 1 MB chunks and capped by
	`ingestion.policy.max_file_size_mb` (raw bodies are cut off mid-stream; multipart is checked by Content-Length first).
	"""
	headers = request.headers
	content_type = headers.get("content-type", "").split(";")[0].strip().lower()
	cap = (await run_in_threadpool(settings_service.get_ingestion_policy)).max_file_size_bytes
	declared = headers.get("content-length")
	if declared and declared.isdigit() and int(declared) > cap + PUSH_CHUNK_BYTES:
		raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=f"Tệp vượt quá giới hạn {cap} bytes.")

	await run_in_threadpool(db.commit)  # end the auth read transaction: never hold it while the body streams (INV-008)
	form = None
	upload: Optional[UploadFile] = None
	tmp_path: Optional[Path] = None
	try:
		if content_type == "multipart/form-data":
			if not (declared and declared.isdigit()):  # Starlette spools multipart parts to disk with no total cap
				raise HTTPException(status_code=status.HTTP_411_LENGTH_REQUIRED, detail="Multipart bắt buộc có Content-Length.")
			header_project = headers.get("x-project-id")
			if header_project:
				try:
					await run_in_threadpool(ctx.authorize, UUID(header_project), _truthy(headers.get("x-auto-detect")))
				except ValueError:
					pass  # malformed header: handled below after form parsing
				await run_in_threadpool(db.commit)  # `last_used_at` flush must not stay open during parsing
			form = await request.form()
			candidate = form.get("file")
			if not isinstance(candidate, UploadFile):
				raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Thiếu trường multipart 'file'.")
			upload = candidate

		def param(name: str, header: str) -> Optional[str]:
			if form is not None and form.get(name) is not None and not isinstance(form.get(name), UploadFile):
				return str(form.get(name))
			return headers.get(header)

		raw_project = param("project_id", "x-project-id")
		try:
			project_id = UUID(str(raw_project))
		except ValueError:
			raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="project_id (hoặc X-Project-Id) không hợp lệ.")
		auto_detect = _truthy(param("auto_detect", "x-auto-detect"))
		actor = await run_in_threadpool(ctx.authorize, project_id, auto_detect)

		filename = Path((upload.filename if upload else headers.get("x-filename")) or "").name
		if not filename:
			raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Thiếu tên tệp (filename hoặc X-Filename).")
		ext = _resolve_extension(filename, upload.content_type if upload and upload.content_type else content_type)
		if upload is not None and upload.size is not None and upload.size > cap:
			raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=f"Tệp vượt quá giới hạn {cap} bytes.")

		raw_threshold = param("score_threshold", "x-score-threshold")
		try:
			score_threshold = float(raw_threshold) if raw_threshold else None
		except ValueError:
			raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="score_threshold không hợp lệ.")
		options = {
			"dataset_name": param("dataset_name", "x-dataset-name") or Path(filename).stem,
			"display_name": param("display_name", "x-display-name"),
			"description": param("description", "x-description"),
			"contains_pii": _truthy(param("contains_pii", "x-contains-pii")),
			"data_classification": param("data_classification", "x-data-classification"),
			"auto_detect": auto_detect,
			"model_version_id": param("model_version_id", "x-model-version-id"),
			"use_rules": _truthy(param("use_rules", "x-use-rules"), default=True),
			"score_threshold": score_threshold,
			"user_name": actor.username,
		}
		idempotency_key = (headers.get("idempotency-key") or param("idempotency_key", "idempotency-key") or "").strip() or None
		if idempotency_key and len(idempotency_key) > 128:
			raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Idempotency-Key tối đa 128 ký tự.")

		if idempotency_key:
			existing = await run_in_threadpool(ctx.service.run_repo.get_by_idempotency_key, project_id, idempotency_key)
			if existing is not None:
				response.status_code = status.HTTP_200_OK
				return ApiResponse.ok(data=IngestionRunResponse.from_entity(existing), message="Idempotent replay: existing run returned")
		await run_in_threadpool(db.commit)  # release the API-key row lock / pooled connection before the (slow) upload

		safe_stem = (Path(filename).stem or "push")[:120]
		staged_path = f"uploads/push_ingest/{project_id}/{uuid4()}/{safe_stem}{ext}"
		total = 0
		with tempfile.NamedTemporaryFile(prefix="usfds-push-", suffix=ext, delete=False) as tmp:
			tmp_path = Path(tmp.name)
			if upload is not None:
				while chunk := await upload.read(PUSH_CHUNK_BYTES):
					total += len(chunk)
					if total > cap:
						raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=f"Tệp vượt quá giới hạn {cap} bytes.")
					tmp.write(chunk)
			else:
				async for chunk in request.stream():
					total += len(chunk)
					if total > cap:
						raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=f"Tệp vượt quá giới hạn {cap} bytes.")
					tmp.write(chunk)
		if total == 0:
			raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tệp dữ liệu rỗng (0 bytes).")
		await run_in_threadpool(storage.upload_file, tmp_path, staged_path)
	finally:
		if form is not None:
			await form.close()
		if tmp_path is not None:
			tmp_path.unlink(missing_ok=True)

	try:
		run, created = await run_in_threadpool(
			ctx.service.register_push_run, project_id, actor.user_id, staged_path, options, idempotency_key, total
		)
		await run_in_threadpool(db.commit)
	except IntegrityError:  # concurrent retry with the same Idempotency-Key won the race
		await run_in_threadpool(db.rollback)
		await run_in_threadpool(storage.delete, staged_path)
		run = await run_in_threadpool(ctx.service.run_repo.get_by_idempotency_key, project_id, idempotency_key or "")
		if run is None:
			raise
		created = False
	except (LookupError, ValueError) as e:
		raise _http(e)
	if not created:
		response.status_code = status.HTTP_200_OK
		return ApiResponse.ok(data=IngestionRunResponse.from_entity(run), message="Idempotent replay: existing run returned")
	run = await run_in_threadpool(_dispatch_run, run, db, ctx.service, storage)
	return ApiResponse.ok(data=IngestionRunResponse.from_entity(run), status_code=status.HTTP_202_ACCEPTED, message="Push ingestion accepted")


# --------------------------------------------------------------------------- schedules
@router.get("/ingestion-schedules", response_model=ApiResponse[List[IngestionScheduleResponse]], summary="List Auto-Pull schedules of a project")
def list_schedules(
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[List[IngestionScheduleResponse]]:
	owner_id = authz.resolve_project_list_owner(actor, "dataset:read", project_id)
	return ApiResponse.ok(
		data=[IngestionScheduleResponse.from_entity(s) for s in service.list_schedules(project_id, owner_id=owner_id)],
		message="Schedules retrieved",
	)


@router.post("/ingestion-schedules", response_model=ApiResponse[IngestionScheduleResponse], status_code=status.HTTP_201_CREATED, summary="Create an Auto-Pull schedule")
def create_schedule(
	req: CreateScheduleRequest,
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[IngestionScheduleResponse]:
	authz.require_project_permission(actor, "dataset:create", req.project_id, action="create")
	_require_detection(authz, actor, req.project_id, req.auto_detect)
	try:
		schedule = service.create_schedule(
			project_id=req.project_id,
			user_id=actor.user_id,
			connection_id=req.connection_id,
			name=req.name,
			resource_spec=req.resource_spec,
			watermark_type=req.watermark_type,
			watermark_column=req.watermark_column,
			interval_minutes=req.interval_minutes,
			is_enabled=req.is_enabled,
			options={
				"dataset_name": req.dataset_name,
				"contains_pii": req.contains_pii,
				"data_classification": req.data_classification,
				"auto_detect": req.auto_detect,
				"model_version_id": str(req.model_version_id) if req.model_version_id else None,
				"use_rules": req.use_rules,
				"score_threshold": req.score_threshold,
				"user_name": actor.username,
			},
		)
	except (LookupError, ValueError) as e:
		raise _http(e)
	return ApiResponse.ok(data=IngestionScheduleResponse.from_entity(schedule), status_code=status.HTTP_201_CREATED, message="Schedule created")


def _load_schedule(service: SourceIngestionService, authz: AuthzService, actor: ActorContext, schedule_id: UUID, project_id: UUID):
	authz.require_project_scope(actor, "dataset:read", project_id)
	try:
		schedule = service.get_schedule(schedule_id, project_id)
	except LookupError as e:
		raise _http(e)
	authz.require_project_permission(actor, "dataset:update", project_id, owner_id=schedule.user_id, action="mutate")
	return schedule


@router.patch("/ingestion-schedules/{schedule_id}", response_model=ApiResponse[IngestionScheduleResponse], summary="Update an Auto-Pull schedule")
def update_schedule(
	schedule_id: UUID,
	req: UpdateScheduleRequest,
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[IngestionScheduleResponse]:
	schedule = _load_schedule(service, authz, actor, schedule_id, project_id)
	changes = req.model_dump(exclude_unset=True)
	if "auto_detect" in changes:
		_require_detection(authz, actor, project_id, bool(changes["auto_detect"]))
		changes["options"] = {**schedule.options, "auto_detect": bool(changes.pop("auto_detect"))}
	try:
		updated = service.update_schedule(schedule_id, project_id, **changes)
	except (LookupError, ValueError) as e:
		raise _http(e)
	return ApiResponse.ok(data=IngestionScheduleResponse.from_entity(updated), message="Schedule updated")


@router.delete("/ingestion-schedules/{schedule_id}", response_model=ApiResponse[dict], summary="Delete an Auto-Pull schedule (run history is kept)")
def delete_schedule(
	schedule_id: UUID,
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[dict]:
	_load_schedule(service, authz, actor, schedule_id, project_id)
	service.delete_schedule(schedule_id, project_id)
	return ApiResponse.ok(data={"deleted": True}, message="Schedule deleted")


@router.post("/ingestion-schedules/{schedule_id}/trigger", response_model=ApiResponse[IngestionRunResponse], status_code=status.HTTP_202_ACCEPTED, summary="Run a schedule now")
def trigger_schedule(
	schedule_id: UUID,
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
	storage: IFileStorage = Depends(get_storage),
	db: Session = Depends(get_db),
) -> ApiResponse[IngestionRunResponse]:
	_load_schedule(service, authz, actor, schedule_id, project_id)
	try:
		run = service.trigger_schedule(schedule_id, actor.user_id, project_id=project_id)
		run = _dispatch_run(run, db, service, storage)
	except (LookupError, ValueError) as e:
		raise _http(e)
	return ApiResponse.ok(data=IngestionRunResponse.from_entity(run), status_code=status.HTTP_202_ACCEPTED, message="Ingestion run accepted")


# --------------------------------------------------------------------------- runs
@router.get("/ingestion-runs", response_model=ApiResponse[List[IngestionRunResponse]], summary="List ingestion runs (OWN scope filters by user)")
def list_runs(
	project_id: UUID = Query(...),
	schedule_id: Optional[UUID] = Query(None),
	limit: int = Query(100, ge=1, le=500),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[List[IngestionRunResponse]]:
	owner_id = authz.resolve_project_list_owner(actor, "dataset:read", project_id)
	runs = service.list_runs(project_id, owner_id=owner_id, schedule_id=schedule_id, limit=limit)
	return ApiResponse.ok(data=[IngestionRunResponse.from_entity(r) for r in runs], message=f"Retrieved {len(runs)} runs")


@router.get("/ingestion-runs/{run_id}", response_model=ApiResponse[IngestionRunResponse], summary="Get an ingestion run")
def get_run(
	run_id: UUID,
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[IngestionRunResponse]:
	authz.require_project_scope(actor, "dataset:read", project_id)
	try:
		run = service.get_run(run_id, project_id)
	except LookupError as e:
		raise _http(e)
	authz.require_project_permission(actor, "dataset:read", project_id, owner_id=run.user_id)
	return ApiResponse.ok(data=IngestionRunResponse.from_entity(run), message="Run retrieved")


# --------------------------------------------------------------------------- Push API keys
@router.get("/ingestion-api-keys", response_model=ApiResponse[List[IngestionApiKeyResponse]], summary="List Push API keys of a project")
def list_api_keys(
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[List[IngestionApiKeyResponse]]:
	authz.require_project_permission(actor, "project:update", project_id, action="mutate")
	return ApiResponse.ok(
		data=[IngestionApiKeyResponse.from_entity(k) for k in service.list_api_keys(project_id)],
		message="API keys retrieved",
	)


@router.post("/ingestion-api-keys", response_model=ApiResponse[CreatedApiKeyResponse], status_code=status.HTTP_201_CREATED, summary="Create a Push API key (plaintext shown once)")
def create_api_key(
	req: CreateApiKeyRequest,
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[CreatedApiKeyResponse]:
	authz.require_project_permission(actor, "project:update", req.project_id, action="mutate")
	authz.require_project_permission(actor, "dataset:create", req.project_id, action="create")  # the key runs as its creator
	if "detection:trigger" in req.scopes:
		authz.require_project_permission(actor, "detection:create", req.project_id, action="create")
	try:
		key, raw = service.create_api_key(req.project_id, actor.user_id, req.name, req.scopes, req.expires_at)
	except (LookupError, ValueError) as e:
		raise _http(e)
	data = CreatedApiKeyResponse(**IngestionApiKeyResponse.from_entity(key).model_dump(), api_key=raw)
	return ApiResponse.ok(data=data, status_code=status.HTTP_201_CREATED, message="API key created. Store it now: it is shown only once.")


@router.delete("/ingestion-api-keys/{key_id}", response_model=ApiResponse[IngestionApiKeyResponse], summary="Revoke a Push API key")
def revoke_api_key(
	key_id: UUID,
	project_id: UUID = Query(...),
	actor: ActorContext = Depends(get_actor_context),
	authz: AuthzService = Depends(get_authz_service),
	service: SourceIngestionService = Depends(get_source_ingestion_service),
) -> ApiResponse[IngestionApiKeyResponse]:
	authz.require_project_permission(actor, "project:update", project_id, action="mutate")
	try:
		key = service.revoke_api_key(key_id, project_id)
	except LookupError as e:
		raise _http(e)
	return ApiResponse.ok(data=IngestionApiKeyResponse.from_entity(key), message="API key revoked")
