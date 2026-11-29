"""Unit tests for Local -> Google Colab VM orchestration via google-colab-cli."""
from __future__ import annotations

import json
from pathlib import Path
import tarfile
from typing import Any, List
import yaml

import pytest

from usfds_experiments.colab_remote import ColabRemoteConfig, dispatch_to_colab_vm
from usfds_experiments.env import is_running_in_colab


def _make_fake_results_tar(dest: Path, exp_id: str) -> None:
	dest.parent.mkdir(parents=True, exist_ok=True)
	tmp_dir = dest.parent / "_fake_remote_out"
	run_dir = tmp_dir / exp_id / "tiny__xgboost"
	run_dir.mkdir(parents=True, exist_ok=True)
	(run_dir / "metrics.json").write_text(
		json.dumps({"status": "completed", "exp_id": exp_id, "model": "xgboost"}),
		encoding="utf-8",
	)
	(run_dir / "config_resolved.yaml").write_text("exp_id: test\n", encoding="utf-8")
	with tarfile.open(dest, "w:gz") as tf:
		tf.add(tmp_dir / exp_id, arcname=exp_id)


def test_local_env_colab_dispatches_to_colab_cli_lifecycle(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""Verifies exact google-colab-cli lifecycle: new -> upload -> exec -> download -> stop."""
	exp_path = tmp_path / "exp.yaml"
	exp_path.write_text(
		yaml.safe_dump({
			"exp_id": "iss-001_colab_test",
			"datasets": [{"name": "tiny", "path": "tiny.parquet"}],
			"models": [{"name": "xgboost"}],
		}),
		encoding="utf-8",
	)
	local_out = tmp_path / "local_outputs"

	commands: List[List[str]] = []

	class _FakeCompleted:
		def __init__(self, returncode: int = 0) -> None:
			self.returncode = returncode

	def _fake_run(cmd: List[str], **kwargs: Any) -> _FakeCompleted:
		commands.append(list(cmd))
		# When download is invoked, materialize a fake results archive at the local target path
		if "download" in cmd:
			local_tar = Path(cmd[-1])
			_make_fake_results_tar(local_tar, "iss-001_colab_test")
		return _FakeCompleted(0)

	monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/colab" if name == "colab" else None)
	monkeypatch.setattr("subprocess.run", _fake_run)

	cfg = ColabRemoteConfig(
		session="usfds-test",
		gpu="T4",
		high_mem=True,
		auth="oauth2",
		timeout=0,
		mount_drive=False,
		reuse_session=False,
		keep_session=False,
		local_output_dir=local_out,
	)
	extracted_dir = dispatch_to_colab_vm(
		exp_config_path=exp_path,
		remote_cfg=cfg,
		resume=True,
		smoke=True,
	)

	assert extracted_dir == local_out / "iss-001_colab_test"
	assert (extracted_dir / "tiny__xgboost" / "metrics.json").exists()

	# Verify exact command ordering & verified google-colab-cli flags
	subcmds = [next(tok for tok in c[1:] if tok in {"new", "upload", "exec", "download", "stop", "drivemount"}) for c in commands]
	assert subcmds == ["new", "upload", "exec", "download", "stop"]

	new_cmd = commands[0]
	assert new_cmd[:3] == ["colab", "--auth", "oauth2"]
	assert "--gpu" in new_cmd and "T4" in new_cmd
	assert "--high-mem" in new_cmd
	assert "-s" in new_cmd and "usfds-test" in new_cmd

	exec_cmd = commands[2]
	assert "--timeout" in exec_cmd and "0" in exec_cmd
	assert any("CCFD_IN_COLAB_VM=1" in tok for tok in exec_cmd)


def test_colab_remote_stops_vm_on_exec_failure_unless_keep_session(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""Billable Colab VM must always be stopped on exec failure unless keep_session=True."""
	exp_path = tmp_path / "exp.yaml"
	exp_path.write_text(
		yaml.safe_dump({
			"exp_id": "iss-001_fail",
			"datasets": [{"name": "tiny", "path": "tiny.parquet"}],
			"models": [{"name": "xgboost"}],
		}),
		encoding="utf-8",
	)
	commands: List[List[str]] = []

	def _failing_run(cmd: List[str], **kwargs: Any) -> Any:
		commands.append(list(cmd))
		if "exec" in cmd:
			raise RuntimeError("remote exec failed")

		class _Ok:
			returncode = 0

		return _Ok()

	monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/colab" if name == "colab" else None)
	monkeypatch.setattr("subprocess.run", _failing_run)

	with pytest.raises(RuntimeError, match="remote exec failed"):
		dispatch_to_colab_vm(
			exp_config_path=exp_path,
			remote_cfg=ColabRemoteConfig(session="s-stop", keep_session=False, local_output_dir=tmp_path / "out1"),
		)
	assert any("stop" in c and "s-stop" in c for c in commands)

	commands.clear()
	with pytest.raises(RuntimeError, match="remote exec failed"):
		dispatch_to_colab_vm(
			exp_config_path=exp_path,
			remote_cfg=ColabRemoteConfig(session="s-keep", keep_session=True, local_output_dir=tmp_path / "out2"),
		)
	assert not any("stop" in c for c in commands)


def test_inside_colab_vm_detection_prevents_recursion(
	tmp_path: Path,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	"""Inside a Colab VM (COLAB_RELEASE_TAG or CCFD_IN_COLAB_VM=1), main(--env colab) runs locally without calling colab CLI."""
	assert is_running_in_colab(environ={}) is False
	assert is_running_in_colab(environ={"COLAB_RELEASE_TAG": "release-2026"}) is True
	assert is_running_in_colab(environ={"CCFD_IN_COLAB_VM": "1"}) is True

	import usfds_experiments.run as run_mod

	called = {"suite": 0, "remote": 0}
	monkeypatch.setenv("CCFD_IN_COLAB_VM", "1")
	monkeypatch.setattr(run_mod, "resolve_runtime_env", lambda env_override="auto": object())
	monkeypatch.setattr(
		run_mod,
		"run_experiment_suite",
		lambda **kwargs: (called.__setitem__("suite", called["suite"] + 1) or []),
	)
	monkeypatch.setattr(
		run_mod,
		"dispatch_to_colab_vm",
		lambda **kwargs: (called.__setitem__("remote", called["remote"] + 1) or tmp_path),
	)

	run_mod.main(["--exp", str(tmp_path / "dummy.yaml"), "--env", "colab"])
	assert called["suite"] == 1
	assert called["remote"] == 0
