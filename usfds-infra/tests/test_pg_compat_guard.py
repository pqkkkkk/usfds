"""The PostgreSQL compatibility guard (G2/G3) is active in every test and catches SQLite-only SQL."""
from uuid import uuid4

import pytest
from sqlalchemy import column, func, select, table, text

from usfds_infra.database.case_repositories import SqliteCaseRepository
from usfds_infra.database.compat import sqlite_only
from usfds_infra.testing.pg_compat import PostgresCompatibilityError, find_sqlite_only_sql


def test_guard_rejects_sqlite_only_function_in_orm_statement(db_engine):
	stmt = select(func.group_concat(column("name"))).select_from(table("projects"))
	with db_engine.connect() as connection:
		with pytest.raises(PostgresCompatibilityError, match="group_concat"):
			connection.execute(stmt)


def test_guard_rejects_sqlite_only_function_in_raw_sql(db_engine):
	with db_engine.connect() as connection:
		with pytest.raises(PostgresCompatibilityError, match="strftime"):
			connection.exec_driver_sql("SELECT strftime('%Y', 'now')")


def test_guard_allows_portable_sql_and_json_operators(db_engine):
	with db_engine.connect() as connection:
		assert connection.execute(select(func.coalesce(None, 1))).scalar_one() == 1
		assert connection.execute(text("SELECT 1")).scalar_one() == 1


def test_guard_skips_deliberate_dialect_branch_wrapped_in_sqlite_only(db_engine):
	with db_engine.connect() as connection, sqlite_only():
		assert connection.exec_driver_sql("SELECT ifnull(NULL, 7)").scalar_one() == 7


def test_denylist_finds_json_each():
	assert find_sqlite_only_sql("SELECT 1 FROM json_each(fraud_cases.triggered_rule_codes)")


def test_case_search_by_rule_code_is_postgresql_compatible(db_session):
	from sqlalchemy.dialects import postgresql

	repo = SqliteCaseRepository(db_session)
	repo.search(uuid4(), {"rule_code": "R1"}, "priority", 1, 20)
	pg_sql = str(repo._search_query(uuid4(), {"rule_code": "R1"}, "postgresql").compile(dialect=postgresql.dialect()))
	assert "json_array_elements_text" in pg_sql
	assert find_sqlite_only_sql(pg_sql) == []


def test_guard_rejects_select_distinct_over_json_column(db_engine):
	"""ISS-090 / INV-006: PostgreSQL 17 rejects SELECT DISTINCT over JSON columns (no equality operator)."""
	from usfds_infra.database.tables.model import TrainingRunModel

	stmt = select(TrainingRunModel).distinct()
	with db_engine.connect() as connection:
		with pytest.raises(PostgresCompatibilityError, match="DISTINCT.*JSON|JSON.*DISTINCT"):
			connection.execute(stmt)


def test_list_active_by_artifact_ids_avoids_distinct_on_json_columns(db_session):
	"""ISS-090: list_active_by_artifact_ids returns deduplicated active runs without DISTINCT over JSON columns."""
	from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
	from usfds_core.domain.entities.enums import ExecutionType, PipelineStage, TrainingRunStatus
	from usfds_core.domain.entities.model import Model, TrainingRun
	from usfds_core.domain.entities.system import Project
	from usfds_infra.database import (
		SqliteDatasetArtifactRepository,
		SqliteDatasetRepository,
		SqliteModelRepository,
		SqliteProjectRepository,
		SqliteTrainingRunRepository,
	)
	from usfds_infra.database.repos.auth import SqlUserRepository
	from usfds_core.domain.entities.system import User

	user = SqlUserRepository(db_session).save(
		User(username=f"u_{uuid4().hex[:8]}", full_name="Test", password_hash="x")
	)
	project = SqliteProjectRepository(db_session).save(
		Project(user_id=user.user_id, project_name="P_ISS090")
	)
	ds = SqliteDatasetRepository(db_session).save(
		Dataset(project_id=project.project_id, user_id=user.user_id, dataset_name="ds_090")
	)
	art1 = SqliteDatasetArtifactRepository(db_session).save(
		DatasetArtifact(dataset_id=ds.dataset_id, pipeline_stage=PipelineStage.RAW, storage_path="raw1.parquet")
	)
	art2 = SqliteDatasetArtifactRepository(db_session).save(
		DatasetArtifact(dataset_id=ds.dataset_id, pipeline_stage=PipelineStage.MAPPED, storage_path="map2.parquet")
	)
	model = SqliteModelRepository(db_session).save(
		Model(project_id=project.project_id, user_id=user.user_id, model_name="m090", execution_type=ExecutionType.BUILTIN)
	)
	run_repo = SqliteTrainingRunRepository(db_session)
	active_run = run_repo.save(
		TrainingRun(
			project_id=project.project_id,
			user_id=user.user_id,
			model_id=model.model_id,
			run_name="active_090",
			status=TrainingRunStatus.RUNNING,
		)
	)
	done_run = run_repo.save(
		TrainingRun(
			project_id=project.project_id,
			user_id=user.user_id,
			model_id=model.model_id,
			run_name="done_090",
			status=TrainingRunStatus.COMPLETED,
		)
	)
	run_repo.link_dataset(active_run.run_id, art1.artifact_id)
	run_repo.link_dataset(active_run.run_id, art2.artifact_id)
	run_repo.link_dataset(done_run.run_id, art1.artifact_id)
	db_session.flush()

	found = run_repo.list_active_by_artifact_ids([art1.artifact_id, art2.artifact_id])
	assert [r.run_id for r in found] == [active_run.run_id]

