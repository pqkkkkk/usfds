"""M1 acceptance tests: Unified Inference Dataset auto-registration & readiness guards (ISS-070, BR-PM-01, INV-011)."""
from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile
from uuid import UUID, uuid4

import pytest

from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import (
	DatasetPurpose,
	DetectionJobStatus,
	LogicalDataType,
	PipelineStage,
	ProjectStatus,
	RuleAction,
	RuleStatus,
	TrainingReadiness,
	ValidationStatus,
)
from usfds_core.domain.entities.model import Model
from usfds_core.domain.entities.system import Project
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.preprocessing_config import (
	DataMappingConfig,
	FeatureEngineeringConfig,
)
from usfds_core.domain.schemas.project_schema import ColumnSchemaSpec, ProjectRawSchema
from usfds_core.repositories.in_memory_repos import (
	InMemoryDatasetArtifactRepository,
	InMemoryDatasetRepository,
	InMemoryDetectionJobRepository,
	InMemoryModelRepository,
	InMemoryModelVersionRepository,
	InMemoryProjectRepository,
	InMemoryRuleRepository,
	InMemoryTrainingRunRepository,
)
from usfds_core.services.data_management.service import DataManagementService
from usfds_core.services.inference.inference_service import InferenceService
from usfds_core.services.rule_engine.manager import RuleManager
from usfds_core.services.training.dispatchers.local_dispatcher import SynchronousRunDispatcher
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.storage.base_storage import IFileStorage


class _LocalTestStorage(IFileStorage):
	def __init__(self, root: Path) -> None:
		self.root = root
		self.root.mkdir(parents=True, exist_ok=True)

	def _abs(self, path: str) -> Path:
		p = Path(path)
		if p.is_absolute():
			return p
		return self.root / path.replace("\\", "/").lstrip("/")

	def save_bytes(self, file_path: str, data: bytes) -> str:
		dest = self._abs(file_path)
		dest.parent.mkdir(parents=True, exist_ok=True)
		dest.write_bytes(data)
		return file_path.replace("\\", "/").lstrip("/")

	def read_bytes(self, file_path: str) -> bytes:
		return self._abs(file_path).read_bytes()

	def exists(self, file_path: str) -> bool:
		return self._abs(file_path).exists()

	def delete(self, file_path: str) -> bool:
		p = self._abs(file_path)
		if p.is_file():
			p.unlink()
			return True
		if p.is_dir():
			shutil.rmtree(p, ignore_errors=True)
			return True
		return False

	def save_file(self, src_path, dest_path: str) -> str:
		src = self._abs(str(src_path))
		dest = self._abs(dest_path)
		dest.parent.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(src, dest)
		return dest_path.replace("\\", "/").lstrip("/")

	def upload_file(self, local_src: Path, dest_path: str) -> str:
		dest = self._abs(dest_path)
		dest.parent.mkdir(parents=True, exist_ok=True)
		shutil.copyfile(local_src, dest)
		return dest_path.replace("\\", "/").lstrip("/")

	def get_file_size(self, file_path: str) -> int:
		return self._abs(file_path).stat().st_size

	@contextmanager
	def open_local_path(self, file_path: str):
		p = self._abs(file_path)
		if not p.exists():
			raise FileNotFoundError(file_path)
		yield p


def test_inference_upload_auto_registers_inference_dataset_and_guards_fe_training(tmp_path: Path):
	"""ISS-070 / BR-PM-01 / INV-011: Uploading an inference file auto-registers an INFERENCE dataset (PENDING_LABELS),
	links job.target_artifact_id to its RAW artifact, rejects unlocked raw_schema, guards FE/Training, and preserves TRAINING/READY on backtest."""
	storage = _LocalTestStorage(tmp_path / "store")
	project_repo = InMemoryProjectRepository()
	dataset_repo = InMemoryDatasetRepository()
	artifact_repo = InMemoryDatasetArtifactRepository()
	job_repo = InMemoryDetectionJobRepository()
	model_repo = InMemoryModelRepository()
	mv_repo = InMemoryModelVersionRepository()
	run_repo = InMemoryTrainingRunRepository()
	rule_repo = InMemoryRuleRepository()

	owner_id = uuid4()
	unlocked_proj = Project(user_id=owner_id, project_name="Unlocked Proj", status=ProjectStatus.ACTIVE)
	project_repo.save(unlocked_proj)

	rule_manager = RuleManager(rule_repo=rule_repo, project_repo=project_repo)

	unlabeled_csv = tmp_path / "unlabeled_batch.csv"
	unlabeled_csv.write_text(
		"event_id,user_id,timestamp,amount\n"
		"EV-1,U-1,2026-10-01 00:00:00,100.0\n"
		"EV-2,U-2,2026-10-01 00:05:00,800.0\n",
		encoding="utf-8",
	)

	inf_service = InferenceService(
		file_storage=storage,
		detection_job_repo=job_repo,
		project_repo=project_repo,
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		rule_manager=rule_manager,
	)

	# 1. Project with unlocked raw_schema rejects direct inference upload so schema is never locked without label column
	with pytest.raises(ValueError, match="raw_schema"):
		inf_service.start_detection_job(
			project_id=unlocked_proj.project_id,
			input_file_path=str(unlabeled_csv),
			use_rules=True,
			user_id=owner_id,
			user_name="analyst",
		)
	assert dataset_repo.list_by_project(unlocked_proj.project_id) == []

	# 2. Project with locked raw_schema auto-registers Dataset(INFERENCE, PENDING_LABELS) + RAW artifact
	locked_proj = Project(
		user_id=owner_id,
		project_name="Locked Proj",
		status=ProjectStatus.ACTIVE,
		raw_schema=ProjectRawSchema(
			columns={
				"event_id": ColumnSchemaSpec(name="event_id", logical_type=LogicalDataType.STRING, physical_dtype="object"),
				"user_id": ColumnSchemaSpec(name="user_id", logical_type=LogicalDataType.STRING, physical_dtype="object"),
				"timestamp": ColumnSchemaSpec(name="timestamp", logical_type=LogicalDataType.STRING, physical_dtype="object"),
				"amount": ColumnSchemaSpec(name="amount", logical_type=LogicalDataType.NUMERIC, physical_dtype="float64"),
				"label": ColumnSchemaSpec(name="label", logical_type=LogicalDataType.NUMERIC, physical_dtype="int64"),
			}
		).to_dict(),
	)
	project_repo.save(locked_proj)
	rule_manager.create_rule(
		project_id=locked_proj.project_id,
		rule_code="R-HIGH-LOCKED",
		name="High Amount",
		description="Flag large tx",
		condition={">": [{"var": "amount"}, 500]},
		action=RuleAction.REJECT,
		status=RuleStatus.ACTIVE,
	)

	job = inf_service.start_detection_job(
		project_id=locked_proj.project_id,
		input_file_path=str(unlabeled_csv),
		use_rules=True,
		job_name="Daily Batch Inference",
		user_id=owner_id,
		user_name="analyst",
	)
	assert job.status == DetectionJobStatus.COMPLETED
	assert job.target_artifact_id is not None

	raw_artifact = artifact_repo.get_by_id(job.target_artifact_id)
	assert raw_artifact is not None
	assert raw_artifact.pipeline_stage == PipelineStage.RAW
	inf_dataset = dataset_repo.get_by_id(raw_artifact.dataset_id)
	assert inf_dataset is not None
	assert inf_dataset.dataset_purpose == DatasetPurpose.INFERENCE
	assert inf_dataset.training_readiness == TrainingReadiness.PENDING_LABELS
	assert job.summary_metrics.get("dataset_id") == str(inf_dataset.dataset_id)
	assert job.summary_metrics.get("target_artifact_id") == str(raw_artifact.artifact_id)

	# 3. DataManagementService & TrainingOrchestrationService guard FE, INFERENCE manual mapping & Training while PENDING_LABELS
	dm_service = DataManagementService(
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		file_storage=storage,
		project_repo=project_repo,
	)
	with pytest.raises(ResourceConflictError):
		dm_service.map_schema(
			inf_dataset.dataset_id,
			DataMappingConfig(
				event_id_column="event_id",
				time_column="timestamp",
				amount_column="amount",
				user_id_column="user_id",
				target_column="label",
			),
		)
	with pytest.raises(ResourceConflictError):
		dm_service.execute_feature_engineering(
			inf_dataset.dataset_id,
			FeatureEngineeringConfig(),
		)

	# Fake an FE artifact belonging to the PENDING_LABELS dataset to verify TrainingOrchestrationService guard independently
	fe_art = DatasetArtifact(
		dataset_id=inf_dataset.dataset_id,
		parent_artifact_id=raw_artifact.artifact_id,
		pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
		storage_path="datasets/fake_fe",
		output_paths={"train": "datasets/fake_fe/train.parquet", "test": "datasets/fake_fe/test.parquet"},
		validation_status=ValidationStatus.PASSED,
	)
	artifact_repo.save(fe_art)
	model = Model(project_id=locked_proj.project_id, user_id=owner_id, model_name="random_forest")
	model_repo.save(model)
	train_service = TrainingOrchestrationService(
		dispatcher=SynchronousRunDispatcher(executor_func=lambda _p: None),
		training_run_repo=run_repo,
		model_version_repo=mv_repo,
		model_repo=model_repo,
		dataset_artifact_repo=artifact_repo,
		dataset_repo=dataset_repo,
		project_repo=project_repo,
		detection_job_repo=job_repo,
		file_storage=storage,
	)
	from usfds_core.domain.schemas.training_config import TrainingRunConfig
	with pytest.raises(ResourceConflictError):
		train_service.prepare_and_dispatch(
			TrainingRunConfig(
				project_id=locked_proj.project_id,
				model_id=model.model_id,
				dataset_artifact_id=fe_art.artifact_id,
				run_name="should_block_pending_labels",
			)
		)

	# 4. Backtest DetectionJob running on an existing TRAINING dataset leaves it TRAINING & READY
	train_csv = tmp_path / "train_backtest.csv"
	train_csv.write_text(
		"event_id,user_id,timestamp,amount,label\n"
		"TR-1,U-1,2026-09-01 00:00:00,100.0,0\n"
		"TR-2,U-2,2026-09-01 00:05:00,900.0,1\n",
		encoding="utf-8",
	)
	train_ds, train_raw = dm_service.import_dataset(
		file_path=train_csv,
		dataset_name="historical_train",
		project_id=locked_proj.project_id,
		user_id=owner_id,
	)
	assert train_ds.dataset_purpose == DatasetPurpose.TRAINING
	assert train_ds.training_readiness == TrainingReadiness.READY
	backtest_job = inf_service.start_detection_job(
		project_id=locked_proj.project_id,
		target_artifact_id=train_raw.artifact_id,
		use_rules=True,
		user_id=owner_id,
	)
	assert backtest_job.status == DetectionJobStatus.COMPLETED
	reloaded_train = dataset_repo.get_by_id(train_ds.dataset_id)
	assert reloaded_train is not None
	assert reloaded_train.dataset_purpose == DatasetPurpose.TRAINING
	assert reloaded_train.training_readiness == TrainingReadiness.READY
