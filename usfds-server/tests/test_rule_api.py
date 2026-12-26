import os
import shutil
import tempfile
from uuid import uuid4
from fastapi.testclient import TestClient
import pytest

from usfds_server.api import app
from usfds_server.config import settings


# DEPRECATED [26-11-14]: replaced by the autouse `server_settings` fixture in tests/conftest.py (ISS-025).
# @pytest.fixture(autouse=True)
# def temporary_environment():
#     temp_dir = tempfile.mkdtemp(prefix="usfds_server_rule_test_")
#     db_file = os.path.join(temp_dir, "test.db")
#     storage_path = os.path.join(temp_dir, "storage")
#
#     settings.db_path = db_file
#     settings.storage_dir = storage_path
#
#     yield
#
#     if os.path.exists(temp_dir):
#         shutil.rmtree(temp_dir, ignore_errors=True)


def test_rule_crud_and_versioning_flow():
    from usfds_core.domain.entities.system import Project
    from usfds_infra.database import SqliteProjectRepository, SqlUserRepository
    from usfds_server import dependencies

    with TestClient(app) as client:
        assert dependencies._session_factory is not None
        project_uuid = uuid4()
        with dependencies._session_factory() as session:
            admin_id = SqlUserRepository(session).get_by_username("admin").user_id
            SqliteProjectRepository(session).save(
                Project(
                    project_id=project_uuid,
                    user_id=admin_id,
                    project_name="Rule Flow Project",
                    base_dataset_id=uuid4(),
                    raw_schema={
                        "columns": {
                            "amount": {"logical_type": "NUMERIC", "physical_dtype": "float64", "nullable": False},
                            "channel": {"logical_type": "STRING", "physical_dtype": "object", "nullable": False},
                        }
                    },
                )
            )
            session.commit()
        project_id = str(project_uuid)

        # 1. Create a new rule
        create_payload = {
            "project_id": project_id,
            "rule_code": "R_HIGH_AMOUNT_ONLINE",
            "name": "High Amount Online",
            "description": "Reject online transactions > 50M",
            "condition": {
                "and": [
                    {">": [{"var": "mapped.amount"}, 50000000]},
                    {"in": [{"var": "mapped.channel"}, ["ONLINE", "MOBILE"]]},
                ]
            },
            "action": "REJECT",
            "status": "ACTIVE",
            "change_summary": "Initial rule setup",
        }
        res = client.post("/api/v1/rules", json=create_payload)
        assert res.status_code == 201
        res_data = res.json()
        assert res_data["success"] is True
        rule_data = res_data["data"]
        rule_id = rule_data["rule_id"]

        assert rule_data["rule_code"] == "R_HIGH_AMOUNT_ONLINE"
        assert rule_data["status"] == "ACTIVE"
        assert rule_data["current_version"] is not None
        assert rule_data["current_version"]["version_number"] == 1
        assert rule_data["current_version"]["action"] == "REJECT"

        # 2. Get rule by ID
        get_res = client.get(f"/api/v1/rules/{rule_id}", params={"project_id": project_id})
        assert get_res.status_code == 200
        assert get_res.json()["data"]["rule_id"] == rule_id

        # 3. List rules by project
        list_res = client.get(f"/api/v1/rules?project_id={project_id}")
        assert list_res.status_code == 200
        assert len(list_res.json()["data"]["items"]) == 1

        # 4. Evaluate single rule (Triggered)
        eval_payload = {
            "transaction_id": "TX_TEST_001",
            "mapped_features": {"amount": 75000000, "channel": "ONLINE"},
            "enriched_features": {},
        }
        eval_res = client.post(f"/api/v1/rules/{rule_id}/evaluate", json=eval_payload)
        assert eval_res.status_code == 200
        eval_data = eval_res.json()["data"]
        assert eval_data["is_triggered"] is True
        assert eval_data["action"] == "REJECT"
        assert eval_data["version_number"] == 1

        # Evaluate single rule (Not triggered)
        eval_payload_fail = {
            "transaction_id": "TX_TEST_002",
            "mapped_features": {"amount": 10000000, "channel": "ONLINE"},
            "enriched_features": {},
        }
        eval_fail_res = client.post(f"/api/v1/rules/{rule_id}/evaluate", json=eval_payload_fail)
        assert eval_fail_res.status_code == 200
        assert eval_fail_res.json()["data"]["is_triggered"] is False

        # 5. Update rule condition -> Auto-increments to Version 2
        update_payload = {
            "condition": {
                "and": [
                    {">": [{"var": "mapped.amount"}, 20000000]},
                    {"in": [{"var": "mapped.channel"}, ["ONLINE", "MOBILE"]]},
                ]
            },
            "action": "REVIEW",
            "change_summary": "Lower amount threshold to 20M and change action to REVIEW",
        }
        update_res = client.put(f"/api/v1/rules/{rule_id}", json=update_payload)
        assert update_res.status_code == 200
        updated_data = update_res.json()["data"]
        assert updated_data["current_version"]["version_number"] == 2
        assert updated_data["current_version"]["action"] == "REVIEW"

        # 6. Verify version history audit trail
        history_res = client.get(f"/api/v1/rules/{rule_id}/versions", params={"project_id": project_id})
        assert history_res.status_code == 200
        history_data = history_res.json()["data"]["items"]
        assert len(history_data) == 2
        assert [v["version_number"] for v in history_data] == [1, 2]

        # 7. Evaluate batch rules in project
        batch_payload = {
            "project_id": project_id,
            "transaction_id": "TX_TEST_003",
            "mapped_features": {"amount": 35000000, "channel": "ONLINE"},
            "enriched_features": {},
        }
        batch_res = client.post("/api/v1/rules/evaluate-batch", json=batch_payload)
        assert batch_res.status_code == 200
        batch_results = batch_res.json()["data"]
        assert len(batch_results) == 1
        # Triggers version 2 (35M > 20M)
        assert batch_results[0]["is_triggered"] is True
        assert batch_results[0]["version_number"] == 2
        assert batch_results[0]["action"] == "REVIEW"

        # 8. Set status to INACTIVE
        status_res = client.patch(f"/api/v1/rules/{rule_id}/status", json={"status": "INACTIVE"})
        assert status_res.status_code == 200
        assert status_res.json()["data"]["status"] == "INACTIVE"

        # Active batch should now return empty
        batch_after_inactive = client.post("/api/v1/rules/evaluate-batch", json=batch_payload)
        assert batch_after_inactive.status_code == 200
        assert len(batch_after_inactive.json()["data"]) == 0

        # 9. Archive rule (ISS-065)
        arch_res = client.post(f"/api/v1/rules/{rule_id}/archive", params={"project_id": project_id})
        assert arch_res.status_code == 200
        assert arch_res.json()["data"]["status"] == "ARCHIVED"


def test_rule_backtest_endpoint_with_dataset_artifact():
    import pandas as pd

    with TestClient(app) as client:
        # 1. Create a project
        proj_res = client.post(
            "/api/v1/projects",
            json={"project_name": "Rule Backtest Project", "description": "Testing SUC-12 backtest"},
        )
        assert proj_res.status_code == 201
        project_id = proj_res.json()["data"]["project_id"]

        # 2. Import a CSV dataset to lock project.raw_schema and create a RAW DatasetArtifact
        df = pd.DataFrame(
            [
                {"event_id": "TX-101", "timestamp": "2026-10-01 10:00:00", "user_id": "U01", "amount": 5500.0, "channel": "ONLINE", "is_fraud": 1},
                {"event_id": "TX-102", "timestamp": "2026-10-01 10:05:00", "user_id": "U02", "amount": 2500.0, "channel": "ONLINE", "is_fraud": 0},
                {"event_id": "TX-103", "timestamp": "2026-10-01 10:10:00", "user_id": "U03", "amount": 400.0, "channel": "POS", "is_fraud": 1},
                {"event_id": "TX-104", "timestamp": "2026-10-01 10:15:00", "user_id": "U04", "amount": 120.0, "channel": "ONLINE", "is_fraud": 0},
            ]
        )
        csv_path = os.path.join(os.path.dirname(settings.db_path), "backtest_txns.csv")
        df.to_csv(csv_path, index=False)

        upload_res = client.post(
            "/api/v1/datasets/import",
            json={
                "file_path": csv_path,
                "dataset_name": "backtest_txns",
                "project_id": project_id,
            },
        )
        assert upload_res.status_code == 201
        artifact_id = upload_res.json()["data"]["artifacts"][0]["artifact_id"]

        # 3. Create a rule referencing columns in project.raw_schema (BR-PM-05)
        rule_res = client.post(
            "/api/v1/rules",
            json={
                "project_id": project_id,
                "rule_code": "R_HIGH_ONLINE",
                "name": "High Online Transaction",
                "description": "Flag online transactions > 2000",
                "condition": {
                    "and": [
                        {">": [{"var": "amount"}, 2000]},
                        {"==": [{"var": "channel"}, "ONLINE"]},
                    ]
                },
                "action": "REVIEW",
                "status": "DRAFT",
            },
        )
        assert rule_res.status_code == 201
        rule_id = rule_res.json()["data"]["rule_id"]

        # 4. Run backtest on DatasetArtifact (SUC-12)
        bt_res = client.post(
            "/api/v1/rules/backtest",
            json={
                "project_id": project_id,
                "dataset_artifact_id": artifact_id,
                "rule_id": rule_id,
            },
        )
        assert bt_res.status_code == 200
        bt_data = bt_res.json()["data"]
        assert bt_data["total_transactions"] == 4
        assert bt_data["total_hits"] == 2
        assert bt_data["has_ground_truth"] is True
        assert bt_data["tp"] == 1
        assert bt_data["fp"] == 1
        assert bt_data["tn"] == 1
        assert bt_data["fn"] == 1
        assert bt_data["precision"] == 0.5
        assert bt_data["recall"] == 0.5
        assert bt_data["fraud_amount_caught"] == 5500.0
        assert len(bt_data["sample_hits"]) == 2


def test_rule_archive_guards_and_mapped_model_score_evaluate():
    """ISS-002 & ISS-053: Rule soft-archive 409 guards, ARCHIVED filter/read-only, mapped.* & model_score validation/dry-run."""
    from uuid import UUID
    from usfds_core.domain.entities.detection import DetectionJob
    from usfds_core.domain.entities.enums import DetectionJobStatus, LogicalDataType
    from usfds_core.domain.entities.system import Project
    from usfds_infra.database import SqliteDetectionJobRepository, SqliteProjectRepository, SqlUserRepository
    from usfds_server import dependencies

    with TestClient(app) as client:
        project_uuid = uuid4()
        with dependencies._session_factory() as session:
            admin_id = SqlUserRepository(session).get_by_username("admin").user_id
            SqliteProjectRepository(session).save(
                Project(
                    project_id=project_uuid,
                    user_id=admin_id,
                    project_name="Rule Archive & Hybrid",
                    base_dataset_id=uuid4(),
                    raw_schema={
                        "columns": {
                            "tx_amt": {"name": "tx_amt", "logical_type": LogicalDataType.NUMERIC.value, "physical_dtype": "float64", "nullable": False, "sample_values": [100.0]},
                        },
                        "column_count": 1,
                        "row_count_first_dataset": 10,
                    },
                )
            )
            session.commit()

        # ISS-053: accepts mapped.* and model_score / model.score
        create_res = client.post(
            "/api/v1/rules",
            json={
                "project_id": str(project_uuid),
                "rule_code": "R_HYBRID_ARCHIVE",
                "name": "Hybrid Rule",
                "condition": {
                    "and": [
                        {">": [{"var": "mapped.amount"}, 1000]},
                        {">=": [{"var": "model_score"}, 0.8]},
                        {">=": [{"var": "model.fraud_probability"}, 0.8]},
                    ]
                },
                "action": "REJECT",
                "status": "ACTIVE",
            },
        )
        assert create_res.status_code == 201, create_res.text
        rule_id = create_res.json()["data"]["rule_id"]

        eval_res = client.post(
            f"/api/v1/rules/{rule_id}/evaluate",
            json={
                "transaction_id": "TX-DRY-1",
                "mapped_features": {"amount": 2500},
                "model_score": 0.92,
            },
        )
        assert eval_res.status_code == 200, eval_res.text
        assert eval_res.json()["data"]["is_triggered"] is True

        # ISS-002 / ISS-065: Cannot archive or PATCH ARCHIVED while ACTIVE -> 409
        assert client.post(f"/api/v1/rules/{rule_id}/archive", params={"project_id": str(project_uuid)}).status_code == 409
        assert client.patch(f"/api/v1/rules/{rule_id}/status", json={"status": "ARCHIVED"}).status_code == 409

        # Deactivate to INACTIVE, but block archive while RUNNING DetectionJob(use_rules=True)
        assert client.patch(f"/api/v1/rules/{rule_id}/status", json={"status": "INACTIVE"}).status_code == 200
        with dependencies._session_factory() as session:
            job = DetectionJob(
                project_id=project_uuid,
                user_id=admin_id,
                deployment_id=uuid4(),
                input_path="dummy.csv",
                use_rules=True,
                status=DetectionJobStatus.RUNNING,
            )
            SqliteDetectionJobRepository(session).save(job)
            session.commit()
            job_id = job.job_id

        assert client.post(f"/api/v1/rules/{rule_id}/archive", params={"project_id": str(project_uuid)}).status_code == 409

        # Complete job -> archive succeeds
        with dependencies._session_factory() as session:
            repo = SqliteDetectionJobRepository(session)
            loaded = repo.get_by_id(job_id)
            loaded.status = DetectionJobStatus.COMPLETED
            repo.save(loaded)
            session.commit()

        assert client.post(f"/api/v1/rules/{rule_id}/archive", params={"project_id": str(project_uuid)}).status_code == 200
        # Hidden from default list, visible with ?status=ARCHIVED
        default_list = client.get(f"/api/v1/rules?project_id={project_uuid}").json()["data"]["items"]
        assert all(r["rule_id"] != rule_id for r in default_list)
        archived_list = client.get(f"/api/v1/rules?project_id={project_uuid}&status=ARCHIVED").json()["data"]["items"]
        assert any(r["rule_id"] == rule_id and r["status"] == "ARCHIVED" for r in archived_list)

        # Read-only when ARCHIVED (409 Conflict)
        assert client.put(f"/api/v1/rules/{rule_id}", json={"name": "Cannot Edit"}).status_code == 409
        assert client.patch(f"/api/v1/rules/{rule_id}/status", json={"status": "ACTIVE"}).status_code == 409
        # Cannot create a new rule directly in ARCHIVED status
        assert (
            client.post(
                "/api/v1/rules",
                json={
                    "project_id": str(project_uuid),
                    "rule_code": "R_BORN_ARCHIVED",
                    "name": "Born Archived",
                    "condition": {">": [{"var": "amount"}, 10]},
                    "action": "REVIEW",
                    "status": "ARCHIVED",
                },
            ).status_code
            == 400
        )


def test_rule_backtest_router_maps_404_400_500_accurately(monkeypatch, server_settings):
    """ISS-062: POST /api/v1/rules/backtest maps LookupError/FileNotFoundError->404, ValueError->400, QueueWaitTimeoutError->504, RuntimeError->500."""
    import importlib
    import pandas as pd
    from usfds_infra.job_queue import QueueWaitTimeoutError

    rule_router_mod = importlib.import_module("usfds_server.routers.rule_router")

    with TestClient(app) as client:
        proj_res = client.post(
            "/api/v1/projects",
            json={"project_name": "Backtest Error Map Proj"},
        )
        assert proj_res.status_code == 201
        project_id = proj_res.json()["data"]["project_id"]

        df = pd.DataFrame(
            [{"event_id": "TX-1", "timestamp": "2026-10-01 10:00:00", "user_id": "U1", "amount": 500.0, "is_fraud": 0}]
        )
        csv_path = os.path.join(os.path.dirname(settings.db_path), "bt_err_map.csv")
        df.to_csv(csv_path, index=False)
        upload_res = client.post(
            "/api/v1/datasets/import",
            json={"file_path": csv_path, "dataset_name": "bt_err_map", "project_id": project_id},
        )
        assert upload_res.status_code == 201
        artifact_id = upload_res.json()["data"]["artifacts"][0]["artifact_id"]

        monkeypatch.setattr(server_settings, "dispatch_backend", "queue")

        payload = {
            "project_id": project_id,
            "dataset_artifact_id": artifact_id,
            "condition": {">": [{"var": "amount"}, 100]},
            "action": "REVIEW",
        }

        cases = [
            (LookupError("artifact not found"), 404, "artifact not found"),
            (FileNotFoundError("parquet missing"), 404, "parquet missing"),
            (ValueError("invalid label mapping"), 400, "invalid label mapping"),
            (QueueWaitTimeoutError("bt-timeout-1", cancelled=True), 504, "quá thời gian"),
            (RuntimeError("TypeError: Object of type Timestamp is not JSON serializable"), 500, "Timestamp"),
        ]

        for exc_to_raise, expected_status, expected_substr in cases:
            class _FailingQueue:
                def enqueue_and_wait(self, *args, **kwargs):
                    raise exc_to_raise

            monkeypatch.setattr(rule_router_mod, "get_job_queue", lambda: _FailingQueue())
            res = client.post("/api/v1/rules/backtest", json=payload)
            assert res.status_code == expected_status, (
                f"Expected HTTP {expected_status} for {type(exc_to_raise).__name__}, got {res.status_code}: {res.text}"
            )
            assert expected_substr in res.text


def test_rule_create_accepts_enriched_feature_and_hints_on_bare_name(server_settings):
    """ISS-084: POST /api/v1/rules rejects bare 'is_night' with 400 hinting 'enriched.is_night', and accepts 'enriched.is_night' (201)."""
    from usfds_core.domain.entities.enums import LogicalDataType
    from usfds_core.domain.entities.system import Project
    from usfds_infra.database import SqliteProjectRepository, SqlUserRepository
    from usfds_server import dependencies

    with TestClient(app) as client:
        project_uuid = uuid4()
        with dependencies._session_factory() as session:
            admin_id = SqlUserRepository(session).get_by_username("admin").user_id
            SqliteProjectRepository(session).save(
                Project(
                    project_id=project_uuid,
                    user_id=admin_id,
                    project_name="Rule Enriched Prefix Hint",
                    base_dataset_id=uuid4(),
                    raw_schema={
                        "columns": {
                            "amount": {
                                "name": "amount",
                                "logical_type": LogicalDataType.NUMERIC.value,
                                "physical_dtype": "float64",
                                "nullable": False,
                                "sample_values": [100.0],
                            },
                        },
                        "column_count": 1,
                        "row_count_first_dataset": 10,
                    },
                )
            )
            session.commit()

        bare_res = client.post(
            "/api/v1/rules",
            json={
                "project_id": str(project_uuid),
                "rule_code": "R_BARE_NIGHT",
                "name": "Bare Night Rule",
                "condition": {"==": [{"var": "is_night"}, 1]},
                "action": "REVIEW",
                "status": "ACTIVE",
            },
        )
        assert bare_res.status_code == 400, bare_res.text
        assert "enriched.is_night" in bare_res.text

        prefixed_res = client.post(
            "/api/v1/rules",
            json={
                "project_id": str(project_uuid),
                "rule_code": "R_ENRICHED_NIGHT",
                "name": "Enriched Night Rule",
                "condition": {"==": [{"var": "enriched.is_night"}, 1]},
                "action": "REVIEW",
                "status": "ACTIVE",
            },
        )
        assert prefixed_res.status_code == 201, prefixed_res.text




