"""Local-to-Colab VM orchestrator powered by Google's official `colab` CLI (google-colab-cli).

When `python -m usfds_experiments.run --exp ... --env colab` is invoked from a Local machine
(outside a Colab VM), this module:
1. Provisions (or reuses) a Colab VM session via `colab new -s <session> [--gpu T4] [--high-mem]`.
2. Optionally mounts Google Drive via `colab drivemount -s <session>`.
3. Uploads a lightweight bundle of `usfds-core` + `usfds-experiments` + target `--exp` YAML
   (and optional local dataset files) via `colab upload`.
4. Runs `bootstrap_colab.sh` + `python3 -m usfds_experiments.run --env colab` inside the VM
   via `colab exec --timeout 0 --env CCFD_IN_COLAB_VM=1 ...`.
5. Downloads lightweight results (`metrics.json`, `config_resolved.yaml`) back to Local via
   `colab download` and extracts them under local `output_dir / <exp_id>`.
6. Always releases the VM via `colab stop -s <session>` in `finally` unless `--keep-session`
   or `--reuse-session` is requested.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from typing import Dict, List, Optional
import uuid

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = PACKAGE_ROOT.parent

_EXCLUDED_DIR_NAMES = frozenset({
	"__pycache__",
	".pytest_cache",
	".venv",
	"venv",
	"dataset",
	"outputs",
	"build",
	"dist",
})


@dataclass(frozen=True)
class ColabRemoteConfig:
	"""Connection and lifecycle options for `google-colab-cli`."""

	session: Optional[str] = None
	gpu: Optional[str] = "T4"
	high_mem: bool = False
	auth: Optional[str] = None  # None (use colab default) | "oauth2" | "adc"
	config_path: Optional[str] = None
	timeout: int = 0  # 0 = no idle timeout during long training epochs
	mount_drive: bool = False
	reuse_session: bool = False
	keep_session: bool = False
	force_bootstrap: bool = False
	install_pyg: bool = True
	upload_data: Optional[Path] = None
	drive_data_dir: Optional[str] = None
	drive_sync_dir: Optional[str] = None
	local_output_dir: Path = PACKAGE_ROOT / "outputs"


def _colab_base_cmd(cfg: ColabRemoteConfig) -> List[str]:
	cmd = ["colab"]
	if cfg.auth:
		cmd.extend(["--auth", cfg.auth])
	if cfg.config_path:
		cmd.extend(["--config", cfg.config_path])
	return cmd


def _run_colab_cmd(cmd: List[str], check: bool = True) -> subprocess.CompletedProcess:
	proc = subprocess.run(cmd, check=False)
	if check and proc.returncode != 0:
		raise RuntimeError(f"Colab CLI command failed (exit {proc.returncode}): {' '.join(cmd)}")
	return proc


def _tar_filter(info: tarfile.TarInfo) -> Optional[tarfile.TarInfo]:
	parts = Path(info.name).parts
	if any(p in _EXCLUDED_DIR_NAMES or p.endswith(".egg-info") for p in parts):
		return None
	if info.name.endswith((".pyc", ".pyo", ".DS_Store")):
		return None
	return info


def _pack_workspace_bundle(repo_root: Path, exp_config_path: Path, dest_tar: Path) -> None:
	"""Create a compact tar.gz of usfds-core + usfds-experiments + target experiment YAML."""
	include_paths = [
		repo_root / "usfds-core" / "pyproject.toml",
		repo_root / "usfds-core" / "src",
		repo_root / "usfds-experiments" / "pyproject.toml",
		repo_root / "usfds-experiments" / "requirements-colab.txt",
		repo_root / "usfds-experiments" / "scripts",
		repo_root / "usfds-experiments" / "configs",
		repo_root / "usfds-experiments" / "src",
	]
	with tarfile.open(dest_tar, "w:gz") as tf:
		for path in include_paths:
			if path.exists():
				arcname = path.relative_to(repo_root).as_posix()
				tf.add(path, arcname=arcname, filter=_tar_filter)
		tf.add(exp_config_path, arcname="_remote_exp.yaml")


def _safe_extract_tar(tar_path: Path, target_dir: Path) -> None:
	"""Extract tar.gz while guarding against path traversal."""
	target_resolved = target_dir.resolve()
	target_resolved.mkdir(parents=True, exist_ok=True)
	with tarfile.open(tar_path, "r:gz") as tf:
		for member in tf.getmembers():
			dest_path = (target_resolved / member.name).resolve()
			if not str(dest_path).startswith(str(target_resolved)):
				raise ValueError(f"Refusing unsafe tar member path: {member.name}")
		tf.extractall(path=target_resolved, filter="data")


def _build_remote_driver_script(
	exp_id: str,
	resume: bool,
	smoke: bool,
	force_bootstrap: bool,
) -> str:
	"""Generate Python driver executed inside the Colab VM kernel via `colab exec -f`."""
	return f"""import os
import subprocess
import sys
import tarfile
from pathlib import Path

workspace = Path("/content/usfds")
bundle = Path("/content/usfds_bundle.tar.gz")
workspace.mkdir(parents=True, exist_ok=True)

with tarfile.open(bundle, "r:gz") as tf:
	tf.extractall(path=workspace, filter="data")

marker = workspace / ".colab_bootstrapped"
force_boot = {force_bootstrap!r}
if force_boot or not marker.exists():
	subprocess.run(
		["bash", str(workspace / "usfds-experiments" / "scripts" / "bootstrap_colab.sh")],
		check=True,
	)
	marker.write_text("ok\\n", encoding="utf-8")

run_cmd = [
	sys.executable,
	"-m",
	"usfds_experiments.run",
	"--exp",
	str(workspace / "_remote_exp.yaml"),
	"--env",
	"colab",
]
if {resume!r}:
	run_cmd.append("--resume")
if {smoke!r}:
	run_cmd.append("--smoke")

subprocess.run(run_cmd, check=True)

exp_out = Path(os.environ.get("CCFD_OUTPUT_DIR", "/content/outputs")) / {exp_id!r}
results_tar = Path("/content/usfds_results.tar.gz")
with tarfile.open(results_tar, "w:gz") as tf:
	if exp_out.exists():
		for item in sorted(exp_out.rglob("*")):
			if item.is_file() and item.name in {{"metrics.json", "config_resolved.yaml"}}:
				arcname = (Path({exp_id!r}) / item.relative_to(exp_out)).as_posix()
				tf.add(item, arcname=arcname)
print(f"[usfds-colab] Packed results to {{results_tar}}")
"""


def _upload_local_data(base_cmd: List[str], session: str, local_data: Path) -> None:
	if not local_data.exists():
		raise FileNotFoundError(f"--upload-data path not found: {local_data}")
	if local_data.is_file():
		remote_path = f"/content/data/{local_data.name}"
		_run_colab_cmd([*base_cmd, "upload", "-s", session, str(local_data), remote_path])
		return

	for file_path in sorted(local_data.rglob("*")):
		if file_path.is_file() and file_path.suffix.lower() in {".parquet", ".pq", ".csv"}:
			rel = file_path.relative_to(local_data).as_posix()
			remote_path = f"/content/data/{rel}"
			_run_colab_cmd([*base_cmd, "upload", "-s", session, str(file_path), remote_path])


def load_colab_cli_defaults(profile_path: Path) -> Dict[str, object]:
	"""Read optional `colab_cli` defaults from configs/env/colab.yaml."""
	if not profile_path.exists():
		return {}
	raw = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
	section = raw.get("colab_cli")
	return dict(section) if isinstance(section, dict) else {}


def dispatch_to_colab_vm(
	exp_config_path: Path,
	remote_cfg: ColabRemoteConfig,
	resume: bool = False,
	smoke: bool = False,
	repo_root: Optional[Path] = None,
) -> Path:
	"""Provision/attach to a Google Colab VM via `colab` CLI, run the experiment, and fetch results."""
	if shutil.which("colab") is None:
		raise RuntimeError(
			"Google Colab CLI ('colab') not found in PATH. "
			"Install it with: uv tool install google-colab-cli"
		)

	if not exp_config_path.exists():
		raise FileNotFoundError(f"Experiment config not found: {exp_config_path}")

	exp_meta = yaml.safe_load(exp_config_path.read_text(encoding="utf-8")) or {}
	exp_id = str(exp_meta.get("exp_id") or exp_config_path.stem)

	root = repo_root if repo_root is not None else REPO_ROOT
	if remote_cfg.reuse_session and not remote_cfg.session:
		raise ValueError("--reuse-session requires an explicit --colab-session <name>.")
	session = remote_cfg.session or f"usfds-{uuid.uuid4().hex[:6]}"
	base_cmd = _colab_base_cmd(remote_cfg)
	created_session = False

	try:
		# 1. Provision a new Colab VM session unless reusing an active one
		if not remote_cfg.reuse_session:
			new_cmd = [*base_cmd, "new", "-s", session]
			if remote_cfg.gpu and remote_cfg.gpu.lower() != "none":
				new_cmd.extend(["--gpu", remote_cfg.gpu])
			if remote_cfg.high_mem:
				new_cmd.append("--high-mem")
			_run_colab_cmd(new_cmd)
			created_session = True

		# 2. Optional interactive Google Drive mount
		if remote_cfg.mount_drive:
			_run_colab_cmd([*base_cmd, "drivemount", "-s", session])

		with tempfile.TemporaryDirectory(prefix="usfds-colab-") as tmp_str:
			tmp_dir = Path(tmp_str)

			# 3. Pack and upload minimal code + experiment YAML bundle
			bundle_tar = tmp_dir / "usfds_bundle.tar.gz"
			_pack_workspace_bundle(root, exp_config_path, bundle_tar)
			_run_colab_cmd([
				*base_cmd,
				"upload",
				"-s",
				session,
				str(bundle_tar),
				"/content/usfds_bundle.tar.gz",
			])

			# 3b. Optional direct local dataset upload (works without Drive mount)
			if remote_cfg.upload_data is not None:
				_upload_local_data(base_cmd, session, remote_cfg.upload_data)

			# 4. Build driver script and execute on Colab VM kernel
			driver_path = tmp_dir / "remote_driver.py"
			driver_path.write_text(
				_build_remote_driver_script(
					exp_id=exp_id,
					resume=resume,
					smoke=smoke,
					force_bootstrap=remote_cfg.force_bootstrap,
				),
				encoding="utf-8",
			)

			exec_cmd = [
				*base_cmd,
				"exec",
				"-s",
				session,
				"--timeout",
				str(int(remote_cfg.timeout)),
				"--env",
				"CCFD_IN_COLAB_VM=1",
				"--env",
				f"CCFD_INSTALL_PYG={'1' if remote_cfg.install_pyg else '0'}",
			]
			drive_data = remote_cfg.drive_data_dir or os.environ.get("CCFD_DRIVE_DATA_DIR")
			if drive_data:
				exec_cmd.extend(["--env", f"CCFD_DRIVE_DATA_DIR={drive_data}"])
			elif not remote_cfg.mount_drive:
				exec_cmd.extend(["--env", "CCFD_DRIVE_DATA_DIR="])
			drive_sync = remote_cfg.drive_sync_dir or os.environ.get("CCFD_DRIVE_SYNC_DIR")
			if drive_sync:
				exec_cmd.extend(["--env", f"CCFD_DRIVE_SYNC_DIR={drive_sync}"])
			elif not remote_cfg.mount_drive:
				# Drive not mounted: disable Drive mirror on VM; results are fetched via `colab download`.
				exec_cmd.extend(["--env", "CCFD_DRIVE_SYNC_DIR="])
			exec_cmd.extend(["-f", str(driver_path)])
			_run_colab_cmd(exec_cmd)

			# 5. Download lightweight metrics.json + config_resolved.yaml archive to Local
			local_results_tar = tmp_dir / "usfds_results.tar.gz"
			_run_colab_cmd([
				*base_cmd,
				"download",
				"-s",
				session,
				"/content/usfds_results.tar.gz",
				str(local_results_tar),
			])
			_safe_extract_tar(local_results_tar, remote_cfg.local_output_dir)

		return remote_cfg.local_output_dir / exp_id
	finally:
		# 6. Always release newly provisioned VM unless --keep-session is explicitly set
		if created_session and not remote_cfg.keep_session:
			_run_colab_cmd([*base_cmd, "stop", "-s", session], check=False)
