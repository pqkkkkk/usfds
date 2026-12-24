"""Acceptance tests for per-run training preprocessing, capabilities, feature ablation & early stopping (ISS-077)."""
import io
import json
from pathlib import Path
from uuid import uuid4

import joblib
import numpy as np
import pandas as pd
import pytest

from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import (
	DatasetPurpose,
	DatasetStatus,
	ExecutionType,
	PipelineStage,
	TrainingReadiness,
	ValidationStatus,
)
from usfds_core.domain.entities.model import Model
from usfds_core.domain.schemas.inference_payload import BatchInferencePayload
from usfds_core.domain.schemas.training_config import (
	TrainingPreprocessingConfig,
	TrainingRunConfig,
)
from usfds_core.domain.schemas.training_payload import TrainingRunPayload, TrainingRunResult
from usfds_core.repositories.in_memory_repos import (
	InMemoryDatasetArtifactRepository,
	InMemoryDatasetRepository,
	InMemoryModelRepository,
	InMemoryModelVersionRepository,
	InMemoryTrainingRunRepository,
)
from usfds_core.services.inference.executor import BatchInferenceExecutor
from usfds_core.services.training.compute_policy import ComputeSelectionPolicy
from usfds_core.services.training.dispatchers.base_dispatcher import ITrainingRunDispatcher
from usfds_core.services.training.executor import TrainingRunExecutor
from usfds_core.services.training.models.builtin_catalog import (
	BUILTIN_MODEL_CATALOG,
	get_builtin_spec,
	resolve_model_training_metadata,
)
from usfds_core.services.training.preprocessing_builder import fit_tabular_preprocessing
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.storage.base_storage import IFileStorage


class _InMemoryFileStorage(IFileStorage):
	def __init__(self) -> None:
		self.files: dict[str, bytes] = {}

	def save_bytes(self, file_path: str, data: bytes) -> str:
		self.files[file_path] = data
		return file_path

	def read_bytes(self, file_path: str) -> bytes:
		if file_path not in self.files:
			raise FileNotFoundError(file_path)
		return self.files[file_path]

	def exists(self, file_path: str) -> bool:
		return file_path in self.files


class _NoOpDispatcher(ITrainingRunDispatcher):
	def __init__(self) -> None:
		self.dispatched: list[TrainingRunPayload] = []

	def dispatch_run(self, payload: TrainingRunPayload) -> None:
		self.dispatched.append(payload)


def _make_feature_engineered_parquet_bytes(n_rows: int = 80, seed: int = 7) -> bytes:
	rng = np.random.default_rng(seed)
	timestamps = pd.date_range("2026-01-01", periods=n_rows, freq="1h")
	y = np.zeros(n_rows, dtype=int)
	# Ensure both classes appear in train core, validation tail, and test split
	y[::5] = 1
	df = pd.DataFrame({
		"event_id": [f"ev_{i}" for i in range(n_rows)],
		"user_id": [f"u_{i % 6}" for i in range(n_rows)],
		"timestamp": timestamps.strftime("%Y-%m-%d %H:%M:%S"),
		"amount": rng.uniform(10.0, 1000.0, size=n_rows) + y * 500.0,
		"feat_num_a": rng.normal(0.0, 1.0, size=n_rows) + y * 1.5,
		"feat_num_b": rng.normal(5.0, 2.0, size=n_rows),
		"feat_num_c": rng.uniform(-50.0, 50.0, size=n_rows),
		"feat_cat_a": np.where(rng.random(n_rows) > 0.4, "online", "pos"),
		"feat_cat_b": [f"c_{i % 5}" for i in range(n_rows)],
		"label": y,
	})
	# Inject missing values & negative outlier to verify imputation + clipping
	df.loc[1, "feat_num_a"] = np.nan
	df.loc[2, "feat_cat_a"] = None
	df.loc[3, "feat_num_c"] = -1e6
	buf = io.BytesIO()
	df.to_parquet(buf, index=False)
	return buf.getvalue()


def test_preprocessing_builder_supports_all_5_groups_and_inference_parity():
	"""ISS-077 / INV-009: 5-group preprocessing fits on train only, applies resampling only to train, and transforms test identically via joblib."""
	rng = np.random.default_rng(42)
	n_train = 60
	n_test = 16
	y_train = np.array([1] * 12 + [0] * (n_train - 12), dtype=int)
	rng.shuffle(y_train)

	train_df = pd.DataFrame({
		"f1": rng.normal(10.0, 2.0, size=n_train) + y_train * 3.0,
		"f2": rng.uniform(-20.0, 100.0, size=n_train),
		"f3": rng.normal(0.0, 5.0, size=n_train),
		"c1": [f"cat_{i % 4}" for i in range(n_train)],
	})
	train_df.loc[0, "f1"] = np.nan
	train_df.loc[1, "f2"] = 999999.0  # outlier in train
	train_df.loc[2, "c1"] = None

	test_df = pd.DataFrame({
		"f1": np.full(n_test, np.nan),
		"f2": np.array([-999999.0] + [25.0] * (n_test - 1)),  # extreme negative outlier in test
		"f3": rng.normal(0.0, 5.0, size=n_test),
		"c1": ["unseen_cat"] + [f"cat_{i % 4}" for i in range(n_test - 1)],
	})

	cfg = TrainingPreprocessingConfig.model_validate({
		"imputation": {"numeric_strategy": "mean", "categorical_strategy": "constant", "categorical_fill_value": "UNK"},
		"outlier_clipping": {"enabled": True, "lower_percentile": 0.05, "upper_percentile": 0.95},
		"scaler": "robust",
		"categorical_encoder": "binary",
		"dim_reduction": {"method": "pca", "n_components": 4},
		"resampling": {"method": "smote", "sampling_strategy": "auto", "random_state": 42},
	})

	preprocessor, X_tr, y_tr_res, summary = fit_tabular_preprocessing(
		train_df,
		y_train,
		num_cols=["f1", "f2", "f3"],
		cat_cols=["c1"],
		config=cfg,
	)

	# Resampling balanced train without altering preprocessor inference behavior
	assert len(X_tr) > n_train
	assert int(np.sum(y_tr_res == 1)) == int(np.sum(y_tr_res == 0))
	assert X_tr.shape[1] == 4
	assert summary["dim_reduction_effective"] == 4
	assert summary["resampling_applied"] == "smote"

	# Joblib round-trip & inference parity on unseen/extreme test data
	buf = io.BytesIO()
	joblib.dump(preprocessor, buf)
	buf.seek(0)
	reloaded = joblib.load(buf)

	X_te = reloaded.transform(test_df)
	assert X_te.shape == (n_test, 4)
	assert np.all(np.isfinite(X_te))

	# Signed log1p handles negative numbers cleanly without NaN and pickling works for select_k_best_mi
	log_cfg = TrainingPreprocessingConfig.model_validate({
		"scaler": "log1p",
		"categorical_encoder": "ordinal",
		"dim_reduction": {"method": "select_k_best_mi", "k_features": 2},
		"resampling": {"method": "random_undersampling", "random_state": 42},
	})
	prep_log, X_log_tr, y_log_res, _ = fit_tabular_preprocessing(
		train_df, y_train, num_cols=["f1", "f2", "f3"], cat_cols=["c1"], config=log_cfg
	)
	assert X_log_tr.shape[1] == 2
	assert len(y_log_res) < n_train
	log_buf = io.BytesIO()
	joblib.dump(prep_log, log_buf)
	log_buf.seek(0)
	X_log_te = joblib.load(log_buf).transform(test_df)
	assert X_log_te.shape == (n_test, 2)
	assert np.all(np.isfinite(X_log_te))


def test_sequence_and_graph_models_reject_resampling():
	"""ISS-077 / P-02: Sequence and graph models forbid resampling while tabular & FFNN allow it."""
	for model_name in ("cnn", "lstm", "gnn_temporal", "gnn_bipartite"):
		caps, _ = resolve_model_training_metadata("BUILTIN", model_name)
		assert caps["supports_resampling"] is False
		assert caps["resampling_disabled_reason"]

	for model_name in ("random_forest", "xgboost", "ffnn"):
		caps, _ = resolve_model_training_metadata("BUILTIN", model_name)
		assert caps["supports_resampling"] is True

	project_id = uuid4()
	dataset_id = uuid4()
	artifact_id = uuid4()

	model_repo = InMemoryModelRepository()
	run_repo = InMemoryTrainingRunRepository()
	version_repo = InMemoryModelVersionRepository()
	dataset_repo = InMemoryDatasetRepository()
	artifact_repo = InMemoryDatasetArtifactRepository()
	storage = _InMemoryFileStorage()

	storage.save_bytes("datasets/train.parquet", _make_feature_engineered_parquet_bytes(40))
	dataset_repo.save(
		Dataset(
			dataset_id=dataset_id,
			user_id=uuid4(),
			project_id=project_id,
			dataset_name="ds_train",
			status=DatasetStatus.ACTIVE,
			dataset_purpose=DatasetPurpose.TRAINING,
			training_readiness=TrainingReadiness.READY,
		)
	)
	artifact_repo.save(
		DatasetArtifact(
			artifact_id=artifact_id,
			dataset_id=dataset_id,
			pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
			storage_path="datasets",
			output_paths={"train": "datasets/train.parquet"},
			validation_status=ValidationStatus.PASSED,
			row_count=40,
		)
	)

	for spec in BUILTIN_MODEL_CATALOG:
		model_repo.save(
			Model(
				model_id=spec.model_id,
				model_name=spec.model_name,
				display_name=spec.display_name,
				execution_type=ExecutionType.BUILTIN,
				default_hyperparameters=dict(spec.default_hyperparameters),
				hyperparameter_schema=dict(spec.hyperparameter_schema),
			)
		)

	dispatcher = _NoOpDispatcher()
	svc = TrainingOrchestrationService(
		dispatcher=dispatcher,
		training_run_repo=run_repo,
		model_version_repo=version_repo,
		model_repo=model_repo,
		dataset_artifact_repo=artifact_repo,
		dataset_repo=dataset_repo,
		file_storage=storage,
		compute_policy=ComputeSelectionPolicy(),
	)

	smote_cfg = TrainingPreprocessingConfig.model_validate({"resampling": {"method": "smote"}})
	for blocked_name in ("cnn", "lstm", "gnn_temporal", "gnn_bipartite"):
		spec = get_builtin_spec(blocked_name)
		assert spec is not None
		with pytest.raises(ValueError, match="Resampling|pos_weight"):
			svc.prepare_and_dispatch(
				TrainingRunConfig(
					model_id=spec.model_id,
					dataset_artifact_id=artifact_id,
					project_id=project_id,
					preprocessing_config=smote_cfg,
				)
			)

	# Allowed for random_forest
	rf_spec = get_builtin_spec("random_forest")
	assert rf_spec is not None
	run = svc.prepare_and_dispatch(
		TrainingRunConfig(
			model_id=rf_spec.model_id,
			dataset_artifact_id=artifact_id,
			project_id=project_id,
			preprocessing_config=smote_cfg,
			selected_features=["amount", "feat_num_a"],
		)
	)
	assert run.preprocessing_config is not None
	assert run.selected_features == ["amount", "feat_num_a"]
	assert dispatcher.dispatched[-1].selected_features == ["amount", "feat_num_a"]


def test_feature_ablation_and_early_stopping_in_training_executor():
	"""ISS-077 / C3: TrainingRunExecutor honors selected_features & val_ratio+early_stopping and scores identically via BatchInferenceExecutor."""
	storage = _InMemoryFileStorage()
	train_bytes = _make_feature_engineered_parquet_bytes(90, seed=11)
	test_bytes = _make_feature_engineered_parquet_bytes(30, seed=22)
	storage.save_bytes("data/train.parquet", train_bytes)
	storage.save_bytes("data/test.parquet", test_bytes)

	prep_cfg = {
		"imputation": {"numeric_strategy": "median", "categorical_strategy": "most_frequent"},
		"outlier_clipping": {"enabled": True, "lower_percentile": 0.02, "upper_percentile": 0.98},
		"scaler": "minmax",
		"categorical_encoder": "ordinal",
		"dim_reduction": {"method": "none"},
		"resampling": {"method": "smote", "random_state": 42},
		"validation": {"val_ratio": 0.2, "early_stopping_patience": 3},
	}
	selected = ["amount", "feat_num_a", "feat_cat_a"]

	# 1. XGBoost tabular run with feature ablation + early stopping
	xgb_run_id = uuid4()
	xgb_model_id = uuid4()
	executor = TrainingRunExecutor(file_storage=storage)
	xgb_result: TrainingRunResult = executor.run(
		TrainingRunPayload(
			run_id=xgb_run_id,
			model_id=xgb_model_id,
			model_name="xgboost",
			execution_type="BUILTIN",
			train_storage_path="data/train.parquet",
			test_storage_path="data/test.parquet",
			target_column="label",
			hyperparameters={"n_estimators": 30, "max_depth": 3, "learning_rate": 0.1},
			preprocessing_config=prep_cfg,
			selected_features=selected,
		)
	)
	assert xgb_result.is_success, xgb_result.error_message
	assert xgb_result.artifact_uri is not None
	assert xgb_result.metrics.get("preprocessing_summary", {}).get("selected_features") == selected
	assert xgb_result.metrics.get("preprocessing_summary", {}).get("early_stopping_used") is True

	# Inference parity: BatchInferenceExecutor loads preprocessor.joblib and selects only `selected`
	inf_exec = BatchInferenceExecutor(file_storage=storage)
	inf_res = inf_exec.run(
		BatchInferencePayload(
			job_id=uuid4(),
			project_id=uuid4(),
			model_version_id=uuid4(),
			input_path="data/test.parquet",
			output_storage_path="out/xgb_preds.parquet",
			model_artifact_uri=xgb_result.artifact_uri,
			use_rules=False,
		)
	)
	assert inf_res.is_success, inf_res.error_message
	assert inf_res.total_records == 30

	# 2. FFNN frame model run (if torch is available in env)
	try:
		import torch  # noqa: F401
		has_torch = True
	except ImportError:
		has_torch = False

	if has_torch:
		ffnn_run_id = uuid4()
		ffnn_model_id = uuid4()
		ffnn_result = executor.run(
			TrainingRunPayload(
				run_id=ffnn_run_id,
				model_id=ffnn_model_id,
				model_name="ffnn",
				execution_type="BUILTIN",
				train_storage_path="data/train.parquet",
				test_storage_path="data/test.parquet",
				target_column="label",
				hyperparameters={"hidden_dims": "16,8", "epochs": 8, "batch_size": 16, "activation": "gelu"},
				preprocessing_config=prep_cfg,
				selected_features=selected,
			)
		)
		assert ffnn_result.is_success, ffnn_result.error_message
		assert ffnn_result.artifact_uri is not None

		ffnn_inf_res = inf_exec.run(
			BatchInferencePayload(
				job_id=uuid4(),
				project_id=uuid4(),
				model_version_id=uuid4(),
				input_path="data/test.parquet",
				output_storage_path="out/ffnn_preds.parquet",
				model_artifact_uri=ffnn_result.artifact_uri,
				use_rules=False,
			)
		)
		assert ffnn_inf_res.is_success, ffnn_inf_res.error_message
		assert ffnn_inf_res.total_records == 30
