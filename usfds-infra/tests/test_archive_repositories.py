"""M2 acceptance tests for SQLAlchemy repository include_archived filtering across all 7 lineage resources (ISS-065)."""
from datetime import datetime, timezone
from uuid import uuid4

from usfds_core.domain.entities.dataset import Dataset
from usfds_core.domain.entities.enums import (
	DatasetStatus,
	ExecutionType,
	FeatureComputeKind,
	FeatureMegafamily,
	FeatureSetStatus,
	FeatureStatus,
	LogicalDataType,
	ModelStatus,
	ModelVersionStatus,
	ProjectStatus,
	RuleStatus,
	UserStatus,
)
from usfds_core.domain.entities.feature import Feature, FeatureSet
from usfds_core.domain.entities.model import Model, ModelVersion
from usfds_core.domain.entities.rule import Rule
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database.repos.auth import SqlUserRepository
from usfds_infra.database.repos.dataset import SqliteDatasetRepository
from usfds_infra.database.repos.feature import SqlFeatureRepository, SqlFeatureSetRepository
from usfds_infra.database.repos.model import SqliteModelRepository, SqliteModelVersionRepository
from usfds_infra.database.repos.project import SqliteProjectRepository
from usfds_infra.database.repos.rule import SqliteRuleRepository


def test_repo_list_queries_hide_archived_by_default_and_support_include_archived(db_session):
	"""ISS-065: All 7 SQLAlchemy repositories hide ARCHIVED rows by default and expose them with include_archived=True or status=ARCHIVED."""
	now = datetime.now(timezone.utc)
	user_repo = SqlUserRepository(db_session)
	proj_repo = SqliteProjectRepository(db_session)
	ds_repo = SqliteDatasetRepository(db_session)
	rule_repo = SqliteRuleRepository(db_session)
	feat_repo = SqlFeatureRepository(db_session)
	fset_repo = SqlFeatureSetRepository(db_session)
	model_repo = SqliteModelRepository(db_session)
	ver_repo = SqliteModelVersionRepository(db_session)

	owner = user_repo.save(
		User(
			user_id=uuid4(),
			username="arch_owner",
			email="arch@usfds.local",
			full_name="Archive Owner",
			password_hash="h",
			status=UserStatus.ACTIVE,
		)
	)

	# 1. Projects
	p_active = proj_repo.save(Project(project_name="Active Proj", user_id=owner.user_id, status=ProjectStatus.ACTIVE))
	p_arch = proj_repo.save(
		Project(
			project_name="Archived Proj",
			user_id=owner.user_id,
			status=ProjectStatus.ARCHIVED,
			archived_at=now,
		)
	)
	assert [p.project_id for p in proj_repo.list_all(user_id=owner.user_id)] == [p_active.project_id]
	assert {p.project_id for p in proj_repo.list_all(user_id=owner.user_id, include_archived=True)} == {
		p_active.project_id,
		p_arch.project_id,
	}
	assert [p.project_id for p in proj_repo.list_all(user_id=owner.user_id, status=ProjectStatus.ARCHIVED)] == [
		p_arch.project_id
	]
	assert proj_repo.get_by_id(p_arch.project_id).archived_at is not None

	# 2. Datasets
	d_active = ds_repo.save(
		Dataset(dataset_name="ds_active", user_id=owner.user_id, project_id=p_active.project_id, status=DatasetStatus.ACTIVE)
	)
	d_arch = ds_repo.save(
		Dataset(
			dataset_name="ds_arch",
			user_id=owner.user_id,
			project_id=p_active.project_id,
			status=DatasetStatus.ARCHIVED,
			archived_at=now,
		)
	)
	assert [d.dataset_id for d in ds_repo.list_by_project(p_active.project_id)] == [d_active.dataset_id]
	assert {d.dataset_id for d in ds_repo.list_by_project(p_active.project_id, include_archived=True)} == {
		d_active.dataset_id,
		d_arch.dataset_id,
	}
	assert [d.dataset_id for d in ds_repo.list_all(project_id=p_active.project_id)] == [d_active.dataset_id]
	assert [d.dataset_id for d in ds_repo.list_all(project_id=p_active.project_id, status=DatasetStatus.ARCHIVED)] == [
		d_arch.dataset_id
	]
	assert ds_repo.get_by_id(d_arch.dataset_id).archived_at is not None

	# 3. Rules
	r_active = rule_repo.save(
		Rule(
			project_id=p_active.project_id,
			user_id=owner.user_id,
			rule_code="R_ACT",
			name="Active Rule",
			description="d",
			status=RuleStatus.INACTIVE,
		)
	)
	r_arch = rule_repo.save(
		Rule(
			project_id=p_active.project_id,
			user_id=owner.user_id,
			rule_code="R_ARCH",
			name="Archived Rule",
			description="d",
			status=RuleStatus.ARCHIVED,
			archived_at=now,
			archived_from_status=RuleStatus.DRAFT,
		)
	)
	assert [r.rule_id for r in rule_repo.list_by_project(p_active.project_id)] == [r_active.rule_id]
	assert {r.rule_id for r in rule_repo.list_by_project(p_active.project_id, include_archived=True)} == {
		r_active.rule_id,
		r_arch.rule_id,
	}
	fetched_r = rule_repo.get_by_id(r_arch.rule_id)
	assert fetched_r.archived_from_status == RuleStatus.DRAFT
	assert fetched_r.archived_at is not None

	# 4. Features
	f_active = feat_repo.save(
		Feature(
			project_id=p_active.project_id,
			user_id=owner.user_id,
			feature_key="f_act",
			display_name="F Active",
			megafamily=FeatureMegafamily.MONETARY,
			compute_kind=FeatureComputeKind.EXPRESSION,
			output_type=LogicalDataType.NUMERIC,
			config_json={"expr": "amount * 2"},
			status=FeatureStatus.ACTIVE,
		)
	)
	f_arch = feat_repo.save(
		Feature(
			project_id=p_active.project_id,
			user_id=owner.user_id,
			feature_key="f_arch",
			display_name="F Arch",
			megafamily=FeatureMegafamily.MONETARY,
			compute_kind=FeatureComputeKind.EXPRESSION,
			output_type=LogicalDataType.NUMERIC,
			config_json={"expr": "amount * 3"},
			status=FeatureStatus.ARCHIVED,
			archived_at=now,
			archived_from_status=FeatureStatus.DRAFT,
		)
	)
	assert [f.feature_id for f in feat_repo.list_by_project(p_active.project_id, include_builtin=False)] == [
		f_active.feature_id
	]
	assert {
		f.feature_id for f in feat_repo.list_by_project(p_active.project_id, include_builtin=False, include_archived=True)
	} == {f_active.feature_id, f_arch.feature_id}
	assert [
		f.feature_id
		for f in feat_repo.list_by_project(p_active.project_id, include_builtin=False, status=FeatureStatus.ARCHIVED.value)
	] == [f_arch.feature_id]
	fetched_f = feat_repo.get_by_id(f_arch.feature_id)
	assert fetched_f.archived_from_status == FeatureStatus.DRAFT
	assert fetched_f.archived_at is not None

	# 5. FeatureSets
	fs_active = fset_repo.save(
		FeatureSet(
			project_id=p_active.project_id,
			user_id=owner.user_id,
			set_key="fs_act",
			name="FS Active",
			feature_ids=[f_active.feature_id],
			status=FeatureSetStatus.ACTIVE,
		)
	)
	fs_arch = fset_repo.save(
		FeatureSet(
			project_id=p_active.project_id,
			user_id=owner.user_id,
			set_key="fs_arch",
			name="FS Archived",
			feature_ids=[f_active.feature_id],
			status=FeatureSetStatus.ARCHIVED,
			archived_at=now,
		)
	)
	assert [s.feature_set_id for s in fset_repo.list_by_project(p_active.project_id, include_builtin=False)] == [
		fs_active.feature_set_id
	]
	assert {
		s.feature_set_id
		for s in fset_repo.list_by_project(p_active.project_id, include_builtin=False, include_archived=True)
	} == {fs_active.feature_set_id, fs_arch.feature_set_id}
	assert fset_repo.get_by_id(fs_arch.feature_set_id).archived_at is not None

	# 6. Models
	m_active = model_repo.save(
		Model(
			model_name="m_active",
			project_id=p_active.project_id,
			user_id=owner.user_id,
			execution_type=ExecutionType.BUILTIN,
			status=ModelStatus.ACTIVE,
		)
	)
	m_arch = model_repo.save(
		Model(
			model_name="m_arch",
			project_id=p_active.project_id,
			user_id=owner.user_id,
			execution_type=ExecutionType.BUILTIN,
			status=ModelStatus.ARCHIVED,
			archived_at=now,
		)
	)
	assert [m.model_id for m in model_repo.list_models()] == [m_active.model_id]
	assert {m.model_id for m in model_repo.list_models(include_archived=True)} == {m_active.model_id, m_arch.model_id}
	assert [m.model_id for m in model_repo.list_models(status=ModelStatus.ARCHIVED)] == [m_arch.model_id]
	assert model_repo.get_by_id(m_arch.model_id).archived_at is not None

	# 7. ModelVersions (and get_latest_version still sees archived v2 so semver sequence never collides)
	v1 = ver_repo.save(
		ModelVersion(
			model_id=m_active.model_id,
			project_id=p_active.project_id,
			user_id=owner.user_id,
			semver="v1",
			artifact_uri="models/v1.joblib",
			status=ModelVersionStatus.CANDIDATE,
		)
	)
	v2_arch = ver_repo.save(
		ModelVersion(
			model_id=m_active.model_id,
			project_id=p_active.project_id,
			user_id=owner.user_id,
			semver="v2",
			artifact_uri="models/v2.joblib",
			status=ModelVersionStatus.ARCHIVED,
			archived_at=now,
			archived_from_status=ModelVersionStatus.CANDIDATE,
		)
	)
	assert [v.version_id for v in ver_repo.list_by_model(m_active.model_id, project_id=p_active.project_id)] == [
		v1.version_id
	]
	assert {
		v.version_id
		for v in ver_repo.list_by_model(m_active.model_id, project_id=p_active.project_id, include_archived=True)
	} == {v1.version_id, v2_arch.version_id}
	assert [
		v.version_id
		for v in ver_repo.list_by_model(
			m_active.model_id, project_id=p_active.project_id, status=ModelVersionStatus.ARCHIVED
		)
	] == [v2_arch.version_id]
	latest = ver_repo.get_latest_version(m_active.model_id, project_id=p_active.project_id, scope_to_project=True)
	assert latest is not None and latest.semver == "v2"
	fetched_v2 = ver_repo.get_by_id(v2_arch.version_id)
	assert fetched_v2.archived_from_status == ModelVersionStatus.CANDIDATE
	assert fetched_v2.archived_at is not None
