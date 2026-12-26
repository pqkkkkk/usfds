"""Frame-level data helpers for deep built-in models (ISS-068).

INV-016 exception (user-approved 26-11-30, tracked in ISS-055): this is the ONLY deep built-in module
that imports pandas. Loading, column roles, label checks and tabular encoding live here; networks,
frame models and trainers receive NumPy arrays from these helpers.
"""
from dataclasses import dataclass
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.pipeline import Pipeline as SklearnPipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

from usfds_core.domain.schemas.preprocessing_config import NON_ML_COLUMNS, SystemColumn
from usfds_core.domain.schemas.system_metadata import (
	DEFAULT_SYSTEM_COLUMN_ALIASES,
	DEFAULT_SYSTEM_COLUMN_SPECS,
	resolve_canonical_column,
)
from usfds_core.domain.schemas.training_config import TrainingPreprocessingConfig
from usfds_core.services.training.preprocessing_builder import (
	TabularModelPreprocessor,
	coerce_preprocessing_config,
	fit_tabular_preprocessing,
)
from usfds_core.services.training.workspace import TrainingRunWorkspace

DEFAULT_MAX_CATEGORIES = 32
BEHAVIOR_FEATURES: Tuple[str, ...] = (
	"avg_amount",
	"total_amount",
	"bias_amount",
	"count",
	"uniq_merch",
	"uniq_country",
	"uniq_channel",
	"std_amount",
)
DEFAULT_BEHAVIOR_WINDOWS: Tuple[str, ...] = ("1d", "2d", "3d", "7d", "14d", "30d", "60d", "90d")
_UNKNOWN_USER = "__unknown_user__"
_DOMAIN_ALIASES: Dict[str, List[str]] = {
	str(spec["column_key"]): list(spec.get("aliases") or []) for spec in DEFAULT_SYSTEM_COLUMN_SPECS
}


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


def _domain_col(cols: List[str], key: str) -> Optional[str]:
	return resolve_canonical_column(cols, key, extra_aliases=_DOMAIN_ALIASES.get(key, []))


def resolve_roles(columns: Iterable[str]) -> FrameRoles:
	cols = [str(c) for c in columns]
	return FrameRoles(
		event_id_col=resolve_canonical_column(cols, SystemColumn.EVENT_ID),
		user_col=resolve_canonical_column(cols, SystemColumn.USER_ID),
		time_col=resolve_canonical_column(cols, SystemColumn.TIMESTAMP),
		amount_col=resolve_canonical_column(cols, SystemColumn.AMOUNT),
		merchant_col=_domain_col(cols, "category") or _domain_col(cols, "merchant"),
		country_col=_domain_col(cols, "country"),
		channel_col=_domain_col(cols, "channel"),
	)


def require_user_and_time(roles: FrameRoles, model_label: str) -> None:
	if not roles.user_col or not roles.time_col:
		raise ValueError(
			f"Mô hình {model_label} cần cả cột user_id và timestamp trong dataset FEATURE_ENGINEERED "
			f"(tìm thấy user_id={roles.user_col!r}, timestamp={roles.time_col!r})."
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
	"""Train-only configurable tabular encoder over FEATURE columns (INV-009, ISS-077)."""

	def __init__(
		self,
		excluded: Set[str],
		max_categories: int = DEFAULT_MAX_CATEGORIES,
		scale_numeric: bool = True,
		preprocessing_config: Optional[Any] = None,
		selected_features: Optional[List[str]] = None,
	) -> None:
		if isinstance(max_categories, bool) or int(max_categories) < 2:
			raise ValueError(f"max_categories must be >= 2, got {max_categories!r}.")
		self.excluded = {c.lower() for c in excluded}
		self.max_categories = int(max_categories)
		self.scale_numeric = scale_numeric
		self.preprocessing_config = preprocessing_config
		self.selected_features = list(selected_features) if selected_features is not None else None
		self.num_cols: List[str] = []
		self.cat_cols: List[str] = []
		self.transformer: Optional[Any] = None
		self.preprocessor: Optional[TabularModelPreprocessor] = None
		self.summary_: Dict[str, Any] = {}
		self.feature_dim: int = 0

	def _prepare(self, df: pd.DataFrame) -> pd.DataFrame:
		missing = [c for c in self.num_cols + self.cat_cols if c not in df.columns]
		if missing:
			raise ValueError(f"Dữ liệu chấm điểm thiếu cột đặc trưng mô hình cần: {missing}")
		cols_dict: Dict[str, Any] = {
			col: pd.to_numeric(df[col], errors="coerce").astype("float64")
			for col in self.num_cols
		}
		for col in self.cat_cols:
			cols_dict[col] = df[col]
		return pd.DataFrame(cols_dict, index=df.index)

	def _fit_core(
		self,
		df: pd.DataFrame,
		y_train: Optional[np.ndarray] = None,
		apply_resampling: bool = False,
	) -> Tuple[np.ndarray, Optional[np.ndarray]]:
		allowed_cols: List[str] = []
		for col in df.columns:
			if str(col).lower() in self.excluded or pd.api.types.is_datetime64_any_dtype(df[col]):
				continue
			allowed_cols.append(str(col))

		if self.selected_features is not None:
			allowed_set = set(allowed_cols)
			bad = [c for c in self.selected_features if c not in allowed_set]
			if bad:
				raise ValueError(f"Danh sách selected_features chứa cột không hợp lệ hoặc không tồn tại: {bad}")
			target_cols = list(self.selected_features)
		else:
			target_cols = allowed_cols

		self.num_cols = []
		self.cat_cols = []
		for col in target_cols:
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

		default_raw = {"scaler": "standard" if self.scale_numeric else "none", "max_categories": self.max_categories}
		cfg = coerce_preprocessing_config(self.preprocessing_config, default_raw=default_raw)
		if self.preprocessing_config is None:
			cfg = cfg.model_copy(update={"max_categories": self.max_categories})

		y_for_fit = y_train if y_train is not None else np.zeros(len(df), dtype=int)
		prep, X_out, y_out, summary = fit_tabular_preprocessing(
			self._prepare(df),
			y_for_fit,
			num_cols=self.num_cols,
			cat_cols=self.cat_cols,
			config=cfg,
			apply_resampling=apply_resampling,
		)
		self.preprocessor = prep
		self.transformer = prep.column_transformer_
		self.summary_ = summary
		self.feature_dim = int(X_out.shape[1])
		return X_out, (y_out if apply_resampling else y_train)

	def fit_transform(self, df: pd.DataFrame, y_train: Optional[np.ndarray] = None) -> np.ndarray:
		X_out, _ = self._fit_core(df, y_train=y_train, apply_resampling=False)
		return X_out

	def fit_resample_transform(self, df: pd.DataFrame, y_train: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
		X_out, y_out = self._fit_core(df, y_train=y_train, apply_resampling=True)
		assert y_out is not None
		return X_out, y_out

	def transform(self, df: pd.DataFrame) -> np.ndarray:
		prep = getattr(self, "preprocessor", None)
		if prep is not None:
			if len(df) == 0:
				return np.empty((0, self.feature_dim), dtype=np.float32)
			return self._finite(prep.transform(self._prepare(df)))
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
		num_pipe = self.transformer.named_transformers_.get("num")
		if num_pipe is not None and "scaler" in getattr(num_pipe, "named_steps", {}):
			scaler = num_pipe.named_steps["scaler"]
			if hasattr(scaler, "mean_"):
				return list(self.num_cols), [float(m) for m in scaler.mean_]
		return list(self.num_cols), []


def split_train_val_frames(
	train_x: pd.DataFrame,
	y_train: np.ndarray,
	roles: FrameRoles,
	val_ratio: float,
) -> Tuple[pd.DataFrame, np.ndarray, Optional[pd.DataFrame], Optional[np.ndarray]]:
	"""Chronological tail split on train_x for early stopping (`INV-009` anti-leakage)."""
	if val_ratio <= 0.0 or len(train_x) < 10:
		return train_x, y_train, None, None
	if roles.time_col and roles.time_col in train_x.columns:
		ts = to_epoch_seconds(train_x[roles.time_col])
		order = np.argsort(ts, kind="mergesort")
		df_sorted = train_x.iloc[order].reset_index(drop=True)
		y_sorted = y_train[order]
	else:
		df_sorted = train_x.reset_index(drop=True)
		y_sorted = y_train
	n_val = max(2, int(round(len(df_sorted) * float(val_ratio))))
	split_idx = len(df_sorted) - n_val
	if split_idx < 5:
		return train_x, y_train, None, None
	y_core = y_sorted[:split_idx]
	if len(np.unique(y_core)) < 2:
		raise ValueError(
			"Tập train lõi sau khi tách validation split không còn đủ cả 2 nhãn (0 và 1); hãy giảm val_ratio."
		)
	return (
		df_sorted.iloc[:split_idx].reset_index(drop=True),
		y_core,
		df_sorted.iloc[split_idx:].reset_index(drop=True),
		y_sorted[split_idx:],
	)


def to_epoch_seconds(series: pd.Series) -> np.ndarray:
	"""Numeric, datetime or string timestamps -> float64 epoch seconds; fails fast on null / unparseable."""
	if series.isna().any():
		raise ValueError(f"Cột thời gian '{series.name}' chứa {int(series.isna().sum())} giá trị rỗng.")
	if pd.api.types.is_bool_dtype(series):
		raise ValueError(f"Cột thời gian '{series.name}' không thể là kiểu boolean.")
	if pd.api.types.is_datetime64_any_dtype(series):
		arr = _datetime_seconds(pd.to_datetime(series, utc=True))
	elif pd.api.types.is_numeric_dtype(series):
		arr = series.to_numpy(dtype=np.float64)
	else:
		numeric = pd.to_numeric(series, errors="coerce")
		if not numeric.isna().any():
			arr = numeric.to_numpy(dtype=np.float64)
		else:
			parsed = pd.to_datetime(series, utc=True, errors="coerce", format="mixed")
			if parsed.isna().any():
				sample = series[parsed.isna()].astype(str).head(3).tolist()
				raise ValueError(f"Cột thời gian '{series.name}' có giá trị không đọc được: {sample}")
			arr = _datetime_seconds(parsed)
	if not np.all(np.isfinite(arr)):
		raise ValueError(f"Cột thời gian '{series.name}' chứa NaN hoặc Inf.")
	return arr


def _datetime_seconds(parsed: pd.Series) -> np.ndarray:
	return (parsed - pd.Timestamp(0, tz="UTC")).dt.total_seconds().to_numpy(dtype=np.float64)


def parse_windows(raw: Any) -> List[str]:
	items = raw.split(",") if isinstance(raw, str) else list(raw or DEFAULT_BEHAVIOR_WINDOWS)
	windows = [str(w).strip().lower() for w in items if str(w).strip()]
	for w in windows:
		_window_seconds(w)
	if not windows:
		raise ValueError("windows must contain at least one window such as '1d'.")
	return windows


def _window_seconds(window: str) -> float:
	match = re.fullmatch(r"(\d+)([dh])", window)
	if not match or int(match.group(1)) < 1:
		raise ValueError(f"Unsupported behavior window '{window}'; expected '<N>d' or '<N>h'.")
	return int(match.group(1)) * (86_400.0 if match.group(2) == "d" else 3_600.0)


def _user_keys(series: pd.Series) -> pd.Series:
	"""String user keys; integral floats (e.g. ids read back with nulls) map to '123', not '123.0'."""
	if pd.api.types.is_float_dtype(series):
		non_null = series.dropna()
		if np.all(np.isfinite(non_null)) and np.all(np.mod(non_null, 1) == 0):
			series = series.astype("Int64")
	return series.astype("string").fillna(_UNKNOWN_USER)


def _ordered_meta(df: pd.DataFrame, roles: FrameRoles, history: Optional[pd.DataFrame]) -> Tuple[pd.DataFrame, int]:
	"""Concat (history, df) sorted by (user, time, split, original row); returns meta + df split tag."""
	frames = [history, df] if history is not None else [df]
	parts = []
	for tag, frame in enumerate(frames):
		role_cols = (roles.user_col, roles.time_col, roles.amount_col, roles.merchant_col, roles.country_col, roles.channel_col)
		missing = [c for c in role_cols if c and c not in frame.columns]
		if missing:
			raise ValueError(f"Dữ liệu thiếu cột ngữ cảnh mô hình cần: {missing}")
		amount = (
			pd.to_numeric(frame[roles.amount_col], errors="coerce").fillna(0.0).to_numpy(dtype=np.float64)
			if roles.amount_col and roles.amount_col in frame.columns
			else np.zeros(len(frame))
		)
		part = pd.DataFrame({
			"user": _user_keys(frame[roles.user_col]).to_numpy(dtype=object),
			"ts": to_epoch_seconds(frame[roles.time_col]),
			"amt": amount,
			"split": tag,
			"orig": np.arange(len(frame)),
		})
		for key, col in (("merch", roles.merchant_col), ("country", roles.country_col), ("channel", roles.channel_col)):
			part[key] = frame[col].to_numpy(dtype=object) if col and col in frame.columns else None
		parts.append(part)
	meta = pd.concat(parts, ignore_index=True).sort_values(["user", "ts", "split", "orig"], kind="mergesort")
	return meta.reset_index(drop=True), len(frames) - 1


def _sliding_nunique(codes: np.ndarray, starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
	"""Distinct count of codes[starts[i]:ends[i]] for nondecreasing starts/ends (two pointers)."""
	out = np.zeros(len(codes), dtype=np.float64)
	counts: Dict[int, int] = {}
	distinct = lo = hi = 0
	for i in range(len(codes)):
		while hi < ends[i]:
			c = codes[hi]
			counts[c] = counts.get(c, 0) + 1
			if counts[c] == 1:
				distinct += 1
			hi += 1
		while lo < starts[i]:
			c = codes[lo]
			counts[c] -= 1
			if counts[c] == 0:
				distinct -= 1
			lo += 1
		out[i] = distinct
	return out


def behavior_matrix(
	df: pd.DataFrame,
	roles: FrameRoles,
	windows: Sequence[str],
	history: Optional[pd.DataFrame] = None,
) -> np.ndarray:
	"""Causal per-user rolling behavior features (ported from usfds-experiments CNN).

	For each row at time t and window w, aggregates the same user's earlier rows with time in
	[t - w, t) (the current row and same-timestamp rows are excluded). Returns float32 (n, H*W) in
	`df` row order with layout feature-major (BEHAVIOR_FEATURES x windows). `history` rows provide
	context only and are not returned.
	"""
	require_user_and_time(roles, "hành vi (CNN)")
	n_out = len(df)
	n_win = len(windows)
	if n_out == 0:
		return np.empty((0, len(BEHAVIOR_FEATURES) * n_win), dtype=np.float32)
	meta, out_tag = _ordered_meta(df, roles, history)
	ts = meta["ts"].to_numpy(dtype=np.float64)
	amt = meta["amt"].to_numpy(dtype=np.float64)
	user_codes = pd.factorize(meta["user"])[0]
	bounds = np.r_[0, np.flatnonzero(np.diff(user_codes)) + 1, len(meta)]
	# Per-user prefix sums over user-centred amounts (variance is shift-invariant) keep std precise for
	# small-variance users late in the sort order; `seg_base` re-adds the mean for avg / total / bias.
	seg_mean = np.zeros(len(meta), dtype=np.float64)
	cs = np.zeros(len(meta) + 1, dtype=np.float64)
	cs2 = np.zeros(len(meta) + 1, dtype=np.float64)
	for a, b in zip(bounds[:-1], bounds[1:]):
		seg_mean[a:b] = amt[a:b].mean()
		centred = amt[a:b] - seg_mean[a]
		cs[a + 1:b + 1] = np.cumsum(centred)
		cs2[a + 1:b + 1] = np.cumsum(centred * centred)
		cs[a] = cs2[a] = 0.0
	cat_codes = {
		key: pd.factorize(meta[key], use_na_sentinel=False)[0] if meta[key].notna().any() else None
		for key in ("merch", "country", "channel")
	}

	grid = np.zeros((len(meta), len(BEHAVIOR_FEATURES), n_win), dtype=np.float64)
	idx = {name: i for i, name in enumerate(BEHAVIOR_FEATURES)}
	for w_i, window in enumerate(windows):
		w_sec = _window_seconds(window)
		starts = np.empty(len(meta), dtype=np.int64)
		ends = np.empty(len(meta), dtype=np.int64)
		for a, b in zip(bounds[:-1], bounds[1:]):
			t = ts[a:b]
			starts[a:b] = a + np.searchsorted(t, t - w_sec, side="left")
			ends[a:b] = a + np.searchsorted(t, t, side="left")
		count = (ends - starts).astype(np.float64)
		total_c = cs[ends] - cs[starts]
		sq_c = cs2[ends] - cs2[starts]
		mean_c = np.divide(total_c, count, out=np.zeros_like(total_c), where=count > 0)
		var = np.divide(sq_c - total_c * mean_c, count - 1, out=np.zeros_like(total_c), where=count > 1)
		mean = np.where(count > 0, mean_c + seg_mean, 0.0)
		total = total_c + count * seg_mean
		grid[:, idx["avg_amount"], w_i] = mean
		grid[:, idx["total_amount"], w_i] = total
		grid[:, idx["bias_amount"], w_i] = amt - mean
		grid[:, idx["count"], w_i] = count
		grid[:, idx["std_amount"], w_i] = np.sqrt(np.maximum(var, 0.0))
		for key, feat in (("merch", "uniq_merch"), ("country", "uniq_country"), ("channel", "uniq_channel")):
			if cat_codes[key] is not None:
				grid[:, idx[feat], w_i] = _sliding_nunique(cat_codes[key], starts, ends)

	sel = meta.index[meta["split"].to_numpy() == out_tag]
	result = np.empty((n_out, len(BEHAVIOR_FEATURES) * n_win), dtype=np.float32)
	result[meta.loc[sel, "orig"].to_numpy()] = grid[sel].reshape(len(sel), -1)
	return np.nan_to_num(result, nan=0.0, posinf=0.0, neginf=0.0)


def user_sequences(df: pd.DataFrame, roles: FrameRoles) -> List[np.ndarray]:
	"""Row positions of `df` grouped by user in chronological order (ported from experiments LSTM)."""
	require_user_and_time(roles, "chuỗi giao dịch (LSTM)")
	if len(df) == 0:
		return []
	meta, _ = _ordered_meta(df, roles, None)
	user_codes = pd.factorize(meta["user"])[0]
	bounds = np.r_[0, np.flatnonzero(np.diff(user_codes)) + 1, len(meta)]
	orig = meta["orig"].to_numpy(dtype=np.int64)
	return [orig[a:b] for a, b in zip(bounds[:-1], bounds[1:])]


def temporal_edges(df: pd.DataFrame, roles: FrameRoles, max_prev_k: int = 2, history: Optional[pd.DataFrame] = None) -> np.ndarray:
	"""Causal intra-user edges (ported from experiments `gnn_temporal`): each transaction receives an edge
	from each of its user's `max_prev_k` previous transactions.

	Node ids: `history` rows first (0..h-1), then `df` rows (h..h+n-1). Edges never point from a later
	transaction to an earlier one, nor from the scored frame back into `history`.
	"""
	require_user_and_time(roles, "GNN temporal")
	if max_prev_k < 1:
		raise ValueError(f"max_prev_k must be >= 1, got {max_prev_k}.")
	meta, _ = _ordered_meta(df, roles, history)
	n_hist = len(history) if history is not None else 0
	split = meta["split"].to_numpy()
	node = np.where(split == 0, meta["orig"].to_numpy(), meta["orig"].to_numpy() + n_hist) if n_hist else meta["orig"].to_numpy()
	user_codes = pd.factorize(meta["user"])[0]
	src_parts, dst_parts = [], []
	for k in range(1, int(max_prev_k) + 1):
		if k >= len(meta):
			break
		same_user = user_codes[k:] == user_codes[:-k]
		forward = split[:-k] <= split[k:]
		keep = same_user & forward
		src_parts.append(node[:-k][keep])
		dst_parts.append(node[k:][keep])
	if not src_parts:
		return np.zeros((2, 0), dtype=np.int64)
	return np.vstack([np.concatenate(src_parts), np.concatenate(dst_parts)]).astype(np.int64)


def bipartite_graph(
	df: pd.DataFrame,
	roles: FrameRoles,
	history: Optional[pd.DataFrame] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
	"""User <-> transaction graph (ported from experiments `gnn_bipartite`).

	Transactions are `history` rows then `df` rows. User profile statistics (log1p count, and mean / std /
	max amount when an amount column exists) come from `history` when given (e.g. the train split while
	scoring test), otherwise from `df` itself. Returns (user index per transaction, raw user stats,
	mask of users that have statistics); users without statistics get a zero (cold-start) vector.
	"""
	require_user_and_time(roles, "GNN bipartite")
	frames = [history, df] if history is not None else [df]
	missing = [c for f in frames for c in (roles.user_col, roles.amount_col) if c and c not in f.columns]
	if missing:
		raise ValueError(f"Dữ liệu thiếu cột ngữ cảnh mô hình cần: {sorted(set(missing))}")
	user_series = [_user_keys(f[roles.user_col]) for f in frames]
	all_users = pd.concat(user_series, ignore_index=True)
	codes, uniques = pd.factorize(all_users)
	source = frames[0]
	source_users = user_series[0]
	stats = pd.DataFrame({"user": source_users.to_numpy(dtype=object)})
	has_amount = bool(roles.amount_col and roles.amount_col in source.columns)
	if has_amount:
		stats["amt"] = pd.to_numeric(source[roles.amount_col], errors="coerce").fillna(0.0).to_numpy(dtype=np.float64)
		grouped = stats.groupby("user", sort=False)["amt"].agg(["count", "mean", "std", "max"]).fillna(0.0)
		grouped["count"] = np.log1p(grouped["count"].astype(np.float64))
	else:
		grouped = stats.groupby("user", sort=False).size().to_frame("count")
		grouped["count"] = np.log1p(grouped["count"].astype(np.float64))
	user_stats = np.zeros((len(uniques), grouped.shape[1]), dtype=np.float64)
	positions = pd.Index(uniques).get_indexer(grouped.index)
	user_stats[positions] = np.nan_to_num(grouped.to_numpy(dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
	seen = np.zeros(len(uniques), dtype=bool)
	seen[positions] = True
	return codes.astype(np.int64), user_stats, seen
