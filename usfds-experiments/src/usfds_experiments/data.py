"""Dataset loading, canonical column resolution (INV-010/C1), and binary label validation (C4)."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, Iterable, Optional

import numpy as np
import polars as pl

from usfds_core.domain.schemas.label_normalization import apply_label_mapping
from usfds_core.domain.schemas.preprocessing_config import SystemColumn
from usfds_core.domain.schemas.system_metadata import (
	build_default_system_columns,
	build_non_ml_columns,
	resolve_canonical_column,
)
from usfds_experiments.models.base import DatasetSchema


def read_tabular_file(path: Path) -> pl.DataFrame:
	"""Read a .parquet or .csv dataset into a Polars DataFrame."""
	if not path.exists():
		raise FileNotFoundError(f"Dataset file not found: {path}")

	suffix = path.suffix.lower()
	if suffix in {".parquet", ".pq"}:
		return pl.read_parquet(path)
	if suffix == ".csv":
		return pl.read_csv(path, infer_schema_length=100_000)

	try:
		return pl.read_parquet(path)
	except Exception:
		return pl.read_csv(path, infer_schema_length=100_000)


def extract_binary_labels(
	series: pl.Series,
	label_value_mapping: Optional[Dict[str, int]] = None,
) -> np.ndarray:
	"""Validate and normalize a raw target Series to strict binary {0, 1} int64 (INV-010 / C4).

	Never silently coerces null, NaN, or unknown values to 0.
	"""
	if len(series) == 0:
		return np.empty(0, dtype=np.int64)

	if series.null_count() > 0:
		raise ValueError(
			f"Target column '{series.name}' contains {series.null_count()} null value(s); "
			"binary labels cannot be null (INV-010)."
		)

	dtype = series.dtype
	if label_value_mapping is None:
		if dtype == pl.Boolean:
			return series.cast(pl.Int64).to_numpy().astype(np.int64)
		if dtype.is_integer():
			uniques = set(series.unique().to_list())
			invalid = uniques - {0, 1}
			if invalid:
				raise ValueError(
					f"Target column '{series.name}' contains non-binary label value(s): {sorted(invalid)}"
				)
			return series.cast(pl.Int64).to_numpy().astype(np.int64)
		if dtype.is_float():
			if bool(series.is_nan().any()) or bool(series.is_infinite().any()):
				raise ValueError(
					f"Target column '{series.name}' contains NaN or Inf label values (INV-010)."
				)
			uniques = set(series.unique().to_list())
			invalid = uniques - {0.0, 1.0}
			if invalid:
				raise ValueError(
					f"Target column '{series.name}' contains non-binary float label value(s): {sorted(invalid)}"
				)
			return series.cast(pl.Int64).to_numpy().astype(np.int64)

	# General path: validate every unique value through usfds-core's C4 normalizer
	raw_values = series.to_list()
	unique_map: Dict[object, int] = {}
	for val in set(raw_values):
		mapped = apply_label_mapping(val, label_value_mapping=label_value_mapping)
		if mapped not in (0, 1):
			raise ValueError(
				f"Target column '{series.name}' contains unmappable label value {val!r} (INV-010 / C4)."
			)
		unique_map[val] = int(mapped)

	return np.array([unique_map[v] for v in raw_values], dtype=np.int64)


def resolve_dataset_schema(
	columns: Iterable[str],
	overrides: Optional[Dict[str, Optional[str]]] = None,
) -> DatasetSchema:
	"""Resolve canonical USFDS column roles for a dataset (e-commerce-fraud, ieee-cis, creditcard-ulb)."""
	col_list = [str(c) for c in columns]
	ov = overrides or {}

	target_col = resolve_canonical_column(
		col_list,
		SystemColumn.LABEL,
		requested_col=ov.get("target_col"),
	)
	if not target_col:
		raise ValueError(
			f"Could not resolve target/label column from dataset columns: {col_list[:20]}"
		)

	time_col = resolve_canonical_column(
		col_list,
		SystemColumn.TIMESTAMP,
		requested_col=ov.get("time_col"),
	)
	user_col = resolve_canonical_column(
		col_list,
		SystemColumn.USER_ID,
		requested_col=ov.get("user_col"),
	)
	amount_col = resolve_canonical_column(
		col_list,
		SystemColumn.AMOUNT,
		requested_col=ov.get("amount_col"),
	)
	event_id_col = resolve_canonical_column(
		col_list,
		SystemColumn.EVENT_ID,
		requested_col=ov.get("event_id_col"),
	)

	extra_non_ml = [c for c in (target_col, time_col, user_col, event_id_col) if c]
	non_ml_cols = frozenset(
		build_non_ml_columns(
			metadata_list=build_default_system_columns(),
			extra_non_ml_columns=extra_non_ml,
		)
	)

	present_roles = {"label"}
	if time_col:
		present_roles.add("timestamp")
	if user_col:
		present_roles.add("user_id")
	if amount_col:
		present_roles.add("amount")
	if event_id_col:
		present_roles.add("event_id")

	return DatasetSchema(
		target_col=target_col,
		time_col=time_col,
		user_col=user_col,
		amount_col=amount_col,
		event_id_col=event_id_col,
		non_ml_cols=non_ml_cols,
		present_roles=frozenset(present_roles),
	)
