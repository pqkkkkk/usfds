"""USFDS Inference Service for Online and Batch Fraud Detection Inference.
Orchestrates online real-time scoring and dispatches batch inference jobs.
Supports both Built-in models and custom Plugin Model Bundles (model_bundle.zip).
"""

from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import math
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
from uuid import UUID, uuid4
import joblib
import pandas as pd

from usfds_core.domain.entities.dataset import DatasetArtifact
from usfds_core.domain.entities.detection import DetectionJob, Pipeline
from usfds_core.domain.entities.enums import (
    DatasetPurpose,
    DatasetStatus,
    DeploymentStatus,
    DetectionJobStatus,
    ModelStatus,
    ModelVersionStatus,
    PipelineStage,
    ProjectStatus,
    TrainingReadiness,
)
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.decision_policy import (
    BlacklistEntrySnapshot,
    DecisionModelEntry,
    DecisionPolicyConfig,
    HybridDecisionMode,
    ModelAggregationMode,
    ModelRole,
)
from usfds_core.domain.schemas.inference_payload import (
    ActiveRuleSnapshot,
    BatchInferencePayload,
    BatchInferenceResult,
    InferenceModelSpec,
)
from usfds_core.domain.schemas.preprocessing_config import SystemColumn
from usfds_core.domain.schemas.system_metadata import resolve_canonical_column
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_dataset_repo import IDatasetRepository
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.base_case_repo import IBlacklistRepository, ICaseRepository
from usfds_core.repositories.base_feature_repo import IFeatureRepository
from usfds_core.repositories.base_model_repo import IModelRepository
from usfds_core.repositories.base_model_version_repo import IModelVersionRepository
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.repositories.base_training_run_repo import ITrainingRunRepository
from usfds_core.repositories.pipeline_repo import IPipelineRepository
from usfds_core.services.inference.dispatchers.base_dispatcher import IBatchInferenceDispatcher
from usfds_core.services.training.models.deep.frame_models import FRAME_MODEL_ARTIFACT_FORMAT
from usfds_core.services.inference.executor import (
    BatchInferenceExecutor,
    apply_dataset_pipeline,
    apply_domain_feature_engineers,
    execute_plugin_bundle_inference,
    load_artifact_manifest_from_storage,
    load_model_by_format,
    prepare_and_validate_input,
    resolve_artifact_format,
    run_feature_transformations,
)
from usfds_core.services.inference.prediction_results import (
    export_prediction_results,
    fetch_prediction_events,
    query_prediction_results,
)
from usfds_core.services.inference.scoring_service import ModelScorer
from usfds_core.services.inference.workspace import InferenceWorkspace
from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator
from usfds_core.services.rule_engine.manager import RuleManager
from usfds_core.services.warehouse.project_warehouse import ProjectWarehouse
from usfds_core.storage.base_storage import IFileStorage

logger = logging.getLogger(__name__)


class InferenceService:
    """Service orchestrating ML & Hybrid inference workflows:
    - Online Inference: Low-latency real-time single-event scoring.
    - Batch Inference: Pre-dispatch job registration -> Payload dispatch -> Post-execution record update.
    - Hybrid Detection Jobs (SUC-15, SUC-16, SUC-19): Combines APPROVED ModelVersion + ACTIVE Rules.
    """

    def __init__(
        self,
        pipeline_repo: Optional[IPipelineRepository] = None,
        file_storage: Optional[IFileStorage] = None,
        detection_job_repo: Optional[IDetectionJobRepository] = None,
        dispatcher: Optional[IBatchInferenceDispatcher] = None,
        project_repo: Optional[IProjectRepository] = None,
        dataset_repo: Optional[IDatasetRepository] = None,
        artifact_repo: Optional[IDatasetArtifactRepository] = None,
        model_repo: Optional[IModelRepository] = None,
        model_version_repo: Optional[IModelVersionRepository] = None,
        training_run_repo: Optional[ITrainingRunRepository] = None,
        rule_manager: Optional[RuleManager] = None,
        case_repo: Optional[ICaseRepository] = None,
        feature_repo: Optional[IFeatureRepository] = None,
        blacklist_repo: Optional[IBlacklistRepository] = None,
        on_graph_sync: Optional[Callable[[DetectionJob], None]] = None,
        on_olap_sync: Optional[Callable[[DetectionJob], None]] = None,
    ):
        self.pipeline_repo = pipeline_repo
        self.file_storage = file_storage
        self.detection_job_repo = detection_job_repo
        self.dispatcher = dispatcher
        self.project_repo = project_repo
        self.dataset_repo = dataset_repo
        self.artifact_repo = artifact_repo
        self.model_repo = model_repo
        self.model_version_repo = model_version_repo
        self.training_run_repo = training_run_repo
        self.rule_manager = rule_manager
        self.case_repo = case_repo
        self.feature_repo = feature_repo
        self.blacklist_repo = blacklist_repo
        self.on_graph_sync = on_graph_sync
        self.on_olap_sync = on_olap_sync
        self.schema_validator = ProjectSchemaValidator()

    def _read_bytes(self, file_path_or_storage: Union[str, Path]) -> bytes:
        """Reads file bytes through IFileStorage."""
        return self.file_storage.read_bytes(str(file_path_or_storage))

    def _validate_deployment(self, deployment_id: UUID) -> Pipeline:
        """Retrieves and validates the deployment and its pipeline lineage."""
        pipeline = self.pipeline_repo.get_by_deployment_id(deployment_id)
        if not pipeline:
            raise ValueError(f"No pipeline found for deployment_id: '{deployment_id}'")

        if pipeline.deployment and hasattr(pipeline.deployment, "status"):
            status = pipeline.deployment.status
            if status != DeploymentStatus.RUNNING:
                raise ValueError(
                    f"Deployment '{deployment_id}' is not RUNNING (current status: '{status}')."
                )

        return pipeline

    def _load_pipeline_artifacts(
        self,
        workspace: InferenceWorkspace,
        pipeline: Pipeline,
    ) -> Tuple[Optional[Any], Optional[Any], Any]:
        """Downloads and deserializes required pipeline artifacts into the workspace."""
        # 1. Feature Engineering transformers (.joblib), optional if input is already FEATURE_ENGINEERED
        fitted_engineers = None
        if (
            pipeline.feature_engineered_dataset_artifact
            and pipeline.feature_engineered_dataset_artifact.output_paths
        ):
            fe_path = pipeline.feature_engineered_dataset_artifact.output_paths.get("fitted_engineers")
            if fe_path:
                fe_bytes = self._read_bytes(fe_path)
                with open(workspace.fitted_engineers_path, "wb") as f:
                    f.write(fe_bytes)
                fitted_engineers = joblib.load(workspace.fitted_engineers_path)

        # 2. Dataset-level preprocessing pipeline (`fitted_pipeline.joblib`), chained FIRST
        dataset_pipeline = None
        if (
            pipeline.preprocessed_dataset_artifact
            and pipeline.preprocessed_dataset_artifact.output_paths
        ):
            prep_path = pipeline.preprocessed_dataset_artifact.output_paths.get("pipeline")
            if prep_path and self.file_storage.exists(prep_path):
                prep_bytes = self._read_bytes(prep_path)
                ds_local = workspace.artifacts_dir / "dataset_fitted_pipeline.joblib"
                ds_local.write_bytes(prep_bytes)
                dataset_pipeline = joblib.load(ds_local)

        # 3. Model weights or Plugin Bundle (.joblib, .json, or .zip) + manifest + companions
        if not pipeline.model_version or not pipeline.model_version.artifact_uri:
            raise FileNotFoundError("Missing artifact_uri in pipeline.model_version")
        model_uri = pipeline.model_version.artifact_uri
        manifest = load_artifact_manifest_from_storage(self.file_storage, model_uri)
        artifact_format = resolve_artifact_format(model_uri, manifest)

        if dataset_pipeline is None:
            comp_ds_name = (manifest or {}).get("companions", {}).get("fitted_pipeline", "fitted_pipeline.joblib")
            comp_ds_uri = str(Path(model_uri).parent / comp_ds_name).replace("\\", "/")
            if self.file_storage.exists(comp_ds_uri):
                try:
                    ds_local = workspace.artifacts_dir / "dataset_fitted_pipeline.joblib"
                    ds_local.write_bytes(self._read_bytes(comp_ds_uri))
                    dataset_pipeline = joblib.load(ds_local)
                except Exception:
                    pass

        model_bytes = self._read_bytes(model_uri)

        if artifact_format == "plugin_bundle_zip":
            return fitted_engineers, dataset_pipeline, model_bytes

        if artifact_format == FRAME_MODEL_ARTIFACT_FORMAT:
            # TODO: ISS-068 frame models score whole batches; online (row-level) scoring is not wired yet.
            raise ValueError("Online inference chưa hỗ trợ mô hình built-in deep (frame_model_joblib); hãy dùng batch inference.")

        local_model_path = (
            workspace.artifacts_dir / Path(model_uri).name
            if artifact_format == "xgboost_json"
            else workspace.model_path
        )
        with open(local_model_path, "wb") as f:
            f.write(model_bytes)
        model = load_model_by_format(local_model_path, artifact_format)

        # 4. Model-owned preprocessor (`preprocessor.joblib`), chained SECOND
        model_preprocessor = None
        companion_uri = str(Path(model_uri).parent / "preprocessor.joblib").replace("\\", "/")
        try:
            if self.file_storage.exists(companion_uri):
                prep_bytes = self._read_bytes(companion_uri)
                with open(workspace.fitted_pipeline_path, "wb") as f:
                    f.write(prep_bytes)
                model_preprocessor = joblib.load(workspace.fitted_pipeline_path)
        except Exception:
            pass

        manifest_non_ml = []
        if manifest and isinstance(manifest.get("non_ml_columns"), list):
            manifest_non_ml = [str(c) for c in manifest["non_ml_columns"] if c]

        return fitted_engineers, {
            "dataset_pipeline": dataset_pipeline,
            "model_preprocessor": model_preprocessor,
            "non_ml_columns": manifest_non_ml,
        }, model

    def online_inference(
        self,
        deployment_id: UUID,
        event: dict,
    ) -> dict:
        """Executes low-latency real-time fraud scoring on a single transaction event."""
        start_time = time.time()
        pipeline = self._validate_deployment(deployment_id)

        workspace = InferenceWorkspace(deployment_id=deployment_id)
        workspace.initialize()

        try:
            # 1. Download & load pipeline artifacts
            fitted_engineers, preprocessing_pipeline, model_or_bundle = self._load_pipeline_artifacts(
                workspace, pipeline
            )

            # 2. Extract column mapping
            column_mapping = {}
            if (
                pipeline.mapped_dataset_artifact
                and pipeline.mapped_dataset_artifact.validation_report
            ):
                column_mapping = pipeline.mapped_dataset_artifact.validation_report.get(
                    "column_mapping", {}
                )

            # 3. Dual-Schema validate and prepare input
            event_df = pd.DataFrame([event])
            prepared_df = prepare_and_validate_input(event_df, column_mapping)

            threshold = 0.5
            if pipeline.model_version and hasattr(pipeline.model_version, "decision_threshold"):
                threshold = getattr(pipeline.model_version, "decision_threshold", 0.5) or 0.5

            # 4. Score using Plugin Bundle or Built-in Model
            if isinstance(model_or_bundle, bytes):
                fe_df = apply_domain_feature_engineers(prepared_df, fitted_engineers)
                ds_pipe = (
                    preprocessing_pipeline.get("dataset_pipeline")
                    if isinstance(preprocessing_pipeline, dict)
                    else preprocessing_pipeline
                )
                if ds_pipe is not None:
                    fe_df = apply_dataset_pipeline(fe_df, ds_pipe)
                preds, fraud_probs = execute_plugin_bundle_inference(
                    feature_engineered_df=fe_df,
                    bundle_bytes=model_or_bundle,
                    workspace=workspace,
                    threshold=threshold,
                )
            else:
                if isinstance(preprocessing_pipeline, dict):
                    ds_pipe = preprocessing_pipeline.get("dataset_pipeline")
                    model_prep = preprocessing_pipeline.get("model_preprocessor")
                    manifest_non_ml = preprocessing_pipeline.get("non_ml_columns") or []
                else:
                    ds_pipe = None
                    model_prep = preprocessing_pipeline
                    manifest_non_ml = []
                for src_art in (
                    pipeline.preprocessed_dataset_artifact,
                    pipeline.feature_engineered_dataset_artifact,
                    pipeline.mapped_dataset_artifact,
                ):
                    vr = getattr(src_art, "validation_report", None)
                    if isinstance(vr, dict):
                        extra_vr = vr.get("non_ml_columns") or vr.get("dropped_identifier_columns") or []
                        for c in extra_vr:
                            if c and c not in manifest_non_ml:
                                manifest_non_ml.append(str(c))
                X = run_feature_transformations(
                    prepared_df,
                    fitted_engineers,
                    model_prep,
                    model_or_bundle,
                    dataset_pipeline=ds_pipe,
                    extra_non_ml_columns=manifest_non_ml,
                )
                preds, fraud_probs = ModelScorer.predict_with_probabilities(
                    model_or_bundle, X, threshold=threshold
                )

            pred = int(preds[0])
            fraud_prob = float(fraud_probs[0])
            latency_ms = round((time.time() - start_time) * 1000, 2)

            return {
                "prediction": pred,
                "probability": round(fraud_prob, 6),
                "is_fraud": bool(pred == 1),
                "risk_score": round(fraud_prob * 100, 2),
                "deployment_id": str(deployment_id),
                "model_version_id": str(pipeline.model_version.version_id) if pipeline.model_version else None,
                "latency_ms": latency_ms,
            }
        finally:
            workspace.cleanup()

    def batch_inference(
        self,
        project_id: UUID,
        deployment_id: UUID,
        input_path: str,
        job_name: Optional[str] = None,
        user_name: Optional[str] = None,
        decision_threshold: Optional[float] = None,
        user_id: Optional[UUID] = None,
    ) -> DetectionJob:
        """Pre-dispatch phase for batch inference."""
        pipeline = self._validate_deployment(deployment_id)

        # 1. Extract pipeline artifact paths
        fe_path = None
        if (
            pipeline.feature_engineered_dataset_artifact
            and pipeline.feature_engineered_dataset_artifact.output_paths
        ):
            fe_path = pipeline.feature_engineered_dataset_artifact.output_paths.get("fitted_engineers")

        prep_path = None
        if (
            pipeline.preprocessed_dataset_artifact
            and pipeline.preprocessed_dataset_artifact.output_paths
        ):
            prep_path = pipeline.preprocessed_dataset_artifact.output_paths.get("pipeline")

        model_uri = pipeline.model_version.artifact_uri if pipeline.model_version else None
        if not model_uri:
            raise FileNotFoundError("Missing model_version.artifact_uri in the pipeline lineage.")

        # 2. Extract column mapping
        column_mapping = {}
        if (
            pipeline.mapped_dataset_artifact
            and pipeline.mapped_dataset_artifact.validation_report
        ):
            column_mapping = pipeline.mapped_dataset_artifact.validation_report.get(
                "column_mapping", {}
            )

        # 3. Create and persist DetectionJob (PENDING)
        job_id = uuid4()
        output_storage_path = (
            f"datasets/{project_id}/inferences/{deployment_id}/{job_id}/predictions.parquet"
        )

        job = DetectionJob(
            job_id=job_id,
            project_id=project_id,
            user_id=user_id or uuid4(),
            deployment_id=deployment_id,
            input_path=input_path,
            job_name=job_name or f"Batch-Detection-{deployment_id}",
            output_path=output_storage_path,
            status=DetectionJobStatus.PENDING,
            created_by=user_name or "system",
        )

        if self.detection_job_repo:
            self.detection_job_repo.save(job)

        # 4. Resolve decision threshold from ModelVersion or ad-hoc parameter
        effective_threshold = decision_threshold
        if effective_threshold is None:
            if pipeline.model_version and hasattr(pipeline.model_version, "decision_threshold"):
                effective_threshold = getattr(pipeline.model_version, "decision_threshold", 0.5) or 0.5
            else:
                effective_threshold = 0.5

        non_ml_columns: list[str] = []
        if (
            pipeline.preprocessed_dataset_artifact
            and isinstance(pipeline.preprocessed_dataset_artifact.validation_report, dict)
        ):
            vr = pipeline.preprocessed_dataset_artifact.validation_report
            raw_non_ml = vr.get("non_ml_columns") or vr.get("dropped_identifier_columns") or []
            non_ml_columns = [str(c) for c in raw_non_ml if c]

        # 5. Assemble BatchInferencePayload
        payload = BatchInferencePayload(
            job_id=job.job_id,
            project_id=project_id,
            deployment_id=deployment_id,
            input_path=input_path,
            output_storage_path=output_storage_path,
            fe_artifact_path=fe_path,
            dataset_prep_artifact_path=prep_path,
            prep_artifact_path=prep_path,
            model_artifact_uri=model_uri,
            non_ml_columns=non_ml_columns,
            decision_threshold=effective_threshold,
            column_mapping=column_mapping,
            job_name=job.job_name,
            job_created_at=job.created_at.isoformat() if job.created_at else None,
            label_value_mapping=(job.summary_metrics or {}).get("label_value_mapping"),
            warehouse_fact_path=ProjectWarehouse.fact_key(job),
        )

        # 6. Update status to RUNNING
        job.status = DetectionJobStatus.RUNNING
        job.started_at = datetime.now(timezone.utc)
        if self.detection_job_repo:
            self.detection_job_repo.save(job)

        # 7. Dispatch payload to background compute engine or executor
        if self.dispatcher:
            logger.info(f"Dispatching batch detection job {job.job_id} via {type(self.dispatcher).__name__}...")
            self.dispatcher.dispatch_batch(payload)
        else:
            logger.info(f"No dispatcher configured; executing batch detection job {job.job_id} synchronously...")
            executor = BatchInferenceExecutor(
                file_storage=self.file_storage,
                notifier=self.handle_job_completion,
            )
            executor.run(payload)

        return job

    def handle_job_completion(
        self,
        result: BatchInferenceResult,
        *,
        allow_inline_warehouse_write: bool = True,
    ) -> DetectionJob:
        """Post-execution handler for batch detection job results."""
        job: Optional[DetectionJob] = None
        if self.detection_job_repo:
            job = self.detection_job_repo.get_by_id(result.job_id)

        if not job:
            logger.warning(f"DetectionJob {result.job_id} not found in repository.")
            job = DetectionJob(
                job_id=result.job_id,
                project_id=uuid4(),
                deployment_id=uuid4(),
                input_path="",
            )

        job.completed_at = datetime.now(timezone.utc)
        job.execution_time_seconds = result.duration_seconds

        if result.is_success:
            job.status = DetectionJobStatus.COMPLETED
            job.output_path = result.output_path
            job.total_records = result.total_records
            job.fraud_records = result.fraud_records
            job.fraud_rate = result.fraud_rate
            if result.summary_metrics is not None:
                existing_meta = job.summary_metrics or {}
                job.summary_metrics = {**existing_meta, **result.summary_metrics}
            logger.info(
                f"DetectionJob {job.job_id} succeeded: "
                f"total={result.total_records}, fraud={result.fraud_records}, rate={result.fraud_rate}"
            )
        else:
            job.status = DetectionJobStatus.FAILED
            job.error_message = result.error_message
            logger.error(f"DetectionJob {job.job_id} failed: {result.error_message}")

        if self.detection_job_repo:
            self.detection_job_repo.save(job)

        if (
            result.is_success
            and self.file_storage is not None
            and allow_inline_warehouse_write
            and not getattr(result, "warehouse_facts_written", False)
        ):
            # Warehouse failure must never fail the job: Insight bootstraps missing facts on first read.
            try:
                ProjectWarehouse(self.file_storage).write_job_facts(job)
            except Exception as warehouse_error:
                logger.warning(f"Warehouse facts not written for job {job.job_id}: {warehouse_error}")

        if result.is_success and self.on_graph_sync is not None:
            # Graph sync trigger must never fail the DetectionJob (ISS-066 / INV-008).
            try:
                self.on_graph_sync(job)
            except Exception as graph_sync_error:
                logger.warning(f"Graph sync trigger failed for job {job.job_id}: {graph_sync_error}")

        if result.is_success and self.on_olap_sync is not None:
            # External OLAP sync must never fail a completed DetectionJob (INV-008 / ISS-067).
            try:
                self.on_olap_sync(job)
            except Exception as olap_sync_error:
                logger.warning(f"OLAP sync trigger failed for job {job.job_id}: {olap_sync_error}")

        return job

    def _trace_model_version_lineage(
        self,
        model_version_id: UUID,
        project_id: Optional[UUID] = None,
    ) -> Tuple[Optional[str], Optional[str], Dict[str, str], Dict[str, Any]]:
        """Traces back from ModelVersion -> TrainingRun -> RunDataset -> DatasetArtifact lineage
        to resolve (fe_artifact_path, prep_artifact_path, column_mapping, model_metadata).
        """
        if not self.model_version_repo:
            raise ValueError("ModelVersionRepository is not configured on InferenceService.")

        version = self.model_version_repo.get_by_id(model_version_id)
        if not version:
            raise ValueError(f"ModelVersion with ID '{model_version_id}' not found.")

        status_str = (
            version.status.value
            if hasattr(version.status, "value")
            else str(version.status)
        )
        if status_str == ModelVersionStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"ModelVersion '{version.semver}' ({model_version_id}) đang ở trạng thái ARCHIVED."
            )
        if status_str != ModelVersionStatus.APPROVED.value:
            raise ValueError(
                f"ModelVersion '{version.semver}' ({model_version_id}) is not APPROVED (current status: {status_str})."
            )

        if project_id and version.project_id and str(version.project_id) != str(project_id):
            raise ValueError(
                "Selected ModelVersion does not belong to the specified project (BR-PM-06)."
            )

        model_name = "Model"
        display_name = "Model"
        if self.model_repo:
            model = self.model_repo.get_by_id(version.model_id)
            if model:
                m_status = model.status.value if hasattr(model.status, "value") else str(model.status)
                if m_status == ModelStatus.ARCHIVED.value:
                    raise ResourceConflictError(
                        f"Model '{model.model_name}' đang ở trạng thái ARCHIVED."
                    )
                model_name = model.model_name
                display_name = model.display_name or model.model_name

        fe_path: Optional[str] = None
        model_prep_path: Optional[str] = None
        dataset_prep_path: Optional[str] = None
        column_mapping: Dict[str, str] = {}
        non_ml_columns: List[str] = []
        label_value_mapping: Optional[Dict[str, int]] = None

        # 1. Check companion files bundled directly inside the model version's run folder first
        if version.artifact_uri and self.file_storage:
            run_dir_str = str(Path(version.artifact_uri).parent).replace("\\", "/")
            cand_fe_uri = f"{run_dir_str}/fitted_feature_engineers.joblib"
            if self.file_storage.exists(cand_fe_uri):
                fe_path = cand_fe_uri

            cand_ds_prep_uri = f"{run_dir_str}/fitted_pipeline.joblib"
            if self.file_storage.exists(cand_ds_prep_uri):
                dataset_prep_path = cand_ds_prep_uri

            cand_prep_uri = f"{run_dir_str}/preprocessor.joblib"
            if self.file_storage.exists(cand_prep_uri):
                model_prep_path = cand_prep_uri

            cand_manifest_uri = f"{run_dir_str}/artifact_manifest.json"
            if self.file_storage.exists(cand_manifest_uri):
                try:
                    m_raw = json.loads(self.file_storage.read_bytes(cand_manifest_uri).decode("utf-8"))
                    if isinstance(m_raw, dict) and isinstance(m_raw.get("non_ml_columns"), list):
                        non_ml_columns = [str(c) for c in m_raw["non_ml_columns"] if c]
                except Exception:
                    pass

            cand_cm_uri = f"{run_dir_str}/column_mapping.json"
            if self.file_storage.exists(cand_cm_uri):
                try:
                    cm_raw = json.loads(self.file_storage.read_bytes(cand_cm_uri).decode("utf-8"))
                    if isinstance(cm_raw, dict):
                        column_mapping = {str(k): str(v) for k, v in cm_raw.items() if v}
                except Exception:
                    pass

        # 2. Trace back via TrainingRun -> RunDataset -> DatasetArtifact lineage
        if version.run_id and self.training_run_repo and self.artifact_repo:
            linked = self.training_run_repo.get_linked_datasets(version.run_id)
            if linked:
                curr_artifact: Optional[DatasetArtifact] = self.artifact_repo.get_by_id(
                    linked[0].dataset_artifact_id
                )
                visited = set()
                while curr_artifact is not None and curr_artifact.artifact_id not in visited:
                    visited.add(curr_artifact.artifact_id)
                    stage_str = (
                        curr_artifact.pipeline_stage.value
                        if hasattr(curr_artifact.pipeline_stage, "value")
                        else str(curr_artifact.pipeline_stage)
                    )
                    out_paths = curr_artifact.output_paths or {}
                    val_rep = curr_artifact.validation_report or {}

                    if stage_str == PipelineStage.PRE_PROCESSED.value and not dataset_prep_path:
                        cand_prep = out_paths.get("pipeline")
                        if cand_prep and (not self.file_storage or self.file_storage.exists(cand_prep)):
                            dataset_prep_path = cand_prep
                    elif stage_str == PipelineStage.FEATURE_ENGINEERED.value and not fe_path:
                        cand_fe = out_paths.get("fitted_engineers") or (
                            f"{curr_artifact.storage_path}/fitted_feature_engineers.joblib"
                            if curr_artifact.storage_path
                            else None
                        )
                        if cand_fe and (not self.file_storage or self.file_storage.exists(cand_fe)):
                            fe_path = cand_fe

                    if not column_mapping and isinstance(val_rep, dict):
                        cm = val_rep.get("column_mapping") or val_rep.get("mapping_config")
                        if isinstance(cm, dict) and cm:
                            column_mapping = {str(k): str(v) for k, v in cm.items() if v}

                    if not non_ml_columns and isinstance(val_rep, dict):
                        raw_non_ml = val_rep.get("non_ml_columns") or val_rep.get("dropped_identifier_columns")
                        if isinstance(raw_non_ml, list) and raw_non_ml:
                            non_ml_columns = [str(c) for c in raw_non_ml if c]

                    if label_value_mapping is None and isinstance(val_rep, dict):
                        lvm = val_rep.get("label_value_mapping")
                        if isinstance(lvm, dict) and lvm:
                            label_value_mapping = {str(k): int(v) for k, v in lvm.items()}

                    if curr_artifact.parent_artifact_id:
                        curr_artifact = self.artifact_repo.get_by_id(curr_artifact.parent_artifact_id)
                    else:
                        break

        prep_path = model_prep_path or dataset_prep_path
        meta: Dict[str, Any] = {
            "model_id": str(version.model_id),
            "model_version_id": str(version.version_id),
            "model_name": model_name,
            "model_display_name": display_name,
            "semver": version.semver,
            "artifact_uri": version.artifact_uri,
            "default_threshold": version.decision_threshold,
            "dataset_prep_artifact_path": dataset_prep_path,
            "model_prep_artifact_path": model_prep_path,
            "non_ml_columns": non_ml_columns,
        }
        if label_value_mapping:
            meta["label_value_mapping"] = label_value_mapping
        return fe_path, prep_path, column_mapping, meta

    def _resolve_input_source(
        self,
        project_id: UUID,
        job_id: UUID,
        target_artifact_id: Optional[UUID] = None,
        input_file_path: Optional[str] = None,
        user_id: Optional[UUID] = None,
        user_name: Optional[str] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        """Validates and resolves the input data source for a DetectionJob (SUC-15):
        - Option 1: target_artifact_id (MUST be at PipelineStage.RAW).
        - Option 2: input_file_path (local/storage file path validated against project.raw_schema).
        Returns (resolved_storage_or_file_path, source_meta).
        """
        if not target_artifact_id and (not input_file_path or not input_file_path.strip()):
            raise ValueError(
                "Either 'target_artifact_id' (RAW stage) or 'input_file_path' must be provided to start a detection job."
            )

        if target_artifact_id and input_file_path and input_file_path.strip():
            raise ValueError(
                "Provide either 'target_artifact_id' or 'input_file_path', not both."
            )

        project = self.project_repo.get_by_id(project_id) if self.project_repo else None
        if project:
            proj_status = (
                project.status.value
                if hasattr(project.status, "value")
                else str(project.status)
            )
            if proj_status == ProjectStatus.ARCHIVED.value:
                raise ResourceConflictError("Cannot start a detection job in an ARCHIVED project.")

        # Option 1: Existing DatasetArtifact (must be RAW)
        if target_artifact_id:
            if not self.artifact_repo:
                raise ValueError("DatasetArtifactRepository is not configured.")
            artifact = self.artifact_repo.get_by_id(target_artifact_id)
            if not artifact:
                raise ValueError(f"DatasetArtifact '{target_artifact_id}' not found.")

            dataset_name = "Dataset"
            if self.dataset_repo:
                ds = self.dataset_repo.get_by_id(artifact.dataset_id)
                if ds:
                    if str(ds.project_id) != str(project_id):
                        raise ValueError(
                            "Target DatasetArtifact does not belong to the specified project (BR-PM-06)."
                        )
                    ds_status = ds.status.value if hasattr(ds.status, "value") else str(ds.status)
                    if ds_status == DatasetStatus.ARCHIVED.value:
                        raise ResourceConflictError(
                            f"Dataset '{ds.dataset_name}' đang ở trạng thái ARCHIVED, không thể chạy phát hiện."
                        )
                    dataset_name = ds.display_name or ds.dataset_name

            stage_str = (
                artifact.pipeline_stage.value
                if hasattr(artifact.pipeline_stage, "value")
                else str(artifact.pipeline_stage)
            )
            if stage_str != PipelineStage.RAW.value:
                raise ValueError(
                    f"Target DatasetArtifact must be at stage 'RAW', but received '{stage_str}'."
                )

            out_paths = artifact.output_paths or {}
            resolved_path = out_paths.get("raw") or artifact.storage_path
            if not resolved_path:
                raise ValueError("Selected RAW DatasetArtifact does not have a valid storage path.")

            return resolved_path, {
                "input_source_type": "ARTIFACT",
                "target_artifact_id": str(artifact.artifact_id),
                "dataset_id": str(artifact.dataset_id),
                "dataset_name": dataset_name,
                "input_label": f"{dataset_name} (RAW)",
            }

        # Option 2: Direct file path (`input_file_path`)
        assert input_file_path is not None
        clean_path_str = input_file_path.strip()
        allowed_exts = {".csv", ".parquet", ".pq", ".json"}
        ext = Path(clean_path_str).suffix.lower()
        if ext not in allowed_exts:
            raise ValueError(
                f"Unsupported file format '{ext}'. Supported formats: .csv, .parquet, .pq, .json."
            )

        if not (self.file_storage and self.file_storage.exists(clean_path_str)):
            raise FileNotFoundError(f"Input file not found at '{clean_path_str}'.")

        if self.dataset_repo is not None and self.artifact_repo is not None and self.project_repo is not None:
            from usfds_core.services.data_management.ingestion import DatasetIngestionService

            filename = Path(clean_path_str).name or f"batch_input{ext}"
            stem = Path(clean_path_str).stem[:80] or "batch_input"
            auto_dataset_name = f"{stem}_inf_{str(job_id)[:8]}"
            ingestion_svc = DatasetIngestionService(
                file_storage=self.file_storage,
                artifact_repo=self.artifact_repo,
                dataset_repo=self.dataset_repo,
                project_repo=self.project_repo,
                schema_validator=self.schema_validator,
            )
            dataset, artifact = ingestion_svc.import_dataset(
                file_path=clean_path_str,
                dataset_name=auto_dataset_name,
                display_name=filename,
                description=f"Auto-registered inference dataset from detection job {job_id}",
                project_id=project_id,
                user_id=user_id,
                user_name=user_name or "system",
                dataset_purpose=DatasetPurpose.INFERENCE,
                training_readiness=TrainingReadiness.PENDING_LABELS,
                source_metadata={
                    "origin": "detection_upload",
                    "detection_job_id": str(job_id),
                    "original_file_path": clean_path_str,
                    "input_file_name": filename,
                },
                allow_lock_schema=False,
            )
            stored_input_path = (artifact.output_paths or {}).get("raw") or artifact.storage_path
            return stored_input_path, {
                "input_source_type": "FILE",
                "input_file_name": filename,
                "original_file_path": clean_path_str,
                "target_artifact_id": str(artifact.artifact_id),
                "dataset_id": str(dataset.dataset_id),
                "dataset_name": dataset.display_name or dataset.dataset_name,
                "auto_registered_dataset": True,
                "input_label": filename,
            }

        from usfds_core.services.data_management.duckdb_io import (
            create_bounded_duckdb_connection,
            register_file_view,
        )
        from usfds_core.storage.staging import cleanup_staged_upload

        with self.file_storage.open_local_path(clean_path_str) as local_path:
            if local_path.stat().st_size == 0:
                raise ValueError(f"Input file '{clean_path_str}' is empty (0 bytes).")

            conn = create_bounded_duckdb_connection()
            try:
                try:
                    cols, _ = register_file_view(
                        conn,
                        local_path,
                        view_name="src",
                        source_hint=clean_path_str,
                    )
                    row_count = int(conn.execute("SELECT COUNT(*) FROM src").fetchone()[0])
                except Exception as err:
                    raise ValueError(f"Failed to parse input file '{clean_path_str}': {err}") from err

                if row_count == 0 or not cols:
                    raise ValueError(f"Input file '{clean_path_str}' contains no records or columns.")

                # Validate against project.raw_schema if locked (allow missing label/target column)
                if project and project.is_schema_locked and project.raw_schema:
                    val_res = self.schema_validator.validate_duckdb_view(
                        conn, "src", project.raw_schema, allow_missing_target=True
                    )
                    if not val_res.is_valid:
                        raise ValueError(" ".join(val_res.errors))
            finally:
                conn.close()

        # Persist input snapshot into storage via streaming copy (zero Python buffer load)
        filename = Path(clean_path_str).name or f"batch_input{ext}"
        stored_input_path = f"datasets/{project_id}/inferences/inputs/{job_id}/{filename}"
        self.file_storage.save_file(clean_path_str, stored_input_path)
        cleanup_staged_upload(self.file_storage, clean_path_str)

        return stored_input_path, {
            "input_source_type": "FILE",
            "input_file_name": filename,
            "original_file_path": clean_path_str,
            "input_label": filename,
        }

    def _cleanup_auto_registered_dataset(self, dataset_id: UUID, storage_path: str) -> None:
        if self.dataset_repo is not None:
            try:
                self.dataset_repo.delete(dataset_id)
            except Exception:
                pass
        if self.file_storage is not None:
            try:
                if storage_path:
                    self.file_storage.delete(storage_path)
                self.file_storage.delete(f"datasets/{dataset_id}")
            except Exception:
                pass

    def get_project_decision_policy(self, project_id: UUID) -> Dict[str, Any]:
        """Return the Project's persisted default DecisionPolicyConfig or standard system default (`P-01`)."""
        if self.project_repo is None:
            return DecisionPolicyConfig().model_dump(mode="json")
        project = self.project_repo.get_by_id(project_id)
        if project is None:
            raise ValueError(f"Project '{project_id}' not found.")
        raw = getattr(project, "default_decision_policy", None)
        if not raw:
            return DecisionPolicyConfig().model_dump(mode="json")
        return DecisionPolicyConfig.model_validate(raw).model_dump(mode="json")

    def update_project_decision_policy(
        self,
        project_id: UUID,
        policy_raw: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Validate and persist Project default DecisionPolicyConfig (`INV-002`, `INV-011`, `P-01`)."""
        if self.project_repo is None:
            raise ValueError("ProjectRepository is not configured on InferenceService.")
        project = self.project_repo.get_by_id(project_id)
        if project is None:
            raise ValueError(f"Project '{project_id}' not found.")
        p_status = project.status.value if hasattr(project.status, "value") else str(project.status)
        if p_status == ProjectStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể cập nhật chính sách phán quyết."
            )

        validated = DecisionPolicyConfig.model_validate(policy_raw)
        enriched_models: List[DecisionModelEntry] = []
        for entry in validated.models:
            _, _, _, m_meta = self._trace_model_version_lineage(
                model_version_id=entry.model_version_id,
                project_id=project_id,
            )
            eff_threshold = (
                entry.threshold
                if entry.threshold is not None
                else float(m_meta.get("default_threshold") or 0.5)
            )
            enriched_models.append(
                entry.model_copy(
                    update={
                        "model_name": entry.model_name or m_meta.get("model_name"),
                        "threshold": eff_threshold,
                    }
                )
            )
        final_policy = validated.model_copy(update={"models": enriched_models}).model_dump(mode="json")
        project.default_decision_policy = final_policy
        project.updated_at = datetime.now(timezone.utc)
        self.project_repo.save(project)
        return final_policy

    def start_detection_job(
        self,
        project_id: UUID,
        target_artifact_id: Optional[UUID] = None,
        input_file_path: Optional[str] = None,
        model_version_id: Optional[UUID] = None,
        use_rules: bool = True,
        score_threshold: Optional[float] = None,
        job_name: Optional[str] = None,
        user_name: Optional[str] = None,
        user_id: Optional[UUID] = None,
        decision_policy: Optional[Dict[str, Any]] = None,
        save_as_project_default: bool = False,
        idempotency_key: Optional[str] = None,
    ) -> DetectionJob:
        """Starts a hybrid batch detection job (SUC-15 / ISS-079) combining M>=0 APPROVED ModelVersions,
        ACTIVE Rules (`risk_weight` + ALLOW), EntityBlacklist pre-screening, and pluggable Layer 1/3 policy.
        """
        normalized_key: Optional[str] = None
        if idempotency_key is not None:
            stripped = str(idempotency_key).strip()
            if stripped:
                if len(stripped) > 128:
                    raise ValueError("idempotency_key must not exceed 128 characters.")
                normalized_key = stripped

        if normalized_key and self.detection_job_repo is not None:
            existing_job = self.detection_job_repo.get_by_idempotency_key(project_id, normalized_key)
            if existing_job is not None:
                if existing_job.user_id != user_id:
                    raise ResourceConflictError(
                        f"Idempotency-Key '{normalized_key}' đã được sử dụng bởi một tác vụ khác."
                    )
                return existing_job

        job_id = uuid4()

        # 1. Resolve and validate input source (RAW artifact or direct file path)
        resolved_input_path, input_meta = self._resolve_input_source(
            project_id=project_id,
            job_id=job_id,
            target_artifact_id=target_artifact_id,
            input_file_path=input_file_path,
            user_id=user_id,
            user_name=user_name,
        )

        auto_dataset_id: Optional[UUID] = None
        if input_meta.get("auto_registered_dataset") and input_meta.get("dataset_id"):
            auto_dataset_id = UUID(str(input_meta["dataset_id"]))

        effective_target_artifact_id = target_artifact_id
        if effective_target_artifact_id is None and input_meta.get("target_artifact_id"):
            effective_target_artifact_id = UUID(str(input_meta["target_artifact_id"]))

        try:
            # 2. Resolve DecisionPolicyConfig & 0..N ModelVersion lineages (`INV-002`, `P-01`)
            fe_path: Optional[str] = None
            prep_path: Optional[str] = None
            column_mapping: Dict[str, str] = {}
            label_value_mapping: Optional[Dict[str, int]] = None
            model_uri: Optional[str] = None
            model_meta: Dict[str, Any] = {}
            model_specs: List[InferenceModelSpec] = []
            resolved_policy_obj: Optional[DecisionPolicyConfig] = None

            project_obj = self.project_repo.get_by_id(project_id) if self.project_repo else None
            if decision_policy is not None:
                resolved_policy_obj = DecisionPolicyConfig.model_validate(decision_policy)
            elif model_version_id is None and project_obj is not None and getattr(project_obj, "default_decision_policy", None):
                resolved_policy_obj = DecisionPolicyConfig.model_validate(project_obj.default_decision_policy)

            effective_threshold = score_threshold if score_threshold is not None else 0.5
            effective_use_rules = bool(resolved_policy_obj.use_rules) if resolved_policy_obj is not None else bool(use_rules)
            primary_model_version_id: Optional[UUID] = model_version_id

            if resolved_policy_obj is not None:
                enriched_entries: List[DecisionModelEntry] = []
                for idx, entry in enumerate(resolved_policy_obj.models):
                    m_fe, m_prep, m_cm, m_meta = self._trace_model_version_lineage(
                        model_version_id=entry.model_version_id,
                        project_id=project_id,
                    )
                    m_uri = m_meta.get("artifact_uri")
                    if not m_uri:
                        raise ValueError(f"ModelVersion '{entry.model_version_id}' has no artifact_uri.")
                    eff_m_thresh = (
                        entry.threshold
                        if entry.threshold is not None
                        else float(m_meta.get("default_threshold") or 0.5)
                    )
                    role_str = entry.role.value if hasattr(entry.role, "value") else str(entry.role)
                    enriched_entries.append(
                        entry.model_copy(
                            update={
                                "model_name": entry.model_name or m_meta.get("model_name"),
                                "threshold": eff_m_thresh,
                            }
                        )
                    )
                    model_specs.append(
                        InferenceModelSpec(
                            model_version_id=entry.model_version_id,
                            model_name=entry.model_name or m_meta.get("model_name"),
                            alias=entry.alias,
                            model_artifact_uri=m_uri,
                            fe_artifact_path=m_fe,
                            dataset_prep_artifact_path=m_meta.get("dataset_prep_artifact_path"),
                            prep_artifact_path=m_prep,
                            model_prep_artifact_path=m_meta.get("model_prep_artifact_path"),
                            non_ml_columns=[str(c) for c in (m_meta.get("non_ml_columns") or []) if c],
                            column_mapping=m_cm,
                            decision_threshold=eff_m_thresh,
                            weight=float(entry.weight),
                            role=role_str,
                        )
                    )
                    if idx == 0 or role_str == ModelRole.CHAMPION.value:
                        if primary_model_version_id is None or role_str == ModelRole.CHAMPION.value or idx == 0:
                            primary_model_version_id = entry.model_version_id
                            fe_path = m_fe
                            prep_path = m_prep
                            column_mapping = m_cm
                            model_uri = m_uri
                            model_meta = m_meta
                            if score_threshold is None:
                                effective_threshold = eff_m_thresh
                if score_threshold is None:
                    if resolved_policy_obj.ml_decision_threshold is not None:
                        effective_threshold = float(resolved_policy_obj.ml_decision_threshold)
                    elif resolved_policy_obj.model_aggregation in (
                        ModelAggregationMode.THRESHOLD_CALIBRATED,
                        ModelAggregationMode.MAX_RISK,
                    ):
                        effective_threshold = 0.5
                resolved_policy_obj = resolved_policy_obj.model_copy(update={"models": enriched_entries})
            else:
                if model_version_id is not None:
                    fe_path, prep_path, column_mapping, model_meta = self._trace_model_version_lineage(
                        model_version_id=model_version_id,
                        project_id=project_id,
                    )
                    model_uri = model_meta.get("artifact_uri")
                    if score_threshold is None:
                        effective_threshold = float(model_meta.get("default_threshold") or 0.5)
                    if model_uri:
                        model_specs.append(
                            InferenceModelSpec(
                                model_version_id=model_version_id,
                                model_name=model_meta.get("model_name"),
                                model_artifact_uri=model_uri,
                                fe_artifact_path=fe_path,
                                dataset_prep_artifact_path=model_meta.get("dataset_prep_artifact_path"),
                                prep_artifact_path=prep_path,
                                model_prep_artifact_path=model_meta.get("model_prep_artifact_path"),
                                non_ml_columns=[str(c) for c in (model_meta.get("non_ml_columns") or []) if c],
                                column_mapping=column_mapping,
                                decision_threshold=float(effective_threshold),
                                weight=1.0,
                                role=ModelRole.ACTIVE.value,
                            )
                        )
                resolved_policy_obj = DecisionPolicyConfig(
                    models=(
                        [
                            DecisionModelEntry(
                                model_version_id=model_version_id,
                                model_name=model_meta.get("model_name"),
                                weight=1.0,
                                threshold=float(effective_threshold),
                                role=ModelRole.ACTIVE,
                            )
                        ]
                        if model_version_id is not None
                        else []
                    ),
                    model_aggregation=ModelAggregationMode.WEIGHTED_AVERAGE,
                    hybrid_mode=HybridDecisionMode.PRIORITY_WATERFALL,
                    use_rules=effective_use_rules,
                    use_blacklist=bool(self.blacklist_repo is not None),
                    ml_decision_threshold=float(effective_threshold) if model_version_id is not None else None,
                )

            if not (0.0 < effective_threshold < 1.0):
                raise ValueError("score_threshold must be strictly between 0.0 and 1.0.")

            # 3. Resolve ACTIVE project rules + Blacklist snapshot (`INV-008`)
            active_snapshots: List[ActiveRuleSnapshot] = []
            if effective_use_rules and self.rule_manager:
                active_pairs = self.rule_manager.get_active_rules_with_versions(project_id)
                for rule, ver in active_pairs:
                    act_str = ver.action.value if hasattr(ver.action, "value") else str(ver.action)
                    active_snapshots.append(
                        ActiveRuleSnapshot(
                            rule_id=str(rule.rule_id),
                            rule_version_id=str(ver.rule_version_id),
                            version_number=ver.version_number,
                            rule_code=rule.rule_code,
                            rule_name=rule.name,
                            action=act_str,
                            risk_weight=float(getattr(ver, "risk_weight", 25.0) or 0.0),
                            condition=ver.condition or {},
                        )
                    )

            blacklist_snapshots: List[BlacklistEntrySnapshot] = []
            if resolved_policy_obj.use_blacklist and self.blacklist_repo is not None:
                for b_entry in self.blacklist_repo.list_by_project(project_id):
                    if str(getattr(b_entry, "status", "ACTIVE")).upper() == "ACTIVE":
                        etype = b_entry.entity_type.value if hasattr(b_entry.entity_type, "value") else str(b_entry.entity_type)
                        blacklist_snapshots.append(
                            BlacklistEntrySnapshot(
                                entity_type=etype,
                                entity_value=b_entry.entity_value,
                                reason=b_entry.reason or "",
                            )
                        )

            if len(model_specs) == 0 and len(active_snapshots) == 0 and len(blacklist_snapshots) == 0:
                raise ValueError(
                    "Cannot start a Rule-Only detection job when the project has no ACTIVE business rules or blacklist entries."
                )

            policy_dump = resolved_policy_obj.model_dump(mode="json")
            fingerprint_payload = {
                "target_artifact_id": str(effective_target_artifact_id) if effective_target_artifact_id else None,
                "input_path": None if effective_target_artifact_id else resolved_input_path,
                "model_version_id": str(primary_model_version_id) if primary_model_version_id else None,
                "use_rules": effective_use_rules,
                "score_threshold": round(effective_threshold, 4),
                "decision_policy": policy_dump,
            }
            policy_fingerprint = hashlib.sha256(
                json.dumps(fingerprint_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()

            if self.detection_job_repo is not None:
                active_dup = self.detection_job_repo.find_active_duplicate(project_id, policy_fingerprint)
                if active_dup is not None:
                    raise ResourceConflictError(
                        f"Đã có tác vụ phát hiện trùng cấu hình đang chạy (job_id={active_dup.job_id}, "
                        f"trạng thái={active_dup.status}). Vui lòng chờ hoàn tất hoặc truyền Idempotency-Key."
                    )

            # 4. Initialize and persist DetectionJob
            engine_tag = str(primary_model_version_id) if primary_model_version_id else "rule-only"
            output_storage_path = (
                f"datasets/{project_id}/inferences/{engine_tag}/{job_id}/predictions.parquet"
            )
            resolved_job_name = (
                job_name.strip()
                if job_name and job_name.strip()
                else f"detection-{int(datetime.now(timezone.utc).timestamp())}"
            )

            initial_meta: Dict[str, Any] = {
                **input_meta,
                **model_meta,
                "use_rules": effective_use_rules,
                "active_rules_count": len(active_snapshots),
                "model_count": len(model_specs),
                "score_threshold": round(effective_threshold, 4),
                "decision_policy_summary": {
                    "model_aggregation": resolved_policy_obj.model_aggregation.value,
                    "hybrid_mode": resolved_policy_obj.hybrid_mode.value,
                    "use_blacklist": resolved_policy_obj.use_blacklist,
                },
            }

            job = DetectionJob(
                job_id=job_id,
                project_id=project_id,
                user_id=user_id or uuid4(),
                deployment_id=primary_model_version_id,
                target_artifact_id=effective_target_artifact_id,
                model_version_id=primary_model_version_id,
                score_threshold=round(effective_threshold, 4),
                use_rules=effective_use_rules,
                decision_policy=policy_dump,
                input_path=resolved_input_path,
                job_name=resolved_job_name,
                output_path=output_storage_path,
                status=DetectionJobStatus.PENDING,
                summary_metrics=initial_meta,
                created_by=user_name or "system",
                idempotency_key=normalized_key,
                policy_fingerprint=policy_fingerprint,
            )

            if self.detection_job_repo:
                from usfds_core.repositories.base_detection_job_repo import DuplicateDetectionIdempotencyKeyError

                try:
                    self.detection_job_repo.save(job)
                except DuplicateDetectionIdempotencyKeyError:
                    if auto_dataset_id is not None:
                        self._cleanup_auto_registered_dataset(auto_dataset_id, resolved_input_path)
                    if normalized_key:
                        existing = self.detection_job_repo.get_by_idempotency_key(project_id, normalized_key)
                        if existing is not None:
                            if existing.user_id != user_id:
                                raise ResourceConflictError(
                                    f"Idempotency-Key '{normalized_key}' đã được sử dụng bởi một tác vụ khác."
                                )
                            return existing
                    raise
            if save_as_project_default and project_obj is not None and self.project_repo is not None:
                project_obj.default_decision_policy = policy_dump
                project_obj.updated_at = datetime.now(timezone.utc)
                self.project_repo.save(project_obj)
        except Exception:
            if auto_dataset_id is not None:
                self._cleanup_auto_registered_dataset(auto_dataset_id, resolved_input_path)
            raise

        rule_feature_definitions: List[Dict[str, Any]] = []
        if active_snapshots and self.feature_repo is not None:
            from usfds_core.services.features.compiler import DAGResolver

            ref_keys = set()
            for snap in active_snapshots:
                ref_keys.update(self.schema_validator.extract_enriched_feature_keys(snap.condition or {}))
            if ref_keys:
                catalog = self.feature_repo.list_by_project(project_id, include_builtin=True)
                matched_feats = [f for f in catalog if f.feature_key in ref_keys]
                if matched_feats:
                    closure = DAGResolver.collect_transitive_closure(matched_feats, catalog)
                    rule_feature_definitions = [f.to_dict() for f in closure]

        dataset_prep_path = model_meta.get("dataset_prep_artifact_path")
        model_prep_path = model_meta.get("model_prep_artifact_path")
        non_ml_columns = [str(c) for c in (model_meta.get("non_ml_columns") or []) if c]

        payload = BatchInferencePayload(
            job_id=job.job_id,
            project_id=project_id,
            deployment_id=primary_model_version_id,
            model_version_id=primary_model_version_id,
            input_path=resolved_input_path,
            output_storage_path=output_storage_path,
            fe_artifact_path=fe_path,
            dataset_prep_artifact_path=dataset_prep_path,
            model_prep_artifact_path=model_prep_path,
            prep_artifact_path=prep_path,
            model_artifact_uri=model_uri,
            non_ml_columns=non_ml_columns,
            decision_threshold=effective_threshold,
            column_mapping=column_mapping,
            models=model_specs,
            decision_policy=policy_dump,
            blacklist_entries=blacklist_snapshots,
            use_rules=effective_use_rules,
            active_rules=active_snapshots,
            rule_feature_definitions=rule_feature_definitions,
            job_name=job.job_name,
            job_created_at=job.created_at.isoformat() if job.created_at else None,
            label_value_mapping=(job.summary_metrics or {}).get("label_value_mapping"),
            warehouse_fact_path=ProjectWarehouse.fact_key(job),
        )

        job.status = DetectionJobStatus.RUNNING
        job.started_at = datetime.now(timezone.utc)
        if self.detection_job_repo:
            self.detection_job_repo.save(job)

        if self.dispatcher:
            self.dispatcher.dispatch_batch(payload)
        else:
            executor = BatchInferenceExecutor(
                file_storage=self.file_storage,
                notifier=self.handle_job_completion,
            )
            executor.run(payload)

        if self.detection_job_repo:
            updated = self.detection_job_repo.get_by_id(job.job_id)
            if updated:
                return updated
        return job

    def list_detection_jobs(
        self,
        project_id: UUID,
        status: Optional[str] = None,
    ) -> List[DetectionJob]:
        """Lists all detection jobs for a project (SUC-19), sorted by newest first."""
        if not self.detection_job_repo:
            return []
        jobs = self.detection_job_repo.list_by_project(project_id)
        if status:
            target_st = status.strip().upper()
            jobs = [
                j for j in jobs
                if (j.status.value if hasattr(j.status, "value") else str(j.status)).upper() == target_st
            ]
        return sorted(jobs, key=lambda j: j.created_at, reverse=True)

    def get_detection_job(self, job_id: UUID) -> DetectionJob:
        """Retrieves a DetectionJob by ID or raises ValueError."""
        if not self.detection_job_repo:
            raise ValueError("DetectionJobRepository is not configured.")
        job = self.detection_job_repo.get_by_id(job_id)
        if not job:
            raise ValueError(f"DetectionJob '{job_id}' not found.")
        return job

    def _load_job_predictions_df(self, job: DetectionJob) -> pd.DataFrame:
        """Loads the scored predictions.parquet DataFrame for a completed DetectionJob."""
        if not job.output_path:
            raise ValueError(f"DetectionJob '{job.job_id}' has no output predictions file.")
        raw_bytes = self._read_bytes(job.output_path)
        return pd.read_parquet(io.BytesIO(raw_bytes))

    def get_detection_job_results(
        self,
        job_id: UUID,
        action_filter: Optional[str] = None,
        rule_code: Optional[str] = None,
        search: Optional[str] = None,
        min_score: Optional[float] = None,
        max_score: Optional[float] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Retrieves summary analytics and filtered transaction results for a DetectionJob (SUC-16).

        Filtering, ordering and paging run in DuckDB (ISS-012); only the requested page is materialized.
        """
        job = self.get_detection_job(job_id)
        status_str = job.status.value if hasattr(job.status, "value") else str(job.status)
        if status_str != DetectionJobStatus.COMPLETED.value or not job.output_path:
            return {
                "job": job,
                "total_filtered": 0,
                "transactions": [],
                "summary_metrics": job.summary_metrics or {},
            }

        total_filtered, page = query_prediction_results(
            self.file_storage,
            job.output_path,
            action_filter=action_filter,
            rule_code=rule_code,
            search=search,
            min_score=min_score,
            max_score=max_score,
            limit=limit,
            offset=offset,
        )
        if not page:
            return {"job": job, "total_filtered": total_filtered, "transactions": [], "summary_metrics": job.summary_metrics or {}}

        columns = [c for c in page[0].keys() if c != "__idx"]
        id_col = resolve_canonical_column(columns, SystemColumn.EVENT_ID)
        user_col = resolve_canonical_column(columns, SystemColumn.USER_ID)
        ts_col = resolve_canonical_column(columns, SystemColumn.TIMESTAMP)
        amt_col = resolve_canonical_column(columns, SystemColumn.AMOUNT)

        internal_cols = {
            "model_score",
            "fraud_probability",
            "triggered_rules",
            "triggered_rule_details",
            "rule_action",
            "final_action",
            "is_flagged",
            "prediction",
            "model_scores_breakdown",
            "rule_risk_score",
            "unified_risk_score",
            "watchlist_hit",
            "decision_trace",
            "__idx",
        }

        def _event_id(row: Dict[str, Any]) -> str:
            return str(row.get(id_col) if id_col and row.get(id_col) is not None else row["__idx"] + 1)

        # Cases only for the events on this page (not the whole project)
        existing_cases_by_event: Dict[str, str] = {}
        if self.case_repo:
            existing_cases_by_event = self.case_repo.get_case_ids_by_events(
                job.project_id, [_event_id(row) for row in page]
            )

        transactions: List[Dict[str, Any]] = []
        for row in page:
            ev_str = _event_id(row)
            user_str = str(row.get(user_col) if user_col and row.get(user_col) is not None else "—")
            ts_str = str(row.get(ts_col) if ts_col and row.get(ts_col) is not None else "—")
            amt_val = 0.0
            if amt_col and row.get(amt_col) is not None:
                try:
                    amt_val = float(row[amt_col])
                    if math.isnan(amt_val):
                        amt_val = 0.0
                except (ValueError, TypeError):
                    amt_val = 0.0

            m_score = float(row.get("model_score", row.get("fraud_probability", 0.0)) or 0.0)
            if math.isnan(m_score):
                m_score = 0.0

            f_action = str(row.get("final_action") or ("REVIEW" if row.get("prediction") == 1 else "ALLOW")).upper()
            r_action = str(row.get("rule_action") or "ALLOW").upper()

            raw_trig = row.get("triggered_rules", "[]")
            if isinstance(raw_trig, str):
                try:
                    trig_codes: List[str] = json.loads(raw_trig)
                except Exception:
                    trig_codes = []
            elif isinstance(raw_trig, list):
                trig_codes = [str(x) for x in raw_trig]
            else:
                trig_codes = []

            raw_details = row.get("triggered_rule_details", "[]")
            if isinstance(raw_details, str):
                try:
                    trig_details: List[Dict[str, Any]] = json.loads(raw_details)
                except Exception:
                    trig_details = []
            elif isinstance(raw_details, list):
                trig_details = raw_details
            else:
                trig_details = []

            # Extract clean feature snapshot for Evidence Drawer
            features_snapshot: Dict[str, Any] = {}
            for k, v in row.items():
                if k in internal_cols:
                    continue
                if isinstance(v, float) and math.isnan(v):
                    features_snapshot[str(k)] = None
                elif hasattr(v, "item"):
                    features_snapshot[str(k)] = v.item()
                else:
                    features_snapshot[str(k)] = v

            def _parse_json_cell(raw_val: Any, default_val: Any) -> Any:
                if raw_val is None or (isinstance(raw_val, float) and math.isnan(raw_val)):
                    return default_val
                if isinstance(raw_val, str):
                    try:
                        return json.loads(raw_val)
                    except Exception:
                        return default_val
                return raw_val

            raw_rrs = row.get("rule_risk_score")
            rule_risk_val = (
                round(float(raw_rrs), 4)
                if raw_rrs is not None and not (isinstance(raw_rrs, float) and math.isnan(raw_rrs))
                else None
            )
            raw_urs = row.get("unified_risk_score")
            unified_risk_val = (
                round(float(raw_urs), 4)
                if raw_urs is not None and not (isinstance(raw_urs, float) and math.isnan(raw_urs))
                else None
            )

            transactions.append(
                {
                    "row_index": row["__idx"],
                    "event_id": ev_str,
                    "user_id": user_str,
                    "timestamp": ts_str,
                    "amount": round(amt_val, 2),
                    "model_score": round(m_score, 4),
                    "triggered_rules": trig_codes,
                    "triggered_rule_details": trig_details,
                    "rule_action": r_action,
                    "final_action": f_action,
                    "is_flagged": bool(f_action in ("REJECT", "REVIEW")),
                    "case_id": existing_cases_by_event.get(ev_str),
                    "model_scores_breakdown": _parse_json_cell(row.get("model_scores_breakdown"), None),
                    "rule_risk_score": rule_risk_val,
                    "unified_risk_score": unified_risk_val,
                    "watchlist_hit": _parse_json_cell(row.get("watchlist_hit"), None),
                    "decision_trace": _parse_json_cell(row.get("decision_trace"), None),
                    "features": features_snapshot,
                }
            )

        return {
            "job": job,
            "total_filtered": total_filtered,
            "transactions": transactions,
            "summary_metrics": job.summary_metrics or {},
        }

    # DEPRECATED [26-11-22] ISS-012: pandas full-load implementation replaced by the DuckDB version above.
    # def get_detection_job_results(
    #     self,
    #     job_id: UUID,
    #     action_filter: Optional[str] = None,
    #     rule_code: Optional[str] = None,
    #     search: Optional[str] = None,
    #     min_score: Optional[float] = None,
    #     max_score: Optional[float] = None,
    #     limit: int = 200,
    #     offset: int = 0,
    # ) -> Dict[str, Any]:
    #     """Retrieves summary analytics and filtered transaction results for a DetectionJob (SUC-16)."""
    #     job = self.get_detection_job(job_id)
    #     status_str = job.status.value if hasattr(job.status, "value") else str(job.status)
    #     if status_str != DetectionJobStatus.COMPLETED.value or not job.output_path:
    #         return {
    #             "job": job,
    #             "total_filtered": 0,
    #             "transactions": [],
    #             "summary_metrics": job.summary_metrics or {},
    #         }
#
    #     df = self._load_job_predictions_df(job)
#
    #     # Resolve canonical display columns from unified alias registry
    #     id_col = resolve_canonical_column(df, SystemColumn.EVENT_ID)
    #     user_col = resolve_canonical_column(df, SystemColumn.USER_ID)
    #     ts_col = resolve_canonical_column(df, SystemColumn.TIMESTAMP)
    #     amt_col = resolve_canonical_column(df, SystemColumn.AMOUNT)
#
    #     # Map existing investigation cases by event_id for this project
    #     existing_cases_by_event: Dict[str, str] = {}
    #     if self.case_repo:
    #         cases = self.case_repo.list_by_project(job.project_id)
    #         for c in cases:
    #             existing_cases_by_event[str(c.event_id)] = str(c.case_id)
#
    #     internal_cols = {
    #         "model_score",
    #         "fraud_probability",
    #         "triggered_rules",
    #         "triggered_rule_details",
    #         "rule_action",
    #         "final_action",
    #         "is_flagged",
    #         "prediction",
    #     }
#
    #     records = df.to_dict(orient="records")
    #     filtered_rows: List[Dict[str, Any]] = []
#
    #     for idx, row in enumerate(records):
    #         ev_val = row.get(id_col) if id_col and row.get(id_col) is not None else (idx + 1)
    #         ev_str = str(ev_val)
    #         user_str = str(row.get(user_col) if user_col and row.get(user_col) is not None else "—")
    #         ts_str = str(row.get(ts_col) if ts_col and row.get(ts_col) is not None else "—")
    #         amt_val = 0.0
    #         if amt_col and row.get(amt_col) is not None:
    #             try:
    #                 amt_val = float(row[amt_col])
    #                 if math.isnan(amt_val):
    #                     amt_val = 0.0
    #             except (ValueError, TypeError):
    #                 amt_val = 0.0
#
    #         m_score = float(row.get("model_score", row.get("fraud_probability", 0.0)) or 0.0)
    #         if math.isnan(m_score):
    #             m_score = 0.0
#
    #         f_action = str(row.get("final_action") or ("REVIEW" if row.get("prediction") == 1 else "ALLOW")).upper()
    #         r_action = str(row.get("rule_action") or "ALLOW").upper()
    #         is_flagged = bool(f_action in ("REJECT", "REVIEW"))
#
    #         raw_trig = row.get("triggered_rules", "[]")
    #         if isinstance(raw_trig, str):
    #             try:
    #                 trig_codes: List[str] = json.loads(raw_trig)
    #             except Exception:
    #                 trig_codes = []
    #         elif isinstance(raw_trig, list):
    #             trig_codes = [str(x) for x in raw_trig]
    #         else:
    #             trig_codes = []
#
    #         raw_details = row.get("triggered_rule_details", "[]")
    #         if isinstance(raw_details, str):
    #             try:
    #                 trig_details: List[Dict[str, Any]] = json.loads(raw_details)
    #             except Exception:
    #                 trig_details = []
    #         elif isinstance(raw_details, list):
    #             trig_details = raw_details
    #         else:
    #             trig_details = []
#
    #         # Apply filters
    #         if action_filter:
    #             af = action_filter.strip().upper()
    #             if af == "FLAGGED" and not is_flagged:
    #                 continue
    #             elif af in ("REJECT", "REVIEW", "ALLOW") and f_action != af:
    #                 continue
#
    #         if rule_code and rule_code.strip():
    #             if rule_code.strip() not in trig_codes:
    #                 continue
#
    #         if min_score is not None and m_score < min_score:
    #             continue
    #         if max_score is not None and m_score > max_score:
    #             continue
#
    #         if search and search.strip():
    #             q = search.strip().lower()
    #             if q not in ev_str.lower() and q not in user_str.lower():
    #                 continue
#
    #         # Extract clean feature snapshot for Evidence Drawer
    #         features_snapshot: Dict[str, Any] = {}
    #         for k, v in row.items():
    #             if k in internal_cols:
    #                 continue
    #             if isinstance(v, float) and math.isnan(v):
    #                 features_snapshot[str(k)] = None
    #             elif hasattr(v, "item"):
    #                 features_snapshot[str(k)] = v.item()
    #             else:
    #                 features_snapshot[str(k)] = v
#
    #         filtered_rows.append(
    #             {
    #                 "row_index": idx,
    #                 "event_id": ev_str,
    #                 "user_id": user_str,
    #                 "timestamp": ts_str,
    #                 "amount": round(amt_val, 2),
    #                 "model_score": round(m_score, 4),
    #                 "triggered_rules": trig_codes,
    #                 "triggered_rule_details": trig_details,
    #                 "rule_action": r_action,
    #                 "final_action": f_action,
    #                 "is_flagged": is_flagged,
    #                 "case_id": existing_cases_by_event.get(ev_str),
    #                 "features": features_snapshot,
    #             }
    #         )
#
    #     # Sort flagged transactions first, then by model_score descending
    #     action_rank = {"REJECT": 0, "REVIEW": 1, "ALLOW": 2}
    #     filtered_rows.sort(
    #         key=lambda r: (action_rank.get(r["final_action"], 3), -r["model_score"], -r["amount"])
    #     )
#
    #     total_filtered = len(filtered_rows)
    #     paginated = filtered_rows[offset : offset + limit]
#
    #     return {
    #         "job": job,
    #         "total_filtered": total_filtered,
    #         "transactions": paginated,
    #         "summary_metrics": job.summary_metrics or {},
    #     }

    def export_detection_job_results_to_file(
        self,
        job_id: UUID,
        dest_path: Path,
        file_format: str = "csv",
        only_flagged: bool = False,
    ) -> Tuple[str, str]:
        """Writes the DetectionJob results to `dest_path` (CSV/Parquet) with DuckDB, without loading them in memory.
        Returns (filename, media_type).
        """
        job = self.get_detection_job(job_id)
        if not job.output_path:
            raise ValueError(f"DetectionJob '{job.job_id}' has no output predictions file.")
        export_prediction_results(self.file_storage, job.output_path, dest_path, file_format, only_flagged)
        safe_name = (job.job_name or str(job.job_id)).replace(" ", "_")
        if file_format.strip().lower() == "parquet":
            return f"{safe_name}_results.parquet", "application/octet-stream"
        return f"{safe_name}_results.csv", "text/csv"

    def export_detection_job_results(
        self,
        job_id: UUID,
        file_format: str = "csv",
        only_flagged: bool = False,
    ) -> Tuple[bytes, str, str]:
        """Exports the DetectionJob results as CSV or Parquet bytes (SUC-16 6a).
        Returns (file_bytes, filename, media_type). Prefer `export_detection_job_results_to_file` for large jobs.
        """
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = Path(tmp_dir) / "export"
            filename, media_type = self.export_detection_job_results_to_file(job_id, dest, file_format, only_flagged)
            return dest.read_bytes(), filename, media_type

    def fetch_job_events(self, job_id: UUID, event_ids: List[str]) -> pd.DataFrame:
        """Raw prediction rows of the given events only (selective DuckDB read of `predictions.parquet`)."""
        job = self.get_detection_job(job_id)
        if not job.output_path:
            raise ValueError(f"DetectionJob '{job.job_id}' has no output predictions file.")
        return fetch_prediction_events(self.file_storage, job.output_path, event_ids)

    # DEPRECATED [26-11-22] ISS-012: pandas full-load export replaced by the DuckDB version above.
    # def export_detection_job_results(
    #     self,
    #     job_id: UUID,
    #     file_format: str = "csv",
    #     only_flagged: bool = False,
    # ) -> Tuple[bytes, str, str]:
    #     """Exports the DetectionJob results as CSV or Parquet bytes (SUC-16 6a).
    #     Returns (file_bytes, filename, media_type).
    #     """
    #     job = self.get_detection_job(job_id)
    #     df = self._load_job_predictions_df(job)
#
    #     if only_flagged and "is_flagged" in df.columns:
    #         df = df[df["is_flagged"] == 1]
#
    #     fmt = file_format.strip().lower()
    #     safe_name = (job.job_name or str(job.job_id)).replace(" ", "_")
    #     if fmt == "parquet":
    #         buf = io.BytesIO()
    #         df.to_parquet(buf, index=False)
    #         return buf.getvalue(), f"{safe_name}_results.parquet", "application/octet-stream"
#
    #     buf = io.BytesIO()
    #     df.to_csv(buf, index=False)
    #     return buf.getvalue(), f"{safe_name}_results.csv", "text/csv"
