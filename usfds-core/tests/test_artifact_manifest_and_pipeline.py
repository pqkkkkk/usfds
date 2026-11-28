import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.preprocessing import StandardScaler

from usfds_core.domain.entities.dataset import DatasetArtifact
from usfds_core.domain.entities.detection import Deployment, Pipeline
from usfds_core.domain.entities.enums import (
	DeploymentEnvironment,
	DeploymentStatus,
	DetectionJobStatus,
	ExecutionType,
	PipelineStage,
	TrainingRunStatus,
	ValidationStatus,
)
from usfds_core.domain.entities.model import Model, ModelVersion
from usfds_core.domain.schemas.training_config import TrainingRunConfig
from usfds_core.domain.schemas.training_payload import TrainingRunPayload
from usfds_core.repositories.in_memory_repos import (
	InMemoryDatasetArtifactRepository,
	InMemoryDetectionJobRepository,
	InMemoryModelRepository,
	InMemoryModelVersionRepository,
	InMemoryPipelineRepository,
	InMemoryTrainingRunRepository,
)
from usfds_core.services.inference.executor import BatchInferenceExecutor, apply_domain_feature_engineers
from usfds_core.services.inference.inference_service import InferenceService
from usfds_core.services.training.dispatchers.local_dispatcher import SynchronousRunDispatcher
from usfds_core.services.training.dispatchers.routing_dispatcher import RoutingTrainingDispatcher
from usfds_core.services.training.executor import TrainingRunExecutor
from usfds_core.services.training.notifiers.base_notifier import CallbackResultNotifier
from usfds_core.services.training.plugins.register import ModelPluginRegistrationService
from usfds_core.services.training.providers.base_provider import IRemoteComputeProvider, RemoteProviderRegistry
from usfds_core.services.training.training_service import TrainingOrchestrationService
from usfds_core.storage.base_storage import IFileStorage
from usfds_core.storage.in_memory_storage import InMemoryFileStorage


class _ScaleFeaturePipeline:
	"""Minimal PRE_PROCESSED fitted pipeline transformer doubling numeric feature `tx_val`."""

	def transform(self, df: pd.DataFrame) -> pd.DataFrame:
		out = df.copy()
		if "tx_val" in out.columns:
			out["tx_val"] = out["tx_val"].astype(float) * 2.0
		return out


class _AddDoubledFE:
	def transform(self, df: pd.DataFrame) -> pd.DataFrame:
		out = df.copy()
		out["tx_val_doubled"] = out["tx_val"] * 2.0
		return out


class _StubPresignedStorage(IFileStorage):
	def __init__(self) -> None:
		self._mem = InMemoryFileStorage()

	def save_bytes(self, file_path: str, data: bytes) -> str:
		return self._mem.save_bytes(file_path, data)

	def read_bytes(self, file_path: str) -> bytes:
		return self._mem.read_bytes(file_path)

	def exists(self, file_path: str) -> bool:
		return self._mem.exists(file_path)

	def generate_presigned_download_url(self, file_path: str, expires_in: int = 3600) -> str:
		return f"https://presigned.local/read/{file_path}"

	def generate_presigned_upload_url(self, file_path: str, expires_in: int = 3600) -> str:
		return f"https://presigned.local/write/{file_path}"


class TestArtifactManifestCompanionsAndSinglePassFE(unittest.TestCase):
	def setUp(self):
		self.storage = InMemoryFileStorage()
		self.model_repo = InMemoryModelRepository()
		self.run_repo = InMemoryTrainingRunRepository()
		self.version_repo = InMemoryModelVersionRepository()
		self.artifact_repo = InMemoryDatasetArtifactRepository()
		self.pipeline_repo = InMemoryPipelineRepository()
		self.job_repo = InMemoryDetectionJobRepository()

	def _build_parquet_bytes(self, df: pd.DataFrame) -> bytes:
		buf = io.BytesIO()
		df.to_parquet(buf, index=False)
		return buf.getvalue()

	def test_manifest_companions_dynamic_non_ml_and_xgboost_json_inference(self):
		# 1. Seed PRE_PROCESSED ancestor with fitted_pipeline.joblib and dynamic non_ml_columns
		ds_id = uuid4()
		prep_pipe_uri = f"datasets/{ds_id}/preprocessed/fitted_pipeline.joblib"
		pipe_buf = io.BytesIO()
		joblib.dump(_ScaleFeaturePipeline(), pipe_buf)
		self.storage.save_bytes(prep_pipe_uri, pipe_buf.getvalue())

		df_train = pd.DataFrame(
			{
				"event_id": [f"E{i}" for i in range(40)],
				"timestamp": pd.date_range("2026-10-01", periods=40, freq="h").astype(str),
				"user_id": [f"U{i % 5}" for i in range(40)],
				"partner_account_token": [f"TOK_{i}" for i in range(40)],
				"tx_val": [10.0 + (i % 5) * 100.0 for i in range(40)],
				"is_fraud": [1 if i % 5 == 4 else 0 for i in range(40)],
			}
		)
		train_uri = f"datasets/{ds_id}/preprocessed/train.parquet"
		test_uri = f"datasets/{ds_id}/preprocessed/test.parquet"
		self.storage.save_bytes(train_uri, self._build_parquet_bytes(df_train))
		self.storage.save_bytes(test_uri, self._build_parquet_bytes(df_train.iloc[:10].copy()))

		prep_art = DatasetArtifact(
			dataset_id=ds_id,
			pipeline_stage=PipelineStage.PRE_PROCESSED,
			storage_path=f"datasets/{ds_id}/preprocessed",
			output_paths={"train": train_uri, "test": test_uri, "pipeline": prep_pipe_uri},
			validation_status=ValidationStatus.PASSED,
			validation_report={
				"target_column": "is_fraud",
				"non_ml_columns": ["partner_account_token"],
			},
			row_count=len(df_train),
		)
		self.artifact_repo.save(prep_art)

		xgb_model = Model(
			model_name="xgboost",
			user_id=uuid4(),
			execution_type=ExecutionType.BUILTIN,
			default_hyperparameters={"n_estimators": 4, "max_depth": 2},
		)
		self.model_repo.save(xgb_model)

		service_ref = {}
		executor = TrainingRunExecutor(
			file_storage=self.storage,
			notifier=CallbackResultNotifier(lambda res: service_ref["svc"].handle_training_completion(res)),
		)
		dispatcher = SynchronousRunDispatcher(executor_func=executor.run)
		train_svc = TrainingOrchestrationService(
			model_repo=self.model_repo,
			training_run_repo=self.run_repo,
			model_version_repo=self.version_repo,
			dataset_artifact_repo=self.artifact_repo,
			file_storage=self.storage,
			dispatcher=dispatcher,
		)
		service_ref["svc"] = train_svc

		run = train_svc.prepare_and_dispatch(
			TrainingRunConfig(
				model_id=xgb_model.model_id,
				dataset_artifact_id=prep_art.artifact_id,
				run_name="xgb-companions",
			)
		)
		completed = self.run_repo.get_by_id(run.run_id)
		self.assertEqual(completed.status, TrainingRunStatus.COMPLETED, completed.error_message)
		version = self.version_repo.get_by_id(completed.version_id)
		run_folder = str(Path(version.artifact_uri).parent).replace("\\", "/")

		# Check companion fitted_pipeline.joblib + manifest.json + model.json exist
		self.assertTrue(self.storage.exists(f"{run_folder}/fitted_pipeline.joblib"))
		self.assertTrue(self.storage.exists(f"{run_folder}/artifact_manifest.json"))
		self.assertTrue(self.storage.exists(f"{run_folder}/model.json"))
		manifest = json.loads(self.storage.read_bytes(f"{run_folder}/artifact_manifest.json").decode("utf-8"))
		self.assertEqual(manifest["companions"].get("fitted_pipeline"), "fitted_pipeline.joblib")
		self.assertIn("partner_account_token", manifest["non_ml_columns"])

		# Deploy pointing to model.json (xgboost_json format) and verify batch + online chain fitted_pipeline -> preprocessor
		json_version = ModelVersion(
			project_id=version.project_id,
			model_id=version.model_id,
			semver="1.0.1",
			artifact_uri=f"{run_folder}/model.json",
		)
		self.version_repo.save(json_version)
		dep = Deployment(
			version_id=json_version.version_id,
			deployment_name="xgb-json-dep",
			environment=DeploymentEnvironment.PRODUCTION,
			status=DeploymentStatus.RUNNING,
		)
		self.pipeline_repo.register_pipeline(
			dep.deployment_id,
			Pipeline(
				preprocessed_dataset_artifact=prep_art,
				model_version=json_version,
				deployment=dep,
			),
		)

		inf_svc = InferenceService(
			pipeline_repo=self.pipeline_repo,
			file_storage=self.storage,
			detection_job_repo=self.job_repo,
		)
		batch_uri = f"datasets/{ds_id}/batch_in.parquet"
		self.storage.save_bytes(batch_uri, self._build_parquet_bytes(df_train.drop(columns=["is_fraud"]).head(5)))
		job = inf_svc.batch_inference(
			project_id=uuid4(),
			deployment_id=dep.deployment_id,
			input_path=batch_uri,
		)
		finished = self.job_repo.get_by_id(job.job_id)
		self.assertEqual(finished.status, DetectionJobStatus.COMPLETED, finished.error_message)

		online_res = inf_svc.online_inference(
			deployment_id=dep.deployment_id,
			event={
				"event_id": "TX_ONL_1",
				"timestamp": "2026-10-01 00:00:00",
				"user_id": "U1",
				"partner_account_token": "TOK_SECRET",
				"tx_val": 410.0,
			},
		)
		self.assertIn("probability", online_res)

	def test_single_pass_batch_feature_engineering_for_hybrid_model_and_rules(self):
		# Verify apply_domain_feature_engineers runs exactly once when both model and rules are active
		ds_id = uuid4()
		run_id = uuid4()
		model_id = uuid4()
		model_dir = f"models/{model_id}/runs/{run_id}"
		from sklearn.ensemble import RandomForestClassifier

		X_fit = np.array([[10.0, 20.0], [200.0, 400.0], [15.0, 30.0], [300.0, 600.0]])
		y_fit = np.array([0, 1, 0, 1])
		prep = ColumnTransformer([("num", StandardScaler(), ["tx_val", "tx_val_doubled"])], remainder="drop")
		X_proc = prep.fit_transform(pd.DataFrame(X_fit, columns=["tx_val", "tx_val_doubled"]))
		clf = RandomForestClassifier(n_estimators=2, random_state=42).fit(X_proc, y_fit)

		b1, b2 = io.BytesIO(), io.BytesIO()
		joblib.dump(clf, b1)
		joblib.dump(prep, b2)

		b3 = io.BytesIO()
		joblib.dump({"custom": _AddDoubledFE()}, b3)
		self.storage.save_bytes(f"{model_dir}/model.joblib", b1.getvalue())
		self.storage.save_bytes(f"{model_dir}/preprocessor.joblib", b2.getvalue())
		fe_uri = f"datasets/{ds_id}/fe/fitted_feature_engineers.joblib"
		self.storage.save_bytes(fe_uri, b3.getvalue())

		input_uri = f"datasets/{ds_id}/in.parquet"
		self.storage.save_bytes(
			input_uri,
			self._build_parquet_bytes(pd.DataFrame({"event_id": ["T1", "T2"], "tx_val": [10.0, 300.0]})),
		)

		dep_id = uuid4()
		ver = ModelVersion(project_id=uuid4(), model_id=model_id, semver="1.0.0", artifact_uri=f"{model_dir}/model.joblib")
		dep = Deployment(deployment_id=dep_id, version_id=ver.version_id, deployment_name="hybrid", environment=DeploymentEnvironment.PRODUCTION, status=DeploymentStatus.RUNNING)
		fe_art = DatasetArtifact(dataset_id=ds_id, pipeline_stage=PipelineStage.FEATURE_ENGINEERED, storage_path=f"datasets/{ds_id}/fe", output_paths={"feature_engineers": fe_uri})
		self.pipeline_repo.register_pipeline(dep_id, Pipeline(feature_engineered_dataset_artifact=fe_art, model_version=ver, deployment=dep))

		from usfds_core.domain.entities.enums import RuleAction, RuleStatus
		from usfds_core.domain.entities.rule import Rule, RuleVersion
		rule = Rule(project_id=ver.project_id, user_id=uuid4(), rule_code="R1", name="R1", description="rule", status=RuleStatus.ACTIVE)
		rv = RuleVersion(rule_id=rule.rule_id, version_number=1, condition={">": [{"var": "tx_val_doubled"}, 100]}, action=RuleAction.REJECT)

		from usfds_core.domain.schemas.inference_payload import ActiveRuleSnapshot, BatchInferencePayload
		batch_exec = BatchInferenceExecutor(file_storage=self.storage)
		payload = BatchInferencePayload(
			job_id=uuid4(),
			project_id=ver.project_id,
			deployment_id=dep_id,
			input_path=input_uri,
			output_storage_path=f"datasets/{ds_id}/out.parquet",
			model_artifact_uri=f"{model_dir}/model.joblib",
			model_prep_artifact_path=f"{model_dir}/preprocessor.joblib",
			fe_artifact_path=fe_uri,
			use_rules=True,
			active_rules=[
				ActiveRuleSnapshot(
					rule_id=str(rule.rule_id),
					rule_version_id=str(rv.rule_version_id),
					rule_code=rule.rule_code,
					rule_name=rule.name,
					action=rv.action.value,
					condition=rv.condition,
				)
			],
		)

		with patch(
			"usfds_core.services.inference.executor.apply_domain_feature_engineers",
			wraps=apply_domain_feature_engineers,
		) as spy_fe:
			res = batch_exec.run(payload)

		self.assertTrue(res.is_success, res.error_message)
		self.assertEqual(spy_fe.call_count, 1)

	def test_routing_dispatcher_presigned_urls_include_manifest_and_dataset_prep(self):
		presigned = _StubPresignedStorage()
		captured = []

		class _FakeRemoteProvider(IRemoteComputeProvider):
			provider_id = "modal"
			display_name = "Modal"

			def is_available(self):
				return True, None

			def submit(self, job_spec):
				captured.append(job_spec)
				return "ext-1"

			def poll(self, external_job_id):
				from usfds_core.domain.schemas.training_payload import RemoteJobStatus
				return RemoteJobStatus(state="COMPLETED")

		registry = RemoteProviderRegistry()
		registry.register(_FakeRemoteProvider())
		dispatcher = RoutingTrainingDispatcher(
			local_dispatcher=SynchronousRunDispatcher(
				executor_func=TrainingRunExecutor(file_storage=presigned).run,
			),
			provider_registry=registry,
			file_storage=presigned,
		)
		payload = TrainingRunPayload(
			run_id=uuid4(),
			model_id=uuid4(),
			model_name="custom_modal_model",
			execution_type="SCRIPT",
			entrypoint_uri="plugins/x/train.py",
			train_storage_path="datasets/1/train.parquet",
			dataset_prep_artifact_path="datasets/1/fitted_pipeline.joblib",
			target_column="label",
			compute_target="modal",
		)
		dispatcher.dispatch_run(payload)
		self.assertEqual(len(captured), 1)
		job_spec = captured[0]
		self.assertIn("datasets/1/fitted_pipeline.joblib", job_spec.read_urls)
		model_prefix = f"models/{payload.model_id}/runs/{payload.run_id}"
		self.assertIn(f"{model_prefix}/fitted_pipeline.joblib", job_spec.write_urls)
		self.assertIn(f"{model_prefix}/artifact_manifest.json", job_spec.write_urls)
		self.assertIn(f"{model_prefix}/model.json", job_spec.write_urls)

	def test_register_from_zip_flattens_nested_dir_with_custom_entrypoint(self):
		buf = io.BytesIO()
		with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
			zf.writestr(
				"nested_plugin/manifest.yaml",
				"name: custom_entry_plugin\n"
				"version: 1.0.0\n"
				"entrypoint: src/train.py\n"
				"framework: custom\n"
				"artifact_format: plugin_bundle_zip\n"
				"primary_artifact_filename: model_bundle.zip\n",
			)
			zf.writestr(
				"nested_plugin/src/train.py",
				"def run_training(train_file, test_file, artifact_dir, target_column, hyperparameters):\n"
				"    return {'y_true': [0, 1], 'y_prob': [0.1, 0.9]}\n"
				"def run_inference(input_file, artifact_dir):\n"
				"    return [0.5]\n",
			)

		class _PassValidator:
			def validate(self, plugin_dir: Path, manifest=None):
				from usfds_core.domain.schemas.model_plugin import ModelPluginManifest, PluginValidationResult
				assert (plugin_dir / "src" / "train.py").exists()
				resolved_manifest = manifest or ModelPluginManifest(
					model_name="custom_entry_plugin",
					version="1.0.0",
					entrypoint="src/train.py",
				)
				return PluginValidationResult(
					is_valid=True,
					static_check_passed=True,
					dry_run_train_passed=True,
					dry_run_inference_passed=True,
					manifest=resolved_manifest,
				)

		svc = ModelPluginRegistrationService(
			model_repo=self.model_repo,
			file_storage=self.storage,
			validator=_PassValidator(),
		)
		model, vr = svc.register_from_zip(zip_bytes=buf.getvalue(), user_id=uuid4())
		self.assertTrue(vr.is_valid)
		self.assertTrue(model.entrypoint_uri.endswith("plugin_source.zip"))
		with zipfile.ZipFile(io.BytesIO(self.storage.read_bytes(model.entrypoint_uri)), "r") as zf:
			self.assertIn("src/train.py", zf.namelist())


if __name__ == "__main__":
	unittest.main()
