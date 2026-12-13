"""Acceptance tests for pure DB-free compute executors and 3-phase service boundaries (ISS-074)."""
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
	"""ISS-074 / P-03 / INV-004: DataIngestionExecutor & SchemaMappingExecutor run purely over PresignedUrlStorage."""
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
	"""ISS-074 / P-03 / INV-005: FeatureEngineeringExecutor, PluginDryRunExecutor & RuleExecutor.backtest_from_storage need 0 DB."""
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
	"""ISS-074 / C5 / INV-008: BatchInferenceExecutor writes warehouse facts in Phase 2 and never fails on warehouse error."""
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
	"""ISS-074 / INV-004: Subprocess runners strip USFDS_* and DB/S3 secrets from os.environ."""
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

