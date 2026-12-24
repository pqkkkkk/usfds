"""M2 acceptance tests for Decision Engine persistence, Alembic migration & archive guard (ISS-079)."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from usfds_core.domain.entities.case import Case
from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import (
	DetectionJobStatus,
	ExecutionType,
	ModelStatus,
	ModelVersionStatus,
	ProjectStatus,
	RuleAction,
	UserStatus,
)
from usfds_core.domain.entities.model import Model, ModelVersion
from usfds_core.domain.entities.rule import Rule, RuleVersion
from usfds_core.domain.entities.system import Project, User
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.storage.in_memory_storage import InMemoryFileStorage
from usfds_infra.database import (
	SqliteDatasetArtifactRepository,
	SqliteDatasetRepository,
	SqliteDetectionJobRepository,
	SqliteModelRepository,
	SqliteModelVersionRepository,
	SqliteProjectRepository,
	SqliteRuleRepository,
	SqliteRuleVersionRepository,
	SqliteTrainingRunRepository,
	SqlUserRepository,
)
from usfds_infra.database.case_repositories import SqliteCaseRepository
from usfds_infra.database.migrate import head_revisions, schema_drift


def test_decision_engine_migrations_and_archive_guard(db_engine, db_session):
	assert len(head_revisions()) == 1
	assert schema_drift(db_engine) == []

	user_repo = SqlUserRepository(db_session)
	proj_repo = SqliteProjectRepository(db_session)
	rule_repo = SqliteRuleRepository(db_session)
	rule_ver_repo = SqliteRuleVersionRepository(db_session)
	job_repo = SqliteDetectionJobRepository(db_session)
	case_repo = SqliteCaseRepository(db_session)
	model_repo = SqliteModelRepository(db_session)
	model_ver_repo = SqliteModelVersionRepository(db_session)

	owner = user_repo.save(
		User(
			user_id=uuid4(),
			username="dec_owner",
			email="dec@usfds.local",
			full_name="Decision Owner",
			password_hash="h",
			status=UserStatus.ACTIVE,
		)
	)
	m_champ = model_repo.save(
		Model(
			project_id=None,
			model_name="champ_m",
			user_id=owner.user_id,
			execution_type=ExecutionType.BUILTIN,
			status=ModelStatus.ACTIVE,
		)
	)
	mv_champ = model_ver_repo.save(
		ModelVersion(
			model_id=m_champ.model_id,
			semver="1.0.0",
			artifact_uri="models/test/champ/v1",
			user_id=owner.user_id,
			status=ModelVersionStatus.APPROVED,
		)
	)

	policy_payload = {
		"model_aggregation": "THRESHOLD_CALIBRATED",
		"hybrid_mode": "MATRIX_2D",
		"models": [
			{
				"model_version_id": str(mv_champ.version_id),
				"model_name": "xgboost",
				"weight": 2.0,
				"threshold": 0.45,
				"role": "CHAMPION",
			}
		],
		"enable_blacklist_prescreen": True,
	}

	proj = Project(
		project_name="Decision Engine Project",
		user_id=owner.user_id,
		status=ProjectStatus.ACTIVE,
		default_decision_policy=policy_payload,
	)
	proj_repo.save(proj)

	m_proj = model_repo.save(
		Model(
			project_id=proj.project_id,
			model_name="challenger_m",
			user_id=owner.user_id,
			execution_type=ExecutionType.BUILTIN,
			status=ModelStatus.ACTIVE,
		)
	)
	mv_challenger = model_ver_repo.save(
		ModelVersion(
			model_id=m_proj.model_id,
			project_id=proj.project_id,
			semver="1.0.0",
			artifact_uri="models/test/challenger/v1",
			user_id=owner.user_id,
			status=ModelVersionStatus.DRAFT,
		)
	)

	rule = rule_repo.save(
		Rule(
			project_id=proj.project_id,
			user_id=owner.user_id,
			rule_code="R-WT-01",
			name="Weighted Rule",
			description="Weighted rule test",
		)
	)
	rv = rule_ver_repo.save(
		RuleVersion(
			rule_id=rule.rule_id,
			version_number=1,
			condition={">": [{"var": "amount"}, 1000]},
			action=RuleAction.REVIEW,
			risk_weight=62.5,
		)
	)

	multi_policy = {
		**policy_payload,
		"models": [
			*policy_payload["models"],
			{
				"model_version_id": str(mv_challenger.version_id),
				"model_name": "challenger",
				"weight": 1.0,
				"threshold": 0.5,
				"role": "ACTIVE",
			},
		],
	}
	job = job_repo.save(
		DetectionJob(
			project_id=proj.project_id,
			user_id=owner.user_id,
			model_version_id=mv_champ.version_id,
			decision_policy=multi_policy,
			status=DetectionJobStatus.RUNNING,
		)
	)

	evidence = {
		"model_scores_breakdown": [{"model_name": "xgboost", "raw_score": 0.82}],
		"rule_risk_score": 62.5,
		"unified_risk_score": 74.2,
		"watchlist_hit": None,
		"decision_trace": [{"step": "LAYER3_HYBRID", "decision": "REVIEW"}],
	}
	case = case_repo.save(
		Case(
			project_id=proj.project_id,
			event_id="evt-dec-1",
			user_id="usr-1",
			tx_timestamp=datetime.now(timezone.utc),
			amount=1500.0,
			final_action=RuleAction.REVIEW,
			dataset_artifact_id=None,
			detection_job_id=job.job_id,
			model_version_id=mv_champ.version_id,
			model_score=0.82,
			decision_evidence=evidence,
		)
	)
	db_session.flush()
	db_session.expire_all()

	loaded_proj = proj_repo.get_by_id(proj.project_id)
	assert loaded_proj.default_decision_policy["hybrid_mode"] == "MATRIX_2D"

	loaded_rv = rule_ver_repo.get_by_id(rv.rule_version_id)
	assert loaded_rv.risk_weight == pytest.approx(62.5)

	loaded_job = job_repo.get_by_id(job.job_id)
	assert len(loaded_job.decision_policy["models"]) == 2

	loaded_case = case_repo.get_by_id(case.case_id)
	assert loaded_case.decision_evidence["unified_risk_score"] == pytest.approx(74.2)

	# Archive guard (INV-011): mv_challenger is referenced ONLY inside job.decision_policy.models
	svc = TrainingOrchestrationService(
		dispatcher=None,
		training_run_repo=SqliteTrainingRunRepository(db_session),
		model_version_repo=model_ver_repo,
		model_repo=model_repo,
		dataset_artifact_repo=SqliteDatasetArtifactRepository(db_session),
		file_storage=InMemoryFileStorage(),
		dataset_repo=SqliteDatasetRepository(db_session),
		project_repo=proj_repo,
		detection_job_repo=job_repo,
	)
	with pytest.raises(ResourceConflictError):
		svc.archive_model_version(mv_challenger.version_id)
	with pytest.raises(ResourceConflictError):
		svc.archive_model(m_proj.model_id)
