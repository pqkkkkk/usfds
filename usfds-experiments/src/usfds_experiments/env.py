"""Runtime environment auto-detection and YAML profile resolution (Local vs Colab CLI)."""
from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional
import warnings

import yaml

from usfds_experiments.drive import DEFAULT_DRIVE_ROOT, parse_drive_folder_id, resolve_drive_folder_spec

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_CONFIG_DIR = PACKAGE_ROOT / "configs" / "env"


@dataclass(frozen=True)
class RuntimeEnv:
	"""Resolved infrastructure settings for an experiment run."""

	env_name: str
	data_dir: Path
	output_dir: Path
	split_cache_dir: Path
	drive_sync_dir: Optional[Path]
	device: str
	use_amp: bool
	num_workers: int
	profile_path: Path
	drive_data_dir: Optional[Path] = None

	def to_dict(self) -> Dict[str, Any]:
		return {
			"drive_data_dir": str(self.drive_data_dir) if self.drive_data_dir else None,
			"env_name": self.env_name,
			"data_dir": str(self.data_dir),
			"output_dir": str(self.output_dir),
			"split_cache_dir": str(self.split_cache_dir),
			"drive_sync_dir": str(self.drive_sync_dir) if self.drive_sync_dir else None,
			"device": self.device,
			"use_amp": self.use_amp,
			"num_workers": self.num_workers,
			"profile_path": str(self.profile_path),
		}


def is_running_in_colab(environ: Optional[Mapping[str, str]] = None) -> bool:
	"""Return True iff the current Python process is executing inside a Google Colab VM."""
	env_map = os.environ if environ is None else environ
	if env_map.get("CCFD_IN_COLAB_VM") == "1":
		return True
	if env_map.get("COLAB_RELEASE_TAG") or env_map.get("COLAB_GPU"):
		return True
	if environ is None and Path("/content").is_dir() and importlib.util.find_spec("google.colab") is not None:
		return True
	return False


def detect_env_name(
	requested: str = "auto",
	environ: Optional[Mapping[str, str]] = None,
) -> str:
	"""Detect whether the process is running on Google Colab or Local."""
	env_map = os.environ if environ is None else environ
	candidate = (requested or "auto").strip().lower()
	if candidate in {"local", "colab"}:
		return candidate
	if candidate != "auto":
		raise ValueError(f"Unsupported env profile '{requested}'. Expected 'auto', 'local', or 'colab'.")

	env_var = env_map.get("CCFD_ENV", "auto").strip().lower()
	if env_var in {"local", "colab"}:
		return env_var

	if is_running_in_colab(environ=environ):
		return "colab"
	return "local"


def resolve_device(requested: str = "auto") -> str:
	"""Resolve compute device string ('cuda', 'mps', or 'cpu') safely without hard torch requirement."""
	req = (requested or "auto").strip().lower()
	if req in {"cpu", "cuda", "mps"}:
		return req
	if req != "auto":
		raise ValueError(f"Unsupported device '{requested}'. Expected 'auto', 'cuda', 'mps', or 'cpu'.")

	try:
		import torch

		if torch.cuda.is_available():
			return "cuda"
		mps_backend = getattr(torch.backends, "mps", None)
		if mps_backend is not None and mps_backend.is_available():
			return "mps"
	except Exception:
		pass
	return "cpu"


def _resolve_drive_dir(env_map: Mapping[str, str], var_name: str, yaml_value: Any) -> Optional[Path]:
	"""Resolve a Drive folder (ID / URL / path) from env var (empty string disables) or YAML default.

	Folder IDs need mounted Drive; if it is not mounted the Drive feature is disabled with a warning.
	"""
	raw = env_map.get(var_name)
	if raw is None:
		raw = yaml_value
	if not raw:
		return None
	spec = str(raw)
	if parse_drive_folder_id(spec) is None:
		return Path(spec)
	if not DEFAULT_DRIVE_ROOT.is_dir():
		warnings.warn(
			f"{var_name}: Drive folder '{spec}' ignored because Google Drive is not mounted at {DEFAULT_DRIVE_ROOT}.",
			stacklevel=3,
		)
		return None
	return resolve_drive_folder_spec(spec)


def resolve_runtime_env(
	env_override: str = "auto",
	config_root: Optional[Path] = None,
	environ: Optional[Mapping[str, str]] = None,
) -> RuntimeEnv:
	"""Load local.yaml or colab.yaml and apply CCFD_* environment variable overrides."""
	env_map = os.environ if environ is None else environ
	env_name = detect_env_name(requested=env_override, environ=env_map)

	env_dir = Path(config_root) if config_root is not None else DEFAULT_ENV_CONFIG_DIR
	profile_path = env_dir / f"{env_name}.yaml"
	if not profile_path.exists():
		raise FileNotFoundError(f"Runtime environment profile not found: {profile_path}")

	raw_cfg: Dict[str, Any] = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}

	data_dir = Path(env_map.get("CCFD_DATA_DIR") or raw_cfg.get("data_dir", "./usfds-experiments/dataset"))
	output_dir = Path(env_map.get("CCFD_OUTPUT_DIR") or raw_cfg.get("output_dir", "./usfds-experiments/outputs"))
	split_cache_raw = env_map.get("CCFD_SPLIT_CACHE_DIR") or raw_cfg.get("split_cache_dir")
	split_cache_dir = Path(split_cache_raw) if split_cache_raw else (data_dir / ".split_cache")

	drive_sync_dir = _resolve_drive_dir(env_map, "CCFD_DRIVE_SYNC_DIR", raw_cfg.get("drive_sync_dir"))
	drive_data_dir = _resolve_drive_dir(env_map, "CCFD_DRIVE_DATA_DIR", raw_cfg.get("drive_data_dir"))

	requested_device = env_map.get("CCFD_DEVICE") or str(raw_cfg.get("device", "auto"))
	device = resolve_device(requested_device)

	use_amp = bool(raw_cfg.get("use_amp", False)) and device == "cuda"
	num_workers = int(raw_cfg.get("num_workers", 0))

	return RuntimeEnv(
		env_name=env_name,
		data_dir=data_dir,
		output_dir=output_dir,
		split_cache_dir=split_cache_dir,
		drive_sync_dir=drive_sync_dir,
		device=device,
		use_amp=use_amp,
		num_workers=num_workers,
		profile_path=profile_path,
		drive_data_dir=drive_data_dir,
	)
