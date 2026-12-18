import hashlib
import json
import logging
from pathlib import Path
import time
from typing import Dict, List, Optional, Union

from usfds_core.domain.schemas.training_payload import TrainingRunPayload, TrainingRunResult
from usfds_core.services.training.models.trainer_factory import ModelTrainerFactory
from usfds_core.services.training.notifiers.base_notifier import ITrainingResultNotifier
from usfds_core.services.training.plugins.register import (
    extract_zip_bytes_to_directory,
    package_model_bundle_bytes,
)
from usfds_core.services.training.workspace import TrainingRunWorkspace
from usfds_core.storage.base_storage import IFileStorage

logger = logging.getLogger(__name__)


class TrainingRunExecutor:
    """Worker-side training run execution engine, manages the training run lifecycle.
    Operates without direct database access.
    """

    def __init__(
        self,
        file_storage: IFileStorage,
        notifier: Optional[ITrainingResultNotifier] = None,
    ):
        self.file_storage = file_storage
        self.notifier = notifier

    def _read_bytes(self, path_or_uri: Union[str, Path]) -> bytes:
        """Read bytes from IFileStorage."""
        return self.file_storage.read_bytes(str(path_or_uri))

    def _resolve_script_entrypoint(
        self,
        entrypoint_uri: Optional[str],
        workspace: TrainingRunWorkspace,
    ) -> Optional[str]:
        """If entrypoint_uri refers to a zip package in IFileStorage, extract it into workspace.plugin_src_dir."""
        if not entrypoint_uri:
            return None

        local_p = Path(entrypoint_uri)
        if local_p.exists():
            return str(local_p.resolve())

        if self.file_storage.exists(entrypoint_uri):
            raw_bytes = self.file_storage.read_bytes(entrypoint_uri)
            if entrypoint_uri.lower().endswith(".zip"):
                extract_zip_bytes_to_directory(raw_bytes, workspace.plugin_src_dir)
                return str(workspace.plugin_src_dir.resolve())
            else:
                target_py = workspace.plugin_src_dir / Path(entrypoint_uri).name
                target_py.parent.mkdir(parents=True, exist_ok=True)
                target_py.write_bytes(raw_bytes)
                return str(target_py.resolve())

        return entrypoint_uri

    def run(self, payload: TrainingRunPayload) -> TrainingRunResult:
        """Execute the training workflow: download data -> train -> upload artifacts -> notify."""
        start_time = time.time()
        workspace = TrainingRunWorkspace(run_id=payload.run_id)

        try:
            workspace.initialize()

            logger.info(f"Downloading training data from {payload.train_storage_path}...")
            train_bytes = self._read_bytes(payload.train_storage_path)
            with open(workspace.train_data_path, "wb") as f:
                f.write(train_bytes)

            if payload.test_storage_path:
                logger.info(f"Downloading test data from {payload.test_storage_path}...")
                test_bytes = self._read_bytes(payload.test_storage_path)
                with open(workspace.test_data_path, "wb") as f:
                    f.write(test_bytes)

            with open(workspace.config_path, "w", encoding="utf-8") as f:
                json.dump(payload.model_dump(mode="json"), f, indent=2)

            resolved_entrypoint = self._resolve_script_entrypoint(payload.entrypoint_uri, workspace)

            # Resolve trainer & run training
            trainer = ModelTrainerFactory.create_trainer(
                execution_type=payload.execution_type,
                model_name=payload.model_name,
                entrypoint_uri=resolved_entrypoint,
                timeout_seconds=payload.timeout_seconds,
            )

            metrics = trainer.train(
                workspace=workspace,
                target_column=payload.target_column,
                hyperparameters=payload.hyperparameters,
                non_ml_columns=payload.non_ml_columns,
                preprocessing_config=payload.preprocessing_config,
                selected_features=payload.selected_features,
            )

            # Upload model artifacts & enforce declared primary artifact contract
            model_files = [p for p in workspace.model_dir.rglob("*") if p.is_file()]
            if not model_files:
                raise FileNotFoundError(f"No model artifacts found in {workspace.model_dir}")

            run_prefix = f"models/{payload.model_id}/runs/{payload.run_id}"
            primary_filename = payload.primary_artifact_filename or getattr(trainer, "primary_artifact_filename", "model.joblib")
            primary_format = payload.artifact_format or getattr(trainer, "artifact_format", "joblib")
            framework = getattr(
                trainer,
                "framework",
                "xgboost" if "xgboost" in payload.model_name.lower() else ("custom" if str(payload.execution_type).upper() == "SCRIPT" else "scikit-learn"),
            )
            export_specs = list(getattr(trainer, "export_artifacts", []) or [])

            has_plugin_dir = (
                str(payload.execution_type).upper() == "SCRIPT"
                and workspace.plugin_src_dir.exists()
                and any(workspace.plugin_src_dir.iterdir())
            )
            is_script_plugin = (
                has_plugin_dir
                and primary_format == "plugin_bundle_zip"
                and primary_filename == "model_bundle.zip"
            )

            main_artifact_uri = None
            main_checksum = None
            exports_manifest: List[Dict[str, str]] = []
            companions_manifest: Dict[str, str] = {}

            if is_script_plugin:
                # Package self-contained model_bundle.zip for SCRIPT plugins without uploading arbitrary auxiliary files individually
                bundle_bytes = package_model_bundle_bytes(
                    artifact_dir=workspace.model_dir,
                    plugin_src_dir=workspace.plugin_src_dir,
                )
                bundle_uri = f"{run_prefix}/{primary_filename}"
                self.file_storage.save_bytes(bundle_uri, bundle_bytes)
                main_artifact_uri = bundle_uri
                main_checksum = hashlib.sha256(bundle_bytes).hexdigest()
                if (workspace.model_dir / "preprocessor.joblib").exists():
                    companions_manifest["preprocessor"] = "preprocessor.joblib"
            else:
                primary_local_path = workspace.model_dir / primary_filename
                if not primary_local_path.exists():
                    raise FileNotFoundError(
                        f"Declared primary artifact '{primary_filename}' not found in {workspace.model_dir}"
                    )

                export_map = {fname: fmt for fname, fmt in export_specs}
                for file_path in model_files:
                    with open(file_path, "rb") as mf:
                        artifact_bytes = mf.read()
                    storage_uri = f"{run_prefix}/{file_path.name}"
                    self.file_storage.save_bytes(storage_uri, artifact_bytes)

                    if file_path.name == primary_filename:
                        main_artifact_uri = storage_uri
                        main_checksum = hashlib.sha256(artifact_bytes).hexdigest()
                    elif file_path.name in export_map:
                        exports_manifest.append(
                            {
                                "filename": file_path.name,
                                "artifact_format": export_map[file_path.name],
                                "uri": storage_uri,
                            }
                        )
                    if file_path.name == "preprocessor.joblib":
                        companions_manifest["preprocessor"] = "preprocessor.joblib"

            # Copy PRE_PROCESSED fitted_pipeline.joblib into model run folder when present
            if payload.dataset_prep_artifact_path:
                try:
                    prep_bytes = self._read_bytes(payload.dataset_prep_artifact_path)
                    prep_uri = f"{run_prefix}/fitted_pipeline.joblib"
                    self.file_storage.save_bytes(prep_uri, prep_bytes)
                    companions_manifest["fitted_pipeline"] = "fitted_pipeline.joblib"
                except Exception as prep_ex:
                    logger.warning(f"Failed to bundle fitted_pipeline.joblib into model run: {prep_ex}")

            # Copy fitted_feature_engineers.joblib and column_mapping.json into the model run folder for self-contained inference
            if payload.fe_artifact_path:
                try:
                    fe_bytes = self._read_bytes(payload.fe_artifact_path)
                    fe_uri = f"{run_prefix}/fitted_feature_engineers.joblib"
                    self.file_storage.save_bytes(fe_uri, fe_bytes)
                    companions_manifest["feature_engineer"] = "fitted_feature_engineers.joblib"
                except Exception as fe_ex:
                    logger.warning(f"Failed to bundle fitted_feature_engineers.joblib into model run: {fe_ex}")

            if payload.column_mapping:
                try:
                    cm_bytes = json.dumps(payload.column_mapping, indent=2).encode("utf-8")
                    cm_uri = f"{run_prefix}/column_mapping.json"
                    self.file_storage.save_bytes(cm_uri, cm_bytes)
                    companions_manifest["column_mapping"] = "column_mapping.json"
                except Exception as cm_ex:
                    logger.warning(f"Failed to bundle column_mapping.json into model run: {cm_ex}")

            manifest_payload = {
                "schema_version": 1,
                "framework": framework,
                "primary_artifact": primary_filename,
                "artifact_format": primary_format,
                "exports": exports_manifest,
                "companions": companions_manifest,
                "non_ml_columns": list(payload.non_ml_columns or []),
            }
            manifest_bytes = json.dumps(manifest_payload, indent=2).encode("utf-8")
            (workspace.model_dir / "artifact_manifest.json").write_bytes(manifest_bytes)
            self.file_storage.save_bytes(f"{run_prefix}/artifact_manifest.json", manifest_bytes)

            # Upload metrics.json to persistent storage
            metrics_uri = None
            if workspace.metrics_path.exists():
                with open(workspace.metrics_path, "rb") as mf:
                    metrics_bytes = mf.read()
                metrics_uri = f"models/{payload.model_id}/runs/{payload.run_id}/metrics.json"
                self.file_storage.save_bytes(metrics_uri, metrics_bytes)

            # Upload eval_predictions.parquet to persistent storage
            eval_predictions_uri = None
            if workspace.eval_predictions_path.exists():
                with open(workspace.eval_predictions_path, "rb") as epf:
                    eval_pred_bytes = epf.read()
                eval_predictions_uri = f"models/{payload.model_id}/runs/{payload.run_id}/eval_predictions.parquet"
                self.file_storage.save_bytes(eval_predictions_uri, eval_pred_bytes)

            duration = int(time.time() - start_time)

            result = TrainingRunResult(
                run_id=payload.run_id,
                is_success=True,
                metrics=metrics,
                artifact_uri=main_artifact_uri,
                checksum_sha256=main_checksum,
                framework=framework,
                metrics_uri=metrics_uri,
                eval_predictions_uri=eval_predictions_uri,
                duration_seconds=duration,
            )

        except Exception as ex:
            logger.error(f"Training run {payload.run_id} failed: {ex}", exc_info=True)
            result = TrainingRunResult(
                run_id=payload.run_id,
                is_success=False,
                error_message=str(ex),
                duration_seconds=int(time.time() - start_time),
            )
        finally:
            workspace.cleanup()

        if self.notifier:
            self.notifier.notify(result)

        return result
