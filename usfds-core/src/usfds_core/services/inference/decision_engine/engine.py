"""Pluggable 3-layer DecisionEngine orchestrator (zero pandas, zero DB — INV-005, INV-016)."""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from usfds_core.domain.schemas.decision_policy import (
	BlacklistEntrySnapshot,
	DecisionActionLiteral,
	DecisionPolicyConfig,
)
from usfds_core.domain.schemas.inference_payload import ActiveRuleSnapshot
from usfds_core.services.inference.decision_engine.hybrid_policies import (
	BlacklistPreScreener,
	HybridDecisionOutput,
	HybridEvaluationInput,
	apply_allow_rule_exemption,
	get_hybrid_decision_policy,
)
from usfds_core.services.inference.decision_engine.model_aggregation import (
	ModelAggregationResult,
	get_model_aggregation_policy,
)
from usfds_core.services.rule_engine.executor import JsonLogicEvaluator, RuleExecutor


@dataclass
class RowDecisionResult:
	"""Complete per-transaction evaluation output from the 3-layer DecisionEngine."""

	final_action: DecisionActionLiteral
	rule_action: str
	model_score: float
	model_scores_breakdown: List[Dict[str, Any]]
	rule_risk_score: float
	unified_risk_score: Optional[float]
	watchlist_hit: Optional[Dict[str, str]]
	triggered_rule_codes: List[str]
	triggered_rule_details: List[Dict[str, Any]]
	decision_trace: Dict[str, Any] = field(default_factory=dict)


class DecisionEngine:
	"""Evaluates Blacklist -> Layer 1 Multi-Model -> Layer 2 Rules -> Layer 3 Hybrid Decision."""

	def __init__(
		self,
		policy: DecisionPolicyConfig,
		active_rules: Sequence[ActiveRuleSnapshot] = (),
		blacklist_entries: Sequence[BlacklistEntrySnapshot] = (),
	):
		self.policy = policy
		self.active_rules = list(active_rules)
		self.model_aggregator = get_model_aggregation_policy(policy.model_aggregation)
		self.hybrid_policy = get_hybrid_decision_policy(policy.hybrid_mode)
		self.blacklist_screener = BlacklistPreScreener(
			blacklist_entries if policy.use_blacklist else ()
		)

	def aggregate_models(self, model_scores_by_id: Dict[str, float]) -> ModelAggregationResult:
		"""Run Layer 1 model aggregation cleanly without rules/blacklist context."""
		return self.model_aggregator.aggregate(self.policy, model_scores_by_id)

	def evaluate_row(
		self,
		row_features: Dict[str, Any],
		raw_row: Dict[str, Any],
		model_scores_by_id: Dict[str, float],
		tx_id: Optional[str] = None,
	) -> RowDecisionResult:
		"""Evaluate one transaction row through all Decision Engine layers."""
		ml_result = self.aggregate_models(model_scores_by_id)

		watchlist_hit: Optional[Dict[str, str]] = None
		if self.policy.use_blacklist and self.blacklist_screener.enabled:
			combined_lookup = {**raw_row, **row_features}
			watchlist_hit = self.blacklist_screener.check_row(combined_lookup)

		model_ctx: Dict[str, Any] = {
			"score": round(ml_result.ensemble_score, 6),
			"fraud_probability": round(ml_result.ensemble_score, 6),
			"ensemble_score": round(ml_result.ensemble_score, 6),
			**ml_result.named_scores,
		}
		eval_payload: Dict[str, Any] = {
			**row_features,
			"transaction_id": tx_id or str(row_features.get("event_id") or ""),
			"model_score": round(ml_result.ensemble_score, 6),
			"raw": raw_row,
			"raw_features": raw_row,
			"mapped": row_features,
			"mapped_features": row_features,
			"enriched": row_features,
			"enriched_features": row_features,
			"model": model_ctx,
		}

		triggered_codes: List[str] = []
		triggered_details: List[Dict[str, Any]] = []
		non_allow_triggered: List[Dict[str, Any]] = []
		allow_rule_codes: List[str] = []
		highest_rule_action = "ALLOW"
		raw_weight_sum = 0.0

		if self.policy.use_rules and self.active_rules:
			for rule in self.active_rules:
				try:
					matched = bool(JsonLogicEvaluator.evaluate(rule.condition, eval_payload))
				except Exception:
					matched = False
				if not matched:
					continue

				r_act = str(rule.action).upper()
				r_weight = max(0.0, float(getattr(rule, "risk_weight", 25.0) or 0.0))
				triggered_codes.append(rule.rule_code)
				clauses = RuleExecutor._extract_matched_clauses(rule.condition, eval_payload)
				if not clauses:
					clauses = [f"{rule.rule_code} condition matched"]

				detail = {
					"rule_id": rule.rule_id,
					"rule_version_id": rule.rule_version_id,
					"version_number": rule.version_number,
					"rule_code": rule.rule_code,
					"rule_name": rule.rule_name,
					"action": r_act,
					"risk_weight": r_weight,
					"trigger_reason": " AND ".join(clauses),
					"matched_clauses": clauses,
				}
				triggered_details.append(detail)
				if r_act == "ALLOW":
					allow_rule_codes.append(rule.rule_code)
				else:
					non_allow_triggered.append(detail)
					raw_weight_sum += r_weight
					if r_act == "REJECT":
						highest_rule_action = "REJECT"
					elif r_act == "REVIEW" and highest_rule_action != "REJECT":
						highest_rule_action = "REVIEW"

		rule_risk_score = min(100.0, raw_weight_sum)

		if watchlist_hit is not None:
			hybrid_out = HybridDecisionOutput(
				final_action="REJECT",
				unified_risk_score=100.0
				if self.policy.hybrid_mode.value == "UNIFIED_RISK_SCORE"
				else None,
				trace_details={
					"blacklist_override": True,
					"reason": f"Matched EntityBlacklist ({watchlist_hit['entity_type']}={watchlist_hit['entity_value']})",
				},
			)
		else:
			hybrid_in = HybridEvaluationInput(
				ml_result=ml_result,
				rule_action=highest_rule_action,
				rule_risk_score=rule_risk_score,
				triggered_rule_codes=triggered_codes,
				allow_rule_codes=allow_rule_codes,
				non_allow_triggered=non_allow_triggered,
			)
			raw_hybrid = self.hybrid_policy.decide(self.policy, hybrid_in)
			hybrid_out = apply_allow_rule_exemption(self.policy, raw_hybrid, hybrid_in)

		trace: Dict[str, Any] = {
			"model_aggregation": self.policy.model_aggregation.value,
			"hybrid_mode": self.policy.hybrid_mode.value,
			"ensemble_score": round(ml_result.ensemble_score, 6),
			"effective_threshold": round(ml_result.effective_threshold, 6),
			"rule_risk_score": round(rule_risk_score, 4),
			"unified_risk_score": hybrid_out.unified_risk_score,
			"watchlist_hit": watchlist_hit,
			"final_action": hybrid_out.final_action,
			**hybrid_out.trace_details,
		}

		return RowDecisionResult(
			final_action=hybrid_out.final_action,
			rule_action=highest_rule_action,
			model_score=round(ml_result.ensemble_score, 6),
			model_scores_breakdown=ml_result.breakdown,
			rule_risk_score=round(rule_risk_score, 4),
			unified_risk_score=hybrid_out.unified_risk_score,
			watchlist_hit=watchlist_hit,
			triggered_rule_codes=triggered_codes,
			triggered_rule_details=triggered_details,
			decision_trace=trace,
		)
