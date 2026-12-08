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


def test_skipped_identical_sync_preserves_manual_promote_ready_and_maturity(tmp_path: Path):
	"""ISS-072: When a dataset was manually promoted to READY and an unrelated case triggers a SKIPPED identical sync, READY is preserved."""
	from datetime import datetime, timezone
	from usfds_core.domain.entities.detection import DetectionJob
	from usfds_core.domain.entities.enums import FeedbackJobStatus, FeedbackTriggerSource
	from usfds_core.domain.entities.feedback import FeedbackPolicyConfig, LabelFeedbackJob
	from usfds_core.domain.entities.system_settings import SystemSetting
	from usfds_core.domain.exceptions import ResourceConflictError
	from usfds_core.repositories.base_case_repo import IAuditRepository, ICaseRepository
	from usfds_core.repositories.base_feedback_repo import ILabelFeedbackJobRepository
	from usfds_core.repositories.base_system_settings_repo import ISystemSettingsRepository
	from usfds_core.repositories.in_memory_repos import (
		InMemoryDatasetArtifactRepository,
		InMemoryDatasetRepository,
		InMemoryDetectionJobRepository,
		InMemoryProjectRepository,
	)
	from usfds_core.services.feedback import LabelFeedbackConfigService, LabelFeedbackSyncService
	from usfds_core.services.feedback.policies import FeedbackStats
	from usfds_core.services.feedback.ports import ILabelFeedbackMaterializer, MaterializedFeedbackResult

	class _MemCaseRepo(ICaseRepository):
		def save(self, case, expected_version=None):
			return case
		def get_by_id(self, case_id):
			return None
		def get_by_event(self, project_id, event_id):
			return None
		def list_by_project(self, project_id):
			return []

	class _MemAuditRepo(IAuditRepository):
		def __init__(self) -> None:
			self.logs = []
		def append(self, log) -> None:
			self.logs.append(log)
		def list_for_entity(self, project_id, entity_type, entity_id):
			return list(self.logs)

	class _MemSysSettingsRepo(ISystemSettingsRepository):
		def __init__(self) -> None:
			self.items: dict[str, SystemSetting] = {}
		def get(self, setting_key: str):
			return self.items.get(setting_key)
		def upsert(self, setting: SystemSetting) -> SystemSetting:
			self.items[setting.setting_key] = setting
			return setting
		def list_by_category(self, category=None):
			if category is None:
				return list(self.items.values())
			return [c for c in self.items.values() if c.category == category]

	class _MemFeedbackJobRepo(ILabelFeedbackJobRepository):
		def __init__(self) -> None:
			self.jobs: list[LabelFeedbackJob] = []
		def save(self, job: LabelFeedbackJob) -> LabelFeedbackJob:
			for idx, existing in enumerate(self.jobs):
				if existing.job_id == job.job_id:
					self.jobs[idx] = job
					return job
			self.jobs.append(job)
			return job
		def create_active_job(self, job: LabelFeedbackJob) -> LabelFeedbackJob:
			if self.get_active_by_dataset(job.dataset_id) is not None:
				raise ResourceConflictError("active job exists")
			return self.save(job)
		def get_by_id(self, job_id):
			return next((j for j in self.jobs if j.job_id == job_id), None)
		def get_active_by_dataset(self, dataset_id):
			return next((j for j in self.jobs if j.dataset_id == dataset_id and j.status in {FeedbackJobStatus.PENDING, FeedbackJobStatus.RUNNING}), None)
		def get_latest_by_dataset(self, dataset_id):
			rows = [j for j in self.jobs if j.dataset_id == dataset_id]
			return rows[-1] if rows else None
		def get_latest_completed_by_dataset(self, dataset_id):
			rows = [j for j in self.jobs if j.dataset_id == dataset_id and j.status == FeedbackJobStatus.COMPLETED]
			return rows[-1] if rows else None
		def list_by_dataset(self, dataset_id, limit: int = 20):
			return [j for j in self.jobs if j.dataset_id == dataset_id][-limit:]
		def list_latest_by_datasets(self, dataset_ids):
			return {ds_id: self.get_latest_by_dataset(ds_id) for ds_id in dataset_ids if self.get_latest_by_dataset(ds_id)}
		def compute_dataset_watermarks(self, datasets, policy_updated_at):
			return {}

	storage = _LocalTestStorage(tmp_path / "storage")
	proj_repo = InMemoryProjectRepository()
	ds_repo = InMemoryDatasetRepository()
	art_repo = InMemoryDatasetArtifactRepository()
	fb_repo = _MemFeedbackJobRepo()
	det_repo = InMemoryDetectionJobRepository()
	case_repo = _MemCaseRepo()
	audit_repo = _MemAuditRepo()
	cfg_svc = LabelFeedbackConfigService(_MemSysSettingsRepo())
	cfg_svc.update_config(
		FeedbackPolicyConfig(readiness_policy="strict_all_resolved").to_dict(),
		updated_by="admin",
	)

	uid, pid, ds_id = uuid4(), uuid4(), uuid4()
	proj_repo.save(Project(project_id=pid, user_id=uid, project_name="Manual Promote Keep"))
	ds_repo.save(Dataset(dataset_id=ds_id, project_id=pid, user_id=uid, dataset_name="inf_keep", dataset_purpose=DatasetPurpose.INFERENCE, training_readiness=TrainingReadiness.PENDING_LABELS))
	raw_rel = f"datasets/{ds_id}/raw/raw.csv"
	storage.save_bytes(raw_rel, b"event_id,user_id,timestamp,amount\nE1,U1,2026-12-01 00:00:00,100\n")
	raw_art = art_repo.save(DatasetArtifact(dataset_id=ds_id, pipeline_stage=PipelineStage.RAW, storage_path=raw_rel, output_paths={"raw": raw_rel}, schema_snapshot={"event_id": "string", "user_id": "string", "timestamp": "string", "amount": "float"}))
	prev_mapped_rel = f"datasets/{ds_id}/mapped/prev/mapped.parquet"
	storage.save_bytes(prev_mapped_rel, b"parquet-stub")
	prev_mapped = art_repo.save(DatasetArtifact(
		dataset_id=ds_id, parent_artifact_id=raw_art.artifact_id, pipeline_stage=PipelineStage.MAPPED,
		storage_path=prev_mapped_rel, output_paths={"mapped": prev_mapped_rel}, row_count=30,
		validation_status=ValidationStatus.PASSED,
		validation_report={"feedback_summary": {"has_completed_detection_job": True, "total_raw_rows": 30, "open_case_count": 1, "total_labeled_rows": 25, "positive_count": 2, "negative_count": 23}},
	))
	pred_rel = f"datasets/{pid}/inferences/p.parquet"
	storage.save_bytes(pred_rel, b"pred-stub")
	det_repo.save(DetectionJob(project_id=pid, user_id=uid, target_artifact_id=raw_art.artifact_id, status=DetectionJobStatus.COMPLETED, output_path=pred_rel))
	maturity_dt = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
	fb_repo.save(LabelFeedbackJob(
		project_id=pid, dataset_id=ds_id, trigger_source=FeedbackTriggerSource.AUTO_POLLER,
		status=FeedbackJobStatus.COMPLETED, source_watermark="wm-1", result_artifact_id=prev_mapped.artifact_id,
		label_fingerprint="fp-same", next_maturity_at=maturity_dt,
	))

	class _SkipMaterializer(ILabelFeedbackMaterializer):
		def materialize_feedback_mapped(self, **_kwargs):
			return MaterializedFeedbackResult(
				skipped_identical=True,
				label_fingerprint="fp-same",
				stats=FeedbackStats(
					has_completed_detection_job=True,
					validation_status=ValidationStatus.PASSED,
					total_raw_rows=30,
					verified_fraud_count=2,
					verified_legit_count=3,
					open_case_count=1,
					flagged_unsent_count=0,
					allow_matured_count=20,
					allow_unmatured_count=4,
					fallback_labeled_count=0,
					total_labeled_rows=25,
					positive_count=2,
					negative_count=23,
				),
				next_maturity_at=maturity_dt,
			)

		def combine_mapped_artifacts(self, **_kwargs):
			raise NotImplementedError

	svc = LabelFeedbackSyncService(
		dataset_repo=ds_repo, artifact_repo=art_repo, feedback_job_repo=fb_repo,
		config_service=cfg_svc, file_storage=storage, materializer=_SkipMaterializer(),
		detection_job_repo=det_repo, case_repo=case_repo, audit_repo=audit_repo, project_repo=proj_repo,
	)

	promoted_ds, promote_job = svc.promote_readiness(ds_id, pid, reason="Sufficient verified samples for retraining", actor_name="ds")
	assert promoted_ds.training_readiness == TrainingReadiness.READY
	assert promote_job.next_maturity_at == maturity_dt

	resync_job = svc.create_sync_job(ds_id, pid, trigger_source=FeedbackTriggerSource.AUTO_POLLER, source_watermark="wm-2")
	done = svc.execute_job(resync_job.job_id)
	assert done is not None and done.status == FeedbackJobStatus.SKIPPED
	assert ds_repo.get_by_id(ds_id).training_readiness == TrainingReadiness.READY
