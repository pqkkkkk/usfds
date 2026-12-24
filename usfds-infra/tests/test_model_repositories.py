from uuid import uuid4

from usfds_core.domain.entities.enums import ExecutionType, RiskLevel
from usfds_core.domain.entities.model import Model
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database import SqliteModelRepository, SqliteProjectRepository, SqlUserRepository, session_scope


def test_get_model_with_risk_level_returns_entity(session_factory):
	"""ISS-035: Reading a model with a non-null risk_level returns RiskLevel enum without NameError."""
	user_id = uuid4()
	project_id = uuid4()
	model = Model(
		model_id=uuid4(),
		project_id=project_id,
		user_id=user_id,
		model_name="xgb_fraud",
		display_name="XGB Fraud",
		execution_type=ExecutionType.BUILTIN,
		risk_level=RiskLevel.HIGH,
	)

	with session_scope(session_factory) as session:
		SqlUserRepository(session).save(
			User(user_id=user_id, username="u_model", email="u_model@usfds.local", full_name="U", password_hash="h")
		)
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=user_id, project_name="P")
		)
		repo = SqliteModelRepository(session)
		repo.save(model)

	with session_scope(session_factory) as session:
		repo = SqliteModelRepository(session)
		loaded = repo.get_by_id(model.model_id)

	assert loaded is not None
	assert loaded.risk_level == RiskLevel.HIGH


def test_training_run_repo_persists_external_job_id_and_compute_metadata(session_factory):
	"""ISS-009: SqliteTrainingRunRepository persists and reloads external_job_id and compute_metadata."""
	from usfds_core.domain.entities.enums import TrainingRunStatus
	from usfds_core.domain.entities.model import TrainingRun
	from usfds_infra.database import SqliteTrainingRunRepository

	user_id = uuid4()
	project_id = uuid4()
	model_id = uuid4()
	run = TrainingRun(
		run_id=uuid4(),
		project_id=project_id,
		user_id=user_id,
		model_id=model_id,
		run_name="modal-remote-run",
		status=TrainingRunStatus.RUNNING,
		compute_target="modal",
		external_job_id="fc-123",
		compute_metadata={
			"requested_target": "auto",
			"resolved_target": "modal",
			"resource_tier": "gpu",
			"provider": "modal",
			"selection_reason": "Mô hình PyTorch/Graph cần GPU",
		},
	)

	with session_scope(session_factory) as session:
		SqlUserRepository(session).save(
			User(user_id=user_id, username="u_run", email="u_run@usfds.local", full_name="U", password_hash="h")
		)
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=user_id, project_name="P")
		)
		SqliteModelRepository(session).save(
			Model(
				model_id=model_id,
				project_id=project_id,
				user_id=user_id,
				model_name="fraud_gnn",
				execution_type=ExecutionType.SCRIPT,
			)
		)
		SqliteTrainingRunRepository(session).save(run)

	with session_scope(session_factory) as session:
		loaded = SqliteTrainingRunRepository(session).get_by_id(run.run_id)

	assert loaded is not None
	assert loaded.compute_target == "modal"
	assert loaded.external_job_id == "fc-123"
	assert loaded.compute_metadata == {
		"requested_target": "auto",
		"resolved_target": "modal",
		"resource_tier": "gpu",
		"provider": "modal",
		"selection_reason": "Mô hình PyTorch/Graph cần GPU",
	}


def test_training_run_repo_list_active_by_project(session_factory):
	"""ISS-048: list_active_by_project returns only PENDING/RUNNING runs belonging to the target project."""
	from usfds_core.domain.entities.enums import TrainingRunStatus
	from usfds_core.domain.entities.model import TrainingRun
	from usfds_infra.database import SqliteTrainingRunRepository

	user_id = uuid4()
	p1_id = uuid4()
	p2_id = uuid4()
	m1_id = uuid4()
	m2_id = uuid4()

	r_pending = TrainingRun(project_id=p1_id, user_id=user_id, model_id=m1_id, run_name="p1-pending", status=TrainingRunStatus.PENDING)
	r_running = TrainingRun(project_id=p1_id, user_id=user_id, model_id=m1_id, run_name="p1-running", status=TrainingRunStatus.RUNNING)
	r_done = TrainingRun(project_id=p1_id, user_id=user_id, model_id=m1_id, run_name="p1-done", status=TrainingRunStatus.COMPLETED)
	r_other = TrainingRun(project_id=p2_id, user_id=user_id, model_id=m2_id, run_name="p2-running", status=TrainingRunStatus.RUNNING)

	with session_scope(session_factory) as session:
		SqlUserRepository(session).save(
			User(user_id=user_id, username="u_active", email="u_active@usfds.local", full_name="U", password_hash="h")
		)
		SqliteProjectRepository(session).save(Project(project_id=p1_id, user_id=user_id, project_name="P1"))
		SqliteProjectRepository(session).save(Project(project_id=p2_id, user_id=user_id, project_name="P2"))
		SqliteModelRepository(session).save(
			Model(model_id=m1_id, project_id=p1_id, user_id=user_id, model_name="m1", execution_type=ExecutionType.BUILTIN)
		)
		SqliteModelRepository(session).save(
			Model(model_id=m2_id, project_id=p2_id, user_id=user_id, model_name="m2", execution_type=ExecutionType.BUILTIN)
		)
		repo = SqliteTrainingRunRepository(session)
		for r in (r_pending, r_running, r_done, r_other):
			repo.save(r)

	with session_scope(session_factory) as session:
		active = SqliteTrainingRunRepository(session).list_active_by_project(p1_id)

	assert {r.run_id for r in active} == {r_pending.run_id, r_running.run_id}


def test_training_run_preprocessing_roundtrip_and_modal_deps(session_factory):
	"""ISS-077 / INV-006: TrainingRun persists preprocessing_config & selected_features; Modal base deps include imblearn & ce."""
	from usfds_core.domain.entities.enums import TrainingRunStatus
	from usfds_core.domain.entities.model import TrainingRun
	from usfds_infra.compute.modal_images import get_profile_dependencies
	from usfds_infra.database import SqliteTrainingRunRepository

	deps = get_profile_dependencies("tabular-sklearn")
	assert any(p.startswith("imbalanced-learn") for p in deps), deps
	assert any(p.startswith("category-encoders") for p in deps), deps

	user_id = uuid4()
	project_id = uuid4()
	model_id = uuid4()
	prep_cfg = {
		"scaler": "robust",
		"categorical_encoder": "binary",
		"resampling": {"method": "smote", "random_state": 42},
	}
	selected = ["amount", "merchant_risk"]
	run = TrainingRun(
		run_id=uuid4(),
		project_id=project_id,
		user_id=user_id,
		model_id=model_id,
		run_name="prep-roundtrip-run",
		status=TrainingRunStatus.COMPLETED,
		preprocessing_config=prep_cfg,
		selected_features=selected,
	)

	with session_scope(session_factory) as session:
		SqlUserRepository(session).save(
			User(user_id=user_id, username="u_prep", email="u_prep@usfds.local", full_name="U", password_hash="h")
		)
		SqliteProjectRepository(session).save(Project(project_id=project_id, user_id=user_id, project_name="P-prep"))
		SqliteModelRepository(session).save(
			Model(model_id=model_id, project_id=project_id, user_id=user_id, model_name="xgboost", execution_type=ExecutionType.BUILTIN)
		)
		SqliteTrainingRunRepository(session).save(run)

	with session_scope(session_factory) as session:
		loaded = SqliteTrainingRunRepository(session).get_by_id(run.run_id)

	assert loaded is not None
	assert loaded.preprocessing_config == prep_cfg
	assert loaded.selected_features == selected



