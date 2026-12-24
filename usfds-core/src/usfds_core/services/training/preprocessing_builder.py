"""Model-owned tabular preprocessing pipeline builder (ISS-077).

Zero pandas imports (`INV-016`): operates on duck-typed DataFrames / NumPy arrays
and exports picklable module-level transformers for `preprocessor.joblib` and
`FrameScoringModel` inference parity (`C3`).
"""
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.compose import ColumnTransformer
from sklearn.decomposition import PCA
from sklearn.feature_selection import RFE, SelectKBest, f_classif, mutual_info_classif
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline as SklearnPipeline
from sklearn.preprocessing import (
	FunctionTransformer,
	MinMaxScaler,
	OneHotEncoder,
	OrdinalEncoder,
	RobustScaler,
	StandardScaler,
)

from usfds_core.domain.schemas.training_config import TrainingPreprocessingConfig

_XGB_UNSAFE_COL_RE = re.compile(r"[\[\]<]")


def sanitize_feature_names(names: Sequence[str]) -> List[str]:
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


def _is_missing_scalar(val: Any) -> bool:
	if val is None:
		return True
	if isinstance(val, (float, np.floating)):
		return bool(np.isnan(val))
	tname = type(val).__name__
	if tname in ("NAType", "NaTType"):
		return True
	try:
		return val != val  # NaN check
	except Exception:
		return False


def _to_object_matrix(X: Any) -> np.ndarray:
	if hasattr(X, "to_numpy"):
		try:
			return np.asarray(X.to_numpy(dtype=object, na_value=None), dtype=object)
		except TypeError:
			return np.asarray(X.to_numpy(dtype=object), dtype=object)
	return np.asarray(X, dtype=object)


def _to_float64_matrix(X: Any) -> np.ndarray:
	if hasattr(X, "to_numpy"):
		arr = _to_object_matrix(X)
	else:
		arr = np.asarray(X, dtype=object)
	if arr.ndim == 1:
		arr = arr.reshape(-1, 1)
	try:
		out = arr.astype(np.float64)
		return np.where(np.isfinite(out), out, np.nan)
	except (TypeError, ValueError):
		out = np.empty(arr.shape, dtype=np.float64)
		for idx, val in np.ndenumerate(arr):
			if _is_missing_scalar(val):
				out[idx] = np.nan
			else:
				try:
					fval = float(val)
					out[idx] = fval if np.isfinite(fval) else np.nan
				except (TypeError, ValueError):
					out[idx] = np.nan
		return out


class NumericCoercer(BaseEstimator, TransformerMixin):
	"""Coerce numeric / nullable boolean / object columns to float64 with np.nan for missing/Inf."""

	def fit(self, X: Any, y: Optional[Any] = None) -> "NumericCoercer":
		return self

	def transform(self, X: Any) -> np.ndarray:
		return _to_float64_matrix(X)

	def get_feature_names_out(self, input_features: Optional[Sequence[str]] = None) -> np.ndarray:
		if input_features is not None:
			return np.asarray([str(c) for c in input_features], dtype=object)
		if hasattr(X := getattr(self, "feature_names_in_", None), "__iter__"):
			return np.asarray(list(X), dtype=object)
		return np.asarray([], dtype=object)


class CategoricalNormalizer(BaseEstimator, TransformerMixin):
	"""Normalize missing sentinels (None, pd.NA, NaN) to np.nan and coerce non-nulls to str (zero pandas)."""

	def fit(self, X: Any, y: Optional[Any] = None) -> "CategoricalNormalizer":
		return self

	def transform(self, X: Any) -> np.ndarray:
		arr = _to_object_matrix(X)
		if arr.ndim == 1:
			arr = arr.reshape(-1, 1)
		out = np.empty(arr.shape, dtype=object)
		for idx, val in np.ndenumerate(arr):
			out[idx] = np.nan if _is_missing_scalar(val) else str(val)
		return out

	def get_feature_names_out(self, input_features: Optional[Sequence[str]] = None) -> np.ndarray:
		if input_features is not None:
			return np.asarray([str(c) for c in input_features], dtype=object)
		return np.asarray([], dtype=object)


class PercentileClipper(BaseEstimator, TransformerMixin):
	"""Train-only per-column quantile clipping to bound extreme numerical outliers."""

	def __init__(self, lower_percentile: float = 0.01, upper_percentile: float = 0.99) -> None:
		self.lower_percentile = float(lower_percentile)
		self.upper_percentile = float(upper_percentile)
		self.lower_bounds_: Optional[np.ndarray] = None
		self.upper_bounds_: Optional[np.ndarray] = None

	def fit(self, X: Any, y: Optional[Any] = None) -> "PercentileClipper":
		arr = np.asarray(X, dtype=np.float64)
		if arr.ndim == 1:
			arr = arr.reshape(-1, 1)
		n_cols = arr.shape[1]
		lows = np.full(n_cols, -np.inf, dtype=np.float64)
		highs = np.full(n_cols, np.inf, dtype=np.float64)
		for j in range(n_cols):
			col = arr[:, j]
			finite = col[np.isfinite(col)]
			if finite.size > 0:
				lows[j] = float(np.percentile(finite, self.lower_percentile * 100.0))
				highs[j] = float(np.percentile(finite, self.upper_percentile * 100.0))
		self.lower_bounds_ = lows
		self.upper_bounds_ = highs
		return self

	def transform(self, X: Any) -> np.ndarray:
		if self.lower_bounds_ is None or self.upper_bounds_ is None:
			raise RuntimeError("PercentileClipper must be fitted before transform().")
		arr = np.asarray(X, dtype=np.float64).copy()
		if arr.ndim == 1:
			arr = arr.reshape(-1, 1)
		for j in range(arr.shape[1]):
			mask = np.isfinite(arr[:, j])
			arr[mask, j] = np.clip(arr[mask, j], self.lower_bounds_[j], self.upper_bounds_[j])
		return arr

	def get_feature_names_out(self, input_features: Optional[Sequence[str]] = None) -> np.ndarray:
		if input_features is not None:
			return np.asarray([str(c) for c in input_features], dtype=object)
		return np.asarray([f"f_{i}" for i in range(len(self.lower_bounds_ or []))], dtype=object)


class SignedLog1pTransformer(BaseEstimator, TransformerMixin):
	"""Sign-preserving log1p(x) = sign(x) * log1p(|x|), safe for negative values."""

	def fit(self, X: Any, y: Optional[Any] = None) -> "SignedLog1pTransformer":
		return self

	def transform(self, X: Any) -> np.ndarray:
		arr = np.asarray(X, dtype=np.float64)
		return np.sign(arr) * np.log1p(np.abs(arr))

	def get_feature_names_out(self, input_features: Optional[Sequence[str]] = None) -> np.ndarray:
		if input_features is not None:
			return np.asarray([str(c) for c in input_features], dtype=object)
		return np.asarray([], dtype=object)


class TabularModelPreprocessor(BaseEstimator, TransformerMixin):
	"""Transform-only picklable tabular preprocessor embedded in `preprocessor.joblib` / `FrameScoringModel`.

	Does NOT expose `.steps` so `BatchInferenceExecutor.run_feature_transformations` invokes
	`.transform(df)` directly, while exposing `.named_transformers_` for backward compatibility.
	"""

	def __init__(
		self,
		num_cols: List[str],
		cat_cols: List[str],
		column_transformer: ColumnTransformer,
		dim_reducer: Optional[Any] = None,
		feature_names_out: Optional[List[str]] = None,
	) -> None:
		self.num_cols = list(num_cols)
		self.cat_cols = list(cat_cols)
		self.column_transformer_ = column_transformer
		self.dim_reducer_ = dim_reducer
		self.feature_names_out_ = list(feature_names_out or [])
		self.feature_dim = len(self.feature_names_out_)

	@property
	def named_transformers_(self) -> Any:
		return self.column_transformer_.named_transformers_

	@property
	def expected_columns(self) -> List[str]:
		return self.num_cols + self.cat_cols

	def get_feature_names_out(self, input_features: Optional[Sequence[str]] = None) -> np.ndarray:
		return np.asarray(self.feature_names_out_, dtype=object)

	def transform(self, X: Any) -> np.ndarray:
		if hasattr(X, "columns"):
			missing = [c for c in self.expected_columns if c not in X.columns]
			if missing:
				raise ValueError(f"Dữ liệu đầu vào thiếu cột đặc trưng mô hình cần: {missing}")
			if len(X) == 0:
				return np.empty((0, self.feature_dim), dtype=np.float32)
		arr = self.column_transformer_.transform(X)
		arr = np.nan_to_num(np.asarray(arr, dtype=np.float32), nan=0.0, posinf=0.0, neginf=0.0)
		if self.dim_reducer_ is not None:
			arr = self.dim_reducer_.transform(arr)
			arr = np.nan_to_num(np.asarray(arr, dtype=np.float32), nan=0.0, posinf=0.0, neginf=0.0)
		return arr


def _build_scaler(scaler_type: str) -> Optional[Any]:
	key = str(scaler_type or "standard").strip().lower()
	if key == "none":
		return None
	mapping = {
		"standard": StandardScaler(),
		"minmax": MinMaxScaler(),
		"robust": RobustScaler(),
		"log1p": SignedLog1pTransformer(),
	}
	if key not in mapping:
		raise ValueError(f"Scaler '{scaler_type}' không được hỗ trợ.")
	return mapping[key]


def _build_encoder_step(encoder_type: str, max_categories: int) -> Tuple[str, Any]:
	key = str(encoder_type or "one_hot").strip().lower()
	if key == "one_hot":
		return (
			"ohe",
			OneHotEncoder(
				handle_unknown="ignore",
				sparse_output=False,
				max_categories=int(max_categories),
				dtype=np.float32,
			),
		)
	if key == "ordinal":
		return (
			"encoder",
			OrdinalEncoder(
				handle_unknown="use_encoded_value",
				unknown_value=-1,
				encoded_missing_value=-1,
			),
		)
	if key == "binary":
		import category_encoders as ce

		return (
			"encoder",
			ce.BinaryEncoder(handle_unknown="value", handle_missing="value", return_df=False),
		)
	raise ValueError(f"Categorical encoder '{encoder_type}' không được hỗ trợ.")


def _mutual_info_score_func(X_in: Any, y_in: Any) -> Any:
	"""Picklable mutual information scorer for SelectKBest."""
	return mutual_info_classif(X_in, y_in, random_state=42)


def _fit_dim_reducer(
	X: np.ndarray,
	y: np.ndarray,
	config: TrainingPreprocessingConfig,
	base_names: List[str],
) -> Tuple[Optional[Any], np.ndarray, List[str], Optional[int]]:
	method = str(config.dim_reduction.method or "none").strip().lower()
	if method == "none":
		return None, X, base_names, None

	n_samples, n_features = X.shape
	if n_features <= 1:
		return None, X, base_names, n_features

	if method == "pca":
		eff = max(1, min(int(config.dim_reduction.n_components), n_features, max(1, n_samples - 1)))
		reducer = PCA(n_components=eff, random_state=42)
		X_out = reducer.fit_transform(X)
		names = [f"pca_{i}" for i in range(X_out.shape[1])]
		return reducer, X_out, names, eff

	eff_k = max(1, min(int(config.dim_reduction.k_features), n_features))
	if method == "select_k_best_mi":
		reducer = SelectKBest(score_func=_mutual_info_score_func, k=eff_k)
		X_out = reducer.fit_transform(X, y)
		mask = reducer.get_support()
		names = [n for n, keep in zip(base_names, mask) if keep] or [f"f_{i}" for i in range(X_out.shape[1])]
		return reducer, X_out, names, eff_k

	if method == "select_k_best_f2":
		reducer = SelectKBest(score_func=f_classif, k=eff_k)
		X_out = reducer.fit_transform(X, y)
		mask = reducer.get_support()
		names = [n for n, keep in zip(base_names, mask) if keep] or [f"f_{i}" for i in range(X_out.shape[1])]
		return reducer, X_out, names, eff_k

	if method == "rfe":
		reducer = RFE(
			estimator=LogisticRegression(max_iter=500),
			n_features_to_select=eff_k,
			step=1,
		)
		X_out = reducer.fit_transform(X, y)
		mask = reducer.get_support()
		names = [n for n, keep in zip(base_names, mask) if keep] or [f"f_{i}" for i in range(X_out.shape[1])]
		return reducer, X_out, names, eff_k

	raise ValueError(f"Phương pháp giảm chiều '{method}' không được hỗ trợ.")


def _apply_resampling(
	X: np.ndarray,
	y: np.ndarray,
	config: TrainingPreprocessingConfig,
) -> Tuple[np.ndarray, np.ndarray, str]:
	method = str(config.resampling.method or "none").strip().lower()
	if method == "none":
		return X, y, "none"

	y_arr = np.asarray(y, dtype=int).ravel()
	n_pos = int(np.sum(y_arr == 1))
	n_neg = int(np.sum(y_arr == 0))
	if n_pos < 2 or n_neg < 2:
		raise ValueError(
			f"Không thể chạy resampling '{method}' khi một lớp có ít hơn 2 mẫu (n_pos={n_pos}, n_neg={n_neg})."
		)

	minority = min(n_pos, n_neg)
	k_neighbors = max(1, min(5, minority - 1))
	ss = config.resampling.sampling_strategy
	rs = config.resampling.random_state

	if method == "smote":
		from imblearn.over_sampling import SMOTE

		sampler = SMOTE(sampling_strategy=ss, random_state=rs, k_neighbors=k_neighbors)
	elif method == "adasyn":
		from imblearn.over_sampling import ADASYN

		sampler = ADASYN(sampling_strategy=ss, random_state=rs, n_neighbors=k_neighbors)
	elif method == "random_undersampling":
		from imblearn.under_sampling import RandomUnderSampler

		sampler = RandomUnderSampler(sampling_strategy=ss, random_state=rs)
	elif method == "tomek_links":
		from imblearn.under_sampling import TomekLinks

		sampler = TomekLinks()
	elif method == "smote_tomek":
		from imblearn.combine import SMOTETomek
		from imblearn.over_sampling import SMOTE

		sampler = SMOTETomek(
			sampling_strategy=ss,
			random_state=rs,
			smote=SMOTE(sampling_strategy=ss, random_state=rs, k_neighbors=k_neighbors),
		)
	elif method == "smote_enn":
		from imblearn.combine import SMOTEENN
		from imblearn.over_sampling import SMOTE

		sampler = SMOTEENN(
			sampling_strategy=ss,
			random_state=rs,
			smote=SMOTE(sampling_strategy=ss, random_state=rs, k_neighbors=k_neighbors),
		)
	else:
		raise ValueError(f"Phương pháp resampling '{method}' không được hỗ trợ.")

	X_res, y_res = sampler.fit_resample(X, y_arr)
	return np.asarray(X_res, dtype=np.float32), np.asarray(y_res, dtype=int), method


def coerce_preprocessing_config(
	raw: Optional[Union[TrainingPreprocessingConfig, Dict[str, Any]]],
	default_raw: Optional[Dict[str, Any]] = None,
) -> TrainingPreprocessingConfig:
	"""Resolve a raw dict/config into a validated `TrainingPreprocessingConfig`."""
	if isinstance(raw, TrainingPreprocessingConfig):
		return raw
	if raw is None:
		return TrainingPreprocessingConfig.model_validate(default_raw or {})
	return TrainingPreprocessingConfig.model_validate(raw)


def fit_tabular_preprocessing(
	X_train: Any,
	y_train: Any,
	num_cols: List[str],
	cat_cols: List[str],
	config: Optional[Union[TrainingPreprocessingConfig, Dict[str, Any]]] = None,
	apply_resampling: bool = True,
) -> Tuple[TabularModelPreprocessor, np.ndarray, np.ndarray, Dict[str, Any]]:
	"""Fit transform-only preprocessing on train data and optionally resample train samples.

	Returns `(preprocessor, X_train_out, y_train_out, summary)`.
	"""
	if not num_cols and not cat_cols:
		raise ValueError("Không còn cột đặc trưng ML nào sau khi lọc cột non-ML / feature ablation.")

	cfg = coerce_preprocessing_config(config)
	y_arr = np.asarray(y_train, dtype=int).ravel()

	transformers: List[Tuple[str, Any, List[str]]] = []
	if num_cols:
		num_steps: List[Tuple[str, Any]] = [("coerce", NumericCoercer())]
		imp_strat = cfg.imputation.numeric_strategy
		if imp_strat == "constant":
			num_steps.append(
				("imputer", SimpleImputer(strategy="constant", fill_value=cfg.imputation.numeric_fill_value, keep_empty_features=True))
			)
		else:
			num_steps.append(("imputer", SimpleImputer(strategy=imp_strat, keep_empty_features=True)))

		if cfg.outlier_clipping.enabled:
			num_steps.append(
				(
					"clipper",
					PercentileClipper(
						lower_percentile=cfg.outlier_clipping.lower_percentile,
						upper_percentile=cfg.outlier_clipping.upper_percentile,
					),
				)
			)

		scaler = _build_scaler(str(cfg.scaler))
		if scaler is not None:
			num_steps.append(("scaler", scaler))

		transformers.append(("num", SklearnPipeline(num_steps), list(num_cols)))

	if cat_cols:
		cat_imp_strat = cfg.imputation.categorical_strategy
		cat_imputer = (
			SimpleImputer(
				strategy="constant",
				fill_value=cfg.imputation.categorical_fill_value,
				keep_empty_features=True,
			)
			if cat_imp_strat == "constant"
			else SimpleImputer(strategy="most_frequent", keep_empty_features=True)
		)
		enc_name, enc_step = _build_encoder_step(str(cfg.categorical_encoder), cfg.max_categories)
		cat_steps: List[Tuple[str, Any]] = [
			("normalize", CategoricalNormalizer()),
			("imputer", cat_imputer),
			(enc_name, enc_step),
		]
		transformers.append(("cat", SklearnPipeline(cat_steps), list(cat_cols)))

	col_tf = ColumnTransformer(
		transformers=transformers,
		remainder="drop",
		verbose_feature_names_out=False,
	)
	X_tf = col_tf.fit_transform(X_train, y_arr)
	X_tf = np.nan_to_num(np.asarray(X_tf, dtype=np.float32), nan=0.0, posinf=0.0, neginf=0.0)

	try:
		raw_names = [str(c) for c in col_tf.get_feature_names_out()]
	except Exception:
		raw_names = [f"f_{i}" for i in range(X_tf.shape[1])]
	if len(raw_names) != X_tf.shape[1]:
		raw_names = [f"f_{i}" for i in range(X_tf.shape[1])]
	base_names = sanitize_feature_names(raw_names)

	dim_reducer, X_reduced, final_names, eff_dim = _fit_dim_reducer(X_tf, y_arr, cfg, base_names)
	X_reduced = np.nan_to_num(np.asarray(X_reduced, dtype=np.float32), nan=0.0, posinf=0.0, neginf=0.0)
	final_names = sanitize_feature_names(final_names)

	preprocessor = TabularModelPreprocessor(
		num_cols=num_cols,
		cat_cols=cat_cols,
		column_transformer=col_tf,
		dim_reducer=dim_reducer,
		feature_names_out=final_names,
	)

	n_before = int(len(y_arr))
	if apply_resampling:
		X_out, y_out, applied_resampler = _apply_resampling(X_reduced, y_arr, cfg)
	else:
		X_out, y_out, applied_resampler = X_reduced, y_arr, "none"

	summary: Dict[str, Any] = {
		"input_num_columns": list(num_cols),
		"input_cat_columns": list(cat_cols),
		"encoded_feature_dim": int(X_tf.shape[1]),
		"final_feature_dim": int(X_out.shape[1]),
		"dim_reduction_method": str(cfg.dim_reduction.method),
		"dim_reduction_effective": eff_dim,
		"resampling_applied": applied_resampler,
		"train_rows_before_resampling": n_before,
		"train_rows_after_resampling": int(len(y_out)),
	}
	return preprocessor, X_out, y_out, summary
