"""ISS-068: BatchInferenceExecutor scores `frame_model_joblib` artifacts on the full FEATURE_ENGINEERED batch frame."""
import io
import json
from uuid import uuid4

import joblib
import numpy as np
import pandas as pd

from usfds_core.domain.schemas.inference_payload import BatchInferencePayload
from usfds_core.services.inference.executor import BatchInferenceExecutor
from usfds_core.storage.base_storage import IFileStorage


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


class IdentifierAwareFrameModel:
	"""Fake frame model: requires identifiers, forbids the label, scores amount / 1000 per row."""

	def predict_proba_frame(self, df, history=None):
		assert {"event_id", "user_id", "timestamp"} <= set(df.columns), list(df.columns)
		assert not ({"is_fraud", "label"} & set(df.columns)), list(df.columns)
		return df["amount"].to_numpy(dtype=float) / 1000.0


class BrokenFrameModel:
	def __init__(self, mode: str):
		self.mode = mode

	def predict_proba_frame(self, df, history=None):
		if self.mode == "nan":
			out = np.full(len(df), 0.5)
			out[0] = np.nan
			return out
		return np.full(len(df) - 1, 0.5)


def _setup(model_obj) -> tuple[InMemoryStorage, BatchInferencePayload, pd.DataFrame]:
	storage = InMemoryStorage()
	batch = pd.DataFrame({
		"event_id": ["e3", "e1", "e2", "e4"],
		"user_id": ["u2", "u1", "u1", "u2"],
		"timestamp": pd.to_datetime(["2026-02-03", "2026-02-01", "2026-02-02", "2026-02-04"]),
		"amount": [900.0, 100.0, 300.0, 50.0],
		"merchant": ["m1", "m2", "m1", "m3"],
		"is_fraud": [1, 0, 0, 0],
	})
	buf = io.BytesIO()
	batch.to_parquet(buf, index=False)
	storage.save_bytes("inputs/batch.parquet", buf.getvalue())

	run_prefix = f"models/{uuid4()}/runs/{uuid4()}"
	model_buf = io.BytesIO()
	joblib.dump(model_obj, model_buf)
	storage.save_bytes(f"{run_prefix}/model.joblib", model_buf.getvalue())
	storage.save_bytes(
		f"{run_prefix}/artifact_manifest.json",
		json.dumps({
			"schema_version": 1,
			"framework": "pytorch",
			"primary_artifact": "model.joblib",
			"artifact_format": "frame_model_joblib",
			"exports": [],
			"companions": {},
			"non_ml_columns": [],
		}).encode("utf-8"),
	)
	payload = BatchInferencePayload(
		job_id=uuid4(),
		project_id=uuid4(),
		model_version_id=uuid4(),
		input_path="inputs/batch.parquet",
		output_storage_path="outputs/predictions.parquet",
		model_artifact_uri=f"{run_prefix}/model.joblib",
		use_rules=False,
	)
	return storage, payload, batch


def test_frame_model_inference_receives_identifiers_without_label():
	storage, payload, batch = _setup(IdentifierAwareFrameModel())

	result = BatchInferenceExecutor(file_storage=storage).run(payload)

	assert result.is_success, result.error_message
	out = pd.read_parquet(io.BytesIO(storage.read_bytes(payload.output_storage_path)))
	assert list(out["event_id"]) == list(batch["event_id"])
	np.testing.assert_allclose(out["fraud_probability"].to_numpy(), batch["amount"].to_numpy() / 1000.0)
	assert list(out["prediction"]) == [1, 0, 0, 0]


def test_frame_model_inference_fails_on_invalid_probabilities():
	for mode in ("nan", "short"):
		storage, payload, _ = _setup(BrokenFrameModel(mode))

		result = BatchInferenceExecutor(file_storage=storage).run(payload)

		assert not result.is_success
		assert "xác suất" in (result.error_message or "")
		assert not storage.exists(payload.output_storage_path)
