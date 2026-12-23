import io
import json
from uuid import uuid4

import joblib
import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression

from usfds_core.domain.schemas.decision_policy import (
	AllowRulePolicyConfig,
	BlacklistEntrySnapshot,
	DecisionModelEntry,
	DecisionPolicyConfig,
	HybridDecisionMode,
	MajorityVotingConfig,
	Matrix2DConfig,
	ModelAggregationMode,
	ModelRole,
	RuleAstOnlyConfig,
	UnifiedRiskScoreConfig,
)
from usfds_core.domain.schemas.inference_payload import (
	ActiveRuleSnapshot,
	BatchInferencePayload,
	InferenceModelSpec,
)
from usfds_core.services.inference.decision_engine import DecisionEngine
from usfds_core.services.inference.executor import BatchInferenceExecutor
from usfds_core.storage.in_memory_storage import InMemoryFileStorage


def test_layer1_model_aggregation_policies_m1_to_m5():
	m_xgb = uuid4()
	m_lstm = uuid4()
	m_rf = uuid4()
	models = [
		DecisionModelEntry(model_version_id=m_xgb, model_name="xgboost", weight=2.0, threshold=0.40, role=ModelRole.ACTIVE),
		DecisionModelEntry(model_version_id=m_lstm, model_name="lstm", weight=1.0, threshold=0.50, role=ModelRole.ACTIVE),
		DecisionModelEntry(model_version_id=m_rf, model_name="random_forest", weight=1.0, threshold=0.35, role=ModelRole.ACTIVE),
	]
	raw_scores = {
		str(m_xgb): 0.80,
		str(m_lstm): 0.30,
		str(m_rf): 0.45,
	}

	# M1: Weighted Average = (2*0.8 + 1*0.3 + 1*0.45) / 4 = 0.5875
	r_m1 = DecisionEngine(
		DecisionPolicyConfig(
			model_aggregation=ModelAggregationMode.WEIGHTED_AVERAGE,
			models=models,
		)
	).aggregate_models(raw_scores)
	assert r_m1.ensemble_score == pytest.approx(0.5875, abs=1e-4)
	assert len(r_m1.breakdown) == 3

	# M2: Threshold-Calibrated:
	# xgb: 0.5 + 0.5 * (0.8 - 0.4) / 0.6 = 0.833333...
	# lstm: 0.5 * (0.3 / 0.5) = 0.3
	# rf: 0.5 + 0.5 * (0.45 - 0.35) / 0.65 = 0.576923...
	# avg = (2*0.8333333 + 0.3 + 0.5769231) / 4 = 0.6358974
	r_m2 = DecisionEngine(
		DecisionPolicyConfig(
			model_aggregation=ModelAggregationMode.THRESHOLD_CALIBRATED,
			models=models,
		)
	).aggregate_models(raw_scores)
	assert r_m2.ensemble_score == pytest.approx(0.6359, abs=1e-3)
	assert r_m2.calibrated_scores[str(m_xgb)] == pytest.approx(0.8333, abs=1e-3)
	assert r_m2.calibrated_scores[str(m_lstm)] == pytest.approx(0.3000, abs=1e-4)

	# M3: Max Risk over calibrated scores -> xgb calibrated 0.8333
	r_m3 = DecisionEngine(
		DecisionPolicyConfig(
			model_aggregation=ModelAggregationMode.MAX_RISK,
			models=models,
		)
	).aggregate_models(raw_scores)
	assert r_m3.ensemble_score == pytest.approx(0.8333, abs=1e-3)

	# M4: Majority Voting (xgb >= 0.40, rf >= 0.35 -> 2 of 3)
	r_m4_pass = DecisionEngine(
		DecisionPolicyConfig(
			model_aggregation=ModelAggregationMode.MAJORITY_VOTING,
			models=models,
			majority_voting=MajorityVotingConfig(min_votes=2),
		)
	).aggregate_models(raw_scores)
	assert r_m4_pass.ml_triggered is True
	assert r_m4_pass.ensemble_score == pytest.approx(2.0 / 3.0, abs=1e-4)

	r_m4_fail = DecisionEngine(
		DecisionPolicyConfig(
			model_aggregation=ModelAggregationMode.MAJORITY_VOTING,
			models=models,
			majority_voting=MajorityVotingConfig(min_votes=3),
		)
	).aggregate_models(raw_scores)
	assert r_m4_fail.ml_triggered is False

	# M5: Champion/Challenger -> S_ML equals champion raw score, challengers logged in breakdown
	m5_models = [
		DecisionModelEntry(model_version_id=m_xgb, model_name="xgboost", weight=2.0, threshold=0.40, role=ModelRole.CHAMPION),
		DecisionModelEntry(model_version_id=m_lstm, model_name="lstm", weight=1.0, threshold=0.50, role=ModelRole.CHALLENGER),
		DecisionModelEntry(model_version_id=m_rf, model_name="random_forest", weight=1.0, threshold=0.35, role=ModelRole.CHALLENGER),
	]
	r_m5 = DecisionEngine(
		DecisionPolicyConfig(
			model_aggregation=ModelAggregationMode.CHAMPION_CHALLENGER,
			models=m5_models,
		)
	).aggregate_models(raw_scores)
	assert r_m5.ensemble_score == pytest.approx(0.80, abs=1e-4)
	assert [b["role"] for b in r_m5.breakdown] == ["CHAMPION", "CHALLENGER", "CHALLENGER"]


def test_layer3_hybrid_policies_h1_to_h4_and_watchlist():
	m_id = uuid4()
	models = [DecisionModelEntry(model_version_id=m_id, model_name="xgb", weight=1.0, threshold=0.5, role=ModelRole.CHAMPION)]
	rules = [
		ActiveRuleSnapshot(
			rule_id="r1",
			rule_version_id="rv1",
			rule_code="R-HIGH-AMT",
			rule_name="High Amount",
			action="REJECT",
			risk_weight=40.0,
			condition={">": [{"var": "amount"}, 1000]},
		),
		ActiveRuleSnapshot(
			rule_id="r2",
			rule_version_id="rv2",
			rule_code="R-VEL",
			rule_name="Velocity",
			action="REVIEW",
			risk_weight=25.0,
			condition={">=": [{"var": "tx_count"}, 5]},
		),
		ActiveRuleSnapshot(
			rule_id="r3",
			rule_version_id="rv3",
			rule_code="R-WHITELIST-VIP",
			rule_name="VIP Exempt",
			action="ALLOW",
			risk_weight=0.0,
			condition={"==": [{"var": "vip"}, True]},
		),
		ActiveRuleSnapshot(
			rule_id="r4",
			rule_version_id="rv4",
			rule_code="R-MODEL-ASSIST",
			rule_name="High XGB Score",
			action="REVIEW",
			risk_weight=15.0,
			condition={">=": [{"var": "model.xgb.score"}, 0.7]},
		),
	]
	blacklist = [
		BlacklistEntrySnapshot(entity_type="USER_ID", entity_value="u-black", reason="Confirmed fraud ring"),
	]

	# 1. Blacklist beats ALLOW even when VIP exempt triggers
	eng_h1 = DecisionEngine(
		DecisionPolicyConfig(
			models=models,
			model_aggregation=ModelAggregationMode.WEIGHTED_AVERAGE,
			hybrid_mode=HybridDecisionMode.PRIORITY_WATERFALL,
			use_blacklist=True,
			allow_rule_policy=AllowRulePolicyConfig(allow_ml_extreme_override=True, ml_override_threshold=0.95),
		),
		active_rules=rules,
		blacklist_entries=blacklist,
	)
	res_blk = eng_h1.evaluate_row(
		row_features={"user_id": "u-black", "amount": 50.0, "tx_count": 1, "vip": True},
		raw_row={"user_id": "u-black", "amount": 50.0},
		model_scores_by_id={str(m_id): 0.1},
	)
	assert res_blk.final_action == "REJECT"
	assert res_blk.watchlist_hit is not None
	assert res_blk.watchlist_hit["entity_value"] == "u-black"

	# 2. ALLOW rule exempts R-HIGH-AMT when score < 0.95, but extreme ML >= 0.95 overrides ALLOW -> REVIEW
	res_allow_ok = eng_h1.evaluate_row(
		row_features={"user_id": "u-vip", "amount": 5000.0, "tx_count": 1, "vip": True},
		raw_row={"user_id": "u-vip", "amount": 5000.0},
		model_scores_by_id={str(m_id): 0.40},
	)
	assert res_allow_ok.final_action == "ALLOW"

	res_allow_overridden = eng_h1.evaluate_row(
		row_features={"user_id": "u-vip", "amount": 5000.0, "tx_count": 1, "vip": True},
		raw_row={"user_id": "u-vip", "amount": 5000.0},
		model_scores_by_id={str(m_id): 0.97},
	)
	assert res_allow_overridden.final_action == "REVIEW"

	# 3. H2 weighted_blend: 0.6 * (0.8*100) + 0.4 * (25+15) = 48 + 16 = 64 -> REVIEW [40..75)
	eng_h2_blend = DecisionEngine(
		DecisionPolicyConfig(
			models=models,
			hybrid_mode=HybridDecisionMode.UNIFIED_RISK_SCORE,
			unified_risk=UnifiedRiskScoreConfig(
				formula="weighted_blend",
				alpha=0.6,
				review_threshold=40.0,
				reject_threshold=75.0,
			),
		),
		active_rules=rules,
	)
	res_blend = eng_h2_blend.evaluate_row(
		row_features={"user_id": "u1", "amount": 50.0, "tx_count": 6, "vip": False},
		raw_row={"user_id": "u1", "amount": 50.0},
		model_scores_by_id={str(m_id): 0.8},
	)
	assert res_blend.rule_risk_score == pytest.approx(40.0, abs=1e-4)
	assert res_blend.unified_risk_score == pytest.approx(64.0, abs=1e-4)
	assert res_blend.final_action == "REVIEW"

	# H2 additive_boost: min(100, 0.5*100 + 0.5*40) = 70 vs +10 -> 80 >= 75 REJECT
	eng_h2_boost = DecisionEngine(
		DecisionPolicyConfig(
			models=models,
			hybrid_mode=HybridDecisionMode.UNIFIED_RISK_SCORE,
			unified_risk=UnifiedRiskScoreConfig(
				formula="additive_boost",
				beta=0.5,
				review_threshold=40.0,
				reject_threshold=75.0,
			),
		),
		active_rules=rules,
	)
	res_boost = eng_h2_boost.evaluate_row(
		row_features={"user_id": "u1", "amount": 2000.0, "tx_count": 1, "vip": False},
		raw_row={"user_id": "u1", "amount": 2000.0},
		model_scores_by_id={str(m_id): 0.6},
	)
	# S_ML = 60, rule = R-HIGH-AMT (40) => 60 + 0.5*40 = 80 -> REJECT
	assert res_boost.unified_risk_score == pytest.approx(80.0, abs=1e-4)
	assert res_boost.final_action == "REJECT"

	# 4. H3 2D Matrix: custom (Rule MEDIUM [20..60), ML MEDIUM [0.3..0.7)) -> REJECT
	eng_h3 = DecisionEngine(
		DecisionPolicyConfig(
			models=models,
			hybrid_mode=HybridDecisionMode.MATRIX_2D,
			matrix_2d=Matrix2DConfig(
				matrix={
					"LOW": {"LOW": "ALLOW", "MEDIUM": "ALLOW", "HIGH": "REVIEW"},
					"MEDIUM": {"LOW": "REVIEW", "MEDIUM": "REJECT", "HIGH": "REJECT"},
					"HIGH": {"LOW": "REVIEW", "MEDIUM": "REJECT", "HIGH": "REJECT"},
				}
			),
		),
		active_rules=rules,
	)
	res_h3 = eng_h3.evaluate_row(
		row_features={"user_id": "u1", "amount": 50.0, "tx_count": 6, "vip": False},
		raw_row={"user_id": "u1", "amount": 50.0},
		model_scores_by_id={str(m_id): 0.5},
	)
	assert res_h3.final_action == "REJECT"
	assert res_h3.decision_trace["ml_tier"] == "MEDIUM"
	assert res_h3.decision_trace["rule_tier"] == "MEDIUM"

	# 5. H4 RULE_AST_ONLY: model.<name>.score matched vs no-rule fallback
	eng_h4 = DecisionEngine(
		DecisionPolicyConfig(
			models=models,
			hybrid_mode=HybridDecisionMode.RULE_AST_ONLY,
			rule_ast_only=RuleAstOnlyConfig(fallback_on_no_rule="ML_THRESHOLD", ml_fallback_threshold=0.5),
		),
		active_rules=rules,
	)
	res_h4_rule = eng_h4.evaluate_row(
		row_features={"user_id": "u1", "amount": 10.0, "tx_count": 1, "vip": False},
		raw_row={"user_id": "u1", "amount": 10.0},
		model_scores_by_id={str(m_id): 0.72},
	)
	assert res_h4_rule.final_action == "REVIEW"
	assert "R-MODEL-ASSIST" in res_h4_rule.triggered_rule_codes

	res_h4_fallback = eng_h4.evaluate_row(
		row_features={"user_id": "u1", "amount": 10.0, "tx_count": 1, "vip": False},
		raw_row={"user_id": "u1", "amount": 10.0},
		model_scores_by_id={str(m_id): 0.55},
	)
	assert res_h4_fallback.final_action == "REVIEW"
	assert res_h4_fallback.decision_trace["fallback_applied"] is True


def _save_sklearn_model_bundle(storage: InMemoryFileStorage, base_dir: str, bias_scale: float) -> str:
	X = np.array([[10.0, 1.0], [20.0, 2.0], [5000.0, 9.0], [6000.0, 10.0]])
	y = np.array([0, 0, 1, 1])
	clf = LogisticRegression().fit(X * bias_scale, y)
	buf = io.BytesIO()
	joblib.dump(clf, buf)
	model_uri = f"{base_dir}/model.joblib"
	storage.save_bytes(model_uri, buf.getvalue())
	storage.save_bytes(
		f"{base_dir}/artifact_manifest.json",
		json.dumps({"format": "joblib_sklearn", "non_ml_columns": ["event_id", "user_id", "timestamp"]}).encode("utf-8"),
	)
	return model_uri


def test_multi_model_batch_inference_executor_and_backward_compat():
	storage = InMemoryFileStorage()
	project_id = uuid4()
	m1_id, m2_id = uuid4(), uuid4()

	uri_a = _save_sklearn_model_bundle(storage, "models/m1", 1.0)
	uri_b = _save_sklearn_model_bundle(storage, "models/m2", 0.5)

	raw_df = pd.DataFrame({
		"event_id": ["tx-blk", "tx-low", "tx-high"],
		"user_id": ["bad_user", "good_user", "risky_user"],
		"timestamp": ["2026-12-20T00:00:00Z"] * 3,
		"amount": [15.0, 12.0, 5500.0],
		"velocity": [1.0, 1.0, 9.0],
	})
	pq_buf = io.BytesIO()
	raw_df.to_parquet(pq_buf, index=False)
	storage.save_bytes("inputs/batch.parquet", pq_buf.getvalue())

	policy = DecisionPolicyConfig(
		model_aggregation=ModelAggregationMode.THRESHOLD_CALIBRATED,
		hybrid_mode=HybridDecisionMode.UNIFIED_RISK_SCORE,
		unified_risk=UnifiedRiskScoreConfig(formula="weighted_blend", alpha=0.7, review_threshold=35.0, reject_threshold=70.0),
		use_blacklist=True,
		models=[
			DecisionModelEntry(model_version_id=m1_id, model_name="logreg_a", weight=1.0, threshold=0.5, role=ModelRole.CHAMPION),
			DecisionModelEntry(model_version_id=m2_id, model_name="logreg_b", weight=1.0, threshold=0.5, role=ModelRole.ACTIVE),
		],
	)
	multi_payload = BatchInferencePayload(
		job_id=uuid4(),
		project_id=project_id,
		model_version_id=m1_id,
		model_artifact_uri=uri_a,
		input_path="inputs/batch.parquet",
		output_storage_path="outputs/multi/predictions.parquet",
		non_ml_columns=["event_id", "user_id", "timestamp"],
		models=[
			InferenceModelSpec(
				model_version_id=m1_id,
				model_name="logreg_a",
				model_artifact_uri=uri_a,
				non_ml_columns=["event_id", "user_id", "timestamp"],
				decision_threshold=0.5,
				weight=1.0,
				role="CHAMPION",
			),
			InferenceModelSpec(
				model_version_id=m2_id,
				model_name="logreg_b",
				model_artifact_uri=uri_b,
				non_ml_columns=["event_id", "user_id", "timestamp"],
				decision_threshold=0.5,
				weight=1.0,
				role="ACTIVE",
			),
		],
		decision_policy=policy.model_dump(mode="json"),
		blacklist_entries=[
			BlacklistEntrySnapshot(entity_type="USER_ID", entity_value="bad_user", reason="Blocked account")
		],
		use_rules=True,
		active_rules=[
			ActiveRuleSnapshot(
				rule_id="r-xgb",
				rule_version_id="rv-xgb",
				rule_code="R-HIGH-ML",
				rule_name="High Model A Score",
				action="REVIEW",
				risk_weight=30.0,
				condition={">=": [{"var": "model.logreg_a.score"}, 0.7]},
			)
		],
	)

	res_multi = BatchInferenceExecutor(file_storage=storage).run(multi_payload)
	assert res_multi.is_success is True, res_multi.error_message
	out_df = pd.read_parquet(io.BytesIO(storage.read_bytes("outputs/multi/predictions.parquet")))
	for col in (
		"model_score",
		"final_action",
		"model_scores_breakdown",
		"rule_risk_score",
		"unified_risk_score",
		"watchlist_hit",
		"decision_trace",
	):
		assert col in out_df.columns
	assert out_df.loc[out_df["event_id"] == "tx-blk", "final_action"].iloc[0] == "REJECT"
	assert out_df.loc[out_df["event_id"] == "tx-high", "final_action"].iloc[0] in ("REVIEW", "REJECT")
	breakdown_high = json.loads(out_df.loc[out_df["event_id"] == "tx-high", "model_scores_breakdown"].iloc[0])
	assert len(breakdown_high) == 2

	# Legacy single-model job without decision_policy behaves identically to BR-DT-07
	legacy_payload = BatchInferencePayload(
		job_id=uuid4(),
		project_id=project_id,
		model_version_id=m1_id,
		model_artifact_uri=uri_a,
		input_path="inputs/batch.parquet",
		output_storage_path="outputs/legacy/predictions.parquet",
		non_ml_columns=["event_id", "user_id", "timestamp"],
		decision_threshold=0.5,
		use_rules=False,
	)
	res_legacy = BatchInferenceExecutor(file_storage=storage).run(legacy_payload)
	assert res_legacy.is_success is True, res_legacy.error_message
	leg_df = pd.read_parquet(io.BytesIO(storage.read_bytes("outputs/legacy/predictions.parquet")))
	assert leg_df.loc[leg_df["event_id"] == "tx-high", "final_action"].iloc[0] == "REVIEW"
	assert leg_df.loc[leg_df["event_id"] == "tx-low", "final_action"].iloc[0] == "ALLOW"


def _dump_bytes(obj) -> bytes:
	buf = io.BytesIO()
	joblib.dump(obj, buf)
	return buf.getvalue()


class _StubFeatureEngineer:
	def __init__(self, col_name: str):
		self.col_name = col_name

	def transform(self, df: pd.DataFrame) -> pd.DataFrame:
		out = df.copy()
		out[self.col_name] = 1.0
		return out


def test_decision_engine_edge_guards_and_fe_cache_isolation(tmp_path):
	# 1. NaN probability is rejected cleanly (never clamped to 1.0)
	m_id = uuid4()
	engine = DecisionEngine(
		DecisionPolicyConfig(
			models=[DecisionModelEntry(model_version_id=m_id, model_name="xgb", weight=1.0, threshold=0.5)]
		)
	)
	with pytest.raises(ValueError, match="Non-finite"):
		engine.aggregate_models({str(m_id): float("nan")})

	# 2. Duplicate model_name without alias deduplicates named_scores keys
	m2_id = uuid4()
	dup_engine = DecisionEngine(
		DecisionPolicyConfig(
			models=[
				DecisionModelEntry(model_version_id=m_id, model_name="xgb", weight=1.0, threshold=0.5),
				DecisionModelEntry(model_version_id=m2_id, model_name="xgb", weight=1.0, threshold=0.5),
			]
		)
	)
	dup_res = dup_engine.aggregate_models({str(m_id): 0.8, str(m2_id): 0.2})
	assert dup_res.named_scores["xgb"]["score"] == pytest.approx(0.8)
	assert dup_res.named_scores["xgb_2"]["score"] == pytest.approx(0.2)

	# 3. M=0 (Rule-only + Blacklist) works cleanly under H2
	zero_engine = DecisionEngine(
		DecisionPolicyConfig(
			models=[],
			hybrid_mode=HybridDecisionMode.UNIFIED_RISK_SCORE,
			unified_risk=UnifiedRiskScoreConfig(formula="weighted_blend", alpha=0.5, review_threshold=20.0, reject_threshold=60.0),
		),
		active_rules=[
			ActiveRuleSnapshot(
				rule_id="r0",
				rule_version_id="rv0",
				rule_code="R-RULE-ONLY",
				rule_name="Amount Rule",
				action="REVIEW",
				risk_weight=50.0,
				condition={">": [{"var": "amount"}, 100]},
			)
		],
		blacklist_entries=[BlacklistEntrySnapshot(entity_type="USER_ID", entity_value="blk_u", reason="Bad")],
	)
	# (1 - 0.5) * 50 = 25 -> >= 20 -> REVIEW
	r_normal = zero_engine.evaluate_row({"event_id": "e1", "user_id": "ok_u", "amount": 500}, {"amount": 500}, {})
	assert r_normal.final_action == "REVIEW"
	r_blk = zero_engine.evaluate_row({"event_id": "e2", "user_id": "blk_u", "amount": 10}, {"amount": 10}, {})
	assert r_blk.final_action == "REJECT"

	# 4. Two models with fe_artifact_path=None isolate companion fitted_feature_engineers via model_artifact_uri
	storage = InMemoryFileStorage()
	exec_svc = BatchInferenceExecutor(file_storage=storage)
	raw_df = pd.DataFrame([{"event_id": "e1", "user_id": "u1", "timestamp": "2026-10-01T00:00:00Z", "amount": 100.0}])
	fe_cache = {}

	from usfds_core.services.inference.executor import InferenceWorkspace
	ws = InferenceWorkspace("fe_iso_test", base_dir=tmp_path)
	ws.initialize()
	try:
		storage.save_bytes("models/m1/fitted_feature_engineers.joblib", _dump_bytes({"custom": _StubFeatureEngineer("feat_m1")}))
		storage.save_bytes("models/m2/fitted_feature_engineers.joblib", _dump_bytes({"custom": _StubFeatureEngineer("feat_m2")}))
		df1 = exec_svc._prepare_model_fe_dataframe(
			raw_df, {}, None, "models/m1/model.joblib", True, ws, fe_cache
		)
		df2 = exec_svc._prepare_model_fe_dataframe(
			raw_df, {}, None, "models/m2/model.joblib", True, ws, fe_cache
		)
		assert "feat_m1" in df1.columns and "feat_m2" not in df1.columns
		assert "feat_m2" in df2.columns and "feat_m1" not in df2.columns
	finally:
		ws.cleanup()
