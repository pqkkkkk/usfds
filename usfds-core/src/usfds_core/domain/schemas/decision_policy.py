"""Domain schemas for the pluggable 3-layer Detection Decision Engine (ISS-079 / TASK-107)."""

from enum import StrEnum
import re
from typing import Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DecisionActionLiteral = Literal["ALLOW", "REVIEW", "REJECT"]
_SANITIZE_MODEL_RE = re.compile(r"[^a-zA-Z0-9_]+")


def sanitize_model_var_key(name: Optional[str], fallback: str = "model") -> str:
	"""Convert a model name or alias into a safe JsonLogic identifier (`model.<key>.score`)."""
	raw = str(name or "").strip().lower()
	cleaned = _SANITIZE_MODEL_RE.sub("_", raw).strip("_")
	return cleaned or fallback


class ModelAggregationMode(StrEnum):
	"""Layer 1 multi-model score aggregation strategies (M1..M5)."""

	WEIGHTED_AVERAGE = "WEIGHTED_AVERAGE"
	THRESHOLD_CALIBRATED = "THRESHOLD_CALIBRATED"
	MAX_RISK = "MAX_RISK"
	MAJORITY_VOTING = "MAJORITY_VOTING"
	CHAMPION_CHALLENGER = "CHAMPION_CHALLENGER"


class HybridDecisionMode(StrEnum):
	"""Layer 3 hybrid model + rule decision fusion policies (H1..H4)."""

	PRIORITY_WATERFALL = "PRIORITY_WATERFALL"
	UNIFIED_RISK_SCORE = "UNIFIED_RISK_SCORE"
	MATRIX_2D = "MATRIX_2D"
	RULE_AST_ONLY = "RULE_AST_ONLY"


class ModelRole(StrEnum):
	"""Role of a ModelVersion inside a multi-model detection job."""

	ACTIVE = "ACTIVE"
	CHAMPION = "CHAMPION"
	CHALLENGER = "CHALLENGER"


class DecisionModelEntry(BaseModel):
	"""Single ModelVersion participation config inside a DecisionPolicyConfig."""

	model_config = ConfigDict(extra="ignore")

	model_version_id: UUID
	model_name: Optional[str] = None
	alias: Optional[str] = None
	weight: float = Field(default=1.0, gt=0.0)
	threshold: Optional[float] = Field(default=None, gt=0.0, lt=1.0)
	role: ModelRole = ModelRole.ACTIVE


class MajorityVotingConfig(BaseModel):
	"""Quorum configuration for M4 MAJORITY_VOTING."""

	model_config = ConfigDict(extra="ignore")

	min_votes: Optional[int] = Field(default=None, ge=1)
	quorum_ratio: float = Field(default=0.5, gt=0.0, le=1.0)


class UnifiedRiskScoreConfig(BaseModel):
	"""Configuration for H2 UNIFIED_RISK_SCORE (0..100 risk points)."""

	model_config = ConfigDict(extra="ignore")

	formula: Literal["weighted_blend", "additive_boost"] = "weighted_blend"
	alpha: float = Field(default=0.6, ge=0.0, le=1.0)
	beta: float = Field(default=0.5, ge=0.0, le=2.0)
	review_threshold: float = Field(default=40.0, gt=0.0, le=100.0)
	reject_threshold: float = Field(default=75.0, gt=0.0, le=100.0)

	@model_validator(mode="after")
	def _validate_thresholds(self) -> "UnifiedRiskScoreConfig":
		if self.review_threshold > self.reject_threshold:
			raise ValueError("review_threshold must be less than or equal to reject_threshold.")
		return self


def _default_matrix_2d() -> Dict[str, Dict[str, DecisionActionLiteral]]:
	return {
		"LOW": {"LOW": "ALLOW", "MEDIUM": "ALLOW", "HIGH": "REVIEW"},
		"MEDIUM": {"LOW": "REVIEW", "MEDIUM": "REVIEW", "HIGH": "REJECT"},
		"HIGH": {"LOW": "REJECT", "MEDIUM": "REJECT", "HIGH": "REJECT"},
	}


class Matrix2DConfig(BaseModel):
	"""Configuration for H3 MATRIX_2D (Rule Tier x ML Tier -> final action)."""

	model_config = ConfigDict(extra="ignore")

	ml_low_max: float = Field(default=0.3, ge=0.0, lt=1.0)
	ml_high_min: float = Field(default=0.7, gt=0.0, le=1.0)
	rule_low_max: float = Field(default=20.0, ge=0.0, lt=100.0)
	rule_high_min: float = Field(default=60.0, gt=0.0, le=100.0)
	matrix: Dict[str, Dict[str, DecisionActionLiteral]] = Field(default_factory=_default_matrix_2d)

	@model_validator(mode="after")
	def _validate_tiers(self) -> "Matrix2DConfig":
		if self.ml_low_max > self.ml_high_min:
			raise ValueError("ml_low_max must be <= ml_high_min.")
		if self.rule_low_max > self.rule_high_min:
			raise ValueError("rule_low_max must be <= rule_high_min.")
		for rule_tier in ("LOW", "MEDIUM", "HIGH"):
			row = self.matrix.get(rule_tier)
			if not isinstance(row, dict):
				raise ValueError(f"matrix must contain row '{rule_tier}'.")
			for ml_tier in ("LOW", "MEDIUM", "HIGH"):
				act = row.get(ml_tier)
				if act not in ("ALLOW", "REVIEW", "REJECT"):
					raise ValueError(f"matrix['{rule_tier}']['{ml_tier}'] must be ALLOW, REVIEW, or REJECT.")
		return self


class RuleAstOnlyConfig(BaseModel):
	"""Configuration for H4 RULE_AST_ONLY fallback behavior when no rule matches."""

	model_config = ConfigDict(extra="ignore")

	fallback_on_no_rule: Literal["ALLOW", "ML_THRESHOLD"] = "ALLOW"
	ml_fallback_threshold: float = Field(default=0.5, gt=0.0, lt=1.0)


class AllowRulePolicyConfig(BaseModel):
	"""Configuration for RuleAction.ALLOW exemption & extreme ML score override."""

	model_config = ConfigDict(extra="ignore")

	allow_ml_extreme_override: bool = True
	ml_override_threshold: float = Field(default=0.95, gt=0.0, lt=1.0)


class BlacklistEntrySnapshot(BaseModel):
	"""Point-in-time DB-free snapshot of an ACTIVE EntityBlacklist entry."""

	model_config = ConfigDict(extra="ignore")

	entity_type: str
	entity_value: str
	reason: str = ""


class DecisionPolicyConfig(BaseModel):
	"""Complete pluggable 3-layer Decision Engine configuration for a Project or DetectionJob."""

	model_config = ConfigDict(extra="ignore")

	models: List[DecisionModelEntry] = Field(default_factory=list)
	model_aggregation: ModelAggregationMode = ModelAggregationMode.WEIGHTED_AVERAGE
	hybrid_mode: HybridDecisionMode = HybridDecisionMode.PRIORITY_WATERFALL
	use_rules: bool = True
	use_blacklist: bool = True
	ml_decision_threshold: Optional[float] = Field(default=None, gt=0.0, lt=1.0)
	majority_voting: MajorityVotingConfig = Field(default_factory=MajorityVotingConfig)
	unified_risk: UnifiedRiskScoreConfig = Field(default_factory=UnifiedRiskScoreConfig)
	matrix_2d: Matrix2DConfig = Field(default_factory=Matrix2DConfig)
	rule_ast_only: RuleAstOnlyConfig = Field(default_factory=RuleAstOnlyConfig)
	allow_rule_policy: AllowRulePolicyConfig = Field(default_factory=AllowRulePolicyConfig)

	@field_validator("models")
	@classmethod
	def _validate_unique_models(cls, value: List[DecisionModelEntry]) -> List[DecisionModelEntry]:
		seen: set[UUID] = set()
		for entry in value:
			if entry.model_version_id in seen:
				raise ValueError(
					f"Duplicate model_version_id '{entry.model_version_id}' in decision policy models."
				)
			seen.add(entry.model_version_id)
		return value

	@model_validator(mode="after")
	def _validate_mode_constraints(self) -> "DecisionPolicyConfig":
		if self.model_aggregation == ModelAggregationMode.CHAMPION_CHALLENGER and len(self.models) >= 1:
			champions = [m for m in self.models if m.role == ModelRole.CHAMPION]
			if len(champions) != 1:
				raise ValueError(
					"CHAMPION_CHALLENGER mode requires exactly one model with role='CHAMPION'."
				)
		return self
