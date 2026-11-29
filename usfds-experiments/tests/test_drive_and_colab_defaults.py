"""Tests for default Google Drive dataset/output resolution and automatic Colab Drive mount."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List
import yaml

import polars as pl
import pytest

from usfds_experiments.drive import (
	parse_drive_folder_id,
	resolve_drive_folder_spec,
	sync_dataset_from_drive,
)
from usfds_experiments.env import DEFAULT_ENV_CONFIG_DIR, resolve_runtime_env
from usfds_experiments.models.base import DatasetSchema, ExperimentPrediction
from usfds_experiments.run import main as run_main
from usfds_experiments.run import run_experiment_suite


def test_parse_drive_folder_id_handles_urls_ids_and_paths() -> None:
	assert (
		parse_drive_folder_id("https://drive.google.com/drive/folders/1L9Qid57-vuR9MA7nyKnG6X9cfFxnWOrO")
		== "1L9Qid57-vuR9MA7nyKnG6X9cfFxnWOrO"
	)
	assert (
		parse_drive_folder_id("https://drive.google.com/drive/u/0/folders/1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL?usp=sharing")
		== "1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL"
	)
	assert parse_drive_folder_id("1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL") == "1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL"
	assert parse_drive_folder_id("/content/drive/MyDrive/datasets") is None
	assert parse_drive_folder_id("./dataset") is None


def test_resolve_drive_folder_spec_via_xattr_and_shortcut_cache(tmp_path: Path) -> None:
	drive_root = tmp_path / "drive"
	mydrive = drive_root / "MyDrive"
	data_folder = mydrive / "Thesis" / "datasets"
	out_folder = mydrive / "Thesis" / "exp_results"
	data_folder.mkdir(parents=True)
	out_folder.mkdir(parents=True)

	shortcut_dir = drive_root / ".shortcut-targets-by-id" / "1SHORTCUT999999999"
	shortcut_dir.parent.mkdir(parents=True)
	shortcut_dir.mkdir()

	xattr_map = {
		data_folder.resolve(): "1L9Qid57-vuR9MA7nyKnG6X9cfFxnWOrO",
		out_folder.resolve(): "1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL",
	}
	cache_file = tmp_path / "drive_cache.json"

	resolved_data = resolve_drive_folder_spec(
		"https://drive.google.com/drive/folders/1L9Qid57-vuR9MA7nyKnG6X9cfFxnWOrO",
		drive_root=drive_root,
		cache_path=cache_file,
		xattr_reader=lambda p: xattr_map.get(p.resolve()),
	)
	assert resolved_data == data_folder

	resolved_shortcut = resolve_drive_folder_spec(
		"1SHORTCUT999999999",
		drive_root=drive_root,
		cache_path=cache_file,
		xattr_reader=lambda p: xattr_map.get(p.resolve()),
	)
	assert resolved_shortcut == shortcut_dir

	# Cache hits immediately even if xattr_reader stops returning results
	cached_out = resolve_drive_folder_spec(
		"1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL",
		drive_root=drive_root,
		cache_path=cache_file,
		xattr_reader=lambda p: xattr_map.get(p.resolve()),
	)
	assert cached_out == out_folder
	assert cache_file.exists()

	cached_again = resolve_drive_folder_spec(
		"1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL",
		drive_root=drive_root,
		cache_path=cache_file,
		xattr_reader=lambda p: None,
	)
	assert cached_again == out_folder

	with pytest.raises(FileNotFoundError, match="1MISSING_FOLDER_ID"):
		resolve_drive_folder_spec(
			"1MISSING_FOLDER_ID",
			drive_root=drive_root,
			cache_path=cache_file,
			xattr_reader=lambda p: None,
		)


class _DummyAdapter:
	name = "dummy_drive_test"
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
		hyperparameters: dict[str, Any],
		device: str,
		seed: int,
		smoke: bool = False,
	) -> ExperimentPrediction:
		self.calls += 1
		val_df = pl.read_parquet(val_file)
		test_df = pl.read_parquet(test_file)
		y_val = val_df[schema.target_col].to_numpy().astype(float)
		y_test = test_df[schema.target_col].to_numpy().astype(float)
		return ExperimentPrediction(
			val_prob=0.1 + 0.8 * y_val,
			test_prob=0.1 + 0.8 * y_test,
			train_time_sec=0.01,
			infer_latency_ms=0.01,
		)


def test_sync_dataset_from_drive_and_cross_vm_resume(tmp_path: Path) -> None:
	"""Runner automatically syncs requested dataset from Drive -> SSD and resumes from Drive outputs."""
	drive_data = tmp_path / "drive_data"
	drive_out = tmp_path / "drive_out"
	ssd_data = tmp_path / "ssd_data"
	ssd_out_1 = tmp_path / "ssd_out_vm1"
	ssd_out_2 = tmp_path / "ssd_out_vm2"
	drive_data.mkdir()

	n = 100
	df = pl.DataFrame({
		"transaction_id": [f"tx_{i}" for i in range(n)],
		"user_id": [f"u_{i % 8}" for i in range(n)],
		"transaction_time": [1_700_000_000 + i * 60 for i in range(n)],
		"amount": [float(i + 10) for i in range(n)],
		"is_fraud": [1 if i % 5 == 0 else 0 for i in range(n)],
	})
	ds_sub = drive_data / "e-commerce-fraud-detection"
	ds_sub.mkdir()
	df.write_parquet(ds_sub / "raw.parquet")

	synced = sync_dataset_from_drive(
		raw_rel_path="e-commerce-fraud-detection/raw.parquet",
		local_data_dir=ssd_data,
		drive_data_dir=drive_data,
		dataset_name="e-commerce-fraud",
	)
	assert synced == ssd_data / "e-commerce-fraud-detection" / "raw.parquet"
	assert synced.exists()

	exp_cfg = {
		"exp_id": "iss-001_drive_sync",
		"seed": 42,
		"split": {"test_size": 0.15, "val_size": 0.15},
		"datasets": [{"name": "e-commerce-fraud", "path": "e-commerce-fraud-detection/raw.parquet"}],
		"models": [{"name": "dummy_drive_test"}],
	}
	exp_path = tmp_path / "exp.yaml"
	exp_path.write_text(yaml.safe_dump(exp_cfg), encoding="utf-8")

	# VM1: ssd_data is empty initially, runner pulls from drive_data and mirrors to drive_out
	ssd_data_vm1 = tmp_path / "ssd_data_vm1"
	env1 = resolve_runtime_env(
		env_override="colab",
		environ={
			"CCFD_DATA_DIR": str(ssd_data_vm1),
			"CCFD_OUTPUT_DIR": str(ssd_out_1),
			"CCFD_SPLIT_CACHE_DIR": str(ssd_data_vm1 / ".split_cache"),
			"CCFD_DRIVE_DATA_DIR": str(drive_data),
			"CCFD_DRIVE_SYNC_DIR": str(drive_out),
			"CCFD_DEVICE": "cpu",
		},
	)
	adapter = _DummyAdapter()
	res1 = run_experiment_suite(exp_path, runtime_env=env1, resume=False, smoke=True, registry={adapter.name: adapter})
	assert res1[0]["status"] == "completed"
	assert adapter.calls == 1
	assert (ssd_data_vm1 / "e-commerce-fraud-detection" / "raw.parquet").exists()
	assert (drive_out / "iss-001_drive_sync" / "e-commerce-fraud__dummy_drive_test" / "metrics.json").exists()

	# VM2 (fresh local SSD outputs, same Drive): resume=True restores from drive_out without retraining
	env2 = resolve_runtime_env(
		env_override="colab",
		environ={
			"CCFD_DATA_DIR": str(ssd_data_vm1),
			"CCFD_OUTPUT_DIR": str(ssd_out_2),
			"CCFD_SPLIT_CACHE_DIR": str(ssd_data_vm1 / ".split_cache"),
			"CCFD_DRIVE_DATA_DIR": str(drive_data),
			"CCFD_DRIVE_SYNC_DIR": str(drive_out),
			"CCFD_DEVICE": "cpu",
		},
	)
	res2 = run_experiment_suite(exp_path, runtime_env=env2, resume=True, smoke=True, registry={adapter.name: adapter})
	assert res2[0]["status"] == "completed"
	assert adapter.calls == 1
	assert (ssd_out_2 / "iss-001_drive_sync" / "e-commerce-fraud__dummy_drive_test" / "metrics.json").exists()


def test_colab_yaml_defaults_drive_folders_and_auto_mounts_drive(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""Default --env colab from Local mounts Drive and uses user's default dataset & output folder IDs."""
	raw_colab = yaml.safe_load((DEFAULT_ENV_CONFIG_DIR / "colab.yaml").read_text(encoding="utf-8"))
	assert raw_colab["drive_data_dir"] == "1L9Qid57-vuR9MA7nyKnG6X9cfFxnWOrO"
	assert raw_colab["drive_sync_dir"] == "1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL"
	assert raw_colab["colab_cli"]["mount_drive"] is True

	exp_path = tmp_path / "exp.yaml"
	exp_path.write_text(
		yaml.safe_dump({
			"exp_id": "iss-001_default_drive",
			"datasets": [{"name": "tiny", "path": "tiny.parquet"}],
			"models": [{"name": "xgboost"}],
		}),
		encoding="utf-8",
	)

	captured: dict[str, Any] = {}

	def _fake_dispatch(exp_config_path, remote_cfg, resume=False, smoke=False, repo_root=None):
		captured["remote_cfg"] = remote_cfg
		return tmp_path / "out"

	monkeypatch.delenv("CCFD_IN_COLAB_VM", raising=False)
	monkeypatch.delenv("COLAB_RELEASE_TAG", raising=False)
	monkeypatch.delenv("COLAB_GPU", raising=False)
	monkeypatch.setattr("usfds_experiments.run.dispatch_to_colab_vm", _fake_dispatch)

	run_main(["--exp", str(exp_path), "--env", "colab", "--smoke"])
	rc = captured["remote_cfg"]
	assert rc.mount_drive is True
	assert rc.drive_data_dir == "1L9Qid57-vuR9MA7nyKnG6X9cfFxnWOrO"
	assert rc.drive_sync_dir == "1zOu5sBQlevUlZUBhRTONoeVIatCiHsbL"

	# Explicit --no-mount-drive disables drivemount
	run_main(["--exp", str(exp_path), "--env", "colab", "--no-mount-drive", "--smoke"])
	assert captured["remote_cfg"].mount_drive is False
