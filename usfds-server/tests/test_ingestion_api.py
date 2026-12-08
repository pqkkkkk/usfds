"""Acceptance tests for pluggable data source ingestion REST API, Push API and Auto-Pull poller (ISS-070)."""
import io
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

SETTINGS_URL = "/api/v1/system-metadata/ingestion-settings"
SOURCES_URL = "/api/v1/system-metadata/data-sources"
DS = "/api/v1/datasets"


def _csv_bytes(rows: int = 20, start: int = 0) -> bytes:
	lines = ["TransactionID,TxAmount,IsFraud"]
	lines += [f"TX_{start + i:05d},{10.0 + i},{1 if i % 10 == 9 else 0}" for i in range(rows)]
	return ("\n".join(lines) + "\n").encode()


def _make_source_db(path: Path, rows: int = 12) -> Path:
	conn = sqlite3.connect(path)
	conn.execute("CREATE TABLE transactions (TransactionID TEXT, TxAmount REAL, IsFraud INTEGER, updated_at TIMESTAMP)")
	base = datetime(2026, 1, 1, tzinfo=timezone.utc)
	conn.executemany(
		"INSERT INTO transactions VALUES (?,?,?,?)",
		[(f"SRC_{i:04d}", 5.0 + i, 1 if i % 10 == 9 else 0, (base + timedelta(minutes=i)).strftime("%Y-%m-%d %H:%M:%S")) for i in range(rows)],
	)
	conn.commit()
	conn.close()
	return path


def _new_project(client) -> tuple[str, str]:
	res = client.post("/api/v1/projects", json={"project_name": f"Ingest Proj {uuid4().hex[:6]}"})
	assert res.status_code == 201, res.text
	data = res.json()["data"]
	return data["project_id"], data["user_id"]


def _create_sqlite_source(client, db_file: Path, **extra) -> dict:
	res = client.post(
		SOURCES_URL,
		json={
			"name": "banking-core-replica",
			"connector_type": "sql_database",
			"non_secret_config": {"dialect": "sqlite", "database": str(db_file), "allowed_tables": ["transactions"]},
			"secret": {"password": "s3cr3t-pw"},
			**extra,
		},
	)
	assert res.status_code == 201, res.text
	return res.json()["data"]


def _create_api_key(client, project_id: str, scopes=("ingest:push",), headers=None) -> str:
	res = client.post(
		f"{DS}/ingestion-api-keys",
		json={"project_id": project_id, "name": "core-banking", "scopes": list(scopes)},
		headers=headers,
	)
	assert res.status_code == 201, res.text
	key = res.json()["data"]["api_key"]
	assert key.startswith("usfds_ing_")
	return key


def _create_user_and_login(test_client, admin_headers, username: str, password: str, system_roles=None):
	res = test_client.post(
		"/api/v1/users",
		json={
			"username": username,
			"password": password,
			"full_name": f"User {username}",
			"email": f"{username}@usfds.local",
			"system_roles": system_roles or ["system_member"],
		},
		headers=admin_headers,
	)
	assert res.status_code == 201, res.text
	login = test_client.post("/api/v1/auth/login", json={"username": username, "password": password})
	assert login.status_code == 200, login.text
	return res.json()["data"]["user_id"], {"Authorization": f"Bearer {login.json()['data']['access_token']}"}


def _make_poller():
	from usfds_server import dependencies
	from usfds_server.providers.ingestion import get_ingestion_runtime, ingestion_job_queue
	from usfds_server.services.ingestion_scheduler import IngestionSchedulerPoller

	return IngestionSchedulerPoller(
		session_factory_getter=lambda: dependencies._session_factory,
		storage_getter=dependencies.get_storage,
		runtime_getter=get_ingestion_runtime,
		job_queue_getter=ingestion_job_queue,
		interval_seconds=1,
	)


def test_admin_system_metadata_ingestion_rbac_and_secret_redaction(server_settings, monkeypatch, tmp_path):
	"""ISS-070: only system_admin manages ingestion policy / data sources; secrets are write-only; empty secret on PATCH keeps the stored one."""
	from fastapi.testclient import TestClient
	from usfds_server.api import app

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")
	monkeypatch.setattr(server_settings, "credentials_encryption_key", "unit-test-key-material-0123456789")
	db_file = _make_source_db(tmp_path / "bank.db")

	with TestClient(app) as c:
		login = c.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass123!"})
		admin = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
		_, ds_headers = _create_user_and_login(c, admin, "ds_ingest", "DsPass123!")

		# RBAC: a normal user can neither read nor change the policy / sources
		assert c.get(SETTINGS_URL, headers=ds_headers).status_code == 403
		assert c.patch(SETTINGS_URL, json={"scheduler_enabled": True}, headers=ds_headers).status_code == 403
		assert c.get(SOURCES_URL, headers=ds_headers).status_code == 403
		assert c.post(SOURCES_URL, json={"name": "x", "connector_type": "sql_database"}, headers=ds_headers).status_code == 403

		# Policy: defaults, partial update, validation
		policy = c.get(SETTINGS_URL, headers=admin).json()["data"]
		assert policy["scheduler_enabled"] is False and policy["min_interval_minutes"] == 15 and policy["default_interval_minutes"] == 60
		patched = c.patch(SETTINGS_URL, json={"scheduler_enabled": True, "min_interval_minutes": 5}, headers=admin)
		assert patched.status_code == 200, patched.text
		assert patched.json()["data"]["min_interval_minutes"] == 5 and patched.json()["data"]["scheduler_enabled"] is True
		assert c.patch(SETTINGS_URL, json={"min_interval_minutes": 0}, headers=admin).status_code == 400
		assert c.patch(SETTINGS_URL, json={"unknown_field": 1}, headers=admin).status_code == 422

		# Data source CRUD: secret never returned, only has_secret
		res = c.post(
			SOURCES_URL,
			json={
				"name": "banking-core-replica",
				"connector_type": "sql_database",
				"non_secret_config": {"dialect": "sqlite", "database": str(db_file), "allowed_tables": ["transactions"]},
				"secret": {"password": "s3cr3t-pw"},
			},
			headers=admin,
		)
		assert res.status_code == 201, res.text
		conn = res.json()["data"]
		assert conn["has_secret"] is True and "s3cr3t-pw" not in res.text
		cid = conn["connection_id"]
		listing = c.get(SOURCES_URL, headers=admin)
		assert "s3cr3t-pw" not in listing.text and listing.json()["data"][0]["has_secret"] is True

		patch_res = c.patch(f"{SOURCES_URL}/{cid}", json={"name": "renamed", "secret": {}}, headers=admin)
		assert patch_res.status_code == 200 and patch_res.json()["data"]["name"] == "renamed"
		assert patch_res.json()["data"]["has_secret"] is True  # empty secret keeps the stored one

		test_res = c.post(f"{SOURCES_URL}/{cid}/test", headers=admin)
		assert test_res.status_code == 200 and test_res.json()["data"]["ok"] is True, test_res.text

		# The ORM row holds ciphertext, not the plaintext secret
		from usfds_server import dependencies
		from sqlalchemy import text

		with dependencies._session_factory() as session:
			stored = session.execute(text("SELECT encrypted_secret FROM data_source_connections")).scalar_one()
		assert stored and "s3cr3t-pw" not in str(stored)

		# Delete is blocked (409) while an enabled schedule uses the connection, allowed afterwards
		project = c.post("/api/v1/projects", json={"project_name": "P"}, headers=admin).json()["data"]
		sched = c.post(
			f"{DS}/ingestion-schedules",
			json={
				"project_id": project["project_id"],
				"connection_id": cid,
				"name": "hourly",
				"resource_spec": {"table": "transactions"},
				"watermark_type": "TIMESTAMP",
				"watermark_column": "updated_at",
				"interval_minutes": 5,
			},
			headers=admin,
		)
		assert sched.status_code == 201, sched.text
		assert c.delete(f"{SOURCES_URL}/{cid}", headers=admin).status_code == 409
		assert c.delete(f"{DS}/ingestion-schedules/{sched.json()['data']['schedule_id']}", params={"project_id": project["project_id"]}, headers=admin).status_code == 200
		assert c.delete(f"{SOURCES_URL}/{cid}", headers=admin).status_code == 200


def test_required_mode_without_encryption_key_refuses_to_store_secrets(server_settings, monkeypatch, tmp_path):
	"""ISS-070 hardening: AUTH_MODE=required + no USFDS_CREDENTIALS_ENCRYPTION_KEY -> saving secrets is refused."""
	from fastapi.testclient import TestClient
	from usfds_server.api import app

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")
	monkeypatch.setattr(server_settings, "credentials_encryption_key", None)
	db_file = _make_source_db(tmp_path / "bank.db")
	with TestClient(app) as c:
		login = c.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass123!"})
		admin = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
		body = {
			"name": "no-key",
			"connector_type": "sql_database",
			"non_secret_config": {"dialect": "sqlite", "database": str(db_file), "allowed_tables": ["transactions"]},
			"secret": {"password": "pw"},
		}
		res = c.post(SOURCES_URL, json=body, headers=admin)
		assert res.status_code in (400, 409, 422), res.text
		assert res.status_code != 201
		body.pop("secret")
		assert c.post(SOURCES_URL, json=body, headers=admin).status_code == 201  # no secret -> nothing to protect


def test_push_api_multipart_stream_size_cap_and_idempotency(client, server_settings):
	"""ISS-070: Push API accepts multipart and raw bodies, replays Idempotency-Key, caps size (413, nothing persisted), validates scope."""
	project_id, _ = _new_project(client)
	other_project_id, _ = _new_project(client)
	key = _create_api_key(client, project_id)
	headers = {"X-API-Key": key}

	# 401 without credentials / invalid key
	assert client.post(f"{DS}/ingest/push", files={"file": ("a.csv", _csv_bytes(), "text/csv")}, data={"project_id": project_id}, headers={"X-API-Key": "usfds_ing_nope"}).status_code in (401, 403)

	# multipart
	res = client.post(
		f"{DS}/ingest/push",
		files={"file": ("tx.csv", _csv_bytes(30), "text/csv")},
		data={"project_id": project_id, "dataset_name": "pushed_multipart"},
		headers={**headers, "Idempotency-Key": "batch-2026-01-01"},
	)
	assert res.status_code == 202, res.text
	run = res.json()["data"]
	assert run["status"] == "COMPLETED" and run["rows_ingested"] == 30 and run["source_type"] == "push_api"
	assert run["dataset_id"] and run["artifact_id"]

	# idempotent replay -> 200 and the same run, no second Dataset
	replay = client.post(
		f"{DS}/ingest/push",
		files={"file": ("tx.csv", _csv_bytes(30), "text/csv")},
		data={"project_id": project_id, "dataset_name": "pushed_multipart"},
		headers={**headers, "Idempotency-Key": "batch-2026-01-01"},
	)
	assert replay.status_code == 200, replay.text
	assert replay.json()["data"]["run_id"] == run["run_id"]
	datasets = client.get(DS, params={"project_id": project_id}).json()["data"]
	items = datasets["items"] if isinstance(datasets, dict) else datasets
	assert len([d for d in items if d["dataset_name"].startswith("pushed_multipart")]) == 1

	# raw body (NDJSON stored as .json)
	ndjson = b"\n".join(
		b'{"TransactionID": "R_%d", "TxAmount": %d.5, "IsFraud": %d}' % (i, i, 1 if i == 9 else 0) for i in range(15)
	)
	raw = client.post(
		f"{DS}/ingest/push",
		content=ndjson,
		headers={**headers, "Content-Type": "application/x-ndjson", "X-Filename": "batch.ndjson", "X-Project-Id": project_id, "X-Dataset-Name": "pushed_raw"},
	)
	assert raw.status_code == 202, raw.text
	assert raw.json()["data"]["rows_ingested"] == 15

	# key is bound to its project (INV-002): another project -> forbidden
	cross = client.post(f"{DS}/ingest/push", files={"file": ("tx.csv", _csv_bytes(), "text/csv")}, data={"project_id": other_project_id}, headers=headers)
	assert cross.status_code in (401, 403), cross.text

	# size cap from the ingestion policy (1 MB minimum) -> 413 on both transports, no run row created
	assert client.patch(SETTINGS_URL, json={"max_file_size_mb": 1}).status_code == 200
	big = _csv_bytes(rows=120_000)
	assert len(big) > 1024 * 1024
	runs_before = len(client.get(f"{DS}/ingestion-runs", params={"project_id": project_id}).json()["data"])
	too_big_multipart = client.post(f"{DS}/ingest/push", files={"file": ("big.csv", big, "text/csv")}, data={"project_id": project_id}, headers=headers)
	assert too_big_multipart.status_code == 413, too_big_multipart.text
	too_big_raw = client.post(f"{DS}/ingest/push", content=big, headers={**headers, "Content-Type": "text/csv", "X-Filename": "big.csv", "X-Project-Id": project_id})
	assert too_big_raw.status_code == 413, too_big_raw.text
	runs_after = len(client.get(f"{DS}/ingestion-runs", params={"project_id": project_id}).json()["data"])
	assert runs_after == runs_before
	staged_root = Path(server_settings.storage_dir) / "uploads" / "push_ingest"
	leftovers = [p for p in staged_root.rglob("big*")] if staged_root.exists() else []
	assert leftovers == []

	# revoked key is rejected
	keys = client.get(f"{DS}/ingestion-api-keys", params={"project_id": project_id}).json()["data"]
	assert client.delete(f"{DS}/ingestion-api-keys/{keys[0]['key_id']}", params={"project_id": project_id}).status_code == 200
	revoked = client.post(f"{DS}/ingest/push", files={"file": ("tx.csv", _csv_bytes(), "text/csv")}, data={"project_id": project_id}, headers=headers)
	assert revoked.status_code in (401, 403)


def test_push_api_key_is_blocked_when_creator_is_disabled(server_settings, monkeypatch):
	"""ISS-070: a key runs under its creator's identity; a disabled creator invalidates it immediately (INV-001/INV-003)."""
	from fastapi.testclient import TestClient
	from usfds_server.api import app

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")
	with TestClient(app) as c:
		login = c.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass123!"})
		admin = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
		user_id, user_headers = _create_user_and_login(c, admin, "bank_integrator", "BankPass123!", system_roles=["system_admin"])
		project = c.post("/api/v1/projects", json={"project_name": "Bank Push"}, headers=user_headers).json()["data"]
		pid = project["project_id"]
		created = c.post(f"{DS}/ingestion-api-keys", json={"project_id": pid, "name": "k"}, headers=user_headers)
		assert created.status_code == 201, created.text
		key = created.json()["data"]["api_key"]

		ok = c.post(f"{DS}/ingest/push", files={"file": ("tx.csv", _csv_bytes(), "text/csv")}, data={"project_id": pid}, headers={"X-API-Key": key})
		assert ok.status_code == 202, ok.text

		disable = c.patch(f"/api/v1/users/{user_id}/status", json={"status": "DISABLED"}, headers=admin)
		assert disable.status_code == 200, disable.text
		blocked = c.post(f"{DS}/ingest/push", files={"file": ("tx.csv", _csv_bytes(), "text/csv")}, data={"project_id": pid}, headers={"X-API-Key": key})
		assert blocked.status_code in (401, 403), blocked.text


def test_push_api_with_auto_detect_triggers_detection_job(client):
	"""ISS-070: auto_detect=true starts a rule-only detection job after the dataset is committed and records detection_job_id."""
	project_id, _ = _new_project(client)
	seed_key = _create_api_key(client, project_id)  # active Rules require a RAW schema (BR-PM-04): seed it with a first push
	seeded = client.post(f"{DS}/ingest/push", files={"file": ("seed.csv", _csv_bytes(10), "text/csv")}, data={"project_id": project_id}, headers={"X-API-Key": seed_key})
	assert seeded.status_code == 202, seeded.text
	rule = client.post(
		"/api/v1/rules",
		json={
			"project_id": project_id,
			"rule_code": "R_BIG",
			"name": "Big amount",
			"condition": {">": [{"var": "mapped.amount"}, 1000]},
			"action": "REVIEW",
			"status": "ACTIVE",
			"change_summary": "init",
		},
	)
	assert rule.status_code == 201, rule.text
	key = _create_api_key(client, project_id, scopes=("ingest:push", "detection:trigger"))

	res = client.post(
		f"{DS}/ingest/push",
		files={"file": ("tx.csv", _csv_bytes(25), "text/csv")},
		data={"project_id": project_id, "dataset_name": "auto_detect_push", "auto_detect": "true", "use_rules": "true"},
		headers={"X-API-Key": key},
	)
	assert res.status_code == 202, res.text
	run = res.json()["data"]
	assert run["status"] == "COMPLETED", run
	assert run["result_meta"].get("detection_job_id"), run["result_meta"]
	job = client.get(f"/api/v1/detection/jobs/{run['result_meta']['detection_job_id']}", params={"project_id": project_id})
	assert job.status_code == 200, job.text

	# A key without the detection:trigger scope cannot request auto_detect
	plain_key = _create_api_key(client, project_id)
	denied = client.post(
		f"{DS}/ingest/push",
		files={"file": ("tx.csv", _csv_bytes(5), "text/csv")},
		data={"project_id": project_id, "auto_detect": "true"},
		headers={"X-API-Key": plain_key},
	)
	assert denied.status_code in (401, 403), denied.text


def test_pull_and_scheduler_poller_end_to_end_queue_mode(client_queue_mode, server_settings, tmp_path):
	"""ISS-070: ad-hoc pull + Auto-Pull poller in queue mode: policy gate, atomic claim, watermark advance, no-new-data, per-run Dataset."""
	from usfds_core.domain.entities.enums import IngestionRunStatus
	from usfds_infra.database import SqlIngestionScheduleRepository
	from usfds_infra.job_queue import JOB_SOURCE_INGESTION, QUEUE_DATA_PIPELINE
	from usfds_server import dependencies

	c = client_queue_mode
	project_id, _ = _new_project(c)
	db_file = _make_source_db(tmp_path / "bank.db", rows=12)
	conn = _create_sqlite_source(c, db_file)
	cid = conn["connection_id"]

	# discovery
	listing = c.get(f"{DS}/sources", params={"project_id": project_id})
	assert listing.status_code == 200 and [s["connection_id"] for s in listing.json()["data"]] == [cid]
	assert "s3cr3t-pw" not in listing.text
	resources = c.get(f"{DS}/sources/{cid}/resources", params={"project_id": project_id}).json()["data"]
	assert [r["name"] for r in resources] == ["transactions"]
	preview = c.post(f"{DS}/sources/{cid}/preview", params={"project_id": project_id}, json={"resource_spec": {"table": "transactions"}, "limit": 3})
	assert preview.status_code == 200 and len(preview.json()["data"]["rows"]) == 3

	# an un-allow-listed table is rejected (no SQL injection surface)
	bad = c.post(f"{DS}/sources/{cid}/preview", params={"project_id": project_id}, json={"resource_spec": {"table": "sqlite_master"}, "limit": 3})
	assert bad.status_code == 400, bad.text

	# ad-hoc pull via queue -> worker handler runs inline (InlineJobQueue)
	pull = c.post(f"{DS}/ingest/pull", json={"project_id": project_id, "connection_id": cid, "resource_spec": {"table": "transactions"}, "dataset_name": "adhoc_pull"})
	assert pull.status_code == 202, pull.text
	run = c.get(f"{DS}/ingestion-runs/{pull.json()['data']['run_id']}", params={"project_id": project_id}).json()["data"]
	assert run["status"] == "COMPLETED" and run["rows_ingested"] == 12 and run["dataset_id"]
	assert (QUEUE_DATA_PIPELINE, JOB_SOURCE_INGESTION, "completed") in [(j["queue"], j["name"], j["state"]) for j in c.job_queue.jobs]

	# schedule: interval validated against the policy floor (default 15)
	sched_body = {
		"project_id": project_id,
		"connection_id": cid,
		"name": "every-15m",
		"resource_spec": {"table": "transactions"},
		"watermark_type": "TIMESTAMP",
		"watermark_column": "updated_at",
		"dataset_name": "autopull",
	}
	assert c.post(f"{DS}/ingestion-schedules", json={**sched_body, "interval_minutes": 5}).status_code == 400
	created = c.post(f"{DS}/ingestion-schedules", json={**sched_body, "interval_minutes": 15})
	assert created.status_code == 201, created.text
	schedule_id = created.json()["data"]["schedule_id"]
	assert created.json()["data"]["interval_minutes"] == 15

	def make_due():
		with dependencies._session_factory() as session:
			repo = SqlIngestionScheduleRepository(session)
			sch = repo.get_by_id(UUID(schedule_id))
			sch.next_run_at = datetime.now(timezone.utc) - timedelta(minutes=1)
			repo.save(sch)
			session.commit()

	poller = _make_poller()
	make_due()
	assert poller.poll_once() == 0  # policy scheduler_enabled=False -> idle even when due

	assert c.patch(SETTINGS_URL, json={"scheduler_enabled": True}).status_code == 200
	assert poller.poll_once() == 1
	runs = c.get(f"{DS}/ingestion-runs", params={"project_id": project_id, "schedule_id": schedule_id}).json()["data"]
	assert len(runs) == 1 and runs[0]["status"] == "COMPLETED" and runs[0]["rows_ingested"] == 12, runs[0]["error_message"]
	assert runs[0]["dataset_id"] != run["dataset_id"]  # one Dataset per run
	sched = c.get(f"{DS}/ingestion-schedules", params={"project_id": project_id}).json()["data"][0]
	assert sched["last_watermark"] and sched["last_watermark"].startswith("2026-01-01T00:11")

	# not due again until next_run_at: claim is a compare-and-set, nothing double-dispatched
	assert poller.poll_once() == 0

	# new rows after the watermark -> second run reads only the delta; then an empty cycle -> NO_NEW_DATA, watermark unchanged
	sconn = sqlite3.connect(db_file)
	sconn.executemany("INSERT INTO transactions VALUES (?,?,?,?)", [(f"SRC_N{i}", 1.0 + i, 0, f"2026-01-01 00:{30 + i}:00") for i in range(4)])
	sconn.commit()
	sconn.close()
	make_due()
	assert poller.poll_once() == 1
	latest = c.get(f"{DS}/ingestion-runs", params={"project_id": project_id, "schedule_id": schedule_id}).json()["data"]
	assert sorted(r["rows_ingested"] for r in latest) == [4, 12]
	watermark_after_delta = c.get(f"{DS}/ingestion-schedules", params={"project_id": project_id}).json()["data"][0]["last_watermark"]
	make_due()
	assert poller.poll_once() == 1
	statuses = [r["status"] for r in c.get(f"{DS}/ingestion-runs", params={"project_id": project_id, "schedule_id": schedule_id}).json()["data"]]
	assert IngestionRunStatus.NO_NEW_DATA.value in statuses
	assert c.get(f"{DS}/ingestion-schedules", params={"project_id": project_id}).json()["data"][0]["last_watermark"] == watermark_after_delta

	# run-now on a schedule
	make_due()
	trig = c.post(f"{DS}/ingestion-schedules/{schedule_id}/trigger", params={"project_id": project_id})
	assert trig.status_code == 202, trig.text


# ----------------------------- review follow-ups (adversarial review of ISS-070) -----------------------------
def test_push_api_rejects_junk_key_and_unbounded_multipart_before_reading_the_body(client):
	"""INV-001/INV-004: junk keys never reach multipart parsing; multipart without Content-Length (chunked) is refused (411)."""
	project_id, _ = _new_project(client)
	key = _create_api_key(client, project_id)
	boundary = "usfds-boundary"
	body = (
		f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.csv\"\r\nContent-Type: text/csv\r\n\r\n"
		+ _csv_bytes(5).decode()
		+ f"\r\n--{boundary}--\r\n"
	).encode()
	content_type = {"Content-Type": f"multipart/form-data; boundary={boundary}"}

	def chunked():  # a generator body is sent with Transfer-Encoding: chunked (no Content-Length)
		yield body

	junk = client.post(f"{DS}/ingest/push", content=chunked(), headers={**content_type, "X-API-Key": "usfds_ing_junk"})
	assert junk.status_code == 401, junk.text
	unbounded = client.post(f"{DS}/ingest/push", content=chunked(), headers={**content_type, "X-API-Key": key, "X-Project-Id": project_id})
	assert unbounded.status_code == 411, unbounded.text
	bounded = client.post(f"{DS}/ingest/push", content=body, headers={**content_type, "X-API-Key": key, "X-Project-Id": project_id})
	assert bounded.status_code == 202, bounded.text
	too_long_key = client.post(
		f"{DS}/ingest/push", files={"file": ("a.csv", _csv_bytes(), "text/csv")}, data={"project_id": project_id}, headers={"X-API-Key": key, "Idempotency-Key": "k" * 129}
	)
	assert too_long_key.status_code == 400, too_long_key.text
	bad_threshold = client.post(
		f"{DS}/ingest/push", files={"file": ("a.csv", _csv_bytes(), "text/csv")}, data={"project_id": project_id, "score_threshold": "abc"}, headers={"X-API-Key": key}
	)
	assert bad_threshold.status_code == 400, bad_threshold.text


def test_ingestion_endpoints_forbid_users_without_project_permissions(server_settings, monkeypatch, tmp_path):
	"""INV-002/INV-003: a user with no role on the project cannot pull, schedule, list runs, or manage Push API keys."""
	from fastapi.testclient import TestClient
	from usfds_server.api import app

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")
	monkeypatch.setattr(server_settings, "credentials_encryption_key", "unit-test-key-material-0123456789")
	db_file = _make_source_db(tmp_path / "bank.db")
	with TestClient(app) as c:
		login = c.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass123!"})
		admin = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
		_, outsider = _create_user_and_login(c, admin, "outsider", "OutPass123!")
		pid = c.post("/api/v1/projects", json={"project_name": "Private"}, headers=admin).json()["data"]["project_id"]
		conn = c.post(
			SOURCES_URL,
			json={"name": "src", "connector_type": "sql_database", "non_secret_config": {"dialect": "sqlite", "database": str(db_file), "allowed_tables": ["transactions"]}},
			headers=admin,
		).json()["data"]
		cid = conn["connection_id"]
		pull_body = {"project_id": pid, "connection_id": cid, "resource_spec": {"table": "transactions"}}
		sched_body = {"project_id": pid, "connection_id": cid, "name": "s", "resource_spec": {"table": "transactions"}, "watermark_type": "TIMESTAMP", "watermark_column": "updated_at"}
		forbidden = (403, 404)
		assert c.post(f"{DS}/ingest/pull", json=pull_body, headers=outsider).status_code in forbidden
		assert c.post(f"{DS}/ingestion-schedules", json=sched_body, headers=outsider).status_code in forbidden
		assert c.get(f"{DS}/ingestion-schedules", params={"project_id": pid}, headers=outsider).status_code in forbidden
		assert c.get(f"{DS}/ingestion-runs", params={"project_id": pid}, headers=outsider).status_code in forbidden
		assert c.get(f"{DS}/sources", params={"project_id": pid}, headers=outsider).status_code in forbidden
		assert c.post(f"{DS}/sources/{cid}/preview", params={"project_id": pid}, json={"resource_spec": {"table": "transactions"}}, headers=outsider).status_code in forbidden
		assert c.get(f"{DS}/ingestion-api-keys", params={"project_id": pid}, headers=outsider).status_code in forbidden
		assert c.post(f"{DS}/ingestion-api-keys", json={"project_id": pid, "name": "k"}, headers=outsider).status_code in forbidden
		assert c.patch(f"{DS}/ingestion-schedules/{uuid4()}", params={"project_id": pid}, json={"name": "x"}, headers=outsider).status_code in forbidden


def test_enqueue_failure_marks_run_failed_so_it_cannot_block_its_schedule(client_queue_mode, monkeypatch, tmp_path):
	"""A run committed PENDING whose enqueue raised would block the schedule for the stale timeout; it must end FAILED (503)."""
	from usfds_server.routers import ingestion_router

	c = client_queue_mode
	project_id, _ = _new_project(c)
	conn = _create_sqlite_source(c, _make_source_db(tmp_path / "bank.db"))

	class _BrokenQueue:
		def enqueue(self, *args, **kwargs):
			raise ConnectionError("redis down")

	monkeypatch.setattr(ingestion_router, "get_job_queue", lambda: _BrokenQueue())
	res = c.post(f"{DS}/ingest/pull", json={"project_id": project_id, "connection_id": conn["connection_id"], "resource_spec": {"table": "transactions"}})
	assert res.status_code == 503, res.text
	runs = c.get(f"{DS}/ingestion-runs", params={"project_id": project_id}).json()["data"]
	assert len(runs) == 1 and runs[0]["status"] == "FAILED" and "hàng đợi" in runs[0]["error_message"]


def test_list_schedules_enforces_own_scope_and_auto_detect_push_registers_inference(server_settings, monkeypatch, tmp_path):
	"""INV-003 + ISS-071: GrantScope.OWN user only sees own schedules; auto_detect=true push creates INFERENCE/PENDING_LABELS dataset."""
	from fastapi.testclient import TestClient
	from usfds_server.api import app

	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")
	monkeypatch.setattr(server_settings, "credentials_encryption_key", "unit-test-key-material-0123456789")
	db_file = _make_source_db(tmp_path / "bank.db")

	with TestClient(app) as c:
		login = c.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPass123!"})
		admin = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
		own_role_res = c.post(
			"/api/v1/rbac/roles",
			json={
				"name": "sched_own_reader",
				"display_name": "Schedule Own Reader",
				"scope": "PROJECT",
				"grants": [
					{"permission_code": "dataset:create", "grant_scope": "OWN"},
					{"permission_code": "dataset:read", "grant_scope": "OWN"},
					{"permission_code": "project:read", "grant_scope": "PROJECT"},
				],
			},
			headers=admin,
		)
		assert own_role_res.status_code == 201, own_role_res.text
		own_role_id = own_role_res.json()["data"]["role_id"]

		pid = c.post("/api/v1/projects", json={"project_name": "OWN Sched Proj"}, headers=admin).json()["data"]["project_id"]
		u1_id, u1_h = _create_user_and_login(c, admin, "ds_sched_1", "Pass1234!")
		u2_id, u2_h = _create_user_and_login(c, admin, "ds_sched_2", "Pass1234!")
		for uid in (u1_id, u2_id):
			assert c.post(f"/api/v1/projects/{pid}/members", json={"user_id": uid, "role_id": own_role_id}, headers=admin).status_code == 201

		cid = c.post(
			SOURCES_URL,
			json={"name": "src", "connector_type": "sql_database", "non_secret_config": {"dialect": "sqlite", "database": str(db_file), "allowed_tables": ["transactions"]}},
			headers=admin,
		).json()["data"]["connection_id"]

		s1 = c.post(
			f"{DS}/ingestion-schedules",
			json={"project_id": pid, "connection_id": cid, "name": "sched-u1", "resource_spec": {"table": "transactions"}, "watermark_type": "TIMESTAMP", "watermark_column": "updated_at"},
			headers=u1_h,
		)
		s2 = c.post(
			f"{DS}/ingestion-schedules",
			json={"project_id": pid, "connection_id": cid, "name": "sched-u2", "resource_spec": {"table": "transactions"}, "watermark_type": "TIMESTAMP", "watermark_column": "updated_at"},
			headers=u2_h,
		)
		assert s1.status_code == 201 and s2.status_code == 201

		u1_list = c.get(f"{DS}/ingestion-schedules", params={"project_id": pid}, headers=u1_h).json()["data"]
		u2_list = c.get(f"{DS}/ingestion-schedules", params={"project_id": pid}, headers=u2_h).json()["data"]
		assert [s["name"] for s in u1_list] == ["sched-u1"]
		assert [s["name"] for s in u2_list] == ["sched-u2"]

		# Seed raw_schema then push with auto_detect=true -> INFERENCE + PENDING_LABELS dataset
		key = _create_api_key(c, pid, headers=admin, scopes=["ingest:push", "detection:trigger"])
		assert c.post(f"{DS}/ingest/push", files={"file": ("seed.csv", _csv_bytes(10), "text/csv")}, data={"project_id": pid}, headers={"X-API-Key": key}).status_code == 202
		auto_push = c.post(
			f"{DS}/ingest/push",
			files={"file": ("inf.csv", _csv_bytes(12), "text/csv")},
			data={"project_id": pid, "dataset_name": "push_auto", "auto_detect": "true", "use_rules": "true"},
			headers={"X-API-Key": key},
		)
		assert auto_push.status_code == 202, auto_push.text
		ds_id = auto_push.json()["data"]["dataset_id"]
		ds_detail = c.get(f"{DS}/{ds_id}", params={"project_id": pid}, headers=admin).json()["data"]["dataset"]
		assert ds_detail["dataset_purpose"] == "INFERENCE"
		assert ds_detail["training_readiness"] == "PENDING_LABELS"
