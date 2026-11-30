from abc import ABC, abstractmethod
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline as SklearnPipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

from usfds_core.domain.schemas.preprocessing_config import NON_ML_COLUMNS, SystemColumn
from usfds_core.domain.schemas.system_metadata import resolve_canonical_column
from usfds_core.services.training.evaluators.metric_evaluator import MetricEvaluator, resolve_card_column
from usfds_core.services.training.models.base_trainer import BaseTrainer
from usfds_core.services.training.workspace import TrainingRunWorkspace

logger = logging.getLogger(__name__)

DEFAULT_OHE_MAX_CATEGORIES = 32
_XGB_UNSAFE_COL_RE = re.compile(r"[\[\]<]")


def _normalize_categorical_values(X: Any) -> Any:
    """Normalize missing sentinels (None, pd.NA, pd.NaT) to np.nan and coerce non-null categoricals to str.

    Prevents sklearn SimpleImputer(strategy='most_frequent') / OneHotEncoder from crashing with
    TypeError on object columns containing None, nullable pandas StringDtype with pd.NA, or mixed types.
    Picklable module-level function for joblib round-trip into BatchInferenceExecutor.
    """
    if isinstance(X, pd.DataFrame):
        out = pd.DataFrame(index=X.index)
        for col in X.columns:
            series = X[col]
            mask = pd.isna(series).to_numpy(dtype=bool, na_value=True)
            arr = np.empty(len(series), dtype=object)
            raw_vals = series.to_numpy(dtype=object, na_value=None)
            for idx, (is_missing, val) in enumerate(zip(mask, raw_vals)):
                arr[idx] = np.nan if is_missing else str(val)
            out[col] = arr
        return out

    arr_in = np.asarray(X, dtype=object)
    out_arr = np.empty(arr_in.shape, dtype=object)
    for idx, val in np.ndenumerate(arr_in):
        try:
            is_missing = val is None or bool(pd.isna(val))
        except (TypeError, ValueError):
            is_missing = False
        out_arr[idx] = np.nan if is_missing else str(val)
    return out_arr


def _sanitize_feature_names(names: Sequence[str]) -> List[str]:
    """Sanitize feature names for XGBoost compatibility (no '[', ']', '<') and guarantee uniqueness."""
    sanitized: List[str] = []
    seen: Dict[str, int] = {}
    for raw_name in names:
        base = _XGB_UNSAFE_COL_RE.sub("_", str(raw_name))
        if base not in seen:
            seen[base] = 0
            sanitized.append(base)
        else:
            idx = seen[base] + 1
            candidate = f"{base}_{idx}"
            while candidate in seen:
                idx += 1
                candidate = f"{base}_{idx}"
            seen[base] = idx
            seen[candidate] = 0
            sanitized.append(candidate)
    return sanitized


def _imbalance_ratio(y_train: Any) -> float:
    """n_neg / n_pos of the train labels (1.0 when there is no positive sample)."""
    y_arr = np.asarray(y_train).astype(int).ravel()
    n_pos = int(np.sum(y_arr == 1))
    return float(np.sum(y_arr == 0) / n_pos) if n_pos > 0 else 1.0


class BuiltinModelTrainer(BaseTrainer, ABC):
    """Abstract base class for built-in models, implementing the template training method:
    Load data (FEATURE_ENGINEERED or PRE_PROCESSED) -> Fit model-owned preprocessor ->
    Fit estimator -> Save model & preprocessor artifacts -> Evaluate metrics -> Save metrics.json.
    """

    @staticmethod
    def _resolve_max_categories(
        hyperparameters: Optional[Dict[str, Any]],
        kwargs: Dict[str, Any],
    ) -> int:
        raw = kwargs.get("max_categories")
        if raw is None and hyperparameters:
            raw = hyperparameters.get("max_categories")
        if raw is None:
            return DEFAULT_OHE_MAX_CATEGORIES
        if isinstance(raw, bool):
            raise ValueError("max_categories must be an integer >= 2.")
        if isinstance(raw, float) and not raw.is_integer():
            raise ValueError(f"max_categories must be an integer >= 2, got {raw!r}.")
        try:
            resolved = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid max_categories value: {raw!r}") from exc
        if resolved < 2:
            raise ValueError(f"max_categories must be >= 2, got {resolved}.")
        return resolved

    def train(
        self,
        workspace: TrainingRunWorkspace,
        target_column: str,
        hyperparameters: Dict[str, Any],
        **kwargs,
    ) -> Dict[str, Any]:
        """Execute template training pipeline."""
        non_ml_columns = kwargs.get("non_ml_columns")
        max_categories = self._resolve_max_categories(hyperparameters, kwargs)
        model_hyperparameters = {
            k: v for k, v in (hyperparameters or {}).items() if k != "max_categories"
        }

        X_train_raw, y_train, X_eval_raw, y_eval = self._load_data(workspace, target_column)
        eval_card_ids, eval_card_col = self._extract_eval_card_ids(X_eval_raw)
        eval_timestamps = self._extract_eval_timestamps(X_eval_raw)
        preprocessor, X_train, X_eval = self._fit_and_transform_features(
            X_train_raw,
            X_eval_raw,
            non_ml_columns=non_ml_columns,
            max_categories=max_categories,
        )

        logger.info(f"Training {self.__class__.__name__} on {len(X_train)} samples...")
        model = self._fit_model(X_train, y_train, model_hyperparameters)

        self._save_artifacts(workspace, model, preprocessor=preprocessor)
        metrics = self._evaluate_and_save(
            workspace,
            model,
            X_eval,
            y_eval,
            card_ids=eval_card_ids,
            timestamps=eval_timestamps,
            card_column=eval_card_col,
        )
        return metrics

    @staticmethod
    def _resolve_target_column(df: pd.DataFrame, requested_col: str) -> str:
        """Resolve target column from dataframe columns with unified canonical alias fallback."""
        resolved = resolve_canonical_column(df, SystemColumn.LABEL, requested_col=requested_col)
        if resolved:
            return resolved
        raise ValueError(f"Target column '{requested_col}' not found in training dataset.")

    def _load_data(
        self, workspace: TrainingRunWorkspace, target_column: str
    ) -> Tuple[pd.DataFrame, pd.Series, pd.DataFrame, pd.Series]:
        """Read train and test parquet datasets from the workspace."""
        train_path = workspace.train_data_path
        if not train_path.exists():
            raise FileNotFoundError(f"Training data not found at {train_path}")

        df_train = pd.read_parquet(train_path)
        resolved_target = self._resolve_target_column(df_train, target_column)

        X_train = df_train.drop(columns=[resolved_target])
        y_train = df_train[resolved_target]

        test_path = workspace.test_data_path
        if test_path.exists():
            df_test = pd.read_parquet(test_path)
            try:
                test_target = self._resolve_target_column(df_test, resolved_target)
                X_eval = df_test.drop(columns=[test_target])
                y_eval = df_test[test_target]
            except ValueError:
                X_eval, y_eval = X_train, y_train
        else:
            X_eval, y_eval = X_train, y_train

        if pd.api.types.is_numeric_dtype(y_train):
            y_train = y_train.astype(int)
        if pd.api.types.is_numeric_dtype(y_eval):
            y_eval = y_eval.astype(int)

        return X_train, y_train, X_eval, y_eval

    def _fit_and_transform_features(
        self,
        X_train: pd.DataFrame,
        X_eval: pd.DataFrame,
        non_ml_columns: Optional[Iterable[str]] = None,
        max_categories: int = DEFAULT_OHE_MAX_CATEGORIES,
    ) -> Tuple[Any, pd.DataFrame, pd.DataFrame]:
        """Filter non-predictive identifiers/timestamps and apply model-owned encoding & scaling."""
        if isinstance(max_categories, bool) or int(max_categories) < 2:
            raise ValueError(f"max_categories must be >= 2, got {max_categories!r}.")
        effective_max_categories = int(max_categories)

        effective_non_ml = {str(c).lower() for c in NON_ML_COLUMNS}
        if non_ml_columns:
            effective_non_ml.update(str(c).lower() for c in non_ml_columns if c)
        drop_cols = [
            c for c in X_train.columns
            if str(c).lower() in effective_non_ml
            or pd.api.types.is_datetime64_any_dtype(X_train[c])
        ]
        X_tr = X_train.drop(columns=drop_cols, errors="ignore").copy()
        X_ev = X_eval.drop(columns=drop_cols, errors="ignore").copy()

        cat_cols: List[str] = [
            c for c in X_tr.columns
            if pd.api.types.is_object_dtype(X_tr[c])
            or isinstance(X_tr[c].dtype, pd.CategoricalDtype)
            or pd.api.types.is_string_dtype(X_tr[c])
        ]
        num_cols: List[str] = [c for c in X_tr.columns if c not in cat_cols]

        transformers = []
        if num_cols:
            num_pipe = SklearnPipeline([
                ("imputer", SimpleImputer(strategy="median")),
                ("scaler", StandardScaler()),
            ])
            transformers.append(("num", num_pipe, num_cols))

        if cat_cols:
            cat_pipe = SklearnPipeline([
                (
                    "normalize",
                    FunctionTransformer(_normalize_categorical_values, feature_names_out="one-to-one"),
                ),
                ("imputer", SimpleImputer(strategy="most_frequent")),
                (
                    "ohe",
                    OneHotEncoder(
                        handle_unknown="ignore",
                        sparse_output=False,
                        max_categories=effective_max_categories,
                        dtype=np.float32,
                    ),
                ),
            ])
            transformers.append(("cat", cat_pipe, cat_cols))

        preprocessor = ColumnTransformer(
            transformers=transformers,
            remainder="drop",
            verbose_feature_names_out=False,
        )
        X_tr_arr = np.asarray(preprocessor.fit_transform(X_tr), dtype=np.float32)
        X_ev_arr = np.asarray(preprocessor.transform(X_ev), dtype=np.float32)

        try:
            feature_names = _sanitize_feature_names(list(preprocessor.get_feature_names_out()))
        except Exception:
            feature_names = [f"f_{i}" for i in range(X_tr_arr.shape[1])]

        X_tr_df = pd.DataFrame(X_tr_arr, columns=feature_names, index=X_tr.index)
        X_ev_df = pd.DataFrame(X_ev_arr, columns=feature_names, index=X_ev.index)
        return preprocessor, X_tr_df, X_ev_df

    @staticmethod
    def _extract_eval_card_ids(df_eval: pd.DataFrame) -> Tuple[Optional[List[Any]], Optional[str]]:
        card_col = resolve_card_column([str(c) for c in df_eval.columns])
        if card_col is None:
            return None, None
        return df_eval[card_col].tolist(), card_col

    @staticmethod
    def _extract_eval_timestamps(df_eval: pd.DataFrame) -> Optional[List[Any]]:
        preferred = ("timestamp", "transaction_time", "tx_time", "event_timestamp", "datetime", "created_at")
        lower_map = {str(c).lower(): str(c) for c in df_eval.columns}
        for candidate in preferred:
            if candidate in lower_map:
                return df_eval[lower_map[candidate]].tolist()
        for col in df_eval.columns:
            if pd.api.types.is_datetime64_any_dtype(df_eval[col]):
                return df_eval[col].tolist()
        return None

    def _evaluate_and_save(
        self,
        workspace: TrainingRunWorkspace,
        model: Any,
        X_eval: pd.DataFrame,
        y_eval: pd.Series,
        card_ids: Optional[List[Any]] = None,
        timestamps: Optional[List[Any]] = None,
        card_column: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Evaluate fitted model and write metrics.json to the workspace."""
        y_pred = model.predict(X_eval)
        y_prob = None
        if hasattr(model, "predict_proba"):
            try:
                y_prob = model.predict_proba(X_eval)[:, 1]
            except Exception as e:
                logger.warning(f"Could not compute prediction probabilities: {e}")

        return self.write_evaluation(
            workspace,
            y_eval,
            y_pred,
            y_prob,
            card_ids=card_ids,
            timestamps=timestamps,
            card_column=card_column,
        )

    @staticmethod
    def write_evaluation(
        workspace: TrainingRunWorkspace,
        y_eval: Any,
        y_pred: Any,
        y_prob: Optional[Any],
        card_ids: Optional[List[Any]] = None,
        timestamps: Optional[List[Any]] = None,
        card_column: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Compute shared MetricEvaluator metrics and write metrics.json + eval_predictions.parquet."""
        metrics = MetricEvaluator.evaluate(
            y_eval,
            y_pred,
            y_prob,
            card_ids=card_ids,
            timestamps=timestamps,
            card_column=card_column,
        )

        workspace.output_dir.mkdir(parents=True, exist_ok=True)

        # Persist test predictions for threshold tuning and cost curve analysis
        try:
            df_eval_pred = pd.DataFrame({
                "y_true": np.asarray(y_eval),
                "y_prob": np.asarray(y_prob) if y_prob is not None else np.asarray(y_pred, dtype=float),
            })
            df_eval_pred.to_parquet(workspace.eval_predictions_path, index=False)
        except Exception as e:
            logger.warning(f"Failed to save eval_predictions.parquet: {e}")

        with open(workspace.metrics_path, "w", encoding="utf-8") as f:
            json.dump(metrics, f, indent=2)

        return metrics

    @abstractmethod
    def _fit_model(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        hyperparameters: Dict[str, Any],
    ) -> Any:
        """Initialize and fit the concrete algorithm estimator."""
        pass

    @abstractmethod
    def _save_artifacts(
        self,
        workspace: TrainingRunWorkspace,
        model: Any,
        preprocessor: Optional[Any] = None,
    ) -> None:
        """Serialize and save algorithm-specific artifacts into workspace.model_dir."""
        pass


class RandomForestTrainer(BuiltinModelTrainer):
    """Concrete trainer for Scikit-Learn Random Forest Classifier."""

    framework: str = "scikit-learn"
    artifact_format: str = "joblib"
    primary_artifact_filename: str = "model.joblib"
    export_artifacts: List[Tuple[str, str]] = []

    def _fit_model(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        hyperparameters: Dict[str, Any],
    ) -> Any:
        from sklearn.ensemble import RandomForestClassifier

        params = {k: v for k, v in hyperparameters.items() if v is not None}
        params.setdefault("random_state", 42)
        if isinstance(params.get("class_weight"), str):
            raw_cw = params["class_weight"].strip().lower()
            if raw_cw == "auto":
                # ISS-068 (usfds-experiments parity): balance only when n_neg / n_pos > 2.
                params["class_weight"] = "balanced" if _imbalance_ratio(y_train) > 2.0 else None
            elif raw_cw in ("none", "null", ""):
                params["class_weight"] = None

        model = RandomForestClassifier(**params)
        model.fit(X_train, y_train)
        return model

    def _save_artifacts(
        self,
        workspace: TrainingRunWorkspace,
        model: Any,
        preprocessor: Optional[Any] = None,
    ) -> None:
        workspace.model_dir.mkdir(parents=True, exist_ok=True)
        joblib.dump(model, workspace.model_dir / "model.joblib")
        if preprocessor is not None:
            joblib.dump(preprocessor, workspace.model_dir / "preprocessor.joblib")


class XGBoostTrainer(BuiltinModelTrainer):
    """Concrete trainer for XGBoost Classifier."""

    framework: str = "xgboost"
    artifact_format: str = "joblib"
    primary_artifact_filename: str = "model.joblib"
    export_artifacts: List[Tuple[str, str]] = [("model.json", "xgboost_json")]

    def _fit_model(
        self,
        X_train: pd.DataFrame,
        y_train: pd.Series,
        hyperparameters: Dict[str, Any],
    ) -> Any:
        import xgboost as xgb

        params = {k: v for k, v in hyperparameters.items() if v is not None}
        params.setdefault("random_state", 42)
        params.setdefault("eval_metric", "logloss")
        if isinstance(params.get("scale_pos_weight"), str):
            raw_spw = params["scale_pos_weight"].strip().lower()
            # ISS-068 (usfds-experiments parity): 'auto' -> n_neg / n_pos of the train split.
            params["scale_pos_weight"] = _imbalance_ratio(y_train) if raw_spw == "auto" else float(raw_spw)

        model = xgb.XGBClassifier(**params)
        model.fit(X_train, y_train)
        return model

    def _save_artifacts(
        self,
        workspace: TrainingRunWorkspace,
        model: Any,
        preprocessor: Optional[Any] = None,
    ) -> None:
        workspace.model_dir.mkdir(parents=True, exist_ok=True)
        joblib.dump(model, workspace.model_dir / "model.joblib")
        if preprocessor is not None:
            joblib.dump(preprocessor, workspace.model_dir / "preprocessor.joblib")
        try:
            model.save_model(str(workspace.model_dir / "model.json"))
        except Exception as e:
            logger.warning(f"Failed to export native xgb model.json: {e}")
