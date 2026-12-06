import io
from pathlib import Path
import tempfile
import unittest
from uuid import UUID, uuid4
import zipfile

import pandas as pd

from usfds_core.domain.entities.enums import (
	DatasetPurpose,
	ExecutionType,
	LogicalDataType,
	ProjectStatus,
	TrainingReadiness,
)
from usfds_core.domain.entities.system import Project
from usfds_core.domain.schemas.project_schema import ColumnSchemaSpec, ProjectRawSchema
from usfds_core.repositories.in_memory_repos import (
	InMemoryDatasetArtifactRepository,
	InMemoryDatasetRepository,
	InMemoryDetectionJobRepository,
	InMemoryModelRepository,
	InMemoryModelVersionRepository,
	InMemoryPipelineRepository,
	InMemoryProjectRepository,
	InMemoryTrainingRunRepository,
)
from usfds_core.services.inference.inference_service import InferenceService
from usfds_core.services.training.dispatchers.local_dispatcher import SynchronousRunDispatcher
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.storage.base_storage import IFileStorage


class _StreamingOnlyStorage(IFileStorage):
	"""Storage double that tracks save_file vs read_bytes calls and backs files on local temp disk."""

	def __init__(self, root: Path) -> None:
		self.root = root
		self.root.mkdir(parents=True, exist_ok=True)
		self.read_bytes_calls: list[str] = []
		self.save_file_calls: list[tuple[str, str]] = []

	def _abs(self, file_path: str) -> Path:
		return self.root / file_path.replace("\\", "/").lstrip("/")

	def save_bytes(self, file_path: str, data: bytes) -> str:
		dest = self._abs(file_path)
		dest.parent.mkdir(parents=True, exist_ok=True)
		dest.write_bytes(data)
		return file_path.replace("\\", "/").lstrip("/")

	def read_bytes(self, file_path: str) -> bytes:
		self.read_bytes_calls.append(file_path)
		p = self._abs(file_path)
		if not p.exists():
			raise FileNotFoundError(file_path)
		return p.read_bytes()

	def exists(self, file_path: str) -> bool:
		return self._abs(file_path).exists()

	def delete(self, file_path: str) -> bool:
		p = self._abs(file_path)
		if p.is_file():
			p.unlink()
			return True
		return False

	def save_file(self, src_path, dest_path: str) -> str:
		src_str = str(src_path).replace("\\", "/").lstrip("/")
		self.save_file_calls.append((src_str, dest_path))
		src_abs = Path(src_path) if Path(src_path).exists() else self._abs(src_str)
		dest = self._abs(dest_path)
		dest.parent.mkdir(parents=True, exist_ok=True)
		dest.write_bytes(src_abs.read_bytes())
		return dest_path.replace("\\", "/").lstrip("/")

	def open_local_path(self, file_path: str):
		from contextlib import contextmanager

		@contextmanager
		def _ctx():
			p = self._abs(file_path)
			if not p.exists():
				raise FileNotFoundError(file_path)
			yield p

		return _ctx()


class TestStagingStreamingAndCleanup(unittest.TestCase):
	def setUp(self):
		self.tmp_dir = Path(tempfile.mkdtemp(prefix="usfds_staging_test_"))
		self.storage = _StreamingOnlyStorage(self.tmp_dir / "store")
		self.project_repo = InMemoryProjectRepository()
		self.dataset_repo = InMemoryDatasetRepository()
		self.artifact_repo = InMemoryDatasetArtifactRepository()
		self.pipeline_repo = InMemoryPipelineRepository()
		self.job_repo = InMemoryDetectionJobRepository()

	def tearDown(self):
		import shutil

		shutil.rmtree(self.tmp_dir, ignore_errors=True)

	def test_resolve_input_source_streams_duckdb_validation_and_copies_via_save_file(self):
		project = Project(
			user_id=uuid4(),
			project_name="Streaming Proj",
			status=ProjectStatus.ACTIVE,
			raw_schema=ProjectRawSchema(
				columns={
					"tx_id": ColumnSchemaSpec(name="tx_id", logical_type=LogicalDataType.STRING, physical_dtype="object"),
					"tx_amt": ColumnSchemaSpec(name="tx_amt", logical_type=LogicalDataType.NUMERIC, physical_dtype="float64"),
				}
			).to_dict(),
		)
		self.project_repo.save(project)

		staged_key = f"uploads/inference/{project.project_id}/u1/staged_batch.csv"
		csv_buf = io.StringIO()
		pd.DataFrame({"tx_id": ["T1", "T2"], "tx_amt": [10.0, 20.0]}).to_csv(csv_buf, index=False)
		self.storage.save_bytes(staged_key, csv_buf.getvalue().encode("utf-8"))

		svc = InferenceService(
			pipeline_repo=self.pipeline_repo,
			file_storage=self.storage,
			detection_job_repo=self.job_repo,
			project_repo=self.project_repo,
			dataset_repo=self.dataset_repo,
			artifact_repo=self.artifact_repo,
		)
		job_id = uuid4()
		resolved_path, meta = svc._resolve_input_source(
			project_id=project.project_id,
			job_id=job_id,
			input_file_path=staged_key,
		)

		self.assertIn("dataset_id", meta)
		self.assertIn("target_artifact_id", meta)
		self.assertEqual(resolved_path, f"datasets/{meta['dataset_id']}/raw/staged_batch.csv")
		self.assertTrue(self.storage.exists(resolved_path))
		ds = self.dataset_repo.get_by_id(UUID(meta["dataset_id"]))
		self.assertIsNotNone(ds)
		self.assertEqual(ds.dataset_purpose, DatasetPurpose.INFERENCE)
		self.assertEqual(ds.training_readiness, TrainingReadiness.PENDING_LABELS)
		# Staged input is streamed via save_file + open_local_path, NEVER loaded into Python via read_bytes
		self.assertEqual(self.storage.read_bytes_calls, [])
		self.assertEqual(len(self.storage.save_file_calls), 1)
		self.assertFalse(self.storage.exists(staged_key))
		self.assertEqual(meta["input_source_type"], "FILE")

	def test_resolve_input_source_rejects_schema_mismatch_without_reading_bytes_or_copying(self):
		project = Project(
			user_id=uuid4(),
			project_name="Schema Fail Proj",
			status=ProjectStatus.ACTIVE,
			raw_schema=ProjectRawSchema(
				columns={
					"tx_id": ColumnSchemaSpec(name="tx_id", logical_type=LogicalDataType.STRING, physical_dtype="object"),
					"tx_amt": ColumnSchemaSpec(name="tx_amt", logical_type=LogicalDataType.NUMERIC, physical_dtype="float64"),
				}
			).to_dict(),
		)
		self.project_repo.save(project)

		staged_key = f"uploads/inference/{project.project_id}/u1/bad_schema.csv"
		self.storage.save_bytes(staged_key, b"wrong_col\n123\n")

		svc = InferenceService(
			pipeline_repo=self.pipeline_repo,
			file_storage=self.storage,
			detection_job_repo=self.job_repo,
			project_repo=self.project_repo,
		)
		with self.assertRaises(ValueError):
			svc._resolve_input_source(
				project_id=project.project_id,
				job_id=uuid4(),
				input_file_path=staged_key,
			)
		self.assertEqual(self.storage.read_bytes_calls, [])
		self.assertEqual(self.storage.save_file_calls, [])

	def test_training_service_deletes_staged_plugin_zip_only_after_success(self):
		model_repo = InMemoryModelRepository()
		run_repo = InMemoryTrainingRunRepository()
		ver_repo = InMemoryModelVersionRepository()

		class _FakeRegistry:
			def __init__(self, fail_mode: str = "none") -> None:
				self.fail_mode = fail_mode

			def register_from_zip(self, zip_bytes, user_id, manifest_override=None, project_id=None):
				from usfds_core.domain.entities.model import Model
				from usfds_core.domain.schemas.model_plugin import PluginValidationResult

				if self.fail_mode == "raise":
					raise ValueError("Dry-run validation failed intentionally")
				if self.fail_mode == "invalid":
					return None, PluginValidationResult(
						is_valid=False,
						static_check_passed=False,
						dry_run_train_passed=False,
						dry_run_inference_passed=False,
						errors=["Static AST check failed"],
					)
				m = Model(model_name="ok_plugin", user_id=user_id, execution_type=ExecutionType.SCRIPT, entrypoint_uri="plugins/ok/1.0/plugin.zip")
				model_repo.save(m)
				return m, PluginValidationResult(is_valid=True, static_check_passed=True, dry_run_train_passed=True, dry_run_inference_passed=True)

		staged_zip = "uploads/plugins/u1/plugin.zip"
		buf = io.BytesIO()
		with zipfile.ZipFile(buf, "w") as zf:
			zf.writestr("main.py", "def run_training(*a): pass\n")
		self.storage.save_bytes(staged_zip, buf.getvalue())

		for fail_mode in ("raise", "invalid"):
			fail_svc = TrainingOrchestrationService(
				dispatcher=SynchronousRunDispatcher(lambda p: None),
				training_run_repo=run_repo,
				model_version_repo=ver_repo,
				model_repo=model_repo,
				dataset_artifact_repo=self.artifact_repo,
				file_storage=self.storage,
				plugin_registry=_FakeRegistry(fail_mode=fail_mode),
			)
			with self.assertRaises(ValueError):
				fail_svc.register_plugged_model(staged_zip, user_id=uuid4())
			# Must STILL exist after validation failure so user/retry can inspect/retry
			self.assertTrue(self.storage.exists(staged_zip))

		ok_svc = TrainingOrchestrationService(
			dispatcher=SynchronousRunDispatcher(lambda p: None),
			training_run_repo=run_repo,
			model_version_repo=ver_repo,
			model_repo=model_repo,
			dataset_artifact_repo=self.artifact_repo,
			file_storage=self.storage,
			plugin_registry=_FakeRegistry(fail_mode="none"),
		)
		ok_svc.register_plugged_model(staged_zip, user_id=uuid4())
		self.assertFalse(self.storage.exists(staged_zip))


if __name__ == "__main__":
	unittest.main()
