"""Unified Local + Colab CLI experiment runner reusing usfds-core MetricEvaluator."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
import polars as pl
from sklearn.metrics import roc_curve
import yaml

from usfds_core.services.training.evaluators.metric_evaluator import MetricEvaluator
from usfds_experiments.colab_remote import (
	ColabRemoteConfig,
	dispatch_to_colab_vm,
	load_colab_cli_defaults,
)
from usfds_experiments.data import extract_binary_labels
from usfds_experiments.drive import restore_run_from_drive, sync_dataset_from_drive
from usfds_experiments.env import (
	DEFAULT_ENV_CONFIG_DIR,
	RuntimeEnv,
	is_running_in_colab,
	resolve_runtime_env,
)
from usfds_experiments.models.base import MODEL_REGISTRY, ExperimentPrediction, ModelAdapter
from usfds_experiments.seed import set_global_seed
from usfds_experiments.splits import prepare_temporal_splits


def _get_git_commit() -> Optional[str]:
	try:
		proc = subprocess.run(
			["git", "rev-parse", "--short", "HEAD"],
			capture_output=True,
			text=True,
			timeout=3,
			check=False,
		)
		if proc.returncode == 0:
			return proc.stdout.strip() or None
	except Exception:
		pass
	return None


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp_path = path.with_suffix(path.suffix + ".tmp")
	content = json.dumps(payload, indent=2, allow_nan=False)
	tmp_path.write_text(content, encoding="utf-8")
	os.replace(tmp_path, path)


def _atomic_write_yaml(path: Path, payload: Dict[str, Any]) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp_path = path.with_suffix(path.suffix + ".tmp")
	tmp_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
	os.replace(tmp_path, path)


def _load_existing_result(metrics_path: Path, expected_smoke: bool) -> Optional[Dict[str, Any]]:
	if not metrics_path.exists():
		return None
	try:
		data = json.loads(metrics_path.read_text(encoding="utf-8"))
		if (
			isinstance(data, dict)
			and data.get("status") in {"completed", "skipped"}
			and bool(data.get("smoke", False)) == bool(expected_smoke)
		):
			return data
	except Exception:
		return None
	return None


def _sync_run_to_drive(run_dir: Path, drive_sync_dir: Optional[Path], exp_id: str, run_key: str) -> None:
	if drive_sync_dir is None:
		return
	dest_dir = drive_sync_dir / exp_id / run_key
	dest_dir.mkdir(parents=True, exist_ok=True)
	for filename in ("metrics.json", "config_resolved.yaml", "val_probs.npy", "test_probs.npy"):
		src = run_dir / filename
		if src.exists():
			shutil.copy2(src, dest_dir / filename)


def _validate_probabilities(probs: np.ndarray, expected_len: int, split_name: str) -> np.ndarray:
	arr = np.asarray(probs, dtype=np.float64).reshape(-1)
	if len(arr) != expected_len:
		raise ValueError(
			f"Adapter returned {len(arr)} probabilities for {split_name}, expected {expected_len}."
		)
	if not np.all(np.isfinite(arr)):
		raise ValueError(f"Adapter returned non-finite probabilities for {split_name}.")
	return np.clip(arr, 0.0, 1.0)


def _extract_val_threshold(val_metrics: Dict[str, Any], preset_key: str, default: float = 0.5) -> float:
	recs = val_metrics.get("recommended_thresholds") or {}
	entry = recs.get(preset_key)
	if isinstance(entry, dict) and entry.get("threshold") is not None:
		return float(entry["threshold"])
	return float(default)


def _compute_recall_at_fpr(y_true: np.ndarray, y_prob: np.ndarray, max_fpr: float) -> Optional[float]:
	if len(y_true) == 0 or len(np.unique(y_true)) < 2:
		return None
	fpr, tpr, _ = roc_curve(y_true, y_prob)
	mask = fpr <= max_fpr
	if not np.any(mask):
		return 0.0
	return round(float(np.max(tpr[mask])), 4)


def load_experiment_config(exp_path: Path) -> Dict[str, Any]:
	"""Load and validate an experiment suite YAML configuration."""
	if not exp_path.exists():
		raise FileNotFoundError(f"Experiment config not found: {exp_path}")
	cfg = yaml.safe_load(exp_path.read_text(encoding="utf-8"))
	if not isinstance(cfg, dict):
		raise ValueError(f"Experiment config must be a YAML mapping: {exp_path}")
	if not cfg.get("exp_id"):
		raise ValueError(f"Experiment config missing required 'exp_id': {exp_path}")
	if not cfg.get("datasets") or not cfg.get("models"):
		raise ValueError(f"Experiment config must define non-empty 'datasets' and 'models': {exp_path}")
	return cfg


def _resolve_dataset_path(raw_path: str, data_dir: Path) -> Path:
	candidate = Path(raw_path)
	if candidate.is_absolute():
		return candidate
	return data_dir / candidate


def _ensure_builtin_adapters_registered() -> None:
	"""Import built-in model adapter modules so MODEL_REGISTRY is populated."""
	import usfds_experiments.models  # noqa: F401


def run_experiment_suite(
	exp_config_path: Path,
	runtime_env: Optional[RuntimeEnv] = None,
	resume: bool = False,
	smoke: bool = False,
	registry: Optional[Mapping[str, ModelAdapter]] = None,
) -> List[Dict[str, Any]]:
	"""Execute all (dataset, model) pairs defined in an experiment YAML."""
	cfg = load_experiment_config(exp_config_path)
	env = runtime_env if runtime_env is not None else resolve_runtime_env()
	if registry is None:
		_ensure_builtin_adapters_registered()
		active_registry: Mapping[str, ModelAdapter] = MODEL_REGISTRY
	else:
		active_registry = {k.strip().lower(): v for k, v in registry.items()}

	exp_id = str(cfg["exp_id"])
	seed = int(cfg.get("seed", 42))
	split_cfg = cfg.get("split") or {}
	test_size = float(split_cfg.get("test_size", 0.15))
	val_size = float(split_cfg.get("val_size", 0.15))
	git_commit = _get_git_commit()

	results: List[Dict[str, Any]] = []

	for ds_cfg in cfg["datasets"]:
		dataset_name = str(ds_cfg["name"])
		dataset_path = _resolve_dataset_path(str(ds_cfg["path"]), env.data_dir)
		col_overrides = ds_cfg.get("columns")

		# Drive FUSE is slow: copy the dataset to the local SSD once per VM.
		if env.drive_data_dir is not None and not dataset_path.exists() and not Path(str(ds_cfg["path"])).is_absolute():
			sync_dataset_from_drive(str(ds_cfg["path"]), env.data_dir, env.drive_data_dir, dataset_name)

		train_file, val_file, test_file, schema = prepare_temporal_splits(
			dataset_name=dataset_name,
			input_path=dataset_path,
			cache_dir=env.split_cache_dir,
			test_size=test_size,
			val_size=val_size,
			column_overrides=col_overrides,
		)

		y_train = extract_binary_labels(
			pl.read_parquet(train_file, columns=[schema.target_col])[schema.target_col]
		)
		y_val = extract_binary_labels(
			pl.read_parquet(val_file, columns=[schema.target_col])[schema.target_col]
		)
		y_test = extract_binary_labels(
			pl.read_parquet(test_file, columns=[schema.target_col])[schema.target_col]
		)
		if len(np.unique(y_train)) < 2:
			raise ValueError(
				f"Dataset '{dataset_name}' training split has fewer than 2 classes "
				f"(unique={np.unique(y_train).tolist()}); cannot train binary classifier."
			)

		for model_cfg in cfg["models"]:
			model_name = str(model_cfg["name"]).strip().lower()
			variant = model_cfg.get("variant")
			run_key = f"{dataset_name}__{model_name}" + (f"__{variant}" if variant else "")
			run_dir = env.output_dir / exp_id / run_key
			metrics_path = run_dir / "metrics.json"

			if resume:
				# Fresh VM: pull a previously mirrored result from Drive instead of retraining.
				if not metrics_path.exists() and env.drive_sync_dir is not None:
					restore_run_from_drive(env.drive_sync_dir / exp_id / run_key, run_dir)
				existing = _load_existing_result(metrics_path, expected_smoke=smoke)
				if existing is not None:
					results.append(existing)
					continue

			if model_name not in active_registry:
				raise KeyError(
					f"Unknown model adapter '{model_name}'. Available: {sorted(active_registry.keys())}"
				)
			adapter = active_registry[model_name]

			hparams = dict(model_cfg.get("hyperparameters") or {})
			if env.use_amp and "use_amp" not in hparams:
				hparams["use_amp"] = True

			resolved_snapshot: Dict[str, Any] = {
				"exp_id": exp_id,
				"run_key": run_key,
				"dataset": dataset_name,
				"dataset_path": str(dataset_path),
				"model": model_name,
				"variant": variant,
				"seed": seed,
				"smoke": smoke,
				"split": {"test_size": test_size, "val_size": val_size},
				"schema": schema.to_dict(),
				"hyperparameters": hparams,
				"runtime_env": env.to_dict(),
				"git_commit": git_commit,
			}

			missing_roles = sorted(set(adapter.required_roles) - set(schema.present_roles))
			if missing_roles:
				skip_payload: Dict[str, Any] = {
					"status": "skipped",
					"skipped_reason": f"missing {', '.join(missing_roles)}",
					"exp_id": exp_id,
					"run_key": run_key,
					"dataset": dataset_name,
					"model": model_name,
					"variant": variant,
					"seed": seed,
					"smoke": smoke,
					"git_commit": git_commit,
					"timestamp_utc": datetime.now(timezone.utc).isoformat(),
				}
				run_dir.mkdir(parents=True, exist_ok=True)
				_atomic_write_yaml(run_dir / "config_resolved.yaml", resolved_snapshot)
				_atomic_write_json(metrics_path, skip_payload)
				_sync_run_to_drive(run_dir, env.drive_sync_dir, exp_id, run_key)
				results.append(skip_payload)
				continue

			set_global_seed(seed)
			run_dir.mkdir(parents=True, exist_ok=True)
			pred: ExperimentPrediction = adapter.run_experiment(
				train_file=train_file,
				val_file=val_file,
				test_file=test_file,
				artifact_dir=run_dir / "artifacts",
				schema=schema,
				hyperparameters=hparams,
				device=env.device,
				seed=seed,
				smoke=smoke,
			)

			val_prob = _validate_probabilities(pred.val_prob, len(y_val), "val")
			test_prob = _validate_probabilities(pred.test_prob, len(y_test), "test")

			np.save(run_dir / "val_probs.npy", val_prob.astype(np.float32))
			np.save(run_dir / "test_probs.npy", test_prob.astype(np.float32))

			# Delegate all metric computation strictly to usfds-core MetricEvaluator.
			if len(y_val) > 0:
				val_pred_05 = (val_prob >= 0.5).astype(int)
				val_metrics = MetricEvaluator.evaluate(y_val, val_pred_05, y_prob=val_prob)
				t_best_f1 = _extract_val_threshold(val_metrics, "best_f1", default=0.5)
				t_best_f2 = _extract_val_threshold(val_metrics, "best_f2", default=0.5)
			else:
				t_best_f1 = 0.5
				t_best_f2 = 0.5

			if len(y_test) > 0:
				test_pred_05 = (test_prob >= 0.5).astype(int)
				test_prob_metrics = MetricEvaluator.evaluate(y_test, test_pred_05, y_prob=test_prob)
				test_ranking = {
					"pr_auc": test_prob_metrics.get("pr_auc"),
					"roc_auc": test_prob_metrics.get("roc_auc"),
					"precision_at_100": test_prob_metrics.get("precision_at_100"),
					"precision_at_0_2_recall": test_prob_metrics.get("precision_at_0_2_recall"),
					"precision_at_k": test_prob_metrics.get("precision_at_k"),
					"recall_at_fpr_1pct": _compute_recall_at_fpr(y_test, test_prob, 0.01),
					"recall_at_fpr_5pct": _compute_recall_at_fpr(y_test, test_prob, 0.05),
				}
				test_default_05 = MetricEvaluator.evaluate_at_threshold(y_test, test_prob, threshold=0.5)
				test_default_05.update({
					"pr_auc": test_ranking["pr_auc"],
					"roc_auc": test_ranking["roc_auc"],
					"precision_at_100": test_ranking["precision_at_100"],
					"precision_at_0_2_recall": test_ranking["precision_at_0_2_recall"],
					"recall_at_fpr_1pct": test_ranking["recall_at_fpr_1pct"],
					"recall_at_fpr_5pct": test_ranking["recall_at_fpr_5pct"],
				})
				test_val_tuned_f1 = MetricEvaluator.evaluate_at_threshold(y_test, test_prob, threshold=t_best_f1)
				test_val_tuned_f2 = MetricEvaluator.evaluate_at_threshold(y_test, test_prob, threshold=t_best_f2)
			else:
				test_ranking = {}
				test_default_05 = {}
				test_val_tuned_f1 = {}
				test_val_tuned_f2 = {}

			payload: Dict[str, Any] = {
				"status": "completed",
				"exp_id": exp_id,
				"run_key": run_key,
				"dataset": dataset_name,
				"model": model_name,
				"variant": variant,
				"seed": seed,
				"smoke": smoke,
				"device": env.device,
				"git_commit": git_commit,
				"timestamp_utc": datetime.now(timezone.utc).isoformat(),
				"train_time_sec": round(float(pred.train_time_sec), 4),
				"infer_latency_ms": round(float(pred.infer_latency_ms), 6),
				"val_thresholds": {
					"default": 0.5,
					"best_f1": t_best_f1,
					"best_f2": t_best_f2,
				},
				"test_ranking": test_ranking,
				"test_default_05": test_default_05,
				"test_val_tuned_f1": test_val_tuned_f1,
				"test_val_tuned_f2": test_val_tuned_f2,
				"extra_meta": MetricEvaluator._sanitize_for_json(pred.extra_meta),
			}

			_atomic_write_yaml(run_dir / "config_resolved.yaml", resolved_snapshot)
			_atomic_write_json(metrics_path, payload)
			_sync_run_to_drive(run_dir, env.drive_sync_dir, exp_id, run_key)
			results.append(payload)

	return results


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
	parser = argparse.ArgumentParser(
		description="Run standardized USFDS thesis experiments across Local and Google Colab CLI."
	)
	parser.add_argument("--exp", required=True, type=Path, help="Path to experiment YAML config.")
	parser.add_argument(
		"--env",
		default="auto",
		choices=["auto", "local", "colab"],
		help="Runtime environment profile (default: auto).",
	)
	parser.add_argument(
		"--resume",
		action="store_true",
		help="Skip dataset/model pairs that already have a valid metrics.json.",
	)
	parser.add_argument(
		"--smoke",
		action="store_true",
		help="Run fast smoke configuration (minimal epochs/trees) for protocol verification.",
	)
	# Remote Google Colab VM options (used when --env colab is invoked from a Local machine)
	parser.add_argument(
		"--colab-session",
		default=None,
		help="Colab CLI session name (default: auto-generated 'usfds-<hex>').",
	)
	parser.add_argument(
		"--colab-gpu",
		default=None,
		help="Colab GPU accelerator (T4, L4, G4, A100, H100, or 'none' for CPU; default from colab.yaml).",
	)
	parser.add_argument(
		"--colab-high-mem",
		action="store_true",
		help="Request high-RAM Colab VM shape (requires Colab Pro/Pro+).",
	)
	parser.add_argument(
		"--colab-auth",
		default=None,
		choices=["oauth2", "adc"],
		help="Authentication strategy passed to `colab --auth`.",
	)
	parser.add_argument(
		"--colab-timeout",
		type=int,
		default=None,
		help="Idle output timeout in seconds for `colab exec` (0 = unlimited; default: 0).",
	)
	parser.add_argument(
		"--mount-drive",
		action=argparse.BooleanOptionalAction,
		default=None,
		help="Run `colab drivemount` before executing (interactive OAuth on first mount; "
		"default from colab.yaml `colab_cli.mount_drive`, i.e. on). Use --no-mount-drive to disable.",
	)
	parser.add_argument(
		"--reuse-session",
		action="store_true",
		help="Attach to an existing `--colab-session` instead of creating/stopping a new VM.",
	)
	parser.add_argument(
		"--keep-session",
		action="store_true",
		help="Keep the newly provisioned Colab VM alive after the run finishes.",
	)
	parser.add_argument(
		"--upload-data",
		type=Path,
		default=None,
		help="Optional local dataset file or folder uploaded directly to /content/data on Colab.",
	)
	parser.add_argument(
		"--force-bootstrap",
		action="store_true",
		help="Re-run bootstrap_colab.sh even on a reused Colab session.",
	)
	return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
	args = parse_args(argv)

	# When user runs `--env colab` from a Local machine (not inside a Colab VM),
	# orchestrate a remote Colab VM via Google's official `colab` CLI.
	if args.env == "colab" and not is_running_in_colab():
		defaults = load_colab_cli_defaults(DEFAULT_ENV_CONFIG_DIR / "colab.yaml")
		local_env = resolve_runtime_env(env_override="local")
		colab_yaml = yaml.safe_load((DEFAULT_ENV_CONFIG_DIR / "colab.yaml").read_text(encoding="utf-8")) or {}
		mount_drive = bool(args.mount_drive if args.mount_drive is not None else defaults.get("mount_drive", False))
		# Env var overrides YAML; an empty value disables. Drive folders only apply when Drive is mounted.
		drive_data_dir = os.environ.get("CCFD_DRIVE_DATA_DIR", colab_yaml.get("drive_data_dir")) if mount_drive else None
		drive_sync_dir = os.environ.get("CCFD_DRIVE_SYNC_DIR", colab_yaml.get("drive_sync_dir")) if mount_drive else None
		remote_cfg = ColabRemoteConfig(
			session=args.colab_session,
			gpu=args.colab_gpu if args.colab_gpu is not None else str(defaults.get("gpu", "T4")),
			high_mem=bool(args.colab_high_mem or defaults.get("high_mem", False)),
			auth=args.colab_auth or (str(defaults["auth"]) if defaults.get("auth") else None),
			timeout=int(args.colab_timeout if args.colab_timeout is not None else defaults.get("timeout", 0)),
			mount_drive=mount_drive,
			drive_data_dir=str(drive_data_dir) if drive_data_dir else None,
			drive_sync_dir=str(drive_sync_dir) if drive_sync_dir else None,
			reuse_session=bool(args.reuse_session),
			keep_session=bool(args.keep_session),
			force_bootstrap=bool(args.force_bootstrap),
			install_pyg=bool(defaults.get("install_pyg", True)),
			upload_data=args.upload_data,
			local_output_dir=local_env.output_dir,
		)
		out_dir = dispatch_to_colab_vm(
			exp_config_path=args.exp,
			remote_cfg=remote_cfg,
			resume=args.resume,
			smoke=args.smoke,
		)
		print(f"[usfds-experiments] Remote Colab run finished. Results synced to: {out_dir}")
		return

	runtime_env = resolve_runtime_env(env_override=args.env)
	results = run_experiment_suite(
		exp_config_path=args.exp,
		runtime_env=runtime_env,
		resume=args.resume,
		smoke=args.smoke,
	)
	completed = sum(1 for r in results if r.get("status") == "completed")
	skipped = sum(1 for r in results if r.get("status") == "skipped")
	print(f"[usfds-experiments] Finished {len(results)} runs ({completed} completed, {skipped} skipped).")


if __name__ == "__main__":
	main()
