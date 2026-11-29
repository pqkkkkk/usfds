"""M3 acceptance & smoke tests for all 7 ported model adapters, LSTM row alignment, and GNN anti-leakage."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import numpy as np
import polars as pl
import yaml

from usfds_experiments.env import resolve_runtime_env
from usfds_experiments.models import get_model_adapter
from usfds_experiments.models.gnn_models import (
	build_bipartite_graph_splits,
	build_temporal_graph_arrays,
)
from usfds_experiments.run import run_experiment_suite
from usfds_experiments.splits import prepare_temporal_splits


def _make_synthetic_transactions(n_rows: int = 160, include_nans: bool = True) -> pl.DataFrame:
	rng = np.random.default_rng(42)
	users = [f"u_{i % 12}" for i in range(n_rows)]
	# Strictly increasing timestamps across interleaved users
	timestamps = [1_700_000_000 + i * 3600 for i in range(n_rows)]
	labels = [1 if (i % 7 == 0 or (i % 12 in {0, 1} and i % 3 == 0)) else 0 for i in range(n_rows)]
	amounts = [
		float(500.0 + rng.normal(0, 20)) if lbl == 1 else float(40.0 + rng.normal(0, 5))
		for lbl in labels
	]
	distances: list[float | None] = [
		None if (include_nans and i % 11 == 0) else float(rng.uniform(1.0, 400.0))
		for i in range(n_rows)
	]
	countries = ["US", "FR", "VN", "DE"]
	channels = ["web", "app"]
	categories = ["travel", "fashion", "electronics", "grocery"]

	return pl.DataFrame({
		"transaction_id": [f"tx_{i}" for i in range(n_rows)],
		"user_id": users,
		"transaction_time": timestamps,
		"amount": amounts,
		"shipping_distance_km": distances,
		"country": [countries[i % len(countries)] for i in range(n_rows)],
		"bin_country": [countries[(i + (1 if labels[i] else 0)) % len(countries)] for i in range(n_rows)],
		"channel": [channels[i % len(channels)] for i in range(n_rows)],
		"merchant_category": [categories[i % len(categories)] for i in range(n_rows)],
		"is_fraud": labels,
	})


def test_tabular_and_dl_adapters_smoke_end_to_end(tmp_path: Path) -> None:
	"""ISS-060 / Notion ISS-001: End-to-end smoke run for xgboost, random_forest, ffnn, cnn, lstm."""
	data_dir = tmp_path / "data"
	out_dir = tmp_path / "outputs"
	cache_dir = tmp_path / "cache"
	data_dir.mkdir()

	df = _make_synthetic_transactions(n_rows=160, include_nans=True)
	df.write_parquet(data_dir / "synth_ecom.parquet")

	models_to_run = ["xgboost", "random_forest", "ffnn", "cnn", "lstm"]
	exp_cfg = {
		"exp_id": "m3_smoke",
		"seed": 42,
		"split": {"test_size": 0.15, "val_size": 0.15},
		"datasets": [
			{"name": "synth_ecom", "path": "synth_ecom.parquet"},
		],
		"models": [{"name": m, "hyperparameters": {}} for m in models_to_run],
	}
	exp_path = tmp_path / "exp_smoke.yaml"
	exp_path.write_text(yaml.safe_dump(exp_cfg), encoding="utf-8")

	env = resolve_runtime_env(
		env_override="local",
		environ={
			"CCFD_DATA_DIR": str(data_dir),
			"CCFD_OUTPUT_DIR": str(out_dir),
			"CCFD_SPLIT_CACHE_DIR": str(cache_dir),
			"CCFD_DEVICE": "cpu",
		},
	)
	results = run_experiment_suite(exp_config_path=exp_path, runtime_env=env, resume=False, smoke=True)

	assert len(results) == len(models_to_run)
	expected_val_len = 24  # int(160 * 0.85) - int(160 * 0.70) = 136 - 112
	expected_test_len = 24  # 160 - 136

	for res in results:
		assert res["status"] == "completed", f"Model {res['model']} failed: {res}"
		run_dir = out_dir / "m3_smoke" / res["run_key"]
		val_probs = np.load(run_dir / "val_probs.npy")
		test_probs = np.load(run_dir / "test_probs.npy")
		assert val_probs.shape == (expected_val_len,)
		assert test_probs.shape == (expected_test_len,)
		assert np.all(np.isfinite(val_probs)) and np.all((val_probs >= 0.0) & (val_probs <= 1.0))
		assert np.all(np.isfinite(test_probs)) and np.all((test_probs >= 0.0) & (test_probs <= 1.0))
		payload = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
		assert payload["test_default_05"]["pr_auc"] is not None


def test_lstm_preserves_original_row_order(tmp_path: Path) -> None:
	"""ISS-060: Sequence-mode LSTM maps predictions back to exact test_file row indices (no user-group shuffle)."""
	# Alternating high-risk user (u_fraud, even rows) and low-risk user (u_legit, odd rows).
	# If LSTM returned user-grouped order instead of original row order, the first half of test_prob
	# would all belong to one user and the second half to the other, breaking alternating parity.
	n_rows = 160
	rows = []
	for i in range(n_rows):
		is_fraud_user = (i % 2 == 0)
		rows.append({
			"transaction_id": f"tx_{i}",
			"user_id": "u_high" if is_fraud_user else "u_low",
			"transaction_time": 1_700_000_000 + i * 600,
			"amount": 5000.0 if is_fraud_user else 5.0,
			"risk_signal": 10.0 if is_fraud_user else -10.0,
			"is_fraud": 1 if is_fraud_user else 0,
		})
	raw_path = tmp_path / "alternating.parquet"
	pl.DataFrame(rows).write_parquet(raw_path)

	train_file, val_file, test_file, schema = prepare_temporal_splits(
		dataset_name="alternating",
		input_path=raw_path,
		cache_dir=tmp_path / "cache",
		test_size=0.2,
		val_size=0.15,
	)
	adapter = get_model_adapter("lstm")
	pred = adapter.run_experiment(
		train_file=train_file,
		val_file=val_file,
		test_file=test_file,
		artifact_dir=tmp_path / "lstm_art",
		schema=schema,
		hyperparameters={"epochs": 15, "hidden_dim": 16, "num_layers": 1, "batch_size": 2, "learning_rate": 0.02},
		device="cpu",
		seed=42,
		smoke=False,
	)

	test_df = pl.read_parquet(test_file)
	y_test = test_df[schema.target_col].to_numpy().astype(int)
	assert len(pred.test_prob) == len(y_test)

	# Alternating ground truth must align index-by-index with test_prob
	pos_probs = pred.test_prob[y_test == 1]
	neg_probs = pred.test_prob[y_test == 0]
	assert float(np.mean(pos_probs)) > float(np.mean(neg_probs)) + 0.25


def test_gnn_bipartite_and_temporal_no_future_edge_leakage(tmp_path: Path) -> None:
	"""ISS-060 / INV-009: Temporal edges flow forward only; bipartite train graph has 0 val/test edges & train-only user features."""
	df = _make_synthetic_transactions(n_rows=120, include_nans=True)
	raw_path = tmp_path / "gnn_synth.parquet"
	df.write_parquet(raw_path)

	train_file, val_file, test_file, schema = prepare_temporal_splits(
		dataset_name="gnn_synth",
		input_path=raw_path,
		cache_dir=tmp_path / "cache",
		test_size=0.15,
		val_size=0.15,
	)
	train_df = pl.read_parquet(train_file)
	val_df = pl.read_parquet(val_file)
	test_df = pl.read_parquet(test_file)

	# 1. Homogeneous temporal graph: every edge flows forward in time (ts[src] <= ts[dst], src < dst)
	temp_graph = build_temporal_graph_arrays(train_df, val_df, test_df, schema, max_prev_k=2)
	src_nodes, dst_nodes = temp_graph["edge_index"]
	all_ts = temp_graph["timestamps"]
	assert len(src_nodes) > 0
	assert np.all(src_nodes < dst_nodes)
	assert np.all(all_ts[src_nodes] <= all_ts[dst_nodes])

	# 2. Heterogeneous bipartite graph: train edges strictly exclude val/test tx nodes
	bip_a = build_bipartite_graph_splits(train_df, val_df, test_df, schema)
	n_train = len(train_df)
	n_train_val = n_train + len(val_df)
	train_tx_ids = bip_a["train_edges"][1]
	val_tx_ids = bip_a["val_edges"][1]
	assert len(train_tx_ids) == n_train
	assert int(np.max(train_tx_ids)) < n_train
	assert int(np.max(val_tx_ids)) < n_train_val

	# Mutating test amounts must NOT alter user node features (proves train-only user profile fit)
	test_mutated = test_df.with_columns((pl.col("amount") * 1000.0 + 99999.0).alias("amount"))
	bip_b = build_bipartite_graph_splits(train_df, val_df, test_mutated, schema)
	np.testing.assert_allclose(bip_a["user_x"], bip_b["user_x"], atol=1e-6)

	# 3. Full adapter smoke if torch_geometric is installed in this environment
	if importlib.util.find_spec("torch_geometric") is not None:
		for model_name in ("gnn_temporal", "gnn_bipartite"):
			adapter = get_model_adapter(model_name)
			pred = adapter.run_experiment(
				train_file=train_file,
				val_file=val_file,
				test_file=test_file,
				artifact_dir=tmp_path / f"{model_name}_art",
				schema=schema,
				hyperparameters={},
				device="cpu",
				seed=42,
				smoke=True,
			)
			assert pred.val_prob.shape == (len(val_df),)
			assert pred.test_prob.shape == (len(test_df),)
			assert np.all(np.isfinite(pred.test_prob))
			assert np.all((pred.test_prob >= 0.0) & (pred.test_prob <= 1.0))

		# Verify GNNTemporal train-time BatchNorm invariance: mutating test features
		# must NOT change validation probabilities (zero test->train/val leakage).
		mutated_test_path = tmp_path / "test_mutated.parquet"
		test_mutated.write_parquet(mutated_test_path)
		temp_adapter = get_model_adapter("gnn_temporal")
		pred_a = temp_adapter.run_experiment(
			train_file=train_file,
			val_file=val_file,
			test_file=test_file,
			artifact_dir=tmp_path / "gnn_temp_inv_a",
			schema=schema,
			hyperparameters={"epochs": 3},
			device="cpu",
			seed=42,
			smoke=False,
		)
		pred_b = temp_adapter.run_experiment(
			train_file=train_file,
			val_file=val_file,
			test_file=mutated_test_path,
			artifact_dir=tmp_path / "gnn_temp_inv_b",
			schema=schema,
			hyperparameters={"epochs": 3},
			device="cpu",
			seed=42,
			smoke=False,
		)
		np.testing.assert_allclose(pred_a.val_prob, pred_b.val_prob, atol=1e-6)


def test_cnn_matrix_alignment_and_ulb_tabular_fallback(tmp_path: Path) -> None:
	"""Regression: Polars 2.x rolling aligns per-user across 50 users; merchant_category resolves; ULB skips CNN & runs TabularLSTM."""
	from usfds_experiments.models.cnn_model import (
		FEATURE_TYPES,
		construct_2d_feature_matrices_three_way,
	)

	# 50 users with wildly distinct amounts (user k always spends 100*(k+1))
	rows = []
	base_ts = 1_700_000_000
	cats = ["travel", "fashion", "electronics"]
	for step in range(4):
		for u in range(50):
			rows.append({
				"transaction_id": f"tx_{step}_{u}",
				"user_id": f"user_{u:03d}",
				"transaction_time": base_ts + step * 3600 + u,
				"amount": float((u + 1) * 100),
				"merchant_category": cats[step % len(cats)],
				"country": "US",
				"channel": "web",
				"is_fraud": 1 if (u % 5 == 0 and step == 3) else 0,
			})
	raw_path = tmp_path / "multi_user_50.parquet"
	pl.DataFrame(rows).write_parquet(raw_path)

	train_file, val_file, test_file, schema = prepare_temporal_splits(
		dataset_name="multi_user_50",
		input_path=raw_path,
		cache_dir=tmp_path / "cache",
		test_size=0.15,
		val_size=0.15,
	)
	tr_df = pl.read_parquet(train_file)
	va_df = pl.read_parquet(val_file)
	te_df = pl.read_parquet(test_file)

	X_tr_a, X_va_a, X_te_a, scaler_a = construct_2d_feature_matrices_three_way(
		tr_df, va_df, te_df, schema, windows=["1d", "7d"]
	)
	# Mutating test amounts must NEVER alter X_tr or X_va (zero future leakage)
	te_mut = te_df.with_columns((pl.col("amount") * 9999.0).alias("amount"))
	X_tr_b, X_va_b, _, _ = construct_2d_feature_matrices_three_way(
		tr_df, va_df, te_mut, schema, windows=["1d", "7d"]
	)
	np.testing.assert_allclose(X_tr_a, X_tr_b, atol=1e-6)
	np.testing.assert_allclose(X_va_a, X_va_b, atol=1e-6)

	# Unscale test matrix and verify exact per-user avg_amount (row 0, col 0) matches each user's constant spend
	h_dim, w_dim = len(FEATURE_TYPES), 2
	te_unscaled = scaler_a.inverse_transform(X_te_a.reshape(len(te_df), h_dim * w_dim)).reshape(
		len(te_df), h_dim, w_dim
	)
	expected_user_amts = te_df["amount"].to_numpy()
	np.testing.assert_allclose(te_unscaled[:, 0, 0], expected_user_amts, atol=1e-3)
	# Verify merchant_category resolved (uniq_merch row index 4 has > 0 values on later steps)
	uniq_merch_idx = FEATURE_TYPES.index("uniq_merch")
	assert float(np.max(te_unscaled[:, uniq_merch_idx, 0])) >= 2.0

	# ULB-like dataset (no user_id): CNN skipped cleanly, TabularLSTM runs cleanly
	ulb_dir = tmp_path / "ulb_data"
	ulb_dir.mkdir()
	n_ulb = 120
	pl.DataFrame({
		"Time": [float(i * 15) for i in range(n_ulb)],
		"V1": [float(i % 7) for i in range(n_ulb)],
		"V2": [float(i % 3) for i in range(n_ulb)],
		"Amount": [float(10 + i) for i in range(n_ulb)],
		"Class": [1 if i % 6 == 0 else 0 for i in range(n_ulb)],
	}).write_parquet(ulb_dir / "ulb.parquet")
	ulb_exp = tmp_path / "ulb_exp.yaml"
	ulb_exp.write_text(
		yaml.safe_dump({
			"exp_id": "ulb_check",
			"seed": 42,
			"split": {"test_size": 0.15, "val_size": 0.15},
			"datasets": [{"name": "creditcard-ulb", "path": "ulb.parquet"}],
			"models": [{"name": "cnn"}, {"name": "lstm"}],
		}),
		encoding="utf-8",
	)
	env = resolve_runtime_env(
		env_override="local",
		environ={
			"CCFD_DATA_DIR": str(ulb_dir),
			"CCFD_OUTPUT_DIR": str(tmp_path / "ulb_out"),
			"CCFD_SPLIT_CACHE_DIR": str(tmp_path / "ulb_cache"),
			"CCFD_DEVICE": "cpu",
		},
	)
	ulb_res = run_experiment_suite(ulb_exp, runtime_env=env, smoke=True)
	by_model = {r["model"]: r for r in ulb_res}
	assert by_model["cnn"]["status"] == "skipped"
	assert "user_id" in by_model["cnn"]["skipped_reason"]
	assert by_model["lstm"]["status"] == "completed"
	assert by_model["lstm"]["extra_meta"]["execution_mode"] == "tabular_feature_sequence"
