"""Acceptance tests for ISS-064: macOS ZIP junk filtering, Zip Slip guard, safe flatten, AST check & inference bundle."""

import io
import json
from pathlib import Path
from uuid import uuid4
import zipfile

import pandas as pd
import pytest

from usfds_core.domain.entities.enums import ExecutionType
from usfds_core.domain.entities.model import Model
from usfds_core.repositories.in_memory_repos import (
	InMemoryDatasetArtifactRepository,
	InMemoryModelRepository,
	InMemoryModelVersionRepository,
	InMemoryTrainingRunRepository,
)
from usfds_core.services.inference.executor import execute_plugin_bundle_inference
from usfds_core.services.inference.workspace import InferenceWorkspace
from usfds_core.services.training.dispatchers.base_dispatcher import ITrainingRunDispatcher
from usfds_core.services.training.plugins.register import (
	extract_zip_bytes_to_directory,
	package_directory_to_zip_bytes,
	package_model_bundle_bytes,
)
from usfds_core.services.training.plugins.validator import ModelPluginValidator
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.storage.in_memory_storage import InMemoryFileStorage


VALID_MAIN_PY = """import pandas as pd
import numpy as np

def run_training(train_file, test_file, artifact_dir, target_column, hyperparameters):
    pass

def run_inference(input_file, artifact_dir):
    df = pd.read_parquet(input_file)
    return np.full(len(df), 0.75, dtype=float)
"""


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
	buf = io.BytesIO()
	with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
		for name, content in entries.items():
			zf.writestr(name, content)
	return buf.getvalue()


class _NoopDispatcher(ITrainingRunDispatcher):
	def dispatch_run(self, payload):
		pass


def test_plugin_zip_extract_package_ast_and_inference_ignore_macos_and_zip_slip(tmp_path: Path):
	"""ISS-064: Extract/package/AST/manifest/inference ignore __MACOSX, .DS_Store, ._*, flatten svm/svm safely, and reject Zip Slip."""
	apple_double_garbage = b"\x00\x05\x16\x07" + b"\xa3\xff\xfe" * 20
	manifest_bytes = json.dumps(
		{
			"model_name": "custom_svm",
			"framework": "scikit-learn",
			"entrypoint": "main.py",
			"data_format": "parquet",
		}
	).encode("utf-8")

	# 1. ZIP with macOS junk + same-name nested folder `svm/svm/helper.py` + `svm/main.py`
	macos_zip = _make_zip_bytes(
		{
			"svm/main.py": VALID_MAIN_PY.encode("utf-8"),
			"svm/plugin_manifest.json": manifest_bytes,
			"svm/svm/helper.py": b"VALUE = 1\n",
			"svm/.DS_Store": b"\x00\x00\x00\x01Bud1",
			"svm/._main.py": apple_double_garbage,
			"__MACOSX/svm/._main.py": apple_double_garbage,
			"__MACOSX/svm/._plugin_manifest.json": apple_double_garbage,
		}
	)
	extract_dir = tmp_path / "extracted_plugin"
	extract_zip_bytes_to_directory(macos_zip, extract_dir)

	assert (extract_dir / "main.py").is_file()
	assert (extract_dir / "plugin_manifest.json").is_file()
	assert (extract_dir / "svm" / "helper.py").is_file()
	assert not (extract_dir / "__MACOSX").exists()
	assert not (extract_dir / ".DS_Store").exists()
	assert not (extract_dir / "._main.py").exists()

	# 2. package_directory_to_zip_bytes & package_model_bundle_bytes filter macOS junk even if present on disk
	dirty_dir = tmp_path / "dirty_src"
	(dirty_dir / "__MACOSX" / "svm").mkdir(parents=True)
	(dirty_dir / "main.py").write_text(VALID_MAIN_PY, encoding="utf-8")
	(dirty_dir / "._main.py").write_bytes(apple_double_garbage)
	(dirty_dir / ".DS_Store").write_bytes(b"junk")
	(dirty_dir / "__MACOSX" / "svm" / "._main.py").write_bytes(apple_double_garbage)

	# AST check directly on dirty directory must still ignore __MACOSX and ._* binary files
	ast_errors = ModelPluginValidator.validate_static_ast(dirty_dir)
	assert ast_errors == [], f"Expected zero AST errors, got: {ast_errors}"

	packaged_src = package_directory_to_zip_bytes(dirty_dir)
	with zipfile.ZipFile(io.BytesIO(packaged_src), "r") as zf:
		names = zf.namelist()
		assert "main.py" in names
		assert not any("__MACOSX" in n or ".DS_Store" in n or Path(n).name.startswith("._") for n in names)

	art_dir = tmp_path / "artifacts"
	art_dir.mkdir()
	(art_dir / "model.joblib").write_bytes(b"weights")
	(art_dir / ".DS_Store").write_bytes(b"junk")
	bundle_bytes = package_model_bundle_bytes(art_dir, plugin_src_dir=dirty_dir)
	with zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zf:
		names = zf.namelist()
		assert "src/main.py" in names
		assert "artifacts/model.joblib" in names
		assert not any("__MACOSX" in n or ".DS_Store" in n or Path(n).name.startswith("._") for n in names)

	# 3. _extract_plugin_framework ignores ._plugin_manifest.json and __MACOSX/plugin_manifest.json
	storage = InMemoryFileStorage()
	manifest_collision_zip = _make_zip_bytes(
		{
			"__MACOSX/svm/._plugin_manifest.json": apple_double_garbage,
			"svm/._plugin_manifest.json": apple_double_garbage,
			"__MACOSX/svm/plugin_manifest.json": b'{"framework": "WRONG"}',
			"svm/plugin_manifest.json": manifest_bytes,
		}
	)
	storage.save_bytes("models/m1/plugin_source.zip", manifest_collision_zip)
	svc = TrainingOrchestrationService(
		dispatcher=_NoopDispatcher(),
		training_run_repo=InMemoryTrainingRunRepository(),
		model_version_repo=InMemoryModelVersionRepository(),
		model_repo=InMemoryModelRepository(),
		dataset_artifact_repo=InMemoryDatasetArtifactRepository(),
		file_storage=storage,
	)
	model = Model(
		model_id=uuid4(),
		model_name="custom_svm",
		execution_type=ExecutionType.SCRIPT,
		entrypoint_uri="models/m1/plugin_source.zip",
	)
	assert svc._extract_plugin_framework(model) == "scikit-learn"

	# 4. Zip Slip traversal entries must be rejected on both extract and plugin bundle inference
	evil_zip = _make_zip_bytes(
		{
			"../evil.py": b"print('pwned')\n",
			"main.py": VALID_MAIN_PY.encode("utf-8"),
		}
	)
	with pytest.raises(ValueError, match="(?i)zip slip|unsafe|traversal|escape"):
		extract_zip_bytes_to_directory(evil_zip, tmp_path / "zip_slip_target")

	# Backslash Zip Slip & POSIX symlink entries must also be rejected
	backslash_zip = _make_zip_bytes({"..\\evil.py": b"print('pwned')\n"})
	with pytest.raises(ValueError, match="(?i)zip slip|unsafe|traversal|escape"):
		extract_zip_bytes_to_directory(backslash_zip, tmp_path / "backslash_target")

	symlink_buf = io.BytesIO()
	with zipfile.ZipFile(symlink_buf, "w") as zf:
		zi = zipfile.ZipInfo("svm/link.py")
		zi.create_system = 3
		zi.external_attr = 0o120777 << 16
		zf.writestr(zi, "/etc/passwd")
	with pytest.raises(ValueError, match="(?i)symbolic link|symlink"):
		extract_zip_bytes_to_directory(symlink_buf.getvalue(), tmp_path / "symlink_target")

	# 5. execute_plugin_bundle_inference ignores macOS junk inside bundle and rejects Zip Slip
	bundle_with_macos = _make_zip_bytes(
		{
			"src/main.py": VALID_MAIN_PY.encode("utf-8"),
			"src/plugin_manifest.json": manifest_bytes,
			"src/._main.py": apple_double_garbage,
			"__MACOSX/src/._main.py": apple_double_garbage,
			"artifacts/model.joblib": b"stub",
		}
	)
	inf_ws = InferenceWorkspace(inference_id="inf_macos", deployment_id="dep_1", base_dir=tmp_path / "inf_ws")
	inf_ws.initialize()
	try:
		sample_df = pd.DataFrame({"event_id": ["e1", "e2"], "amount": [10.0, 20.0]})
		preds, probs = execute_plugin_bundle_inference(sample_df, bundle_with_macos, inf_ws, threshold=0.5)
		assert list(preds) == [1, 1]
		assert list(probs) == [0.75, 0.75]
		assert not (inf_ws.artifacts_dir / "plugin_bundle" / "__MACOSX").exists()
	finally:
		inf_ws.cleanup()

	evil_bundle_ws = InferenceWorkspace(inference_id="inf_evil", deployment_id="dep_1", base_dir=tmp_path / "inf_evil")
	evil_bundle_ws.initialize()
	try:
		sample_df = pd.DataFrame({"event_id": ["e1"], "amount": [10.0]})
		with pytest.raises(ValueError, match="(?i)zip slip|unsafe|traversal|escape"):
			execute_plugin_bundle_inference(sample_df, evil_zip, evil_bundle_ws, threshold=0.5)
	finally:
		evil_bundle_ws.cleanup()
