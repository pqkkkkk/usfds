"""Alembic migration contract (ISS-020) and PostgreSQL DDL compatibility (guard G1)."""
import io
from contextlib import redirect_stdout
from uuid import uuid4

from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from usfds_core.domain.entities.system import Project
from usfds_infra.database import Base, SqliteProjectRepository, create_session_factory, create_sqlite_engine, init_db
from usfds_infra.database.migrate import alembic_config, head_revisions, schema_drift


def _current_revision(engine) -> str:
	with engine.connect() as connection:
		return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def test_migrations_have_exactly_one_head():
	assert len(head_revisions()) == 1


def test_fresh_database_upgrades_to_head_and_matches_orm_models(tmp_path):
	engine = create_sqlite_engine(tmp_path / "fresh.db")

	init_db(engine)

	assert _current_revision(engine) == head_revisions()[0]
	assert schema_drift(engine) == []
	engine.dispose()


def test_legacy_database_created_by_create_all_keeps_rows_and_reaches_head(tmp_path):
	from usfds_core.domain.entities.system import User
	from usfds_infra.database import SqlUserRepository

	engine = create_sqlite_engine(tmp_path / "legacy.db")
	Base.metadata.create_all(engine)  # how databases were created before Alembic
	project_id = uuid4()
	user_id = uuid4()
	factory = create_session_factory(engine)
	with factory() as session:
		SqlUserRepository(session).save(
			User(user_id=user_id, username="legacy_owner", email="legacy@usfds.local", full_name="Legacy", password_hash="h")
		)
		SqliteProjectRepository(session).save(Project(project_id=project_id, user_id=user_id, project_name="Legacy"))
		session.commit()

	init_db(engine)
	init_db(engine)  # idempotent on every startup

	assert _current_revision(engine) == head_revisions()[0]
	with factory() as session:
		assert SqliteProjectRepository(session).get_by_id(project_id).project_name == "Legacy"
	engine.dispose()


def test_init_db_is_safe_to_call_on_every_startup(tmp_path):
	engine = create_sqlite_engine(tmp_path / "restart.db")
	init_db(engine)
	tables_before = set(inspect(engine).get_table_names())

	init_db(engine)

	assert set(inspect(engine).get_table_names()) == tables_before
	engine.dispose()


def test_all_migrations_render_as_postgresql_sql_offline():
	output = io.StringIO()
	with redirect_stdout(output):
		command.upgrade(alembic_config("postgresql+psycopg://usfds@localhost/usfds"), "head", sql=True)
	sql = output.getvalue()
	assert "CREATE TABLE projects" in sql
	assert "alembic_version" in sql


def test_every_orm_table_and_index_compiles_for_postgresql():
	dialect = postgresql.dialect()
	for table in Base.metadata.sorted_tables:
		if table.name.startswith(("dummy_", "test_")):
			continue
		str(CreateTable(table).compile(dialect=dialect))
		for index in table.indexes:
			str(CreateIndex(index).compile(dialect=dialect))


def test_user_id_and_fk_migration_backfills_enforces_fks_and_renders_pg(tmp_path):
	"""ISS-043 & ISS-023: Migration adds NOT NULL user_id with backfill, cleans builtin model user_id, and enforces FKs."""
	import pytest
	from sqlalchemy.exc import IntegrityError
	from usfds_infra.database.models import DatasetModel, DetectionJobModel, MLModel, ModelVersionModel, RuleModel, TrainingRunModel, UserModel

	db_file = tmp_path / "fk_mig.db"
	engine = create_sqlite_engine(db_file)
	cfg = alembic_config(f"sqlite:///{db_file.as_posix()}")
	command.upgrade(cfg, "845d529c5502")

	alice_id = str(uuid4())
	proj_id = str(uuid4())
	builtin_model_id = str(uuid4())
	custom_model_id = str(uuid4())
	rule_id = str(uuid4())
	job_id = str(uuid4())
	run_id = str(uuid4())
	ver_id = str(uuid4())

	with engine.begin() as conn:
		conn.execute(
			text(
				"INSERT INTO users (user_id, username, email, full_name, password_hash, status, created_at, updated_at) "
				"VALUES (:uid, 'alice', 'alice@usfds.local', 'Alice', 'hash', 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO projects (project_id, project_name, user_id, status, created_at, updated_at) "
				"VALUES (:pid, 'Proj A', :uid, 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO models (model_id, project_id, user_id, model_name, execution_type, created_at, updated_at) "
				"VALUES (:mid, NULL, '00000000-0000-0000-0000-000000000000', 'random_forest', 'BUILTIN', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"mid": builtin_model_id},
		)
		conn.execute(
			text(
				"INSERT INTO models (model_id, project_id, user_id, model_name, execution_type, created_at, updated_at) "
				"VALUES (:mid, :pid, :uid, 'custom_rf', 'SCRIPT', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"mid": custom_model_id, "pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO rules (rule_id, project_id, rule_code, name, status, created_by, created_at, updated_at) "
				"VALUES (:rid, :pid, 'R-01', 'Rule 1', 'ACTIVE', 'alice', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"rid": rule_id, "pid": proj_id},
		)
		conn.execute(
			text(
				"INSERT INTO detection_jobs (job_id, project_id, input_path, score_threshold, use_rules, status, created_by, created_at) "
				"VALUES (:jid, :pid, 'raw.csv', 0.5, 1, 'COMPLETED', 'alice', CURRENT_TIMESTAMP)"
			),
			{"jid": job_id, "pid": proj_id},
		)
		conn.execute(
			text(
				"INSERT INTO training_runs (run_id, project_id, model_id, run_name, status, default_threshold, created_by, created_at) "
				"VALUES (:run_id, :pid, :mid, 'Run 1', 'COMPLETED', 0.5, 'alice', CURRENT_TIMESTAMP)"
			),
			{"run_id": run_id, "pid": proj_id, "mid": custom_model_id},
		)
		conn.execute(
			text(
				"INSERT INTO model_versions (version_id, model_id, project_id, run_id, semver, artifact_uri, decision_threshold, status, registered_by, registered_at) "
				"VALUES (:vid, :mid, :pid, :run_id, 'v1', 'models/v1.zip', 0.5, 'CANDIDATE', NULL, CURRENT_TIMESTAMP)"
			),
			{"vid": ver_id, "mid": custom_model_id, "pid": proj_id, "run_id": run_id},
		)

	init_db(engine)
	assert schema_drift(engine) == []

	factory = create_session_factory(engine)
	with factory() as session:
		assert session.get(MLModel, builtin_model_id).user_id is None
		assert session.get(MLModel, custom_model_id).user_id == alice_id
		assert session.get(RuleModel, rule_id).user_id == alice_id
		assert session.get(DetectionJobModel, job_id).user_id == alice_id
		assert session.get(TrainingRunModel, run_id).user_id == alice_id
		assert session.get(ModelVersionModel, ver_id).user_id == alice_id

		# FK violation: non-existent user_id
		with pytest.raises(IntegrityError):
			with session.begin_nested():
				session.add(
					DatasetModel(
						dataset_id=str(uuid4()),
						project_id=proj_id,
						user_id=str(uuid4()),
						dataset_name="bad_user_ds",
					)
				)
				session.flush()

		# FK violation: non-existent project_id
		with pytest.raises(IntegrityError):
			with session.begin_nested():
				session.add(
					RuleModel(
						rule_id=str(uuid4()),
						project_id=str(uuid4()),
						user_id=alice_id,
						rule_code="R-BAD",
						name="Bad Proj",
					)
				)
				session.flush()

		# ON DELETE RESTRICT prevents deleting user who owns resources
		with pytest.raises(IntegrityError):
			with session.begin_nested():
				session.delete(session.get(UserModel, alice_id))
				session.flush()

	engine.dispose()


def _extract_erd_tables(erd_markdown: str) -> set[str]:
	import re

	tables: set[str] = set()
	in_mermaid_fence = False
	in_er_block = False
	in_entity_body = False
	rel_pattern = re.compile(r"^\s*([a-z][a-z0-9_]*)\s+[|o}\-.*{]+\s+([a-z][a-z0-9_]*)\s*:")
	entity_pattern = re.compile(r"^\s*([a-z][a-z0-9_]*)\s*\{\s*$")

	for line in erd_markdown.splitlines():
		stripped = line.strip()
		if stripped.startswith("```mermaid"):
			in_mermaid_fence = True
			in_er_block = False
			in_entity_body = False
			continue
		if stripped.startswith("```") and in_mermaid_fence:
			in_mermaid_fence = False
			in_er_block = False
			in_entity_body = False
			continue
		if not in_mermaid_fence:
			continue
		if stripped == "erDiagram":
			in_er_block = True
			in_entity_body = False
			continue
		if not in_er_block:
			continue
		if in_entity_body:
			if stripped == "}":
				in_entity_body = False
			continue
		entity_match = entity_pattern.match(line)
		if entity_match:
			tables.add(entity_match.group(1))
			in_entity_body = True
			continue
		rel_match = rel_pattern.match(line)
		if rel_match:
			tables.add(rel_match.group(1))
			tables.add(rel_match.group(2))
	return tables


def test_every_orm_table_is_documented_in_arch_erd():
	"""INV-015 / ISS-059: Every SQLAlchemy ORM table must stay 1:1 synchronized with docs/arch/04-data-model-erd.md."""
	from pathlib import Path
	import usfds_infra.database.case_models  # noqa: F401
	import usfds_infra.database.models  # noqa: F401

	repo_root = Path(__file__).resolve().parents[2]
	erd_path = repo_root / "docs" / "arch" / "04-data-model-erd.md"
	assert erd_path.is_file(), f"Missing architecture ERD document: {erd_path}"

	test_only_tables = {
		mapper.local_table.name
		for mapper in Base.registry.mappers
		if not mapper.class_.__module__.startswith("usfds_infra.database.")
	}
	orm_tables = set(Base.metadata.tables.keys()) - test_only_tables
	assert orm_tables, "No production ORM tables discovered from Base.metadata.tables"
	erd_tables = _extract_erd_tables(erd_path.read_text(encoding="utf-8"))

	missing_in_erd = sorted(orm_tables - erd_tables)
	stale_in_erd = sorted(erd_tables - orm_tables)
	assert not (missing_in_erd or stale_in_erd), (
		"ORM tables and docs/arch/04-data-model-erd.md are out of sync (INV-015):\n"
		f"  missing_in_erd={missing_in_erd}\n"
		f"  stale_in_erd={stale_in_erd}"
	)


def test_alembic_archive_columns_upgrade_downgrade_and_pg_sql(tmp_path):
	"""ISS-065 / INV-006: Archive lifecycle migration upgrades from f56bffce222f, has zero drift, downgrades cleanly, and renders PG SQL."""
	db_file = tmp_path / "archive_mig.db"
	engine = create_sqlite_engine(db_file)
	cfg = alembic_config(f"sqlite:///{db_file.as_posix()}")
	command.upgrade(cfg, "f56bffce222f")

	alice_id = str(uuid4())
	proj_id = str(uuid4())
	ds_id = str(uuid4())
	rule_id = str(uuid4())
	feat_id = str(uuid4())
	fset_id = str(uuid4())
	model_id = str(uuid4())
	ver_id = str(uuid4())

	with engine.begin() as conn:
		conn.execute(
			text(
				"INSERT INTO users (user_id, username, email, full_name, password_hash, status, created_at, updated_at) "
				"VALUES (:uid, 'alice', 'alice@usfds.local', 'Alice', 'hash', 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO projects (project_id, project_name, user_id, status, created_at, updated_at) "
				"VALUES (:pid, 'Proj Archive Mig', :uid, 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO datasets (dataset_id, project_id, user_id, dataset_name, contains_pii, created_at, updated_at) "
				"VALUES (:did, :pid, :uid, 'ds_mig', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"did": ds_id, "pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO rules (rule_id, project_id, user_id, rule_code, name, status, created_at, updated_at) "
				"VALUES (:rid, :pid, :uid, 'R-MIG', 'Rule Mig', 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"rid": rule_id, "pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO features (feature_id, project_id, user_id, feature_key, display_name, megafamily, compute_kind, output_type, is_stateful, requires_label, config_json, required_inputs, status, created_at, updated_at) "
				"VALUES (:fid, :pid, :uid, 'f_mig', 'F Mig', 'MONETARY', 'EXPRESSION', 'NUMERIC', 0, 0, '{}', '[]', 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"fid": feat_id, "pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO feature_sets (feature_set_id, project_id, user_id, set_key, name, domain_tag, default_config, created_at, updated_at) "
				"VALUES (:fsid, :pid, :uid, 'fs_mig', 'FS Mig', 'CUSTOM', '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"fsid": fset_id, "pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO models (model_id, project_id, user_id, model_name, execution_type, created_at, updated_at) "
				"VALUES (:mid, :pid, :uid, 'm_mig', 'BUILTIN', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"mid": model_id, "pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO model_versions (version_id, model_id, project_id, user_id, semver, artifact_uri, decision_threshold, status, registered_at) "
				"VALUES (:vid, :mid, :pid, :uid, 'v1', 'models/v1.joblib', 0.5, 'CANDIDATE', CURRENT_TIMESTAMP)"
			),
			{"vid": ver_id, "mid": model_id, "pid": proj_id, "uid": alice_id},
		)

	# Upgrade to head
	init_db(engine)
	assert len(head_revisions()) == 1
	assert _current_revision(engine) != "f56bffce222f"
	assert schema_drift(engine) == []

	# Existing rows get default status='ACTIVE' and NULL archived_at/archived_from_status
	with engine.connect() as conn:
		assert conn.execute(text("SELECT status, archived_at FROM datasets WHERE dataset_id = :id"), {"id": ds_id}).one() == ("ACTIVE", None)
		assert conn.execute(text("SELECT status, archived_at FROM feature_sets WHERE feature_set_id = :id"), {"id": fset_id}).one() == ("ACTIVE", None)
		assert conn.execute(text("SELECT status, archived_at FROM models WHERE model_id = :id"), {"id": model_id}).one() == ("ACTIVE", None)
		assert conn.execute(text("SELECT archived_at FROM projects WHERE project_id = :id"), {"id": proj_id}).scalar_one() is None
		assert conn.execute(text("SELECT archived_at, archived_from_status FROM rules WHERE rule_id = :id"), {"id": rule_id}).one() == (None, None)
		assert conn.execute(text("SELECT archived_at, archived_from_status FROM features WHERE feature_id = :id"), {"id": feat_id}).one() == (None, None)
		assert conn.execute(text("SELECT archived_at, archived_from_status FROM model_versions WHERE version_id = :id"), {"id": ver_id}).one() == (None, None)

	# Offline PostgreSQL SQL render check
	output = io.StringIO()
	with redirect_stdout(output):
		command.upgrade(alembic_config("postgresql+psycopg://usfds@localhost/usfds"), "head", sql=True)
	pg_sql = output.getvalue()
	assert "archived_at" in pg_sql
	assert "archived_from_status" in pg_sql

	# Downgrade back to f56bffce222f cleanly (verifies archive migration and any later revisions downgrade cleanly)
	command.downgrade(cfg, "f56bffce222f")
	assert _current_revision(engine) == "f56bffce222f"
	insp = inspect(engine)
	assert "archived_at" not in {c["name"] for c in insp.get_columns("projects")}
	assert "status" not in {c["name"] for c in insp.get_columns("datasets")}
	assert "archived_from_status" not in {c["name"] for c in insp.get_columns("rules")}
	assert "archived_from_status" not in {c["name"] for c in insp.get_columns("features")}
	assert "status" not in {c["name"] for c in insp.get_columns("feature_sets")}
	assert "status" not in {c["name"] for c in insp.get_columns("models")}
	assert "archived_from_status" not in {c["name"] for c in insp.get_columns("model_versions")}
	engine.dispose()


def test_label_feedback_migration_partial_index_and_rbac_project_scope(tmp_path):
	"""ISS-070 / ISS-071 / INV-006 / INV-003: Upgrade consolidates system_configs into system_settings,
	adds dataset columns & label_feedback_jobs (no attempt_count), enforces uq_active_feedback_job_per_dataset
	& uq_active_ingestion_run_per_schedule partial unique indexes, seeds label_feedback config & PROJECT dataset:update."""
	import pytest
	from sqlalchemy.exc import IntegrityError
	from usfds_core.domain.entities.enums import GrantScope, RoleScope
	from usfds_infra.database import SqlRoleRepository, SqlPermissionRepository
	from usfds_infra.database.models import LabelFeedbackJobModel
	from usfds_infra.database.seed_rbac import seed_rbac
	from usfds_infra.database.seed_system_metadata import seed_system_metadata

	db_file = tmp_path / "feedback_mig.db"
	engine = create_sqlite_engine(db_file)
	cfg = alembic_config(f"sqlite:///{db_file.as_posix()}")
	command.upgrade(cfg, "5d6e9064f70b")

	alice_id = str(uuid4())
	proj_id = str(uuid4())
	ds_id = str(uuid4())

	with engine.begin() as conn:
		conn.execute(
			text(
				"INSERT INTO users (user_id, username, email, full_name, password_hash, status, created_at, updated_at) "
				"VALUES (:uid, 'alice_fb', 'alice_fb@usfds.local', 'Alice', 'hash', 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO projects (project_id, project_name, user_id, status, created_at, updated_at) "
				"VALUES (:pid, 'Proj FB', :uid, 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"pid": proj_id, "uid": alice_id},
		)
		conn.execute(
			text(
				"INSERT INTO datasets (dataset_id, project_id, user_id, dataset_name, contains_pii, status, created_at, updated_at) "
				"VALUES (:did, :pid, :uid, 'legacy_train_ds', 0, 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"did": ds_id, "pid": proj_id, "uid": alice_id},
		)

	init_db(engine)
	assert len(head_revisions()) == 1
	assert _current_revision(engine) != "5d6e9064f70b"
	assert schema_drift(engine) == []

	with engine.connect() as conn:
		assert conn.execute(
			text("SELECT dataset_purpose, training_readiness FROM datasets WHERE dataset_id = :id"),
			{"id": ds_id},
		).one() == ("TRAINING", "READY")

	insp = inspect(engine)
	job_cols = {c["name"] for c in insp.get_columns("label_feedback_jobs")}
	assert "attempt_count" not in job_cols
	assert {"job_id", "dataset_id", "status", "source_watermark", "planned_artifact_id", "result_artifact_id"}.issubset(job_cols)

	output = io.StringIO()
	with redirect_stdout(output):
		command.upgrade(alembic_config("postgresql+psycopg://usfds@localhost/usfds"), "head", sql=True)
	pg_sql = output.getvalue()
	assert "CREATE TABLE system_configs" in pg_sql
	assert "DROP TABLE system_configs" in pg_sql
	assert "CREATE TABLE label_feedback_jobs" in pg_sql
	assert "uq_active_feedback_job_per_dataset" in pg_sql
	assert "uq_active_ingestion_run_per_schedule" in pg_sql
	assert "system_configs" not in insp.get_table_names()

	factory = create_session_factory(engine)
	with factory() as session:
		seed_system_metadata(session)
		seed_rbac(session, bootstrap_password_hash="h")
		session.flush()

		cfg_row = session.execute(
			text("SELECT setting_key FROM system_settings WHERE setting_key = 'label_feedback'")
		).scalar_one()
		assert cfg_row == "label_feedback"

		role_repo = SqlRoleRepository(session)
		perm_repo = SqlPermissionRepository(session)
		ds_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "data_scientist")
		assert ds_role is not None
		perm_by_id = {p.permission_id: p.code for p in perm_repo.list_all()}
		ds_grants = {perm_by_id[rp.permission_id]: rp.grant_scope for rp in role_repo.get_role_permissions(ds_role.role_id)}
		assert ds_grants.get("dataset:update") == GrantScope.PROJECT

		# Multiple terminal jobs on same dataset succeed; 2nd active PENDING/RUNNING job violates partial unique index
		for status_val in ("COMPLETED", "FAILED", "SKIPPED"):
			session.add(
				LabelFeedbackJobModel(
					job_id=str(uuid4()),
					project_id=proj_id,
					dataset_id=ds_id,
					trigger_source="AUTO_POLLER",
					status=status_val,
					source_watermark="wm-1",
				)
			)
		session.add(
			LabelFeedbackJobModel(
				job_id=str(uuid4()),
				project_id=proj_id,
				dataset_id=ds_id,
				trigger_source="AUTO_POLLER",
				status="RUNNING",
				source_watermark="wm-2",
			)
		)
		session.flush()

		with pytest.raises(IntegrityError):
			session.add(
				LabelFeedbackJobModel(
					job_id=str(uuid4()),
					project_id=proj_id,
					dataset_id=ds_id,
					trigger_source="MANUAL",
					status="PENDING",
					source_watermark="wm-2",
				)
			)
			session.flush()
		session.rollback()

	command.downgrade(cfg, "5d6e9064f70b")
	assert _current_revision(engine) == "5d6e9064f70b"
	insp_after = inspect(engine)
	assert "system_configs" not in insp_after.get_table_names()
	assert "label_feedback_jobs" not in insp_after.get_table_names()
	assert "dataset_purpose" not in {c["name"] for c in insp_after.get_columns("datasets")}
	engine.dispose()


def test_consolidation_migration_preserves_system_configs_and_enforces_active_run_index(tmp_path):
	"""P-01 + ISS-072: Upgrade from 7d903ab3c2fb -> head copies system_configs rows into system_settings,
	drops system_configs, and enforces uq_active_ingestion_run_per_schedule partial unique index."""
	from datetime import datetime, timezone
	import json
	import pytest
	from sqlalchemy.exc import IntegrityError
	from usfds_infra.database.models import (
		DataSourceConnectionModel,
		IngestionRunModel,
		IngestionScheduleModel,
	)

	db_file = tmp_path / "consolidate_mig.db"
	engine = create_sqlite_engine(db_file)
	cfg = alembic_config(f"sqlite:///{db_file.as_posix()}")
	command.upgrade(cfg, "7d903ab3c2fb")

	custom_policy = {"unflagged_policy": "manual_only", "min_labeled_rows": 55}
	uid, pid, cid, sid = str(uuid4()), str(uuid4()), str(uuid4()), str(uuid4())
	with engine.begin() as conn:
		conn.execute(
			text(
				"INSERT INTO users (user_id, username, email, full_name, password_hash, status, created_at, updated_at) "
				"VALUES (:uid, 'mig_u', 'mig_u@usfds.local', 'Mig', 'h', 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"uid": uid},
		)
		conn.execute(
			text(
				"INSERT INTO system_configs (config_id, config_key, category, config_value, description, updated_by, created_at, updated_at) "
				"VALUES (:id, 'label_feedback', 'LABEL_FEEDBACK', :val, 'desc', 'admin_mig', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"id": str(uuid4()), "val": json.dumps(custom_policy)},
		)
		conn.execute(
			text(
				"INSERT INTO system_settings (setting_key, category, value, description, updated_at) "
				"VALUES ('ingestion.policy', 'ingestion', :val, 'ing', CURRENT_TIMESTAMP)"
			),
			{"val": json.dumps({"max_pull_rows": 999})},
		)

	init_db(engine)
	assert not inspect(engine).has_table("system_configs")
	with engine.connect() as conn:
		row = conn.execute(
			text("SELECT category, value, updated_by FROM system_settings WHERE setting_key = 'label_feedback'")
		).one()
		assert row[0] == "LABEL_FEEDBACK" and row[2] == "admin_mig"
		loaded = json.loads(row[1]) if isinstance(row[1], str) else row[1]
		assert loaded["min_labeled_rows"] == 55
		ing_created_at = conn.execute(
			text("SELECT created_at FROM system_settings WHERE setting_key = 'ingestion.policy'")
		).scalar_one()
		assert ing_created_at is not None

	factory = create_session_factory(engine)
	with factory() as session:
		session.execute(
			text(
				"INSERT INTO projects (project_id, project_name, user_id, status, created_at, updated_at) "
				"VALUES (:pid, 'Mig Proj', :uid, 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
			),
			{"pid": pid, "uid": uid},
		)
		session.add(DataSourceConnectionModel(connection_id=cid, user_id=uid, name="src", connector_type="sql_database", non_secret_config={}))
		session.flush()
		session.add(
			IngestionScheduleModel(
				schedule_id=sid, project_id=pid, connection_id=cid, user_id=uid,
				name="s1", resource_spec={"table": "t"}, interval_minutes=15,
				next_run_at=datetime.now(timezone.utc), options={},
			)
		)
		session.flush()
		session.add(
			IngestionRunModel(
				run_id=str(uuid4()), project_id=pid, user_id=uid, source_type="SQL_DATABASE",
				connection_id=cid, schedule_id=sid, status="RUNNING", created_at=datetime.now(timezone.utc),
			)
		)
		session.flush()
		with pytest.raises(IntegrityError):
			session.add(
				IngestionRunModel(
					run_id=str(uuid4()), project_id=pid, user_id=uid, source_type="SQL_DATABASE",
					connection_id=cid, schedule_id=sid, status="PENDING", created_at=datetime.now(timezone.utc),
				)
			)
			session.flush()
		session.rollback()
	engine.dispose()


