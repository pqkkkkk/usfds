"""Layer 1 pluggable Multi-Model Aggregation Policies (M1..M5) — zero pandas, zero DB."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import math
from typing import Any, Dict, List

from usfds_core.domain.schemas.decision_policy import (
	DecisionModelEntry,
	DecisionPolicyConfig,
	ModelAggregationMode,
	ModelRole,
	sanitize_model_var_key,
)


def calibrate_threshold_score(prob: float, threshold: float) -> float:
	"""Piecewise linear normalization mapping `threshold` -> 0.50 (clamping bounds cleanly)."""
	prob_f = float(prob)
	thresh_f = float(threshold)
	if not math.isfinite(prob_f) or not math.isfinite(thresh_f):
		raise ValueError("Model probability and threshold must be finite floats.")
	p = max(0.0, min(1.0, prob_f))
	theta = max(1e-6, min(1.0 - 1e-6, thresh_f))
	if p >= theta:
		return max(0.0, min(1.0, 0.5 + 0.5 * ((p - theta) / (1.0 - theta))))
	return max(0.0, min(1.0, 0.5 * (p / theta)))


@dataclass
class ModelAggregationResult:
	"""Result of Layer 1 multi-model aggregation for a single transaction row."""

	ensemble_score: float
	effective_threshold: float
	ml_triggered: bool
	has_model: bool
	raw_scores: Dict[str, float] = field(default_factory=dict)
	calibrated_scores: Dict[str, float] = field(default_factory=dict)
	named_scores: Dict[str, Dict[str, float]] = field(default_factory=dict)
	breakdown: List[Dict[str, Any]] = field(default_factory=list)


class IModelAggregationPolicy(ABC):
	"""Strategy interface for Layer 1 multi-model aggregation (`P-02`)."""

	mode: ModelAggregationMode

	@abstractmethod
	def aggregate(
		self,
		policy: DecisionPolicyConfig,
		scores_by_id: Dict[str, float],
	) -> ModelAggregationResult:
		"""Combine per-model probabilities into a single ensemble risk score in [0, 1]."""


def _build_entries_snapshot(
	policy: DecisionPolicyConfig,
	scores_by_id: Dict[str, float],
) -> tuple[list[dict[str, Any]], dict[str, float], dict[str, float], dict[str, dict[str, float]]]:
	entries: List[DecisionModelEntry] = policy.models
	active_total_weight = sum(m.weight for m in entries if m.role != ModelRole.CHALLENGER)
	if active_total_weight <= 0.0:
		active_total_weight = sum(m.weight for m in entries) or 1.0

	breakdown: List[Dict[str, Any]] = []
	raw_map: Dict[str, float] = {}
	cal_map: Dict[str, float] = {}
	named_map: Dict[str, Dict[str, float]] = {}

	for idx, entry in enumerate(entries):
		mid_str = str(entry.model_version_id)
		raw_input = float(scores_by_id.get(mid_str, 0.0))
		if not math.isfinite(raw_input):
			raise ValueError(f"Non-finite score for model_version_id '{mid_str}'.")
		raw_val = max(0.0, min(1.0, raw_input))
		theta = entry.threshold if entry.threshold is not None else 0.5
		cal_val = calibrate_threshold_score(raw_val, theta)
		triggered = raw_val >= theta
		norm_w = (entry.weight / active_total_weight) if entry.role != ModelRole.CHALLENGER else 0.0
		var_key = sanitize_model_var_key(entry.alias or entry.model_name, fallback=f"model_{idx + 1}")
		if var_key in named_map:
			var_key = f"{var_key}_{idx + 1}"
		role_str = entry.role.value if hasattr(entry.role, "value") else str(entry.role)

		raw_map[mid_str] = raw_val
		cal_map[mid_str] = cal_val
		named_map[var_key] = {
			"score": round(raw_val, 6),
			"calibrated_score": round(cal_val, 6),
		}
		breakdown.append(
			{
				"model_version_id": mid_str,
				"model_name": entry.alias or entry.model_name or mid_str[:8],
				"var_key": var_key,
				"role": role_str,
				"weight": round(float(entry.weight), 4),
				"normalized_weight": round(norm_w, 6),
				"threshold": round(float(theta), 6),
				"raw_score": round(raw_val, 6),
				"calibrated_score": round(cal_val, 6),
				"triggered": bool(triggered),
			}
		)

	return breakdown, raw_map, cal_map, named_map


class WeightedAveragePolicy(IModelAggregationPolicy):
	mode = ModelAggregationMode.WEIGHTED_AVERAGE

	def aggregate(
		self,
		policy: DecisionPolicyConfig,
		scores_by_id: Dict[str, float],
	) -> ModelAggregationResult:
		if not policy.models:
			return ModelAggregationResult(0.0, 0.5, False, False)
		breakdown, raw_map, cal_map, named_map = _build_entries_snapshot(policy, scores_by_id)
		scoring_items = [b for b in breakdown if b["role"] != ModelRole.CHALLENGER.value] or breakdown
		w_sum = sum(b["weight"] for b in scoring_items) or 1.0
		score = sum(b["raw_score"] * b["weight"] for b in scoring_items) / w_sum
		if policy.ml_decision_threshold is not None:
			eff_threshold = float(policy.ml_decision_threshold)
		elif len(scoring_items) == 1:
			eff_threshold = float(scoring_items[0]["threshold"])
		else:
			eff_threshold = sum(b["threshold"] * b["weight"] for b in scoring_items) / w_sum
		return ModelAggregationResult(
			ensemble_score=max(0.0, min(1.0, score)),
			effective_threshold=eff_threshold,
			ml_triggered=score >= eff_threshold,
			has_model=True,
			raw_scores=raw_map,
			calibrated_scores=cal_map,
			named_scores=named_map,
			breakdown=breakdown,
		)


class ThresholdCalibratedPolicy(IModelAggregationPolicy):
	mode = ModelAggregationMode.THRESHOLD_CALIBRATED

	def aggregate(
		self,
		policy: DecisionPolicyConfig,
		scores_by_id: Dict[str, float],
	) -> ModelAggregationResult:
		if not policy.models:
			return ModelAggregationResult(0.0, 0.5, False, False)
		breakdown, raw_map, cal_map, named_map = _build_entries_snapshot(policy, scores_by_id)
		scoring_items = [b for b in breakdown if b["role"] != ModelRole.CHALLENGER.value] or breakdown
		w_sum = sum(b["weight"] for b in scoring_items) or 1.0
		score = sum(b["calibrated_score"] * b["weight"] for b in scoring_items) / w_sum
		eff_threshold = float(policy.ml_decision_threshold if policy.ml_decision_threshold is not None else 0.5)
		return ModelAggregationResult(
			ensemble_score=max(0.0, min(1.0, score)),
			effective_threshold=eff_threshold,
			ml_triggered=score >= eff_threshold,
			has_model=True,
			raw_scores=raw_map,
			calibrated_scores=cal_map,
			named_scores=named_map,
			breakdown=breakdown,
		)


class MaxRiskPolicy(IModelAggregationPolicy):
	mode = ModelAggregationMode.MAX_RISK

	def aggregate(
		self,
		policy: DecisionPolicyConfig,
		scores_by_id: Dict[str, float],
	) -> ModelAggregationResult:
		if not policy.models:
			return ModelAggregationResult(0.0, 0.5, False, False)
		breakdown, raw_map, cal_map, named_map = _build_entries_snapshot(policy, scores_by_id)
		scoring_items = [b for b in breakdown if b["role"] != ModelRole.CHALLENGER.value] or breakdown
		score = max(b["calibrated_score"] for b in scoring_items)
		eff_threshold = float(policy.ml_decision_threshold if policy.ml_decision_threshold is not None else 0.5)
		return ModelAggregationResult(
			ensemble_score=max(0.0, min(1.0, score)),
			effective_threshold=eff_threshold,
			ml_triggered=score >= eff_threshold,
			has_model=True,
			raw_scores=raw_map,
			calibrated_scores=cal_map,
			named_scores=named_map,
			breakdown=breakdown,
		)


class MajorityVotingPolicy(IModelAggregationPolicy):
	mode = ModelAggregationMode.MAJORITY_VOTING

	def aggregate(
		self,
		policy: DecisionPolicyConfig,
		scores_by_id: Dict[str, float],
	) -> ModelAggregationResult:
		if not policy.models:
			return ModelAggregationResult(0.0, 0.5, False, False)
		breakdown, raw_map, cal_map, named_map = _build_entries_snapshot(policy, scores_by_id)
		scoring_items = [b for b in breakdown if b["role"] != ModelRole.CHALLENGER.value] or breakdown
		votes = sum(1 for b in scoring_items if b["triggered"])
		total_voters = max(1, len(scoring_items))
		vote_ratio = votes / total_voters
		mv = policy.majority_voting
		if mv.min_votes is not None:
			required_votes = min(total_voters, int(mv.min_votes))
			eff_threshold = required_votes / total_voters
			ml_triggered = votes >= required_votes
		else:
			eff_threshold = float(mv.quorum_ratio)
			ml_triggered = vote_ratio >= eff_threshold
		return ModelAggregationResult(
			ensemble_score=max(0.0, min(1.0, vote_ratio)),
			effective_threshold=eff_threshold,
			ml_triggered=ml_triggered,
			has_model=True,
			raw_scores=raw_map,
			calibrated_scores=cal_map,
			named_scores=named_map,
			breakdown=breakdown,
		)


class ChampionChallengerPolicy(IModelAggregationPolicy):
	mode = ModelAggregationMode.CHAMPION_CHALLENGER

	def aggregate(
		self,
		policy: DecisionPolicyConfig,
		scores_by_id: Dict[str, float],
	) -> ModelAggregationResult:
		if not policy.models:
			return ModelAggregationResult(0.0, 0.5, False, False)
		breakdown, raw_map, cal_map, named_map = _build_entries_snapshot(policy, scores_by_id)
		champion = next((b for b in breakdown if b["role"] == ModelRole.CHAMPION.value), breakdown[0])
		score = float(champion["raw_score"])
		eff_threshold = float(
			policy.ml_decision_threshold
			if policy.ml_decision_threshold is not None
			else champion["threshold"]
		)
		return ModelAggregationResult(
			ensemble_score=max(0.0, min(1.0, score)),
			effective_threshold=eff_threshold,
			ml_triggered=score >= eff_threshold,
			has_model=True,
			raw_scores=raw_map,
			calibrated_scores=cal_map,
			named_scores=named_map,
			breakdown=breakdown,
		)


MODEL_AGGREGATION_REGISTRY: Dict[ModelAggregationMode, IModelAggregationPolicy] = {
	ModelAggregationMode.WEIGHTED_AVERAGE: WeightedAveragePolicy(),
	ModelAggregationMode.THRESHOLD_CALIBRATED: ThresholdCalibratedPolicy(),
	ModelAggregationMode.MAX_RISK: MaxRiskPolicy(),
	ModelAggregationMode.MAJORITY_VOTING: MajorityVotingPolicy(),
	ModelAggregationMode.CHAMPION_CHALLENGER: ChampionChallengerPolicy(),
}


def get_model_aggregation_policy(mode: ModelAggregationMode) -> IModelAggregationPolicy:
	"""Resolve registered Layer 1 aggregation policy implementation."""
	policy = MODEL_AGGREGATION_REGISTRY.get(mode)
	if policy is None:
		raise ValueError(f"Unsupported model aggregation mode: {mode}")
	return policy
