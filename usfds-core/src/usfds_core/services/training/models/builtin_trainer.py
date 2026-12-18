from abc import ABC, abstractmethod
import inspect
import json
import logging
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import joblib
import numpy as np
import pandas as pd

from usfds_core.domain.schemas.preprocessing_config import NON_ML_COLUMNS, SystemColumn
from usfds_core.domain.schemas.system_metadata import resolve_canonical_column
from usfds_core.domain.schemas.training_config import TrainingPreprocessingConfig
from usfds_core.services.training.evaluators.metric_evaluator import MetricEvaluator, resolve_card_column
from usfds_core.services.training.models.base_trainer import BaseTrainer
from usfds_core.services.training.preprocessing_builder import (
	coerce_preprocessing_config,
	fit_tabular_preprocessing,
	sanitize_feature_names,
)
from usfds_core.services.training.workspace import TrainingRunWorkspace

logger = logging.getLogger(__name__)

DEFAULT_OHE_MAX_CATEGORIES = 32


def _normalize_categorical_values(X: Any) -> Any:
	"""Backward-compatible helper retained for unpickling legacy `preprocessor.joblib` artifacts."""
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
	return sanitize_feature_names(names)


def _imbalance_ratio(y_train: Any) -> float:
	"""n_neg / n_pos of the train labels (1.0 when there is no positive sample)."""
	y_arr = np.asarray(y_train).astype(int).ravel()
	n_pos = int(np.sum(y_arr == 1))
	return float(np.sum(y_arr == 0) / n_pos) if n_pos > 0 else 1.0


def _split_temporal_tail(
	X_train: pd.DataFrame,
	y_train: pd.Series,
	val_ratio: float,
) -> Tuple[pd.DataFrame, pd.Series, Optional[pd.DataFrame], Optional[pd.Series]]:
	"""Chronological tail validation split on train data only (`INV-009` anti-leakage)."""
	if val_ratio <= 0.0 or len(X_train) < 10:
		return X_train, y_train, None, None

	time_col = resolve_canonical_column([str(c) for c in X_train.columns], SystemColumn.TIMESTAMP)
	if time_col and time_col in X_train.columns:
		parsed_ts = pd.to_datetime(X_train[time_col], errors="coerce", utc=True)
		if not parsed_ts.isna().all():
			order = np.argsort(parsed_ts.fillna(pd.Timestamp.min.tz_localize("UTC")).to_numpy(), kind="mergesort")
			X_sorted = X_train.iloc[order].reset_index(drop=True)
			y_sorted = y_train.iloc[order].reset_index(drop=True)
		else:
			X_sorted = X_train.reset_index(drop=True)
			y_sorted = y_train.reset_index(drop=True)
	else:
		X_sorted = X_train.reset_index(drop=True)
		y_sorted = y_train.reset_index(drop=True)

	n_val = max(2, int(round(len(X_sorted) * float(val_ratio))))
	split_idx = len(X_sorted) - n_val
	if split_idx < 5:
		return X_train, y_train, None, None

	X_core = X_sorted.iloc[:split_idx].reset_index(drop=True)
	y_core = y_sorted.iloc[:split_idx].reset_index(drop=True)
	X_val = X_sorted.iloc[split_idx:].reset_index(drop=True)
	y_val = y_sorted.iloc[split_idx:].reset_index(drop=True)
	if len(np.unique(y_core)) < 2:
		raise ValueError(
			"Tập train lõi sau khi tách validation split không còn đủ cả 2 nhãn (0 và 1); hãy giảm val_ratio."
		)
	return X_core, y_core, X_val, y_val


class BuiltinModelTrainer(BaseTrainer, ABC):
	"""Abstract base class for built-in models, implementing the template training method:
	Load data -> Temporal-tail val split (optional) -> Fit model-owned preprocessor ->
	Fit estimator -> Save model & preprocessor artifacts -> Evaluate metrics -> Save metrics.json.
	"""

	@staticmethod
	def _resolve_max_categories(
		hyperparameters: Optional[Dict[str, Any]],
		kwargs: Dict[str, Any],
		prep_cfg: Optional[TrainingPreprocessingConfig] = None,
	) -> int:
		raw = kwargs.get("max_categories")
		if raw is None and hyperparameters:
			raw = hyperparameters.get("max_categories")
		if raw is None and prep_cfg is not None:
			raw = prep_cfg.max_categories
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
		selected_features = kwargs.get("selected_features")
		raw_prep = kwargs.get("preprocessing_config")
		prep_cfg = coerce_preprocessing_config(raw_prep, default_raw={"scaler": "none"} if raw_prep is not None else None)
		max_categories = self._resolve_max_categories(hyperparameters, kwargs, prep_cfg=prep_cfg)
		if raw_prep is None or "max_categories" in (hyperparameters or {}) or "max_categories" in kwargs:
			prep_cfg = prep_cfg.model_copy(update={"max_categories": max_categories})

		model_hyperparameters = {
			k: v for k, v in (hyperparameters or {}).items() if k != "max_categories"
		}

		X_train_raw, y_train, X_eval_raw, y_eval = self._load_data(workspace, target_column)
		eval_card_ids, eval_card_col = self._extract_eval_card_ids(X_eval_raw)
		eval_timestamps = self._extract_eval_timestamps(X_eval_raw)

		val_ratio = float(prep_cfg.validation.val_ratio or 0.0)
		patience = prep_cfg.validation.early_stopping_patience
		effective_val_ratio = val_ratio if patience is not None else 0.0
		X_train_core, y_train_core, X_val_raw, y_val = _split_temporal_tail(
			X_train_raw, y_train, effective_val_ratio
		)

		preprocessor, X_train_df, X_eval_df, prep_summary, X_val_df = self._fit_and_transform_with_config(
			X_train_core,
			y_train_core,
			X_eval_raw,
			X_val=X_val_raw,
			non_ml_columns=non_ml_columns,
			selected_features=selected_features,
			prep_cfg=prep_cfg,
		)

		logger.info(f"Training {self.__class__.__name__} on {len(X_train_df)} samples...")
		eval_set = None
		early_stopping_used = False
		if X_val_df is not None and y_val is not None and patience is not None and len(np.unique(y_val)) >= 2:
			eval_set = [(X_val_df, y_val)]

		model = self._fit_model_with_validation(
			X_train_df,
			y_train_core if len(X_train_df) == len(y_train_core) else pd.Series(prep_summary.pop("_y_train_resampled")),
			model_hyperparameters,
			eval_set=eval_set,
			early_stopping_patience=patience if eval_set is not None else None,
		)
		prep_summary.pop("_y_train_resampled", None)
		if eval_set is not None and getattr(self, "_used_early_stopping", False):
			early_stopping_used = True
		prep_summary["selected_features"] = list(selected_features) if selected_features else None
		prep_summary["val_ratio"] = val_ratio
		prep_summary["val_rows"] = int(len(X_val_df)) if X_val_df is not None else 0
		prep_summary["early_stopping_used"] = early_stopping_used

		self._save_artifacts(workspace, model, preprocessor=preprocessor)
		metrics = self._evaluate_and_save(
			workspace,
			model,
			X_eval_df,
			y_eval,
			card_ids=eval_card_ids,
			timestamps=eval_timestamps,
			card_column=eval_card_col,
			extra_metrics={"preprocessing_summary": prep_summary},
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

	def _resolve_feature_columns(
		self,
		X_train: pd.DataFrame,
		non_ml_columns: Optional[Iterable[str]] = None,
		selected_features: Optional[Iterable[str]] = None,
	) -> Tuple[List[str], List[str], List[str]]:
		effective_non_ml = {str(c).lower() for c in NON_ML_COLUMNS}
		if non_ml_columns:
			effective_non_ml.update(str(c).lower() for c in non_ml_columns if c)

		allowed_cols = [
			str(c)
			for c in X_train.columns
			if str(c).lower() not in effective_non_ml and not pd.api.types.is_datetime64_any_dtype(X_train[c])
		]
		if selected_features is not None:
			requested = [str(c) for c in selected_features if c]
			allowed_set = set(allowed_cols)
			missing_or_invalid = [c for c in requested if c not in allowed_set]
			if missing_or_invalid:
				raise ValueError(
					f"Danh sách selected_features chứa cột không hợp lệ hoặc không tồn tại: {missing_or_invalid}"
				)
			feature_cols = requested
		else:
			feature_cols = allowed_cols

		if not feature_cols:
			raise ValueError("Không còn cột đặc trưng ML nào sau khi lọc non_ml_columns / selected_features.")

		cat_cols: List[str] = [
			c for c in feature_cols
			if pd.api.types.is_object_dtype(X_train[c])
			or isinstance(X_train[c].dtype, pd.CategoricalDtype)
			or pd.api.types.is_string_dtype(X_train[c])
		]
		num_cols: List[str] = [c for c in feature_cols if c not in cat_cols]
		return feature_cols, num_cols, cat_cols

	def _fit_and_transform_with_config(
		self,
		X_train: pd.DataFrame,
		y_train: pd.Series,
		X_eval: pd.DataFrame,
		X_val: Optional[pd.DataFrame] = None,
		non_ml_columns: Optional[Iterable[str]] = None,
		selected_features: Optional[Iterable[str]] = None,
		prep_cfg: Optional[TrainingPreprocessingConfig] = None,
	) -> Tuple[Any, pd.DataFrame, pd.DataFrame, Dict[str, Any], Optional[pd.DataFrame]]:
		cfg = coerce_preprocessing_config(prep_cfg)
		feature_cols, num_cols, cat_cols = self._resolve_feature_columns(
			X_train, non_ml_columns=non_ml_columns, selected_features=selected_features
		)
		preprocessor, X_tr_arr, y_tr_res, summary = fit_tabular_preprocessing(
			X_train[feature_cols],
			y_train.to_numpy(dtype=int),
			num_cols=num_cols,
			cat_cols=cat_cols,
			config=cfg,
			apply_resampling=True,
		)
		summary["_y_train_resampled"] = y_tr_res
		X_ev_arr = np.asarray(preprocessor.transform(X_eval[feature_cols]), dtype=np.float32)
		X_val_arr = (
			np.asarray(preprocessor.transform(X_val[feature_cols]), dtype=np.float32)
			if X_val is not None
			else None
		)
		feat_names = list(preprocessor.get_feature_names_out())
		X_tr_df = pd.DataFrame(X_tr_arr, columns=feat_names)
		X_ev_df = pd.DataFrame(X_ev_arr, columns=feat_names, index=X_eval.index)
		X_val_df = pd.DataFrame(X_val_arr, columns=feat_names, index=X_val.index) if X_val_arr is not None and X_val is not None else None
		return preprocessor, X_tr_df, X_ev_df, summary, X_val_df

	def _fit_and_transform_features(
		self,
		X_train: pd.DataFrame,
		X_eval: pd.DataFrame,
		non_ml_columns: Optional[Iterable[str]] = None,
		max_categories: int = DEFAULT_OHE_MAX_CATEGORIES,
	) -> Tuple[Any, pd.DataFrame, pd.DataFrame]:
		"""Backward-compatible helper for callers expecting `(preprocessor, X_tr_df, X_ev_df)`."""
		if isinstance(max_categories, bool) or int(max_categories) < 2:
			raise ValueError(f"max_categories must be >= 2, got {max_categories!r}.")
		cfg = TrainingPreprocessingConfig(max_categories=int(max_categories))
		dummy_y = pd.Series(np.zeros(len(X_train), dtype=int))
		preprocessor, X_tr_df, X_ev_df, _, _ = self._fit_and_transform_with_config(
			X_train,
			dummy_y,
			X_eval,
			non_ml_columns=non_ml_columns,
			prep_cfg=cfg,
		)
		# Disable resampling above by passing apply_resampling=False when called directly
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

	def _fit_model_with_validation(
		self,
		X_train: pd.DataFrame,
		y_train: pd.Series,
		hyperparameters: Dict[str, Any],
		eval_set: Optional[List[Tuple[pd.DataFrame, pd.Series]]] = None,
		early_stopping_patience: Optional[int] = None,
	) -> Any:
		self._used_early_stopping = False
		sig = inspect.signature(self._fit_model)
		if "eval_set" in sig.parameters:
			return self._fit_model(
				X_train,
				y_train,
				hyperparameters,
				eval_set=eval_set,
				early_stopping_patience=early_stopping_patience,
			)
		return self._fit_model(X_train, y_train, hyperparameters)

	def _evaluate_and_save(
		self,
		workspace: TrainingRunWorkspace,
		model: Any,
		X_eval: pd.DataFrame,
		y_eval: pd.Series,
		card_ids: Optional[List[Any]] = None,
		timestamps: Optional[List[Any]] = None,
		card_column: Optional[str] = None,
		extra_metrics: Optional[Dict[str, Any]] = None,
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
			extra_metrics=extra_metrics,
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
		extra_metrics: Optional[Dict[str, Any]] = None,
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
		if extra_metrics:
			metrics.update(extra_metrics)

		workspace.output_dir.mkdir(parents=True, exist_ok=True)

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

	_ALLOWED_PARAMS = {
		"n_estimators",
		"max_depth",
		"random_state",
		"class_weight",
		"min_samples_split",
		"min_samples_leaf",
		"max_features",
		"criterion",
		"bootstrap",
	}

	def _fit_model(
		self,
		X_train: pd.DataFrame,
		y_train: pd.Series,
		hyperparameters: Dict[str, Any],
	) -> Any:
		from sklearn.ensemble import RandomForestClassifier

		params = {k: v for k, v in hyperparameters.items() if v is not None and k in self._ALLOWED_PARAMS}
		params.setdefault("random_state", 42)
		if isinstance(params.get("class_weight"), str):
			raw_cw = params["class_weight"].strip().lower()
			if raw_cw == "auto":
				params["class_weight"] = "balanced" if _imbalance_ratio(y_train) > 2.0 else None
			elif raw_cw in ("none", "null", ""):
				params["class_weight"] = None

		if isinstance(params.get("max_features"), str):
			raw_mf = params["max_features"].strip().lower()
			if raw_mf in ("none", "null", ""):
				params["max_features"] = None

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

	_ALLOWED_PARAMS = {
		"n_estimators",
		"max_depth",
		"learning_rate",
		"random_state",
		"scale_pos_weight",
		"subsample",
		"colsample_bytree",
		"min_child_weight",
		"gamma",
		"reg_alpha",
		"reg_lambda",
		"max_delta_step",
		"eval_metric",
	}

	def _fit_model(
		self,
		X_train: pd.DataFrame,
		y_train: pd.Series,
		hyperparameters: Dict[str, Any],
		eval_set: Optional[List[Tuple[pd.DataFrame, pd.Series]]] = None,
		early_stopping_patience: Optional[int] = None,
	) -> Any:
		import xgboost as xgb

		params = {k: v for k, v in hyperparameters.items() if v is not None and k in self._ALLOWED_PARAMS}
		params.setdefault("random_state", 42)
		params.setdefault("eval_metric", "logloss")
		if isinstance(params.get("scale_pos_weight"), str):
			raw_spw = params["scale_pos_weight"].strip().lower()
			params["scale_pos_weight"] = _imbalance_ratio(y_train) if raw_spw == "auto" else float(raw_spw)

		if eval_set and early_stopping_patience is not None and int(early_stopping_patience) >= 1:
			params["early_stopping_rounds"] = int(early_stopping_patience)
			self._used_early_stopping = True
			model = xgb.XGBClassifier(**params)
			model.fit(X_train, y_train, eval_set=eval_set, verbose=False)
			return model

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
