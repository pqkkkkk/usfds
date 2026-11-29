"""M2 acceptance tests for runtime environment detection, unified runner, resume, and role-based skipping."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import numpy as np
import polars as pl
import yaml

from usfds_experiments.env import resolve_runtime_env
from usfds_experiments.models.base import DatasetSchema, ExperimentPrediction
from usfds_experiments.run import run_experiment_suite


class _DummyTabularAdapter:
	name = "dummy_tabular"
	required_roles: frozenset[str] = frozenset()

	def __init__(self) -> None:
		self.calls = 0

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
		self.calls += 1
		val_df = pl.read_parquet(val_file)
		test_df = pl.read_parquet(test_file)
		y_val = val_df[schema.target_col].to_numpy().astype(float)
		y_test = test_df[schema.target_col].to_numpy().astype(float)
		val_prob = np.clip(0.15 + 0.7 * y_val, 0.01, 0.99)
		test_prob = np.clip(0.15 + 0.7 * y_test, 0.01, 0.99)
		return ExperimentPrediction(
			val_prob=val_prob,
			test_prob=test_prob,
			train_time_sec=0.05,
			infer_latency_ms=0.01,
		)


class _DummyUserRequiredAdapter(_DummyTabularAdapter):
	name = "dummy_needs_user"
	required_roles: frozenset[str] = frozenset({"user_id", "timestamp"})


def test_env_detector_switches_local_and_colab_profiles(tmp_path: Path) -> None:
	"""ISS-060: Auto-detect local vs colab from COLAB_RELEASE_TAG and apply env overrides."""
	local_env = resolve_runtime_env(env_override="auto", environ={})
	assert local_env.env_name == "local"
	assert local_env.profile_path.name == "local.yaml"

	colab_env = resolve_runtime_env(
		env_override="auto",
		environ={"COLAB_RELEASE_TAG": "release-colab-2026"},
	)
	assert colab_env.env_name == "colab"
	assert colab_env.profile_path.name == "colab.yaml"

	custom_data = tmp_path / "custom_data"
	custom_out = tmp_path / "custom_out"
	custom_drive = tmp_path / "drive_sync"
	overridden = resolve_runtime_env(
		env_override="auto",
		environ={
			"COLAB_RELEASE_TAG": "release-colab-2026",
			"CCFD_DATA_DIR": str(custom_data),
			"CCFD_OUTPUT_DIR": str(custom_out),
			"CCFD_DRIVE_SYNC_DIR": str(custom_drive),
		},
	)
	assert overridden.env_name == "colab"
	assert overridden.data_dir == custom_data
	assert overridden.output_dir == custom_out
	assert overridden.drive_sync_dir == custom_drive


def test_runner_writes_standard_metrics_json_and_resumes(tmp_path: Path) -> None:
	"""ISS-060 / Notion ISS-001: Runner writes standard metrics.json + probs, syncs Drive, and skips on --resume."""
	data_dir = tmp_path / "data"
	out_dir = tmp_path / "outputs"
	cache_dir = tmp_path / "cache"
	drive_dir = tmp_path / "drive_sync"
	data_dir.mkdir()

	n = 120
	df = pl.DataFrame({
		"transaction_id": [f"tx_{i}" for i in range(n)],
		"user_id": [f"u_{i % 10}" for i in range(n)],
		"transaction_time": [1_700_000_000 + i * 60 for i in range(n)],
		"amount": [float((i % 20) * 10 + 5) for i in range(n)],
		"is_fraud": [1 if i % 6 == 0 else 0 for i in range(n)],
	})
	df.write_parquet(data_dir / "tiny_ecom.parquet")

	exp_cfg = {
		"exp_id": "iss-001_test",
		"seed": 42,
		"split": {"test_size": 0.15, "val_size": 0.15},
		"datasets": [
			{"name": "tiny_ecom", "path": "tiny_ecom.parquet"},
		],
		"models": [
			{"name": "dummy_tabular", "hyperparameters": {"alpha": 1}},
		],
	}
	exp_path = tmp_path / "exp.yaml"
	exp_path.write_text(yaml.safe_dump(exp_cfg), encoding="utf-8")

	runtime_env = resolve_runtime_env(
		env_override="local",
		environ={
			"CCFD_DATA_DIR": str(data_dir),
			"CCFD_OUTPUT_DIR": str(out_dir),
			"CCFD_SPLIT_CACHE_DIR": str(cache_dir),
			"CCFD_DRIVE_SYNC_DIR": str(drive_dir),
			"CCFD_DEVICE": "cpu",
		},
	)
	adapter = _DummyTabularAdapter()
	registry = {adapter.name: adapter}

	first_results = run_experiment_suite(
		exp_config_path=exp_path,
		runtime_env=runtime_env,
		resume=False,
		smoke=True,
		registry=registry,
	)
	assert len(first_results) == 1
	assert first_results[0]["status"] == "completed"
	assert adapter.calls == 1

	run_dir = out_dir / "iss-001_test" / "tiny_ecom__dummy_tabular"
	metrics_path = run_dir / "metrics.json"
	assert metrics_path.exists()
	assert (run_dir / "config_resolved.yaml").exists()
	assert (run_dir / "val_probs.npy").exists()
	assert (run_dir / "test_probs.npy").exists()

	payload = json.loads(metrics_path.read_text(encoding="utf-8"))
	assert payload["status"] == "completed"
	assert payload["seed"] == 42
	assert "test_default_05" in payload
	assert "test_val_tuned_f1" in payload
	assert "test_val_tuned_f2" in payload
	assert "val_thresholds" in payload
	assert payload["test_default_05"]["pr_auc"] is not None
	assert payload["test_default_05"]["roc_auc"] is not None
	assert payload["test_default_05"]["recall_at_fpr_1pct"] is not None
	assert payload["test_default_05"]["recall_at_fpr_5pct"] is not None
	assert payload["test_ranking"]["precision_at_100"] is not None
	assert payload["test_ranking"]["precision_at_0_2_recall"] is not None
	assert payload["train_time_sec"] >= 0.0
	assert payload["infer_latency_ms"] >= 0.0

	# Drive sync mirror exists
	assert (drive_dir / "iss-001_test" / "tiny_ecom__dummy_tabular" / "metrics.json").exists()

	# Second run with resume=True skips without calling adapter again
	second_results = run_experiment_suite(
		exp_config_path=exp_path,
		runtime_env=runtime_env,
		resume=True,
		smoke=True,
		registry=registry,
	)
	assert len(second_results) == 1
	assert adapter.calls == 1

	# Running non-smoke with resume=True must NOT reuse smoke=True metrics
	full_results = run_experiment_suite(
		exp_config_path=exp_path,
		runtime_env=runtime_env,
		resume=True,
		smoke=False,
		registry=registry,
	)
	assert len(full_results) == 1
	assert adapter.calls == 2


def test_runner_skips_model_when_required_roles_missing(tmp_path: Path) -> None:
	"""ISS-060 / Q2: Runner records status=skipped + skipped_reason when dataset lacks required roles."""
	data_dir = tmp_path / "data"
	out_dir = tmp_path / "outputs"
	cache_dir = tmp_path / "cache"
	data_dir.mkdir()

	# Mimics creditcard-ulb: has Time, Amount, Class, V1..V2 — NO user_id
	n = 100
	df = pl.DataFrame({
		"Time": [float(i * 10) for i in range(n)],
		"V1": [float(i) * 0.1 for i in range(n)],
		"V2": [float(i % 5) for i in range(n)],
		"Amount": [float(i + 1) for i in range(n)],
		"Class": [1 if i % 8 == 0 else 0 for i in range(n)],
	})
	df.write_parquet(data_dir / "ulb_tiny.parquet")

	exp_cfg = {
		"exp_id": "iss-001_skip_test",
		"seed": 42,
		"split": {"test_size": 0.15, "val_size": 0.15},
		"datasets": [
			{"name": "creditcard-ulb", "path": "ulb_tiny.parquet"},
		],
		"models": [
			{"name": "dummy_needs_user", "hyperparameters": {}},
		],
	}
	exp_path = tmp_path / "exp_skip.yaml"
	exp_path.write_text(yaml.safe_dump(exp_cfg), encoding="utf-8")

	runtime_env = resolve_runtime_env(
		env_override="local",
		environ={
			"CCFD_DATA_DIR": str(data_dir),
			"CCFD_OUTPUT_DIR": str(out_dir),
			"CCFD_SPLIT_CACHE_DIR": str(cache_dir),
			"CCFD_DEVICE": "cpu",
		},
	)
	adapter = _DummyUserRequiredAdapter()
	results = run_experiment_suite(
		exp_config_path=exp_path,
		runtime_env=runtime_env,
		resume=False,
		smoke=True,
		registry={adapter.name: adapter},
	)

	assert len(results) == 1
	assert results[0]["status"] == "skipped"
	assert "user_id" in results[0]["skipped_reason"]
	assert adapter.calls == 0

	metrics_path = out_dir / "iss-001_skip_test" / "creditcard-ulb__dummy_needs_user" / "metrics.json"
	assert metrics_path.exists()
	saved = json.loads(metrics_path.read_text(encoding="utf-8"))
	assert saved["status"] == "skipped"
	assert "user_id" in saved["skipped_reason"]


def test_label_and_timestamp_validation_fail_fast() -> None:
	"""INV-010 / C4: Reject null/NaN/non-binary labels and unparseable/null timestamps without silent coercion."""
	import pytest

	from usfds_experiments.data import extract_binary_labels
	from usfds_experiments.models.preprocessing import to_epoch_seconds

	with pytest.raises(ValueError):
		extract_binary_labels(pl.Series("label", [0.0, float("nan"), 1.0]))
	with pytest.raises(ValueError):
		extract_binary_labels(pl.Series("label", [0, None, 1]))
	with pytest.raises(ValueError):
		extract_binary_labels(pl.Series("label", [0, 2, 1]))
	np.testing.assert_array_equal(
		extract_binary_labels(pl.Series("label", ["0", "1", "0"])),
		np.array([0, 1, 0], dtype=np.int64),
	)

	# Numeric strings & slash datetime strings parse cleanly; null & garbage fail fast
	ts_num_str = to_epoch_seconds(pl.Series("t", ["1700000000", "1700000060"]))
	np.testing.assert_allclose(ts_num_str, [1_700_000_000.0, 1_700_000_060.0])
	ts_slash = to_epoch_seconds(pl.Series("t", ["01/15/2024 12:00:00", "01/15/2024 12:01:00"]))
	assert ts_slash[1] - ts_slash[0] == 60.0

	with pytest.raises(ValueError):
		to_epoch_seconds(pl.Series("t", [1_700_000_000, None]))
	with pytest.raises(ValueError):
		to_epoch_seconds(pl.Series("t", ["not-a-timestamp", "2024-01-01T00:00:00Z"]))
