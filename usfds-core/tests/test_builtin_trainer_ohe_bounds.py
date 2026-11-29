"""Acceptance tests for ISS-061: Bounded OneHotEncoder, float32 output, and datetime exclusion."""

from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from usfds_core.domain.schemas.preprocessing_config import (
	CategoricalEncoderType,
	PreprocessingConfig,
	ScalerType,
	TransformationConfig,
)
from usfds_core.services.preprocessing.pipeline_builder import PreprocessingPipelineBuilder
from usfds_core.services.training.models.builtin_trainer import RandomForestTrainer, XGBoostTrainer
from usfds_core.services.training.workspace import TrainingRunWorkspace


def test_builtin_trainer_bounds_high_cardinality_ohe_to_float32(tmp_path: Path):
	"""ISS-061: BuiltinModelTrainer bounds high-cardinality OHE to max_categories (default 32 / override), casts to float32, and sanitizes XGBoost column names."""
	rng = np.random.default_rng(42)
	n_train = 1200
	n_test = 100
	total = n_train + n_test

	# >1000 unique string values plus XGBoost-hostile bracket/angle-bracket characters
	card_bins = [f"bin_{i}" for i in range(total)]
	card_bins[0] = "bin_[0]<a]"
	card_bins[1] = "bin_[0]<a]"
	card_bins[2] = "bin_[1]<b]"
	card_bins[3] = "bin_[1]<b]"
	# Repeat a few categories heavily so they land in top categories (including hostile chars)
	for i in range(4, 40):
		card_bins[i] = "hot_[x]<y]" if i % 2 == 0 else "hot_[z]<w]"

	df = pd.DataFrame(
		{
			"event_id": [f"e_{i}" for i in range(total)],
			"user_id": [f"u_{i % 50}" for i in range(total)],
			"timestamp": pd.date_range("2026-01-01", periods=total, freq="min"),
			"amount": rng.uniform(10.0, 5000.0, size=total),
			"card_bin": card_bins,
			"label": (np.arange(total) % 4 == 0).astype(int),
		}
	)
	train_df = df.iloc[:n_train].reset_index(drop=True)
	eval_df = df.iloc[n_train:].reset_index(drop=True)

	# 1. Default max_categories=32 and float32 dtype on _fit_and_transform_features
	rf_trainer = RandomForestTrainer()
	preprocessor, X_tr_df, X_ev_df = rf_trainer._fit_and_transform_features(
		train_df.drop(columns=["label"]),
		eval_df.drop(columns=["label"]),
	)
	assert X_tr_df.shape[1] <= 1 + 32, f"Expected bounded feature matrix <= 33 cols, got {X_tr_df.shape[1]}"
	assert X_ev_df.shape[1] == X_tr_df.shape[1]
	assert all(dtype == np.float32 for dtype in X_tr_df.dtypes), f"Expected float32 dtypes, got {set(X_tr_df.dtypes)}"
	assert all(dtype == np.float32 for dtype in X_ev_df.dtypes), f"Expected float32 dtypes, got {set(X_ev_df.dtypes)}"
	for col in X_tr_df.columns:
		assert "[" not in col and "]" not in col and "<" not in col, f"Unsanitized column name: {col}"

	# Verify OneHotEncoder inside preprocessor has max_categories=32
	cat_pipe = preprocessor.named_transformers_["cat"]
	ohe = cat_pipe.named_steps["ohe"]
	assert ohe.max_categories == 32

	# 2. Full train() with XGBoost & RandomForest + max_categories override via hyperparameters
	for algo_name, trainer_cls, extra_hp in [
		("xgboost", XGBoostTrainer, {"n_estimators": 5, "max_depth": 2, "max_categories": 12}),
		("random_forest", RandomForestTrainer, {"n_estimators": 5, "max_depth": 2, "max_categories": 10}),
	]:
		ws = TrainingRunWorkspace(run_id=f"run_{algo_name}", base_dir=tmp_path / algo_name)
		ws.initialize()
		try:
			train_df.to_parquet(ws.train_data_path, index=False)
			eval_df.to_parquet(ws.test_data_path, index=False)

			trainer = trainer_cls()
			metrics = trainer.train(
				workspace=ws,
				target_column="label",
				hyperparameters=extra_hp,
			)
			assert "accuracy" in metrics
			saved_prep = joblib.load(ws.model_dir / "preprocessor.joblib")
			saved_ohe = saved_prep.named_transformers_["cat"].named_steps["ohe"]
			assert saved_ohe.max_categories == extra_hp["max_categories"]
			saved_model = joblib.load(ws.model_dir / "model.joblib")
			assert saved_model.n_features_in_ <= 1 + extra_hp["max_categories"]
		finally:
			ws.cleanup()


def test_pipeline_builder_bounds_ohe_and_excludes_datetime_columns():
	"""ISS-061: PreprocessingPipelineBuilder bounds OHE max_categories, excludes datetime64 columns, and preserves 'cat_encoder' name."""
	n_rows = 200
	df = pd.DataFrame(
		{
			"event_id": [f"tx_{i}" for i in range(n_rows)],
			"amount": np.linspace(1.0, 200.0, n_rows),
			"event_ts": pd.date_range("2026-01-01", periods=n_rows, freq="h"),
			"high_card_cat": [f"cat_{i}" for i in range(n_rows)],
			"label": [i % 2 for i in range(n_rows)],
		}
	)

	# Default config (max_categories=32) with auto-detected columns
	config = PreprocessingConfig(
		transformation=TransformationConfig(
			scaler=ScalerType.STANDARD,
			categorical_encoder=CategoricalEncoderType.ONE_HOT,
		)
	)
	pipeline = PreprocessingPipelineBuilder.build(config, sample_df=df)
	col_tf = pipeline.named_steps["data_transformation"]
	transformer_map = {name: (trans, cols) for name, trans, cols in col_tf.transformers}

	assert "cat_encoder" in transformer_map, "Transformer name 'cat_encoder' must be preserved"
	ohe, cat_cols = transformer_map["cat_encoder"]
	assert "event_ts" not in cat_cols, "datetime64 column must be excluded from cat_encoder"
	assert "high_card_cat" in cat_cols
	assert ohe.max_categories == 32
	assert ohe.dtype == np.float32

	X_out = pipeline.fit_transform(df)
	assert X_out.shape[0] == n_rows
	assert X_out.shape[1] <= 1 + 32

	# Explicit override max_categories=8 and explicit datetime column passed in categorical_columns is also filtered out
	config_override = PreprocessingConfig(
		transformation=TransformationConfig(
			numeric_columns=["amount"],
			categorical_columns=["high_card_cat", "event_ts"],
			scaler=ScalerType.STANDARD,
			categorical_encoder=CategoricalEncoderType.ONE_HOT,
			max_categories=8,
		)
	)
	pipeline_override = PreprocessingPipelineBuilder.build(config_override, sample_df=df)
	col_tf_ov = pipeline_override.named_steps["data_transformation"]
	ov_map = {name: (trans, cols) for name, trans, cols in col_tf_ov.transformers}
	ohe_ov, cat_cols_ov = ov_map["cat_encoder"]
	assert "event_ts" not in cat_cols_ov
	assert ohe_ov.max_categories == 8
	X_ov = pipeline_override.fit_transform(df)
	assert X_ov.shape[1] <= 1 + 8


def test_builtin_trainer_handles_null_categoricals_and_xgb_collision_inference_roundtrip(tmp_path: Path):
	"""ISS-061 regression: None/pd.NA categoricals & colliding XGBoost-hostile category names train and infer via both joblib and xgboost_json."""
	from usfds_core.services.inference.executor import load_model_by_format, run_feature_transformations

	n_train = 80
	n_test = 20
	cats = ["a[1]", "a<1]", "a]1]", "a_1_", None]
	str_cats = ["x1", pd.NA, "x2", "x3", "x1"]

	df_train = pd.DataFrame(
		{
			"event_id": [f"tr_{i}" for i in range(n_train)],
			"amount": np.linspace(10.0, 800.0, n_train),
			"is_high": pd.Series([True, False, pd.NA, True] * (n_train // 4), dtype="boolean"),
			"cat_obj": pd.Series([cats[i % len(cats)] for i in range(n_train)], dtype="object"),
			"cat_str": pd.Series([str_cats[i % len(str_cats)] for i in range(n_train)], dtype="string"),
			"label": [i % 2 for i in range(n_train)],
		}
	)
	df_test = pd.DataFrame(
		{
			"event_id": [f"te_{i}" for i in range(n_test)],
			"amount": np.linspace(20.0, 600.0, n_test),
			"is_high": pd.Series([False, pd.NA, True, False] * (n_test // 4), dtype="boolean"),
			"cat_obj": pd.Series(["a[1]", None, "unseen<val>", "a<1]"] * (n_test // 4), dtype="object"),
			"cat_str": pd.Series([pd.NA, "x2", "brand_new", "x1"] * (n_test // 4), dtype="string"),
			"label": [i % 2 for i in range(n_test)],
		}
	)

	ws = TrainingRunWorkspace(run_id="run_null_cat_roundtrip", base_dir=tmp_path)
	ws.initialize()
	try:
		df_train.to_parquet(ws.train_data_path, index=False)
		df_test.to_parquet(ws.test_data_path, index=False)

		trainer = XGBoostTrainer()
		metrics = trainer.train(ws, target_column="label", hyperparameters={"n_estimators": 5, "max_depth": 2})
		assert "accuracy" in metrics

		preprocessor = joblib.load(ws.model_dir / "preprocessor.joblib")
		model_joblib = load_model_by_format(ws.model_dir / "model.joblib", "joblib")
		model_json = load_model_by_format(ws.model_dir / "model.json", "xgboost_json")

		# Sanitized feature names must be unique and free of XGBoost-hostile chars
		feat_names = list(model_joblib.feature_names_in_)
		assert len(feat_names) == len(set(feat_names))
		assert all("[" not in c and "]" not in c and "<" not in c for c in feat_names)

		unlabeled = df_test.drop(columns=["label"])
		X_inf_joblib = run_feature_transformations(unlabeled, None, preprocessor, model_joblib)
		X_inf_json = run_feature_transformations(unlabeled, None, preprocessor, model_json)

		probs_joblib = model_joblib.predict_proba(X_inf_joblib)[:, 1]
		probs_json = model_json.predict_proba(X_inf_json)[:, 1]
		assert probs_joblib.shape == (n_test,)
		assert np.allclose(probs_joblib, probs_json, atol=1e-5)
	finally:
		ws.cleanup()

