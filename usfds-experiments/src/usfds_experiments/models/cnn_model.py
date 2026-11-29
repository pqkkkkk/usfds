"""2D Feature Matrix CNN (FraudCNN2D) adapter ported from ccfd-models/cnn.py.

Fixes over legacy ccfd-models/cnn.py:
- Supports 3-way train/val/test splits with StandardScaler fitted strictly on train (INV-009).
- Aligns Polars rolling(..., group_by=...) via per-user sequence join (safe on Polars 1.x & 2.x).
- Resolves domain aliases (category, merchant, country, channel) from DEFAULT_SYSTEM_COLUMN_SPECS.
- Converts numeric epoch timestamps (ieee-cis) and ISO strings (e-commerce-fraud) to Datetime.
- Declares required_roles={"user_id", "timestamp"} so datasets without user_id (creditcard-ulb)
  are cleanly skipped by the runner with skipped_reason.
"""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple

import joblib
import numpy as np
import polars as pl
from sklearn.preprocessing import StandardScaler
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset

from usfds_core.domain.schemas.system_metadata import (
	DEFAULT_SYSTEM_COLUMN_SPECS,
	resolve_canonical_column,
)
from usfds_experiments.data import extract_binary_labels
from usfds_experiments.models.base import DatasetSchema, ExperimentPrediction, register_model
from usfds_experiments.models.preprocessing import (
	TabularExperimentPreprocessor,
	safe_val_pr_auc,
	to_polars_datetime_col,
)

FEATURE_TYPES = [
	"avg_amount",
	"total_amount",
	"bias_amount",
	"count",
	"uniq_merch",
	"uniq_country",
	"uniq_channel",
	"std_amount",
]

DEFAULT_WINDOWS = ("1d", "2d", "3d", "7d", "14d", "30d", "60d", "90d")

_DOMAIN_ALIASES: Dict[str, List[str]] = {
	str(spec["column_key"]): list(spec.get("aliases", []))
	for spec in DEFAULT_SYSTEM_COLUMN_SPECS
}


def _resolve_domain_col(cols: List[str], key: str) -> Optional[str]:
	return resolve_canonical_column(
		cols,
		key,
		extra_aliases=_DOMAIN_ALIASES.get(key, []),
	)


def construct_2d_feature_matrices_three_way(
	train_df: pl.DataFrame,
	val_df: pl.DataFrame,
	test_df: pl.DataFrame,
	schema: DatasetSchema,
	windows: Optional[List[str]] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, StandardScaler]:
	"""Build causal (N, 1, H, W) 2D rolling behavioral matrices for train, val, and test."""
	if not schema.user_col or not schema.time_col:
		raise ValueError("FraudCNN2D requires both user_id and timestamp columns.")

	win_list = list(windows) if windows is not None else list(DEFAULT_WINDOWS)
	user_col = schema.user_col
	time_col = schema.time_col
	amount_col = schema.amount_col
	cols = train_df.columns
	merch_col = _resolve_domain_col(cols, "category") or _resolve_domain_col(cols, "merchant")
	country_col = _resolve_domain_col(cols, "country")
	channel_col = _resolve_domain_col(cols, "channel")

	def _tag(df: pl.DataFrame, split_id: int) -> pl.DataFrame:
		out = to_polars_datetime_col(df, time_col, alias="__exp_dt")
		amt_expr = (
			pl.col(amount_col).cast(pl.Float64, strict=False).fill_null(0.0).alias("__exp_amt")
			if amount_col and amount_col in df.columns
			else pl.lit(0.0).alias("__exp_amt")
		)
		return out.with_columns([
			pl.col(user_col).cast(pl.String).fill_null("__unknown_user__").alias("__exp_user"),
			amt_expr,
			pl.lit(split_id).alias("__split_id"),
			pl.int_range(0, len(df)).alias("__orig_idx"),
		])

	combined = pl.concat([_tag(train_df, 0), _tag(val_df, 1), _tag(test_df, 2)], how="diagonal_relaxed")
	combined = combined.sort(["__exp_user", "__exp_dt", "__split_id", "__orig_idx"])
	# Per-user ordinal key guarantees exact 1-to-1 join with Polars 2.x rolling(group_by=...)
	combined = combined.with_columns(
		pl.int_range(pl.len()).over("__exp_user").alias("__user_seq")
	)

	for w in win_list:
		agg_exprs = [
			pl.col("__exp_amt").mean().alias(f"avg_amount_{w}"),
			pl.col("__exp_amt").sum().alias(f"total_amount_{w}"),
			pl.len().alias(f"count_{w}"),
			(
				pl.col(merch_col).n_unique().cast(pl.Float64).alias(f"uniq_merch_{w}")
				if merch_col and merch_col in combined.columns
				else pl.lit(0.0).alias(f"uniq_merch_{w}")
			),
			(
				pl.col(country_col).n_unique().cast(pl.Float64).alias(f"uniq_country_{w}")
				if country_col and country_col in combined.columns
				else pl.lit(0.0).alias(f"uniq_country_{w}")
			),
			(
				pl.col(channel_col).n_unique().cast(pl.Float64).alias(f"uniq_channel_{w}")
				if channel_col and channel_col in combined.columns
				else pl.lit(0.0).alias(f"uniq_channel_{w}")
			),
			pl.col("__exp_amt").std().alias(f"std_amount_{w}"),
		]
		rolled = (
			combined.rolling(
				index_column="__exp_dt",
				period=w,
				group_by="__exp_user",
				closed="left",
			)
			.agg(agg_exprs)
			.with_columns(pl.int_range(pl.len()).over("__exp_user").alias("__user_seq"))
			.drop("__exp_dt")
		)
		combined = combined.join(rolled, on=["__exp_user", "__user_seq"], how="left", maintain_order="left")

		fill_exprs = [
			pl.col(f"{ft}_{w}").cast(pl.Float64, strict=False).fill_null(0.0).alias(f"{ft}_{w}")
			for ft in ("avg_amount", "total_amount", "count", "uniq_merch", "uniq_country", "uniq_channel", "std_amount")
		]
		combined = combined.with_columns(fill_exprs)
		combined = combined.with_columns(
			(pl.col("__exp_amt") - pl.col(f"avg_amount_{w}")).alias(f"bias_amount_{w}")
		)

	matrix_cols = [f"{ft}_{w}" for ft in FEATURE_TYPES for w in win_list]
	h_dim, w_dim = len(FEATURE_TYPES), len(win_list)

	def _extract_split(split_id: int) -> np.ndarray:
		part = combined.filter(pl.col("__split_id") == split_id).sort("__orig_idx")
		if len(part) == 0:
			return np.empty((0, h_dim * w_dim), dtype=np.float32)
		arr = part.select(matrix_cols).to_numpy().astype(np.float32)
		return np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)

	X_tr_raw = _extract_split(0)
	X_va_raw = _extract_split(1)
	X_te_raw = _extract_split(2)

	# Fit StandardScaler strictly on train (INV-009)
	scaler = StandardScaler()
	X_tr_s = np.nan_to_num(scaler.fit_transform(X_tr_raw), nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
	X_va_s = (
		np.nan_to_num(scaler.transform(X_va_raw), nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
		if len(X_va_raw) > 0
		else np.empty((0, h_dim * w_dim), dtype=np.float32)
	)
	X_te_s = (
		np.nan_to_num(scaler.transform(X_te_raw), nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
		if len(X_te_raw) > 0
		else np.empty((0, h_dim * w_dim), dtype=np.float32)
	)

	return (
		X_tr_s.reshape(-1, 1, h_dim, w_dim),
		X_va_s.reshape(-1, 1, h_dim, w_dim),
		X_te_s.reshape(-1, 1, h_dim, w_dim),
		scaler,
	)


class FraudCNN2D(nn.Module):
	"""Deep 2D CNN over behavioral feature matrices with optional tabular fusion branch."""

	def __init__(
		self,
		in_channels: int = 1,
		conv_channels: Optional[List[int]] = None,
		cnn_fc_dim: int = 64,
		tabular_in_features: int = 0,
		tab_hidden_dim: int = 32,
		final_fc_dim: int = 32,
		dropout: float = 0.25,
	) -> None:
		super().__init__()
		ch = list(conv_channels) if conv_channels is not None else [32, 64, 128]
		self.use_tabular = tabular_in_features > 0
		self.conv1 = nn.Sequential(
			nn.Conv2d(in_channels, ch[0], kernel_size=3, padding=1),
			nn.BatchNorm2d(ch[0]),
			nn.ReLU(inplace=True),
		)
		self.conv2 = nn.Sequential(
			nn.Conv2d(ch[0], ch[1], kernel_size=3, padding=1),
			nn.BatchNorm2d(ch[1]),
			nn.ReLU(inplace=True),
			nn.MaxPool2d(kernel_size=2, stride=2),
		)
		self.conv3 = nn.Sequential(
			nn.Conv2d(ch[1], ch[2], kernel_size=3, padding=1),
			nn.BatchNorm2d(ch[2]),
			nn.ReLU(inplace=True),
			nn.AdaptiveAvgPool2d((2, 2)),
		)
		self.cnn_dense = nn.Sequential(
			nn.Linear(ch[2] * 4, cnn_fc_dim),
			nn.BatchNorm1d(cnn_fc_dim),
			nn.ReLU(inplace=True),
			nn.Dropout(dropout),
		)
		if self.use_tabular:
			self.tabular_branch: Optional[nn.Module] = nn.Sequential(
				nn.Linear(tabular_in_features, tab_hidden_dim),
				nn.BatchNorm1d(tab_hidden_dim),
				nn.ReLU(inplace=True),
				nn.Dropout(dropout),
			)
			cls_in = cnn_fc_dim + tab_hidden_dim
		else:
			self.tabular_branch = None
			cls_in = cnn_fc_dim

		self.classifier = nn.Sequential(
			nn.Linear(cls_in, final_fc_dim),
			nn.BatchNorm1d(final_fc_dim),
			nn.ReLU(inplace=True),
			nn.Dropout(dropout),
			nn.Linear(final_fc_dim, 1),
		)

	def forward(self, x_matrix: torch.Tensor, x_tabular: Optional[torch.Tensor] = None) -> torch.Tensor:
		feat = self.conv3(self.conv2(self.conv1(x_matrix)))
		cnn_emb = self.cnn_dense(torch.flatten(feat, 1))
		if self.use_tabular and self.tabular_branch is not None and x_tabular is not None:
			tab_emb = self.tabular_branch(x_tabular)
			combined = torch.cat([cnn_emb, tab_emb], dim=1)
		else:
			combined = cnn_emb
		return self.classifier(combined).squeeze(-1)


def _predict_cnn(
	model: FraudCNN2D,
	X_mat: np.ndarray,
	X_tab: Optional[np.ndarray],
	batch_size: int,
	dev: torch.device,
) -> np.ndarray:
	if len(X_mat) == 0:
		return np.empty(0, dtype=np.float64)
	model.eval()
	mat_t = torch.tensor(X_mat, dtype=torch.float32)
	if X_tab is not None:
		ds = TensorDataset(mat_t, torch.tensor(X_tab, dtype=torch.float32))
	else:
		ds = TensorDataset(mat_t)
	loader = DataLoader(ds, batch_size=max(batch_size * 2, 64), shuffle=False)
	probs: List[np.ndarray] = []
	with torch.no_grad():
		for batch in loader:
			if X_tab is not None:
				bm, bt = batch
				logits = model(bm.to(dev), bt.to(dev))
			else:
				(bm,) = batch
				logits = model(bm.to(dev))
			probs.append(torch.sigmoid(logits).cpu().numpy())
	return np.concatenate(probs, axis=0).astype(np.float64) if probs else np.empty(0, dtype=np.float64)


class CNNAdapter:
	name = "cnn"
	required_roles: frozenset[str] = frozenset({"user_id", "timestamp"})

	def run_experiment(
		self,
		train_file: Path,
		val_file: Path,
		test_file: Path,
		artifact_dir: Path,
		schema: DatasetSchema,
		hyperparameters: Dict[str, Any],
		device: str,
		seed: int,
		smoke: bool = False,
	) -> ExperimentPrediction:
		torch.manual_seed(seed)
		if torch.cuda.is_available():
			torch.cuda.manual_seed_all(seed)

		train_df = pl.read_parquet(train_file)
		val_df = pl.read_parquet(val_file)
		test_df = pl.read_parquet(test_file)

		y_train = extract_binary_labels(train_df[schema.target_col])
		y_val = extract_binary_labels(val_df[schema.target_col])

		windows = list(hyperparameters.get("windows", DEFAULT_WINDOWS))
		X_tr_mat, X_va_mat, X_te_mat, matrix_scaler = construct_2d_feature_matrices_three_way(
			train_df, val_df, test_df, schema, windows=windows
		)

		use_tabular = bool(hyperparameters.get("use_tabular_branch", True))
		tab_preprocessor: Optional[TabularExperimentPreprocessor] = None
		X_tr_tab: Optional[np.ndarray] = None
		X_va_tab: Optional[np.ndarray] = None
		X_te_tab: Optional[np.ndarray] = None
		tab_dim = 0

		if use_tabular:
			tab_preprocessor = TabularExperimentPreprocessor(
				schema=schema,
				scale_numeric=True,
				cat_encoding="ohe",
				max_categories=int(hyperparameters.get("max_categories", 32)),
			)
			X_tr_tab = tab_preprocessor.fit_transform(train_df)
			X_va_tab = tab_preprocessor.transform(val_df)
			X_te_tab = tab_preprocessor.transform(test_df)
			tab_dim = tab_preprocessor.feature_dim_

		n_pos = int(np.sum(y_train == 1))
		n_neg = int(np.sum(y_train == 0))
		imbalance_ratio = (n_neg / n_pos) if n_pos > 0 else 1.0
		raw_pw = hyperparameters.get("pos_weight", "auto")
		pos_weight_val = (imbalance_ratio if imbalance_ratio > 2.0 else 1.0) if str(raw_pw).lower() == "auto" else float(raw_pw)

		epochs = int(hyperparameters.get("epochs", 12))
		if smoke:
			epochs = min(epochs, 2)
		batch_size = int(hyperparameters.get("batch_size", 512))
		if smoke:
			batch_size = min(batch_size, 32)
		lr = float(hyperparameters.get("learning_rate", 0.001))
		weight_decay = float(hyperparameters.get("weight_decay", 1e-4))
		dropout = float(hyperparameters.get("dropout", 0.25))
		patience = int(hyperparameters.get("patience", 5))
		use_amp = bool(hyperparameters.get("use_amp", False)) and device == "cuda"

		dev = torch.device(device)
		model = FraudCNN2D(
			in_channels=1,
			conv_channels=list(hyperparameters.get("conv_channels", [32, 64, 128])),
			cnn_fc_dim=int(hyperparameters.get("cnn_fc_dim", 64)),
			tabular_in_features=tab_dim,
			tab_hidden_dim=int(hyperparameters.get("tab_hidden_dim", 32)),
			final_fc_dim=int(hyperparameters.get("final_fc_dim", 32)),
			dropout=dropout,
		).to(dev)

		criterion = nn.BCEWithLogitsLoss(
			pos_weight=torch.tensor([pos_weight_val], dtype=torch.float32, device=dev)
		)
		optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
		scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
			optimizer, T_max=max(epochs, 1), eta_min=lr * 0.1
		)
		grad_scaler = torch.amp.GradScaler("cuda", enabled=use_amp) if use_amp else None

		if use_tabular and X_tr_tab is not None:
			train_ds = TensorDataset(
				torch.tensor(X_tr_mat, dtype=torch.float32),
				torch.tensor(X_tr_tab, dtype=torch.float32),
				torch.tensor(y_train, dtype=torch.float32),
			)
		else:
			train_ds = TensorDataset(
				torch.tensor(X_tr_mat, dtype=torch.float32),
				torch.tensor(y_train, dtype=torch.float32),
			)

		drop_last = len(train_ds) > batch_size and (len(train_ds) % batch_size == 1)
		train_loader = DataLoader(train_ds, batch_size=batch_size, shuffle=True, drop_last=drop_last)

		best_val_prauc = -1.0
		best_epoch = 0
		best_state = None
		no_improve = 0

		t0_train = time.perf_counter()
		for epoch in range(1, epochs + 1):
			model.train()
			for batch in train_loader:
				optimizer.zero_grad()
				if grad_scaler is not None:
					with torch.amp.autocast("cuda"):
						if use_tabular and X_tr_tab is not None:
							bm, bt, by = batch
							logits = model(bm.to(dev), bt.to(dev))
						else:
							bm, by = batch
							logits = model(bm.to(dev))
						loss = criterion(logits, by.to(dev))
					grad_scaler.scale(loss).backward()
					grad_scaler.step(optimizer)
					grad_scaler.update()
				else:
					if use_tabular and X_tr_tab is not None:
						bm, bt, by = batch
						logits = model(bm.to(dev), bt.to(dev))
					else:
						bm, by = batch
						logits = model(bm.to(dev))
					loss = criterion(logits, by.to(dev))
					loss.backward()
					optimizer.step()

			scheduler.step()
			if len(y_val) > 0:
				val_probs_ep = _predict_cnn(model, X_va_mat, X_va_tab, batch_size, dev)
				val_prauc = safe_val_pr_auc(y_val, val_probs_ep)
				if val_prauc > best_val_prauc:
					best_val_prauc = val_prauc
					best_epoch = epoch
					best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
					no_improve = 0
				else:
					no_improve += 1
					if patience > 0 and no_improve >= patience:
						break
		train_time = time.perf_counter() - t0_train

		if best_state is not None:
			model.load_state_dict({k: v.to(dev) for k, v in best_state.items()})

		val_prob = _predict_cnn(model, X_va_mat, X_va_tab, batch_size, dev)

		t0_eval = time.perf_counter()
		test_prob = _predict_cnn(model, X_te_mat, X_te_tab, batch_size, dev)
		eval_time = time.perf_counter() - t0_eval
		infer_latency_ms = (eval_time / len(test_prob)) * 1000.0 if len(test_prob) > 0 else 0.0

		artifact_dir.mkdir(parents=True, exist_ok=True)
		torch.save(
			{
				"model_state_dict": model.state_dict(),
				"grid_shape": [len(FEATURE_TYPES), len(windows)],
				"tabular_in_features": tab_dim,
				"best_epoch": best_epoch,
			},
			artifact_dir / "cnn_model.pt",
		)
		joblib.dump(matrix_scaler, artifact_dir / "matrix_scaler.joblib")
		if tab_preprocessor is not None:
			joblib.dump(tab_preprocessor, artifact_dir / "tabular_preprocessor.joblib")

		return ExperimentPrediction(
			val_prob=val_prob,
			test_prob=test_prob,
			train_time_sec=train_time,
			infer_latency_ms=infer_latency_ms,
			extra_meta={
				"grid_shape": [len(FEATURE_TYPES), len(windows)],
				"tabular_feature_count": tab_dim,
				"best_epoch": best_epoch,
			},
		)


register_model(CNNAdapter())
