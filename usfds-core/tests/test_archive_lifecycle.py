"""Acceptance tests for archive-only lifecycle across the 7 lineage resources (ISS-065)."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import (
	DatasetStatus,
	DetectionJobStatus,
	ExecutionType,
	FeatureComputeKind,
	FeatureMegafamily,
	FeatureSetStatus,
	FeatureStatus,
	LogicalDataType,
	ModelStatus,
	ModelVersionStatus,
	PipelineStage,
	ProjectStatus,
	RuleAction,
	RuleStatus,
	TrainingRunStatus,
	ValidationStatus,
)
from usfds_core.domain.entities.model import Model, ModelVersion, TrainingRun
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.domain.schemas.preprocessing_config import (
	DataMappingConfig,
	FeatureEngineeringConfig,
)
from usfds_core.domain.schemas.training_config import TrainingRunConfig
from usfds_core.repositories.in_memory_repos import (
	InMemoryDatasetArtifactRepository,
	InMemoryDatasetRepository,
	InMemoryDetectionJobRepository,
	InMemoryFeatureRepository,
	InMemoryFeatureSetRepository,
	InMemoryModelRepository,
	InMemoryModelVersionRepository,
	InMemoryProjectRepository,
	InMemoryRuleRepository,
	InMemoryRuleVersionRepository,
	InMemoryTrainingRunRepository,
)
from usfds_core.services.data_management.service import DataManagementService, DatasetInUseError
from usfds_core.services.features.feature_service import FeatureManagementService
from usfds_core.services.inference.inference_service import InferenceService
from usfds_core.services.project_management.project_service import ProjectManagementService
from usfds_core.services.rule_engine.manager import RuleInUseError, RuleManager
from usfds_core.services.training.dispatchers.base_dispatcher import ITrainingRunDispatcher
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.storage.in_memory_storage import InMemoryFileStorage


class _NoopTrainingDispatcher(ITrainingRunDispatcher):
	def dispatch_run(self, payload):
		return None


def _make_sample_csv_bytes() -> bytes:
	return (
		b"tx_id,tx_time,tx_amount,cust_id,fraud_flag\n"
		b"T1,2026-01-01T00:00:00Z,100.0,U1,0\n"
		b"T2,2026-01-02T00:00:00Z,250.0,U2,1\n"
		b"T3,2026-01-03T00:00:00Z,50.0,U1,0\n"
		b"T4,2026-01-04T00:00:00Z,900.0,U3,1\n"
	)


def _build_services():
	storage = InMemoryFileStorage()
	project_repo = InMemoryProjectRepository()
	dataset_repo = InMemoryDatasetRepository()
	artifact_repo = InMemoryDatasetArtifactRepository()
	rule_repo = InMemoryRuleRepository()
	rule_version_repo = InMemoryRuleVersionRepository()
	feature_repo = InMemoryFeatureRepository()
	feature_set_repo = InMemoryFeatureSetRepository()
	model_repo = InMemoryModelRepository()
	version_repo = InMemoryModelVersionRepository()
	run_repo = InMemoryTrainingRunRepository()
	job_repo = InMemoryDetectionJobRepository()

	project_svc = ProjectManagementService(
		project_repo=project_repo,
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		rule_repo=rule_repo,
		training_run_repo=run_repo,
		detection_job_repo=job_repo,
		file_storage=storage,
	)
	rule_mgr = RuleManager(
		rule_repo=rule_repo,
		version_repo=rule_version_repo,
		project_repo=project_repo,
		feature_repo=feature_repo,
		detection_job_repo=job_repo,
	)
	feature_svc = FeatureManagementService(
		feature_repo=feature_repo,
		feature_set_repo=feature_set_repo,
		project_repo=project_repo,
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		rule_manager=rule_mgr,
		file_storage=storage,
	)
	data_svc = DataManagementService(
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		file_storage=storage,
		project_repo=project_repo,
		project_service=project_svc,
		training_run_repo=run_repo,
		detection_job_repo=job_repo,
		feature_repo=feature_repo,
		feature_set_repo=feature_set_repo,
	)
	training_svc = TrainingOrchestrationService(
		dispatcher=_NoopTrainingDispatcher(),
		training_run_repo=run_repo,
		model_version_repo=version_repo,
		model_repo=model_repo,
		dataset_artifact_repo=artifact_repo,
		file_storage=storage,
		dataset_repo=dataset_repo,
		project_repo=project_repo,
		detection_job_repo=job_repo,
	)
	inference_svc = InferenceService(
		file_storage=storage,
		detection_job_repo=job_repo,
		project_repo=project_repo,
		dataset_repo=dataset_repo,
		artifact_repo=artifact_repo,
		model_repo=model_repo,
		model_version_repo=version_repo,
		training_run_repo=run_repo,
		rule_manager=rule_mgr,
		feature_repo=feature_repo,
	)
	return {
		"storage": storage,
		"project_repo": project_repo,
		"dataset_repo": dataset_repo,
		"artifact_repo": artifact_repo,
		"rule_repo": rule_repo,
		"feature_repo": feature_repo,
		"feature_set_repo": feature_set_repo,
		"model_repo": model_repo,
		"version_repo": version_repo,
		"run_repo": run_repo,
		"job_repo": job_repo,
		"project_svc": project_svc,
		"rule_mgr": rule_mgr,
		"feature_svc": feature_svc,
		"data_svc": data_svc,
		"training_svc": training_svc,
		"inference_svc": inference_svc,
	}


def test_archive_unarchive_2state_resources_preserves_artifacts_and_blocks_active_workloads():
	"""ISS-065: Project, Dataset, FeatureSet, Model archive/unarchive preserve storage & enforce 409 guards."""
	ctx = _build_services()
	owner_id = uuid4()
	project = ctx["project_svc"].create_project(project_name="Archive 2-State Project", user_id=owner_id)

	# Ingest dataset into storage
	raw_upload_path = "uploads/sample.csv"
	ctx["storage"].save_bytes(raw_upload_path, _make_sample_csv_bytes())
	ds, raw_art = ctx["data_svc"].import_dataset(
		file_path=raw_upload_path,
		dataset_name="tx_sample",
		project_id=project.project_id,
		user_id=owner_id,
	)
	assert ctx["storage"].exists(raw_art.storage_path)

	# 1. Dataset blocked by active TrainingRun, then archived without deleting storage files
	run = TrainingRun(
		run_name="active_train",
		project_id=project.project_id,
		user_id=owner_id,
		model_id=uuid4(),
		status=TrainingRunStatus.RUNNING,
	)
	ctx["run_repo"].save(run)
	ctx["run_repo"].link_dataset(run.run_id, raw_art.artifact_id)
	with pytest.raises(DatasetInUseError):
		ctx["data_svc"].archive_dataset(ds.dataset_id)

	run.status = TrainingRunStatus.COMPLETED
	ctx["run_repo"].save(run)

	archived_ds = ctx["data_svc"].archive_dataset(ds.dataset_id)
	assert archived_ds.status == DatasetStatus.ARCHIVED
	assert archived_ds.archived_at is not None
	assert ctx["storage"].exists(raw_art.storage_path)
	assert ctx["data_svc"].list_datasets(project_id=project.project_id) == []
	assert len(ctx["data_svc"].list_datasets(project_id=project.project_id, include_archived=True)) == 1

	# Double-archive -> 409 conflict
	with pytest.raises(ResourceConflictError):
		ctx["data_svc"].archive_dataset(ds.dataset_id)

	unarchived_ds = ctx["data_svc"].unarchive_dataset(ds.dataset_id)
	assert unarchived_ds.status == DatasetStatus.ACTIVE
	assert unarchived_ds.archived_at is None
	with pytest.raises(ResourceConflictError):
		ctx["data_svc"].unarchive_dataset(ds.dataset_id)

	# 2. FeatureSet 2-state archive/unarchive
	feat = ctx["feature_svc"].create_feature(
		project_id=project.project_id,
		user_id=owner_id,
		feature_key="amt_double",
		display_name="Amount Double",
		megafamily=FeatureMegafamily.MONETARY,
		compute_kind=FeatureComputeKind.EXPRESSION,
		output_type=LogicalDataType.NUMERIC,
		config_json={"expr": "amount * 2"},
		required_inputs=["amount"],
	)
	fset = ctx["feature_svc"].create_feature_set(
		project_id=project.project_id,
		user_id=owner_id,
		set_key="custom_pack",
		name="Custom Pack",
		feature_ids=[feat.feature_id],
	)
	archived_fset = ctx["feature_svc"].archive_feature_set(fset.feature_set_id, project.project_id)
	assert archived_fset.status == FeatureSetStatus.ARCHIVED
	assert archived_fset.archived_at is not None
	assert ctx["feature_svc"].list_feature_sets(project.project_id, include_builtin=False) == []
	assert len(ctx["feature_svc"].list_feature_sets(project.project_id, include_builtin=False, include_archived=True)) == 1

	unarchived_fset = ctx["feature_svc"].unarchive_feature_set(fset.feature_set_id, project.project_id)
	assert unarchived_fset.status == FeatureSetStatus.ACTIVE
	assert unarchived_fset.archived_at is None

	# 3. Model 2-state archive blocked by APPROVED ModelVersion, then allowed once DEPRECATED
	model = ctx["training_svc"].register_builtin_model(
		model_name="xgboost",
		user_id=owner_id,
		project_id=project.project_id,
	)
	ver = ModelVersion(
		model_id=model.model_id,
		project_id=project.project_id,
		user_id=owner_id,
		semver="v1",
		artifact_uri=f"models/{model.model_id}/v1/model.joblib",
		status=ModelVersionStatus.APPROVED,
	)
	ctx["storage"].save_bytes(ver.artifact_uri, b"dummy-model-bytes")
	ctx["version_repo"].save(ver)

	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].archive_model(model.model_id)

	ver.status = ModelVersionStatus.DEPRECATED
	ctx["version_repo"].save(ver)

	archived_model = ctx["training_svc"].archive_model(model.model_id)
	assert archived_model.status == ModelStatus.ARCHIVED
	assert archived_model.archived_at is not None
	assert ctx["storage"].exists(ver.artifact_uri)
	assert ctx["training_svc"].list_models(project_id=project.project_id) == []
	assert len(ctx["training_svc"].list_models(project_id=project.project_id, include_archived=True)) == 1

	unarchived_model = ctx["training_svc"].unarchive_model(model.model_id)
	assert unarchived_model.status == ModelStatus.ACTIVE
	assert unarchived_model.archived_at is None

	# 4. Project archive blocked by active DetectionJob, then preserves child state & storage
	active_job = DetectionJob(
		project_id=project.project_id,
		deployment_id=uuid4(),
		input_path="dummy.csv",
		status=DetectionJobStatus.RUNNING,
	)
	ctx["job_repo"].save(active_job)
	with pytest.raises(ResourceConflictError):
		ctx["project_svc"].archive_project(project.project_id)

	active_job.status = DetectionJobStatus.COMPLETED
	ctx["job_repo"].save(active_job)

	archived_proj = ctx["project_svc"].archive_project(project.project_id)
	assert archived_proj.status == ProjectStatus.ARCHIVED
	assert archived_proj.archived_at is not None
	# Child dataset & storage untouched
	assert ctx["dataset_repo"].get_by_id(ds.dataset_id).status == DatasetStatus.ACTIVE
	assert ctx["storage"].exists(raw_art.storage_path)
	assert ctx["project_svc"].list_projects() == []
	assert len(ctx["project_svc"].list_projects(include_archived=True)) == 1

	unarchived_proj = ctx["project_svc"].unarchive_project(project.project_id)
	assert unarchived_proj.status == ProjectStatus.ACTIVE
	assert unarchived_proj.archived_at is None


def test_archive_unarchive_multistate_resources_restores_exact_previous_status():
	"""ISS-065: Rule, Feature, ModelVersion persist archived_from_status and block ACTIVE/APPROVED archive."""
	ctx = _build_services()
	owner_id = uuid4()
	project = ctx["project_svc"].create_project(project_name="Multi-State Project", user_id=owner_id)

	# Lock schema so ACTIVE rule can be created
	raw_upload_path = "uploads/ms.csv"
	ctx["storage"].save_bytes(raw_upload_path, _make_sample_csv_bytes())
	ctx["data_svc"].import_dataset(
		file_path=raw_upload_path,
		dataset_name="ms_ds",
		project_id=project.project_id,
		user_id=owner_id,
	)

	# 1. Rule: ACTIVE blocked, DRAFT -> ARCHIVED -> DRAFT, INACTIVE -> ARCHIVED -> INACTIVE, legacy fallback -> INACTIVE
	r_draft, _ = ctx["rule_mgr"].create_rule(
		project_id=project.project_id,
		rule_code="R_DRAFT",
		name="Draft Rule",
		description="d",
		condition={">": [{"var": "tx_amount"}, 100]},
		action=RuleAction.REVIEW,
		status=RuleStatus.DRAFT,
		user_id=owner_id,
	)
	r_active, _ = ctx["rule_mgr"].create_rule(
		project_id=project.project_id,
		rule_code="R_ACTIVE",
		name="Active Rule",
		description="a",
		condition={">": [{"var": "tx_amount"}, 500]},
		action=RuleAction.REJECT,
		status=RuleStatus.ACTIVE,
		user_id=owner_id,
	)

	with pytest.raises(RuleInUseError):
		ctx["rule_mgr"].archive_rule(r_active.rule_id)

	arch_draft = ctx["rule_mgr"].archive_rule(r_draft.rule_id)
	assert arch_draft.status == RuleStatus.ARCHIVED
	assert arch_draft.archived_from_status == RuleStatus.DRAFT
	assert arch_draft.archived_at is not None
	restored_draft = ctx["rule_mgr"].unarchive_rule(r_draft.rule_id)
	assert restored_draft.status == RuleStatus.DRAFT
	assert restored_draft.archived_from_status is None
	assert restored_draft.archived_at is None

	ctx["rule_mgr"].set_rule_status(r_active.rule_id, RuleStatus.INACTIVE)
	arch_inactive = ctx["rule_mgr"].archive_rule(r_active.rule_id)
	assert arch_inactive.archived_from_status == RuleStatus.INACTIVE
	# Simulate legacy pre-migration record without archived_from_status
	arch_inactive.archived_from_status = None
	ctx["rule_repo"].save(arch_inactive)
	restored_legacy_rule = ctx["rule_mgr"].unarchive_rule(r_active.rule_id)
	assert restored_legacy_rule.status == RuleStatus.INACTIVE

	# 2. Feature: DRAFT -> ARCHIVED -> DRAFT, ACTIVE -> ARCHIVED -> ACTIVE, legacy fallback -> DRAFT
	f_draft = ctx["feature_svc"].create_feature(
		project_id=project.project_id,
		user_id=owner_id,
		feature_key="feat_draft",
		display_name="Draft Feature",
		megafamily=FeatureMegafamily.MONETARY,
		compute_kind=FeatureComputeKind.EXPRESSION,
		output_type=LogicalDataType.NUMERIC,
		config_json={"expr": "amount + 1"},
		required_inputs=["amount"],
		status=FeatureStatus.DRAFT,
	)
	f_active = ctx["feature_svc"].create_feature(
		project_id=project.project_id,
		user_id=owner_id,
		feature_key="feat_active",
		display_name="Active Feature",
		megafamily=FeatureMegafamily.MONETARY,
		compute_kind=FeatureComputeKind.EXPRESSION,
		output_type=LogicalDataType.NUMERIC,
		config_json={"expr": "amount * 3"},
		required_inputs=["amount"],
		status=FeatureStatus.ACTIVE,
	)
	arch_fd = ctx["feature_svc"].archive_feature(f_draft.feature_id, project.project_id)
	assert arch_fd.status == FeatureStatus.ARCHIVED
	assert arch_fd.archived_from_status == FeatureStatus.DRAFT
	assert ctx["feature_svc"].unarchive_feature(f_draft.feature_id, project.project_id).status == FeatureStatus.DRAFT

	arch_fa = ctx["feature_svc"].archive_feature(f_active.feature_id, project.project_id)
	assert arch_fa.archived_from_status == FeatureStatus.ACTIVE
	assert ctx["feature_svc"].unarchive_feature(f_active.feature_id, project.project_id).status == FeatureStatus.ACTIVE

	# Legacy fallback -> DRAFT
	arch_fa2 = ctx["feature_svc"].archive_feature(f_active.feature_id, project.project_id)
	arch_fa2.archived_from_status = None
	ctx["feature_repo"].save(arch_fa2)
	assert ctx["feature_svc"].unarchive_feature(f_active.feature_id, project.project_id).status == FeatureStatus.DRAFT

	# 3. ModelVersion: APPROVED blocked; DRAFT/CANDIDATE/DEPRECATED restore exact state; legacy fallback -> DEPRECATED
	model = ctx["training_svc"].register_builtin_model(
		model_name="random_forest",
		user_id=owner_id,
		project_id=project.project_id,
	)
	v_approved = ModelVersion(
		model_id=model.model_id,
		project_id=project.project_id,
		user_id=owner_id,
		semver="v1",
		artifact_uri="models/rf/v1/model.joblib",
		status=ModelVersionStatus.APPROVED,
	)
	v_candidate = ModelVersion(
		model_id=model.model_id,
		project_id=project.project_id,
		user_id=owner_id,
		semver="v2",
		artifact_uri="models/rf/v2/model.joblib",
		status=ModelVersionStatus.CANDIDATE,
	)
	v_draft = ModelVersion(
		model_id=model.model_id,
		project_id=project.project_id,
		user_id=owner_id,
		semver="v3",
		artifact_uri="models/rf/v3/model.joblib",
		status=ModelVersionStatus.DRAFT,
	)
	for v in (v_approved, v_candidate, v_draft):
		ctx["version_repo"].save(v)

	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].archive_model_version(v_approved.version_id)

	arch_vc = ctx["training_svc"].archive_model_version(v_candidate.version_id)
	assert arch_vc.status == ModelVersionStatus.ARCHIVED
	assert arch_vc.archived_from_status == ModelVersionStatus.CANDIDATE
	assert arch_vc.archived_at is not None
	assert ctx["training_svc"].unarchive_model_version(v_candidate.version_id).status == ModelVersionStatus.CANDIDATE

	arch_vd = ctx["training_svc"].archive_model_version(v_draft.version_id)
	assert arch_vd.archived_from_status == ModelVersionStatus.DRAFT
	# Legacy fallback -> DEPRECATED
	arch_vd.archived_from_status = None
	ctx["version_repo"].save(arch_vd)
	assert ctx["training_svc"].unarchive_model_version(v_draft.version_id).status == ModelVersionStatus.DEPRECATED


def test_archived_project_and_dataset_block_mutations_mapping_fe_and_training():
	"""ISS-065: ARCHIVED Project / Dataset / Model / ModelVersion block mutations and pipeline runs."""
	ctx = _build_services()
	owner_id = uuid4()
	project = ctx["project_svc"].create_project(project_name="Guard Project", user_id=owner_id)

	raw_upload_path = "uploads/guard.csv"
	ctx["storage"].save_bytes(raw_upload_path, _make_sample_csv_bytes())
	ds, raw_art = ctx["data_svc"].import_dataset(
		file_path=raw_upload_path,
		dataset_name="guard_ds",
		project_id=project.project_id,
		user_id=owner_id,
	)
	mapping_cfg = DataMappingConfig(
		event_id_column="tx_id",
		time_column="tx_time",
		amount_column="tx_amount",
		user_id_column="cust_id",
		target_column="fraud_flag",
	)
	mapped_art = ctx["data_svc"].map_schema(ds.dataset_id, mapping_cfg)
	fe_art = DatasetArtifact(
		dataset_id=ds.dataset_id,
		parent_artifact_id=mapped_art.artifact_id,
		pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
		storage_path=f"datasets/{ds.dataset_id}/fe",
		output_paths={"train": f"datasets/{ds.dataset_id}/fe/train.parquet"},
		validation_status=ValidationStatus.PASSED,
	)
	ctx["artifact_repo"].save(fe_art)

	model = ctx["training_svc"].register_builtin_model(
		model_name="xgboost",
		user_id=owner_id,
		project_id=project.project_id,
	)
	ver = ModelVersion(
		model_id=model.model_id,
		project_id=project.project_id,
		user_id=owner_id,
		semver="v1",
		artifact_uri="models/guard/v1/model.joblib",
		status=ModelVersionStatus.CANDIDATE,
	)
	ctx["storage"].save_bytes(ver.artifact_uri, b"bytes")
	ctx["version_repo"].save(ver)

	# 1. Archive dataset -> blocks map_schema, execute_feature_engineering, start_training, start_detection_job
	ctx["data_svc"].archive_dataset(ds.dataset_id)
	with pytest.raises(ResourceConflictError):
		ctx["data_svc"].map_schema(ds.dataset_id, mapping_cfg)
	with pytest.raises(ResourceConflictError):
		ctx["data_svc"].execute_feature_engineering(ds.dataset_id, FeatureEngineeringConfig())
	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].prepare_and_dispatch(
			TrainingRunConfig(
				model_id=model.model_id,
				dataset_artifact_id=fe_art.artifact_id,
				project_id=project.project_id,
			)
		)
	with pytest.raises(ResourceConflictError):
		ctx["inference_svc"].start_detection_job(
			project_id=project.project_id,
			target_artifact_id=raw_art.artifact_id,
			use_rules=False,
		)
	ctx["data_svc"].unarchive_dataset(ds.dataset_id)

	# 2. Archive ModelVersion -> blocks activate_model_version & detection
	ctx["training_svc"].archive_model_version(ver.version_id)
	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].activate_model_version(ver.version_id)
	with pytest.raises(ResourceConflictError):
		ctx["inference_svc"].start_detection_job(
			project_id=project.project_id,
			target_artifact_id=raw_art.artifact_id,
			model_version_id=ver.version_id,
			use_rules=False,
		)
	ctx["training_svc"].unarchive_model_version(ver.version_id)

	# 3. Archive Model -> blocks training and activate_model_version
	ctx["training_svc"].archive_model(model.model_id)
	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].prepare_and_dispatch(
			TrainingRunConfig(
				model_id=model.model_id,
				dataset_artifact_id=fe_art.artifact_id,
				project_id=project.project_id,
			)
		)
	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].activate_model_version(ver.version_id)
	ctx["training_svc"].unarchive_model(model.model_id)

	# 4. Archive Project -> preserves child statuses AND blocks mutations/pipelines
	ctx["project_svc"].archive_project(project.project_id)
	assert ctx["dataset_repo"].get_by_id(ds.dataset_id).status == DatasetStatus.ACTIVE
	assert ctx["model_repo"].get_by_id(model.model_id).status == ModelStatus.ACTIVE

	with pytest.raises(ResourceConflictError):
		ctx["data_svc"].map_schema(ds.dataset_id, mapping_cfg)
	with pytest.raises(ResourceConflictError):
		ctx["data_svc"].execute_feature_engineering(ds.dataset_id, FeatureEngineeringConfig())
	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].prepare_and_dispatch(
			TrainingRunConfig(
				model_id=model.model_id,
				dataset_artifact_id=fe_art.artifact_id,
				project_id=project.project_id,
			)
		)
	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].activate_model_version(ver.version_id)
	with pytest.raises(ResourceConflictError):
		ctx["inference_svc"].start_detection_job(
			project_id=project.project_id,
			target_artifact_id=raw_art.artifact_id,
			use_rules=False,
		)


def test_reset_project_schema_stays_locked_when_archived_dataset_or_rule_exists():
	"""ISS-065 / BR-PM-03: Archiving all datasets/rules must NOT unlock raw_schema or allow reset."""
	ctx = _build_services()
	owner_id = uuid4()
	project = ctx["project_svc"].create_project(project_name="Schema Lock Project", user_id=owner_id)

	raw_upload_path = "uploads/schema_lock.csv"
	ctx["storage"].save_bytes(raw_upload_path, _make_sample_csv_bytes())
	ds, _ = ctx["data_svc"].import_dataset(
		file_path=raw_upload_path,
		dataset_name="lock_ds",
		project_id=project.project_id,
		user_id=owner_id,
	)
	rule, _ = ctx["rule_mgr"].create_rule(
		project_id=project.project_id,
		rule_code="R_LOCK",
		name="Lock Rule",
		description="locks schema",
		condition={">": [{"var": "tx_amount"}, 10]},
		action=RuleAction.REVIEW,
		status=RuleStatus.INACTIVE,
		user_id=owner_id,
	)
	assert ctx["project_svc"].get_project(project.project_id).is_schema_locked

	# Archive both dataset and rule
	ctx["data_svc"].archive_dataset(ds.dataset_id)
	ctx["rule_mgr"].archive_rule(rule.rule_id)

	# Schema must remain locked and reset_project_schema must raise ResourceConflictError (409)
	proj_after = ctx["project_svc"].get_project(project.project_id)
	assert proj_after.is_schema_locked
	assert proj_after.raw_schema is not None
	with pytest.raises(ResourceConflictError):
		ctx["project_svc"].reset_project_schema(project.project_id)


def test_unarchive_feature_and_feature_set_blocked_while_dependency_is_archived():
	"""ISS-065 / INV-011: Cannot unarchive a dependent Feature or FeatureSet while a referenced Feature is ARCHIVED."""
	ctx = _build_services()
	owner_id = uuid4()
	project = ctx["project_svc"].create_project(project_name="Dep Guard Project", user_id=owner_id)

	base_feat = ctx["feature_svc"].create_feature(
		project_id=project.project_id,
		user_id=owner_id,
		feature_key="feat_base_dep",
		display_name="Base Feature",
		megafamily=FeatureMegafamily.MONETARY,
		compute_kind=FeatureComputeKind.EXPRESSION,
		output_type=LogicalDataType.NUMERIC,
		config_json={"expr": "amount * 2"},
		required_inputs=["amount"],
		status=FeatureStatus.ACTIVE,
	)
	derived_feat = ctx["feature_svc"].create_feature(
		project_id=project.project_id,
		user_id=owner_id,
		feature_key="feat_derived_dep",
		display_name="Derived Feature",
		megafamily=FeatureMegafamily.MONETARY,
		compute_kind=FeatureComputeKind.EXPRESSION,
		output_type=LogicalDataType.NUMERIC,
		config_json={"expr": "feat_base_dep + 1"},
		required_inputs=["amount"],
		depends_on_feature_ids=[base_feat.feature_id],
		status=FeatureStatus.ACTIVE,
	)
	fset = ctx["feature_svc"].create_feature_set(
		project_id=project.project_id,
		user_id=owner_id,
		set_key="pkg_dep_guard",
		name="Dep Guard Set",
		feature_ids=[base_feat.feature_id],
	)

	# Archive in valid reverse dependency order: set -> derived -> base
	ctx["feature_svc"].archive_feature_set(fset.feature_set_id, project.project_id)
	ctx["feature_svc"].archive_feature(derived_feat.feature_id, project.project_id)
	ctx["feature_svc"].archive_feature(base_feat.feature_id, project.project_id)

	# Attempting to unarchive derived or set while base is still ARCHIVED must raise 409
	with pytest.raises(ResourceConflictError):
		ctx["feature_svc"].unarchive_feature(derived_feat.feature_id, project.project_id)
	with pytest.raises(ResourceConflictError):
		ctx["feature_svc"].unarchive_feature_set(fset.feature_set_id, project.project_id)

	# Once base is restored, both derived and feature set restore cleanly
	ctx["feature_svc"].unarchive_feature(base_feat.feature_id, project.project_id)
	restored_derived = ctx["feature_svc"].unarchive_feature(derived_feat.feature_id, project.project_id)
	restored_set = ctx["feature_svc"].unarchive_feature_set(fset.feature_set_id, project.project_id)
	assert restored_derived.status == FeatureStatus.ACTIVE
	assert restored_set.status == FeatureSetStatus.ACTIVE


def test_archive_global_builtin_model_blocked_when_project_detection_job_active():
	"""ISS-065 / INV-011: Archiving a global built-in Model (project_id=None) must still check active DetectionJobs across projects."""
	ctx = _build_services()
	owner_id = uuid4()
	project = ctx["project_svc"].create_project(project_name="Builtin Job Guard Project", user_id=owner_id)

	builtin_model = ctx["training_svc"].register_builtin_model(
		model_name="xgboost",
		user_id=owner_id,
		project_id=None,
	)
	ver = ModelVersion(
		model_id=builtin_model.model_id,
		project_id=project.project_id,
		user_id=owner_id,
		semver="v1",
		artifact_uri=f"models/{builtin_model.model_id}/v1/model.joblib",
		status=ModelVersionStatus.CANDIDATE,
	)
	ctx["version_repo"].save(ver)
	job = DetectionJob(
		project_id=project.project_id,
		deployment_id=ver.version_id,
		model_version_id=ver.version_id,
		input_path="dummy.csv",
		status=DetectionJobStatus.RUNNING,
	)
	ctx["job_repo"].save(job)

	with pytest.raises(ResourceConflictError):
		ctx["training_svc"].archive_model(builtin_model.model_id)

	job.status = DetectionJobStatus.COMPLETED
	ctx["job_repo"].save(job)

	archived = ctx["training_svc"].archive_model(builtin_model.model_id)
	assert archived.status == ModelStatus.ARCHIVED
