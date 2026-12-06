"""API schemas for System Column Metadata Management (/api/v1/system-metadata)."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SystemColumnMetadataResponse(BaseModel):
	metadata_id: UUID
	column_key: str
	display_name: str
	category: str
	logical_type: str
	is_required: bool
	ml_role: str
	aliases: List[str] = Field(default_factory=list)
	description: Optional[str] = None
	is_active: bool
	display_order: int
	created_at: Optional[datetime] = None
	updated_at: Optional[datetime] = None


class CreateSystemColumnRequest(BaseModel):
	column_key: str = Field(..., min_length=2, max_length=64)
	display_name: str = Field(..., min_length=1, max_length=150)
	logical_type: str = Field(default="STRING")
	is_required: bool = Field(default=False)
	ml_role: str = Field(default="FEATURE")
	aliases: List[str] = Field(default_factory=list)
	description: Optional[str] = None
	is_active: bool = Field(default=True)
	display_order: int = Field(default=100)


class UpdateSystemColumnRequest(BaseModel):
	column_key: Optional[str] = Field(default=None, min_length=2, max_length=64)
	display_name: Optional[str] = Field(default=None, min_length=1, max_length=150)
	logical_type: Optional[str] = None
	is_required: Optional[bool] = None
	ml_role: Optional[str] = None
	aliases: Optional[List[str]] = None
	description: Optional[str] = None
	is_active: Optional[bool] = None
	display_order: Optional[int] = None


class PolicyParamSpecDto(BaseModel):
	model_config = ConfigDict(extra="ignore")

	name: str
	label: str
	param_type: str
	default: Any = None
	min_value: Optional[float] = None
	max_value: Optional[float] = None
	options: List[Dict[str, str]] = Field(default_factory=list)
	description: str = ""


class PolicyDescriptorDto(BaseModel):
	model_config = ConfigDict(extra="ignore")

	policy_key: str
	display_name: str
	description: str
	params_schema: List[PolicyParamSpecDto] = Field(default_factory=list)


class FeedbackPolicyConfigDto(BaseModel):
	model_config = ConfigDict(extra="ignore")

	unflagged_policy: str = "assume_legit_after_maturity"
	unflagged_params: Dict[str, Any] = Field(default_factory=dict)
	readiness_policy: str = "threshold_ratio"
	readiness_params: Dict[str, Any] = Field(default_factory=dict)
	min_labeled_rows: int = Field(default=20, ge=1)
	min_positive_samples: int = Field(default=1, ge=1)
	min_negative_samples: int = Field(default=1, ge=1)
	debounce_seconds: int = Field(default=30, ge=0)
	allow_manual_promote: bool = True


class UpdateLabelFeedbackPolicyRequest(FeedbackPolicyConfigDto):
	pass


class LabelFeedbackPolicyResponse(BaseModel):
	model_config = ConfigDict(extra="ignore")

	config: FeedbackPolicyConfigDto
	available_unflagged_policies: List[PolicyDescriptorDto] = Field(default_factory=list)
	available_readiness_policies: List[PolicyDescriptorDto] = Field(default_factory=list)
	updated_at: Optional[datetime] = None
	updated_by: Optional[str] = None


__all__ = [
	"SystemColumnMetadataResponse",
	"CreateSystemColumnRequest",
	"UpdateSystemColumnRequest",
	"PolicyParamSpecDto",
	"PolicyDescriptorDto",
	"FeedbackPolicyConfigDto",
	"UpdateLabelFeedbackPolicyRequest",
	"LabelFeedbackPolicyResponse",
]
