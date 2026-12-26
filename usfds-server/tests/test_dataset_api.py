import io
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4
from fastapi.testclient import TestClient
import pandas as pd
import pytest

from usfds_core.domain.schemas.preprocessing_config import SupportedTimeFormat
from usfds_server.api import app
from usfds_server.config import settings


# DEPRECATED [26-11-14]: replaced by the autouse `server_settings` fixture in tests/conftest.py (ISS-025).
# @pytest.fixture(autouse=True)
# def temporary_environment():
#     temp_dir = tempfile.mkdtemp(prefix="usfds_server_test_")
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


def test_end_to_end_data_management_pipeline():
    with TestClient(app) as client:
        proj_res = client.post("/api/v1/projects", json={"project_name": "DS Pipeline Project"})
        assert proj_res.status_code == 201
        project_id = proj_res.json()["data"]["project_id"]
        user_id = proj_res.json()["data"]["user_id"]

        # -------------------------------------------------------------
        # 1. Import raw dataset from local file path (Entry point)
        # -------------------------------------------------------------
        raw_df = pd.DataFrame({
            "TransactionID": [f"TX_{i:04d}" for i in range(50)],
            "TxTime": [f"2024-01-01 10:{i:02d}:00" for i in range(50)],
            "TxAmount": [10.5 + (i * 2.5) for i in range(50)],
            "AccountNo": [f"ACC_{i % 5}" for i in range(50)],
            "IsFraud": [0] * 45 + [1] * 5,
            "DeviceType": ["MOBILE"] * 30 + ["WEB"] * 20,
            "Notes": ["some notes"] * 50,  # Unused column
        })
        temp_csv_file = Path(settings.storage_dir) / "source_input.csv"
        temp_csv_file.parent.mkdir(parents=True, exist_ok=True)
        raw_df.to_csv(temp_csv_file, index=False)

        import_payload = {
            "file_path": str(temp_csv_file),
            "dataset_name": "credit_card_fraud",
            "display_name": "Credit Card Fraud 2024",
            "description": "Historical fraud dataset for model training",
            "project_id": project_id,
            "user_id": user_id,
            "contains_pii": True,
            "data_classification": "CONFIDENTIAL",
        }
        res_import = client.post("/api/v1/datasets/import", json=import_payload)
        assert res_import.status_code == 201, res_import.text
        envelope_import = res_import.json()
        assert envelope_import["success"] is True
        assert envelope_import["statusCode"] == 201
        data_import = envelope_import["data"]
        dataset_info = data_import["dataset"]
        dataset_id = dataset_info["dataset_id"]
        assert dataset_info["dataset_name"] == "credit_card_fraud"
        assert dataset_info["display_name"] == "Credit Card Fraud 2024"
        assert len(data_import["artifacts"]) == 1
        raw_art = data_import["artifacts"][0]
        assert raw_art["pipeline_stage"] == "RAW"
        assert raw_art["row_count"] == 50
        assert raw_art["column_count"] == 7
        raw_artifact_id = raw_art["artifact_id"]

        # Check duplicate name error (returns envelope with success=False)
        res_dup = client.post("/api/v1/datasets/import", json=import_payload)
        assert res_dup.status_code >= 400
        assert res_dup.json()["success"] is False

        # List datasets
        res_list = client.get(f"/api/v1/datasets?project_id={project_id}")
        assert res_list.status_code == 200
        list_envelope = res_list.json()
        assert list_envelope["success"] is True
        assert len(list_envelope["data"]["items"]) == 1

        # -------------------------------------------------------------
        # 3. Retrieve specific artifact details (including profiling & validation report)
        # -------------------------------------------------------------
        res_art = client.get(
            f"/api/v1/datasets/{dataset_id}/artifacts/{raw_artifact_id}",
            params={"project_id": project_id},
        )
        assert res_art.status_code == 200, res_art.text
        art_envelope = res_art.json()
        assert art_envelope["success"] is True
        art_data = art_envelope["data"]
        assert art_data["artifact_id"] == raw_artifact_id
        assert art_data["pipeline_stage"] == "RAW"
        assert art_data["row_count"] == 50
        assert art_data["column_count"] == 7
        assert "profiling" in art_data["validation_report"]
        profiling = art_data["validation_report"]["profiling"]
        assert profiling["row_count"] == 50
        assert profiling["field_count"] == 7
        field_names = [f["name"] for f in profiling["fields"]]
        assert "TransactionID" in field_names

        # -------------------------------------------------------------
        # 4. Map schema to 5 core fields + auto validation
        # -------------------------------------------------------------
        mapping_payload = {
            "event_id_column": "TransactionID",
            "time_column": "TxTime",
            "amount_column": "TxAmount",
            "user_id_column": "AccountNo",
            "target_column": "IsFraud",
            "optional_columns": {"DeviceType": "device_type"},
            "time_format": "auto",
        }
        res_map = client.post(f"/api/v1/datasets/{dataset_id}/schema-mapping", json=mapping_payload)
        assert res_map.status_code == 201, res_map.text
        map_envelope = res_map.json()
        assert map_envelope["success"] is True
        assert map_envelope["statusCode"] == 201
        data_map = map_envelope["data"]
        assert data_map["pipeline_stage"] == "MAPPED"
        assert data_map["column_count"] == 6  # 5 standard + 1 optional
        assert data_map["validation_status"] in ("PASSED", "WARNING")
        assert data_map["quality_score"] is not None
        mapped_artifact_id = data_map["artifact_id"]

        # -------------------------------------------------------------
        # 5. Feature engineering & dataset enrichment
        # -------------------------------------------------------------
        fe_payload = {
            "split": {
                "test_size": 0.2,
                "time_column": "timestamp",
                "target_column": "label",
            },
            "cleansing": {
                "drop_duplicates": True,
            },
            "enable_hour_of_day": True,
            "enable_amount_ratios": True,
            "enable_velocity_features": False,
        }
        res_fe = client.post(f"/api/v1/datasets/{dataset_id}/feature-engineering", json=fe_payload)
        assert res_fe.status_code == 201, res_fe.text
        fe_envelope = res_fe.json()
        assert fe_envelope["success"] is True
        assert fe_envelope["statusCode"] == 201
        data_fe = fe_envelope["data"]
        assert data_fe["pipeline_stage"] == "FEATURE_ENGINEERED"
        fe_artifact_id = data_fe["artifact_id"]

        # -------------------------------------------------------------
        # View data lineage inside GET dataset by id
        # -------------------------------------------------------------
        res_get = client.get(f"/api/v1/datasets/{dataset_id}", params={"project_id": project_id})
        assert res_get.status_code == 200, res_get.text
        get_envelope = res_get.json()
        assert get_envelope["success"] is True
        dataset_data = get_envelope["data"]
        assert "lineage" in dataset_data
        lineage_data = dataset_data["lineage"]
        assert len(lineage_data["nodes"]) == 3  # RAW -> MAPPED -> FEATURE_ENGINEERED
        assert len(lineage_data["edges"]) == 2

        # -------------------------------------------------------------
        # Export normalized dataset (raw binary ZIP, not enveloped)
        # -------------------------------------------------------------
        export_payload = {
            "include_train": True,
            "include_test": True,
            "include_pipeline": True,
            "include_schema": True,
            "file_format": "parquet",
        }
        res_export = client.post(
            f"/api/v1/datasets/{dataset_id}/artifacts/{fe_artifact_id}/export",
            json=export_payload,
        )
        assert res_export.status_code == 200, res_export.text
        assert res_export.headers["content-type"] == "application/zip"
        assert len(res_export.content) > 0

        # -------------------------------------------------------------
        #  Archive dataset (ISS-065: archive-only lifecycle)
        # -------------------------------------------------------------
        res_arch = client.post(f"/api/v1/datasets/{dataset_id}/archive", params={"project_id": project_id})
        assert res_arch.status_code == 200
        assert res_arch.json()["success"] is True
        assert res_arch.json()["data"]["status"] == "ARCHIVED"
        assert res_arch.json()["data"]["archived_at"] is not None

        res_check = client.get(f"/api/v1/datasets/{dataset_id}", params={"project_id": project_id})
        assert res_check.status_code == 200
        assert res_check.json()["data"]["dataset"]["status"] == "ARCHIVED"


def test_import_dataset_from_presigned_s3_staging_key_copies_and_cleans_staging(monkeypatch):
    from moto import mock_aws
    from usfds_infra.storage.s3_storage import S3FileStorage
    import usfds_server.dependencies as deps
    from usfds_server.dependencies import SYSTEM_USER_ID

    with mock_aws():
        s3_storage = S3FileStorage(
            bucket="usfds",
            access_key="test",
            secret_key="test",
            region="us-east-1",
        )
        with TestClient(app) as client:
            monkeypatch.setattr(deps, "_storage", s3_storage)

            up_res = client.post(
                "/api/v1/storage/presigned-upload",
                json={"filename": "tx.csv", "purpose": "dataset_raw", "content_type": "text/csv"},
            )
            assert up_res.status_code == 200, up_res.text
            object_key = up_res.json()["data"]["object_key"]
            assert object_key.startswith("uploads/dataset_raw/")

            csv_bytes = (
                "TransactionID,TxTime,TxAmount,AccountNo,IsFraud\n"
                "TX_1,2024-01-01 10:00:00,100.0,ACC_1,0\n"
                "TX_2,2024-01-01 10:05:00,250.0,ACC_2,1\n"
            ).encode("utf-8")
            s3_storage.save_bytes(object_key, csv_bytes)
            assert s3_storage.exists(object_key)

            proj_res = client.post("/api/v1/projects", json={"project_name": "Presigned S3 Proj"})
            assert proj_res.status_code == 201
            res = client.post(
                "/api/v1/datasets/import",
                json={
                    "file_path": object_key,
                    "dataset_name": "presigned_s3_ds",
                    "project_id": proj_res.json()["data"]["project_id"],
                },
            )
            assert res.status_code == 201, res.text
            data = res.json()["data"]
            me_res = client.get("/api/v1/auth/me")
            assert me_res.status_code == 200
            assert data["dataset"]["user_id"] == me_res.json()["data"]["user_id"]
            raw_art = data["artifacts"][0]
            assert raw_art["storage_path"].startswith("datasets/")
            assert s3_storage.exists(raw_art["storage_path"])
            assert not s3_storage.exists(object_key)


def test_s3_storage_mode_rejects_server_local_filesystem_paths(monkeypatch, tmp_path):
    from moto import mock_aws
    from usfds_infra.storage.s3_storage import S3FileStorage
    import usfds_server.dependencies as deps

    local_secret = tmp_path / "secret.csv"
    local_secret.write_text(
        "TransactionID,TxTime,TxAmount,AccountNo,IsFraud\n"
        "TX_1,2024-01-01 10:00:00,100.0,ACC_1,0\n",
        encoding="utf-8",
    )

    with mock_aws():
        s3_storage = S3FileStorage(
            bucket="usfds",
            access_key="test",
            secret_key="test",
            region="us-east-1",
        )
        with TestClient(app) as client:
            monkeypatch.setattr(deps, "_storage", s3_storage)

            res_import = client.post(
                "/api/v1/datasets/import",
                json={
                    "file_path": str(local_secret),
                    "dataset_name": "should_fail_local_read",
                    "project_id": str(uuid4()),
                },
            )
            assert res_import.status_code == 404, res_import.text

            res_detect = client.post(
                "/api/v1/detection/jobs",
                json={
                    "project_id": str(uuid4()),
                    "input_file_path": str(local_secret),
                    "use_rules": True,
                },
            )
            assert res_detect.status_code in (400, 404), res_detect.text


def test_local_storage_mode_imports_from_external_local_filesystem_path(tmp_path):
    external_csv = tmp_path / "external_desktop_file.csv"
    external_csv.write_text(
        "TransactionID,TxTime,TxAmount,AccountNo,IsFraud\n"
        "TX_1,2024-01-01 10:00:00,100.0,ACC_1,0\n"
        "TX_2,2024-01-01 10:05:00,250.0,ACC_2,1\n",
        encoding="utf-8",
    )

    with TestClient(app) as client:
        proj_res = client.post("/api/v1/projects", json={"project_name": "Local Storage Proj"})
        assert proj_res.status_code == 201
        res = client.post(
            "/api/v1/datasets/import",
            json={
                "file_path": str(external_csv),
                "dataset_name": "electron_external_ds",
                "project_id": proj_res.json()["data"]["project_id"],
            },
        )
        assert res.status_code == 201, res.text
        data = res.json()["data"]
        assert data["artifacts"][0]["storage_path"].startswith("datasets/")


def _seed_admin_project(session, project_id=None):
	from usfds_core.domain.entities.system import Project
	from usfds_infra.database import SqliteProjectRepository, SqlUserRepository

	admin_id = SqlUserRepository(session).get_by_username("admin").user_id
	pid = project_id or uuid4()
	SqliteProjectRepository(session).save(
		Project(project_id=pid, user_id=admin_id, project_name=f"proj_{pid.hex[:8]}")
	)
	return admin_id, pid


def test_delete_dataset_removes_artifact_files_from_storage(client, server_session_factory, server_settings):
	"""ISS-017: Deleting a dataset removes artifact files stored outside datasets/{dataset_id}/ as well."""
	from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
	from usfds_core.domain.entities.enums import DataClassification, PipelineStage
	from usfds_infra.database import SqliteDatasetArtifactRepository, SqliteDatasetRepository, session_scope

	dataset_id = uuid4()
	artifact_id = uuid4()
	external_rel_path = f"custom_artifacts/{artifact_id}/mapped.parquet"
	full_file = Path(server_settings.storage_dir) / external_rel_path
	full_file.parent.mkdir(parents=True, exist_ok=True)
	full_file.write_bytes(b"parquet-bytes")

	with session_scope(server_session_factory) as session:
		user_id, project_id = _seed_admin_project(session)
		SqliteDatasetRepository(session).save(
			Dataset(
				dataset_id=dataset_id,
				project_id=project_id,
				user_id=user_id,
				dataset_name="ds_cleanup",
				data_classification=DataClassification.INTERNAL,
			)
		)
		SqliteDatasetArtifactRepository(session).save(
			DatasetArtifact(
				artifact_id=artifact_id,
				dataset_id=dataset_id,
				pipeline_stage=PipelineStage.MAPPED,
				storage_path=external_rel_path,
			)
		)

	res = client.post(f"/api/v1/datasets/{dataset_id}/archive", params={"project_id": str(project_id)})
	assert res.status_code == 200, res.text
	assert res.json()["data"]["status"] == "ARCHIVED"
	assert full_file.exists()


def test_delete_dataset_used_by_active_training_run_returns_409(client, server_session_factory, server_settings):
	"""ISS-003: Deleting a dataset linked to a RUNNING TrainingRun returns 409 Conflict."""
	from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
	from usfds_core.domain.entities.enums import ExecutionType, PipelineStage, TrainingRunStatus
	from usfds_core.domain.entities.model import Model, TrainingRun
	from usfds_infra.database import (
		SqliteDatasetArtifactRepository,
		SqliteDatasetRepository,
		SqliteModelRepository,
		SqliteTrainingRunRepository,
		session_scope,
	)

	dataset_id = uuid4()
	artifact_id = uuid4()
	rel_path = f"datasets/{dataset_id}/raw/data.csv"
	full_file = Path(server_settings.storage_dir) / rel_path
	full_file.parent.mkdir(parents=True, exist_ok=True)
	full_file.write_text("a,b\n1,2\n", encoding="utf-8")

	with session_scope(server_session_factory) as session:
		user_id, project_id = _seed_admin_project(session)
		SqliteDatasetRepository(session).save(
			Dataset(dataset_id=dataset_id, project_id=project_id, user_id=user_id, dataset_name="ds_in_train")
		)
		SqliteDatasetArtifactRepository(session).save(
			DatasetArtifact(
				artifact_id=artifact_id,
				dataset_id=dataset_id,
				pipeline_stage=PipelineStage.RAW,
				storage_path=rel_path,
			)
		)
		model = SqliteModelRepository(session).save(
			Model(project_id=project_id, user_id=user_id, model_name="m1", execution_type=ExecutionType.BUILTIN)
		)
		run = SqliteTrainingRunRepository(session).save(
			TrainingRun(
				project_id=project_id,
				user_id=user_id,
				model_id=model.model_id,
				run_name="active_run",
				status=TrainingRunStatus.RUNNING,
			)
		)
		SqliteTrainingRunRepository(session).link_dataset(run.run_id, artifact_id)

	res = client.post(f"/api/v1/datasets/{dataset_id}/archive", params={"project_id": str(project_id)})
	assert res.status_code == 409, res.text
	assert full_file.exists()


def test_delete_dataset_used_by_active_detection_job_returns_409(client, server_session_factory, server_settings):
	"""ISS-003: Deleting a dataset targeted by a PENDING DetectionJob returns 409 Conflict."""
	from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
	from usfds_core.domain.entities.detection import DetectionJob
	from usfds_core.domain.entities.enums import DetectionJobStatus, PipelineStage
	from usfds_infra.database import (
		SqliteDatasetArtifactRepository,
		SqliteDatasetRepository,
		SqliteDetectionJobRepository,
		session_scope,
	)

	dataset_id = uuid4()
	artifact_id = uuid4()
	rel_path = f"datasets/{dataset_id}/raw/data.csv"
	full_file = Path(server_settings.storage_dir) / rel_path
	full_file.parent.mkdir(parents=True, exist_ok=True)
	full_file.write_text("a,b\n1,2\n", encoding="utf-8")

	with session_scope(server_session_factory) as session:
		user_id, project_id = _seed_admin_project(session)
		SqliteDatasetRepository(session).save(
			Dataset(dataset_id=dataset_id, project_id=project_id, user_id=user_id, dataset_name="ds_in_detect")
		)
		SqliteDatasetArtifactRepository(session).save(
			DatasetArtifact(
				artifact_id=artifact_id,
				dataset_id=dataset_id,
				pipeline_stage=PipelineStage.RAW,
				storage_path=rel_path,
			)
		)
		SqliteDetectionJobRepository(session).save(
			DetectionJob(
				project_id=project_id,
				user_id=user_id,
				target_artifact_id=artifact_id,
				input_path=rel_path,
				status=DetectionJobStatus.PENDING,
			)
		)

	res = client.post(f"/api/v1/datasets/{dataset_id}/archive", params={"project_id": str(project_id)})
	assert res.status_code == 409, res.text
	assert full_file.exists()


def test_delete_dataset_with_completed_jobs_succeeds(client, server_session_factory):
	"""ISS-003: Deleting a dataset whose TrainingRun and DetectionJob are COMPLETED succeeds."""
	from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
	from usfds_core.domain.entities.detection import DetectionJob
	from usfds_core.domain.entities.enums import DetectionJobStatus, ExecutionType, PipelineStage, TrainingRunStatus
	from usfds_core.domain.entities.model import Model, TrainingRun
	from usfds_infra.database import (
		SqliteDatasetArtifactRepository,
		SqliteDatasetRepository,
		SqliteDetectionJobRepository,
		SqliteModelRepository,
		SqliteTrainingRunRepository,
		session_scope,
	)

	dataset_id = uuid4()
	artifact_id = uuid4()

	with session_scope(server_session_factory) as session:
		user_id, project_id = _seed_admin_project(session)
		SqliteDatasetRepository(session).save(
			Dataset(dataset_id=dataset_id, project_id=project_id, user_id=user_id, dataset_name="ds_completed")
		)
		SqliteDatasetArtifactRepository(session).save(
			DatasetArtifact(
				artifact_id=artifact_id,
				dataset_id=dataset_id,
				pipeline_stage=PipelineStage.RAW,
				storage_path=f"datasets/{dataset_id}/raw/data.csv",
			)
		)
		model = SqliteModelRepository(session).save(
			Model(project_id=project_id, user_id=user_id, model_name="m2", execution_type=ExecutionType.BUILTIN)
		)
		run = SqliteTrainingRunRepository(session).save(
			TrainingRun(
				project_id=project_id,
				user_id=user_id,
				model_id=model.model_id,
				run_name="completed_run",
				status=TrainingRunStatus.COMPLETED,
			)
		)
		SqliteTrainingRunRepository(session).link_dataset(run.run_id, artifact_id)
		SqliteDetectionJobRepository(session).save(
			DetectionJob(
				project_id=project_id,
				user_id=user_id,
				target_artifact_id=artifact_id,
				input_path="datasets/x/raw/data.csv",
				status=DetectionJobStatus.COMPLETED,
			)
		)

	res = client.post(f"/api/v1/datasets/{dataset_id}/archive", params={"project_id": str(project_id)})
	assert res.status_code == 200, res.text
	assert res.json()["data"]["status"] == "ARCHIVED"


def test_export_dataset_api_streams_zip_and_presigned_upload_without_pandas(
	client, server_session_factory, server_settings, monkeypatch
):
	"""ISS-044 (M3): Dataset export endpoint streams ZIP from disk and uploads presigned export without pandas."""
	import csv
	import zipfile
	from moto import mock_aws

	from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
	from usfds_core.domain.entities.enums import DataClassification, PipelineStage, ValidationStatus
	from usfds_infra.database import SqliteDatasetArtifactRepository, SqliteDatasetRepository, session_scope
	from usfds_infra.storage.s3_storage import S3FileStorage
	from usfds_server import dependencies

	dataset_id = uuid4()
	artifact_id = uuid4()
	mapped_rel = f"datasets/{dataset_id}/mapped/{artifact_id}/mapped.parquet"
	mapped_df = pd.DataFrame(
		{
			"event_id": ["EV-1", "EV-2"],
			"timestamp": ["2024-01-01 10:00:00", "2024-01-01 10:05:00"],
			"amount": [120.5, 45.0],
			"user_id": ["U-1", "U-2"],
			"label": [0, 1],
		}
	)
	parquet_bytes = mapped_df.to_parquet(index=False)

	local_file = Path(server_settings.storage_dir) / mapped_rel
	local_file.parent.mkdir(parents=True, exist_ok=True)
	local_file.write_bytes(parquet_bytes)

	with session_scope(server_session_factory) as session:
		user_id, project_id = _seed_admin_project(session)
		SqliteDatasetRepository(session).save(
			Dataset(
				dataset_id=dataset_id,
				project_id=project_id,
				user_id=user_id,
				dataset_name="ds_stream_export",
				data_classification=DataClassification.INTERNAL,
			)
		)
		SqliteDatasetArtifactRepository(session).save(
			DatasetArtifact(
				artifact_id=artifact_id,
				dataset_id=dataset_id,
				pipeline_stage=PipelineStage.MAPPED,
				storage_path=mapped_rel,
				output_paths={"mapped": mapped_rel},
				row_count=2,
				column_count=5,
				validation_status=ValidationStatus.PASSED,
				validation_report={"quality_score": 98.0},
			)
		)

	def _forbid(*args, **kwargs):
		raise AssertionError("pandas export forbidden in ISS-044")

	monkeypatch.setattr(pd, "read_parquet", _forbid)
	monkeypatch.setattr(pd.DataFrame, "to_csv", _forbid)

	tmp_root = Path(tempfile.gettempdir())
	before_dirs = set(tmp_root.glob("usfds_ds_export_*"))

	export_payload = {
		"include_train": True,
		"include_test": False,
		"include_pipeline": False,
		"include_schema": True,
		"file_format": "csv",
	}
	res_local = client.post(
		f"/api/v1/datasets/{dataset_id}/artifacts/{artifact_id}/export",
		json=export_payload,
	)
	assert res_local.status_code == 200, res_local.text
	assert res_local.headers["content-type"] == "application/zip"
	with zipfile.ZipFile(io.BytesIO(res_local.content), "r") as zf:
		assert set(zf.namelist()) == {"train.csv", "schema_metadata.json"}
		rows = list(csv.reader(io.StringIO(zf.read("train.csv").decode("utf-8"))))
		assert rows[0] == ["event_id", "timestamp", "amount", "user_id", "label"]
		assert len(rows) == 3
	assert set(tmp_root.glob("usfds_ds_export_*")) == before_dirs

	with mock_aws():
		s3_storage = S3FileStorage(
			bucket="usfds",
			access_key="test",
			secret_key="test",
			region="us-east-1",
		)
		s3_storage.save_bytes(mapped_rel, parquet_bytes)
		monkeypatch.setattr(dependencies, "_storage", s3_storage)

		res_s3 = client.post(
			f"/api/v1/datasets/{dataset_id}/artifacts/{artifact_id}/export",
			params={"presigned": "true"},
			json=export_payload,
		)
		assert res_s3.status_code == 200, res_s3.text
		s3_data = res_s3.json()["data"]
		assert s3_data["download_url"]
		assert s3_data["object_key"].startswith(f"exports/datasets/{dataset_id}/{artifact_id}/")
		assert s3_storage.exists(s3_data["object_key"])
		with zipfile.ZipFile(io.BytesIO(s3_storage.read_bytes(s3_data["object_key"])), "r") as zf:
			assert set(zf.namelist()) == {"train.csv", "schema_metadata.json"}
		assert set(tmp_root.glob("usfds_ds_export_*")) == before_dirs


def test_dataset_api_schema_mapping_explicit_label_value_mapping(client, server_settings):
	"""ISS-047 (M2): /import returns distinct_values; /schema-mapping applies explicit label_value_mapping and rejects unmapped labels with 400."""
	proj_res = client.post("/api/v1/projects", json={"project_name": "Label Mapping API Proj"})
	assert proj_res.status_code == 201, proj_res.text
	project_id = proj_res.json()["data"]["project_id"]

	# 1. Dataset with 'fraud'/'legit' labels
	csv_str_path = Path(server_settings.storage_dir) / "raw_fraud_legit.csv"
	csv_str_path.parent.mkdir(parents=True, exist_ok=True)
	pd.DataFrame(
		{
			"tx_id": [f"TX_{i}" for i in range(6)],
			"tx_time": [f"2026-01-01 10:0{i}:00" for i in range(6)],
			"tx_amount": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0],
			"cust_id": [f"U_{i}" for i in range(6)],
			"fraud_lbl": ["legit", "fraud", "legit", "legit", "fraud", "legit"],
		}
	).to_csv(csv_str_path, index=False)

	res_imp_str = client.post(
		"/api/v1/datasets/import",
		json={
			"file_path": str(csv_str_path),
			"dataset_name": "ds_fraud_legit",
			"project_id": project_id,
		},
	)
	assert res_imp_str.status_code == 201, res_imp_str.text
	imp_str_data = res_imp_str.json()["data"]
	ds_str_id = imp_str_data["dataset"]["dataset_id"]
	raw_str_prof = imp_str_data["artifacts"][0]["validation_report"]["profiling"]
	lbl_prof_str = next(f for f in raw_str_prof["fields"] if f["name"] == "fraud_lbl")
	assert lbl_prof_str["distinct_values"] == ["fraud", "legit"]

	# 2. Schema mapping without label_value_mapping must fail 400 with sample values
	base_map_payload = {
		"event_id_column": "tx_id",
		"time_column": "tx_time",
		"amount_column": "tx_amount",
		"user_id_column": "cust_id",
		"target_column": "fraud_lbl",
		"optional_columns": {},
	}
	res_reject = client.post(f"/api/v1/datasets/{ds_str_id}/schema-mapping", json=base_map_payload)
	assert res_reject.status_code == 400, res_reject.text
	err_detail = str(res_reject.json().get("detail") or res_reject.json().get("message") or res_reject.text)
	assert "fraud" in err_detail or "legit" in err_detail

	# 3. Schema mapping with explicit label_value_mapping succeeds (201) and writes canonical 0/1
	res_ok_str = client.post(
		f"/api/v1/datasets/{ds_str_id}/schema-mapping",
		json={**base_map_payload, "label_value_mapping": {"fraud": 1, "legit": 0}},
	)
	assert res_ok_str.status_code == 201, res_ok_str.text
	mapped_str_art = res_ok_str.json()["data"]
	assert mapped_str_art["validation_report"]["label_value_mapping"] == {"fraud": 1, "legit": 0}
	mapped_str_file = Path(server_settings.storage_dir) / mapped_str_art["output_paths"]["mapped"]
	mapped_str_df = pd.read_parquet(mapped_str_file)
	assert mapped_str_df["label"].tolist() == [0, 1, 0, 0, 1, 0]

	# 4. Second dataset with '1'/'2' labels (in its own project so RAW schema lock stays consistent)
	proj2_res = client.post("/api/v1/projects", json={"project_name": "Label Mapping API Proj 2"})
	assert proj2_res.status_code == 201, proj2_res.text
	project2_id = proj2_res.json()["data"]["project_id"]

	csv_num_path = Path(server_settings.storage_dir) / "raw_1_2.csv"
	pd.DataFrame(
		{
			"tx_id": [f"TN_{i}" for i in range(4)],
			"tx_time": [f"2026-01-02 10:0{i}:00" for i in range(4)],
			"tx_amount": [15.0, 25.0, 35.0, 45.0],
			"cust_id": [f"C_{i}" for i in range(4)],
			"fraud_lbl": [1, 2, 1, 2],
		}
	).to_csv(csv_num_path, index=False)

	res_imp_num = client.post(
		"/api/v1/datasets/import",
		json={
			"file_path": str(csv_num_path),
			"dataset_name": "ds_num_1_2",
			"project_id": project2_id,
		},
	)
	assert res_imp_num.status_code == 201, res_imp_num.text
	imp_num_data = res_imp_num.json()["data"]
	ds_num_id = imp_num_data["dataset"]["dataset_id"]
	raw_num_prof = imp_num_data["artifacts"][0]["validation_report"]["profiling"]
	lbl_prof_num = next(f for f in raw_num_prof["fields"] if f["name"] == "fraud_lbl")
	assert lbl_prof_num["distinct_values"] == ["1", "2"]

	res_ok_num = client.post(
		f"/api/v1/datasets/{ds_num_id}/schema-mapping",
		json={**base_map_payload, "label_value_mapping": {"2": 1, "1": 0}},
	)
	assert res_ok_num.status_code == 201, res_ok_num.text
	mapped_num_art = res_ok_num.json()["data"]
	assert mapped_num_art["validation_report"]["label_value_mapping"] == {"2": 1, "1": 0}
	mapped_num_file = Path(server_settings.storage_dir) / mapped_num_art["output_paths"]["mapped"]
	mapped_num_df = pd.read_parquet(mapped_num_file)
	assert mapped_num_df["label"].tolist() == [0, 1, 0, 1]


def test_dataset_api_schema_mapping_explicit_label_value_mapping_queue_mode(client_queue_mode, server_settings):
	"""ISS-047 (M2): Queue mode preserves label_value_mapping across BullMQ JSON -> worker handle_schema_mapping."""
	proj_res = client_queue_mode.post("/api/v1/projects", json={"project_name": "Label Mapping Queue Proj"})
	assert proj_res.status_code == 201, proj_res.text
	project_id = proj_res.json()["data"]["project_id"]

	csv_path = Path(server_settings.storage_dir) / "raw_queue_labels.csv"
	csv_path.parent.mkdir(parents=True, exist_ok=True)
	pd.DataFrame(
		{
			"tx_id": [f"TQ_{i}" for i in range(4)],
			"tx_time": [f"2026-01-03 10:0{i}:00" for i in range(4)],
			"tx_amount": [10.0, 20.0, 30.0, 40.0],
			"cust_id": [f"U_{i}" for i in range(4)],
			"fraud_lbl": ["fraud", "legit", "fraud", "legit"],
		}
	).to_csv(csv_path, index=False)

	res_imp = client_queue_mode.post(
		"/api/v1/datasets/import",
		json={"file_path": str(csv_path), "dataset_name": "ds_queue_lbl", "project_id": project_id},
	)
	assert res_imp.status_code == 201, res_imp.text
	ds_id = res_imp.json()["data"]["dataset"]["dataset_id"]

	base_payload = {
		"event_id_column": "tx_id",
		"time_column": "tx_time",
		"amount_column": "tx_amount",
		"user_id_column": "cust_id",
		"target_column": "fraud_lbl",
		"optional_columns": {},
	}
	res_fail = client_queue_mode.post(f"/api/v1/datasets/{ds_id}/schema-mapping", json=base_payload)
	assert res_fail.status_code == 400, res_fail.text

	res_ok = client_queue_mode.post(
		f"/api/v1/datasets/{ds_id}/schema-mapping",
		json={**base_payload, "label_value_mapping": {"fraud": 1, "legit": 0}},
	)
	assert res_ok.status_code == 201, res_ok.text
	mapped_art = res_ok.json()["data"]
	assert mapped_art["validation_report"]["label_value_mapping"] == {"fraud": 1, "legit": 0}
	mapped_df = pd.read_parquet(Path(server_settings.storage_dir) / mapped_art["output_paths"]["mapped"])
	assert mapped_df["label"].tolist() == [1, 0, 1, 0]


def test_fe_endpoint_forwards_mapped_artifact_id_to_service(client_queue_mode, server_settings):
	"""ISS-063 (M2): POST /api/v1/datasets/{id}/feature-engineering forwards mapped_artifact_id intact through FastAPI & queue payload."""
	proj_res = client_queue_mode.post("/api/v1/projects", json={"project_name": "FE Branch Forward Proj"})
	assert proj_res.status_code == 201, proj_res.text
	project_id = proj_res.json()["data"]["project_id"]

	csv_path = Path(server_settings.storage_dir) / "raw_fe_branches.csv"
	csv_path.parent.mkdir(parents=True, exist_ok=True)
	pd.DataFrame(
		{
			"tx_id": [f"TX_{i}" for i in range(10)],
			"tx_time": [f"2026-01-04 10:{i:02d}:00" for i in range(10)],
			"tx_amount": [float(100 + i * 25) for i in range(10)],
			"cust_id": [f"U_{i % 3}" for i in range(10)],
			"col_a": [f"A_{i}" for i in range(10)],
			"col_b": [f"B_{i}" for i in range(10)],
			"is_fraud": [i % 2 for i in range(10)],
		}
	).to_csv(csv_path, index=False)

	res_imp = client_queue_mode.post(
		"/api/v1/datasets/import",
		json={"file_path": str(csv_path), "dataset_name": "ds_fe_branches", "project_id": project_id},
	)
	assert res_imp.status_code == 201, res_imp.text
	ds_id = res_imp.json()["data"]["dataset"]["dataset_id"]

	# Create MAPPED branch 1 (with col_a) and MAPPED branch 2 (with col_b)
	map_1 = client_queue_mode.post(
		f"/api/v1/datasets/{ds_id}/schema-mapping",
		json={
			"event_id_column": "tx_id",
			"time_column": "tx_time",
			"amount_column": "tx_amount",
			"user_id_column": "cust_id",
			"target_column": "is_fraud",
			"optional_columns": {"col_a": "col_a"},
		},
	)
	assert map_1.status_code == 201, map_1.text
	mapped_1_id = map_1.json()["data"]["artifact_id"]

	map_2 = client_queue_mode.post(
		f"/api/v1/datasets/{ds_id}/schema-mapping",
		json={
			"event_id_column": "tx_id",
			"time_column": "tx_time",
			"amount_column": "tx_amount",
			"user_id_column": "cust_id",
			"target_column": "is_fraud",
			"optional_columns": {"col_b": "col_b"},
		},
	)
	assert map_2.status_code == 201, map_2.text
	mapped_2_id = map_2.json()["data"]["artifact_id"]

	# 1. Explicit mapped_artifact_id targeting branch 1 -> forwarded through queue & sets parent_artifact_id == mapped_1_id
	fe_1 = client_queue_mode.post(
		f"/api/v1/datasets/{ds_id}/feature-engineering",
		json={"mapped_artifact_id": mapped_1_id, "split": {"test_size": 0.2}},
	)
	assert fe_1.status_code == 201, fe_1.text
	fe_1_data = fe_1.json()["data"]
	assert fe_1_data["parent_artifact_id"] == mapped_1_id
	last_fe_job = client_queue_mode.job_queue.jobs[-1]
	assert last_fe_job["data"]["config"]["mapped_artifact_id"] == mapped_1_id

	# 2. Omitted mapped_artifact_id -> defaults to LATEST MAPPED (mapped_2_id)
	fe_default = client_queue_mode.post(
		f"/api/v1/datasets/{ds_id}/feature-engineering",
		json={"split": {"test_size": 0.2}},
	)
	assert fe_default.status_code == 201, fe_default.text
	assert fe_default.json()["data"]["parent_artifact_id"] == mapped_2_id

	# 3. Non-existent mapped_artifact_id -> HTTP 400
	fe_bad = client_queue_mode.post(
		f"/api/v1/datasets/{ds_id}/feature-engineering",
		json={"mapped_artifact_id": str(uuid4()), "split": {"test_size": 0.2}},
	)
	assert fe_bad.status_code == 400


def test_archive_dataset_with_completed_training_run_succeeds_without_json_distinct(client, server_session_factory):
	"""ISS-090 / INV-011: Archiving a dataset with a completed TrainingRun succeeds (200) and RUNNING blocks (409)."""
	from usfds_core.domain.entities.dataset import Dataset, DatasetArtifact
	from usfds_core.domain.entities.enums import ExecutionType, PipelineStage, TrainingRunStatus
	from usfds_core.domain.entities.model import Model, TrainingRun
	from usfds_infra.database import (
		SqliteDatasetArtifactRepository,
		SqliteDatasetRepository,
		SqliteModelRepository,
		SqliteTrainingRunRepository,
		session_scope,
	)

	dataset_id = uuid4()
	artifact_id = uuid4()
	with session_scope(server_session_factory) as session:
		user_id, project_id = _seed_admin_project(session)
		SqliteDatasetRepository(session).save(
			Dataset(dataset_id=dataset_id, project_id=project_id, user_id=user_id, dataset_name="ds_archive_090")
		)
		SqliteDatasetArtifactRepository(session).save(
			DatasetArtifact(
				artifact_id=artifact_id,
				dataset_id=dataset_id,
				pipeline_stage=PipelineStage.RAW,
				storage_path=f"datasets/{dataset_id}/raw/data.parquet",
			)
		)
		model = SqliteModelRepository(session).save(
			Model(project_id=project_id, user_id=user_id, model_name="m_090", execution_type=ExecutionType.BUILTIN)
		)
		run = SqliteTrainingRunRepository(session).save(
			TrainingRun(
				project_id=project_id,
				user_id=user_id,
				model_id=model.model_id,
				run_name="run_090",
				status=TrainingRunStatus.RUNNING,
			)
		)
		SqliteTrainingRunRepository(session).link_dataset(run.run_id, artifact_id)

	res_conflict = client.post(f"/api/v1/datasets/{dataset_id}/archive", params={"project_id": str(project_id)})
	assert res_conflict.status_code == 409, res_conflict.text

	with session_scope(server_session_factory) as session:
		repo = SqliteTrainingRunRepository(session)
		loaded = repo.get_by_id(run.run_id)
		loaded.status = TrainingRunStatus.COMPLETED
		repo.save(loaded)

	res_ok = client.post(f"/api/v1/datasets/{dataset_id}/archive", params={"project_id": str(project_id)})
	assert res_ok.status_code == 200, res_ok.text
	assert res_ok.json()["data"]["status"] == "ARCHIVED"


def test_schema_mapping_disables_preserve_insertion_order_and_maps_oom_to_507(
	client, client_queue_mode, server_settings, monkeypatch
):
	"""ISS-082: SchemaMappingExecutor disables preserve_insertion_order and dataset_router maps OOM to HTTP 507 (sync & queue)."""
	from usfds_core.services.data_management import executor as dm_executor

	captured_kwargs: list[dict] = []
	real_factory = dm_executor.create_utc_bounded_duckdb_connection

	def _spy_oom(*args, **kwargs):
		captured_kwargs.append(dict(kwargs))
		raise MemoryError(
			"DuckDB hết bộ nhớ (OOM) khi ánh xạ schema trên tập dữ liệu nhiều cột. "
			"Hãy tăng USFDS_DUCKDB_MEMORY_LIMIT (mặc định 2GB) hoặc giảm số cột tùy chọn giữ lại."
		)

	for label, active_client in (("sync", client), ("queue", client_queue_mode)):
		captured_kwargs.clear()
		monkeypatch.setattr(dm_executor, "create_utc_bounded_duckdb_connection", real_factory)

		proj_res = active_client.post("/api/v1/projects", json={"project_name": f"OOM Proj {label}"})
		assert proj_res.status_code == 201, proj_res.text
		project_id = proj_res.json()["data"]["project_id"]

		csv_path = Path(server_settings.storage_dir) / f"oom_{label}.csv"
		csv_path.parent.mkdir(parents=True, exist_ok=True)
		pd.DataFrame(
			{
				"tx_id": ["T1", "T2"],
				"tx_time": ["2026-01-01 10:00:00", "2026-01-01 10:01:00"],
				"tx_amount": [10.0, 20.0],
				"cust_id": ["U1", "U2"],
				"is_fraud": [0, 1],
			}
		).to_csv(csv_path, index=False)

		imp_res = active_client.post(
			"/api/v1/datasets/import",
			json={"file_path": str(csv_path), "dataset_name": f"ds_oom_{label}", "project_id": project_id},
		)
		assert imp_res.status_code == 201, imp_res.text
		ds_id = imp_res.json()["data"]["dataset"]["dataset_id"]

		monkeypatch.setattr(dm_executor, "create_utc_bounded_duckdb_connection", _spy_oom)
		map_res = active_client.post(
			f"/api/v1/datasets/{ds_id}/schema-mapping",
			json={
				"event_id_column": "tx_id",
				"time_column": "tx_time",
				"amount_column": "tx_amount",
				"user_id_column": "cust_id",
				"target_column": "is_fraud",
				"optional_columns": {},
			},
		)
		assert captured_kwargs and captured_kwargs[-1].get("preserve_insertion_order") is False
		assert map_res.status_code == 507, f"[{label}] expected 507, got {map_res.status_code}: {map_res.text}"
		assert "USFDS_DUCKDB_MEMORY_LIMIT" in map_res.text



