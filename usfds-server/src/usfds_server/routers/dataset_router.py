from pathlib import Path
import shutil
import tempfile
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from usfds_core.domain.entities.auth import ActorContext
from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import DataClassification, DatasetStatus
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.preprocessing_config import (
    DataMappingConfig,
    FeatureEngineeringConfig,
)
from usfds_core.repositories.base_user_repo import IUserRepository
from usfds_core.services.auth.authz_service import AuthzService
from usfds_core.services.data_management.service import DataManagementService
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.job_queue import (
    JOB_DATASET_INGESTION,
    JOB_FEATURE_ENGINEERING,
    JOB_SCHEMA_MAPPING,
    QUEUE_DATA_PIPELINE,
)
from usfds_server.config import settings
from usfds_server.dependencies import get_actor_context, get_authz_service, get_data_management_service, get_job_queue, get_storage
from usfds_server.providers.auth import get_user_repo
from usfds_server.schemas.base_response import ApiResponse, CursorPage, ResourceOwnerDto
from usfds_server.schemas.pagination import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    paginate_cursor,
    resolve_owners,
)
from usfds_server.schemas.dataset_api_schemas import (
    DatasetArtifactResponse,
    DatasetDetailResponse,
    DatasetResponse,
    ExportDatasetRequest,
    ImportDatasetRequest,
)

router = APIRouter(prefix="/api/v1/datasets", tags=["Data Management"])


def _build_dataset_response(
    dataset: Dataset,
    artifacts: List[DatasetArtifact],
    owner: Optional[ResourceOwnerDto] = None,
) -> DatasetResponse:
    latest_art = artifacts[-1] if artifacts else None
    latest_stage = (
        str(latest_art.pipeline_stage.value if hasattr(latest_art.pipeline_stage, "value") else latest_art.pipeline_stage)
        if latest_art else None
    )
    latest_status = (
        str(latest_art.validation_status.value if hasattr(latest_art.validation_status, "value") else latest_art.validation_status)
        if latest_art else None
    )

    quality_score = None
    if latest_art and isinstance(latest_art.validation_report, dict):
        quality_score = latest_art.validation_report.get("quality_score")

    return DatasetResponse(
        dataset_id=dataset.dataset_id,
        project_id=dataset.project_id,
        user_id=dataset.user_id,
        owner=owner,
        dataset_name=dataset.dataset_name,
        display_name=dataset.display_name,
        description=dataset.description,
        contains_pii=dataset.contains_pii,
        data_classification=(
            str(dataset.data_classification.value if hasattr(dataset.data_classification, "value") else dataset.data_classification)
            if dataset.data_classification else None
        ),
        status=str(dataset.status.value if hasattr(dataset.status, "value") else dataset.status),
        archived_at=dataset.archived_at,
        created_at=dataset.created_at,
        updated_at=dataset.updated_at,
        latest_stage=latest_stage,
        latest_validation_status=latest_status,
        quality_score=quality_score,
        artifacts_count=len(artifacts),
    )


def _build_artifact_response(art: DatasetArtifact) -> DatasetArtifactResponse:
    stage_str = str(art.pipeline_stage.value if hasattr(art.pipeline_stage, "value") else art.pipeline_stage)
    status_str = (
        str(art.validation_status.value if hasattr(art.validation_status, "value") else art.validation_status)
        if art.validation_status else None
    )
    quality_score = None
    if isinstance(art.validation_report, dict):
        quality_score = art.validation_report.get("quality_score")

    return DatasetArtifactResponse(
        artifact_id=art.artifact_id,
        dataset_id=art.dataset_id,
        parent_artifact_id=art.parent_artifact_id,
        pipeline_stage=stage_str,
        change_type=art.change_type,
        storage_path=art.storage_path,
        output_paths=art.output_paths,
        checksum_sha256=art.checksum_sha256,
        schema_snapshot=art.schema_snapshot,
        row_count=art.row_count,
        column_count=art.column_count,
        validation_status=status_str,
        quality_score=quality_score,
        validation_report=art.validation_report,
        created_by=art.created_by,
        created_at=art.created_at,
    )




@router.post("/import", response_model=ApiResponse[DatasetDetailResponse], status_code=status.HTTP_201_CREATED)
def import_dataset(
    req: ImportDatasetRequest,
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
    user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[DatasetDetailResponse]:
    """Entry point for Data Management: Ingest raw dataset from local file path, create Dataset entity,
    compute basic data profiling, and generate RAW artifact in one step.
    """
    authz.require_project_permission(actor, "dataset:create", req.project_id, action="create")
    try:
        classification = None
        if req.data_classification:
            try:
                classification = DataClassification(req.data_classification)
            except ValueError:
                classification = DataClassification.INTERNAL

        if settings.dispatch_backend == "queue":
            res = get_job_queue().enqueue_and_wait(
                QUEUE_DATA_PIPELINE,
                JOB_DATASET_INGESTION,
                {
                    "file_path": req.file_path,
                    "dataset_name": req.dataset_name,
                    "display_name": req.display_name,
                    "description": req.description,
                    "project_id": str(req.project_id) if req.project_id else None,
                    "user_id": str(actor.user_id),
                    "user_name": actor.username,
                    "contains_pii": req.contains_pii,
                    "data_classification": classification.value if classification else None,
                },
                job_id=f"ingest-{uuid4()}",
                timeout_seconds=settings.queue_wait_timeout_seconds,
            )
            dataset, artifacts, lineage = service.get_dataset(UUID(str(res["dataset_id"])))
            owner = resolve_owners(user_repo, [dataset.user_id]).get(dataset.user_id)
            detail = DatasetDetailResponse(
                dataset=_build_dataset_response(dataset, artifacts, owner=owner),
                artifacts=[_build_artifact_response(a) for a in artifacts],
                lineage=lineage.to_dict(),
            )
            return ApiResponse.ok(
                data=detail,
                status_code=status.HTTP_201_CREATED,
                message="Dataset imported successfully",
            )

        dataset, artifact = service.import_dataset(
            file_path=req.file_path,
            dataset_name=req.dataset_name,
            display_name=req.display_name,
            description=req.description,
            project_id=req.project_id,
            user_id=actor.user_id,
            contains_pii=req.contains_pii,
            data_classification=classification,
            user_name=actor.username,
        )
        lineage = service.get_lineage(dataset.dataset_id)
        owner = resolve_owners(user_repo, [dataset.user_id]).get(dataset.user_id)
        detail = DatasetDetailResponse(
            dataset=_build_dataset_response(dataset, [artifact], owner=owner),
            artifacts=[_build_artifact_response(artifact)],
            lineage=lineage.to_dict(),
        )
        return ApiResponse.ok(
            data=detail,
            status_code=status.HTTP_201_CREATED,
            message="Dataset imported successfully",
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ResourceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("", response_model=ApiResponse[CursorPage[DatasetResponse]])
def list_datasets(
    project_id: UUID = Query(..., description="Project ID"),
    search: Optional[str] = Query(None, description="Search query by name or description"),
    dataset_status: Optional[DatasetStatus] = Query(None, alias="status", description="Filter by ACTIVE / ARCHIVED"),
    include_archived: bool = Query(False, description="Include ARCHIVED datasets when status is not set"),
    limit: int = Query(DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
    cursor: Optional[str] = Query(None, description="Opaque pagination cursor"),
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
    user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[CursorPage[DatasetResponse]]:
    """List datasets for a project with latest pipeline stage, owner summary, and cursor pagination."""
    owner_filter = authz.resolve_project_list_owner(actor, "dataset:read", project_id)
    items = [
        (ds, arts)
        for ds, arts in service.list_datasets(
            project_id=project_id,
            search=search,
            include_archived=include_archived,
            status=dataset_status,
        )
        if owner_filter is None or ds.user_id == owner_filter
    ]
    page_items, next_cursor = paginate_cursor(
        items,
        limit=limit,
        cursor=cursor,
        key_fn=lambda row: row[0].dataset_id,
    )
    owners = resolve_owners(user_repo, (ds.user_id for ds, _ in page_items))
    return ApiResponse.ok(
        data=CursorPage(
            items=[_build_dataset_response(ds, arts, owner=owners.get(ds.user_id)) for ds, arts in page_items],
            nextCursor=next_cursor,
        ),
        message="Datasets retrieved successfully",
    )


@router.get("/{dataset_id}", response_model=ApiResponse[DatasetDetailResponse])
def get_dataset(
    dataset_id: UUID,
    project_id: UUID = Query(..., description="Project ID"),
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
    user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[DatasetDetailResponse]:
    """Retrieve complete metadata, history of artifacts, and lineage DAG for a dataset."""
    authz.require_project_scope(actor, "dataset:read", project_id)
    try:
        dataset, artifacts, lineage = service.get_dataset(dataset_id)
        if dataset.project_id != project_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{dataset_id}' not found in project '{project_id}'.",
            )
        authz.require_project_permission(actor, "dataset:read", project_id, owner_id=dataset.user_id)
        owner = resolve_owners(user_repo, [dataset.user_id]).get(dataset.user_id)
        detail = DatasetDetailResponse(
            dataset=_build_dataset_response(dataset, artifacts, owner=owner),
            artifacts=[_build_artifact_response(a) for a in artifacts],
            lineage=lineage.to_dict(),
        )
        return ApiResponse.ok(data=detail, message="Dataset retrieved successfully")
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post("/{dataset_id}/archive", response_model=ApiResponse[DatasetResponse], status_code=status.HTTP_200_OK)
def archive_dataset(
    dataset_id: UUID,
    project_id: UUID = Query(..., description="Project ID"),
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
    user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[DatasetResponse]:
    """Archive a dataset while preserving all DB lineage and storage artifacts (ISS-065)."""
    authz.require_project_scope(actor, "dataset:archive", project_id)
    try:
        dataset, artifacts, _ = service.get_dataset(dataset_id)
        if dataset.project_id != project_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{dataset_id}' not found in project '{project_id}'.",
            )
        authz.require_project_permission(
            actor, "dataset:archive", project_id, owner_id=dataset.user_id, action="mutate"
        )
        archived = service.archive_dataset(dataset_id)
        owner = resolve_owners(user_repo, [archived.user_id]).get(archived.user_id)
        return ApiResponse.ok(
            data=_build_dataset_response(archived, artifacts, owner=owner),
            message="Dataset archived successfully",
        )
    except ResourceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post("/{dataset_id}/unarchive", response_model=ApiResponse[DatasetResponse], status_code=status.HTTP_200_OK)
def unarchive_dataset(
    dataset_id: UUID,
    project_id: UUID = Query(..., description="Project ID"),
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
    user_repo: IUserRepository = Depends(get_user_repo),
) -> ApiResponse[DatasetResponse]:
    """Restore an ARCHIVED dataset back to ACTIVE (ISS-065)."""
    authz.require_project_scope(actor, "dataset:archive", project_id)
    try:
        dataset, artifacts, _ = service.get_dataset(dataset_id)
        if dataset.project_id != project_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{dataset_id}' not found in project '{project_id}'.",
            )
        authz.require_project_permission(
            actor, "dataset:archive", project_id, owner_id=dataset.user_id, action="mutate"
        )
        restored = service.unarchive_dataset(dataset_id)
        owner = resolve_owners(user_repo, [restored.user_id]).get(restored.user_id)
        return ApiResponse.ok(
            data=_build_dataset_response(restored, artifacts, owner=owner),
            message="Dataset restored successfully",
        )
    except ResourceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))



@router.post("/{dataset_id}/schema-mapping", response_model=ApiResponse[DatasetArtifactResponse], status_code=status.HTTP_201_CREATED)
def map_schema(
    dataset_id: UUID,
    mapping_config: DataMappingConfig,
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
) -> ApiResponse[DatasetArtifactResponse]:
    """Map raw columns to standard 5-core FDS fields, convert to mapped.parquet, and validate."""
    try:
        dataset, _, _ = service.get_dataset(dataset_id)
        authz.require_project_permission(
            actor, "dataset:update", dataset.project_id, owner_id=dataset.user_id, action="mutate"
        )
        if settings.dispatch_backend == "queue":
            res = get_job_queue().enqueue_and_wait(
                QUEUE_DATA_PIPELINE,
                JOB_SCHEMA_MAPPING,
                {
                    "dataset_id": str(dataset_id),
                    "mapping_config": mapping_config.model_dump(mode="json"),
                },
                job_id=f"map-{dataset_id}-{uuid4()}",
                timeout_seconds=settings.queue_wait_timeout_seconds,
            )
            artifact = service.get_artifact(dataset_id, UUID(str(res["artifact_id"])))
        else:
            artifact = service.map_schema(dataset_id=dataset_id, mapping_config=mapping_config)
        return ApiResponse.ok(
            data=_build_artifact_response(artifact),
            status_code=status.HTTP_201_CREATED,
            message="Schema mapped and validated successfully",
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ResourceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/{dataset_id}/artifacts/{artifact_id}", response_model=ApiResponse[DatasetArtifactResponse])
def get_artifact(
    dataset_id: UUID,
    artifact_id: UUID,
    project_id: UUID = Query(..., description="Project ID"),
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
) -> ApiResponse[DatasetArtifactResponse]:
    """Retrieve complete metadata and validation details for a specific artifact."""
    authz.require_project_scope(actor, "dataset:read", project_id)
    try:
        dataset, _, _ = service.get_dataset(dataset_id)
        if dataset.project_id != project_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset '{dataset_id}' not found in project '{project_id}'.",
            )
        authz.require_project_permission(actor, "dataset:read", project_id, owner_id=dataset.user_id)
        artifact = service.get_artifact(dataset_id, artifact_id)
        return ApiResponse.ok(
            data=_build_artifact_response(artifact),
            message="Artifact retrieved successfully",
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.post("/{dataset_id}/feature-engineering", response_model=ApiResponse[DatasetArtifactResponse], status_code=status.HTTP_201_CREATED)
def execute_feature_engineering(
    dataset_id: UUID,
    config: FeatureEngineeringConfig,
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
) -> ApiResponse[DatasetArtifactResponse]:
    """Execute feature engineering pipeline stage from MAPPED artifact."""
    try:
        dataset, _, _ = service.get_dataset(dataset_id)
        authz.require_project_permission(
            actor, "dataset:update", dataset.project_id, owner_id=dataset.user_id, action="mutate"
        )
        if settings.dispatch_backend == "queue":
            res = get_job_queue().enqueue_and_wait(
                QUEUE_DATA_PIPELINE,
                JOB_FEATURE_ENGINEERING,
                {
                    "dataset_id": str(dataset_id),
                    "config": config.model_dump(mode="json"),
                },
                job_id=f"fe-{dataset_id}-{uuid4()}",
                timeout_seconds=settings.queue_wait_timeout_seconds,
            )
            artifact = service.get_artifact(dataset_id, UUID(str(res["artifact_id"])))
        else:
            artifact = service.execute_feature_engineering(dataset_id, config)
        return ApiResponse.ok(
            data=_build_artifact_response(artifact),
            status_code=status.HTTP_201_CREATED,
            message="Feature engineering completed successfully",
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ResourceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))



@router.post("/{dataset_id}/artifacts/{artifact_id}/export")
def export_normalized_dataset(
    dataset_id: UUID,
    artifact_id: UUID,
    req: ExportDatasetRequest,
    presigned: bool = Query(False, description="Return a presigned download URL when backed by S3"),
    actor: ActorContext = Depends(get_actor_context),
    authz: AuthzService = Depends(get_authz_service),
    service: DataManagementService = Depends(get_data_management_service),
    storage: IFileStorage = Depends(get_storage),
) -> Any:
    """Export normalized dataset files as a compressed ZIP package."""
    try:
        dataset, _, _ = service.get_dataset(dataset_id)
        authz.require_project_permission(
            actor, "dataset:export", dataset.project_id, owner_id=dataset.user_id
        )
        # [26-11-25] ISS-044: Build ZIP on temp disk and stream/upload without holding archive bytes in RAM.
        tmp_dir = Path(tempfile.mkdtemp(prefix="usfds_ds_export_"))
        keep_tmp_dir = False
        try:
            export_zip = tmp_dir / "export.zip"
            filename = service.export_dataset_to_file(
                dataset_id=dataset_id,
                artifact_id=artifact_id,
                dest_path=export_zip,
                include_train=req.include_train,
                include_test=req.include_test,
                include_pipeline=req.include_pipeline,
                include_schema=req.include_schema,
                file_format=req.file_format,
            )
            if presigned:
                export_key = f"exports/datasets/{dataset_id}/{artifact_id}/{filename}"
                storage.upload_file(export_zip, export_key)
                dl_url = storage.generate_presigned_download_url(export_key, filename=filename)
                if dl_url:
                    return ApiResponse.ok(
                        data={"download_url": dl_url, "filename": filename, "object_key": export_key},
                        message="Dataset export bundle ready",
                    )
            keep_tmp_dir = True
            return FileResponse(
                export_zip,
                media_type="application/zip",
                filename=filename,
                background=BackgroundTask(shutil.rmtree, tmp_dir, ignore_errors=True),
            )
        finally:
            if not keep_tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)
    except FileNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


__all__ = ["router"]
