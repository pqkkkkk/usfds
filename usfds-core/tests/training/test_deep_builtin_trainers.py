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


def _train_workspace(train_df: pd.DataFrame) -> TrainingRunWorkspace:
	workspace = TrainingRunWorkspace(run_id=uuid4(), base_dir=Path(tempfile.mkdtemp()))
	workspace.initialize()
	train_df.to_parquet(workspace.train_data_path, index=False)
	return workspace


def score_batch_with_artifact(storage: InMemoryStorage, artifact_uri: str, batch_df: pd.DataFrame) -> pd.DataFrame:
	from usfds_core.domain.schemas.inference_payload import BatchInferencePayload
	from usfds_core.services.inference.executor import BatchInferenceExecutor

	storage.save_bytes("inputs/batch.parquet", _to_parquet_bytes(batch_df))
	payload = BatchInferencePayload(
		job_id=uuid4(),
		project_id=uuid4(),
		model_version_id=uuid4(),
		input_path="inputs/batch.parquet",
		output_storage_path=f"outputs/{uuid4()}.parquet",
		model_artifact_uri=artifact_uri,
		use_rules=False,
	)
	result = BatchInferenceExecutor(file_storage=storage).run(payload)
	assert result.is_success, result.error_message
	return pd.read_parquet(io.BytesIO(storage.read_bytes(payload.output_storage_path)))


def test_cnn_requires_user_and_timestamp():
	workspace = _train_workspace(make_fe_frame(40, seed=6).drop(columns=["user_id"]))
	try:
		trainer = ModelTrainerFactory.create_trainer("BUILTIN", "cnn")
		with pytest.raises(ValueError, match="user_id"):
			trainer.train(workspace, target_column="is_fraud", hyperparameters={"epochs": 1})
	finally:
		shutil.rmtree(workspace.base_dir, ignore_errors=True)


def test_cnn_rolling_features_are_causal():
	from usfds_core.services.training.models.deep import frame_features as ff

	past = pd.DataFrame({
		"user_id": ["u1", "u1", "u1"],
		"timestamp": pd.to_datetime(["2026-01-01 00:00", "2026-01-01 12:00", "2026-01-03 00:00"]),
		"amount": [10.0, 30.0, 50.0],
		"merchant": ["m1", "m2", "m1"],
	})
	roles = ff.resolve_roles(past.columns)
	windows = ["1d", "7d"]
	before = ff.behavior_matrix(past, roles, windows)
	future = pd.concat([past, pd.DataFrame({
		"user_id": ["u1"], "timestamp": pd.to_datetime(["2026-01-02 00:00"]), "amount": [1000.0], "merchant": ["m9"],
	})], ignore_index=True)
	after = ff.behavior_matrix(future, roles, windows)

	np.testing.assert_allclose(after[:2], before[:2])
	grid = before.reshape(len(past), len(ff.BEHAVIOR_FEATURES), len(windows))
	count_row = ff.BEHAVIOR_FEATURES.index("count")
	np.testing.assert_allclose(grid[:, count_row, 0], [0, 1, 0])  # 1d window excludes the current row
	np.testing.assert_allclose(grid[:, count_row, 1], [0, 1, 2])
	avg_row = ff.BEHAVIOR_FEATURES.index("avg_amount")
	assert grid[2, avg_row, 1] == pytest.approx(20.0)
	uniq_row = ff.BEHAVIOR_FEATURES.index("uniq_merch")
	assert grid[2, uniq_row, 1] == pytest.approx(2.0)


def test_lstm_sequence_scores_restore_input_row_order():
	train_df = make_fe_frame(160, seed=7)
	test_df = make_fe_frame(48, seed=8, start="2026-03-15")
	storage, _, result = run_builtin("lstm", train_df, test_df, {"epochs": 2, "batch_size": 4})
	assert result.is_success, result.error_message

	model = load_frame_model(storage, result.artifact_uri)
	assert model.mode == "sequence"
	frame = test_df.drop(columns=["is_fraud"])
	expected = pd.Series(model.predict_proba_frame(frame), index=frame["event_id"])
	shuffled = frame.sample(frac=1.0, random_state=0).reset_index(drop=True)
	got = pd.Series(model.predict_proba_frame(shuffled), index=shuffled["event_id"])

	np.testing.assert_allclose(got.loc[expected.index].to_numpy(), expected.to_numpy(), rtol=1e-5)


def test_lstm_falls_back_to_tabular_without_user_timestamp():
	train_df = make_fe_frame(120, seed=9).drop(columns=["user_id", "timestamp"])
	test_df = make_fe_frame(30, seed=10).drop(columns=["user_id", "timestamp"])

	storage, _, result = run_builtin("lstm", train_df, test_df, {"epochs": 1, "batch_size": 8, "hidden_dim": 8})

	assert result.is_success, result.error_message
	model = load_frame_model(storage, result.artifact_uri)
	assert model.mode == "tabular"
	probs = model.predict_proba_frame(test_df.drop(columns=["is_fraud"]))
	assert probs.shape == (len(test_df),) and np.all(np.isfinite(probs))


@pytest.mark.parametrize("model_name", ["cnn", "lstm"])
def test_cnn_and_lstm_train_then_batch_inference_end_to_end(model_name):
	train_df = make_fe_frame(160, seed=11)
	test_df = make_fe_frame(40, seed=12, start="2026-03-15")
	storage, _, result = run_builtin(model_name, train_df, test_df, {"epochs": 1, "batch_size": 16})
	assert result.is_success, result.error_message

	out = score_batch_with_artifact(storage, result.artifact_uri, test_df)

	assert len(out) == len(test_df)
	probs = out["fraud_probability"].to_numpy(dtype=float)
	assert np.all(np.isfinite(probs)) and np.all((probs >= 0) & (probs <= 1))


def test_temporal_graph_edges_only_point_forward_in_time():
	from usfds_core.services.training.models.deep import frame_features as ff

	df = pd.DataFrame({
		"user_id": ["u1", "u2", "u1", "u1", "u1", "u2"],
		"timestamp": pd.to_datetime([
			"2026-01-04", "2026-01-02", "2026-01-01", "2026-01-03", "2026-01-02", "2026-01-01",
		]),
		"amount": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
	})
	roles = ff.resolve_roles(df.columns)

	edges = ff.temporal_edges(df, roles, max_prev_k=2)

	ts = df["timestamp"].to_numpy()
	users = df["user_id"].to_numpy()
	assert edges.shape[0] == 2 and edges.shape[1] > 0
	for src, dst in edges.T:
		assert users[src] == users[dst]
		assert ts[src] <= ts[dst] and src != dst
	in_degree = np.bincount(edges[1], minlength=len(df))
	assert in_degree.max() <= 2
	assert in_degree[0] == 2  # u1's latest transaction links to its 2 previous ones


def test_bipartite_graph_has_no_future_edges():
	from usfds_core.services.training.models.deep import frame_features as ff

	train_x = make_fe_frame(30, n_users=4, seed=13).drop(columns=["is_fraud"])
	test_x = make_fe_frame(10, n_users=6, seed=14, start="2026-03-15").drop(columns=["is_fraud"])
	test_x.loc[0, "amount"] = 1e9
	roles = ff.resolve_roles(train_x.columns)

	train_users, train_stats, train_seen = ff.bipartite_graph(train_x, roles)
	eval_users, eval_stats, eval_seen = ff.bipartite_graph(test_x, roles, history=train_x)

	assert len(train_users) == len(train_x)  # training graph holds train transactions only
	assert len(eval_users) == len(train_x) + len(test_x)
	assert eval_stats.max() < 1e9  # user profiles come from history (train) only, never from test rows
	unseen = set(test_x["user_id"]) - set(train_x["user_id"])
	assert int((~eval_seen).sum()) == len(unseen)
	assert train_seen.all()


@pytest.mark.parametrize("model_name, hp", [
	("gnn_temporal", {"epochs": 2, "arch": "graphsage", "hidden_dim": 16}),
	("gnn_temporal", {"epochs": 2, "arch": "gat", "hidden_dim": 16}),
	("gnn_temporal", {"epochs": 2, "arch": "gcn", "hidden_dim": 16}),
	("gnn_bipartite", {"epochs": 2, "hidden_dim": 16}),
])
def test_gnn_models_train_then_batch_inference_end_to_end(model_name, hp):
	pytest.importorskip("torch_geometric")
	train_df = make_fe_frame(160, seed=15)
	test_df = make_fe_frame(40, seed=16, start="2026-03-15")
	storage, payload, result = run_builtin(model_name, train_df, test_df, hp)
	assert result.is_success, result.error_message
	manifest = json.loads(storage.read_bytes(f"models/{payload.model_id}/runs/{payload.run_id}/artifact_manifest.json"))
	assert manifest["framework"] == "pyg"

	out = score_batch_with_artifact(storage, result.artifact_uri, test_df)

	assert len(out) == len(test_df)
	probs = out["fraud_probability"].to_numpy(dtype=float)
	assert np.all(np.isfinite(probs)) and np.all((probs >= 0) & (probs <= 1))


def test_behavior_features_are_precise_and_fail_fast_on_missing_role_columns():
	from usfds_core.services.training.models.deep import frame_features as ff

	rng = np.random.default_rng(17)
	n = 20_000
	big = pd.DataFrame({
		"user_id": rng.integers(0, 50, size=n).astype(float),
		"timestamp": pd.Timestamp("2026-01-01") + pd.to_timedelta(rng.integers(0, 30 * 86400, size=n), unit="s"),
		"amount": 1e5 + rng.normal(0, 0.5, size=n),
		"merchant": rng.choice(["m1", "m2"], size=n),
	})
	roles = ff.resolve_roles(big.columns)
	grid = ff.behavior_matrix(big, roles, ["30d"]).reshape(n, len(ff.BEHAVIOR_FEATURES), 1)
	order = big.sort_values(["user_id", "timestamp"], kind="mergesort")
	last = order.groupby("user_id").tail(1).index
	for row in last[-5:]:  # users late in the sort order (largest prefix sums)
		prior = big[(big.user_id == big.user_id[row]) & (big.timestamp < big.timestamp[row])]["amount"]
		std_idx = ff.BEHAVIOR_FEATURES.index("std_amount")
		assert grid[row, std_idx, 0] == pytest.approx(prior.std(), abs=1e-3)

	keys_int = ff.user_sequences(big.assign(user_id=big.user_id.astype("Int64")), roles)
	keys_float = ff.user_sequences(big, roles)
	assert len(keys_int) == len(keys_float)

	with pytest.raises(ValueError, match="amount"):
		ff.behavior_matrix(big.drop(columns=["amount"]), roles, ["30d"])


def test_eval_metrics_use_serving_context_without_train_history():
	"""Registry metrics must be computed like Detection: the test split is scored without train history."""
	train_df = make_fe_frame(160, seed=18)
	test_df = make_fe_frame(40, seed=19, start="2026-03-15")

	storage, _, result = run_builtin("cnn", train_df, test_df, {"epochs": 1, "batch_size": 16})

	assert result.is_success, result.error_message
	model = load_frame_model(storage, result.artifact_uri)
	frame = test_df.drop(columns=["is_fraud"])
	served = model.predict_proba_frame(frame)
	with_history = model.predict_proba_frame(frame, history=train_df.drop(columns=["is_fraud"]))
	assert not np.allclose(served, with_history)  # the two contexts really differ for CNN
	eval_preds = pd.read_parquet(io.BytesIO(storage.read_bytes(result.eval_predictions_uri)))
	np.testing.assert_allclose(eval_preds["y_prob"].to_numpy(), served, atol=1e-6)


def test_tabular_encoder_prepare_no_fragmentation_warning():
	"""ISS-088: TabularEncoder._prepare() builds the prepared frame in one shot with 0 PerformanceWarning."""
	import warnings
	from usfds_core.services.training.models.deep.frame_features import TabularEncoder

	num_cols = [f"n_{i}" for i in range(320)]
	cat_cols = [f"c_{i}" for i in range(80)]
	data = {c: np.arange(10, dtype="float32") for c in num_cols}
	data.update({c: ["a" if j % 2 == 0 else "b" for j in range(10)] for c in cat_cols})
	df = pd.DataFrame(data)

	enc = TabularEncoder(excluded=set())
	enc.num_cols = num_cols
	enc.cat_cols = cat_cols

	with warnings.catch_warnings(record=True) as caught:
		warnings.simplefilter("always", pd.errors.PerformanceWarning)
		out = enc._prepare(df)

	perf_warnings = [w for w in caught if issubclass(w.category, pd.errors.PerformanceWarning)]
	assert perf_warnings == [], f"Unexpected PerformanceWarning(s): {[str(w.message) for w in perf_warnings]}"
	assert list(out.columns) == num_cols + cat_cols
	assert all(str(out[c].dtype) == "float64" for c in num_cols[:5])
	assert list(out["c_0"]) == ["a", "b"] * 5

