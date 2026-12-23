"""Layer 3 pluggable Hybrid Decision Policies (H1..H4), EntityBlacklist pre-screener & ALLOW gate (0 pandas, 0 DB)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from usfds_core.domain.schemas.decision_policy import (
	BlacklistEntrySnapshot,
	DecisionActionLiteral,
	DecisionPolicyConfig,
	HybridDecisionMode,
)
from usfds_core.domain.schemas.preprocessing_config import SystemColumn
from usfds_core.domain.schemas.system_metadata import resolve_canonical_column
from usfds_core.services.inference.decision_engine.model_aggregation import ModelAggregationResult

_ENTITY_TYPE_CANONICAL_LOOKUP: Dict[str, tuple[str, tuple[str, ...]]] = {
	"USER_ID": (SystemColumn.USER_ID.value, ("user_id", "customer_id", "account_id")),
	"CARD_ID": ("card_id", ("card_id", "card_token", "card_number", "pan", "card_hash", "cc_num", "card1")),
	"DEVICE_ID": ("device_id", ("device_id", "device", "device_hash", "device_fingerprint", "id_30", "id_31")),
	"IP_ADDRESS": ("ip_address", ("ip_address", "ip", "ip_addr", "client_ip", "source_ip")),
	"MERCHANT_ID": ("merchant", ("merchant_id", "merchant", "merch_name", "merchant_name")),
}


class BlacklistPreScreener:
	"""Pre-indexed lookup over ACTIVE EntityBlacklist snapshot (`INV-010`)."""

	def __init__(self, entries: Sequence[BlacklistEntrySnapshot] = ()):
		self._by_type: Dict[str, Dict[str, str]] = {}
		for entry in entries:
			etype = str(entry.entity_type or "").strip().upper()
			eval_norm = str(entry.entity_value or "").strip()
			if etype and eval_norm:
				self._by_type.setdefault(etype, {})[eval_norm] = entry.reason or ""

	@property
	def enabled(self) -> bool:
		return bool(self._by_type)

	def check_row(self, row_features: Dict[str, Any]) -> Optional[Dict[str, str]]:
		"""Return hit metadata `{entity_type, entity_value, reason}` if any blacklist entity matches."""
		if not self._by_type or not row_features:
			return None
		cols = list(row_features.keys())
		for etype, values_map in self._by_type.items():
			candidate_values: List[str] = []
			canonical_key, aliases = _ENTITY_TYPE_CANONICAL_LOOKUP.get(etype, (etype.lower(), (etype.lower(),)))
			resolved = resolve_canonical_column(cols, canonical_key, extra_aliases=aliases)
			if resolved and row_features.get(resolved) is not None:
				val = str(row_features[resolved]).strip()
				if val:
					candidate_values.append(val)
			for cand_key in aliases:
				if cand_key in row_features and row_features[cand_key] is not None:
					val = str(row_features[cand_key]).strip()
					if val and val not in candidate_values:
						candidate_values.append(val)
				else:
					# Case-insensitive fallback match on row keys
					low_cand = cand_key.lower()
					for existing_key in cols:
						if str(existing_key).lower() == low_cand and row_features[existing_key] is not None:
							val = str(row_features[existing_key]).strip()
							if val and val not in candidate_values:
								candidate_values.append(val)
			for val in candidate_values:
				if val in values_map:
					return {
						"entity_type": etype,
						"entity_value": val,
						"reason": values_map[val],
					}
		return None


@dataclass
class HybridEvaluationInput:
	"""Normalized per-row inputs passed into Layer 3 Hybrid Policy."""

	ml_result: ModelAggregationResult
	rule_action: str
	rule_risk_score: float
	triggered_rule_codes: List[str]
	allow_rule_codes: List[str]
	non_allow_triggered: List[Dict[str, Any]]
	unified_risk_score: Optional[float] = None


@dataclass
class HybridDecisionOutput:
	"""Output of Layer 3 Hybrid Policy before writing trace columns."""

	final_action: DecisionActionLiteral
	unified_risk_score: Optional[float] = None
	trace_details: Dict[str, Any] = field(default_factory=dict)


class IHybridDecisionPolicy(ABC):
	"""Strategy interface for Layer 3 hybrid fusion (`P-02`)."""

	mode: HybridDecisionMode

	@abstractmethod
	def decide(
		self,
		policy: DecisionPolicyConfig,
		data: HybridEvaluationInput,
	) -> HybridDecisionOutput:
		"""Produce `ALLOW`, `REVIEW`, or `REJECT` from ML aggregation and triggered rules."""


class PriorityWaterfallPolicy(IHybridDecisionPolicy):
	"""H1: Classic BR-DT-07 extended (`Rule REJECT > Rule REVIEW or ML >= threshold > ALLOW`)."""

	mode = HybridDecisionMode.PRIORITY_WATERFALL

	def decide(
		self,
		policy: DecisionPolicyConfig,
		data: HybridEvaluationInput,
	) -> HybridDecisionOutput:
		ml = data.ml_result
		if data.rule_action == "REJECT":
			action: DecisionActionLiteral = "REJECT"
			reason = "Rule REJECT triggered"
		elif data.rule_action == "REVIEW" or (ml.has_model and ml.ml_triggered):
			action = "REVIEW"
			reason = (
				"Rule REVIEW triggered"
				if data.rule_action == "REVIEW"
				else f"Ensemble ML score {ml.ensemble_score:.4f} >= threshold {ml.effective_threshold:.4f}"
			)
		else:
			action = "ALLOW"
			reason = "No high-risk rule or ML trigger"
		return HybridDecisionOutput(
			final_action=action,
			unified_risk_score=None,
			trace_details={"reason": reason},
		)


class UnifiedRiskScorePolicy(IHybridDecisionPolicy):
	"""H2: Combines S_ML (0..100) and S_Rule (0..100) via `weighted_blend` or `additive_boost`."""

	mode = HybridDecisionMode.UNIFIED_RISK_SCORE

	def decide(
		self,
		policy: DecisionPolicyConfig,
		data: HybridEvaluationInput,
	) -> HybridDecisionOutput:
		ur = policy.unified_risk
		s_ml_100 = (data.ml_result.ensemble_score * 100.0) if data.ml_result.has_model else 0.0
		s_rule = min(100.0, max(0.0, float(data.rule_risk_score)))
		if ur.formula == "additive_boost":
			unified = min(100.0, max(0.0, s_ml_100 + ur.beta * s_rule))
		else:
			alpha = ur.alpha if data.ml_result.has_model else 0.0
			unified = min(100.0, max(0.0, alpha * s_ml_100 + (1.0 - alpha) * s_rule))

		if unified >= ur.reject_threshold:
			action: DecisionActionLiteral = "REJECT"
		elif unified >= ur.review_threshold:
			action = "REVIEW"
		else:
			action = "ALLOW"

		return HybridDecisionOutput(
			final_action=action,
			unified_risk_score=round(unified, 4),
			trace_details={
				"formula": ur.formula,
				"s_ml_100": round(s_ml_100, 4),
				"s_rule": round(s_rule, 4),
				"review_threshold": ur.review_threshold,
				"reject_threshold": ur.reject_threshold,
			},
		)


class Matrix2DPolicy(IHybridDecisionPolicy):
	"""H3: Maps (ML Tier x Rule Tier) through configurable 3x3 matrix."""

	mode = HybridDecisionMode.MATRIX_2D

	@staticmethod
	def _tier(val: float, low_max: float, high_min: float) -> str:
		if val < low_max:
			return "LOW"
		if val >= high_min:
			return "HIGH"
		return "MEDIUM"

	def decide(
		self,
		policy: DecisionPolicyConfig,
		data: HybridEvaluationInput,
	) -> HybridDecisionOutput:
		cfg = policy.matrix_2d
		ml_val = data.ml_result.ensemble_score if data.ml_result.has_model else 0.0
		ml_tier = self._tier(ml_val, cfg.ml_low_max, cfg.ml_high_min)
		rule_tier = self._tier(float(data.rule_risk_score), cfg.rule_low_max, cfg.rule_high_min)
		action = cfg.matrix[rule_tier][ml_tier]
		return HybridDecisionOutput(
			final_action=action,
			unified_risk_score=None,
			trace_details={
				"ml_tier": ml_tier,
				"rule_tier": rule_tier,
				"ml_score": round(ml_val, 6),
				"rule_risk_score": round(float(data.rule_risk_score), 4),
			},
		)


class RuleAstOnlyPolicy(IHybridDecisionPolicy):
	"""H4: Rules evaluate full context including `model.*`; fallback applies when zero rules trigger."""

	mode = HybridDecisionMode.RULE_AST_ONLY

	def decide(
		self,
		policy: DecisionPolicyConfig,
		data: HybridEvaluationInput,
	) -> HybridDecisionOutput:
		cfg = policy.rule_ast_only
		if data.non_allow_triggered:
			action: DecisionActionLiteral = "REJECT" if data.rule_action == "REJECT" else "REVIEW"
			return HybridDecisionOutput(
				final_action=action,
				unified_risk_score=None,
				trace_details={"fallback_applied": False, "reason": "Matched JsonLogic AST rule"},
			)

		if cfg.fallback_on_no_rule == "ML_THRESHOLD" and data.ml_result.has_model:
			triggered = data.ml_result.ensemble_score >= cfg.ml_fallback_threshold
			return HybridDecisionOutput(
				final_action="REVIEW" if triggered else "ALLOW",
				unified_risk_score=None,
				trace_details={
					"fallback_applied": True,
					"fallback_mode": "ML_THRESHOLD",
					"ml_fallback_threshold": cfg.ml_fallback_threshold,
				},
			)

		return HybridDecisionOutput(
			final_action="ALLOW",
			unified_risk_score=None,
			trace_details={"fallback_applied": True, "fallback_mode": "ALLOW"},
		)


HYBRID_DECISION_REGISTRY: Dict[HybridDecisionMode, IHybridDecisionPolicy] = {
	HybridDecisionMode.PRIORITY_WATERFALL: PriorityWaterfallPolicy(),
	HybridDecisionMode.UNIFIED_RISK_SCORE: UnifiedRiskScorePolicy(),
	HybridDecisionMode.MATRIX_2D: Matrix2DPolicy(),
	HybridDecisionMode.RULE_AST_ONLY: RuleAstOnlyPolicy(),
}


def get_hybrid_decision_policy(mode: HybridDecisionMode) -> IHybridDecisionPolicy:
	"""Resolve registered Layer 3 hybrid fusion policy implementation."""
	policy = HYBRID_DECISION_REGISTRY.get(mode)
	if policy is None:
		raise ValueError(f"Unsupported hybrid decision mode: {mode}")
	return policy


def apply_allow_rule_exemption(
	policy: DecisionPolicyConfig,
	candidate: HybridDecisionOutput,
	data: HybridEvaluationInput,
) -> HybridDecisionOutput:
	"""Apply RuleAction.ALLOW exemption unless extreme ML probability override applies."""
	if not data.allow_rule_codes or candidate.final_action == "ALLOW":
		return candidate
	allow_cfg = policy.allow_rule_policy
	ml = data.ml_result
	if allow_cfg.allow_ml_extreme_override and ml.has_model and ml.ensemble_score >= allow_cfg.ml_override_threshold:
		return HybridDecisionOutput(
			final_action="REVIEW",
			unified_risk_score=candidate.unified_risk_score,
			trace_details={
				**candidate.trace_details,
				"allow_rule_codes": data.allow_rule_codes,
				"allow_overridden_by_ml": True,
				"ml_override_threshold": allow_cfg.ml_override_threshold,
			},
		)
	return HybridDecisionOutput(
		final_action="ALLOW",
		unified_risk_score=candidate.unified_risk_score,
		trace_details={
			**candidate.trace_details,
			"allow_rule_codes": data.allow_rule_codes,
			"exempted_by_allow_rule": True,
		},
	)
