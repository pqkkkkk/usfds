import io
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4
from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
from usfds_core.domain.entities.enums import PipelineStage, ValidationStatus
from usfds_core.services.training.plugins.register import package_directory_to_zip_bytes
from usfds_server import dependencies
from usfds_server.api import app
from usfds_server.config import settings
from usfds_infra.database import SqliteDatasetArtifactRepository, SqliteDatasetRepository


# DEPRECATED [26-11-14]: replaced by the autouse `server_settings` fixture in tests/conftest.py (ISS-025).
# @pytest.fixture(autouse=True)
# def temporary_environment():
#     temp_dir = tempfile.mkdtemp(prefix="usfds_training_api_test_")
#     db_file = os.path.join(temp_dir, "test.db")
#     storage_path = os.path.join(temp_dir, "storage")
#
#     settings.db_path = db_file
#     settings.storage_dir = storage_path
#     dependencies._engine = None
#     dependencies._session_factory = None
#     dependencies._storage = None
#
#     yield temp_dir
#
#     dependencies.teardown_infrastructure()
#     dependencies._session_factory = None
#     dependencies._storage = None
#     if os.path.exists(temp_dir):
#         shutil.rmtree(temp_dir, ignore_errors=True)


def _seed_feature_engineered_artifact(
    storage_dir: str,
    project_id: str | None = None,
    dataset_name: str = "fe_test_ds",
) -> tuple[str, str]:
    """Seed a synthetic FEATURE_ENGINEERED Dataset + DatasetArtifact into the test SQLite DB and storage."""
    from uuid import UUID

    assert dependencies._session_factory is not None
    session = dependencies._session_factory()
    try:
        ds_repo = SqliteDatasetRepository(session)
        art_repo = SqliteDatasetArtifactRepository(session)
        storage = dependencies.get_storage()

        rng = np.random.default_rng(42)
        n_rows = 80
        df = pd.DataFrame({
            "tx_id": [f"tx_{i}" for i in range(n_rows)],
            "amount": rng.uniform(10.0, 1000.0, size=n_rows),
            "velocity_1h": rng.integers(1, 10, size=n_rows).astype(float),
            "merchant_cat": rng.choice(["retail", "travel", "food"], size=n_rows),
            "label": np.array([0] * 60 + [1] * 20),
        })

        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        pq_bytes = buf.getvalue()

        dataset_id = uuid4()
        artifact_id = uuid4()
        resolved_project_id = UUID(project_id) if project_id else uuid4()
        train_rel = f"datasets/{dataset_id}/artifacts/{artifact_id}/train_enriched.parquet"
        test_rel = f"datasets/{dataset_id}/artifacts/{artifact_id}/test_enriched.parquet"
        storage.save_bytes(train_rel, pq_bytes)
        storage.save_bytes(test_rel, pq_bytes)

        from usfds_core.domain.entities.system import Project
        from usfds_infra.database import SqliteProjectRepository, SqlUserRepository

        admin_id = SqlUserRepository(session).get_by_username("admin").user_id
        proj_repo = SqliteProjectRepository(session)
        if proj_repo.get_by_id(resolved_project_id) is None:
            proj_repo.save(
                Project(
                    project_id=resolved_project_id,
                    user_id=admin_id,
                    project_name=f"proj_{resolved_project_id.hex[:8]}",
                )
            )

        dataset = Dataset(
            dataset_id=dataset_id,
            project_id=resolved_project_id,
            user_id=admin_id,
            dataset_name=dataset_name,
        )
        ds_repo.save(dataset)

        artifact = DatasetArtifact(
            artifact_id=artifact_id,
            dataset_id=dataset_id,
            pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
            storage_path=f"datasets/{dataset_id}/artifacts/{artifact_id}",
            output_paths={"train": train_rel, "test": test_rel},
            row_count=n_rows,
            column_count=5,
            validation_status=ValidationStatus.PASSED,
            validation_report={"target_column": "label"},
        )
        art_repo.save(artifact)
        session.commit()
        return str(artifact_id), str(resolved_project_id)
    finally:
        session.close()


def test_training_router_builtin_and_plugin_models_lifecycle(server_settings):
    repo_root = Path(__file__).resolve().parent.parent.parent
    lr_plugin_dir = repo_root / "custom-models" / "logistic_regression"

    with TestClient(app) as client:
        fe_artifact_id, project_id = _seed_feature_engineered_artifact(settings.storage_dir)

        # 1. Verify Built-in models (random_forest, xgboost) are pre-seeded and available out-of-the-box
        res_list = client.get("/api/v1/training/models", params={"project_id": project_id})
        assert res_list.status_code == 200
        initial_models = res_list.json()["data"]["items"]
        model_names = [m["model_name"] for m in initial_models]
        assert "random_forest" in model_names
        assert "xgboost" in model_names

        rf_model = next(m for m in initial_models if m["model_name"] == "random_forest")
        assert rf_model["execution_type"] == "BUILTIN"

        # 2. User uploads and registers custom model plugin via /models/plugins
        zip_bytes = package_directory_to_zip_bytes(lr_plugin_dir)
        storage = dependencies.get_storage()
        plugin_zip_rel = "uploads/lr_plugin.zip"
        storage.save_bytes(plugin_zip_rel, zip_bytes)

        res_plugin = client.post(
            "/api/v1/training/models/plugins",
            json={"model_artifact_path": plugin_zip_rel, "project_id": project_id},
        )
        assert res_plugin.status_code == 201, res_plugin.text
        plugin_model = res_plugin.json()["data"]
        plugin_model_id = plugin_model["model_id"]
        assert plugin_model["execution_type"] == "SCRIPT"
        assert plugin_model["model_name"] == "custom_logistic_regression"

        # 3. Model catalog now has every catalog built-in + 1 plugin (ISS-068)
        from usfds_core.services.training.models.builtin_catalog import BUILTIN_MODEL_CATALOG

        res_list_after = client.get("/api/v1/training/models", params={"project_id": project_id})
        assert res_list_after.status_code == 200
        assert len(res_list_after.json()["data"]["items"]) == len(BUILTIN_MODEL_CATALOG) + 1

        # 4. Run training for built-in Random Forest model
        res_rf_run = client.post(
            "/api/v1/training/runs",
            json={
                "project_id": project_id,
                "model_id": rf_model["model_id"],
                "dataset_artifact_id": fe_artifact_id,
                "hyperparameters": {"n_estimators": 10},
                "run_name": "api-builtin-rf-run",
            },
        )
        assert res_rf_run.status_code == 201, res_rf_run.text
        rf_run_data = res_rf_run.json()["data"]
        assert rf_run_data["status"] == "COMPLETED"
        assert rf_run_data["accuracy"] is not None

        # 5. Run training for the plugged Logistic Regression model
        res_run = client.post(
            "/api/v1/training/runs",
            json={
                "project_id": project_id,
                "model_id": plugin_model_id,
                "dataset_artifact_id": fe_artifact_id,
                "hyperparameters": {"C": 1.0, "max_iter": 100},
                "run_name": "api-lr-plugin-run",
            },
        )
        assert res_run.status_code == 201, res_run.text
        run_data = res_run.json()["data"]
        assert run_data["status"] == "COMPLETED"
        assert run_data["accuracy"] is not None
        assert run_data["version_id"] is not None

        # 6. Query model versions and run details
        res_versions = client.get(f"/api/v1/training/models/{plugin_model_id}/versions", params={"project_id": project_id})
        assert res_versions.status_code == 200
        versions = res_versions.json()["data"]["items"]
        assert len(versions) == 1
        assert versions[0]["semver"] == "v1"
        assert versions[0]["artifact_uri"].endswith("model_bundle.zip")

        res_ver_detail = client.get(f"/api/v1/training/versions/{versions[0]['version_id']}", params={"project_id": project_id})
        assert res_ver_detail.status_code == 200
        assert res_ver_detail.json()["data"]["status"] == "CANDIDATE"

        # 7. Activate model version (SUC-10)
        res_activate = client.post(
            f"/api/v1/training/versions/{versions[0]['version_id']}/activate",
            json={"decision_threshold": 0.64, "description": "Activated via API test"},
        )
        assert res_activate.status_code == 200, res_activate.text
        activated_ver = res_activate.json()["data"]
        assert activated_ver["status"] == "APPROVED"
        assert activated_ver["decision_threshold"] == 0.64
        assert activated_ver["description"] == "Activated via API test"

        # 8. Test multipart .zip upload endpoint (SUC-17)
        svm_plugin_dir = repo_root / "custom-models" / "svm"
        svm_zip_bytes = package_directory_to_zip_bytes(svm_plugin_dir)
        res_upload_zip = client.post(
            "/api/v1/training/models/plugins/upload",
            files={"file": ("svm_plugin.zip", svm_zip_bytes, "application/zip")},
        )
        assert res_upload_zip.status_code == 201, res_upload_zip.text
        assert res_upload_zip.json()["data"]["execution_type"] == "SCRIPT"

        res_run_detail = client.get(f"/api/v1/training/runs/{run_data['run_id']}", params={"project_id": project_id})
        assert res_run_detail.status_code == 200
        assert res_run_detail.json()["data"]["run_id"] == run_data["run_id"]
        assert res_run_detail.json()["data"]["dataset_artifact_id"] == fe_artifact_id


def _seed_lineage_chain():
    """Seed RAW -> MAPPED -> FEATURE_ENGINEERED -> TrainingRun -> ModelVersion in SQLite."""
    from datetime import datetime, timedelta, timezone
    from usfds_core.domain.entities.enums import DatasetRole, ModelVersionStatus, TrainingRunStatus
    from usfds_core.domain.entities.model import Model, ModelVersion, TrainingRun
    from usfds_infra.database import (
        SqliteModelRepository,
        SqliteModelVersionRepository,
        SqliteTrainingRunRepository,
    )

    assert dependencies._session_factory is not None
    session = dependencies._session_factory()
    try:
        ds_repo = SqliteDatasetRepository(session)
        art_repo = SqliteDatasetArtifactRepository(session)
        model_repo = SqliteModelRepository(session)
        run_repo = SqliteTrainingRunRepository(session)
        ver_repo = SqliteModelVersionRepository(session)

        t0 = datetime(2026, 11, 14, 2, 0, 0, tzinfo=timezone.utc)
        dataset_id = uuid4()
        project_id = uuid4()
        from usfds_core.domain.entities.system import Project
        from usfds_infra.database import SqliteProjectRepository, SqlUserRepository

        user_id = SqlUserRepository(session).get_by_username("admin").user_id
        SqliteProjectRepository(session).save(
            Project(project_id=project_id, user_id=user_id, project_name=f"lineage_proj_{project_id.hex[:6]}")
        )

        ds_repo.save(
            Dataset(
                dataset_id=dataset_id,
                project_id=project_id,
                user_id=user_id,
                dataset_name="lineage_ds",
            )
        )

        raw = DatasetArtifact(
            dataset_id=dataset_id,
            pipeline_stage=PipelineStage.RAW,
            storage_path="raw.parquet",
            validation_status=ValidationStatus.PASSED,
            row_count=50,
            column_count=5,
            created_at=t0,
        )
        mapped = DatasetArtifact(
            dataset_id=dataset_id,
            parent_artifact_id=raw.artifact_id,
            pipeline_stage=PipelineStage.MAPPED,
            storage_path="mapped.parquet",
            validation_status=ValidationStatus.PASSED,
            row_count=50,
            column_count=5,
            created_at=t0 + timedelta(minutes=1),
        )
        fe = DatasetArtifact(
            dataset_id=dataset_id,
            parent_artifact_id=mapped.artifact_id,
            pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
            storage_path="fe.parquet",
            validation_status=ValidationStatus.PASSED,
            row_count=50,
            column_count=9,
            created_at=t0 + timedelta(minutes=2),
        )
        art_repo.save(raw)
        art_repo.save(mapped)
        art_repo.save(fe)

        model = Model(model_name=f"rf_lineage_{uuid4().hex[:6]}", display_name="RF Lineage", user_id=user_id)
        model_repo.save(model)

        run = TrainingRun(
            run_name="lineage-run-1",
            project_id=project_id,
            user_id=user_id,
            model_id=model.model_id,
            status=TrainingRunStatus.COMPLETED,
            created_at=t0 + timedelta(minutes=3),
        )
        version = ModelVersion(
            model_id=model.model_id,
            project_id=project_id,
            user_id=user_id,
            run_id=run.run_id,
            semver="1.0.0",
            artifact_uri="models/rf/1.0.0/model.joblib",
            checksum_sha256="b" * 64,
            status=ModelVersionStatus.CANDIDATE,
            registered_at=t0 + timedelta(minutes=4),
        )
        run.version_id = version.version_id

        run_repo.save(run)
        run_repo.link_dataset(run.run_id, fe.artifact_id, DatasetRole.TRAIN)
        ver_repo.save(version)
        session.commit()
        return str(version.version_id), str(run.run_id), str(project_id)
    finally:
        session.close()


def test_get_version_lineage_endpoint_returns_dag(server_settings):
    """ISS-008: GET /api/v1/training/versions/{version_id}/lineage returns full upstream DAG."""
    with TestClient(app) as client:
        version_id, run_id, project_id = _seed_lineage_chain()
        res = client.get(f"/api/v1/training/versions/{version_id}/lineage", params={"project_id": project_id})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["success"] is True
        data = body["data"]
        assert data["root_version_id"] == version_id
        assert data["root_run_id"] == run_id
        assert [n["stage"] for n in data["nodes"]] == [
            "RAW",
            "MAPPED",
            "FEATURE_ENGINEERED",
            "TRAINING_RUN",
            "MODEL_VERSION",
        ]
        assert len(data["edges"]) == 4


def test_get_run_lineage_endpoint_returns_dag_and_404(server_settings):
    """ISS-008: GET /api/v1/training/runs/{run_id}/lineage returns DAG for valid run and 404 for unknown."""
    with TestClient(app) as client:
        version_id, run_id, project_id = _seed_lineage_chain()
        res = client.get(f"/api/v1/training/runs/{run_id}/lineage", params={"project_id": project_id})
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["root_run_id"] == run_id
        assert data["root_version_id"] == version_id
        assert len(data["nodes"]) == 5

        res_missing = client.get(f"/api/v1/training/runs/{uuid4()}/lineage", params={"project_id": project_id})
        assert res_missing.status_code == 404


def test_plugin_upload_rejects_oversize_content_length_and_stream(server_settings, monkeypatch):
    """ISS-016: /models/plugins/upload must reject > max_plugin_upload_mb with HTTP 413 on both Content-Length and chunked stream."""
    monkeypatch.setattr(server_settings, "max_plugin_upload_mb", 1)
    oversize_bytes = b"PK\x03\x04" + (b"\x00" * (1024 * 1024 + 64))

    with TestClient(app) as client:
        # 1. Standard multipart/raw upload with Content-Length > 1 MB
        res_cl = client.post(
            "/api/v1/training/models/plugins/upload",
            files={"file": ("big_plugin.zip", oversize_bytes, "application/zip")},
        )
        assert res_cl.status_code == 413, res_cl.text

        # 2. Chunked stream without Content-Length header exceeding 1 MB
        def _chunk_stream():
            chunk_size = 256 * 1024
            for offset in range(0, len(oversize_bytes), chunk_size):
                yield oversize_bytes[offset : offset + chunk_size]

        res_stream = client.post(
            "/api/v1/training/models/plugins/upload",
            content=_chunk_stream(),
            headers={"Content-Type": "application/zip"},
        )
        assert res_stream.status_code == 413, res_stream.text


def test_plugin_upload_does_not_block_event_loop(server_settings, monkeypatch):
    """ISS-019: Blocking registration/enqueue_and_wait inside upload endpoint must not freeze the ASGI event loop."""
    import asyncio
    import threading
    import time
    import httpx
    from usfds_core.domain.entities.enums import ExecutionType
    from usfds_core.domain.entities.model import Model
    from usfds_core.services.training.training_service import TrainingOrchestrationService

    # Ensure app infrastructure is initialized via lifespan before AsyncClient requests
    with TestClient(app):
        pass

    dummy_model = Model(
        model_id=uuid4(),
        model_name="slow_plugin_test",
        user_id=uuid4(),
        execution_type=ExecutionType.SCRIPT,
    )
    entered = threading.Event()

    def _slow_register(self, *args, **kwargs):
        entered.set()
        time.sleep(0.4)
        return dummy_model

    monkeypatch.setattr(TrainingOrchestrationService, "register_plugged_model", _slow_register)

    async def _run_concurrent():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            upload_task = asyncio.create_task(
                ac.post(
                    "/api/v1/training/models/plugins/upload",
                    files={"file": ("slow_plugin.zip", b"PK\x03\x04dummy", "application/zip")},
                )
            )
            while not entered.is_set():
                await asyncio.sleep(0.005)
            t0 = time.perf_counter()
            health_res = await ac.get("/health")
            health_elapsed = time.perf_counter() - t0
            upload_finished_first = upload_task.done()
            upload_res = await upload_task
            return health_res, health_elapsed, upload_finished_first, upload_res

    health_res, health_elapsed, upload_finished_first, upload_res = asyncio.run(_run_concurrent())
    assert health_res.status_code == 200
    assert upload_res.status_code == 201, upload_res.text
    assert not upload_finished_first, "Event loop was blocked until upload finished!"
    assert health_elapsed < 0.2, f"/health was blocked by upload endpoint ({health_elapsed:.3f}s)"


def test_list_model_versions_filters_by_project_id(server_settings):
    """ISS-010 / BR-PM-06: GET /models/{model_id}/versions?project_id=... isolates versions per project on BUILTIN models."""
    with TestClient(app) as client:
        project_a = str(uuid4())
        project_b = str(uuid4())
        fe_artifact_a, _ = _seed_feature_engineered_artifact(settings.storage_dir, project_id=project_a)
        fe_artifact_b, _ = _seed_feature_engineered_artifact(settings.storage_dir, project_id=project_b)
        models = client.get("/api/v1/training/models", params={"project_id": project_a}).json()["data"]["items"]
        rf_model = next(m for m in models if m["model_name"] == "random_forest")

        res_a = client.post(
            "/api/v1/training/runs",
            json={
                "model_id": rf_model["model_id"],
                "dataset_artifact_id": fe_artifact_a,
                "project_id": project_a,
                "hyperparameters": {"n_estimators": 5},
                "run_name": "run-proj-a",
            },
        )
        assert res_a.status_code == 201, res_a.text

        res_b = client.post(
            "/api/v1/training/runs",
            json={
                "model_id": rf_model["model_id"],
                "dataset_artifact_id": fe_artifact_b,
                "project_id": project_b,
                "hyperparameters": {"n_estimators": 5},
                "run_name": "run-proj-b",
            },
        )
        assert res_b.status_code == 201, res_b.text

        ver_res_a = client.get(f"/api/v1/training/models/{rf_model['model_id']}/versions", params={"project_id": project_a})
        ver_res_b = client.get(f"/api/v1/training/models/{rf_model['model_id']}/versions", params={"project_id": project_b})
        assert ver_res_a.status_code == 200
        assert ver_res_b.status_code == 200

        versions_a = ver_res_a.json()["data"]["items"]
        versions_b = ver_res_b.json()["data"]["items"]
        assert len(versions_a) == 1
        assert len(versions_b) == 1
        assert versions_a[0]["project_id"] == project_a
        assert versions_a[0]["semver"] == "v1"
        assert versions_b[0]["project_id"] == project_b
        assert versions_b[0]["semver"] == "v1"


def test_compute_targets_endpoint_enforces_project_rbac_and_syncs_remote_run(
    server_settings,
    monkeypatch,
):
    """ISS-009, ISS-042: GET /compute-targets enforces project RBAC; POST /runs offloads to remote provider and GET /runs/{id} syncs completion."""
    from uuid import UUID
    from usfds_core.domain.schemas.training_payload import (
        RemoteJobStatus,
        RemoteTrainingJobSpec,
        TrainingRunResult,
    )
    from usfds_infra.security import PasswordHasher
    from usfds_core.services.training.providers.base_provider import (
        IRemoteComputeProvider,
        RemoteProviderRegistry,
    )
    from usfds_core.domain.entities.auth import ProjectMember
    from usfds_core.domain.entities.enums import RoleScope
    from usfds_core.domain.entities.system import User
    from usfds_infra.database import (
        SqlProjectMemberRepository,
        SqlRoleRepository,
        SqlUserRepository,
        session_scope,
    )
    from usfds_server.providers.training import get_remote_provider_registry

    class _FakeModalProvider(IRemoteComputeProvider):
        def __init__(self):
            self.submitted: list[RemoteTrainingJobSpec] = []
            self.poll_calls: list[str] = []
            self.completed_result: TrainingRunResult | None = None

        @property
        def provider_id(self) -> str:
            return "modal"

        @property
        def display_name(self) -> str:
            return "Modal Serverless"

        def is_available(self):
            return True, None

        def submit(self, job_spec: RemoteTrainingJobSpec) -> str:
            self.submitted.append(job_spec)
            self.completed_result = TrainingRunResult(
                run_id=job_spec.payload.run_id,
                is_success=True,
                metrics={"accuracy": 0.93, "precision": 0.9, "recall": 0.87, "f1_score": 0.88},
                artifact_uri=f"models/{job_spec.payload.model_id}/runs/{job_spec.payload.run_id}/model.joblib",
                checksum_sha256="sha256-remote",
                framework="scikit-learn",
                duration_seconds=11,
            )
            return "fc-server-1"

        def poll(self, external_job_id: str, timeout_seconds: float = 5.0) -> RemoteJobStatus:
            self.poll_calls.append(external_job_id)
            return RemoteJobStatus(state="COMPLETED", result=self.completed_result)

    fake_provider = _FakeModalProvider()
    fake_registry = RemoteProviderRegistry()
    fake_registry.register(fake_provider)

    monkeypatch.setattr(server_settings, "auth_mode", "required")
    monkeypatch.setattr(server_settings, "auto_compute_row_threshold", 50)
    monkeypatch.setattr(server_settings, "remote_poller_enabled", False)

    app.dependency_overrides[get_remote_provider_registry] = lambda: fake_registry
    try:
        with TestClient(app) as client:
            project_id = str(uuid4())
            fe_artifact_id, _ = _seed_feature_engineered_artifact(
                settings.storage_dir,
                project_id=project_id,
            )
            # Patch presigned URL methods on the active storage instance so remote dispatch succeeds without S3
            storage = dependencies.get_storage()
            monkeypatch.setattr(
                storage,
                "generate_presigned_download_url",
                lambda file_path, filename=None, expires_in=900: f"https://s3.test/get/{file_path}",
            )
            monkeypatch.setattr(
                storage,
                "generate_presigned_upload_url",
                lambda file_path, content_type=None, expires_in=900: f"https://s3.test/put/{file_path}",
            )

            # Seed 1 member in project and 1 outsider user
            hasher = PasswordHasher()
            with session_scope(dependencies._session_factory) as session:
                user_repo = SqlUserRepository(session)
                role_repo = SqlRoleRepository(session)
                member_repo = SqlProjectMemberRepository(session)
                ds_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "data_scientist")
                assert ds_role is not None

                member_user = User(
                    user_id=uuid4(),
                    username="proj_member",
                    email="proj_member@usfds.local",
                    full_name="Project Member",
                    password_hash=hasher.hash("MemberPass123!"),
                )
                outsider_user = User(
                    user_id=uuid4(),
                    username="outsider_user",
                    email="outsider@usfds.local",
                    full_name="Outsider",
                    password_hash=hasher.hash("OutsiderPass123!"),
                )
                user_repo.save(member_user)
                user_repo.save(outsider_user)
                member_repo.add_member(
                    project_id=UUID(project_id),
                    user_id=member_user.user_id,
                    role_id=ds_role.role_id,
                )

            def _login(username: str, password: str) -> dict[str, str]:
                resp = client.post(
                    "/api/v1/auth/login",
                    json={"username": username, "password": password},
                )
                assert resp.status_code == 200, resp.text
                token = resp.json()["data"]["access_token"]
                return {"Authorization": f"Bearer {token}"}

            member_headers = _login("proj_member", "MemberPass123!")
            outsider_headers = _login("outsider_user", "OutsiderPass123!")

            models_res = client.get(
                "/api/v1/training/models",
                params={"project_id": project_id},
                headers=member_headers,
            )
            assert models_res.status_code == 200, models_res.text
            rf_model = next(
                m for m in models_res.json()["data"]["items"] if m["model_name"] == "random_forest"
            )

            # 1. Outsider gets 403 on GET /compute-targets
            forbidden_res = client.get(
                "/api/v1/training/compute-targets",
                params={
                    "project_id": project_id,
                    "model_id": rf_model["model_id"],
                    "dataset_artifact_id": fe_artifact_id,
                },
                headers=outsider_headers,
            )
            assert forbidden_res.status_code == 403

            # 2. Valid project member gets targets + auto recommendation -> modal (80 rows >= 50 threshold)
            targets_res = client.get(
                "/api/v1/training/compute-targets",
                params={
                    "project_id": project_id,
                    "model_id": rf_model["model_id"],
                    "dataset_artifact_id": fe_artifact_id,
                },
                headers=member_headers,
            )
            assert targets_res.status_code == 200, targets_res.text
            targets_data = targets_res.json()["data"]
            target_ids = [t["target_id"] for t in targets_data["targets"]]
            assert "auto" in target_ids
            assert "local" in target_ids
            assert "modal" in target_ids
            assert targets_data["recommendation"]["resolved_target"] == "modal"

            # 3. POST /runs with compute_target="auto" submits to Modal and returns RUNNING + external_job_id
            run_res = client.post(
                "/api/v1/training/runs",
                json={
                    "model_id": rf_model["model_id"],
                    "dataset_artifact_id": fe_artifact_id,
                    "project_id": project_id,
                    "compute_target": "auto",
                    "run_name": "remote-auto-run",
                },
                headers=member_headers,
            )
            assert run_res.status_code == 201, run_res.text
            run_data = run_res.json()["data"]
            assert run_data["status"] == "RUNNING"
            assert run_data["compute_target"] == "modal"
            assert run_data["external_job_id"] == "fc-server-1"
            assert run_data["compute_metadata"]["resolved_target"] == "modal"

            # 4. GET /runs/{run_id} is pure read (does not poll provider) until RemoteTrainingPoller syncs
            pre_poll_res = client.get(
                f"/api/v1/training/runs/{run_data['run_id']}",
                params={"project_id": project_id},
                headers=member_headers,
            )
            assert pre_poll_res.status_code == 200, pre_poll_res.text
            assert pre_poll_res.json()["data"]["status"] == "RUNNING"
            assert fake_provider.poll_calls == []

            from usfds_server.services.remote_poller import RemoteTrainingPoller

            poller = RemoteTrainingPoller(
                session_factory_getter=lambda: dependencies._session_factory,
                provider_registry_getter=lambda: fake_registry,
                interval_seconds=1.0,
            )
            assert poller.poll_once() == 1
            assert fake_provider.poll_calls == ["fc-server-1"]

            # 5. GET /runs/{run_id} reads COMPLETED + attached version_id from DB
            detail_res = client.get(
                f"/api/v1/training/runs/{run_data['run_id']}",
                params={"project_id": project_id},
                headers=member_headers,
            )
            assert detail_res.status_code == 200, detail_res.text
            detail_data = detail_res.json()["data"]
            assert detail_data["status"] == "COMPLETED"
            assert detail_data["version_id"] is not None
            assert detail_data["f1_score"] == 0.88
    finally:
        app.dependency_overrides.pop(get_remote_provider_registry, None)


def test_get_training_run_is_pure_read_and_does_not_poll_remote_provider(client, monkeypatch):
    """GET /runs/{run_id} must be pure-read so RemoteTrainingPoller stays single-writer without race conditions."""
    from usfds_core.domain.entities.enums import ExecutionType, TrainingRunStatus
    from usfds_core.domain.entities.model import Model, TrainingRun
    from usfds_core.domain.entities.system import Project
    from usfds_core.domain.schemas.training_payload import (
        RemoteJobStatus,
        RemoteTrainingJobSpec,
        TrainingRunResult,
    )
    from usfds_core.services.training.providers.base_provider import (
        IRemoteComputeProvider,
        RemoteProviderRegistry,
    )
    from usfds_infra.database import (
        SqliteModelRepository,
        SqliteModelVersionRepository,
        SqliteProjectRepository,
        SqliteTrainingRunRepository,
        SqlUserRepository,
        session_scope,
    )
    from usfds_server.config import settings as server_settings
    from usfds_server.providers.training import get_remote_provider_registry

    project_id = uuid4()
    model_id = uuid4()
    run_id = uuid4()
    poll_calls: list[str] = []

    class _CountingProvider(IRemoteComputeProvider):
        @property
        def provider_id(self) -> str:
            return "modal"

        @property
        def display_name(self) -> str:
            return "Modal Serverless"

        def is_available(self):
            return True, None

        def submit(self, job_spec: RemoteTrainingJobSpec) -> str:
            return "sb-1"

        def poll(self, external_job_id: str, timeout_seconds: float = 5.0) -> RemoteJobStatus:
            poll_calls.append(external_job_id)
            return RemoteJobStatus(
                state="COMPLETED",
                result=TrainingRunResult(
                    run_id=run_id,
                    is_success=True,
                    metrics={"accuracy": 0.93, "f1_score": 0.91},
                    artifact_uri=f"models/{model_id}/runs/{run_id}/model.joblib",
                    checksum_sha256="deadbeef",
                    framework="scikit-learn",
                    duration_seconds=9,
                ),
            )

    fake_registry = RemoteProviderRegistry()
    fake_registry.register(_CountingProvider())

    monkeypatch.setattr(server_settings, "auth_mode", "local_auto")
    monkeypatch.setattr(server_settings, "remote_poller_enabled", False)

    app.dependency_overrides[get_remote_provider_registry] = lambda: fake_registry
    try:
        with TestClient(app) as tc:
            with session_scope(dependencies._session_factory) as session:
                admin = SqlUserRepository(session).get_by_username("admin")
                assert admin is not None
                SqliteProjectRepository(session).save(
                    Project(project_id=project_id, user_id=admin.user_id, project_name="PureReadProj")
                )
                SqliteModelRepository(session).save(
                    Model(
                        model_id=model_id,
                        project_id=project_id,
                        user_id=admin.user_id,
                        model_name="random_forest",
                        execution_type=ExecutionType.BUILTIN,
                    )
                )
                SqliteTrainingRunRepository(session).save(
                    TrainingRun(
                        run_id=run_id,
                        project_id=project_id,
                        user_id=admin.user_id,
                        model_id=model_id,
                        run_name="modal-sb-run",
                        status=TrainingRunStatus.RUNNING,
                        compute_target="modal",
                        external_job_id="sb-1",
                        compute_metadata={"provider": "modal", "resolved_target": "modal"},
                        created_by="admin",
                    )
                )

            res = tc.get(
                f"/api/v1/training/runs/{run_id}",
                params={"project_id": str(project_id)},
            )
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            assert data["status"] == "RUNNING"
            assert data["version_id"] is None
            assert poll_calls == []

            with session_scope(dependencies._session_factory) as session:
                versions = SqliteModelVersionRepository(session).list_by_model(
                    model_id, project_id=project_id
                )
                assert versions == []
    finally:
        app.dependency_overrides.pop(get_remote_provider_registry, None)





def test_seed_registers_full_builtin_catalog_idempotently(server_settings):
    """ISS-068: seeding reads the single built-in catalog, keeps legacy UUIDs and never duplicates."""
    from usfds_core.services.training.models.builtin_catalog import BUILTIN_MODEL_CATALOG

    with TestClient(app) as client:
        dependencies.seed_builtin_models(dependencies._session_factory)
        _, project_id = _seed_feature_engineered_artifact(settings.storage_dir)

        res = client.get("/api/v1/training/models", params={"project_id": project_id})

        assert res.status_code == 200, res.text
        builtins = {m["model_name"]: m for m in res.json()["data"]["items"] if m["execution_type"] == "BUILTIN"}
        assert sorted(builtins) == sorted(spec.model_name for spec in BUILTIN_MODEL_CATALOG)
        assert len(builtins) == 7
        assert builtins["random_forest"]["model_id"] == str(dependencies.BUILTIN_RANDOM_FOREST_ID)
        assert builtins["xgboost"]["model_id"] == str(dependencies.BUILTIN_XGBOOST_ID)
        for spec in BUILTIN_MODEL_CATALOG:
            assert builtins[spec.model_name]["model_id"] == str(spec.model_id)
            assert builtins[spec.model_name]["project_id"] is None


def test_train_ffnn_builtin_via_api_completes(server_settings):
    """ISS-068: a deep built-in trains end to end through the API and yields a CANDIDATE version."""
    pytest.importorskip("torch")
    with TestClient(app) as client:
        fe_artifact_id, project_id = _seed_feature_engineered_artifact(settings.storage_dir)
        models = client.get("/api/v1/training/models", params={"project_id": project_id}).json()["data"]["items"]
        ffnn = next(m for m in models if m["model_name"] == "ffnn")

        res_run = client.post(
            "/api/v1/training/runs",
            json={
                "project_id": project_id,
                "model_id": ffnn["model_id"],
                "dataset_artifact_id": fe_artifact_id,
                "hyperparameters": {"epochs": 2, "batch_size": 16},
                "run_name": "api-builtin-ffnn-run",
            },
        )

        assert res_run.status_code == 201, res_run.text
        run_data = res_run.json()["data"]
        assert run_data["status"] == "COMPLETED", run_data
        assert run_data["version_id"] is not None
        res_version = client.get(f"/api/v1/training/versions/{run_data['version_id']}", params={"project_id": project_id})
        assert res_version.status_code == 200
        assert res_version.json()["data"]["status"] == "CANDIDATE"
        assert res_version.json()["data"]["artifact_uri"].endswith("model.joblib")


def test_training_api_persists_preprocessing_and_guards_columns_endpoint(server_settings):
    """ISS-077 / INV-002: API exposes capabilities, persists preprocessing_config + selected_features, rejects invalid resampling, and guards artifact columns."""
    with TestClient(app) as client:
        fe_artifact_id, project_id = _seed_feature_engineered_artifact(settings.storage_dir)
        _, other_project_id = _seed_feature_engineered_artifact(settings.storage_dir)

        # 1. Models endpoint enriches training_capabilities, default_preprocessing_config, and ui_group schema
        models_res = client.get("/api/v1/training/models", params={"project_id": project_id})
        assert models_res.status_code == 200, models_res.text
        models = {m["model_name"]: m for m in models_res.json()["data"]["items"]}
        assert models["xgboost"]["training_capabilities"]["supports_resampling"] is True
        assert models["xgboost"]["default_preprocessing_config"]["scaler"] == "none"
        assert models["gnn_temporal"]["training_capabilities"]["supports_resampling"] is False
        assert models["random_forest"]["hyperparameter_schema"]["properties"]["min_samples_split"]["ui_group"] == "advanced"

        # 2. Columns endpoint returns selectable ML columns and enforces project isolation (INV-002)
        cols_res = client.get(
            f"/api/v1/training/artifacts/{fe_artifact_id}/columns",
            params={"project_id": project_id},
        )
        assert cols_res.status_code == 200, cols_res.text
        cols_data = cols_res.json()["data"]
        col_map = {c["name"]: c for c in cols_data["columns"]}
        assert "amount" in col_map
        assert "velocity_1h" in col_map
        assert "merchant_cat" in col_map
        assert col_map["amount"]["is_selectable"] is True
        assert col_map["label"]["is_selectable"] is False

        cross_res = client.get(
            f"/api/v1/training/artifacts/{fe_artifact_id}/columns",
            params={"project_id": other_project_id},
        )
        assert cross_res.status_code == 404

        # 3. Sequence/graph model rejects resampling with HTTP 400
        bad_res = client.post(
            "/api/v1/training/runs",
            json={
                "project_id": project_id,
                "model_id": models["gnn_temporal"]["model_id"],
                "dataset_artifact_id": fe_artifact_id,
                "preprocessing_config": {"resampling": {"method": "smote"}},
            },
        )
        assert bad_res.status_code == 400

        # 4. Valid run persists preprocessing_config and selected_features and returns them on POST & GET
        prep_payload = {
            "imputation": {"numeric_strategy": "mean", "categorical_strategy": "most_frequent"},
            "outlier_clipping": {"enabled": True, "lower_percentile": 0.05, "upper_percentile": 0.95},
            "scaler": "robust",
            "categorical_encoder": "ordinal",
            "dim_reduction": {"method": "none"},
            "resampling": {"method": "smote", "random_state": 42},
            "validation": {"val_ratio": 0.2, "early_stopping_patience": 3},
        }
        selected = ["amount", "velocity_1h", "merchant_cat"]
        run_res = client.post(
            "/api/v1/training/runs",
            json={
                "project_id": project_id,
                "model_id": models["xgboost"]["model_id"],
                "dataset_artifact_id": fe_artifact_id,
                "hyperparameters": {"n_estimators": 20, "max_depth": 3},
                "preprocessing_config": prep_payload,
                "selected_features": selected,
                "run_name": "api-prep-xgb-run",
            },
        )
        assert run_res.status_code == 201, run_res.text
        run_data = run_res.json()["data"]
        assert run_data["status"] == "COMPLETED", run_data
        assert run_data["preprocessing_config"]["scaler"] == "robust"
        assert run_data["preprocessing_config"]["resampling"]["method"] == "smote"
        assert run_data["selected_features"] == selected

        get_res = client.get(
            f"/api/v1/training/runs/{run_data['run_id']}",
            params={"project_id": project_id},
        )
        assert get_res.status_code == 200
        assert get_res.json()["data"]["preprocessing_config"]["scaler"] == "robust"
        assert get_res.json()["data"]["selected_features"] == selected


def test_compare_training_runs_happy_path_and_cross_artifact_flag(server_settings):
    """ISS-078: POST /api/v1/training/runs/compare returns ordered runs and detects cross-artifact mixing."""
    from uuid import UUID
    from usfds_core.domain.entities.enums import TrainingRunStatus
    from usfds_core.domain.entities.model import ModelVersion, TrainingRun
    from usfds_infra.database import (
        SqliteModelVersionRepository,
        SqliteTrainingRunRepository,
        SqlUserRepository,
    )

    with TestClient(app) as client:
        art_a_id, project_id = _seed_feature_engineered_artifact(settings.storage_dir, dataset_name="fe_ds_a")
        art_b_id, _ = _seed_feature_engineered_artifact(settings.storage_dir, project_id=project_id, dataset_name="fe_ds_b")

        models_res = client.get("/api/v1/training/models", params={"project_id": project_id})
        models = {m["model_name"]: m for m in models_res.json()["data"]["items"]}
        xgb_id = UUID(models["xgboost"]["model_id"])
        rf_id = UUID(models["random_forest"]["model_id"])
        proj_uuid = UUID(project_id)

        session = dependencies._session_factory()
        try:
            admin_id = SqlUserRepository(session).get_by_username("admin").user_id
            run_repo = SqliteTrainingRunRepository(session)
            ver_repo = SqliteModelVersionRepository(session)

            r1_id, r2_id, r3_id = uuid4(), uuid4(), uuid4()
            v1 = ModelVersion(
                model_id=xgb_id,
                project_id=proj_uuid,
                user_id=admin_id,
                run_id=r1_id,
                semver="1.0.0",
                artifact_uri="models/xgb/v1.joblib",
                framework="xgboost",
                decision_threshold=0.45,
            )
            run_repo.save(
                TrainingRun(
                    run_id=r1_id,
                    project_id=proj_uuid,
                    user_id=admin_id,
                    model_id=xgb_id,
                    version_id=v1.version_id,
                    run_name="xgb-smote-run",
                    status=TrainingRunStatus.COMPLETED,
                    default_threshold=0.5,
                    recommended_threshold=0.45,
                    hyperparameters={"n_estimators": 100},
                    preprocessing_config={"scaler": "none", "resampling": {"method": "smote"}},
                    selected_features=["amount", "velocity_1h"],
                    custom_metrics={"pr_auc": 0.85, "roc_auc": 0.94, "best_mcc": 0.72},
                    duration_seconds=12,
                )
            )
            ver_repo.save(v1)
            run_repo.link_dataset(run_id=r1_id, dataset_artifact_id=UUID(art_a_id))

            run_repo.save(
                TrainingRun(
                    run_id=r2_id,
                    project_id=proj_uuid,
                    user_id=admin_id,
                    model_id=rf_id,
                    run_name="rf-baseline-run",
                    status=TrainingRunStatus.COMPLETED,
                    hyperparameters={"n_estimators": 200},
                    preprocessing_config={"scaler": "none", "resampling": {"method": "none"}},
                    custom_metrics={"pr_auc": 0.78, "roc_auc": 0.91, "best_mcc": 0.65},
                    duration_seconds=8,
                )
            )
            run_repo.link_dataset(run_id=r2_id, dataset_artifact_id=UUID(art_a_id))

            run_repo.save(
                TrainingRun(
                    run_id=r3_id,
                    project_id=proj_uuid,
                    user_id=admin_id,
                    model_id=xgb_id,
                    run_name="xgb-other-artifact-run",
                    status=TrainingRunStatus.COMPLETED,
                    hyperparameters={"n_estimators": 150},
                    custom_metrics={"pr_auc": 0.88, "roc_auc": 0.96},
                    duration_seconds=15,
                )
            )
            run_repo.link_dataset(run_id=r3_id, dataset_artifact_id=UUID(art_b_id))
            session.commit()
        finally:
            session.close()

        # 1. Mixed artifacts -> same_dataset_artifact=False, order preserved
        mixed_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": project_id, "run_ids": [str(r2_id), str(r1_id), str(r3_id)]},
        )
        assert mixed_res.status_code == 200, mixed_res.text
        data = mixed_res.json()["data"]
        assert data["same_dataset_artifact"] is False
        assert [item["run_id"] for item in data["runs"]] == [str(r2_id), str(r1_id), str(r3_id)]
        assert len(data["dataset_artifacts_summary"]) == 2
        assert data["runs"][1]["version_semver"] == "1.0.0"
        assert data["runs"][1]["preprocessing_config"]["resampling"]["method"] == "smote"
        assert data["runs"][1]["selected_features"] == ["amount", "velocity_1h"]
        assert data["runs"][1]["model_name"] == "xgboost"

        # 2. Same artifact pair -> same_dataset_artifact=True
        same_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": project_id, "run_ids": [str(r1_id), str(r2_id)]},
        )
        assert same_res.status_code == 200, same_res.text
        same_data = same_res.json()["data"]
        assert same_data["same_dataset_artifact"] is True
        assert len(same_data["dataset_artifacts_summary"]) == 1
        assert art_a_id in same_data["dataset_artifacts_summary"]


def test_compare_training_runs_enforces_project_own_and_status_guards(server_settings, monkeypatch):
    """ISS-078 / INV-002 / INV-003: Compare rejects <2 / >8 / non-COMPLETED runs and hides cross-project or non-OWN runs as 404."""
    from uuid import UUID
    from usfds_core.domain.entities.enums import TrainingRunStatus
    from usfds_core.domain.entities.model import TrainingRun
    from usfds_infra.database import SqliteTrainingRunRepository, SqlUserRepository

    monkeypatch.setattr(server_settings, "auth_mode", "required")
    monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
    monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

    with TestClient(app) as client:
        admin_token = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "AdminPass123!"},
        ).json()["data"]["access_token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        own_role_res = client.post(
            "/api/v1/rbac/roles",
            json={"name": "cmp_own_reader", "display_name": "Compare Own Reader", "scope": "PROJECT"},
            headers=admin_headers,
        )
        assert own_role_res.status_code == 201, own_role_res.text
        own_role_id = own_role_res.json()["data"]["role_id"]
        perm_res = client.put(
            f"/api/v1/rbac/roles/{own_role_id}/permissions",
            json={"grants": [
                {"permission_code": "project:read", "grant_scope": "PROJECT"},
                {"permission_code": "training:read", "grant_scope": "OWN"},
            ]},
            headers=admin_headers,
        )
        assert perm_res.status_code == 200, perm_res.text

        u1_res = client.post(
            "/api/v1/users",
            json={"username": "cmp_u1", "password": "UserOne123!", "email": "cmpu1@usfds.local", "full_name": "Cmp U1", "system_roles": ["system_member"]},
            headers=admin_headers,
        )
        assert u1_res.status_code == 201, u1_res.text
        u1_id = UUID(u1_res.json()["data"]["user_id"])

        u2_res = client.post(
            "/api/v1/users",
            json={"username": "cmp_u2", "password": "UserTwo123!", "email": "cmpu2@usfds.local", "full_name": "Cmp U2", "system_roles": ["system_member"]},
            headers=admin_headers,
        )
        assert u2_res.status_code == 201, u2_res.text
        u2_id = UUID(u2_res.json()["data"]["user_id"])

        proj_a_res = client.post("/api/v1/projects", json={"project_name": "Compare Proj A"}, headers=admin_headers)
        assert proj_a_res.status_code == 201, proj_a_res.text
        proj_a = proj_a_res.json()["data"]["project_id"]

        proj_b_res = client.post("/api/v1/projects", json={"project_name": "Compare Proj B"}, headers=admin_headers)
        assert proj_b_res.status_code == 201, proj_b_res.text
        proj_b = proj_b_res.json()["data"]["project_id"]

        m1_res = client.post(
            f"/api/v1/projects/{proj_a}/members",
            json={"user_id": str(u1_id), "role_id": own_role_id},
            headers=admin_headers,
        )
        assert m1_res.status_code in (200, 201), m1_res.text
        m2_res = client.post(
            f"/api/v1/projects/{proj_a}/members",
            json={"user_id": str(u2_id), "role_id": own_role_id},
            headers=admin_headers,
        )
        assert m2_res.status_code in (200, 201), m2_res.text

        models_res = client.get("/api/v1/training/models", params={"project_id": proj_a}, headers=admin_headers)
        xgb_id = UUID(next(m["model_id"] for m in models_res.json()["data"]["items"] if m["model_name"] == "xgboost"))

        session = dependencies._session_factory()
        try:
            admin_id = SqlUserRepository(session).get_by_username("admin").user_id
            run_repo = SqliteTrainingRunRepository(session)

            u1_run1, u1_run2, u2_run, failed_run, other_proj_run = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
            for rid, pid, uid, st in [
                (u1_run1, UUID(proj_a), u1_id, TrainingRunStatus.COMPLETED),
                (u1_run2, UUID(proj_a), u1_id, TrainingRunStatus.COMPLETED),
                (u2_run, UUID(proj_a), u2_id, TrainingRunStatus.COMPLETED),
                (failed_run, UUID(proj_a), u1_id, TrainingRunStatus.FAILED),
                (other_proj_run, UUID(proj_b), admin_id, TrainingRunStatus.COMPLETED),
            ]:
                run_repo.save(
                    TrainingRun(
                        run_id=rid,
                        project_id=pid,
                        user_id=uid,
                        model_id=xgb_id,
                        run_name=f"run-{rid.hex[:6]}",
                        status=st,
                        custom_metrics={"pr_auc": 0.8},
                    )
                )
            session.commit()
        finally:
            session.close()

        u1_token = client.post(
            "/api/v1/auth/login",
            json={"username": "cmp_u1", "password": "UserOne123!"},
        ).json()["data"]["access_token"]
        u1_headers = {"Authorization": f"Bearer {u1_token}"}

        # 0. Unauthenticated -> 401
        unauth_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": proj_a, "run_ids": [str(u1_run1), str(u1_run2)]},
        )
        assert unauth_res.status_code == 401

        # 0b. Forbidden on project without membership / training:read -> 403
        no_perm_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": proj_b, "run_ids": [str(other_proj_run), str(u1_run1)]},
            headers=u1_headers,
        )
        assert no_perm_res.status_code == 403

        # 1. Duplicate collapse -> <2 runs -> 422
        dup_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": proj_a, "run_ids": [str(u1_run1), str(u1_run1)]},
            headers=u1_headers,
        )
        assert dup_res.status_code == 422

        # 2. >8 runs -> 422
        too_many_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": proj_a, "run_ids": [str(uuid4()) for _ in range(9)]},
            headers=u1_headers,
        )
        assert too_many_res.status_code == 422

        # 3. FAILED run -> 400
        failed_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": proj_a, "run_ids": [str(u1_run1), str(failed_run)]},
            headers=u1_headers,
        )
        assert failed_res.status_code == 400

        # 4. Cross-project run -> 404 even when paired before/after a FAILED run (INV-002)
        cross_proj_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": proj_a, "run_ids": [str(failed_run), str(other_proj_run)]},
            headers=admin_headers,
        )
        assert cross_proj_res.status_code == 404

        # 5. GrantScope.OWN -> other user's run in same project -> 404 (INV-003)
        own_denied_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": proj_a, "run_ids": [str(u1_run1), str(u2_run)]},
            headers=u1_headers,
        )
        assert own_denied_res.status_code == 404

        # 6. GrantScope.OWN -> own two COMPLETED runs -> 200
        own_ok_res = client.post(
            "/api/v1/training/runs/compare",
            json={"project_id": proj_a, "run_ids": [str(u1_run1), str(u1_run2)]},
            headers=u1_headers,
        )
        assert own_ok_res.status_code == 200, own_ok_res.text
        assert [r["run_id"] for r in own_ok_res.json()["data"]["runs"]] == [str(u1_run1), str(u1_run2)]


def _seed_remote_fe_project(client, monkeypatch, server_settings, fake_storage):
    """Helper to seed a project, member, builtin RF model, and FEATURE_ENGINEERED artifact for remote compute tests."""
    import io
    import pandas as pd
    from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
    from usfds_core.domain.entities.enums import PipelineStage
    from usfds_infra.database import SqliteDatasetArtifactRepository, SqliteDatasetRepository, session_scope
    from uuid import UUID
    from usfds_server import dependencies
    from usfds_server.api import app

    monkeypatch.setattr(server_settings, "auth_mode", "required")
    monkeypatch.setattr(server_settings, "auto_compute_row_threshold", 10)
    monkeypatch.setattr(dependencies, "_storage", fake_storage)
    tok_res = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    assert tok_res.status_code == 200, tok_res.text
    admin_headers = {"Authorization": f"Bearer {tok_res.json()['data']['access_token']}"}
    proj_res = client.post(
        "/api/v1/projects",
        json={"project_name": "RemoteAsyncTestProj"},
        headers=admin_headers,
    )
    assert proj_res.status_code in (200, 201), proj_res.text
    project_id = proj_res.json()["data"]["project_id"]

    models_res = client.get("/api/v1/training/models", params={"project_id": project_id}, headers=admin_headers)
    assert models_res.status_code == 200, models_res.text
    rf_model = next(m for m in models_res.json()["data"]["items"] if m["model_name"] == "random_forest")

    df = pd.DataFrame({
        "event_id": [f"E{i}" for i in range(20)],
        "user_id": [f"U{i % 5}" for i in range(20)],
        "amount": [10.0 + i for i in range(20)],
        "timestamp": ["2026-10-01 00:00:00"] * 20,
        "is_fraud": [1 if i % 4 == 0 else 0 for i in range(20)],
    })
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    train_path = f"datasets/{project_id}/fe/train.parquet"
    fake_storage.save_bytes(train_path, buf.getvalue())

    with session_scope(dependencies._session_factory) as session:
        from usfds_infra.database import SqlUserRepository
        admin = SqlUserRepository(session).get_by_username("admin")
        assert admin is not None
        ds = SqliteDatasetRepository(session).save(
            Dataset(
                project_id=UUID(project_id),
                user_id=admin.user_id,
                dataset_name="fe-ds",
            )
        )
        art = SqliteDatasetArtifactRepository(session).save(
            DatasetArtifact(
                dataset_id=ds.dataset_id,
                pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
                storage_path=train_path,
                output_paths={"train": train_path},
                row_count=20,
                created_by="admin",
            )
        )
        fe_artifact_id = str(art.artifact_id)
    return app, admin_headers, project_id, rf_model["model_id"], fe_artifact_id


def test_start_remote_training_run_returns_201_pending_without_blocking_on_submit(
    client,
    server_settings,
    monkeypatch,
):
    """ISS-085: When remote_poller_enabled=True, POST /runs returns 201 PENDING immediately without calling provider.submit()."""
    from usfds_core.domain.schemas.training_payload import RemoteJobStatus, RemoteTrainingJobSpec
    from usfds_core.services.training.providers.base_provider import IRemoteComputeProvider, RemoteProviderRegistry
    from usfds_core.storage.in_memory_storage import InMemoryFileStorage
    from usfds_server.providers.training import get_remote_provider_registry

    class _PresignedMemStorage(InMemoryFileStorage):
        def generate_presigned_download_url(self, path: str, expires_in: int = 3600) -> str:
            return f"https://storage.example.com/get/{path}"

        def generate_presigned_upload_url(self, path: str, expires_in: int = 3600) -> str:
            return f"https://storage.example.com/put/{path}"

    submit_calls: list[str] = []

    class _SlowSubmitProvider(IRemoteComputeProvider):
        @property
        def provider_id(self) -> str:
            return "modal"

        @property
        def display_name(self) -> str:
            return "Modal Serverless"

        def is_available(self):
            return True, None

        def submit(self, job_spec: RemoteTrainingJobSpec) -> str:
            submit_calls.append(str(job_spec.payload.run_id))
            return "sb-never-called-inline"

        def poll(self, external_job_id: str, timeout_seconds: float = 5.0) -> RemoteJobStatus:
            return RemoteJobStatus(state="RUNNING")

    monkeypatch.setattr(server_settings, "remote_poller_enabled", True)
    fake_storage = _PresignedMemStorage()
    app, headers, project_id, model_id, fe_artifact_id = _seed_remote_fe_project(
        client, monkeypatch, server_settings, fake_storage
    )
    registry = RemoteProviderRegistry()
    registry.register(_SlowSubmitProvider())
    app.dependency_overrides[get_remote_provider_registry] = lambda: registry
    try:
        res = client.post(
            "/api/v1/training/runs",
            json={
                "model_id": model_id,
                "dataset_artifact_id": fe_artifact_id,
                "project_id": project_id,
                "compute_target": "modal",
                "run_name": "async-remote-run",
            },
            headers=headers,
        )
        assert res.status_code == 201, res.text
        data = res.json()["data"]
        assert data["status"] == "PENDING"
        assert data["external_job_id"] is None
        assert data["compute_target"] == "modal"
        assert data["compute_metadata"]["submission_state"] == "QUEUED"
        assert data["compute_metadata"]["spec_storage_path"].endswith("remote_job_spec.json")
        assert submit_calls == []
    finally:
        app.dependency_overrides.pop(get_remote_provider_registry, None)


def test_training_router_returns_400_on_remote_provider_error_in_sync_mode(
    client,
    server_settings,
    monkeypatch,
):
    """ISS-085 / ISS-086: When remote_poller_enabled=False, RemoteComputeProviderError returns HTTP 400 and marks run FAILED."""
    from usfds_core.domain.exceptions import RemoteComputeProviderError
    from usfds_core.domain.schemas.training_payload import RemoteJobStatus, RemoteTrainingJobSpec
    from usfds_core.services.training.providers.base_provider import IRemoteComputeProvider, RemoteProviderRegistry
    from usfds_core.storage.in_memory_storage import InMemoryFileStorage
    from usfds_server.providers.training import get_remote_provider_registry

    class _PresignedMemStorage(InMemoryFileStorage):
        def generate_presigned_download_url(self, path: str, expires_in: int = 3600) -> str:
            return f"https://storage.example.com/get/{path}"

        def generate_presigned_upload_url(self, path: str, expires_in: int = 3600) -> str:
            return f"https://storage.example.com/put/{path}"

    class _FailingProvider(IRemoteComputeProvider):
        @property
        def provider_id(self) -> str:
            return "modal"

        @property
        def display_name(self) -> str:
            return "Modal Serverless"

        def is_available(self):
            return True, None

        def submit(self, job_spec: RemoteTrainingJobSpec) -> str:
            raise RemoteComputeProviderError("GPU Modal không khả dụng do hạn mức thanh toán.")

        def poll(self, external_job_id: str, timeout_seconds: float = 5.0) -> RemoteJobStatus:
            return RemoteJobStatus(state="FAILED")

    monkeypatch.setattr(server_settings, "remote_poller_enabled", False)
    fake_storage = _PresignedMemStorage()
    app, headers, project_id, model_id, fe_artifact_id = _seed_remote_fe_project(
        client, monkeypatch, server_settings, fake_storage
    )
    registry = RemoteProviderRegistry()
    registry.register(_FailingProvider())
    app.dependency_overrides[get_remote_provider_registry] = lambda: registry
    try:
        res = client.post(
            "/api/v1/training/runs",
            json={
                "model_id": model_id,
                "dataset_artifact_id": fe_artifact_id,
                "project_id": project_id,
                "compute_target": "modal",
                "run_name": "sync-gpu-fail-run",
            },
            headers=headers,
        )
        assert res.status_code == 400, res.text
        assert "thanh toán" in res.text

        runs_res = client.get("/api/v1/training/runs", params={"project_id": project_id}, headers=headers)
        assert runs_res.status_code == 200
        failed_runs = [r for r in runs_res.json()["data"]["items"] if r["run_name"] == "sync-gpu-fail-run"]
        assert len(failed_runs) == 1
        assert failed_runs[0]["status"] == "FAILED"
        assert "thanh toán" in (failed_runs[0]["error_message"] or "")
    finally:
        app.dependency_overrides.pop(get_remote_provider_registry, None)

