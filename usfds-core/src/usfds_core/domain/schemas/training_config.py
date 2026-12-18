from typing import Any, Dict, List, Literal, Optional, Union
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator

from usfds_core.domain.schemas.preprocessing_config import (
	CategoricalEncoderType,
	DimReductionType,
	ResamplingStrategy,
	ScalerType,
)


class ImputationConfig(BaseModel):
	"""Per-run missing-value imputation configuration."""
	model_config = ConfigDict(extra="ignore")

	numeric_strategy: Literal["median", "mean", "constant"] = "median"
	numeric_fill_value: float = 0.0
	categorical_strategy: Literal["most_frequent", "constant"] = "most_frequent"
	categorical_fill_value: str = "missing"


class OutlierClippingConfig(BaseModel):
	"""Train-only percentile clipping for numeric features."""
	model_config = ConfigDict(extra="ignore")

	enabled: bool = False
	lower_percentile: float = Field(default=0.01, ge=0.0, lt=0.5)
	upper_percentile: float = Field(default=0.99, gt=0.5, le=1.0)

	@model_validator(mode="after")
	def _validate_bounds(self) -> "OutlierClippingConfig":
		if self.lower_percentile >= self.upper_percentile:
			raise ValueError("lower_percentile must be strictly less than upper_percentile.")
		return self


class TrainingDimReductionConfig(BaseModel):
	"""Per-run dimensionality reduction / feature selection settings."""
	model_config = ConfigDict(extra="ignore")

	method: Union[DimReductionType, str] = DimReductionType.NONE
	n_components: int = Field(default=10, ge=1)
	k_features: int = Field(default=15, ge=1)


class TrainingResamplingConfig(BaseModel):
	"""Train-only class imbalance resampling settings (tabular & FFNN only)."""
	model_config = ConfigDict(extra="ignore")

	method: Union[ResamplingStrategy, str] = ResamplingStrategy.NONE
	sampling_strategy: Union[float, str, Dict[str, Any]] = "auto"
	random_state: int = 42


class TrainingValidationConfig(BaseModel):
	"""Optional chronological-tail validation split for early stopping."""
	model_config = ConfigDict(extra="ignore")

	val_ratio: float = Field(default=0.0, ge=0.0, le=0.4)
	early_stopping_patience: Optional[int] = Field(default=None, ge=1, le=200)


class TrainingPreprocessingConfig(BaseModel):
	"""Model-owned preprocessing & training protocol settings for a single TrainingRun (ISS-077)."""
	model_config = ConfigDict(extra="ignore")

	imputation: ImputationConfig = Field(default_factory=ImputationConfig)
	outlier_clipping: OutlierClippingConfig = Field(default_factory=OutlierClippingConfig)
	scaler: Union[ScalerType, str] = ScalerType.STANDARD
	categorical_encoder: Union[CategoricalEncoderType, str] = CategoricalEncoderType.ONE_HOT
	max_categories: int = Field(default=32, ge=2, le=4096)
	dim_reduction: TrainingDimReductionConfig = Field(default_factory=TrainingDimReductionConfig)
	resampling: TrainingResamplingConfig = Field(default_factory=TrainingResamplingConfig)
	validation: TrainingValidationConfig = Field(default_factory=TrainingValidationConfig)


class TrainingCapabilities(BaseModel):
	"""Declares which preprocessing and training controls a model supports (P-02)."""
	model_config = ConfigDict(extra="ignore")

	supports_builtin_preprocessing: bool = True
	supports_resampling: bool = True
	supports_early_stopping: bool = True
	resampling_disabled_reason: Optional[str] = None


class TrainingRunConfig(BaseModel):
	"""Configuration for initiating a model training run."""
	model_config = ConfigDict(extra="forbid")

	model_id: UUID = Field(..., description="ID of the model registered in the Model Registry")
	dataset_artifact_id: UUID = Field(..., description="ID of the FEATURE_ENGINEERED or PRE_PROCESSED dataset artifact")
	project_id: Optional[UUID] = Field(default=None, description="Optional project ID owning the training run")
	hyperparameters: Optional[Dict[str, Any]] = Field(default=None, description="Optional hyperparameter overrides")
	preprocessing_config: Optional[TrainingPreprocessingConfig] = Field(
		default=None,
		description="Optional per-run preprocessing & validation protocol configuration (ISS-077)",
	)
	selected_features: Optional[List[str]] = Field(
		default=None,
		description="Optional feature subset for ablation experiments (ISS-077)",
	)
	compute_target: str = Field(
		default="local",
		description="Target compute environment ('auto', 'local', 'worker', 'modal', ...)",
	)
	run_name: Optional[str] = Field(default=None, description="Optional custom name for the training run")
