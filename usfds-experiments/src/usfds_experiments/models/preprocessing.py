"""Shared train-only tabular preprocessing, label/proba helpers, and timestamp utilities (INV-009, INV-010)."""
from __future__ import annotations

from typing import Any, Iterable, List, Optional, Tuple

import numpy as np
import polars as pl
from sklearn.impute import SimpleImputer
from sklearn.metrics import average_precision_score
from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

from usfds_experiments.models.base import DatasetSchema

_STRING_DTYPES = (pl.Utf8, pl.String, pl.Categorical, pl.Enum)

_DATETIME_FALLBACK_FORMATS: Tuple[str, ...] = (
	"%Y-%m-%dT%H:%M:%S%.fZ",
	"%Y-%m-%dT%H:%M:%SZ",
	"%Y-%m-%dT%H:%M:%S",
	"%Y-%m-%d %H:%M:%S%.f",
	"%Y-%m-%d %H:%M:%S",
	"%Y-%m-%d",
	"%m/%d/%Y %H:%M:%S",
	"%d/%m/%Y %H:%M:%S",
)


def to_epoch_seconds(series: pl.Series) -> np.ndarray:
	"""Convert numeric, Datetime, Date, or string timestamps to finite float64 epoch seconds.

	Fails fast with ValueError on null, NaN/Inf, or unparseable timestamp values instead of
	silently collapsing them to Unix epoch 0.
	"""
	if len(series) == 0:
		return np.empty(0, dtype=np.float64)

	if series.null_count() > 0:
		raise ValueError(
			f"Timestamp column '{series.name}' contains {series.null_count()} null value(s)."
		)

	dtype = series.dtype
	if dtype.is_numeric():
		arr = series.cast(pl.Float64, strict=False).to_numpy().astype(np.float64)
		if not np.all(np.isfinite(arr)):
			raise ValueError(f"Timestamp column '{series.name}' contains NaN or Inf values.")
		return arr

	if isinstance(dtype, pl.Datetime):
		us = series.dt.epoch(time_unit="us").cast(pl.Float64).to_numpy().astype(np.float64)
		return us / 1_000_000.0

	if dtype == pl.Date:
		days = series.cast(pl.Int64).to_numpy().astype(np.float64)
		return days * 86_400.0

	str_series = series.cast(pl.String).str.strip_chars()
	# 1. Try numeric string timestamps (e.g. "1700000000", "86400.0")
	numeric_try = str_series.cast(pl.Float64, strict=False)
	if numeric_try.null_count() == 0:
		arr = numeric_try.to_numpy().astype(np.float64)
		if np.all(np.isfinite(arr)):
			return arr

	# 2. Try Polars ISO inference and explicit common formats without crashing on ComputeError
	for kwargs in ({"time_zone": "UTC"}, {}):
		try:
			parsed = str_series.str.to_datetime(strict=False, **kwargs)
			if parsed.null_count() == 0:
				return parsed.dt.epoch(time_unit="us").cast(pl.Float64).to_numpy() / 1_000_000.0
		except pl.exceptions.ComputeError:
			pass

	for fmt in _DATETIME_FALLBACK_FORMATS:
		try:
			parsed = str_series.str.strptime(pl.Datetime("us"), format=fmt, strict=False)
			if parsed.null_count() == 0:
				return parsed.dt.epoch(time_unit="us").cast(pl.Float64).to_numpy() / 1_000_000.0
		except pl.exceptions.ComputeError:
			pass

	raise ValueError(
		f"Timestamp column '{series.name}' contains unparseable datetime values "
		f"(sample: {str_series.head(3).to_list()})."
	)


def to_polars_datetime_col(df: pl.DataFrame, time_col: str, alias: str = "__exp_dt") -> pl.DataFrame:
	"""Attach a non-null Polars Datetime(us) column derived from numeric, Datetime, or string timestamps."""
	epoch_sec = to_epoch_seconds(df[time_col])
	epoch_us = np.round(epoch_sec * 1_000_000.0).astype(np.int64)
	dt_series = pl.Series(alias, epoch_us, dtype=pl.Int64).cast(pl.Datetime("us"))
	return df.with_columns(dt_series)


def safe_val_pr_auc(y_true: np.ndarray, y_prob: np.ndarray) -> float:
	"""Compute PR-AUC for early stopping without crashing on empty or single-class validation splits."""
	if len(y_true) == 0 or len(np.unique(y_true)) < 2:
		return 0.0
	return float(average_precision_score(y_true, y_prob))


def extract_positive_proba(model: Any, X: np.ndarray) -> np.ndarray:
	"""Safely extract class-1 probabilities from sklearn/XGBoost classifiers even on single-class fits."""
	if len(X) == 0:
		return np.empty(0, dtype=np.float64)
	proba = np.asarray(model.predict_proba(X), dtype=np.float64)
	classes = list(getattr(model, "classes_", [0, 1]))
	if proba.ndim == 2 and 1 in classes:
		return proba[:, classes.index(1)].astype(np.float64)
	if proba.ndim == 2 and proba.shape[1] == 1:
		only_cls = int(classes[0]) if classes else 0
		return np.ones(len(X), dtype=np.float64) if only_cls == 1 else np.zeros(len(X), dtype=np.float64)
	return proba.reshape(-1).astype(np.float64)


class TabularExperimentPreprocessor:
	"""Train-only imputer, scaler, and categorical encoder excluding NON_ML_COLUMNS (INV-009)."""

	def __init__(
		self,
		schema: DatasetSchema,
		scale_numeric: bool = True,
		cat_encoding: str = "ohe",
		max_categories: int = 32,
		extra_exclude: Optional[Iterable[str]] = None,
	) -> None:
		if cat_encoding not in {"ohe", "ordinal"}:
			raise ValueError(f"Unsupported cat_encoding '{cat_encoding}'. Expected 'ohe' or 'ordinal'.")
		self.schema = schema
		self.scale_numeric = scale_numeric
		self.cat_encoding = cat_encoding
		self.max_categories = max_categories
		self.extra_exclude = {c.lower() for c in (extra_exclude or ())}

		self.num_cols: List[str] = []
		self.cat_cols: List[str] = []
		self.num_imputer: Optional[SimpleImputer] = None
		self.num_scaler: Optional[StandardScaler] = None
		self.cat_encoder: Optional[object] = None
		self.feature_dim_: int = 0

	def _select_columns(self, df: pl.DataFrame) -> Tuple[List[str], List[str]]:
		excluded = set(self.schema.non_ml_cols) | self.extra_exclude
		num_cols: List[str] = []
		cat_cols: List[str] = []
		for col in df.columns:
			if col.lower() in excluded:
				continue
			dtype = df[col].dtype
			if dtype in _STRING_DTYPES:
				cat_cols.append(col)
			elif dtype.is_numeric() or dtype == pl.Boolean:
				num_cols.append(col)
			else:
				continue
		return num_cols, cat_cols

	def _extract_numeric(self, df: pl.DataFrame) -> np.ndarray:
		exprs = [pl.col(c).cast(pl.Float64, strict=False).alias(c) for c in self.num_cols]
		arr = df.select(exprs).to_numpy().astype(np.float64)
		arr = np.where(np.isfinite(arr), arr, np.nan)
		return arr

	def _extract_categorical(self, df: pl.DataFrame) -> np.ndarray:
		exprs = [pl.col(c).cast(pl.String).fill_null("__missing__").alias(c) for c in self.cat_cols]
		return df.select(exprs).to_numpy().astype(object)

	def fit_transform(self, train_df: pl.DataFrame) -> np.ndarray:
		"""Fit all transformers strictly on train_df and return float32 feature matrix."""
		self.num_cols, self.cat_cols = self._select_columns(train_df)
		parts: List[np.ndarray] = []

		if self.num_cols:
			num_raw = self._extract_numeric(train_df)
			self.num_imputer = SimpleImputer(strategy="median", keep_empty_features=True)
			num_imp = self.num_imputer.fit_transform(num_raw)
			if self.scale_numeric:
				self.num_scaler = StandardScaler()
				num_out = self.num_scaler.fit_transform(num_imp)
			else:
				num_out = num_imp
			parts.append(np.nan_to_num(num_out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32))

		if self.cat_cols:
			cat_raw = self._extract_categorical(train_df)
			if self.cat_encoding == "ordinal":
				enc = OrdinalEncoder(
					handle_unknown="use_encoded_value",
					unknown_value=-1,
					encoded_missing_value=-1,
				)
				cat_out = enc.fit_transform(cat_raw).astype(np.float32)
				self.cat_encoder = enc
			else:
				enc = OneHotEncoder(
					handle_unknown="ignore",
					sparse_output=False,
					max_categories=self.max_categories,
				)
				cat_out = enc.fit_transform(cat_raw).astype(np.float32)
				self.cat_encoder = enc
			parts.append(np.nan_to_num(cat_out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32))

		if not parts:
			raise ValueError("No usable ML feature columns found after excluding non-ML columns.")

		matrix = np.concatenate(parts, axis=1) if len(parts) > 1 else parts[0]
		self.feature_dim_ = int(matrix.shape[1])
		return matrix

	def transform(self, df: pl.DataFrame) -> np.ndarray:
		"""Transform val/test DataFrame using statistics fitted strictly on train_df."""
		if len(df) == 0:
			return np.empty((0, self.feature_dim_), dtype=np.float32)

		parts: List[np.ndarray] = []

		if self.num_cols and self.num_imputer is not None:
			num_raw = self._extract_numeric(df)
			num_imp = self.num_imputer.transform(num_raw)
			if self.scale_numeric and self.num_scaler is not None:
				num_out = self.num_scaler.transform(num_imp)
			else:
				num_out = num_imp
			parts.append(np.nan_to_num(num_out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32))

		if self.cat_cols and self.cat_encoder is not None:
			cat_raw = self._extract_categorical(df)
			cat_out = self.cat_encoder.transform(cat_raw).astype(np.float32)  # type: ignore[attr-defined]
			parts.append(np.nan_to_num(cat_out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32))

		if not parts:
			raise RuntimeError("TabularExperimentPreprocessor must be fitted before transform().")

		return np.concatenate(parts, axis=1) if len(parts) > 1 else parts[0]
