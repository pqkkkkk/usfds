"""Acceptance tests for pure DB-free compute executors and 3-phase service boundaries (ISS-076)."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
import threading
from typing import Dict, Optional
from uuid import uuid4
import zipfile

import pandas as pd
import pytest

from usfds_core.domain.schemas.inference_payload import BatchInferencePayload
from usfds_core.domain.schemas.model_plugin import ModelPluginManifest
from usfds_core.domain.schemas.preprocessing_config import (
	DataMappingConfig,
	FeatureEngineeringConfig,
)
from usfds_core.services.inference.executor import BatchInferenceExecutor
from usfds_core.services.rule_engine.executor import RuleExecutor
from usfds_core.services.warehouse.project_warehouse import ProjectWarehouse
from usfds_core.storage.in_memory_storage import InMemoryFileStorage
from usfds_core.storage.presigned_storage import PresignedUrlStorage


class _LocalPresignedHTTPServer:
	"""Minimal local HTTP server emulating presigned GET/PUT URLs."""

	def __init__(self, initial_files: Optional[Dict[str, bytes]] = None):
		self.files: Dict[str, bytes] = dict(initial_files or {})
		self._server: Optional[HTTPServer] = None
		self._thread: Optional[threading.Thread] = None

	def __enter__(self) -> "_LocalPresignedHTTPServer":
		store = self.files

		class Handler(BaseHTTPRequestHandler):
			def do_GET(self):
				key = self.path.lstrip("/")
				if key not in store:
					self.send_response(404)
					self.end_headers()
					return
				data = store[key]
				self.send_response(200)
				self.send_header("Content-Length", str(len(data)))
				self.end_headers()
				self.wfile.write(data)

			def do_PUT(self):
				key = self.path.lstrip("/")
				length = int(self.headers.get("Content-Length", "0"))
				store[key] = self.rfile.read(length)
				self.send_response(200)
				self.end_headers()

			def log_message(self, format, *args):
				return

		self._server = HTTPServer(("127.0.0.1", 0), Handler)
		self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
		self._thread.start()
		return self

	def __exit__(self, exc_type, exc_val, exc_tb):
		if self._server is not None:
			self._server.shutdown()
			self._server.server_close()

	def url_for(self, key: str) -> str:
		assert self._server is not None
		host, port = self._server.server_address
		return f"http://{host}:{port}/{key.lstrip('/')}"


def _sample_csv_bytes(rows: int = 24) -> bytes:
	records = []
	for i in range(rows):
		records.append({
			"tx_id": f"ev_{i}",
			"acct": f"u_{i % 4}",
			"ts": f"2026-01-01T{i % 24:02d}:00:00Z",
			"amt": float(1000 if i % 4 == 0 else 50 + i),
			"fraud_flag": 1 if i % 4 == 0 else 0,
		})
	return pd.DataFrame(records).to_csv(index=False).encode("utf-8")


def _sample_mapped_parquet_bytes(rows: int = 24) -> bytes:
	records = []
	for i in range(rows):
		records.append({
			"event_id": f"ev_{i}",
			"user_id": f"u_{i % 4}",
			"timestamp": f"2026-01-{1 + (i // 24):02d} {i % 24:02d}:00:00",
			"amount": float(1000 if i % 4 == 0 else 50 + i),
			"label": 1 if i % 4 == 0 else 0,
		})
	buf = io.BytesIO()
	pd.DataFrame(records).to_parquet(buf, index=False)
	return buf.getvalue()


def _valid_plugin_zip_bytes() -> bytes:
	manifest = {
		"model_name": "valid_demo_plugin",
		"display_name": "Valid Demo Plugin",
		"framework": "scikit-learn",
		"entrypoint": "main.py",
		"hyperparameters": {},
	}
	main_py = (
		"from pathlib import Path\n"
		"import joblib\n"
		"import pandas as pd\n"
		"from sklearn.dummy import DummyClassifier\n\n"
		"def run_training(train_file, test_file, artifact_dir, target_column, hyperparameters):\n"
		"    train_df = pd.read_parquet(train_file)\n"
		"    test_df = pd.read_parquet(test_file)\n"
		"    X_train = train_df.drop(columns=[target_column])\n"
		"    y_train = train_df[target_column].astype(int).to_numpy()\n"
		"    X_test = test_df.drop(columns=[target_column])\n"
		"    y_test = test_df[target_column].astype(int).to_numpy()\n"
		"    clf = DummyClassifier(strategy='prior')\n"
		"    clf.fit(X_train, y_train)\n"
		"    out = Path(artifact_dir)\n"
		"    out.mkdir(parents=True, exist_ok=True)\n"
		"    joblib.dump(clf, out / 'model.joblib')\n"
		"    joblib.dump({'cols': list(X_train.columns)}, out / 'preprocessor.joblib')\n"
		"    probs = clf.predict_proba(X_test)[:, -1]\n"
		"    return {'y_true': y_test.tolist(), 'y_prob': probs.tolist()}\n\n"
		"def run_inference(input_file, artifact_dir):\n"
		"    df = pd.read_parquet(input_file)\n"
		"    clf = joblib.load(Path(artifact_dir) / 'model.joblib')\n"
		"    return clf.predict_proba(df)[:, -1].tolist()\n"
	)
	buf = io.BytesIO()
	with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
		zf.writestr("plugin_manifest.json", json.dumps(manifest))
		zf.writestr("main.py", main_py)
	return buf.getvalue()


def test_data_ingestion_and_schema_mapping_executors_run_over_presigned_storage_without_db():
	"""ISS-076 / P-03 / INV-004: DataIngestionExecutor & SchemaMappingExecutor run purely over PresignedUrlStorage."""
	from usfds_core.domain.schemas.compute_payloads import (
		DataIngestionPayload,
		SchemaMappingPayload,
	)
	from usfds_core.services.data_management.executor import (
		DataIngestionExecutor,
		SchemaMappingExecutor,
	)

	dataset_id = uuid4()
	raw_art_id = uuid4()
	mapped_art_id = uuid4()
	staged_key = f"uploads/raw/{dataset_id}/sample.csv"
	raw_key = f"datasets/{dataset_id}/raw/sample.csv"
	mapped_key = f"datasets/{dataset_id}/mapped/{mapped_art_id}/mapped.parquet"

	csv_bytes = _sample_csv_bytes(20)
	with _LocalPresignedHTTPServer({staged_key: csv_bytes}) as http_srv:
		ingest_storage = PresignedUrlStorage(
			read_urls={staged_key: http_srv.url_for(staged_key)},
			write_urls={raw_key: http_srv.url_for(raw_key)},
		)
		ingest_payload = DataIngestionPayload(
			dataset_id=dataset_id,
			artifact_id=raw_art_id,
			source_path=staged_key,
			storage_dest=raw_key,
			max_file_size=10 * 1024 * 1024,
			should_lock_schema=True,
		)
		ingest_res = DataIngestionExecutor(file_storage=ingest_storage).execute(ingest_payload)

		assert ingest_res.row_count == 20
		assert ingest_res.column_count == 5
		assert raw_key in http_srv.files
		# Phase 2 must NEVER delete staged uploads (PresignedUrlStorage compatibility)
		assert staged_key in http_srv.files
		assert ingest_res.extracted_raw_schema is not None
		assert "tx_id" in ingest_res.extracted_raw_schema["columns"]

		map_storage = PresignedUrlStorage(
			read_urls={raw_key: http_srv.url_for(raw_key)},
			write_urls={mapped_key: http_srv.url_for(mapped_key)},
		)
		map_payload = SchemaMappingPayload(
			dataset_id=dataset_id,
			parent_artifact_id=raw_art_id,
			artifact_id=mapped_art_id,
			source_path=raw_key,
			output_storage_path=mapped_key,
			mapping_config=DataMappingConfig(
				event_id_column="tx_id",
				user_id_column="acct",
				time_column="ts",
				amount_column="amt",
				target_column="fraud_flag",
			),
		)
		map_res = SchemaMappingExecutor(file_storage=map_storage).execute(map_payload)

		assert map_res.row_count == 20
		assert map_res.storage_path == mapped_key
		assert mapped_key in http_srv.files
		assert "column_mapping" in map_res.validation_report


def test_feature_engineering_plugin_dry_run_and_rule_backtest_executors_run_without_db():
	"""ISS-076 / P-03 / INV-005: FeatureEngineeringExecutor, PluginDryRunExecutor & RuleExecutor.backtest_from_storage need 0 DB."""
	from usfds_core.domain.schemas.compute_payloads import (
		FeatureEngineeringPayload,
		PluginDryRunPayload,
		RuleBacktestPayload,
	)
	from usfds_core.services.preprocessing.executor import FeatureEngineeringExecutor
	from usfds_core.services.training.plugins.executor import PluginDryRunExecutor

	storage = InMemoryFileStorage()
	dataset_id = uuid4()
	mapped_art_id = uuid4()
	fe_art_id = uuid4()
	mapped_key = f"datasets/{dataset_id}/mapped/{mapped_art_id}/mapped.parquet"
	storage.save_bytes(mapped_key, _sample_mapped_parquet_bytes(24))

	fe_payload = FeatureEngineeringPayload(
		dataset_id=dataset_id,
		parent_artifact_id=mapped_art_id,
		artifact_id=fe_art_id,
		parent_storage_path=mapped_key,
		parent_output_paths={"mapped": mapped_key},
		parent_validation_status="PASSED",
		parent_validation_report={"retained_columns": ["event_id", "user_id", "timestamp", "amount", "label"]},
		config=FeatureEngineeringConfig(split_ratio=0.75, enable_velocity_features=False),
		user_name="tester",
	)
	fe_res = FeatureEngineeringExecutor(file_storage=storage).execute(fe_payload)
	assert fe_res.artifact_id == fe_art_id
	assert "train" in fe_res.output_paths
	assert storage.exists(fe_res.output_paths["train"])
	assert storage.exists(fe_res.output_paths["fitted_engineers"])

	# PluginDryRunExecutor over storage
	model_id = uuid4()
	staged_zip = f"uploads/model_plugin/global/{uuid4()}/demo.zip"
	plugin_uri = f"models/{model_id}/plugin_source.zip"
	storage.save_bytes(staged_zip, _valid_plugin_zip_bytes())
	plugin_payload = PluginDryRunPayload(
		model_id=model_id,
		entrypoint_uri=plugin_uri,
		staged_zip_path=staged_zip,
		manifest_override=ModelPluginManifest(
			model_name="valid_demo_plugin",
			display_name="Valid Demo Plugin",
			entrypoint="main.py",
		),
	)
	plugin_res = PluginDryRunExecutor(file_storage=storage).execute(plugin_payload)
	assert plugin_res.is_valid is True, plugin_res.errors
	assert storage.exists(plugin_uri)
	# Phase 2 must leave staged upload intact
	assert storage.exists(staged_zip)

	# RuleExecutor.backtest_from_storage
	bt_payload = RuleBacktestPayload(
		dataset_artifact_id=str(mapped_art_id),
		artifact_paths=[mapped_key],
		condition={">=": [{"var": "amount"}, 500]},
		action="REJECT",
		rule_code="R_HIGH_AMT",
		rule_name="High Amount",
	)
	bt_res = RuleExecutor().backtest_from_storage(bt_payload, storage)
	assert bt_res.total_transactions == 24
	assert bt_res.total_hits == 6


def test_batch_inference_executor_writes_warehouse_facts_in_phase2_non_blocking(monkeypatch):
	"""ISS-076 / C5 / INV-008: BatchInferenceExecutor writes warehouse facts in Phase 2 and never fails on warehouse error."""
	storage = InMemoryFileStorage()
	project_id = uuid4()
	job_id_ok = uuid4()
	input_key = f"datasets/{project_id}/inferences/inputs/{job_id_ok}/in.parquet"
	output_key = f"datasets/{project_id}/inferences/rules/{job_id_ok}/predictions.parquet"
	fact_key = f"warehouse/{project_id}/fact_transactions/job_{job_id_ok}.parquet"
	storage.save_bytes(input_key, _sample_mapped_parquet_bytes(12))

	payload_ok = BatchInferencePayload(
		job_id=job_id_ok,
		project_id=project_id,
		input_path=input_key,
		output_storage_path=output_key,
		job_name="wh-phase2-ok",
		warehouse_fact_path=fact_key,
		use_rules=False,
	)
	res_ok = BatchInferenceExecutor(file_storage=storage).run(payload_ok)
	assert res_ok.is_success is True, res_ok.error_message
	assert res_ok.warehouse_facts_written is True
	assert storage.exists(fact_key)

	# Error path: warehouse write raises -> job still succeeds with warehouse_facts_written=False
	job_id_err = uuid4()
	output_key_err = f"datasets/{project_id}/inferences/rules/{job_id_err}/predictions.parquet"
	fact_key_err = f"warehouse/{project_id}/fact_transactions/job_{job_id_err}.parquet"

	def _boom(*args, **kwargs):
		raise RuntimeError("simulated warehouse disk failure")

	monkeypatch.setattr(ProjectWarehouse, "write_job_facts_from_local_path", _boom)
	payload_err = BatchInferencePayload(
		job_id=job_id_err,
		project_id=project_id,
		input_path=input_key,
		output_storage_path=output_key_err,
		job_name="wh-phase2-fail",
		warehouse_fact_path=fact_key_err,
		use_rules=False,
	)
	res_err = BatchInferenceExecutor(file_storage=storage).run(payload_err)
	assert res_err.is_success is True
	assert res_err.warehouse_facts_written is False


def test_user_code_subprocess_env_strips_usfds_secrets(monkeypatch):
	"""ISS-076 / INV-004: Subprocess runners strip USFDS_* and DB/S3 secrets from os.environ."""
	from usfds_core.services.features.script_runner import BatchedFeatureScriptRunner
	from usfds_core.domain.entities.feature import Feature
	from usfds_core.domain.entities.enums import (
		FeatureComputeKind,
		FeatureMegafamily,
		LogicalDataType,
	)
	from usfds_core.services.sandbox_env import build_sanitized_subprocess_env
	from usfds_core.services.training.plugins.executor import PluginDryRunExecutor
	from usfds_core.domain.schemas.compute_payloads import PluginDryRunPayload

	secret_vars = {
		"USFDS_DB_URL": "postgresql+psycopg://admin:supersecret@pg:5432/usfds",
		"USFDS_S3_SECRET_KEY": "rustfs-secret-key",
		"USFDS_CREDENTIALS_ENCRYPTION_KEY": "fernet-secret",
		"USFDS_JWT_SECRET": "jwt-secret",
		"POSTGRES_PASSWORD": "pg-password",
		"AWS_SECRET_ACCESS_KEY": "aws-secret",
	}
	for k, v in secret_vars.items():
		monkeypatch.setenv(k, v)

	sanitized = build_sanitized_subprocess_env()
	for k in secret_vars:
		assert k not in sanitized
	assert "PATH" in sanitized

	import subprocess
	real_run = subprocess.run
	captured_envs: list[Optional[Dict[str, str]]] = []

	def _spy_run(*args, **kwargs):
		captured_envs.append(kwargs.get("env"))
		return real_run(*args, **kwargs)

	monkeypatch.setattr(subprocess, "run", _spy_run)

	# Plugin dry-run subprocesses (train + inference) must receive sanitized env without secrets
	storage = InMemoryFileStorage()
	model_id = uuid4()
	staged_zip = f"uploads/model_plugin/global/{uuid4()}/secret_probe.zip"
	storage.save_bytes(staged_zip, _valid_plugin_zip_bytes())
	res = PluginDryRunExecutor(file_storage=storage).execute(
		PluginDryRunPayload(
			model_id=model_id,
			entrypoint_uri=f"models/{model_id}/plugin_source.zip",
			staged_zip_path=staged_zip,
		)
	)
	assert res.is_valid is True, res.errors
	assert len(captured_envs) == 2

	# Feature PYTHON_CODE subprocess must also receive sanitized env without secrets
	feat = Feature(
		feature_id=uuid4(),
		feature_key="safe_amount_ratio",
		display_name="Safe Amount",
		megafamily=FeatureMegafamily.MONETARY,
		compute_kind=FeatureComputeKind.PYTHON_CODE,
		output_type=LogicalDataType.NUMERIC,
		source_code=(
			"def compute(df, params):\n"
			"    return df['amount'] * 2.0\n"
		),
	)
	df = pd.DataFrame({"event_id": ["e1", "e2"], "user_id": ["u1", "u2"], "amount": [10.0, 20.0]})
	out_df, _ = BatchedFeatureScriptRunner().run_level(df, [feat], mode="fit_transform")
	assert list(out_df["safe_amount_ratio"]) == [20.0, 40.0]
	assert len(captured_envs) == 3

	for seen_env in captured_envs:
		assert seen_env is not None
		for k in secret_vars:
			assert k not in seen_env
		assert "PATH" in seen_env


def test_dataset_ingestion_finalize_handles_concurrent_raw_schema_lock_race():
	"""ISS-076 / INV-008: Concurrent first-time raw_schema lock race commits compatible inputs and rejects mismatched/extra-col inputs."""
	from usfds_core.domain.entities.system import Project
	from usfds_core.domain.exceptions import ResourceConflictError
	from usfds_core.repositories.in_memory_repos import (
		InMemoryDatasetArtifactRepository,
		InMemoryDatasetRepository,
		InMemoryProjectRepository,
	)
	from usfds_core.services.data_management.executor import DataIngestionExecutor
	from usfds_core.services.data_management.ingestion import DatasetIngestionService

	storage = InMemoryFileStorage()
	project_repo = InMemoryProjectRepository()
	dataset_repo = InMemoryDatasetRepository()
	artifact_repo = InMemoryDatasetArtifactRepository()

	project_id = uuid4()
	user_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=user_id, project_name="race-proj"))

	staged_a = "uploads/raw/race_a.csv"
	staged_b_ok = "uploads/raw/race_b_ok.csv"
	staged_b_extra = "uploads/raw/race_b_extra.csv"
	staged_b_bad = "uploads/raw/race_b_mismatch.csv"

	storage.save_bytes(staged_a, _sample_csv_bytes(10))
	storage.save_bytes(staged_b_ok, _sample_csv_bytes(12))
	storage.save_bytes(
		staged_b_extra,
		b"tx_id,acct,ts,amt,fraud_flag,extra_col\nev_1,u_1,2026-01-01T00:00:00Z,50.0,0,foo\n",
	)
	storage.save_bytes(
		staged_b_bad,
		b"tx_id,acct,ts\nev_1,u_1,2026-01-01T00:00:00Z\n",
	)

	svc = DatasetIngestionService(
		file_storage=storage,
		artifact_repo=artifact_repo,
		dataset_repo=dataset_repo,
		project_repo=project_repo,
	)

	# All 4 prepares observe unlocked project concurrently before any finalize runs
	prep_a = svc.prepare_import(staged_a, dataset_name="ds_a", project_id=project_id, user_id=user_id)
	prep_b_ok = svc.prepare_import(staged_b_ok, dataset_name="ds_b_ok", project_id=project_id, user_id=user_id)
	prep_b_extra = svc.prepare_import(staged_b_extra, dataset_name="ds_b_extra", project_id=project_id, user_id=user_id)
	prep_b_bad = svc.prepare_import(staged_b_bad, dataset_name="ds_b_bad", project_id=project_id, user_id=user_id)

	executor = DataIngestionExecutor(file_storage=storage)
	res_a = executor.execute(prep_a.payload)
	res_b_ok = executor.execute(prep_b_ok.payload)
	res_b_extra = executor.execute(prep_b_extra.payload)
	res_b_bad = executor.execute(prep_b_bad.payload)

	# Task A wins the lock
	ds_a, _ = svc.finalize_import(prep_a, res_a)
	locked_project = project_repo.get_by_id(project_id)
	assert locked_project is not None and locked_project.is_schema_locked
	assert locked_project.base_dataset_id == ds_a.dataset_id
	locked_schema_snapshot = dict(locked_project.raw_schema)

	# (a) Task B with matching schema succeeds without overwriting A's schema lock
	ds_b_ok, art_b_ok = svc.finalize_import(prep_b_ok, res_b_ok)
	assert ds_b_ok.dataset_id == prep_b_ok.dataset.dataset_id
	assert storage.exists(art_b_ok.storage_path)
	assert not storage.exists(staged_b_ok)
	assert project_repo.get_by_id(project_id).base_dataset_id == ds_a.dataset_id
	assert project_repo.get_by_id(project_id).raw_schema == locked_schema_snapshot

	# (b1) Task B with unstripped extra columns -> ResourceConflictError + orphan cleanup
	with pytest.raises(ResourceConflictError):
		svc.finalize_import(prep_b_extra, res_b_extra)
	assert not storage.exists(res_b_extra.storage_dest)

	# (b2) Task B with missing required columns -> ResourceConflictError + orphan cleanup
	with pytest.raises(ResourceConflictError):
		svc.finalize_import(prep_b_bad, res_b_bad)
	assert not storage.exists(res_b_bad.storage_dest)


def test_insight_report_service_separates_oltp_prepare_from_olap_execution():
	"""ISS-076 / INV-008: prepare_query_context & prepare_sar_context isolate all OLTP reads from OLAP execution."""
	from contextlib import contextmanager
	from datetime import datetime, timezone
	from usfds_core.domain.entities.case import AuditLog, BlacklistEntityType, Case, CaseStatus, EntityBlacklist
	from usfds_core.domain.entities.detection import DetectionJob
	from usfds_core.domain.entities.enums import DetectionJobStatus, RiskLevel, RuleAction
	from usfds_core.domain.entities.rule import Rule, RuleVersion
	from usfds_core.domain.entities.system import Project
	from usfds_core.repositories.in_memory_repos import (
		InMemoryDetectionJobRepository,
		InMemoryProjectRepository,
		InMemoryRuleRepository,
		InMemoryRuleVersionRepository,
	)
	from usfds_core.services.insight_report.olap_ports import (
		IAnalyticEngineProvider,
		IAnalyticQuerySession,
		ISqlDialect,
		build_case_row_records,
		render_named_params,
	)
	from usfds_core.services.insight_report.service import InsightReportService
	from usfds_core.services.warehouse.project_warehouse import create_bounded_duckdb_connection

	class _DuckDialect(ISqlDialect):
		def format_date_day(self, col: str) -> str:
			return f"strftime({col}, '%Y-%m-%d')"

		def format_date_grain(self, col: str, grain: str) -> str:
			return f"strftime(date_trunc('{grain}', {col}), '%Y-%m-%d')"

		def cast_float(self, expr: str) -> str:
			return f"CAST({expr} AS DOUBLE)"

		def cast_str(self, expr: str) -> str:
			return f"CAST({expr} AS VARCHAR)"

		def cast_int(self, expr: str) -> str:
			return f"CAST({expr} AS INTEGER)"

		def safe_cast_timestamp(self, expr: str) -> str:
			return f"TRY_CAST({expr} AS TIMESTAMP)"

		def array_length(self, col: str) -> str:
			return f"COALESCE(len({col}), 0)"

		def array_first(self, col: str) -> str:
			return f"list_extract({col}, 1)"

		def unnest_rule_codes_subquery(self, table: str, cols, where=None) -> str:
			where_sql = f" WHERE {where}" if where else ""
			return f"(SELECT unnest(rule_codes) AS code, {', '.join(cols)} FROM {table}{where_sql})"

	class _DuckSession(IAnalyticQuerySession):
		def __init__(self, conn, has_dataset_labels: bool):
			self._conn = conn
			self._dialect = _DuckDialect()
			self._has_dataset_labels = has_dataset_labels

		@property
		def dialect(self) -> ISqlDialect:
			return self._dialect

		@property
		def has_dataset_labels(self) -> bool:
			return self._has_dataset_labels

		def fetch_one(self, sql: str, params=None):
			if params:
				return self._conn.execute(render_named_params(sql, params, lambda n, _v: f"${n}"), params).fetchone()
			return self._conn.execute(sql).fetchone()

		def fetch_all(self, sql: str, params=None):
			if params:
				return self._conn.execute(render_named_params(sql, params, lambda n, _v: f"${n}"), params).fetchall()
			return self._conn.execute(sql).fetchall()

		def close(self) -> None:
			self._conn.close()

	class _DuckEngine(IAnalyticEngineProvider):
		def __init__(self, storage):
			self._storage = storage

		@property
		def engine_id(self) -> str:
			return "duckdb"

		@property
		def display_name(self) -> str:
			return "DuckDB (Test)"

		@property
		def requires_sync(self) -> bool:
			return False

		def is_available(self):
			return True, None

		def ensure_schema(self) -> None:
			return None

		def sync_job_facts(self, job, file_storage) -> int:
			ProjectWarehouse(file_storage).write_job_facts(job)
			return int(job.total_records or 0)

		def purge_project(self, project_id) -> None:
			return None

		@contextmanager
		def open_query_session(self, project_id, jobs, cases, label_source="VERIFIED_WITH_DATASET_FALLBACK", date_from=None, date_to=None):
			conn = create_bounded_duckdb_connection()
			try:
				wh = ProjectWarehouse(self._storage)
				wh.sync_missing_jobs(jobs)
				wh.load_fact_table(conn, jobs, date_from=date_from, date_to=date_to, table="facts")
				lbl_row = conn.execute("SELECT MAX(CASE WHEN has_label_col THEN 1 ELSE 0 END) FROM facts").fetchone()
				has_lbl = bool(lbl_row and lbl_row[0])
				conn.execute("""
					CREATE OR REPLACE TABLE v_cases (
						event_id VARCHAR, c_user_id VARCHAR, c_tx_timestamp TIMESTAMP, c_hour INTEGER, c_amount DOUBLE, c_model_score DOUBLE,
						c_final_action VARCHAR, c_rule_codes VARCHAR[], case_id VARCHAR, case_status VARCHAR,
						case_priority VARCHAR, resolution_reason VARCHAR, verified_label INTEGER,
						fb_job_id VARCHAR, fb_job_name VARCHAR, fb_job_created_at VARCHAR, fb_model_version_id VARCHAR,
						fb_amount DOUBLE, fb_model_score DOUBLE, fb_rule_action VARCHAR, fb_has_rule_hit INTEGER, fb_has_ai_hit INTEGER,
						c_device_id VARCHAR, c_ip_address VARCHAR, c_card_id VARCHAR, c_merchant_id VARCHAR, c_merchant_category VARCHAR
					)
				""")
				rows = build_case_row_records(cases)
				if rows:
					conn.executemany(
						"INSERT INTO v_cases VALUES (" + ", ".join(["?"] * 27) + ")",
						[
							(
								r.event_id, r.c_user_id, r.c_tx_timestamp, r.c_hour, r.c_amount, r.c_model_score,
								r.c_final_action, list(r.c_rule_codes), r.case_id, r.case_status,
								r.case_priority, r.resolution_reason, r.verified_label,
								r.fb_job_id, r.fb_job_name, r.fb_job_created_at, r.fb_model_version_id,
								r.fb_amount, r.fb_model_score, r.fb_rule_action, r.fb_has_rule_hit, r.fb_has_ai_hit,
								r.c_device_id, r.c_ip_address, r.c_card_id, r.c_merchant_id, r.c_merchant_category,
							)
							for r in rows
						],
					)
				conn.execute("""
					CREATE OR REPLACE TABLE v_transactions AS
					SELECT
						f.job_id, f.job_name, f.job_created_at, f.model_version_id, f.score_threshold, f.event_id,
						COALESCE(c.c_user_id, f.user_id) AS user_id,
						COALESCE(c.c_tx_timestamp, f.tx_timestamp) AS tx_timestamp,
						COALESCE(c.c_hour, f.hour_utc) AS hour_utc,
						COALESCE(c.c_amount, f.amount) AS amount,
						COALESCE(c.c_model_score, f.model_score) AS model_score,
						f.rule_action, COALESCE(c.c_final_action, f.final_action) AS final_action,
						CASE WHEN c.event_id IS NOT NULL THEN 1 ELSE f.is_flagged END AS is_flagged,
						CASE WHEN COALESCE(len(c.c_rule_codes), 0) > 0 THEN 1 ELSE f.has_rule_hit END AS has_rule_hit,
						f.has_ai_hit,
						list_sort(list_distinct(list_concat(COALESCE(f.rule_codes, []::VARCHAR[]), COALESCE(c.c_rule_codes, []::VARCHAR[])))) AS rule_codes,
						CASE WHEN c.event_id IS NULL THEN 0 ELSE 1 END AS has_case,
						COALESCE(c.case_id, '') AS case_id, COALESCE(c.case_status, '') AS case_status,
						COALESCE(c.case_priority, '') AS case_priority, COALESCE(c.resolution_reason, '') AS resolution_reason,
						COALESCE(c.verified_label, -1) AS verified_label, f.dataset_label AS dataset_label,
						CASE WHEN c.verified_label IS NOT NULL THEN c.verified_label WHEN f.dataset_label <> -1 THEN f.dataset_label ELSE -1 END AS effective_label,
						CASE WHEN c.verified_label IS NOT NULL THEN 'VERIFIED_CASE' WHEN f.dataset_label <> -1 THEN 'DATASET_FALLBACK' ELSE 'UNVERIFIED' END AS label_origin,
						NULLIF(TRIM(COALESCE(f.device_id, c.c_device_id, '')), '') AS device_id,
						NULLIF(TRIM(COALESCE(f.ip_address, c.c_ip_address, '')), '') AS ip_address,
						NULLIF(TRIM(COALESCE(f.card_id, c.c_card_id, '')), '') AS card_id,
						NULLIF(TRIM(COALESCE(f.merchant_id, c.c_merchant_id, '')), '') AS merchant_id,
						NULLIF(TRIM(COALESCE(f.merchant_category, c.c_merchant_category, '')), '') AS merchant_category
					FROM facts f LEFT JOIN v_cases c ON c.event_id = f.event_id
				""")
				yield _DuckSession(conn, has_lbl)
			finally:
				conn.close()

	class _CaseMem:
		def __init__(self, cases, logs):
			self._cases = cases
			self._logs = logs

		def get_by_id(self, cid):
			return next((c for c in self._cases if c.case_id == cid), None)

		def list_by_project(self, pid):
			return [c for c in self._cases if c.project_id == pid]

		def list_for_entity(self, pid, etype, eid):
			return [l for l in self._logs if l.project_id == pid and l.entity_type == etype and l.entity_id == eid]

	class _BlMem:
		def __init__(self, items):
			self._items = items

		def list_by_project(self, pid):
			return [b for b in self._items if b.project_id == pid]

	project_repo = InMemoryProjectRepository()
	job_repo = InMemoryDetectionJobRepository()
	rule_repo = InMemoryRuleRepository()
	rule_ver_repo = InMemoryRuleVersionRepository()
	storage = InMemoryFileStorage()

	project_id = uuid4()
	project_repo.save(Project(project_id=project_id, user_id=uuid4(), project_name="Insight Isolation"))
	r1 = Rule(project_id=project_id, rule_code="R_AMT", name="High Amount", description="High amount threshold")
	rv1 = RuleVersion(rule_id=r1.rule_id, version_number=1, condition={">=": [{"var": "amount"}, 1000]}, action=RuleAction.REJECT)
	r1.current_version_id = rv1.rule_version_id
	rule_repo.save(r1)
	rule_ver_repo.save(rv1)

	job_id = uuid4()
	pred_key = f"datasets/{project_id}/inferences/{job_id}/predictions.parquet"
	buf = io.BytesIO()
	pd.DataFrame([
		{"event_id": "TX-1", "user_id": "U1", "timestamp": "2026-11-01T02:00:00Z", "amount": 1500.0, "model_score": 0.9, "rule_action": "REJECT", "final_action": "REJECT", "is_flagged": 1, "triggered_rules": json.dumps(["R_AMT"]), "label": 1},
		{"event_id": "TX-2", "user_id": "U2", "timestamp": "2026-11-01T10:00:00Z", "amount": 40.0, "model_score": 0.1, "rule_action": "ALLOW", "final_action": "ALLOW", "is_flagged": 0, "triggered_rules": "[]", "label": 0},
	]).to_parquet(buf, index=False)
	storage.save_bytes(pred_key, buf.getvalue())
	job_repo.save(DetectionJob(
		job_id=job_id, project_id=project_id, job_name="Nov Scan", output_path=pred_key,
		score_threshold=0.5, status=DetectionJobStatus.COMPLETED, total_records=2, fraud_records=1,
	))

	case_obj = Case(
		project_id=project_id, event_id="TX-1", user_id="U1",
		tx_timestamp=datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc), amount=1500.0,
		final_action=RuleAction.REJECT, dataset_artifact_id=None, detection_job_id=job_id,
		case_code="CASE-2026-0001", model_score=0.9, status=CaseStatus.RESOLVED_FRAUD,
		priority=RiskLevel.CRITICAL, resolution_reason="AMOUNT_SPIKE",
	)
	case_mem = _CaseMem(
		[case_obj],
		[AuditLog(project_id=project_id, entity_type="CASE", entity_id=str(case_obj.case_id), action="RESOLVE_FRAUD", actor="analyst", note="confirmed")],
	)
	bl_mem = _BlMem([EntityBlacklist(project_id=project_id, entity_type=BlacklistEntityType.USER_ID, entity_value="U1", reason="fraud", created_by="analyst")])

	engine = _DuckEngine(storage)
	svc = InsightReportService(
		project_repo=project_repo,
		detection_job_repo=job_repo,
		case_repo=case_mem,
		blacklist_repo=bl_mem,
		audit_repo=case_mem,
		rule_repo=rule_repo,
		rule_version_repo=rule_ver_repo,
		file_storage=storage,
		analytic_engine=engine,
	)

	query_ctx = svc.prepare_query_context(project_id=project_id)
	sar_ctx = svc.prepare_sar_context(project_id=project_id, case_id=case_obj.case_id)

	# Destroy OLTP service instance / repos to prove Phase 2 has ZERO OLTP dependency
	del svc

	overview = InsightReportService.execute_prepared_report("overview", engine, query_ctx=query_ctx)
	assert "available_jobs" in overview and len(overview["available_jobs"]) == 1

	eff = InsightReportService.execute_prepared_report("effectiveness", engine, query_ctx=query_ctx)
	assert "summary" in eff or "rules" in eff or isinstance(eff, dict)

	patterns = InsightReportService.execute_prepared_report("patterns", engine, query_ctx=query_ctx)
	assert isinstance(patterns, dict)

	custom = InsightReportService.execute_prepared_report(
		"custom_query",
		engine,
		query_ctx=query_ctx,
		spec={"measures": ["tx_count"], "dimensions": ["final_action"], "chart_type": "BAR"},
	)
	assert "rows" in custom and len(custom["rows"]) >= 1

	exec_sum = InsightReportService.execute_prepared_report("executive_summary", engine, query_ctx=query_ctx)
	assert "markdown_preview" in exec_sum

	sar_bytes, sar_name, sar_mime = InsightReportService.execute_prepared_report(
		"export", engine, sar_ctx=sar_ctx, report_type="sar", file_format="md",
	)
	assert sar_bytes and sar_name.endswith(".md") and "markdown" in sar_mime

	exec_bytes, exec_name, _ = InsightReportService.execute_prepared_report(
		"export", engine, query_ctx=query_ctx, report_type="executive", file_format="json",
	)
	assert exec_bytes and exec_name.endswith(".json")


def test_create_bounded_duckdb_connection_respects_env_memory_limit_and_threads(monkeypatch):
	"""ISS-082: create_bounded_duckdb_connection defaults to 2GB/2 threads and honors USFDS_DUCKDB_* env vars."""
	from usfds_core.services.warehouse.project_warehouse import create_bounded_duckdb_connection

	monkeypatch.delenv("USFDS_DUCKDB_MEMORY_LIMIT", raising=False)
	monkeypatch.delenv("USFDS_DUCKDB_THREADS", raising=False)
	conn_default = create_bounded_duckdb_connection()
	try:
		mem_default = str(conn_default.execute("SELECT current_setting('memory_limit')").fetchone()[0])
		thr_default = int(conn_default.execute("SELECT current_setting('threads')").fetchone()[0])
		assert "1.8 GiB" in mem_default or "1.9 GiB" in mem_default or "2.0 GiB" in mem_default or "2GB" in mem_default, mem_default
		assert thr_default == 2
	finally:
		conn_default.close()

	monkeypatch.setenv("USFDS_DUCKDB_MEMORY_LIMIT", "1GB")
	monkeypatch.setenv("USFDS_DUCKDB_THREADS", "1")
	conn_env = create_bounded_duckdb_connection(preserve_insertion_order=False)
	try:
		mem_env = str(conn_env.execute("SELECT current_setting('memory_limit')").fetchone()[0])
		thr_env = int(conn_env.execute("SELECT current_setting('threads')").fetchone()[0])
		preserve_val = conn_env.execute("SELECT current_setting('preserve_insertion_order')").fetchone()[0]
		assert "MiB" in mem_env or "0.9 GiB" in mem_env or "1.0 GiB" in mem_env or "1GB" in mem_env, mem_env
		assert thr_env == 1
		assert preserve_val is False
	finally:
		conn_env.close()


def test_batch_inference_evaluate_hybrid_decisions_avoids_full_to_dict_and_fragmentation(monkeypatch):
	"""ISS-087 / ISS-088: _evaluate_hybrid_decisions avoids full to_dict and column-by-column fragmentation."""
	import json
	import warnings
	import numpy as np
	import pandas as pd
	from usfds_core.domain.schemas.inference_payload import ActiveRuleSnapshot
	from usfds_core.services.inference.executor import BatchInferenceExecutor

	cols = {
		"event_id": ["E1", "E2", "E3", "E4"],
		"user_id": ["U1", "U2", "U3", "U4"],
		"timestamp": ["2026-10-01 00:00:00"] * 4,
		"amount": [50.0, 900.0, 120.0, 1500.0],
	}
	for i in range(400):
		cols[f"f_{i}"] = [float(i + r) for r in range(4)]
	raw_df = pd.DataFrame(cols)
	enr_cols = {
		"event_id": raw_df["event_id"],
		"user_id": raw_df["user_id"],
		"timestamp": raw_df["timestamp"],
		"amount": raw_df["amount"],
		"is_night": [False, True, False, False],
	}
	enriched_df = pd.DataFrame(enr_cols)
	rules = [
		ActiveRuleSnapshot(
			rule_id="r1",
			rule_version_id="rv1",
			rule_code="R-HIGH",
			rule_name="High amount",
			action="REJECT",
			condition={">": [{"var": "amount"}, 1000]},
		),
		ActiveRuleSnapshot(
			rule_id="r2",
			rule_version_id="rv2",
			rule_code="R-NIGHT",
			rule_name="Night high",
			action="REVIEW",
			condition={"and": [{"==": [{"var": "enriched.is_night"}, True]}, {">": [{"var": "raw.amount"}, 500]}]},
		),
	]
	scores = np.array([0.05, 0.2, 0.1, 0.9], dtype=float)
	executor = BatchInferenceExecutor(file_storage=InMemoryFileStorage())

	def _forbid_to_dict(self, *args, **kwargs):
		raise AssertionError("pd.DataFrame.to_dict must not be called in _evaluate_hybrid_decisions")

	monkeypatch.setattr(pd.DataFrame, "to_dict", _forbid_to_dict)

	with warnings.catch_warnings(record=True) as caught:
		warnings.simplefilter("always", pd.errors.PerformanceWarning)
		result_df, summary = executor._evaluate_hybrid_decisions(
			raw_df=raw_df,
			enriched_df=enriched_df,
			model_scores=scores,
			has_model=True,
			threshold=0.5,
			use_rules=True,
			active_rules=rules,
		)

	perf_warnings = [w for w in caught if issubclass(w.category, pd.errors.PerformanceWarning)]
	assert not perf_warnings, f"Unexpected PerformanceWarnings: {[str(w.message) for w in perf_warnings]}"
	assert list(result_df["final_action"]) == ["ALLOW", "REVIEW", "ALLOW", "REJECT"]
	assert list(result_df["is_flagged"]) == [0, 1, 0, 1]
	assert list(result_df["triggered_rules"]) == ["[]", '["R-NIGHT"]', "[]", '["R-HIGH"]']
	assert result_df.loc[0, "raw_attributes"] is None
	assert result_df.loc[2, "raw_attributes"] is None
	parsed_flagged = json.loads(result_df.loc[1, "raw_attributes"])
	assert parsed_flagged["event_id"] == "E2"
	assert parsed_flagged["f_0"] == 1.0
	assert "f_399" in result_df.columns
	assert summary["reject_count"] == 1
	assert summary["review_count"] == 1
	assert summary["allow_count"] == 2
