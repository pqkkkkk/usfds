"""ISS-068: deep-learning built-in trainers ported from usfds-experiments (frame_model_joblib contract)."""
import io
import json
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

import joblib
import numpy as np
import pandas as pd
import pytest

from usfds_core.domain.schemas.training_payload import TrainingRunPayload
from usfds_core.services.training.executor import TrainingRunExecutor
from usfds_core.services.training.models.trainer_factory import ModelTrainerFactory
from usfds_core.services.training.workspace import TrainingRunWorkspace
from usfds_core.storage.base_storage import IFileStorage

pytest.importorskip("torch")


class InMemoryStorage(IFileStorage):
	def __init__(self):
		self.files = {}

	def save_bytes(self, file_path: str, data: bytes) -> str:
		self.files[file_path] = data
		return file_path

	def read_bytes(self, file_path: str) -> bytes:
		if file_path not in self.files:
			raise FileNotFoundError(file_path)
		return self.files[file_path]

	def exists(self, file_path: str) -> bool:
		return file_path in self.files


def make_fe_frame(n_rows: int, n_users: int = 8, seed: int = 0, start: str = "2026-01-01") -> pd.DataFrame:
	"""Synthetic FEATURE_ENGINEERED frame keeping identifiers (INV-009)."""
	rng = np.random.default_rng(seed)
	users = rng.integers(0, n_users, size=n_rows)
	ts = pd.Timestamp(start) + pd.to_timedelta(np.sort(rng.integers(0, 60 * 24 * 3600, size=n_rows)), unit="s")
	amount = rng.gamma(2.0, 50.0, size=n_rows)
	label = (amount > np.quantile(amount, 0.8)).astype(int)
	return pd.DataFrame({
		"event_id": [f"e{seed}_{i}" for i in range(n_rows)],
		"user_id": [f"u{u}" for u in users],
		"timestamp": ts,
		"amount": amount,
		"merchant": rng.choice(["m1", "m2", "m3"], size=n_rows),
		"country": rng.choice(["VN", "US"], size=n_rows),
		"f1": rng.normal(size=n_rows),
		"is_fraud": label,
	})


def _to_parquet_bytes(df: pd.DataFrame) -> bytes:
	buf = io.BytesIO()
	df.to_parquet(buf, index=False)
	return buf.getvalue()


def run_builtin(model_name: str, train_df: pd.DataFrame, test_df: pd.DataFrame, hyperparameters=None):
	storage = InMemoryStorage()
	storage.save_bytes("datasets/fe/train.parquet", _to_parquet_bytes(train_df))
	storage.save_bytes("datasets/fe/test.parquet", _to_parquet_bytes(test_df))
	payload = TrainingRunPayload(
		run_id=uuid4(),
		model_id=uuid4(),
		model_name=model_name,
		execution_type="BUILTIN",
		train_storage_path="datasets/fe/train.parquet",
		test_storage_path="datasets/fe/test.parquet",
		target_column="is_fraud",
		hyperparameters=hyperparameters or {"epochs": 2, "batch_size": 32},
	)
	result = TrainingRunExecutor(file_storage=storage).run(payload)
	return storage, payload, result


def load_frame_model(storage: InMemoryStorage, artifact_uri: str):
	return joblib.load(io.BytesIO(storage.read_bytes(artifact_uri)))


def test_ffnn_builtin_writes_frame_model_artifact_and_metrics():
	train_df = make_fe_frame(160, seed=1)
	test_df = make_fe_frame(40, seed=2, start="2026-03-15")

	storage, payload, result = run_builtin("ffnn", train_df, test_df)

	assert result.is_success, result.error_message
	assert result.framework == "pytorch"
	run_prefix = f"models/{payload.model_id}/runs/{payload.run_id}"
	assert result.artifact_uri == f"{run_prefix}/model.joblib"
	manifest = json.loads(storage.read_bytes(f"{run_prefix}/artifact_manifest.json"))
	assert manifest["artifact_format"] == "frame_model_joblib"
	assert manifest["framework"] == "pytorch"
	assert manifest["primary_artifact"] == "model.joblib"
	assert "preprocessor" not in manifest["companions"]
	metrics = json.loads(storage.read_bytes(result.metrics_uri))
	assert "accuracy" in metrics and "pr_auc" in metrics

	model = load_frame_model(storage, result.artifact_uri)
	probs = model.predict_proba_frame(test_df.drop(columns=["is_fraud"]))
	assert probs.shape == (len(test_df),)
	assert np.all(np.isfinite(probs)) and np.all((probs >= 0) & (probs <= 1))


def test_deep_trainer_fits_preprocessing_on_train_only():
	train_df = make_fe_frame(120, seed=3)
	test_df = make_fe_frame(30, seed=4, start="2026-03-15")
	test_df["amount"] = 1e9

	storage, _, result = run_builtin("ffnn", train_df, test_df)

	assert result.is_success, result.error_message
	model = load_frame_model(storage, result.artifact_uri)
	num_cols, scaler_means = model.encoder.numeric_statistics()
	assert "amount" in num_cols
	assert scaler_means[num_cols.index("amount")] == pytest.approx(train_df["amount"].mean())
	for excluded in ("event_id", "user_id", "timestamp", "is_fraud"):
		assert excluded not in num_cols


@pytest.mark.parametrize("bad_labels", [[0, 1, 2], [0, 1, None]])
def test_deep_trainer_rejects_non_binary_labels(bad_labels):
	train_df = make_fe_frame(30, seed=5)
	train_df["is_fraud"] = pd.array((bad_labels * 10)[:30], dtype="Int64")
	workspace = TrainingRunWorkspace(run_id=uuid4(), base_dir=Path(tempfile.mkdtemp()))
	try:
		workspace.initialize()
		train_df.to_parquet(workspace.train_data_path, index=False)
		trainer = ModelTrainerFactory.create_trainer("BUILTIN", "ffnn")
		with pytest.raises(ValueError, match="nhãn|label"):
			trainer.train(workspace, target_column="is_fraud", hyperparameters={"epochs": 1})
	finally:
		shutil.rmtree(workspace.base_dir, ignore_errors=True)
