"""Batch Inference Executor for running worker-side model inference jobs.
Operates with zero direct database access. Supports both Built-in models and self-contained Plugin Model Bundles.
"""

import io
import json
import logging
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable, Dict, Iterable, Optional, Tuple, Union
import zipfile
import joblib
import numpy as np
import pandas as pd

from usfds_core.domain.schemas.decision_policy import (
	BlacklistEntrySnapshot,
	DecisionModelEntry,
	DecisionPolicyConfig,
	HybridDecisionMode,
	ModelAggregationMode,
	ModelRole,
)
from usfds_core.domain.schemas.inference_payload import (
	ActiveRuleSnapshot,
	BatchInferencePayload,
	BatchInferenceResult,
	InferenceModelSpec,
)
from usfds_core.domain.schemas.preprocessing_config import NON_ML_COLUMNS, SystemColumn
from usfds_core.domain.schemas.system_metadata import (
	DEFAULT_SYSTEM_COLUMN_ALIASES,
	resolve_canonical_column,
)
from usfds_core.services.inference.decision_engine import DecisionEngine
from usfds_core.services.inference.decision_engine.hybrid_policies import _ENTITY_TYPE_CANONICAL_LOOKUP
from usfds_core.services.inference.scoring_service import ModelScorer
from usfds_core.services.inference.workspace import InferenceWorkspace
from usfds_core.services.rule_engine.executor import JsonLogicEvaluator, RuleExecutor, _to_json_primitive
from usfds_core.services.rule_engine.sql_compiler import _STRIPPED_PREFIXES
from usfds_core.services.sandbox_env import build_sanitized_subprocess_env
from usfds_core.services.training.models.deep.frame_models import FRAME_MODEL_ARTIFACT_FORMAT, validate_probabilities
from usfds_core.services.training.plugins.register import extract_zip_bytes_to_directory
from usfds_core.services.training.plugins.runner_template import write_runner_script
from usfds_core.services.warehouse.project_warehouse import ProjectWarehouse
from usfds_core.storage.base_storage import IFileStorage

logger = logging.getLogger(__name__)


def prepare_and_validate_input(
    input_df: pd.DataFrame,
    column_mapping: Dict[str, str],
) -> pd.DataFrame:
    """Validates input schema and performs automatic raw-to-canonical renaming (Dual-Schema)."""
    df = input_df.copy()

    # 1. Dual-Schema: Rename raw columns to canonical if present
    if column_mapping:
        raw_rename_dict = {
            raw_col: canonical
            for raw_col, canonical in column_mapping.items()
            if raw_col in df.columns and canonical not in df.columns
        }
        if raw_rename_dict:
            df = df.rename(columns=raw_rename_dict)
    else:
        # Fallback canonical column alias resolution from unified DEFAULT_SYSTEM_COLUMN_ALIASES
        fallback_rename: Dict[str, str] = {}
        for canonical_col in DEFAULT_SYSTEM_COLUMN_ALIASES.keys():
            if canonical_col not in df.columns:
                matched = resolve_canonical_column(df, canonical_col)
                if matched and matched != canonical_col and matched not in fallback_rename:
                    fallback_rename[matched] = canonical_col
        if fallback_rename:
            df = df.rename(columns=fallback_rename)

    # 2. Validate presence of required canonical columns
    ignored_labels = {
        alias.lower() for alias in DEFAULT_SYSTEM_COLUMN_ALIASES.get(SystemColumn.LABEL.value, [])
    } | {SystemColumn.LABEL.value}
    required_canonical = [
        canonical
        for _, canonical in column_mapping.items()
        if canonical.lower() not in ignored_labels
    ]

    if required_canonical:
        missing_cols = [c for c in required_canonical if c not in df.columns]
        if missing_cols:
            reverse_mapping = {v: k for k, v in column_mapping.items()}
            hint_list = [
                f"'{c}' (or raw field '{reverse_mapping[c]}')" if c in reverse_mapping else f"'{c}'"
                for c in missing_cols
            ]
            raise ValueError(
                f"Input data is missing required feature columns: {', '.join(hint_list)}"
            )

    return df


def apply_domain_feature_engineers(
    df: pd.DataFrame,
    fitted_engineers: Optional[Any],
) -> pd.DataFrame:
    """Applies stateful cleansing and domain feature engineering to produce a FEATURE_ENGINEERED DataFrame."""
    from usfds_core.services.features.compiler import CompiledFeaturePipeline

    curr_df = df.copy()
    if fitted_engineers is None:
        return curr_df

    if isinstance(fitted_engineers, CompiledFeaturePipeline):
        if fitted_engineers.cleanser is not None:
            curr_df = fitted_engineers.cleanser.clean(
                curr_df,
                time_col=fitted_engineers.time_col or "timestamp",
                amount_col="amount",
            )
        return fitted_engineers.transform(curr_df)

    if not isinstance(fitted_engineers, dict):
        return curr_df

    # Legacy dict format backward compatibility
    # Step 1: Stateful Cleansing
    if "cleanser" in fitted_engineers:
        cleanser = fitted_engineers["cleanser"]
        curr_df = cleanser.clean(curr_df, time_col="timestamp", amount_col="amount")

    # Step 2: Domain Feature Engineering
    if "credit_card_engineer" in fitted_engineers:
        cc_eng = fitted_engineers["credit_card_engineer"]
        curr_df = cc_eng.transform(curr_df)
    if "velocity_engineer" in fitted_engineers:
        vel_eng = fitted_engineers["velocity_engineer"]
        curr_df = vel_eng.transform(curr_df)

    for key, transformer in fitted_engineers.items():
        if key not in ("cleanser", "credit_card_engineer", "velocity_engineer"):
            if hasattr(transformer, "transform"):
                curr_df = transformer.transform(curr_df)

    return curr_df


def load_artifact_manifest_from_storage(
	file_storage: IFileStorage,
	model_uri: str,
) -> Optional[Dict[str, Any]]:
	"""Loads `artifact_manifest.json` sibling of `model_uri`, returning None for legacy runs."""
	manifest_uri = str(Path(model_uri).parent / "artifact_manifest.json").replace("\\", "/")
	try:
		if not file_storage.exists(manifest_uri):
			return None
		raw = file_storage.read_bytes(manifest_uri)
		parsed = json.loads(raw.decode("utf-8"))
		return parsed if isinstance(parsed, dict) else None
	except Exception:
		return None


def resolve_artifact_format(
	model_uri: str,
	manifest: Optional[Dict[str, Any]] = None,
) -> str:
	"""Resolves model artifact format from manifest (matching filename) with legacy extension fallback."""
	filename = Path(model_uri).name
	if isinstance(manifest, dict):
		if filename == manifest.get("primary_artifact") and manifest.get("artifact_format"):
			return str(manifest["artifact_format"])
		for exp in manifest.get("exports") or []:
			if isinstance(exp, dict) and exp.get("filename") == filename and exp.get("artifact_format"):
				return str(exp["artifact_format"])
	lower = filename.lower()
	if lower.endswith(".zip"):
		return "plugin_bundle_zip"
	if lower.endswith(".json"):
		return "xgboost_json"
	return "joblib"


def load_model_by_format(local_path: Path, artifact_format: str) -> Any:
	"""Loads a persisted model weight file according to its declared artifact format."""
	if artifact_format == "xgboost_json":
		import xgboost as xgb

		booster = xgb.XGBClassifier()
		booster.load_model(str(local_path))
		return booster
	return joblib.load(local_path)


def apply_dataset_pipeline(df: pd.DataFrame, dataset_pipeline: Any) -> pd.DataFrame:
	"""Applies PRE_PROCESSED `fitted_pipeline.joblib` while retaining row identifiers when needed."""
	if dataset_pipeline is None:
		return df
	if hasattr(dataset_pipeline, "steps"):
		X_curr: Any = df
		for _, step in dataset_pipeline.steps:
			if hasattr(step, "transform"):
				X_curr = step.transform(X_curr)
	elif hasattr(dataset_pipeline, "transform"):
		X_curr = dataset_pipeline.transform(df)
	else:
		return df

	if isinstance(X_curr, pd.DataFrame):
		out_df = X_curr.copy()
	else:
		cols = None
		if hasattr(dataset_pipeline, "get_feature_names_out"):
			try:
				cols = [str(c) for c in dataset_pipeline.get_feature_names_out()]
			except Exception:
				cols = None
		if cols and hasattr(X_curr, "shape") and len(cols) == X_curr.shape[1]:
			out_df = pd.DataFrame(X_curr, columns=cols, index=df.index)
		else:
			out_df = pd.DataFrame(X_curr, index=df.index)

	# Re-attach any identifier/timestamp metadata columns dropped by a fitted ColumnTransformer
	for col in df.columns:
		if col not in out_df.columns and str(col).lower() in NON_ML_COLUMNS:
			out_df[col] = df[col].values
	return out_df


def run_feature_transformations(
    df: pd.DataFrame,
    fitted_engineers: Any,
    preprocessing_pipeline: Any,
    model: Any,
    dataset_pipeline: Any = None,
    extra_non_ml_columns: Optional[Iterable[str]] = None,
    apply_domain_fe: bool = True,
) -> Union[pd.DataFrame, np.ndarray]:
    """Sequentially applies domain FE (optional), dataset preprocessing pipeline,
    column filtering (static + dynamic non-ML), and fitted model preprocessor.
    """
    curr_df = apply_domain_feature_engineers(df, fitted_engineers) if apply_domain_fe else df
    if dataset_pipeline is not None:
        curr_df = apply_dataset_pipeline(curr_df, dataset_pipeline)

    # Step 3: Filter non-predictive metadata/identifier columns
    effective_non_ml = {str(c).lower() for c in NON_ML_COLUMNS}
    if extra_non_ml_columns:
        effective_non_ml.update(str(c).lower() for c in extra_non_ml_columns if c)
    cols_to_drop = [
        c for c in curr_df.columns
        if str(c).lower() in effective_non_ml
        or pd.api.types.is_datetime64_any_dtype(curr_df[c])
    ]
    X = curr_df.drop(columns=cols_to_drop, errors="ignore")

    # Step 4: Apply fitted preprocessing pipeline (Scaling, One-Hot Encoding, PCA)
    if hasattr(preprocessing_pipeline, "steps"):
        X_curr = X
        for name, step in preprocessing_pipeline.steps:
            if hasattr(step, "transform"):
                X_curr = step.transform(X_curr)
    elif hasattr(preprocessing_pipeline, "transform"):
        X_curr = preprocessing_pipeline.transform(X)
    else:
        X_curr = X

    # Step 5: Align feature names with model expectations if needed
    if hasattr(model, "feature_names_in_") and not isinstance(X_curr, pd.DataFrame):
        X_curr = pd.DataFrame(X_curr, columns=model.feature_names_in_)

    return X_curr


def execute_plugin_bundle_inference(
    feature_engineered_df: pd.DataFrame,
    bundle_bytes: bytes,
    workspace: InferenceWorkspace,
    threshold: float = 0.5,
    timeout_seconds: Optional[int] = 300,
) -> Tuple[np.ndarray, np.ndarray]:
    """Unpack a self-contained `model_bundle.zip` and execute `run_inference` via `_usfds_runner.py`."""
    bundle_dir = workspace.artifacts_dir / "plugin_bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)

    extract_zip_bytes_to_directory(
        bundle_bytes,
        bundle_dir,
        flatten_single_root=False,
    )

    src_dir = bundle_dir / "src"
    artifact_dir = bundle_dir / "artifacts"
    if not src_dir.exists():
        src_dir = bundle_dir
    if not artifact_dir.exists():
        artifact_dir = bundle_dir

    manifest_path = src_dir / "plugin_manifest.json"
    entrypoint_name = "main.py"
    data_format = "parquet"
    if manifest_path.exists():
        try:
            with open(manifest_path, "r", encoding="utf-8") as mf:
                manifest_data = json.load(mf)
                entrypoint_name = manifest_data.get("entrypoint", "main.py")
                data_format = manifest_data.get("data_format", "parquet")
        except Exception:
            pass

    entrypoint_path = src_dir / entrypoint_name
    if not entrypoint_path.exists():
        raise FileNotFoundError(f"Plugin entrypoint '{entrypoint_name}' not found inside model bundle.")

    runner_path = write_runner_script(src_dir)

    # Drop any ground-truth label columns before passing to run_inference
    unlabeled_df = feature_engineered_df.drop(
        columns=[c for c in feature_engineered_df.columns if str(c).lower() in ("label", "is_fraud", "target", "class")],
        errors="ignore",
    )

    ext = ".csv" if data_format.lower() == "csv" else ".parquet"
    input_file = workspace.input_dir / f"plugin_inference_input{ext}"
    if ext == ".csv":
        unlabeled_df.to_csv(input_file, index=False)
    else:
        unlabeled_df.to_parquet(input_file, index=False)

    output_probs_file = workspace.output_dir / "plugin_probs.parquet"

    cmd = [
        sys.executable,
        str(runner_path.resolve()),
        "--mode",
        "inference",
        "--entrypoint",
        str(entrypoint_path.resolve()),
        "--input-file",
        str(input_file.resolve()),
        "--artifact-dir",
        str(artifact_dir.resolve()),
        "--output-file",
        str(output_probs_file.resolve()),
    ]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=build_sanitized_subprocess_env(),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Plugin inference timed out after {timeout_seconds}s.") from exc
    if proc.returncode != 0:
        raise RuntimeError(
            f"Plugin inference failed with exit code {proc.returncode}.\n"
            f"STDERR: {proc.stderr}\nSTDOUT: {proc.stdout}"
        )

    if not output_probs_file.exists():
        raise FileNotFoundError("Plugin inference completed without writing output probability file.")

    probs_df = pd.read_parquet(output_probs_file)
    fraud_probs = np.asarray(probs_df["y_prob"], dtype=float).ravel()
    preds = (fraud_probs >= threshold).astype(int)
    return preds, fraud_probs


class BatchInferenceExecutor:
    """Worker-side batch inference execution engine.
    Executes the batch scoring pipeline without direct database access.
    """

    def __init__(
        self,
        file_storage: IFileStorage,
        notifier: Optional[Callable[[BatchInferenceResult], None]] = None,
    ):
        self.file_storage = file_storage
        self.notifier = notifier

    def _read_bytes(self, file_path_or_storage: Union[str, Path]) -> bytes:
        """Reads file bytes through IFileStorage."""
        return self.file_storage.read_bytes(str(file_path_or_storage))

    def _try_load_companion_dataset_pipeline(
        self,
        model_uri: str,
        workspace: InferenceWorkspace,
        filename: str = "fitted_pipeline.joblib",
    ) -> Optional[Any]:
        """Attempt to load PRE_PROCESSED `fitted_pipeline.joblib` bundled alongside the model."""
        parent_uri = str(Path(model_uri).parent / filename).replace("\\", "/")
        try:
            if not self.file_storage.exists(parent_uri):
                return None
            prep_bytes = self._read_bytes(parent_uri)
            local_path = workspace.artifacts_dir / "dataset_fitted_pipeline.joblib"
            with open(local_path, "wb") as f:
                f.write(prep_bytes)
            return joblib.load(local_path)
        except Exception:
            return None

    def _try_load_companion_preprocessor(self, model_uri: str, workspace: InferenceWorkspace) -> Optional[Any]:
        """Attempt to load `preprocessor.joblib` saved alongside `model.joblib` for FEATURE_ENGINEERED models."""
        parent_uri = str(Path(model_uri).parent / "preprocessor.joblib").replace("\\", "/")
        try:
            prep_bytes = self._read_bytes(parent_uri)
            with open(workspace.fitted_pipeline_path, "wb") as f:
                f.write(prep_bytes)
            return joblib.load(workspace.fitted_pipeline_path)
        except Exception:
            return None

    def _try_load_companion_feature_engineers(self, model_uri: str, workspace: InferenceWorkspace) -> Optional[Any]:
        """Attempt to load `fitted_feature_engineers.joblib` saved alongside `model.joblib` in the model run directory."""
        parent_uri = str(Path(model_uri).parent / "fitted_feature_engineers.joblib").replace("\\", "/")
        try:
            fe_bytes = self._read_bytes(parent_uri)
            with open(workspace.fitted_engineers_path, "wb") as f:
                f.write(fe_bytes)
            return joblib.load(workspace.fitted_engineers_path)
        except Exception:
            return None

    def _try_load_companion_column_mapping(self, model_uri: str) -> Dict[str, str]:
        """Attempt to load `column_mapping.json` saved alongside `model.joblib` in the model run directory."""
        parent_uri = str(Path(model_uri).parent / "column_mapping.json").replace("\\", "/")
        try:
            cm_bytes = self._read_bytes(parent_uri)
            parsed = json.loads(cm_bytes.decode("utf-8"))
            if isinstance(parsed, dict):
                return {str(k): str(v) for k, v in parsed.items() if v}
        except Exception:
            pass
        return {}

    def _prepare_model_fe_dataframe(
        self,
        raw_df: pd.DataFrame,
        column_mapping: Dict[str, str],
        fe_artifact_path: Optional[str],
        model_artifact_uri: Optional[str],
        has_model: bool,
        workspace: InferenceWorkspace,
        fe_cache: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], pd.DataFrame],
    ) -> pd.DataFrame:
        cache_scope = str(fe_artifact_path) if fe_artifact_path else f"companion:{model_artifact_uri or ''}"
        cache_key = (cache_scope, tuple(sorted((column_mapping or {}).items())))
        if cache_key in fe_cache:
            return fe_cache[cache_key]

        fitted_engineers = None
        if fe_artifact_path:
            try:
                fe_bytes = self._read_bytes(fe_artifact_path)
                fe_local = workspace.artifacts_dir / f"fe_{abs(hash(cache_key))}.joblib"
                fe_local.write_bytes(fe_bytes)
                fitted_engineers = joblib.load(fe_local)
            except FileNotFoundError:
                if model_artifact_uri:
                    fitted_engineers = self._try_load_companion_feature_engineers(model_artifact_uri, workspace)
        elif model_artifact_uri:
            fitted_engineers = self._try_load_companion_feature_engineers(model_artifact_uri, workspace)

        prepared_df = (
            prepare_and_validate_input(raw_df, column_mapping)
            if (has_model or column_mapping)
            else raw_df.copy()
        )
        fe_df = apply_domain_feature_engineers(prepared_df, fitted_engineers)
        fe_cache[cache_key] = fe_df
        return fe_df

    def _score_single_model_spec(
        self,
        spec: InferenceModelSpec,
        raw_df: pd.DataFrame,
        job_id: Any,
        model_idx: int,
        fe_cache: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], pd.DataFrame],
    ) -> np.ndarray:
        sub_ws = InferenceWorkspace(
            inference_id=f"{job_id}_m{model_idx}",
            deployment_id=spec.model_version_id,
        )
        sub_ws.initialize()
        try:
            eff_mapping: Dict[str, str] = dict(spec.column_mapping or {})
            if not eff_mapping and spec.model_artifact_uri:
                eff_mapping = self._try_load_companion_column_mapping(spec.model_artifact_uri)

            model_fe_df = self._prepare_model_fe_dataframe(
                raw_df=raw_df,
                column_mapping=eff_mapping,
                fe_artifact_path=spec.fe_artifact_path,
                model_artifact_uri=spec.model_artifact_uri,
                has_model=True,
                workspace=sub_ws,
                fe_cache=fe_cache,
            )

            manifest = load_artifact_manifest_from_storage(self.file_storage, spec.model_artifact_uri)
            artifact_format = resolve_artifact_format(spec.model_artifact_uri, manifest)

            effective_non_ml = list(spec.non_ml_columns or [])
            if manifest and isinstance(manifest.get("non_ml_columns"), list):
                for col in manifest["non_ml_columns"]:
                    if col and col not in effective_non_ml:
                        effective_non_ml.append(str(col))

            dataset_pipeline = None
            ds_prep_uri = spec.dataset_prep_artifact_path
            if ds_prep_uri and Path(ds_prep_uri).name == "preprocessor.joblib":
                ds_prep_uri = None
            if not ds_prep_uri and spec.prep_artifact_path and Path(spec.prep_artifact_path).name != "preprocessor.joblib":
                ds_prep_uri = spec.prep_artifact_path
            if ds_prep_uri:
                try:
                    ds_bytes = self._read_bytes(ds_prep_uri)
                    ds_local = sub_ws.artifacts_dir / "dataset_fitted_pipeline.joblib"
                    ds_local.write_bytes(ds_bytes)
                    dataset_pipeline = joblib.load(ds_local)
                except Exception:
                    dataset_pipeline = None
            if dataset_pipeline is None:
                comp_ds_name = (manifest or {}).get("companions", {}).get("fitted_pipeline", "fitted_pipeline.joblib")
                dataset_pipeline = self._try_load_companion_dataset_pipeline(
                    spec.model_artifact_uri, sub_ws, filename=comp_ds_name
                )

            model_bytes = self._read_bytes(spec.model_artifact_uri)
            threshold = float(spec.decision_threshold or 0.5)

            if artifact_format == "plugin_bundle_zip":
                plugin_fe_df = (
                    apply_dataset_pipeline(model_fe_df, dataset_pipeline)
                    if dataset_pipeline is not None
                    else model_fe_df
                )
                _, fraud_probs = execute_plugin_bundle_inference(
                    feature_engineered_df=plugin_fe_df,
                    bundle_bytes=model_bytes,
                    workspace=sub_ws,
                    threshold=threshold,
                )
                return validate_probabilities(fraud_probs, len(raw_df))

            if artifact_format == FRAME_MODEL_ARTIFACT_FORMAT:
                from usfds_core.services.training.models.deep import networks  # noqa: F401

                with open(sub_ws.model_path, "wb") as f:
                    f.write(model_bytes)
                frame_model = joblib.load(sub_ws.model_path)
                frame_df = (
                    apply_dataset_pipeline(model_fe_df, dataset_pipeline)
                    if dataset_pipeline is not None
                    else model_fe_df
                )
                label_cols = {SystemColumn.LABEL.value} | {
                    alias.lower() for alias in DEFAULT_SYSTEM_COLUMN_ALIASES.get(SystemColumn.LABEL.value, [])
                }
                frame_df = frame_df.drop(columns=[c for c in frame_df.columns if str(c).lower() in label_cols])
                return validate_probabilities(frame_model.predict_proba_frame(frame_df), len(frame_df))

            local_model_path = (
                sub_ws.artifacts_dir / Path(spec.model_artifact_uri).name
                if artifact_format == "xgboost_json"
                else sub_ws.model_path
            )
            with open(local_model_path, "wb") as f:
                f.write(model_bytes)
            model = load_model_by_format(local_model_path, artifact_format)

            preprocessing_pipeline = None
            model_prep_uri = spec.model_prep_artifact_path
            if not model_prep_uri and spec.prep_artifact_path and Path(spec.prep_artifact_path).name == "preprocessor.joblib":
                model_prep_uri = spec.prep_artifact_path
            if model_prep_uri:
                prep_bytes = self._read_bytes(model_prep_uri)
                with open(sub_ws.fitted_pipeline_path, "wb") as f:
                    f.write(prep_bytes)
                preprocessing_pipeline = joblib.load(sub_ws.fitted_pipeline_path)
            else:
                preprocessing_pipeline = self._try_load_companion_preprocessor(
                    spec.model_artifact_uri, sub_ws
                )

            X = run_feature_transformations(
                model_fe_df,
                None,
                preprocessing_pipeline,
                model,
                dataset_pipeline=dataset_pipeline,
                extra_non_ml_columns=effective_non_ml,
                apply_domain_fe=False,
            )
            _, fraud_probs = ModelScorer.predict_with_probabilities(model, X, threshold=threshold)
            return validate_probabilities(fraud_probs, len(raw_df))
        finally:
            sub_ws.cleanup()

    def _evaluate_hybrid_decisions(
        self,
        raw_df: pd.DataFrame,
        enriched_df: pd.DataFrame,
        model_scores: np.ndarray,
        has_model: bool,
        threshold: float,
        use_rules: bool,
        active_rules: list[ActiveRuleSnapshot],
        decision_policy: Optional[DecisionPolicyConfig] = None,
        model_scores_by_id: Optional[Dict[str, np.ndarray]] = None,
        blacklist_entries: Optional[list[BlacklistEntrySnapshot]] = None,
    ) -> Tuple[pd.DataFrame, Dict[str, Any]]:
        """Evaluates blacklist pre-screening, multi-model Layer 1 aggregation, weighted JsonLogic rules, and Layer 3 fusion."""
        total_records = len(enriched_df)

        amount_col: Optional[str] = None
        for cand in ("amount", "tx_amount", "transaction_amount", "amt", "Amount"):
            if cand in enriched_df.columns or cand in raw_df.columns:
                amount_col = cand
                break

        id_col: Optional[str] = None
        for cand in ("event_id", "transaction_id", "tx_id", "id"):
            if cand in enriched_df.columns or cand in raw_df.columns:
                id_col = cand
                break

        effective_policy = decision_policy
        scores_lookup = dict(model_scores_by_id or {})
        if effective_policy is None:
            fallback_entries: list[DecisionModelEntry] = []
            if has_model:
                default_mid = next(iter(scores_lookup.keys()), "00000000-0000-0000-0000-000000000001")
                if default_mid not in scores_lookup:
                    scores_lookup[default_mid] = model_scores
                from uuid import UUID as _UUID

                try:
                    parsed_mid = _UUID(str(default_mid))
                except Exception:
                    parsed_mid = _UUID("00000000-0000-0000-0000-000000000001")
                scores_lookup[str(parsed_mid)] = scores_lookup.get(default_mid, model_scores)
                fallback_entries.append(
                    DecisionModelEntry(
                        model_version_id=parsed_mid,
                        weight=1.0,
                        threshold=float(threshold),
                        role=ModelRole.ACTIVE,
                    )
                )
            effective_policy = DecisionPolicyConfig(
                models=fallback_entries,
                model_aggregation=ModelAggregationMode.WEIGHTED_AVERAGE,
                hybrid_mode=HybridDecisionMode.PRIORITY_WATERFALL,
                use_rules=use_rules,
                use_blacklist=bool(blacklist_entries),
                ml_decision_threshold=float(threshold) if has_model else None,
            )

        needed_cols: set[str] = {"event_id"}
        if id_col:
            needed_cols.add(str(id_col))
        if amount_col:
            needed_cols.add(str(amount_col))
        needed_lower_cols: set[str] = set()
        needs_all_cols = False

        if use_rules and active_rules:
            def _walk_vars(node: Any) -> None:
                nonlocal needs_all_cols
                if needs_all_cols:
                    return
                if isinstance(node, dict):
                    for k, v in node.items():
                        if k == "var":
                            raw_var = v[0] if isinstance(v, list) and v else v
                            if not isinstance(raw_var, str) or not raw_var.strip():
                                needs_all_cols = True
                                return
                            var_s = raw_var.strip()
                            needed_cols.add(var_s)
                            stripped = var_s
                            for prefix in _STRIPPED_PREFIXES:
                                if stripped.startswith(prefix):
                                    stripped = stripped[len(prefix):]
                                    break
                            needed_cols.add(stripped)
                            if "." in stripped:
                                needed_cols.add(stripped.split(".", 1)[0])
                        else:
                            _walk_vars(v)
                elif isinstance(node, list):
                    for item in node:
                        _walk_vars(item)

            for r in active_rules:
                _walk_vars(r.condition or {})

        if effective_policy.use_blacklist and blacklist_entries:
            for entry in blacklist_entries:
                etype = str(entry.entity_type or "").strip().upper()
                if not etype:
                    continue
                canonical_key, aliases = _ENTITY_TYPE_CANONICAL_LOOKUP.get(
                    etype, (etype.lower(), (etype.lower(),))
                )
                needed_lower_cols.add(canonical_key.lower())
                for alias in aliases:
                    needed_lower_cols.add(str(alias).lower())
                for alias in DEFAULT_SYSTEM_COLUMN_ALIASES.get(canonical_key, ()):
                    needed_lower_cols.add(str(alias).lower())

        raw_col_lists: list[Tuple[str, list[Any]]] = [
            (str(col), raw_df.iloc[:, pos].tolist())
            for pos, col in enumerate(raw_df.columns)
            if needs_all_cols or str(col) in needed_cols or str(col).lower() in needed_lower_cols
        ]
        enr_col_lists: list[Tuple[str, list[Any]]] = [
            (str(col), enriched_df.iloc[:, pos].tolist())
            for pos, col in enumerate(enriched_df.columns)
            if needs_all_cols or str(col) in needed_cols or str(col).lower() in needed_lower_cols
        ]
        raw_len = len(raw_df)

        engine = DecisionEngine(
            policy=effective_policy,
            active_rules=active_rules if use_rules else (),
            blacklist_entries=blacklist_entries or (),
        )

        rule_hit_counts: Dict[str, int] = {r.rule_code: 0 for r in active_rules}
        ensemble_scores_col: list[float] = []
        triggered_rules_col: list[str] = []
        triggered_details_col: list[str] = []
        rule_action_col: list[str] = []
        final_action_col: list[str] = []
        is_flagged_col: list[int] = []
        model_breakdown_col: list[str] = []
        rule_risk_score_col: list[float] = []
        unified_risk_score_col: list[float] = []
        watchlist_hit_col: list[Optional[str]] = []
        decision_trace_col: list[str] = []
        flagged_indices: list[int] = []

        reject_count = 0
        review_count = 0
        allow_count = 0
        watchlist_hit_count = 0
        amount_at_risk = 0.0

        for idx in range(total_records):
            clean_raw: Dict[str, Any] = (
                {k: _to_json_primitive(vals[idx]) for k, vals in raw_col_lists}
                if idx < raw_len
                else {}
            )
            clean_enr: Dict[str, Any] = {k: _to_json_primitive(vals[idx]) for k, vals in enr_col_lists}
            merged_features = {**clean_raw, **clean_enr}

            tx_id = str(
                merged_features.get(id_col)
                if id_col and merged_features.get(id_col) is not None
                else idx + 1
            )

            row_model_scores: Dict[str, float] = {
                mid: float(arr[idx]) if idx < len(arr) else 0.0
                for mid, arr in scores_lookup.items()
            }
            if not row_model_scores and has_model and len(effective_policy.models) == 1:
                row_model_scores[str(effective_policy.models[0].model_version_id)] = (
                    float(model_scores[idx]) if idx < len(model_scores) else 0.0
                )

            row_res = engine.evaluate_row(
                row_features=merged_features,
                raw_row=clean_raw,
                model_scores_by_id=row_model_scores,
                tx_id=tx_id,
            )

            for r_code in row_res.triggered_rule_codes:
                rule_hit_counts[r_code] = rule_hit_counts.get(r_code, 0) + 1

            if row_res.final_action == "REJECT":
                reject_count += 1
            elif row_res.final_action == "REVIEW":
                review_count += 1
            else:
                allow_count += 1

            if row_res.watchlist_hit is not None:
                watchlist_hit_count += 1

            flagged = 1 if row_res.final_action in ("REJECT", "REVIEW") else 0
            if flagged:
                flagged_indices.append(idx)
                if amount_col and merged_features.get(amount_col) is not None:
                    try:
                        amount_at_risk += float(merged_features[amount_col])
                    except (ValueError, TypeError):
                        pass

            ensemble_scores_col.append(row_res.model_score)
            triggered_rules_col.append(
                json.dumps(row_res.triggered_rule_codes) if row_res.triggered_rule_codes else "[]"
            )
            triggered_details_col.append(
                json.dumps(row_res.triggered_rule_details, default=str)
                if row_res.triggered_rule_details
                else "[]"
            )
            rule_action_col.append(row_res.rule_action)
            final_action_col.append(row_res.final_action)
            is_flagged_col.append(flagged)
            model_breakdown_col.append(json.dumps(row_res.model_scores_breakdown, default=str))
            rule_risk_score_col.append(row_res.rule_risk_score)
            unified_risk_score_col.append(
                float(row_res.unified_risk_score)
                if row_res.unified_risk_score is not None
                else float("nan")
            )
            watchlist_hit_col.append(
                json.dumps(row_res.watchlist_hit, default=str)
                if row_res.watchlist_hit is not None
                else None
            )
            decision_trace_col.append(json.dumps(row_res.decision_trace, default=str))

        raw_attributes_col: list[Optional[str]] = [None] * total_records
        if flagged_indices and len(flagged_indices) * len(raw_df.columns) <= 2_000_000:
            valid_flagged = [i for i in flagged_indices if i < raw_len]
            if valid_flagged:
                flagged_raw_sub = raw_df.iloc[valid_flagged]
                flagged_raw_lists = [
                    (str(col), flagged_raw_sub.iloc[:, pos].tolist())
                    for pos, col in enumerate(flagged_raw_sub.columns)
                ]
                for out_pos, row_idx in enumerate(valid_flagged):
                    row_attr = {k: _to_json_primitive(vals[out_pos]) for k, vals in flagged_raw_lists}
                    raw_attributes_col[row_idx] = json.dumps(row_attr, default=str, allow_nan=False)

        decision_col_names = {
            "model_score",
            "fraud_probability",
            "triggered_rules",
            "triggered_rule_details",
            "raw_attributes",
            "rule_action",
            "final_action",
            "is_flagged",
            "prediction",
            "model_scores_breakdown",
            "rule_risk_score",
            "unified_risk_score",
            "watchlist_hit",
            "decision_trace",
        }
        base_drop = [c for c in enriched_df.columns if c in decision_col_names]
        base_enr = enriched_df.drop(columns=base_drop) if base_drop else enriched_df
        enr_col_set = set(enriched_df.columns)
        missing_raw_positions = [
            pos for pos, col in enumerate(raw_df.columns)
            if col not in enr_col_set and col not in decision_col_names
        ]

        ensemble_arr = np.asarray(ensemble_scores_col, dtype=float)
        decision_df = pd.DataFrame(
            {
                "model_score": np.round(ensemble_arr, 6),
                "fraud_probability": np.round(ensemble_arr, 6),
                "triggered_rules": triggered_rules_col,
                "triggered_rule_details": triggered_details_col,
                "raw_attributes": pd.Series(raw_attributes_col, index=enriched_df.index, dtype=object),
                "rule_action": rule_action_col,
                "final_action": final_action_col,
                "is_flagged": is_flagged_col,
                "prediction": is_flagged_col,
                "model_scores_breakdown": model_breakdown_col,
                "rule_risk_score": np.asarray(rule_risk_score_col, dtype=float),
                "unified_risk_score": np.asarray(unified_risk_score_col, dtype=float),
                "watchlist_hit": pd.Series(watchlist_hit_col, index=enriched_df.index, dtype=object),
                "decision_trace": decision_trace_col,
            },
            index=enriched_df.index,
        )
        frames = [base_enr]
        if missing_raw_positions:
            missing_raw_df = raw_df.iloc[:, missing_raw_positions].copy()
            missing_raw_df.index = enriched_df.index
            frames.append(missing_raw_df)
        frames.append(decision_df)
        result_df = pd.concat(frames, axis=1)

        bins = np.linspace(0.0, 1.0, 11)
        clipped_scores = np.clip(ensemble_arr, 0.0, 1.0)
        counts, _ = np.histogram(clipped_scores, bins=bins)
        flagged_arr = np.asarray(is_flagged_col, dtype=int) if len(is_flagged_col) > 0 else np.zeros(len(clipped_scores), dtype=int)

        score_distribution = []
        for i in range(len(counts)):
            low = round(float(bins[i]), 2)
            high = round(float(bins[i + 1]), 2)
            if i == len(counts) - 1:
                bin_mask = (clipped_scores >= bins[i]) & (clipped_scores <= bins[i + 1])
            else:
                bin_mask = (clipped_scores >= bins[i]) & (clipped_scores < bins[i + 1])
            flagged_in_bin = int(np.sum(flagged_arr[bin_mask])) if len(flagged_arr) > 0 else 0

            score_distribution.append({
                "bin": f"{low:.1f}-{high:.1f}",
                "lower": low,
                "upper": high,
                "count": int(counts[i]),
                "flagged_count": flagged_in_bin,
            })

        rule_breakdown = [
            {
                "rule_id": r.rule_id,
                "rule_code": r.rule_code,
                "rule_name": r.rule_name,
                "action": str(r.action).upper(),
                "risk_weight": float(getattr(r, "risk_weight", 25.0) or 0.0),
                "version_number": r.version_number,
                "hit_count": rule_hit_counts.get(r.rule_code, 0),
                "hit_rate": round(rule_hit_counts.get(r.rule_code, 0) / max(1, total_records), 4),
            }
            for r in active_rules
        ]

        summary_metrics: Dict[str, Any] = {
            "total_records": total_records,
            "flagged_count": reject_count + review_count,
            "reject_count": reject_count,
            "review_count": review_count,
            "allow_count": allow_count,
            "watchlist_hit_count": watchlist_hit_count,
            "amount_at_risk": round(amount_at_risk, 2),
            "has_model": has_model,
            "model_count": len(effective_policy.models),
            "use_rules": use_rules,
            "active_rules_count": len(active_rules) if use_rules else 0,
            "score_threshold": threshold,
            "decision_policy_summary": {
                "model_aggregation": effective_policy.model_aggregation.value,
                "hybrid_mode": effective_policy.hybrid_mode.value,
                "use_blacklist": effective_policy.use_blacklist,
            },
            "rule_trigger_breakdown": rule_breakdown,
            "score_distribution": score_distribution,
        }

        return result_df, summary_metrics

    def run(self, payload: BatchInferencePayload) -> BatchInferenceResult:
        """Executes the hybrid batch scoring workflow: download artifacts -> transform -> predict + evaluate rules -> upload -> notify."""
        start_time = time.time()
        workspace = InferenceWorkspace(
            inference_id=payload.job_id,
            deployment_id=payload.deployment_id or payload.model_version_id or "rule_only",
        )

        try:
            workspace.initialize()

            # 1. Download and read input batch dataset
            logger.info(f"Downloading input batch dataset from {payload.input_path}...")
            input_bytes = self._read_bytes(payload.input_path)
            buffer = io.BytesIO(input_bytes)
            lower_input = payload.input_path.lower()
            if lower_input.endswith(".parquet") or lower_input.endswith(".pq"):
                raw_df = pd.read_parquet(buffer)
            elif lower_input.endswith(".json"):
                raw_df = pd.read_json(buffer)
            else:
                raw_df = pd.read_csv(buffer)

            if raw_df.empty:
                raise ValueError("Input batch dataset is empty.")

            threshold = getattr(payload, "decision_threshold", 0.5) or 0.5
            fe_cache: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], pd.DataFrame] = {}

            # 2. Resolve 0..N model specs (preserving backward-compatible single model path)
            model_specs: list[InferenceModelSpec] = list(payload.models or [])
            if not model_specs and payload.model_artifact_uri:
                from uuid import UUID as _UUID

                model_specs = [
                    InferenceModelSpec(
                        model_version_id=payload.model_version_id or _UUID("00000000-0000-0000-0000-000000000001"),
                        model_artifact_uri=payload.model_artifact_uri,
                        fe_artifact_path=payload.fe_artifact_path,
                        dataset_prep_artifact_path=payload.dataset_prep_artifact_path,
                        prep_artifact_path=payload.prep_artifact_path,
                        model_prep_artifact_path=payload.model_prep_artifact_path,
                        non_ml_columns=list(payload.non_ml_columns or []),
                        column_mapping=dict(payload.column_mapping or {}),
                        decision_threshold=float(threshold),
                        weight=1.0,
                        role="ACTIVE",
                    )
                ]

            has_model = len(model_specs) > 0
            primary_column_mapping: Dict[str, str] = dict(payload.column_mapping or {})
            primary_fe_path = payload.fe_artifact_path
            primary_model_uri = payload.model_artifact_uri
            if model_specs:
                if not primary_column_mapping:
                    primary_column_mapping = dict(model_specs[0].column_mapping or {})
                if not primary_column_mapping and model_specs[0].model_artifact_uri:
                    primary_column_mapping = self._try_load_companion_column_mapping(
                        model_specs[0].model_artifact_uri
                    )
                if not primary_fe_path:
                    primary_fe_path = model_specs[0].fe_artifact_path
                if not primary_model_uri:
                    primary_model_uri = model_specs[0].model_artifact_uri

            # 3. Prepare base feature dataframe for rule evaluation + compile extra enriched.* features
            base_fe_df = self._prepare_model_fe_dataframe(
                raw_df=raw_df,
                column_mapping=primary_column_mapping,
                fe_artifact_path=primary_fe_path,
                model_artifact_uri=primary_model_uri,
                has_model=has_model,
                workspace=workspace,
                fe_cache=fe_cache,
            )
            rule_fe_df = base_fe_df.copy(deep=False)

            resolved_policy: Optional[DecisionPolicyConfig] = None
            if payload.decision_policy:
                resolved_policy = DecisionPolicyConfig.model_validate(payload.decision_policy)
                effective_use_rules = bool(resolved_policy.use_rules and payload.use_rules)
                if resolved_policy.use_rules != effective_use_rules:
                    resolved_policy = resolved_policy.model_copy(update={"use_rules": effective_use_rules})
            else:
                effective_use_rules = bool(payload.use_rules)

            feature_warnings: list[str] = []
            if effective_use_rules and payload.active_rules and payload.rule_feature_definitions:
                from usfds_core.services.features.compiler import materialize_rule_enriched_features
                from usfds_core.services.project_management.schema_validator import ProjectSchemaValidator

                referenced_keys: set[str] = set()
                for rule_snap in payload.active_rules:
                    referenced_keys.update(
                        ProjectSchemaValidator.extract_enriched_feature_keys(rule_snap.condition or {})
                    )
                if referenced_keys:
                    rule_fe_df, feature_warnings = materialize_rule_enriched_features(
                        rule_fe_df,
                        referenced_keys,
                        payload.rule_feature_definitions,
                    )

            # 4. Score all models
            model_scores_by_id: Dict[str, np.ndarray] = {}
            for idx, spec in enumerate(model_specs):
                model_scores_by_id[str(spec.model_version_id)] = self._score_single_model_spec(
                    spec=spec,
                    raw_df=raw_df,
                    job_id=payload.job_id,
                    model_idx=idx,
                    fe_cache=fe_cache,
                )

            primary_scores = (
                model_scores_by_id[str(model_specs[0].model_version_id)]
                if model_specs
                else np.zeros(len(rule_fe_df), dtype=float)
            )
            fe_cache.clear()

            # 5. Evaluate Blacklist + Layer 1 Multi-Model + Layer 2 Rules + Layer 3 Hybrid Policy
            result_df, summary_metrics = self._evaluate_hybrid_decisions(
                raw_df=raw_df,
                enriched_df=rule_fe_df,
                model_scores=primary_scores,
                has_model=has_model,
                threshold=threshold,
                use_rules=effective_use_rules,
                active_rules=payload.active_rules or [],
                decision_policy=resolved_policy,
                model_scores_by_id=model_scores_by_id,
                blacklist_entries=payload.blacklist_entries or [],
            )
            if feature_warnings:
                summary_metrics["feature_warnings"] = feature_warnings

            # 6. Write predictions to workspace
            result_df.to_parquet(workspace.output_predictions_path, index=False)

            # 7. Persist results to storage (stream from disk when supported to avoid duplicating bytes in RAM)
            upload_fn = getattr(self.file_storage, "upload_file", None)
            if callable(upload_fn):
                upload_fn(workspace.output_predictions_path, payload.output_storage_path)
            else:
                with open(workspace.output_predictions_path, "rb") as pf:
                    output_bytes = pf.read()
                self.file_storage.save_bytes(payload.output_storage_path, output_bytes)

            warehouse_facts_written = False
            warehouse_fact_path = payload.warehouse_fact_path
            if warehouse_fact_path:
                try:
                    from datetime import datetime, timezone
                    from usfds_core.domain.entities.detection import DetectionJob
                    from usfds_core.domain.entities.enums import DetectionJobStatus

                    created_dt = (
                        datetime.fromisoformat(payload.job_created_at)
                        if payload.job_created_at
                        else datetime.now(timezone.utc)
                    )
                    merged_summary = dict(summary_metrics)
                    if payload.label_value_mapping:
                        merged_summary["label_value_mapping"] = dict(payload.label_value_mapping)
                    wh_job = DetectionJob(
                        job_id=payload.job_id,
                        project_id=payload.project_id,
                        deployment_id=payload.deployment_id,
                        model_version_id=payload.model_version_id,
                        job_name=payload.job_name,
                        input_path=payload.input_path,
                        output_path=payload.output_storage_path,
                        score_threshold=threshold,
                        status=DetectionJobStatus.COMPLETED,
                        summary_metrics=merged_summary,
                        created_at=created_dt,
                    )
                    written_key = ProjectWarehouse(self.file_storage).write_job_facts_from_local_path(
                        workspace.output_predictions_path,
                        warehouse_fact_path,
                        wh_job,
                    )
                    warehouse_facts_written = bool(written_key)
                except Exception as wh_err:
                    logger.warning(f"Warehouse facts write failed in Phase 2 for job {payload.job_id}: {wh_err}")
                    warehouse_facts_written = False

            total_records = len(result_df)
            fraud_records = int(summary_metrics["flagged_count"])
            fraud_rate = float(fraud_records / total_records) if total_records > 0 else 0.0
            duration = round(time.time() - start_time, 3)

            result = BatchInferenceResult(
                job_id=payload.job_id,
                is_success=True,
                output_path=payload.output_storage_path,
                total_records=total_records,
                fraud_records=fraud_records,
                fraud_rate=round(fraud_rate, 4),
                duration_seconds=duration,
                summary_metrics=summary_metrics,
                warehouse_facts_written=warehouse_facts_written,
                warehouse_fact_path=warehouse_fact_path if warehouse_facts_written else None,
            )

        except Exception as ex:
            logger.error(f"Batch inference job {payload.job_id} failed: {ex}", exc_info=True)
            result = BatchInferenceResult(
                job_id=payload.job_id,
                is_success=False,
                error_message=str(ex),
                duration_seconds=round(time.time() - start_time, 3),
            )
        finally:
            workspace.cleanup()

        if self.notifier:
            try:
                self.notifier(result)
            except Exception as ne:
                logger.warning(f"Notifier failed for job {payload.job_id}: {ne}")

        return result
