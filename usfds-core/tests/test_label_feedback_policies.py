"""M1 acceptance tests: Pluggable label-feedback policies & Hard ML Gates (P-01, P-02, ISS-070)."""
from dataclasses import dataclass

import pytest

from usfds_core.domain.entities.enums import ValidationStatus
from usfds_core.domain.entities.feedback import FeedbackPolicyConfig
from usfds_core.services.feedback.policies import (
	READINESS_POLICY_REGISTRY,
	UNFLAGGED_POLICY_REGISTRY,
	FeedbackStats,
	IReadinessGatePolicy,
	IUnflaggedLabelPolicy,
	PolicyParamSpec,
	ReadinessDecision,
	evaluate_readiness,
)


def _healthy_stats(**overrides) -> FeedbackStats:
	defaults = dict(
		has_completed_detection_job=True,
		validation_status=ValidationStatus.PASSED,
		total_raw_rows=100,
		verified_fraud_count=8,
		verified_legit_count=4,
		open_case_count=1,
		flagged_unsent_count=0,
		allow_matured_count=40,
		allow_unmatured_count=0,
		fallback_labeled_count=0,
		total_labeled_rows=52,
		positive_count=8,
		negative_count=44,
	)
	defaults.update(overrides)
	return FeedbackStats(**defaults)


def test_pluggable_feedback_policies_registry_and_evaluation():
	"""ISS-070 / P-01 / P-02: Evaluate built-in policies, Hard ML Gates, and dynamic custom policy registration."""
	unflagged_keys = {d.policy_key for d in UNFLAGGED_POLICY_REGISTRY.list_descriptors()}
	readiness_keys = {d.policy_key for d in READINESS_POLICY_REGISTRY.list_descriptors()}
	assert unflagged_keys >= {
		"assume_legit_after_maturity",
		"verified_only",
		"dataset_fallback_only",
	}
	assert readiness_keys >= {
		"threshold_ratio",
		"strict_all_resolved",
		"verified_count_only",
	}

	# 1. Validate unflagged policy parameters dynamically
	assume_policy = UNFLAGGED_POLICY_REGISTRY.get("assume_legit_after_maturity")
	normalized = assume_policy.validate_params({"maturity_days": 7, "maturity_reference": "tx_timestamp"})
	assert normalized == {"maturity_days": 7, "maturity_reference": "tx_timestamp"}
	with pytest.raises(ValueError):
		assume_policy.validate_params({"maturity_days": -1})
	with pytest.raises(ValueError):
		assume_policy.validate_params({"maturity_reference": "invalid_ref"})

	assert UNFLAGGED_POLICY_REGISTRY.get("verified_only").validate_params({}) == {}
	assert UNFLAGGED_POLICY_REGISTRY.get("dataset_fallback_only").validate_params({}) == {}

	# 2. Hard ML Gates block readiness regardless of readiness policy
	base_cfg = FeedbackPolicyConfig(
		readiness_policy="verified_count_only",
		readiness_params={"min_verified_cases": 1},
		min_labeled_rows=20,
		min_positive_samples=1,
		min_negative_samples=1,
	)
	assert evaluate_readiness(_healthy_stats(has_completed_detection_job=False), base_cfg).is_ready is False
	assert evaluate_readiness(_healthy_stats(validation_status=ValidationStatus.FAILED), base_cfg).is_ready is False
	assert evaluate_readiness(_healthy_stats(total_labeled_rows=10), base_cfg).is_ready is False
	assert evaluate_readiness(_healthy_stats(positive_count=0), base_cfg).is_ready is False
	assert evaluate_readiness(_healthy_stats(negative_count=0), base_cfg).is_ready is False

	# 3. Evaluate all 3 built-in readiness policies
	# threshold_ratio: verified=12, flagged_total=12+1=13 => ratio=0.923 >= 0.8
	ratio_cfg = FeedbackPolicyConfig(
		readiness_policy="threshold_ratio",
		readiness_params={"min_verified_cases": 5, "min_resolution_ratio": 0.8},
	)
	assert evaluate_readiness(_healthy_stats(), ratio_cfg).is_ready is True

	# Unsent or open cases lowering resolution ratio below 0.8 -> not ready
	low_ratio = evaluate_readiness(
		_healthy_stats(verified_fraud_count=2, verified_legit_count=2, open_case_count=3, flagged_unsent_count=3),
		ratio_cfg,
	)
	assert low_ratio.hard_gate_passed is True
	assert low_ratio.policy_passed is False
	assert low_ratio.is_ready is False
	assert low_ratio.failed_reasons

	# strict_all_resolved requires open_case_count == 0 AND flagged_unsent_count == 0
	strict_cfg = FeedbackPolicyConfig(readiness_policy="strict_all_resolved", readiness_params={})
	assert evaluate_readiness(_healthy_stats(open_case_count=1, flagged_unsent_count=0), strict_cfg).is_ready is False
	assert evaluate_readiness(_healthy_stats(open_case_count=0, flagged_unsent_count=1), strict_cfg).is_ready is False
	assert evaluate_readiness(_healthy_stats(open_case_count=0, flagged_unsent_count=0), strict_cfg).is_ready is True

	# verified_count_only ignores open/unsent counts once verified >= min_verified_cases
	vco_cfg = FeedbackPolicyConfig(readiness_policy="verified_count_only", readiness_params={"min_verified_cases": 10})
	assert evaluate_readiness(_healthy_stats(open_case_count=5, flagged_unsent_count=5), vco_cfg).is_ready is True
	assert evaluate_readiness(_healthy_stats(verified_fraud_count=2, verified_legit_count=2), vco_cfg).is_ready is False

	# 4. Pluggable custom policy works through the same registry & evaluate_readiness without modifying call sites
	@dataclass(frozen=True)
	class _CustomUnflaggedPolicy(IUnflaggedLabelPolicy):
		policy_key: str = "test_custom_unflagged"
		display_name: str = "Custom Unflagged"
		description: str = "Test custom unflagged policy"
		params_schema: tuple[PolicyParamSpec, ...] = ()

		def validate_params(self, params: dict) -> dict:
			return {}

	@dataclass(frozen=True)
	class _CustomReadinessPolicy(IReadinessGatePolicy):
		policy_key: str = "test_custom_readiness"
		display_name: str = "Custom Readiness"
		description: str = "Requires min fraud ratio"
		params_schema: tuple[PolicyParamSpec, ...] = (
			PolicyParamSpec(name="min_fraud_cases", label="Min fraud", param_type="integer", default=5, min_value=1),
		)

		def validate_params(self, params: dict) -> dict:
			return {"min_fraud_cases": int(params.get("min_fraud_cases", 5))}

		def evaluate(self, stats: FeedbackStats, params: dict) -> ReadinessDecision:
			norm = self.validate_params(params)
			ok = stats.verified_fraud_count >= norm["min_fraud_cases"]
			reasons = [] if ok else [f"Cần tối thiểu {norm['min_fraud_cases']} case gian lận xác nhận."]
			return ReadinessDecision(is_ready=ok, hard_gate_passed=True, policy_passed=ok, failed_reasons=reasons)

	UNFLAGGED_POLICY_REGISTRY.register(_CustomUnflaggedPolicy())
	READINESS_POLICY_REGISTRY.register(_CustomReadinessPolicy())
	try:
		assert "test_custom_unflagged" in {d.policy_key for d in UNFLAGGED_POLICY_REGISTRY.list_descriptors()}
		assert "test_custom_readiness" in {d.policy_key for d in READINESS_POLICY_REGISTRY.list_descriptors()}
		custom_cfg = FeedbackPolicyConfig(
			unflagged_policy="test_custom_unflagged",
			readiness_policy="test_custom_readiness",
			readiness_params={"min_fraud_cases": 10},
		)
		assert evaluate_readiness(_healthy_stats(verified_fraud_count=8), custom_cfg).is_ready is False
		assert evaluate_readiness(_healthy_stats(verified_fraud_count=10), custom_cfg).is_ready is True
	finally:
		UNFLAGGED_POLICY_REGISTRY.unregister("test_custom_unflagged")
		READINESS_POLICY_REGISTRY.unregister("test_custom_readiness")
