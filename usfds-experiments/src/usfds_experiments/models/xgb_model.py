"""XGBoost model adapter ported from ccfd-models/xgboost.py (sys.path hack removed, val early stopping added)."""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Dict

import joblib
import numpy as np
import polars as pl
from xgboost import XGBClassifier

from usfds_experiments.data import extract_binary_labels
from usfds_experiments.models.base import DatasetSchema, ExperimentPrediction, register_model
from usfds_experiments.models.preprocessing import (
	TabularExperimentPreprocessor,
	extract_positive_proba,
)


class XGBoostAdapter:
	name = "xgboost"
	required_roles: frozenset[str] = frozenset()

	def run_experiment(
		self,
		train_file: Path,
		val_file: Path,
		test_file: Path,
		artifact_dir: Path,
		schema: DatasetSchema,
		hyperparameters: Dict[str, Any],
		device: str,
		seed: int,
		smoke: bool = False,
	) -> ExperimentPrediction:
		train_df = pl.read_parquet(train_file)
		val_df = pl.read_parquet(val_file)
		test_df = pl.read_parquet(test_file)

		y_train = extract_binary_labels(train_df[schema.target_col])
		y_val = extract_binary_labels(val_df[schema.target_col])
		if len(np.unique(y_train)) < 2:
			raise ValueError("XGBoostAdapter requires at least 2 classes in y_train.")

		preprocessor = TabularExperimentPreprocessor(
			schema=schema,
			scale_numeric=False,
			cat_encoding="ordinal",
		)
		X_train = preprocessor.fit_transform(train_df)
		X_val = preprocessor.transform(val_df)
		X_test = preprocessor.transform(test_df)

		n_pos = int(np.sum(y_train == 1))
		n_neg = int(np.sum(y_train == 0))
		imbalance_ratio = (n_neg / n_pos) if n_pos > 0 else 1.0

		raw_spw = hyperparameters.get("scale_pos_weight", "auto")
		if str(raw_spw).lower() == "auto":
			scale_pos_weight = float(imbalance_ratio)
		else:
			scale_pos_weight = float(raw_spw)

		n_estimators = int(hyperparameters.get("n_estimators", 200))
		if smoke:
			n_estimators = min(n_estimators, 10)

		early_stopping = int(hyperparameters.get("early_stopping_rounds", 20))
		use_early_stopping = early_stopping > 0 and len(np.unique(y_val)) > 1 and not smoke

		xgb_device = "cuda" if device == "cuda" else "cpu"
		model = XGBClassifier(
			n_estimators=n_estimators,
			max_depth=int(hyperparameters.get("max_depth", 6)),
			learning_rate=float(hyperparameters.get("learning_rate", 0.1)),
			subsample=float(hyperparameters.get("subsample", 0.8)),
			colsample_bytree=float(hyperparameters.get("colsample_bytree", 0.8)),
			scale_pos_weight=scale_pos_weight,
			random_state=seed,
			n_jobs=int(hyperparameters.get("n_jobs", -1)),
			eval_metric="logloss",
			tree_method="hist",
			device=xgb_device,
			early_stopping_rounds=early_stopping if use_early_stopping else None,
		)

		t0_train = time.perf_counter()
		if use_early_stopping:
			model.fit(X_train, y_train, eval_set=[(X_val, y_val)], verbose=False)
		else:
			model.fit(X_train, y_train, verbose=False)
		train_time = time.perf_counter() - t0_train

		val_prob = extract_positive_proba(model, X_val)

		t0_eval = time.perf_counter()
		test_prob = extract_positive_proba(model, X_test)
		eval_time = time.perf_counter() - t0_eval
		infer_latency_ms = (eval_time / len(test_prob)) * 1000.0 if len(test_prob) > 0 else 0.0

		artifact_dir.mkdir(parents=True, exist_ok=True)
		model.save_model(str(artifact_dir / "xgboost_model.json"))
		joblib.dump(preprocessor, artifact_dir / "preprocessor.joblib")

		return ExperimentPrediction(
			val_prob=val_prob,
			test_prob=test_prob,
			train_time_sec=train_time,
			infer_latency_ms=infer_latency_ms,
			extra_meta={
				"feature_count": preprocessor.feature_dim_,
				"scale_pos_weight": round(scale_pos_weight, 4),
				"best_iteration": getattr(model, "best_iteration", None),
			},
		)


register_model(XGBoostAdapter())
