"""Acceptance tests verifying 3-phase OLTP hygiene for source_ingestion PULL and PUSH_API (ISS-076 / INV-008)."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from uuid import uuid4

from usfds_core.domain.entities.enums import DataSourceType, IngestionRunStatus, RoleScope, UserStatus
from usfds_core.domain.entities.ingestion import DataSourceConnection, IngestionRun
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database import (
	SqlDataSourceConnectionRepository,
	SqlIngestionRunRepository,
	SqlProjectMemberRepository,
	SqlRoleRepository,
	SqlUserRepository,
	SqliteProjectRepository,
)
from usfds_infra.database.seed_rbac import seed_rbac
from usfds_infra.ingestion.factory import build_data_source_registry
from usfds_infra.ingestion.network_guard import parse_blocked_cidrs
from usfds_infra.ingestion.runner import execute_ingestion_run
from usfds_infra.security.secret_cipher import build_secret_cipher


def _seed_source_db(db_path: Path, rows: int = 8) -> str:
	conn = sqlite3.connect(db_path)
	conn.execute("CREATE TABLE transactions (tx_id TEXT, acct TEXT, ts TEXT, amt REAL, fraud_flag INTEGER)")
	base = datetime(2026, 12, 1, tzinfo=timezone.utc)
	conn.executemany(
		"INSERT INTO transactions VALUES (?,?,?,?,?)",
		[
			(
				f"TX_{i:04d}",
				f"U_{i % 3}",
				(base + timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
				float(500 if i % 2 == 0 else 25),
				1 if i % 2 == 0 else 0,
			)
			for i in range(rows)
		],
	)
	conn.commit()
	conn.close()
	return str(db_path)


def test_source_ingestion_pull_and_push_hold_no_db_session_during_duckdb_import(
	session_factory,
	local_storage,
	tmp_path,
	monkeypatch,
):
	"""ISS-076 / INV-008: Both PULL and PUSH_API hold 0 active OLTP sessions during PullExecutor and DataIngestionExecutor."""
	from usfds_core.services.data_management.executor import DataIngestionExecutor
	from usfds_core.services.data_management.source_ingestion_service import PullExecutor

	user_id = uuid4()
	project_id = uuid4()
	source_db_path = _seed_source_db(tmp_path / "bank_source.db", rows=10)
	cipher = build_secret_cipher(encryption_key=None, fallback_secret="test-jwt-secret", require_explicit_key=False)
	registry = build_data_source_registry(
		allow_sqlite=True,
		allow_private_networks=True,
		blocked_cidrs=parse_blocked_cidrs(""),
		forbidden_database_urls=(),
	)

	with session_factory() as session:
		SqlUserRepository(session).save(
			User(
				user_id=user_id,
				username=f"ingest_owner_{user_id.hex[:6]}",
				email=f"{user_id.hex[:6]}@usfds.local",
				full_name="Ingest Owner",
				password_hash="hashed",
				status=UserStatus.ACTIVE,
			)
		)
		SqliteProjectRepository(session).save(
			Project(project_id=project_id, user_id=user_id, project_name="Ingest Hygiene Proj")
		)
		session.flush()
		seed_rbac(session, bootstrap_password_hash="hashed")
		role_repo = SqlRoleRepository(session)
		sys_member = role_repo.get_by_scope_and_name(RoleScope.SYSTEM, "system_member")
		assert sys_member is not None
		role_repo.set_system_user_roles(user_id, [sys_member.role_id])
		admin_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "project_admin")
		ds_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "data_scientist")
		assert admin_role is not None and ds_role is not None
		member_repo = SqlProjectMemberRepository(session)
		if not any(m.user_id == user_id for m in member_repo.list_members(project_id)):
			member_repo.add_member(project_id, user_id, admin_role.role_id)
		member_repo.add_member(project_id, user_id, ds_role.role_id)
		session.flush()
		conn = SqlDataSourceConnectionRepository(session).save(
			DataSourceConnection(
				name="sqlite-bank",
				connector_type=DataSourceType.SQL_DATABASE,
				user_id=user_id,
				non_secret_config={
					"dialect": "sqlite",
					"database": source_db_path,
					"allowed_tables": ["transactions"],
				},
			)
		)
		pull_run = SqlIngestionRunRepository(session).save(
			IngestionRun(
				project_id=project_id,
				user_id=user_id,
				source_type=DataSourceType.SQL_DATABASE,
				connection_id=conn.connection_id,
				options={"resource_spec": {"table": "transactions"}, "dataset_name": "pull_ds"},
				status=IngestionRunStatus.PENDING,
			)
		)
		push_staged = f"uploads/push_ingest/{project_id}/push_batch.csv"
		local_storage.save_bytes(
			push_staged,
			b"tx_id,acct,ts,amt,fraud_flag\n"
			b"P_1,U_0,2026-12-01T00:00:00Z,500.0,1\n"
			b"P_2,U_1,2026-12-01T00:01:00Z,25.0,0\n",
		)
		push_run = SqlIngestionRunRepository(session).save(
			IngestionRun(
				project_id=project_id,
				user_id=user_id,
				source_type=DataSourceType.PUSH_API,
				staged_path=push_staged,
				bytes_ingested=95,
				options={"dataset_name": "push_ds"},
				status=IngestionRunStatus.PENDING,
			)
		)
		session.commit()

	active_sessions = 0
	observed_pull_sessions: list[int] = []
	observed_duckdb_sessions: list[int] = []

	@contextmanager
	def _tracked_session_factory():
		nonlocal active_sessions
		active_sessions += 1
		try:
			with session_factory() as s:
				yield s
		finally:
			active_sessions -= 1

	orig_pull_execute = PullExecutor.execute
	orig_duckdb_execute = DataIngestionExecutor.execute

	def _spy_pull_execute(self, plan):
		observed_pull_sessions.append(active_sessions)
		return orig_pull_execute(self, plan)

	def _spy_duckdb_execute(self, payload):
		observed_duckdb_sessions.append(active_sessions)
		return orig_duckdb_execute(self, payload)

	monkeypatch.setattr(PullExecutor, "execute", _spy_pull_execute)
	monkeypatch.setattr(DataIngestionExecutor, "execute", _spy_duckdb_execute)

	# 1. PULL flow
	pull_summary = execute_ingestion_run(_tracked_session_factory, local_storage, cipher, registry, pull_run.run_id)
	assert pull_summary["status"] == IngestionRunStatus.COMPLETED.value, pull_summary
	assert observed_pull_sessions == [0], f"Expected 0 OLTP sessions in PullExecutor, got {observed_pull_sessions}"
	assert observed_duckdb_sessions == [0], f"Expected 0 OLTP sessions in PULL DataIngestionExecutor, got {observed_duckdb_sessions}"
	assert not local_storage.exists(f"uploads/source_ingest/{project_id}/{pull_run.run_id}/data.parquet")

	# 2. PUSH_API flow
	push_summary = execute_ingestion_run(_tracked_session_factory, local_storage, cipher, registry, push_run.run_id)
	assert push_summary["status"] == IngestionRunStatus.COMPLETED.value, push_summary
	assert observed_duckdb_sessions == [0, 0], f"Expected 0 OLTP sessions in PUSH DataIngestionExecutor, got {observed_duckdb_sessions}"
	assert not local_storage.exists(push_staged)
