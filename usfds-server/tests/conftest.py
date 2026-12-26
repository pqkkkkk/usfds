"""Server test fixtures. Every test gets isolated settings (temp SQLite + temp local storage, sync dispatch).

Fixtures:
	server_settings          autouse; per-test settings, restored automatically (never assign `settings.x = ...` in tests)
	client                   TestClient on the real app, sync dispatch (default mode for API tests)
	client_queue_mode        TestClient with USFDS_DISPATCH_BACKEND=queue; jobs run through InlineJobQueue
	                         (router -> JSON payload -> worker handler). Inspect `client.job_queue.jobs`.
	server_session_factory   session factory of the running app, for seeding / asserting DB state
Shared fixtures (db_engine, session_factory, local_storage, s3_storage, worker_context, inline_job_queue)
come from the plugins below.
"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

pytest_plugins = ["usfds_infra.testing.pytest_plugin", "usfds_worker.testing"]


@pytest.fixture(autouse=True)
def server_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
	from usfds_server.config import settings

	overrides = {
		"db_path": str(tmp_path / "server.db"),
		"storage_dir": str(tmp_path / "storage"),
		"db_url": None,
		"storage_backend": "local",
		"dispatch_backend": "sync",
		"auth_mode": "local_auto",
		"graph_engine": "ladybug",
		"age_db_url": None,
		"olap_engine": "duckdb",
		"clickhouse_host": "",
		"clickhouse_password": "",
		"olap_sync_auto": True,
		"credentials_encryption_key": None,
		"ingestion_scheduler_enabled": False,  # tests drive IngestionSchedulerPoller.poll_once() explicitly
		"ingestion_allow_sqlite": True,
		"ingestion_allow_private_networks": True,
		"feedback_poller_enabled": False,
		"maintenance_poller_enabled": False,
		"remote_poller_enabled": False,
	}
	for name, value in overrides.items():
		monkeypatch.setattr(settings, name, value)
	yield settings


@pytest.fixture
def client(server_settings):
	from usfds_server.api import app

	with TestClient(app) as test_client:
		yield test_client


@pytest.fixture
def client_queue_mode(server_settings, monkeypatch: pytest.MonkeyPatch):
	from usfds_server import dependencies
	from usfds_server.api import app
	from usfds_worker.handlers import WorkerContext
	from usfds_worker.testing import InlineJobQueue

	monkeypatch.setattr(server_settings, "dispatch_backend", "queue")
	with TestClient(app) as test_client:
		queue_holder: dict[str, InlineJobQueue] = {}

		queue = InlineJobQueue(
			lambda: WorkerContext(
				session_factory=dependencies._session_factory,
				storage=dependencies.get_storage(),
				analytic_engine=None,
				job_queue=queue_holder.get("queue"),
				graph_engine=server_settings.graph_engine,
				age_db_url=server_settings.age_db_url,
				db_url=server_settings.db_url,
				age_graph_name=server_settings.age_graph_name,
				graph_sync_batch_size=server_settings.graph_sync_batch_size,
				graph_sync_auto=server_settings.graph_sync_auto,
				olap_engine=server_settings.olap_engine,
				clickhouse_host=server_settings.clickhouse_host,
				clickhouse_port=server_settings.clickhouse_port,
				clickhouse_user=server_settings.clickhouse_user,
				clickhouse_password=server_settings.clickhouse_password,
				clickhouse_database=server_settings.clickhouse_database,
				clickhouse_secure=server_settings.clickhouse_secure,
				olap_sync_batch_size=server_settings.olap_sync_batch_size,
				olap_sync_auto=server_settings.olap_sync_auto,
				credentials_encryption_key=server_settings.credentials_encryption_key,
				jwt_secret=server_settings.jwt_secret,
				auth_mode=server_settings.auth_mode,
				ingestion_allow_private_networks=server_settings.ingestion_allow_private_networks,
				ingestion_blocked_cidrs=server_settings.ingestion_blocked_cidrs,
				ingestion_allow_sqlite=server_settings.ingestion_allow_sqlite,
				storage_engine_allow_loopback=server_settings.storage_engine_allow_loopback,
			)
		)
		queue_holder["queue"] = queue
		dependencies._job_queue = queue
		test_client.job_queue = queue
		yield test_client


@pytest.fixture
def server_session_factory(client):
	from usfds_server import dependencies

	return dependencies._session_factory
