"""Frame-level data helpers for deep built-in models (ISS-068).

INV-016 exception (user-approved 26-11-30, tracked in ISS-055): this is the ONLY deep built-in module
that imports pandas. Loading, column roles, label checks and tabular encoding live here; networks,
frame models and trainers receive NumPy arrays from these helpers.
"""
from dataclasses import dataclass
from typing import Any, Iterable, List, Optional, Set, Tuple

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline as SklearnPipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

from usfds_core.domain.schemas.preprocessing_config import NON_ML_COLUMNS, SystemColumn
from usfds_core.domain.schemas.system_metadata import DEFAULT_SYSTEM_COLUMN_ALIASES, resolve_canonical_column
from usfds_core.services.training.models.builtin_trainer import _normalize_categorical_values
from usfds_core.services.training.workspace import TrainingRunWorkspace

DEFAULT_MAX_CATEGORIES = 32


@dataclass(frozen=True)
class FrameRoles:
	"""System column roles resolved via `resolve_canonical_column` (INV-010)."""

	event_id_col: Optional[str]
	user_col: Optional[str]
	time_col: Optional[str]
	amount_col: Optional[str]
	merchant_col: Optional[str]
	country_col: Optional[str]
	channel_col: Optional[str]


def resolve_roles(columns: Iterable[str]) -> FrameRoles:
	cols = [str(c) for c in columns]
	return FrameRoles(
		event_id_col=resolve_canonical_column(cols, SystemColumn.EVENT_ID),
		user_col=resolve_canonical_column(cols, SystemColumn.USER_ID),
		time_col=resolve_canonical_column(cols, SystemColumn.TIMESTAMP),
		amount_col=resolve_canonical_column(cols, SystemColumn.AMOUNT),
		merchant_col=resolve_canonical_column(cols, "category") or resolve_canonical_column(cols, "merchant"),
		country_col=resolve_canonical_column(cols, "country"),
		channel_col=resolve_canonical_column(cols, "channel"),
	)


def label_column_names() -> Set[str]:
	"""Lowercase label column names (canonical + aliases) that must never reach a model as features."""
	return {SystemColumn.LABEL.value} | {
		a.lower() for a in DEFAULT_SYSTEM_COLUMN_ALIASES.get(SystemColumn.LABEL.value, [])
	}


def drop_label_columns(df: pd.DataFrame, target_col: Optional[str] = None) -> pd.DataFrame:
	labels = label_column_names()
	if target_col:
		labels.add(target_col.lower())
	return df.drop(columns=[c for c in df.columns if str(c).lower() in labels])


def load_train_test(workspace: TrainingRunWorkspace, target_column: str) -> Tuple[pd.DataFrame, pd.DataFrame, str, bool]:
	"""Read train/test FEATURE_ENGINEERED parquet; returns (train, eval, target_col, eval_is_train)."""
	if not workspace.train_data_path.exists():
		raise FileNotFoundError(f"Training data not found at {workspace.train_data_path}")
	train_df = pd.read_parquet(workspace.train_data_path)
	target_col = resolve_canonical_column(train_df, SystemColumn.LABEL, requested_col=target_column)
	if not target_col:
		raise ValueError(f"Target column '{target_column}' not found in training dataset.")
	if workspace.test_data_path.exists():
		test_df = pd.read_parquet(workspace.test_data_path)
		if target_col in test_df.columns:
			return train_df, test_df, target_col, False
	return train_df, train_df, target_col, True


def binary_labels(series: pd.Series) -> np.ndarray:
	"""Strict {0, 1} labels; never coerces null / unknown values to 0 (INV-010, C4)."""
	if series.isna().any():
		raise ValueError(f"Cột nhãn '{series.name}' chứa {int(series.isna().sum())} giá trị rỗng; label phải là 0/1.")
	if series.dtype == bool:
		return series.astype(np.int64).to_numpy()
	numeric = pd.to_numeric(series, errors="coerce")
	invalid = numeric.isna() | ~numeric.isin([0, 1])
	if invalid.any():
		sample = series[invalid].astype(str).unique()[:5].tolist()
		raise ValueError(f"Cột nhãn '{series.name}' chứa giá trị không phải 0/1 (label): {sample}")
	return numeric.astype(np.int64).to_numpy()


def feature_exclusions(non_ml_columns: Optional[Iterable[str]], target_col: Optional[str]) -> Set[str]:
	excluded = {str(c).lower() for c in NON_ML_COLUMNS} | label_column_names()
	excluded.update(str(c).lower() for c in (non_ml_columns or []) if c)
	if target_col:
		excluded.add(target_col.lower())
	return excluded


class TabularEncoder:
	"""Train-only median impute + scaling + bounded one-hot over FEATURE columns (INV-009)."""

	def __init__(self, excluded: Set[str], max_categories: int = DEFAULT_MAX_CATEGORIES, scale_numeric: bool = True) -> None:
		if isinstance(max_categories, bool) or int(max_categories) < 2:
			raise ValueError(f"max_categories must be >= 2, got {max_categories!r}.")
		self.excluded = {c.lower() for c in excluded}
		self.max_categories = int(max_categories)
		self.scale_numeric = scale_numeric
		self.num_cols: List[str] = []
		self.cat_cols: List[str] = []
		self.transformer: Optional[ColumnTransformer] = None
		self.feature_dim: int = 0

	def _prepare(self, df: pd.DataFrame) -> pd.DataFrame:
		missing = [c for c in self.num_cols + self.cat_cols if c not in df.columns]
		if missing:
			raise ValueError(f"Dữ liệu chấm điểm thiếu cột đặc trưng mô hình cần: {missing}")
		out = pd.DataFrame(index=df.index)
		for col in self.num_cols:
			out[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
		for col in self.cat_cols:
			out[col] = df[col]
		return out

	def fit_transform(self, df: pd.DataFrame) -> np.ndarray:
		for col in df.columns:
			if str(col).lower() in self.excluded or pd.api.types.is_datetime64_any_dtype(df[col]):
				continue
			series = df[col]
			if pd.api.types.is_bool_dtype(series) or pd.api.types.is_numeric_dtype(series):
				self.num_cols.append(str(col))
			elif (
				pd.api.types.is_object_dtype(series)
				or pd.api.types.is_string_dtype(series)
				or isinstance(series.dtype, pd.CategoricalDtype)
			):
				self.cat_cols.append(str(col))
		if not self.num_cols and not self.cat_cols:
			raise ValueError("Không còn cột đặc trưng ML nào sau khi loại các cột non-ML.")

		transformers = []
		if self.num_cols:
			num_steps = [("imputer", SimpleImputer(strategy="median", keep_empty_features=True))]
			if self.scale_numeric:
				num_steps.append(("scaler", StandardScaler()))
			transformers.append(("num", SklearnPipeline(num_steps), self.num_cols))
		if self.cat_cols:
			transformers.append(("cat", SklearnPipeline([
				("normalize", FunctionTransformer(_normalize_categorical_values, feature_names_out="one-to-one")),
				("imputer", SimpleImputer(strategy="most_frequent")),
				("ohe", OneHotEncoder(handle_unknown="ignore", sparse_output=False, max_categories=self.max_categories, dtype=np.float32)),
			]), self.cat_cols))
		self.transformer = ColumnTransformer(transformers=transformers, remainder="drop")
		matrix = self._finite(self.transformer.fit_transform(self._prepare(df)))
		self.feature_dim = int(matrix.shape[1])
		return matrix

	def transform(self, df: pd.DataFrame) -> np.ndarray:
		if self.transformer is None:
			raise RuntimeError("TabularEncoder must be fitted before transform().")
		if len(df) == 0:
			return np.empty((0, self.feature_dim), dtype=np.float32)
		return self._finite(self.transformer.transform(self._prepare(df)))

	@staticmethod
	def _finite(matrix: Any) -> np.ndarray:
		arr = np.asarray(matrix, dtype=np.float32)
		return np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)

	def numeric_statistics(self) -> Tuple[List[str], List[float]]:
		"""Numeric columns and their train-fitted scaler means (diagnostics / tests)."""
		if self.transformer is None or not self.num_cols or not self.scale_numeric:
			return list(self.num_cols), []
		scaler = self.transformer.named_transformers_["num"].named_steps["scaler"]
		return list(self.num_cols), [float(m) for m in scaler.mean_]
