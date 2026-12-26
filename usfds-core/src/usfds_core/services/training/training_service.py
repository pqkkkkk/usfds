from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import logging
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Set, Tuple, Union
from uuid import UUID, uuid4
import json
import zipfile
import io

from usfds_core.domain.entities.dataset import DatasetArtifact
from usfds_core.domain.entities.enums import (
    DatasetRole,
    DatasetStatus,
    DetectionJobStatus,
    ExecutionType,
    ModelStatus,
    ModelVersionStatus,
    PipelineStage,
    ProjectStatus,
    TrainingReadiness,
    TrainingRunStatus,
    ValidationStatus,
)
from usfds_core.domain.entities.model import Model, ModelVersion, TrainingRun
from usfds_core.domain.exceptions import RemoteComputeProviderError, ResourceConflictError
from usfds_core.domain.schemas.model_plugin import ModelPluginManifest
from usfds_core.domain.schemas.training_config import TrainingRunConfig
from usfds_core.domain.schemas.training_payload import (
    ComputeRecommendation,
    ComputeTargetInfo,
    RemoteJobStatus,
    TrainingRunPayload,
    TrainingRunResult,
)
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_dataset_repo import IDatasetRepository
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.base_model_repo import IModelRepository
from usfds_core.repositories.base_model_version_repo import (
    DuplicateModelVersionError,
    DuplicateRunModelVersionError,
    IModelVersionRepository,
    format_model_version_label,
    parse_version_sort_key,
)
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.repositories.base_training_run_repo import ITrainingRunRepository
from usfds_core.domain.schemas.compute_payloads import PluginDryRunResult
from usfds_core.services.training.compute_policy import ComputeSelectionPolicy
from usfds_core.services.training.models.builtin_catalog import (
    get_builtin_spec,
    resolve_model_training_metadata,
    supported_builtin_names,
)
from usfds_core.services.training.dispatchers.base_dispatcher import ITrainingRunDispatcher
from usfds_core.services.training.dispatchers.routing_dispatcher import RoutingTrainingDispatcher
from usfds_core.services.training.plugins.executor import PluginDryRunExecutor
from usfds_core.services.training.plugins.register import (
    ModelPluginRegistrationService,
    PreparedPluginRegistrationPlan,
)
from usfds_core.services.training.plugins.validator import is_ignored_archive_path
from usfds_core.services.training.providers.base_provider import RemoteProviderRegistry
from usfds_core.storage.base_storage import IFileStorage
from usfds_core.storage.in_memory_storage import InMemoryFileStorage

logger = logging.getLogger(__name__)


@dataclass
class ModelLineageNode:
    id: str
    node_type: str
    stage: str
    label: str
    created_at: str
    parent_id: Optional[str] = None
    dataset_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ModelLineageEdge:
    source: str
    target: str


@dataclass
class ModelLineageGraph:
    root_version_id: Optional[str] = None
    root_run_id: Optional[str] = None
    nodes: List[ModelLineageNode] = field(default_factory=list)
    edges: List[ModelLineageEdge] = field(default_factory=list)


@dataclass
class ComparableArtifactSummary:
    artifact_id: str
    dataset_id: Optional[str] = None
    dataset_name: Optional[str] = None
    pipeline_stage: Optional[str] = None
    row_count: Optional[int] = None
    column_count: Optional[int] = None


@dataclass
class ComparableTrainingRunItem:
    run_id: UUID
    run_name: str
    model_id: Optional[UUID]
    model_name: Optional[str]
    display_name: Optional[str]
    framework: Optional[str]
    version_semver: Optional[str]
    dataset_artifact_id: Optional[UUID]
    dataset_name: Optional[str]
    duration_seconds: Optional[int]
    created_at: datetime
    default_threshold: float
    recommended_threshold: Optional[float]
    hyperparameters: Optional[Dict[str, Any]]
    preprocessing_config: Optional[Dict[str, Any]]
    selected_features: Optional[List[str]]
    custom_metrics: Optional[Dict[str, Any]]


@dataclass
class CompareTrainingRunsResult:
    same_dataset_artifact: bool
    dataset_artifacts_summary: Dict[str, ComparableArtifactSummary] = field(default_factory=dict)
    runs: List[ComparableTrainingRunItem] = field(default_factory=list)


class TrainingOrchestrationService:
    """Service orchestrating the complete lifecycle of Model Training:
    Pre-dispatch -> Dispatch -> Post-execution Registry Update.
    """

    def __init__(
        self,
        dispatcher: ITrainingRunDispatcher,
        training_run_repo: ITrainingRunRepository,
        model_version_repo: IModelVersionRepository,
        model_repo: IModelRepository,
        dataset_artifact_repo: IDatasetArtifactRepository,
        file_storage: Optional[IFileStorage] = None,
        plugin_registry: Optional[ModelPluginRegistrationService] = None,
        dataset_repo: Optional[IDatasetRepository] = None,
        provider_registry: Optional[RemoteProviderRegistry] = None,
        compute_policy: Optional[ComputeSelectionPolicy] = None,
        remote_timeout_seconds: Optional[int] = None,
        project_repo: Optional[IProjectRepository] = None,
        detection_job_repo: Optional[IDetectionJobRepository] = None,
        async_remote_submit: bool = False,
    ):
        self.dispatcher = dispatcher
        self.training_run_repo = training_run_repo
        self.model_version_repo = model_version_repo
        self.model_repo = model_repo
        self.dataset_artifact_repo = dataset_artifact_repo
        self.dataset_repo = dataset_repo
        self.project_repo = project_repo
        self.detection_job_repo = detection_job_repo
        self.file_storage = file_storage or InMemoryFileStorage()
        self.plugin_registry = plugin_registry or ModelPluginRegistrationService(
            model_repo=self.model_repo,
            file_storage=self.file_storage,
        )
        self.provider_registry = provider_registry
        self.compute_policy = compute_policy or ComputeSelectionPolicy()
        self.remote_timeout_seconds = remote_timeout_seconds
        self.async_remote_submit = bool(async_remote_submit)

    def _require_writable_project(self, project_id: Optional[UUID]) -> None:
        if project_id is None or self.project_repo is None:
            return
        project = self.project_repo.get_by_id(project_id)
        if project is None:
            return
        proj_status = project.status.value if hasattr(project.status, "value") else str(project.status)
        if proj_status == ProjectStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể thực hiện thao tác ghi hoặc huấn luyện."
            )

    def _extract_plugin_framework(self, model: Optional[Model]) -> Optional[str]:
        """Built-in framework from the catalog, or a SCRIPT plugin archive's plugin_manifest.json framework (best-effort)."""
        if model is None:
            return None
        exec_str = (
            model.execution_type.value
            if hasattr(model.execution_type, "value")
            else str(model.execution_type)
        )
        if exec_str.upper() == ExecutionType.BUILTIN.value:
            spec = get_builtin_spec(model.model_name)
            return spec.framework if spec else None
        if not model.entrypoint_uri or exec_str.upper() != ExecutionType.SCRIPT.value:
            return None
        try:
            if model.entrypoint_uri.lower().endswith(".zip") and self.file_storage.exists(model.entrypoint_uri):
                raw = self.file_storage.read_bytes(model.entrypoint_uri)
                with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
                    for name in zf.namelist():
                        parts = [
                            p for p in PurePosixPath(name.replace("\\", "/")).parts
                            if p not in ("", ".")
                        ]
                        if not parts or is_ignored_archive_path(parts):
                            continue
                        if parts[-1] == "plugin_manifest.json":
                            manifest = json.loads(zf.read(name).decode("utf-8"))
                            fw = manifest.get("framework")
                            if fw:
                                return str(fw)
        except Exception:
            return None
        return None

    def recommend_compute_target(
        self,
        model_id: Optional[UUID] = None,
        dataset_artifact_id: Optional[UUID] = None,
        requested_target: str = "auto",
    ) -> Tuple[List[ComputeTargetInfo], ComputeRecommendation]:
        """Return available compute targets and a recommendation for the given model & dataset artifact (ISS-009)."""
        model = self.model_repo.get_by_id(model_id) if model_id is not None else None
        if model_id is not None and model is None:
            raise ValueError(f"Model with ID {model_id} not found.")
        artifact = (
            self.dataset_artifact_repo.get_by_id(dataset_artifact_id)
            if dataset_artifact_id is not None
            else None
        )
        if dataset_artifact_id is not None and artifact is None:
            raise ValueError(f"DatasetArtifact with ID {dataset_artifact_id} not found.")
        plugin_framework = self._extract_plugin_framework(model)
        targets = self.compute_policy.list_targets(registry=self.provider_registry)
        recommendation = self.compute_policy.resolve(
            requested_target=requested_target,
            model=model,
            artifact=artifact,
            plugin_framework=plugin_framework,
            registry=self.provider_registry,
        )
        return targets, recommendation

    def prepare_and_dispatch(
        self,
        config: TrainingRunConfig,
        user_name: str = "system",
        user_id: Optional[UUID] = None,
    ) -> TrainingRun:
        """Pre-dispatch of training run. Validate, persist TrainingRun (PENDING/RUNNING), and dispatch payload."""
        # 1. Retrieve model
        model = self.model_repo.get_by_id(config.model_id)
        if not model:
            raise ValueError(f"Model with ID {config.model_id} not found.")
        model_status = model.status.value if hasattr(model.status, "value") else str(model.status)
        if model_status == ModelStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Mô hình '{model.model_name}' đang ở trạng thái ARCHIVED, không thể huấn luyện."
            )

        # 2. Retrieve & validate dataset artifact
        artifact = self.dataset_artifact_repo.get_by_id(config.dataset_artifact_id)
        if not artifact:
            raise ValueError(f"DatasetArtifact with ID {config.dataset_artifact_id} not found.")

        effective_project_id = config.project_id or model.project_id
        self._require_writable_project(effective_project_id)
        if (
            config.project_id is not None
            and model.project_id is not None
            and model.project_id != config.project_id
        ):
            raise ValueError("Selected Model does not belong to the specified project (BR-PM-06).")

        if self.dataset_repo is not None:
            dataset = self.dataset_repo.get_by_id(artifact.dataset_id)
            if effective_project_id is not None and (not dataset or dataset.project_id != effective_project_id):
                raise ValueError(
                    "Selected DatasetArtifact does not belong to the specified project (BR-PM-06)."
                )
            if dataset is not None:
                ds_status = dataset.status.value if hasattr(dataset.status, "value") else str(dataset.status)
                if ds_status == DatasetStatus.ARCHIVED.value:
                    raise ResourceConflictError(
                        f"Tập dữ liệu '{dataset.dataset_name}' đang ở trạng thái ARCHIVED, không thể huấn luyện."
                    )
                readiness = (
                    dataset.training_readiness.value
                    if hasattr(dataset.training_readiness, "value")
                    else str(dataset.training_readiness or TrainingReadiness.READY.value)
                )
                if readiness != TrainingReadiness.READY.value:
                    raise ResourceConflictError(
                        f"Tập dữ liệu '{dataset.dataset_name}' đang ở trạng thái '{readiness}', "
                        "chưa đủ nhãn xác minh để huấn luyện mô hình."
                    )

        allowed_stages = (PipelineStage.FEATURE_ENGINEERED, PipelineStage.PRE_PROCESSED)
        if artifact.pipeline_stage not in allowed_stages:
            raise ValueError(
                f"Training requires a FEATURE_ENGINEERED or PRE_PROCESSED dataset artifact, but received '{artifact.pipeline_stage}'."
            )

        if artifact.validation_status == ValidationStatus.FAILED:
            raise ValueError(
                "Cannot initiate training run on a dataset artifact with validation status FAILED."
            )

        output_paths = artifact.output_paths or {}
        train_storage_path = output_paths.get("train") or output_paths.get("train_enriched")
        if not train_storage_path:
            raise ValueError("Dataset artifact must specify an output path for 'train'.")
        test_storage_path = output_paths.get("test") or output_paths.get("test_enriched")

        # 2.1 Resolve fitted feature engineers, PRE_PROCESSED pipeline, non_ml_columns, and column mapping across artifact lineage
        fe_artifact_path: Optional[str] = None
        dataset_prep_artifact_path: Optional[str] = None
        non_ml_columns: List[str] = []
        column_mapping: Dict[str, str] = {}
        curr_art = artifact
        visited_ids = set()
        while curr_art is not None and curr_art.artifact_id not in visited_ids:
            visited_ids.add(curr_art.artifact_id)
            curr_outputs = curr_art.output_paths or {}
            if not fe_artifact_path:
                cand_fe = (
                    curr_outputs.get("fitted_engineers")
                    or curr_outputs.get("fe_pipeline")
                    or (
                        f"{curr_art.storage_path}/fitted_feature_engineers.joblib"
                        if curr_art.pipeline_stage == PipelineStage.FEATURE_ENGINEERED and curr_art.storage_path
                        else None
                    )
                )
                if cand_fe and self.file_storage.exists(cand_fe):
                    fe_artifact_path = cand_fe

            if not dataset_prep_artifact_path and curr_art.pipeline_stage == PipelineStage.PRE_PROCESSED:
                cand_prep = curr_outputs.get("pipeline")
                if cand_prep and self.file_storage.exists(cand_prep):
                    dataset_prep_artifact_path = cand_prep

            vr = curr_art.validation_report or {}
            if isinstance(vr, dict):
                if not column_mapping:
                    cm = vr.get("column_mapping") or vr.get("mapping_config")
                    if isinstance(cm, dict):
                        column_mapping = {str(k): str(v) for k, v in cm.items() if v}
                if not non_ml_columns:
                    raw_non_ml = vr.get("non_ml_columns") or vr.get("dropped_identifier_columns")
                    if isinstance(raw_non_ml, list):
                        non_ml_columns = [str(c) for c in raw_non_ml if c]

            if curr_art.parent_artifact_id:
                curr_art = self.dataset_artifact_repo.get_by_id(curr_art.parent_artifact_id)
            else:
                curr_art = None

        # 3. Extract target column from validation report
        val_report = artifact.validation_report or {}
        target_column = val_report.get("target_column", "label")

        # 4. Merge hyperparameters & validate per-run preprocessing / feature ablation (ISS-077)
        default_params = model.default_hyperparameters or {}
        run_params = config.hyperparameters or {}
        merged_params = {**default_params, **run_params}

        exec_str = (
            model.execution_type.value
            if hasattr(model.execution_type, "value")
            else str(model.execution_type)
        )
        capabilities, _ = resolve_model_training_metadata(exec_str, model.model_name)
        prep_dict: Optional[Dict[str, Any]] = None
        if config.preprocessing_config is not None:
            resampling_method = str(config.preprocessing_config.resampling.method or "none").strip().lower()
            if resampling_method != "none" and not capabilities.get("supports_resampling", True):
                raise ValueError(
                    str(
                        capabilities.get("resampling_disabled_reason")
                        or f"Mô hình '{model.model_name}' không hỗ trợ Resampling; hãy dùng pos_weight."
                    )
                )
            if (
                config.preprocessing_config.validation.early_stopping_patience is not None
                and not capabilities.get("supports_early_stopping", False)
            ):
                raise ValueError(
                    str(
                        capabilities.get("early_stopping_disabled_reason")
                        or f"Mô hình '{model.model_name}' không hỗ trợ Early Stopping."
                    )
                )
            prep_dict = config.preprocessing_config.model_dump(mode="json")

        selected_features_list: Optional[List[str]] = None
        if config.selected_features is not None:
            selected_features_list = [str(c).strip() for c in config.selected_features if str(c).strip()]
            if not selected_features_list:
                raise ValueError("Danh sách selected_features không được để trống.")

        # 4.5 Resolve compute target (ISS-009)
        plugin_framework = self._extract_plugin_framework(model)
        recommendation = self.compute_policy.resolve(
            requested_target=config.compute_target,
            model=model,
            artifact=artifact,
            plugin_framework=plugin_framework,
            registry=self.provider_registry,
        )
        compute_metadata: Dict[str, Any] = {
            "requested_target": recommendation.requested_target,
            "resolved_target": recommendation.resolved_target,
            "resource_tier": recommendation.resource_tier,
            "runtime_profile": recommendation.runtime_profile,
            "selection_reason": recommendation.selection_reason,
            "provider": recommendation.provider,
        }

        # 5. Create TrainingRun
        run_name = (
            config.run_name
            or f"run-{model.model_name}-{int(datetime.now(timezone.utc).timestamp())}"
        )
        resolved_project_id = config.project_id or model.project_id
        run = TrainingRun(
            project_id=resolved_project_id,
            user_id=user_id or uuid4(),
            model_id=model.model_id,
            run_name=run_name,
            hyperparameters=merged_params,
            preprocessing_config=prep_dict,
            selected_features=selected_features_list,
            compute_target=recommendation.resolved_target,
            compute_metadata=compute_metadata,
            status=TrainingRunStatus.PENDING,
            created_by=user_name,
        )
        self.training_run_repo.save(run)

        # 6. Link RunDataset
        self.training_run_repo.link_dataset(
            run_id=run.run_id,
            dataset_artifact_id=artifact.artifact_id,
            dataset_role=DatasetRole.TRAIN,
            sample_count=artifact.row_count,
        )

        # 7. Package Payload
        payload = TrainingRunPayload(
            run_id=run.run_id,
            model_id=model.model_id,
            model_name=model.model_name,
            execution_type=str(model.execution_type),
            entrypoint_uri=model.entrypoint_uri,
            train_storage_path=train_storage_path,
            test_storage_path=test_storage_path,
            fe_artifact_path=fe_artifact_path,
            dataset_prep_artifact_path=dataset_prep_artifact_path,
            non_ml_columns=non_ml_columns,
            column_mapping=column_mapping,
            target_column=target_column,
            hyperparameters=merged_params,
            preprocessing_config=prep_dict,
            selected_features=selected_features_list,
            compute_target=recommendation.resolved_target,
            timeout_seconds=(
                self.remote_timeout_seconds if recommendation.provider is not None else None
            ),
        )

        if recommendation.provider is not None:
            if not isinstance(self.dispatcher, RoutingTrainingDispatcher):
                raise ValueError(
                    "Remote compute dispatch requires RoutingTrainingDispatcher."
                )
            if self.async_remote_submit:
                _job_spec, spec_path = self.dispatcher.stage_remote_job_spec(
                    payload=payload,
                    provider_id=recommendation.provider,
                    resource_tier=recommendation.resource_tier,
                    runtime_profile=recommendation.runtime_profile,
                    metadata=compute_metadata,
                )
                meta = dict(run.compute_metadata) if isinstance(run.compute_metadata, dict) else {}
                meta["spec_storage_path"] = spec_path
                meta["submission_state"] = "QUEUED"
                run.compute_metadata = meta
                run.status = TrainingRunStatus.PENDING
                run.external_job_id = None
                run.started_at = None
                self.training_run_repo.save(run)
                logger.info(
                    f"Staged remote training run {run.run_id} for async submission to '{recommendation.provider}' "
                    f"(spec={spec_path}, tier={recommendation.resource_tier})."
                )
                return run

            try:
                external_job_id = self.dispatcher.dispatch_remote(
                    payload=payload,
                    provider_id=recommendation.provider,
                    resource_tier=recommendation.resource_tier,
                    runtime_profile=recommendation.runtime_profile,
                    metadata=compute_metadata,
                )
            except RemoteComputeProviderError as exc:
                run.status = TrainingRunStatus.FAILED
                run.error_message = str(exc)
                run.completed_at = datetime.now(timezone.utc)
                meta = dict(run.compute_metadata) if isinstance(run.compute_metadata, dict) else {}
                meta["submission_state"] = "FAILED"
                run.compute_metadata = meta
                self.training_run_repo.save(run)
                raise
            run.external_job_id = external_job_id
            run.status = TrainingRunStatus.RUNNING
            run.started_at = datetime.now(timezone.utc)
            self.training_run_repo.save(run)
            logger.info(
                f"Submitted remote training run {run.run_id} to '{recommendation.provider}' "
                f"(external_job_id={external_job_id}, tier={recommendation.resource_tier})."
            )
            return run

        run.status = TrainingRunStatus.RUNNING
        run.started_at = datetime.now(timezone.utc)
        self.training_run_repo.save(run)
        logger.info(f"Dispatching training run {run.run_id} via {type(self.dispatcher).__name__}...")
        self.dispatcher.dispatch_run(payload)

        return run

    def apply_remote_status(self, run_id: UUID, remote_status: RemoteJobStatus) -> TrainingRun:
        """Apply a polled RemoteJobStatus to a TrainingRun atomically and idempotently (ISS-009)."""
        run = self.training_run_repo.get_by_id_for_update(run_id)
        if not run:
            raise ValueError(f"TrainingRun with ID {run_id} not found.")

        # Idempotent guard: only transition runs that are still RUNNING and have not registered a version yet
        if run.status != TrainingRunStatus.RUNNING or run.version_id is not None:
            return run

        if remote_status.state in ("PENDING", "RUNNING"):
            return run

        if remote_status.state == "COMPLETED":
            if remote_status.result is None:
                return self.handle_training_completion(
                    TrainingRunResult(
                        run_id=run_id,
                        is_success=False,
                        error_message="Remote provider reported COMPLETED without TrainingRunResult.",
                    )
                )
            result = remote_status.result.model_copy(update={"run_id": run_id})
            return self.handle_training_completion(result)

        # FAILED or CANCELLED
        return self.handle_training_completion(
            TrainingRunResult(
                run_id=run_id,
                is_success=False,
                error_message=remote_status.error_message
                or f"Remote training job ended with state {remote_status.state}.",
            )
        )

    def sync_remote_run(self, run_id: UUID, timeout_seconds: float = 5.0) -> TrainingRun:
        """Poll the external compute provider for a RUNNING remote run and persist any terminal state (ISS-009)."""
        run = self.training_run_repo.get_by_id(run_id)
        if not run:
            raise ValueError(f"TrainingRun with ID {run_id} not found.")

        if run.status != TrainingRunStatus.RUNNING or not run.external_job_id:
            return run
        if self.provider_registry is None:
            return run

        provider_id = None
        if isinstance(run.compute_metadata, dict):
            provider_id = run.compute_metadata.get("provider")
        provider_id = provider_id or run.compute_target
        if not provider_id:
            return run

        provider = self.provider_registry.get(str(provider_id))
        if provider is None:
            return run

        remote_status = provider.poll(run.external_job_id, timeout_seconds=timeout_seconds)
        return self.apply_remote_status(run_id, remote_status)

    def handle_training_completion(self, result: TrainingRunResult) -> TrainingRun:
        """Post-execution of training run. Handle worker results and register candidate ModelVersion if succeeded."""
        run = self.training_run_repo.get_by_id_for_update(result.run_id)
        if not run:
            raise ValueError(f"TrainingRun with ID {result.run_id} not found.")

        # Idempotency guard against concurrent pollers / duplicate completion notifications
        if run.status == TrainingRunStatus.COMPLETED and run.version_id is not None:
            return run

        run.completed_at = datetime.now(timezone.utc)
        run.duration_seconds = result.duration_seconds

        if result.is_success:
            run.status = TrainingRunStatus.COMPLETED
            run.accuracy = result.metrics.get("accuracy")
            run.precision_score = result.metrics.get("precision")
            run.recall_score = result.metrics.get("recall")
            run.f1_score = result.metrics.get("f1_score")
            run.loss = result.metrics.get("loss")
            run.custom_metrics = result.metrics
            run.metrics_path = getattr(result, "metrics_uri", None)
            run.eval_predictions_path = getattr(result, "eval_predictions_uri", None)

            rec = result.metrics.get("recommended_thresholds", {})
            if isinstance(rec, dict) and "best_f1" in rec and isinstance(rec["best_f1"], dict):
                run.recommended_threshold = rec["best_f1"].get("threshold")

            # Guarantee 1 TrainingRun <-> at most 1 ModelVersion even under concurrent completion writers.
            existing_for_run = self.model_version_repo.get_by_run_id(run.run_id)
            if existing_for_run is not None:
                model_version = existing_for_run
                next_semver = existing_for_run.semver
            else:
                # Auto-increment version (v1, v2, v3...) scoped by (project_id, model_id) with retry on concurrent distinct runs
                max_attempts = 5
                model_version = None
                next_semver = "v1"
                for attempt in range(max_attempts):
                    next_semver = self._resolve_next_semver(run.model_id, project_id=run.project_id)
                    candidate = ModelVersion(
                        model_id=run.model_id,
                        project_id=run.project_id,
                        user_id=run.user_id,
                        run_id=run.run_id,
                        semver=next_semver,
                        artifact_uri=result.artifact_uri or "",
                        checksum_sha256=result.checksum_sha256,
                        framework=result.framework,
                        decision_threshold=run.recommended_threshold if run.recommended_threshold is not None else 0.5,
                        status=ModelVersionStatus.CANDIDATE,
                        registered_by=run.created_by,
                    )
                    try:
                        model_version = self.model_version_repo.save(candidate)
                        break
                    except DuplicateRunModelVersionError:
                        existing_for_run = self.model_version_repo.get_by_run_id(run.run_id)
                        if existing_for_run is not None:
                            model_version = existing_for_run
                            next_semver = existing_for_run.semver
                            break
                        raise
                    except DuplicateModelVersionError:
                        existing_for_run = self.model_version_repo.get_by_run_id(run.run_id)
                        if existing_for_run is not None:
                            model_version = existing_for_run
                            next_semver = existing_for_run.semver
                            break
                        if attempt == max_attempts - 1:
                            raise
                        logger.warning(
                            f"Duplicate model version '{next_semver}' for model {run.model_id} "
                            f"(attempt {attempt + 1}/{max_attempts}); retrying."
                        )

            assert model_version is not None
            run.version_id = model_version.version_id
            logger.info(f"Training run {run.run_id} succeeded. Registered ModelVersion {next_semver} with threshold {model_version.decision_threshold}.")
        else:
            run.status = TrainingRunStatus.FAILED
            run.error_message = result.error_message
            logger.error(f"Training run {run.run_id} failed: {result.error_message}")

        self.training_run_repo.save(run)
        return run

    def _resolve_next_semver(
        self,
        model_id: Optional[UUID],
        project_id: Optional[UUID] = None,
    ) -> str:
        """Determine next monotonic version (v1, v2, v3...) for a model within a project scope."""
        if not model_id:
            return "v1"

        latest = self.model_version_repo.get_latest_version(
            model_id,
            project_id=project_id,
            scope_to_project=True,
        )
        if not latest or not latest.semver:
            return "v1"

        sort_key = parse_version_sort_key(latest.semver)
        if sort_key[0] == 1:
            return f"v{sort_key[1] + 1}"
        return "v1"

    def prepare_plugin_registration(
        self,
        model_artifact_path: Optional[str] = None,
        user_id: Optional[Union[UUID, str]] = "mock_user",
        project_id: Optional[UUID] = None,
        manifest_override: Optional[ModelPluginManifest] = None,
        zip_bytes: Optional[bytes] = None,
    ) -> PreparedPluginRegistrationPlan:
        """Phase 1 (short OLTP read): validate writable project and resolve staged/bytes/dir plugin source."""
        self._require_writable_project(project_id)
        if zip_bytes is not None:
            return self.plugin_registry.prepare_plugin_registration(
                user_id=user_id,
                project_id=project_id,
                manifest_override=manifest_override,
                zip_bytes=zip_bytes,
            )

        if not model_artifact_path:
            raise ValueError("Either model_artifact_path or zip_bytes must be provided.")

        local_path = Path(model_artifact_path)
        if self.file_storage.exists(model_artifact_path):
            return self.plugin_registry.prepare_plugin_registration(
                user_id=user_id,
                project_id=project_id,
                manifest_override=manifest_override,
                staged_zip_path=model_artifact_path,
            )
        if hasattr(self.file_storage, "base_dir") and local_path.is_dir():
            return self.plugin_registry.prepare_plugin_registration(
                user_id=user_id,
                project_id=project_id,
                manifest_override=manifest_override,
                local_plugin_dir=local_path,
            )
        raise ValueError(f"Model artifact at {model_artifact_path} not found.")

    def finalize_plugin_registration(
        self,
        plan: PreparedPluginRegistrationPlan,
        result: PluginDryRunResult,
        *,
        cleanup_staging: bool = True,
    ) -> Model:
        """Phase 3 (short OLTP commit): persist Model or raise on validation error."""
        model, validation_result = self.plugin_registry.finalize_plugin_registration(
            plan,
            result,
            cleanup_staging=cleanup_staging,
        )
        if model:
            logger.info(f"Model registered: {model.model_name} (ID: {model.model_id})")
            return model

        logger.error(f"Model registration failed: {validation_result.errors}")
        raise ValueError(f"Model registration failed: {validation_result.errors}")

    def register_plugged_model(
        self,
        model_artifact_path: Optional[str] = None,
        user_id: Optional[Union[UUID, str]] = "mock_user",
        project_id: Optional[UUID] = None,
        manifest_override: Optional[ModelPluginManifest] = None,
        zip_bytes: Optional[bytes] = None,
    ) -> Model:
        """Validate and register a user-imported custom model plugin via prepare -> PluginDryRunExecutor -> finalize."""
        if not hasattr(self.plugin_registry, "prepare_plugin_registration"):
            self._require_writable_project(project_id)
            staged_plugin_path: Optional[str] = None
            if zip_bytes is not None:
                model, validation_result = self.plugin_registry.register_from_zip(
                    zip_bytes=zip_bytes,
                    user_id=user_id,
                    manifest_override=manifest_override,
                    project_id=project_id,
                )
            else:
                if not model_artifact_path:
                    raise ValueError("Either model_artifact_path or zip_bytes must be provided.")
                local_path = Path(model_artifact_path)
                if self.file_storage.exists(model_artifact_path):
                    model_source = self.file_storage.read_bytes(model_artifact_path)
                    model, validation_result = self.plugin_registry.register_from_zip(
                        zip_bytes=model_source,
                        user_id=user_id,
                        manifest_override=manifest_override,
                        project_id=project_id,
                    )
                    staged_plugin_path = model_artifact_path
                elif hasattr(self.file_storage, "base_dir") and local_path.is_dir():
                    model, validation_result = self.plugin_registry.register_from_directory(
                        plugin_dir=local_path,
                        user_id=user_id,
                        manifest_override=manifest_override,
                        project_id=project_id,
                    )
                else:
                    raise ValueError(f"Model artifact at {model_artifact_path} not found.")
            if model:
                if staged_plugin_path:
                    from usfds_core.storage.staging import cleanup_staged_upload

                    cleanup_staged_upload(self.file_storage, staged_plugin_path)
                logger.info(f"Model registered: {model.model_name} (ID: {model.model_id})")
                return model
            logger.error(f"Model registration failed: {validation_result.errors}")
            raise ValueError(f"Model registration failed: {validation_result.errors}")

        plan = self.prepare_plugin_registration(
            model_artifact_path=model_artifact_path,
            user_id=user_id,
            project_id=project_id,
            manifest_override=manifest_override,
            zip_bytes=zip_bytes,
        )
        executor = PluginDryRunExecutor(
            file_storage=self.file_storage,
            validator=self.plugin_registry.validator,
        )
        if plan.local_plugin_dir is not None:
            result = executor.validate_and_package_directory(plan.local_plugin_dir, plan.payload)
        else:
            result = executor.execute(plan.payload)
        return self.finalize_plugin_registration(plan, result, cleanup_staging=True)

    def register_builtin_model(
        self,
        model_name: str,
        user_id: Optional[Union[UUID, str]] = "system",
        project_id: Optional[UUID] = None,
        display_name: Optional[str] = None,
        description: Optional[str] = None,
        default_hyperparameters: Optional[Dict[str, Any]] = None,
        hyperparameter_schema: Optional[Dict[str, Any]] = None,
    ) -> Model:
        """Register a built-in algorithm model (e.g., 'random_forest' or 'xgboost') in the Model Registry."""
        self._require_writable_project(project_id)
        if get_builtin_spec(model_name) is None:
            raise ValueError(
                f"Unsupported built-in model '{model_name}'. Supported built-in models: {list(supported_builtin_names())}"
            )

        resolved_user_id = self.plugin_registry._resolve_user_id(user_id)
        model = Model(
            project_id=project_id,
            model_name=model_name.strip().lower(),
            user_id=resolved_user_id,
            display_name=display_name or model_name,
            description=description,
            execution_type=ExecutionType.BUILTIN,
            default_hyperparameters=default_hyperparameters or {},
            hyperparameter_schema=hyperparameter_schema or {},
        )
        self.model_repo.save(model)
        logger.info(f"Built-in model registered: {model.model_name} (ID: {model.model_id})")
        return model

    def list_models(
        self,
        project_id: Optional[UUID] = None,
        include_archived: bool = False,
        status: Optional[Union[ModelStatus, str]] = None,
    ) -> List[Model]:
        """List registered models, optionally filtered by project_id, status, or include_archived."""
        models = self.model_repo.list_models(include_archived=include_archived, status=status)
        if project_id is not None:
            return [m for m in models if m.project_id == project_id or m.project_id is None]
        return models

    def get_model(self, model_id: UUID) -> Model:
        """Retrieve a Model by ID or raise ValueError if not found."""
        model = self.model_repo.get_by_id(model_id)
        if not model:
            raise ValueError(f"Model with ID {model_id} not found.")
        return model

    @staticmethod
    def _job_references_any_version(job: Any, target_version_ids: Set[UUID]) -> bool:
        if job.model_version_id in target_version_ids:
            return True
        policy = getattr(job, "decision_policy", None)
        if isinstance(policy, dict):
            for entry in policy.get("models") or []:
                if isinstance(entry, dict) and entry.get("model_version_id"):
                    try:
                        if UUID(str(entry["model_version_id"])) in target_version_ids:
                            return True
                    except (ValueError, TypeError):
                        pass
        return False

    def archive_model(self, model_id: UUID) -> Model:
        """Archive a Model while blocking if active runs/jobs or APPROVED versions exist (ISS-065)."""
        model = self.get_model(model_id)
        self._require_writable_project(model.project_id)

        cur_status = model.status.value if hasattr(model.status, "value") else str(model.status)
        if cur_status == ModelStatus.ARCHIVED.value:
            raise ResourceConflictError(f"Mô hình '{model.model_name}' đã ở trạng thái ARCHIVED.")

        runs = self.training_run_repo.list_by_model(model.model_id)
        active_runs = [
            r
            for r in runs
            if (r.status.value if hasattr(r.status, "value") else str(r.status))
            in (TrainingRunStatus.PENDING.value, TrainingRunStatus.RUNNING.value)
        ]
        if active_runs:
            raise ResourceConflictError(
                f"Không thể lưu trữ mô hình '{model.model_name}' khi đang có {len(active_runs)} "
                "tiến trình huấn luyện (TrainingRun) ở trạng thái PENDING/RUNNING."
            )

        versions = self.model_version_repo.list_by_model(model.model_id, include_archived=True)
        approved_versions = [
            v
            for v in versions
            if (v.status.value if hasattr(v.status, "value") else str(v.status))
            == ModelVersionStatus.APPROVED.value
        ]
        if approved_versions:
            raise ResourceConflictError(
                f"Không thể lưu trữ mô hình '{model.model_name}' khi đang có {len(approved_versions)} "
                "phiên bản ở trạng thái APPROVED."
            )

        if self.detection_job_repo is not None:
            version_ids = {v.version_id for v in versions}
            project_ids = {v.project_id for v in versions if v.project_id is not None}
            if model.project_id is not None:
                project_ids.add(model.project_id)
            active_jobs = [
                j
                for pid in project_ids
                for j in self.detection_job_repo.list_by_project(pid)
                if self._job_references_any_version(j, version_ids)
                and (j.status.value if hasattr(j.status, "value") else str(j.status))
                in (DetectionJobStatus.PENDING.value, DetectionJobStatus.RUNNING.value)
            ]
            if active_jobs:
                raise ResourceConflictError(
                    f"Không thể lưu trữ mô hình '{model.model_name}' khi đang có {len(active_jobs)} "
                    "tác vụ phát hiện (DetectionJob) ở trạng thái PENDING/RUNNING."
                )

        now = datetime.now(timezone.utc)
        model.status = ModelStatus.ARCHIVED
        model.archived_at = now
        model.updated_at = now
        return self.model_repo.save(model)

    def unarchive_model(self, model_id: UUID) -> Model:
        """Restore an ARCHIVED Model back to ACTIVE."""
        model = self.get_model(model_id)
        self._require_writable_project(model.project_id)

        cur_status = model.status.value if hasattr(model.status, "value") else str(model.status)
        if cur_status != ModelStatus.ARCHIVED.value:
            raise ResourceConflictError(f"Mô hình '{model.model_name}' không ở trạng thái ARCHIVED.")

        now = datetime.now(timezone.utc)
        model.status = ModelStatus.ACTIVE
        model.archived_at = None
        model.updated_at = now
        return self.model_repo.save(model)

    def list_model_versions(
        self,
        model_id: UUID,
        project_id: Optional[UUID] = None,
        include_archived: bool = False,
        status: Optional[Union[ModelVersionStatus, str]] = None,
    ) -> List[ModelVersion]:
        """List versions registered for a given model, optionally filtered by project_id, status, or include_archived."""
        self.get_model(model_id)
        return self.model_version_repo.list_by_model(
            model_id,
            project_id=project_id,
            include_archived=include_archived,
            status=status,
        )

    def get_model_version(self, version_id: UUID) -> ModelVersion:
        """Retrieve a ModelVersion by ID or raise ValueError if not found."""
        version = self.model_version_repo.get_by_id(version_id)
        if not version:
            raise ValueError(f"ModelVersion with ID {version_id} not found.")
        return version

    def archive_model_version(
        self,
        version_id: UUID,
        model_id: Optional[UUID] = None,
    ) -> ModelVersion:
        """Archive a ModelVersion while persisting archived_from_status and blocking APPROVED/in-use versions (ISS-065)."""
        version = self.get_model_version(version_id)
        if model_id is not None and version.model_id != model_id:
            raise ValueError(f"ModelVersion '{version_id}' không thuộc mô hình '{model_id}'.")

        self._require_writable_project(version.project_id)

        cur_status = version.status.value if hasattr(version.status, "value") else str(version.status)
        if cur_status == ModelVersionStatus.ARCHIVED.value:
            raise ResourceConflictError(f"Phiên bản mô hình '{version.semver}' đã ở trạng thái ARCHIVED.")
        if cur_status == ModelVersionStatus.APPROVED.value:
            raise ResourceConflictError(
                f"Không thể lưu trữ phiên bản mô hình '{version.semver}' đang ở trạng thái APPROVED."
            )

        if self.detection_job_repo is not None and version.project_id is not None:
            active_jobs = [
                j
                for j in self.detection_job_repo.list_by_project(version.project_id)
                if self._job_references_any_version(j, {version.version_id})
                and (j.status.value if hasattr(j.status, "value") else str(j.status))
                in (DetectionJobStatus.PENDING.value, DetectionJobStatus.RUNNING.value)
            ]
            if active_jobs:
                raise ResourceConflictError(
                    f"Không thể lưu trữ phiên bản mô hình '{version.semver}' khi đang có {len(active_jobs)} "
                    "tác vụ phát hiện (DetectionJob) ở trạng thái PENDING/RUNNING."
                )

        now = datetime.now(timezone.utc)
        version.archived_from_status = (
            version.status if isinstance(version.status, ModelVersionStatus) else ModelVersionStatus(cur_status)
        )
        version.status = ModelVersionStatus.ARCHIVED
        version.archived_at = now
        return self.model_version_repo.save(version)

    def unarchive_model_version(
        self,
        version_id: UUID,
        model_id: Optional[UUID] = None,
    ) -> ModelVersion:
        """Restore an ARCHIVED ModelVersion to its archived_from_status (fallback: DEPRECATED)."""
        version = self.get_model_version(version_id)
        if model_id is not None and version.model_id != model_id:
            raise ValueError(f"ModelVersion '{version_id}' không thuộc mô hình '{model_id}'.")

        self._require_writable_project(version.project_id)

        cur_status = version.status.value if hasattr(version.status, "value") else str(version.status)
        if cur_status != ModelVersionStatus.ARCHIVED.value:
            raise ResourceConflictError(f"Phiên bản mô hình '{version.semver}' không ở trạng thái ARCHIVED.")

        prev = version.archived_from_status
        if prev is not None:
            restored = prev if isinstance(prev, ModelVersionStatus) else ModelVersionStatus(str(prev))
            if restored == ModelVersionStatus.ARCHIVED:
                restored = ModelVersionStatus.DEPRECATED
        else:
            restored = ModelVersionStatus.DEPRECATED

        version.status = restored
        version.archived_from_status = None
        version.archived_at = None
        return self.model_version_repo.save(version)

    def activate_model_version(
        self,
        version_id: UUID,
        decision_threshold: Optional[float] = None,
        description: Optional[str] = None,
    ) -> ModelVersion:
        """Verify artifact integrity, update decision_threshold, and set ModelVersion status to APPROVED (SUC-10)."""
        version = self.get_model_version(version_id)
        self._require_writable_project(version.project_id)

        cur_status = version.status.value if hasattr(version.status, "value") else str(version.status)
        if cur_status == ModelVersionStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Phiên bản mô hình '{version.semver}' đang ở trạng thái ARCHIVED, không thể phê duyệt (APPROVED)."
            )

        parent_model = self.model_repo.get_by_id(version.model_id)
        if parent_model is not None:
            m_status = parent_model.status.value if hasattr(parent_model.status, "value") else str(parent_model.status)
            if m_status == ModelStatus.ARCHIVED.value:
                raise ResourceConflictError(
                    f"Mô hình '{parent_model.model_name}' đang ở trạng thái ARCHIVED, không thể phê duyệt phiên bản."
                )

        if not version.artifact_uri:
            raise ValueError("ModelVersion has no artifact_uri registered.")

        # 1. Read artifact bytes from IFileStorage to verify existence & SHA-256 checksum
        artifact_bytes: Optional[bytes] = None
        if self.file_storage.exists(version.artifact_uri):
            artifact_bytes = self.file_storage.read_bytes(version.artifact_uri)

        if artifact_bytes is None:
            raise ValueError(
                f"Integrity check failed: Model artifact '{version.artifact_uri}' does not exist in storage."
            )

        if version.checksum_sha256:
            actual_checksum = hashlib.sha256(artifact_bytes).hexdigest()
            if actual_checksum != version.checksum_sha256:
                raise ValueError(
                    "Integrity check failed: Model artifact SHA-256 checksum mismatch."
                )

        # 2. Update threshold and optional description
        if decision_threshold is not None:
            if not (0.0 < decision_threshold < 1.0):
                raise ValueError("decision_threshold must be strictly between 0.0 and 1.0.")
            version.decision_threshold = round(float(decision_threshold), 4)

        if description is not None:
            version.description = description

        # 3. Independently activate version (APPROVED)
        version.status = ModelVersionStatus.APPROVED
        self.model_version_repo.save(version)
        logger.info(
            f"Activated ModelVersion {version.version_id} ({version.semver}) "
            f"with threshold={version.decision_threshold}."
        )
        return version

    def get_run_dataset_artifact_id(self, run_id: UUID) -> Optional[UUID]:
        """Return the primary training dataset_artifact_id linked to a training run."""
        linked = self.training_run_repo.get_linked_datasets(run_id)
        if not linked:
            return None
        return linked[0].dataset_artifact_id

    def list_training_runs(
        self,
        model_id: Optional[UUID] = None,
        project_id: Optional[UUID] = None,
    ) -> List[TrainingRun]:
        """List training runs, optionally filtered by model_id and/or project_id."""
        if model_id is not None:
            runs = self.training_run_repo.list_by_model(model_id)
        else:
            models = self.model_repo.list_models(include_archived=True)
            runs = []
            for m in models:
                runs.extend(self.training_run_repo.list_by_model(m.model_id))
            runs.sort(key=lambda r: r.created_at, reverse=True)

        if project_id is not None:
            runs = [
                r for r in runs
                if r.project_id == project_id
            ]
        return runs

    def get_training_run(self, run_id: UUID) -> TrainingRun:
        """Retrieve a TrainingRun by ID or raise ValueError if not found."""
        run = self.training_run_repo.get_by_id(run_id)
        if not run:
            raise ValueError(f"TrainingRun with ID {run_id} not found.")
        return run

    def get_model_version_lineage(self, version_id: UUID) -> ModelLineageGraph:
        """Trace upstream lineage for a ModelVersion (DatasetArtifacts -> TrainingRun -> ModelVersion)."""
        version = self.get_model_version(version_id)
        run: Optional[TrainingRun] = (
            self.training_run_repo.get_by_id(version.run_id)
            if version.run_id is not None
            else None
        )
        return self._build_lineage_graph(
            run=run,
            version=version,
            root_version_id=str(version.version_id),
            root_run_id=str(run.run_id) if run is not None else None,
        )

    def get_training_run_lineage(self, run_id: UUID) -> ModelLineageGraph:
        """Trace upstream lineage for a TrainingRun (DatasetArtifacts -> TrainingRun [-> ModelVersion])."""
        run = self.get_training_run(run_id)
        version: Optional[ModelVersion] = (
            self.model_version_repo.get_by_id(run.version_id)
            if run.version_id is not None
            else None
        )
        return self._build_lineage_graph(
            run=run,
            version=version,
            root_version_id=str(version.version_id) if version is not None else None,
            root_run_id=str(run.run_id),
        )

    def _build_lineage_graph(
        self,
        run: Optional[TrainingRun],
        version: Optional[ModelVersion],
        root_version_id: Optional[str],
        root_run_id: Optional[str],
    ) -> ModelLineageGraph:
        nodes: List[ModelLineageNode] = []
        edges: List[ModelLineageEdge] = []
        last_node_id: Optional[str] = None

        if run is not None:
            leaf_artifact_id = self.get_run_dataset_artifact_id(run.run_id)
            artifact_chain: List[DatasetArtifact] = []
            visited: Set[UUID] = set()
            curr_id = leaf_artifact_id
            while curr_id is not None and curr_id not in visited:
                visited.add(curr_id)
                art = self.dataset_artifact_repo.get_by_id(curr_id)
                if art is None:
                    break
                artifact_chain.append(art)
                curr_id = art.parent_artifact_id

            artifact_chain.reverse()
            for art in artifact_chain:
                art_id_str = str(art.artifact_id)
                stage_str = (
                    art.pipeline_stage.value
                    if hasattr(art.pipeline_stage, "value")
                    else str(art.pipeline_stage)
                )
                val_status = (
                    art.validation_status.value
                    if hasattr(art.validation_status, "value")
                    else str(art.validation_status)
                )
                nodes.append(
                    ModelLineageNode(
                        id=art_id_str,
                        node_type="DATASET_ARTIFACT",
                        stage=stage_str,
                        label=stage_str,
                        created_at=(
                            art.created_at.isoformat()
                            if hasattr(art.created_at, "isoformat")
                            else str(art.created_at)
                        ),
                        parent_id=last_node_id,
                        dataset_id=str(art.dataset_id),
                        metadata={
                            "storage_path": art.storage_path,
                            "row_count": art.row_count,
                            "column_count": art.column_count,
                            "validation_status": val_status,
                            "checksum_sha256": art.checksum_sha256,
                            "change_type": art.change_type,
                        },
                    )
                )
                if last_node_id is not None:
                    edges.append(ModelLineageEdge(source=last_node_id, target=art_id_str))
                last_node_id = art_id_str

            run_id_str = str(run.run_id)
            run_status = (
                run.status.value if hasattr(run.status, "value") else str(run.status)
            )
            model_obj = (
                self.model_repo.get_by_id(run.model_id)
                if run.model_id is not None
                else None
            )
            nodes.append(
                ModelLineageNode(
                    id=run_id_str,
                    node_type="TRAINING_RUN",
                    stage="TRAINING_RUN",
                    label=run.run_name,
                    created_at=(
                        run.created_at.isoformat()
                        if hasattr(run.created_at, "isoformat")
                        else str(run.created_at)
                    ),
                    parent_id=last_node_id,
                    metadata={
                        "run_name": run.run_name,
                        "status": run_status,
                        "model_name": model_obj.model_name if model_obj else None,
                        "display_name": model_obj.display_name if model_obj else None,
                        "duration_seconds": run.duration_seconds,
                        "f1_score": run.f1_score,
                        "compute_target": run.compute_target,
                    },
                )
            )
            if last_node_id is not None:
                edges.append(ModelLineageEdge(source=last_node_id, target=run_id_str))
            last_node_id = run_id_str

        if version is not None:
            ver_id_str = str(version.version_id)
            ver_status = (
                version.status.value
                if hasattr(version.status, "value")
                else str(version.status)
            )
            nodes.append(
                ModelLineageNode(
                    id=ver_id_str,
                    node_type="MODEL_VERSION",
                    stage="MODEL_VERSION",
                    label=format_model_version_label(version.semver),
                    created_at=(
                        version.registered_at.isoformat()
                        if hasattr(version.registered_at, "isoformat")
                        else str(version.registered_at)
                    ),
                    parent_id=last_node_id,
                    metadata={
                        "semver": version.semver,
                        "status": ver_status,
                        "framework": version.framework,
                        "decision_threshold": version.decision_threshold,
                        "checksum_sha256": version.checksum_sha256,
                        "artifact_uri": version.artifact_uri,
                    },
                )
            )
            if last_node_id is not None:
                edges.append(ModelLineageEdge(source=last_node_id, target=ver_id_str))

        return ModelLineageGraph(
            root_version_id=root_version_id,
            root_run_id=root_run_id,
            nodes=nodes,
            edges=edges,
        )

    def compare_training_runs(
        self,
        project_id: UUID,
        run_ids: List[UUID],
        owner_filter: Optional[UUID] = None,
    ) -> CompareTrainingRunsResult:
        """Compare 2..8 COMPLETED TrainingRuns in one project using persisted metadata/custom_metrics (P-03, INV-002, INV-003)."""
        deduped_ids: List[UUID] = list(dict.fromkeys(run_ids))
        if len(deduped_ids) < 2 or len(deduped_ids) > 8:
            raise ValueError("Cần từ 2 đến 8 training run hợp lệ để thực hiện so sánh.")

        resolved_runs: List[TrainingRun] = []
        for run_id in deduped_ids:
            run = self.training_run_repo.get_by_id(run_id)
            if run is None or run.project_id != project_id:
                raise LookupError(f"TrainingRun '{run_id}' not found in project '{project_id}'.")
            if owner_filter is not None and run.user_id != owner_filter:
                raise LookupError(f"TrainingRun '{run_id}' not found in project '{project_id}'.")
            resolved_runs.append(run)

        artifact_summaries: Dict[str, ComparableArtifactSummary] = {}
        items: List[ComparableTrainingRunItem] = []
        distinct_artifact_ids: Set[Optional[str]] = set()

        for run in resolved_runs:
            run_status = run.status.value if hasattr(run.status, "value") else str(run.status)
            if run_status != TrainingRunStatus.COMPLETED.value:
                raise ValueError(
                    f"TrainingRun '{run.run_name}' ({run.run_id}) đang ở trạng thái '{run_status}'; chỉ so sánh được các run đã COMPLETED."
                )

            model_obj = self.model_repo.get_by_id(run.model_id) if run.model_id is not None else None
            version_obj = self.model_version_repo.get_by_id(run.version_id) if run.version_id is not None else None

            framework: Optional[str] = version_obj.framework if version_obj is not None else None
            if framework is None and model_obj is not None:
                exec_str = (
                    model_obj.execution_type.value
                    if hasattr(model_obj.execution_type, "value")
                    else str(model_obj.execution_type)
                )
                if exec_str.upper() == ExecutionType.BUILTIN.value:
                    spec = get_builtin_spec(model_obj.model_name)
                    framework = spec.framework if spec is not None else None

            dataset_artifact_id = self.get_run_dataset_artifact_id(run.run_id)
            artifact_id_key = str(dataset_artifact_id) if dataset_artifact_id is not None else None
            distinct_artifact_ids.add(artifact_id_key)

            dataset_name: Optional[str] = None
            if dataset_artifact_id is not None:
                if artifact_id_key not in artifact_summaries:
                    artifact = self.dataset_artifact_repo.get_by_id(dataset_artifact_id)
                    dataset_id_str: Optional[str] = None
                    stage_str: Optional[str] = None
                    row_cnt: Optional[int] = None
                    col_cnt: Optional[int] = None
                    if artifact is not None:
                        dataset_id_str = str(artifact.dataset_id)
                        stage_str = (
                            artifact.pipeline_stage.value
                            if hasattr(artifact.pipeline_stage, "value")
                            else str(artifact.pipeline_stage)
                        )
                        row_cnt = artifact.row_count
                        col_cnt = artifact.column_count
                        if self.dataset_repo is not None:
                            dataset = self.dataset_repo.get_by_id(artifact.dataset_id)
                            if dataset is not None:
                                dataset_name = dataset.display_name or dataset.dataset_name
                    artifact_summaries[artifact_id_key] = ComparableArtifactSummary(
                        artifact_id=artifact_id_key,
                        dataset_id=dataset_id_str,
                        dataset_name=dataset_name,
                        pipeline_stage=stage_str,
                        row_count=row_cnt,
                        column_count=col_cnt,
                    )
                else:
                    dataset_name = artifact_summaries[artifact_id_key].dataset_name

            items.append(
                ComparableTrainingRunItem(
                    run_id=run.run_id,
                    run_name=run.run_name,
                    model_id=run.model_id,
                    model_name=model_obj.model_name if model_obj is not None else None,
                    display_name=model_obj.display_name if model_obj is not None else None,
                    framework=framework,
                    version_semver=version_obj.semver if version_obj is not None else None,
                    dataset_artifact_id=dataset_artifact_id,
                    dataset_name=dataset_name,
                    duration_seconds=run.duration_seconds,
                    created_at=run.created_at,
                    default_threshold=float(run.default_threshold),
                    recommended_threshold=run.recommended_threshold,
                    hyperparameters=run.hyperparameters,
                    preprocessing_config=run.preprocessing_config,
                    selected_features=run.selected_features,
                    custom_metrics=run.custom_metrics,
                )
            )

        non_null_artifacts = {aid for aid in distinct_artifact_ids if aid is not None}
        same_artifact = len(non_null_artifacts) == 1 and None not in distinct_artifact_ids
        return CompareTrainingRunsResult(
            same_dataset_artifact=same_artifact,
            dataset_artifacts_summary=artifact_summaries,
            runs=items,
        )

