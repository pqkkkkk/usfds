"""Cached 3-way chronological split builder delegating to usfds-core TemporalDataSplitter (INV-009)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Dict, Optional, Tuple

import polars as pl

from usfds_core.domain.schemas.preprocessing_config import SplitConfig
from usfds_core.services.preprocessing.splitters.temporal_splitter import TemporalDataSplitter
from usfds_experiments.data import extract_binary_labels, read_tabular_file, resolve_dataset_schema
from usfds_experiments.models.base import DatasetSchema


def _build_cache_key(
	dataset_name: str,
	input_path: Path,
	test_size: float,
	val_size: float,
	overrides: Optional[Dict[str, Optional[str]]],
) -> str:
	stat = input_path.stat()
	payload = json.dumps(
		{
			"dataset": dataset_name,
			"name": input_path.name,
			"size": stat.st_size,
			"mtime_ns": stat.st_mtime_ns,
			"test_size": round(float(test_size), 6),
			"val_size": round(float(val_size), 6),
			"overrides": overrides or {},
		},
		sort_keys=True,
	)
	digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
	safe_name = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in dataset_name)
	return f"{safe_name}_{digest}"


def _atomic_write_parquet(df, target: Path) -> None:
	tmp_path = target.with_suffix(target.suffix + ".tmp")
	df.to_parquet(tmp_path, index=False)
	os.replace(tmp_path, target)


def prepare_temporal_splits(
	dataset_name: str,
	input_path: Path,
	cache_dir: Path,
	test_size: float = 0.15,
	val_size: float = 0.15,
	column_overrides: Optional[Dict[str, Optional[str]]] = None,
	force: bool = False,
) -> Tuple[Path, Path, Path, DatasetSchema]:
	"""Split a dataset chronologically into cached train/val/test parquet files via usfds-core."""
	if not input_path.exists():
		raise FileNotFoundError(f"Dataset file not found: {input_path}")

	key = _build_cache_key(dataset_name, input_path, test_size, val_size, column_overrides)
	split_dir = cache_dir / key
	train_path = split_dir / "train.parquet"
	val_path = split_dir / "val.parquet"
	test_path = split_dir / "test.parquet"
	schema_path = split_dir / "schema.json"

	if (
		not force
		and train_path.exists()
		and val_path.exists()
		and test_path.exists()
		and schema_path.exists()
	):
		schema = DatasetSchema.from_dict(json.loads(schema_path.read_text(encoding="utf-8")))
		return train_path, val_path, test_path, schema

	pl_df = read_tabular_file(input_path)
	schema = resolve_dataset_schema(pl_df.columns, overrides=column_overrides)
	# Validate binary labels fail-fast before persisting cached splits (INV-010 / C4)
	normalized_labels = extract_binary_labels(pl_df[schema.target_col])
	pl_df = pl_df.with_columns(pl.Series(schema.target_col, normalized_labels, dtype=pl.Int64))

	split_cfg = SplitConfig(
		time_column=schema.time_col,
		target_column=schema.target_col,
		test_size=test_size,
		val_size=val_size,
	)
	splitter = TemporalDataSplitter(split_cfg)
	train_df, val_df, test_df = splitter.split_train_val_test(pl_df.to_pandas())

	split_dir.mkdir(parents=True, exist_ok=True)
	_atomic_write_parquet(train_df, train_path)
	_atomic_write_parquet(val_df, val_path)
	_atomic_write_parquet(test_df, test_path)

	tmp_schema = schema_path.with_suffix(".json.tmp")
	tmp_schema.write_text(json.dumps(schema.to_dict(), indent=2), encoding="utf-8")
	os.replace(tmp_schema, schema_path)

	return train_path, val_path, test_path, schema
