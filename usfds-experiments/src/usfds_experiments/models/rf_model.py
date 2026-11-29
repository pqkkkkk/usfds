"""Random Forest model adapter ported from ccfd-models/random_forest.py."""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Dict

import joblib
import numpy as np
import polars as pl
from sklearn.ensemble import RandomForestClassifier

from usfds_experiments.data import extract_binary_labels
from usfds_experiments.models.base import DatasetSchema, ExperimentPrediction, register_model
from usfds_experiments.models.preprocessing import (
	TabularExperimentPreprocessor,
	extract_positive_proba,
)


class RandomForestAdapter:
	name = "random_forest"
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

		raw_cw = hyperparameters.get("class_weight", "auto")
		if raw_cw == "auto":
			class_weight = "balanced" if imbalance_ratio > 2.0 else None
		elif str(raw_cw).lower() in {"none", "null"}:
			class_weight = None
		else:
			class_weight = raw_cw

		n_estimators = int(hyperparameters.get("n_estimators", 100))
		if smoke:
			n_estimators = min(n_estimators, 10)

		raw_depth = hyperparameters.get("max_depth", 15)
		max_depth = None if raw_depth is None or str(raw_depth).lower() in {"none", "null"} else int(raw_depth)

		model = RandomForestClassifier(
			n_estimators=n_estimators,
			max_depth=max_depth,
			min_samples_split=int(hyperparameters.get("min_samples_split", 2)),
			min_samples_leaf=int(hyperparameters.get("min_samples_leaf", 1)),
			class_weight=class_weight,
			random_state=seed,
			n_jobs=int(hyperparameters.get("n_jobs", -1)),
		)

		t0_train = time.perf_counter()
		model.fit(X_train, y_train)
		train_time = time.perf_counter() - t0_train

		val_prob = extract_positive_proba(model, X_val)

		t0_eval = time.perf_counter()
		test_prob = extract_positive_proba(model, X_test)
		eval_time = time.perf_counter() - t0_eval
		infer_latency_ms = (eval_time / len(test_prob)) * 1000.0 if len(test_prob) > 0 else 0.0

		artifact_dir.mkdir(parents=True, exist_ok=True)
		joblib.dump(model, artifact_dir / "random_forest_model.joblib")
		joblib.dump(preprocessor, artifact_dir / "preprocessor.joblib")

		return ExperimentPrediction(
			val_prob=val_prob,
			test_prob=test_prob,
			train_time_sec=train_time,
			infer_latency_ms=infer_latency_ms,
			extra_meta={
				"feature_count": preprocessor.feature_dim_,
				"class_weight": class_weight,
			},
		)


register_model(RandomForestAdapter())
