from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator
from usfds_server.schemas.base_response import ResourceOwnerDto

from usfds_core.domain.schemas.model_plugin import ModelPluginManifest
from usfds_core.domain.schemas.training_config import TrainingPreprocessingConfig


class RegisterPluggedModelRequest(BaseModel):
    """Request payload to validate and register a custom user-imported model plugin."""
    model_config = ConfigDict(extra="ignore")

    model_artifact_path: Optional[str] = Field(
        default=None,
        description="Path to the plugin source archive (.zip) or directory in storage/local filesystem",
    )
    zip_base64: Optional[str] = Field(
        default=None,
        description="Base64-encoded .zip archive bytes when uploading directly from browser",
    )
    user_id: Optional[UUID] = Field(default=None, description="Owner user ID")
    project_id: Optional[UUID] = Field(default=None, description="Optional project ID")
    manifest_override: Optional[ModelPluginManifest] = Field(
        default=None,
        description="Optional manifest metadata override if plugin_manifest.json is not bundled",
    )


class StartTrainingRunRequest(BaseModel):
    """Request payload to initiate and dispatch a model training run."""
    model_config = ConfigDict(extra="ignore")

    model_id: UUID = Field(..., description="Registered Model ID to train")
    dataset_artifact_id: UUID = Field(
        ...,
        description="ID of the FEATURE_ENGINEERED (or PRE_PROCESSED) dataset artifact",
    )
    project_id: UUID = Field(..., description="Project ID owning the run")
    hyperparameters: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional hyperparameter overrides for this run",
    )
    preprocessing_config: Optional[TrainingPreprocessingConfig] = Field(
        default=None,
        description="Optional per-run preprocessing & validation protocol configuration (ISS-077)",
    )
    selected_features: Optional[List[str]] = Field(
        default=None,
        description="Optional feature subset for ablation experiments (ISS-077)",
    )
    compute_target: str = Field(default="local", description="Target compute environment")
    run_name: Optional[str] = Field(default=None, description="Optional custom training run name")
    created_by: str = Field(default="system", description="User or service initiating the run")


class ActivateModelVersionRequest(BaseModel):
    """Request payload to activate (approve) a ModelVersion with an optional decision threshold."""
    model_config = ConfigDict(extra="ignore")

    decision_threshold: Optional[float] = Field(
        default=None,
        description="Operational decision threshold in (0.0, 1.0)",
    )
    description: Optional[str] = Field(
        default=None,
        description="Optional release note or description update",
    )


class ModelResponse(BaseModel):
    """API response schema for a registered Model."""
    model_config = ConfigDict(extra="ignore")

    model_id: UUID
    project_id: Optional[UUID] = None
    user_id: Optional[UUID] = None
    owner: Optional[ResourceOwnerDto] = None
    model_name: str
    display_name: Optional[str] = None
    description: Optional[str] = None
    execution_type: str
    entrypoint_uri: Optional[str] = None
    hyperparameter_schema: Optional[Dict[str, Any]] = None
    default_hyperparameters: Optional[Dict[str, Any]] = None
    training_capabilities: Optional[Dict[str, Any]] = None
    default_preprocessing_config: Optional[Dict[str, Any]] = None
    risk_level: Optional[str] = None
    github_repo: Optional[str] = None
    status: str = "ACTIVE"
    archived_at: Optional[datetime] = None
    created_at: datetime
    updated_at: Optional[datetime] = None


class ModelVersionResponse(BaseModel):
    """API response schema for a registered ModelVersion."""
    model_config = ConfigDict(extra="ignore")

    version_id: UUID
    model_id: UUID
    project_id: Optional[UUID] = None
    user_id: UUID
    owner: Optional[ResourceOwnerDto] = None
    run_id: Optional[UUID] = None
    semver: str
    artifact_uri: str
    description: Optional[str] = None
    artifact_size_mb: Optional[float] = None
    checksum_sha256: Optional[str] = None
    framework: Optional[str] = None
    decision_threshold: float = 0.5
    status: str
    archived_at: Optional[datetime] = None
    archived_from_status: Optional[str] = None
    registered_by: Optional[str] = None
    registered_at: datetime


class TrainingRunResponse(BaseModel):
    """API response schema for a TrainingRun and its evaluation metrics."""
    model_config = ConfigDict(extra="ignore")

    run_id: UUID
    project_id: Optional[UUID] = None
    user_id: UUID
    owner: Optional[ResourceOwnerDto] = None
    model_id: Optional[UUID] = None
    version_id: Optional[UUID] = None
    dataset_artifact_id: Optional[UUID] = None
    run_name: str
    status: str
    accuracy: Optional[float] = None
    precision_score: Optional[float] = None
    recall_score: Optional[float] = None
    f1_score: Optional[float] = None
    loss: Optional[float] = None
    default_threshold: float = 0.5
    recommended_threshold: Optional[float] = None
    hyperparameters: Optional[Dict[str, Any]] = None
    preprocessing_config: Optional[Dict[str, Any]] = None
    selected_features: Optional[List[str]] = None
    custom_metrics: Optional[Dict[str, Any]] = None
    compute_target: Optional[str] = "local"
    external_job_id: Optional[str] = None
    compute_metadata: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    created_by: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    duration_seconds: Optional[int] = None
    logs_path: Optional[str] = None
    metrics_path: Optional[str] = None
    eval_predictions_path: Optional[str] = None
    created_at: datetime


class ComputeTargetOptionResponse(BaseModel):
    """API response schema describing a single compute target option and its availability."""
    target_id: str
    display_name: str
    provider_type: str
    available: bool
    reason: Optional[str] = None
    resource_tiers: List[str] = Field(default_factory=list)


class ComputeRecommendationResponse(BaseModel):
    """API response schema for the resolved compute recommendation."""
    requested_target: str
    resolved_target: str
    resource_tier: str = "cpu"
    provider: Optional[str] = None
    selection_reason: str


class ComputeTargetsResponse(BaseModel):
    """API response schema for GET /api/v1/training/compute-targets."""
    targets: List[ComputeTargetOptionResponse] = Field(default_factory=list)
    recommendation: ComputeRecommendationResponse


class ModelLineageNodeResponse(BaseModel):
    """API response schema for a single node in a model/run lineage DAG."""
    id: str
    node_type: str
    stage: str
    label: str
    created_at: str
    parent_id: Optional[str] = None
    dataset_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ModelLineageEdgeResponse(BaseModel):
    """API response schema for a directed edge in a model/run lineage DAG."""
    source: str
    target: str


class ModelLineageResponse(BaseModel):
    """API response schema for upstream data & training lineage of a ModelVersion or TrainingRun."""
    root_version_id: Optional[str] = None
    root_run_id: Optional[str] = None
    nodes: List[ModelLineageNodeResponse] = Field(default_factory=list)
    edges: List[ModelLineageEdgeResponse] = Field(default_factory=list)


class ArtifactColumnInfo(BaseModel):
    """Schema metadata for a single column inside a training artifact."""
    name: str
    duckdb_type: str
    logical_type: str
    is_non_ml: bool = False
    is_selectable: bool = True


class ArtifactColumnsResponse(BaseModel):
    """API response schema for GET /api/v1/training/artifacts/{artifact_id}/columns."""
    artifact_id: UUID
    dataset_id: UUID
    pipeline_stage: str
    columns: List[ArtifactColumnInfo] = Field(default_factory=list)
    non_ml_columns: List[str] = Field(default_factory=list)


class CompareTrainingRunsRequest(BaseModel):
    """Request payload for comparing 2..8 COMPLETED TrainingRuns in one project (ISS-078)."""
    model_config = ConfigDict(extra="ignore")

    project_id: UUID = Field(..., description="Project ID owning all runs to compare")
    run_ids: List[UUID] = Field(..., description="2 to 8 distinct TrainingRun IDs")

    @field_validator("run_ids")
    @classmethod
    def _validate_run_ids(cls, value: List[UUID]) -> List[UUID]:
        deduped = list(dict.fromkeys(value))
        if len(deduped) < 2 or len(deduped) > 8:
            raise ValueError("Phải chọn từ 2 đến 8 training run khác nhau để so sánh.")
        return deduped


class ComparableArtifactSummaryResponse(BaseModel):
    """DatasetArtifact metadata summary attached to a comparison payload."""
    artifact_id: str
    dataset_id: Optional[str] = None
    dataset_name: Optional[str] = None
    pipeline_stage: Optional[str] = None
    row_count: Optional[int] = None
    column_count: Optional[int] = None


class ComparableTrainingRunItemResponse(BaseModel):
    """Single COMPLETED TrainingRun comparison entry."""
    run_id: UUID
    run_name: str
    model_id: Optional[UUID] = None
    model_name: Optional[str] = None
    display_name: Optional[str] = None
    framework: Optional[str] = None
    version_semver: Optional[str] = None
    dataset_artifact_id: Optional[UUID] = None
    dataset_name: Optional[str] = None
    duration_seconds: Optional[int] = None
    created_at: datetime
    default_threshold: float = 0.5
    recommended_threshold: Optional[float] = None
    hyperparameters: Optional[Dict[str, Any]] = None
    preprocessing_config: Optional[Dict[str, Any]] = None
    selected_features: Optional[List[str]] = None
    custom_metrics: Optional[Dict[str, Any]] = None


class CompareTrainingRunsResponse(BaseModel):
    """API response schema for POST /api/v1/training/runs/compare (ISS-078)."""
    same_dataset_artifact: bool
    dataset_artifacts_summary: Dict[str, ComparableArtifactSummaryResponse] = Field(default_factory=dict)
    runs: List[ComparableTrainingRunItemResponse] = Field(default_factory=list)


__all__ = [
    "RegisterPluggedModelRequest",
    "StartTrainingRunRequest",
    "ActivateModelVersionRequest",
    "ModelResponse",
    "ModelVersionResponse",
    "TrainingRunResponse",
    "ArtifactColumnInfo",
    "ArtifactColumnsResponse",
    "CompareTrainingRunsRequest",
    "ComparableArtifactSummaryResponse",
    "ComparableTrainingRunItemResponse",
    "CompareTrainingRunsResponse",
    "ComputeTargetOptionResponse",
    "ComputeRecommendationResponse",
    "ComputeTargetsResponse",
    "ModelLineageNodeResponse",
    "ModelLineageEdgeResponse",
    "ModelLineageResponse",
]
