"""ISS-012: Project Fact Warehouse — one normalized, append-only fact file per completed DetectionJob."""
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pandas as pd
import pytest

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.domain.entities.enums import DetectionJobStatus
from usfds_core.domain.schemas.inference_payload import BatchInferenceResult
from usfds_core.repositories.in_memory_repos import InMemoryDetectionJobRepository
from usfds_core.services.inference.inference_service import InferenceService
from usfds_core.services.warehouse.project_warehouse import ProjectWarehouse, create_bounded_duckdb_connection
from usfds_core.storage.base_storage import IFileStorage


class _MemoryStorage(IFileStorage):
	def __init__(self):
		self.files: dict[str, bytes] = {}

	def save_bytes(self, file_path, data):
		self.files[file_path] = data
		return file_path

	def read_bytes(self, file_path):
		return self.files[file_path]

	def exists(self, file_path):
		return file_path in self.files


def _predictions(rows: list[dict]) -> bytes:
	import io

	buf = io.BytesIO()
	pd.DataFrame(rows).to_parquet(buf, index=False)
	return buf.getvalue()


def _row(event_id, score, ts="2026-11-01T02:15:00Z", amount=100.0, rules=None, label=None):
	row = {
		"event_id": event_id, "user_id": f"U-{event_id}", "timestamp": ts, "amount": amount,
		"model_score": score, "rule_action": "REJECT" if rules else "ALLOW",
		"final_action": "REVIEW" if score >= 0.5 else "ALLOW",
		"triggered_rules": json.dumps(rules or []),
	}
	if label is not None:
		row["label"] = label
	return row


def _job(project_id, storage, rows, created_at, name):
	job_id = uuid4()
	path = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	storage.save_bytes(path, _predictions(rows))
	return DetectionJob(
		job_id=job_id, project_id=project_id, job_name=name, output_path=path,
		status=DetectionJobStatus.COMPLETED, score_threshold=0.5, created_at=created_at,
	)


@pytest.fixture
def no_pandas_parquet_read(monkeypatch):
	def _blocked(*args, **kwargs):
		raise AssertionError("pd.read_parquet must not be used (ISS-012)")

	monkeypatch.setattr(pd, "read_parquet", _blocked)


def _load_facts(storage, jobs, **kwargs):
	conn = create_bounded_duckdb_connection()
	ProjectWarehouse(storage).load_fact_table(conn, jobs, **kwargs)
	return conn


def test_warehouse_writes_one_file_per_job_and_dedupes_latest_scan(no_pandas_parquet_read):
	storage = _MemoryStorage()
	repo = InMemoryDetectionJobRepository()
	service = InferenceService(file_storage=storage, detection_job_repo=repo)
	project_id = uuid4()
	t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
	old = _job(project_id, storage, [_row("TX-1", 0.20), _row("TX-2", 0.10, rules=["R1"])], t0, "old")
	new = _job(project_id, storage, [_row("TX-1", 0.90)], t0 + timedelta(days=1), "new")
	for job in (old, new):
		repo.save(job)
		service.handle_job_completion(BatchInferenceResult(job_id=job.job_id, is_success=True, output_path=job.output_path))

	keys = sorted(k for k in storage.files if k.startswith(f"warehouse/{project_id}/fact_transactions/"))
	assert keys == sorted(f"warehouse/{project_id}/fact_transactions/job_{j.job_id}.parquet" for j in (old, new))

	conn = _load_facts(storage, [old, new])
	rows = {r[0]: r for r in conn.execute("SELECT event_id, model_score, job_name, rule_codes FROM facts").fetchall()}
	assert set(rows) == {"TX-1", "TX-2"}
	assert rows["TX-1"][1] == pytest.approx(0.90) and rows["TX-1"][2] == "new"  # latest scan wins
	assert rows["TX-2"][3] == ["R1"]
	assert conn.execute("SELECT current_setting('threads')").fetchone()[0] == 2
	mem_limit = str(conn.execute("SELECT current_setting('memory_limit')").fetchone()[0])
	assert any(u in mem_limit for u in ("1.8 GiB", "1.9 GiB", "2.0 GiB", "2GB")), mem_limit


def test_warehouse_bootstraps_legacy_completed_jobs(no_pandas_parquet_read):
	storage = _MemoryStorage()
	project_id = uuid4()
	t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
	legacy = _job(project_id, storage, [_row("TX-1", 0.3, label=1), _row("TX-2", 0.8, label=0)], t0, "legacy")
	warehouse = ProjectWarehouse(storage)
	assert not any(k.startswith("warehouse/") for k in storage.files)

	assert warehouse.sync_missing_jobs([legacy]) == 1
	assert warehouse.sync_missing_jobs([legacy]) == 0  # second call creates nothing

	conn = _load_facts(storage, [legacy])
	assert conn.execute("SELECT COUNT(*), SUM(dataset_label), BOOL_AND(has_label_col) FROM facts").fetchone() == (2, 1, True)


def test_warehouse_load_filters_by_tx_timestamp_not_job_date(no_pandas_parquet_read):
	storage = _MemoryStorage()
	project_id = uuid4()
	job = _job(
		project_id, storage,
		[_row("TX-A", 0.5, ts="2026-10-01T10:00:00Z"), _row("TX-B", 0.5, ts="2026-11-15T10:00:00Z"), _row("TX-C", 0.5, ts="2026-12-20T10:00:00Z")],
		datetime(2026, 12, 25, tzinfo=timezone.utc), "dec-scan",
	)
	ProjectWarehouse(storage).sync_missing_jobs([job])

	conn = _load_facts(
		storage, [job],
		date_from=datetime(2026, 11, 1, tzinfo=timezone.utc), date_to=datetime(2026, 11, 30, tzinfo=timezone.utc),
	)
	assert [r[0] for r in conn.execute("SELECT event_id FROM facts").fetchall()] == ["TX-B"]


def test_warehouse_fact_includes_optional_entity_columns_and_reads_legacy_files(no_pandas_parquet_read):
	"""ISS-045 / SUC-18: Warehouse preserves 5 secondary entity columns and stays compatible with legacy 20-col fact files."""
	import io

	storage = _MemoryStorage()
	project_id = uuid4()
	warehouse = ProjectWarehouse(storage)
	t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)

	new_row = {
		**_row("TX-NEW", 0.85),
		"device_id": "DEV-1",
		"ip_address": "10.0.0.5",
		"card_id": "CARD-9",
		"merchant_id": "MERCH-7",
		"merchant_category": "ELECTRONICS",
	}
	new_job = _job(project_id, storage, [new_row], t0 + timedelta(days=1), "new-with-entities")
	assert warehouse.write_job_facts(new_job) == warehouse.fact_key(new_job)

	# Legacy fact file missing the 5 optional entity columns
	legacy_job_id = uuid4()
	legacy_job = DetectionJob(
		job_id=legacy_job_id,
		project_id=project_id,
		job_name="legacy-fact",
		output_path=f"datasets/{project_id}/inferences/{legacy_job_id}/predictions.parquet",
		status=DetectionJobStatus.COMPLETED,
		score_threshold=0.5,
		created_at=t0,
	)
	legacy_df = pd.DataFrame([{
		"job_id": str(legacy_job_id),
		"job_name": "legacy-fact",
		"job_created_at": t0.isoformat(),
		"scanned_at": t0.replace(tzinfo=None),
		"model_version_id": "",
		"score_threshold": 0.5,
		"event_id": "TX-OLD",
		"user_id": "U-OLD",
		"tx_timestamp": datetime(2026, 10, 31, 12, 0, 0),
		"hour_utc": 12,
		"amount": 50.0,
		"model_score": 0.2,
		"rule_action": "ALLOW",
		"final_action": "ALLOW",
		"is_flagged": 0,
		"has_rule_hit": 0,
		"has_ai_hit": 0,
		"rule_codes": [],
		"dataset_label": -1,
		"has_label_col": False,
	}])
	buf = io.BytesIO()
	legacy_df.to_parquet(buf, index=False)
	storage.save_bytes(warehouse.fact_key(legacy_job), buf.getvalue())

	conn_mixed = _load_facts(storage, [new_job, legacy_job])
	by_id = {
		r[0]: r[1:]
		for r in conn_mixed.execute(
			"SELECT event_id, device_id, ip_address, card_id, merchant_id, merchant_category FROM facts"
		).fetchall()
	}
	assert by_id["TX-NEW"] == ("DEV-1", "10.0.0.5", "CARD-9", "MERCH-7", "ELECTRONICS")
	assert by_id["TX-OLD"] == (None, None, None, None, None)

	conn_legacy_only = _load_facts(storage, [legacy_job])
	assert conn_legacy_only.execute(
		"SELECT event_id, device_id, ip_address, card_id, merchant_id, merchant_category FROM facts"
	).fetchall() == [("TX-OLD", None, None, None, None, None)]


def test_warehouse_resolves_optional_entity_column_aliases(no_pandas_parquet_read):
	"""ISS-041: ProjectWarehouse maps common aliases (merchant, ip, device, cc_num, category) into canonical entity columns."""
	storage = _MemoryStorage()
	project_id = uuid4()
	warehouse = ProjectWarehouse(storage)
	t0 = datetime(2026, 11, 5, tzinfo=timezone.utc)

	alias_row = {
		**_row("TX-ALIAS", 0.77),
		"device": "DEV-ALIAS-1",
		"ip": "192.168.1.50",
		"cc_num": "CARD-4111",
		"merchant": "MERCH-ALIAS-9",
		"category": "GROCERY",
	}
	job = _job(project_id, storage, [alias_row], t0, "alias-scan")
	assert warehouse.write_job_facts(job) == warehouse.fact_key(job)

	conn = _load_facts(storage, [job])
	assert conn.execute(
		"SELECT event_id, device_id, ip_address, card_id, merchant_id, merchant_category FROM facts"
	).fetchall() == [("TX-ALIAS", "DEV-ALIAS-1", "192.168.1.50", "CARD-4111", "MERCH-ALIAS-9", "GROCERY")]


def test_warehouse_and_rule_backtest_apply_explicit_label_mapping(no_pandas_parquet_read):
	"""ISS-047: ProjectWarehouse and InferenceService lineage preserve explicit label_value_mapping for dataset_label."""
	from usfds_core.domain.entities.dataset import DatasetArtifact
	from usfds_core.domain.entities.enums import ModelVersionStatus, PipelineStage
	from usfds_core.domain.entities.model import Model, ModelVersion, TrainingRun
	from usfds_core.repositories.in_memory_repos import (
		InMemoryDatasetArtifactRepository,
		InMemoryModelRepository,
		InMemoryModelVersionRepository,
		InMemoryTrainingRunRepository,
	)

	storage = _MemoryStorage()
	project_id = uuid4()
	warehouse = ProjectWarehouse(storage)
	t0 = datetime(2026, 11, 6, tzinfo=timezone.utc)

	# 1. Direct summary_metrics["label_value_mapping"] on predictions with 'fraud'/'legit' and '2'/'1'
	job_str = _job(
		project_id,
		storage,
		[_row("TX-S1", 0.9, label="fraud"), _row("TX-S2", 0.1, label="legit"), _row("TX-S3", 0.2, label="unknown")],
		t0,
		"str-labels",
	)
	job_str.summary_metrics = {"label_value_mapping": {"fraud": 1, "legit": 0}}
	assert warehouse.write_job_facts(job_str) == warehouse.fact_key(job_str)

	job_num = _job(
		project_id,
		storage,
		[_row("TX-N1", 0.8, label="2"), _row("TX-N2", 0.2, label="1")],
		t0 + timedelta(hours=1),
		"num-labels",
	)
	job_num.summary_metrics = {"label_value_mapping": {"2": 1, "1": 0}}
	assert warehouse.write_job_facts(job_num) == warehouse.fact_key(job_num)

	conn = _load_facts(storage, [job_str, job_num])
	labels_by_id = dict(conn.execute("SELECT event_id, dataset_label FROM facts").fetchall())
	assert labels_by_id == {"TX-S1": 1, "TX-S2": 0, "TX-S3": -1, "TX-N1": 1, "TX-N2": 0}

	# 2. InferenceService._trace_model_version_lineage extracts label_value_mapping from mapped_artifact.validation_report
	artifact_repo = InMemoryDatasetArtifactRepository()
	model_repo = InMemoryModelRepository()
	version_repo = InMemoryModelVersionRepository()
	run_repo = InMemoryTrainingRunRepository()

	dataset_id = uuid4()
	mapped_art = DatasetArtifact(
		dataset_id=dataset_id,
		pipeline_stage=PipelineStage.MAPPED,
		storage_path=f"datasets/{dataset_id}/mapped.parquet",
		output_paths={"mapped": f"datasets/{dataset_id}/mapped.parquet"},
		validation_report={
			"column_mapping": {"tx_id": "event_id", "is_fraud": "label"},
			"label_value_mapping": {"fraud": 1, "legit": 0},
		},
	)
	fe_art = DatasetArtifact(
		dataset_id=dataset_id,
		parent_artifact_id=mapped_art.artifact_id,
		pipeline_stage=PipelineStage.FEATURE_ENGINEERED,
		storage_path=f"datasets/{dataset_id}/fe",
	)
	artifact_repo.save(mapped_art)
	artifact_repo.save(fe_art)

	run = TrainingRun(project_id=project_id, run_name="run-lvm")
	run_repo.save(run)
	run_repo.link_dataset(run.run_id, fe_art.artifact_id)

	model = Model(project_id=project_id, model_name="xgb_lvm")
	model_repo.save(model)
	version = ModelVersion(
		project_id=project_id,
		model_id=model.model_id,
		run_id=run.run_id,
		semver="1.0.0",
		status=ModelVersionStatus.APPROVED,
		artifact_uri=f"models/{model.model_id}/model.joblib",
	)
	version_repo.save(version)

	inf_service = InferenceService(
		file_storage=storage,
		artifact_repo=artifact_repo,
		model_repo=model_repo,
		model_version_repo=version_repo,
		training_run_repo=run_repo,
	)
	_, _, _, model_meta = inf_service._trace_model_version_lineage(version.version_id, project_id=project_id)
	assert model_meta.get("label_value_mapping") == {"fraud": 1, "legit": 0}
