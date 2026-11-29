"""Temporal and Bipartite GNN adapters ported from ccfd-models/gnn/.

Key anti-leakage & multi-dataset fixes over legacy ccfd-models/gnn/:
1. Schema-agnostic feature extraction via TabularExperimentPreprocessor (fits strictly on train_df).
2. Homogeneous temporal graph connects strictly causal forward edges (src < dst, ts[src] <= ts[dst]).
3. Heterogeneous bipartite graph uses temporal-safe inductive edge splits:
   - Training step sees ONLY train edges (user <-> train_tx); zero val/test transductive leakage.
   - Validation step sees train + val edges (zero test leakage).
   - Test step sees train + val + test edges.
   - User node features are aggregated & scaled strictly from train_df (cold-start zeros for unseen users).
4. Lazy imports torch_geometric so environments without PyG can still run tabular/DL models & graph tests.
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
import torch.nn.functional as F

from usfds_experiments.data import extract_binary_labels
from usfds_experiments.models.base import DatasetSchema, ExperimentPrediction, register_model
from usfds_experiments.models.preprocessing import (
	TabularExperimentPreprocessor,
	safe_val_pr_auc,
	to_epoch_seconds,
)


def _concat_splits_arrays(
	train_df: pl.DataFrame,
	val_df: pl.DataFrame,
	test_df: pl.DataFrame,
	schema: DatasetSchema,
	max_categories: int = 32,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, TabularExperimentPreprocessor]:
	preprocessor = TabularExperimentPreprocessor(
		schema=schema,
		scale_numeric=True,
		cat_encoding="ohe",
		max_categories=max_categories,
	)
	X_tr = preprocessor.fit_transform(train_df)
	X_va = preprocessor.transform(val_df)
	X_te = preprocessor.transform(test_df)
	X_all = np.vstack([X_tr, X_va, X_te]).astype(np.float32)

	y_all = np.concatenate([
		extract_binary_labels(train_df[schema.target_col]),
		extract_binary_labels(val_df[schema.target_col]),
		extract_binary_labels(test_df[schema.target_col]),
	])

	n_tr, n_va, n_te = len(train_df), len(val_df), len(test_df)
	total = n_tr + n_va + n_te
	train_mask = np.zeros(total, dtype=bool)
	val_mask = np.zeros(total, dtype=bool)
	test_mask = np.zeros(total, dtype=bool)
	train_mask[:n_tr] = True
	val_mask[n_tr : n_tr + n_va] = True
	test_mask[n_tr + n_va :] = True

	return X_all, y_all, train_mask, val_mask, test_mask, preprocessor


def build_temporal_graph_arrays(
	train_df: pl.DataFrame,
	val_df: pl.DataFrame,
	test_df: pl.DataFrame,
	schema: DatasetSchema,
	max_prev_k: int = 2,
	max_categories: int = 32,
) -> Dict[str, Any]:
	"""Build causal intra-user forward temporal graph arrays (pure NumPy/Polars)."""
	if not schema.user_col or not schema.time_col:
		raise ValueError("gnn_temporal requires both user_id and timestamp columns.")

	X_all, y_all, train_mask, val_mask, test_mask, preprocessor = _concat_splits_arrays(
		train_df, val_df, test_df, schema, max_categories=max_categories
	)

	def _meta(df: pl.DataFrame) -> pl.DataFrame:
		amt = (
			df[schema.amount_col].cast(pl.Float64, strict=False).fill_null(0.0).to_numpy()
			if schema.amount_col and schema.amount_col in df.columns
			else np.zeros(len(df), dtype=np.float64)
		)
		return pl.DataFrame({
			"__user__": df[schema.user_col].cast(pl.String).fill_null("__unknown_user__"),
			"__ts__": to_epoch_seconds(df[schema.time_col]),
			"__amt__": np.nan_to_num(amt, nan=0.0, posinf=0.0, neginf=0.0),
		})

	meta_all = pl.concat([_meta(train_df), _meta(val_df), _meta(test_df)])
	n_total = len(meta_all)
	meta_all = meta_all.with_columns(pl.int_range(0, n_total).alias("__node_idx__"))
	timestamps = meta_all["__ts__"].to_numpy()

	# Sort strictly by (user, ts, node_idx); keep node_idx monotonic across train < val < test
	grouped = (
		meta_all.sort(["__user__", "__ts__", "__node_idx__"])
		.group_by("__user__", maintain_order=True)
		.agg([
			pl.col("__node_idx__"),
			pl.col("__ts__"),
			pl.col("__amt__"),
		])
	)

	src_nodes: List[int] = []
	dst_nodes: List[int] = []
	edge_attrs: List[Tuple[float, float]] = []

	for row in grouped.iter_rows():
		indices = row[1]
		ts_list = row[2]
		amt_list = row[3]
		n_tx = len(indices)
		for i in range(1, n_tx):
			dst_idx = int(indices[i])
			dst_ts = float(ts_list[i])
			for k in range(1, min(i + 1, max_prev_k + 1)):
				prev_i = i - k
				src_idx = int(indices[prev_i])
				src_ts = float(ts_list[prev_i])
				# Enforce strict chronological + split causality: never connect future node to past node
				if src_idx >= dst_idx or src_ts > dst_ts:
					continue
				dt_sec = max(0.0, dst_ts - src_ts)
				amt_diff = abs(float(amt_list[i]) - float(amt_list[prev_i]))
				src_nodes.append(src_idx)
				dst_nodes.append(dst_idx)
				edge_attrs.append((float(np.log1p(dt_sec)), float(np.log1p(amt_diff))))

	if src_nodes:
		edge_index = np.array([src_nodes, dst_nodes], dtype=np.int64)
		edge_attr = np.array(edge_attrs, dtype=np.float32)
	else:
		edge_index = np.zeros((2, 0), dtype=np.int64)
		edge_attr = np.zeros((0, 2), dtype=np.float32)

	return {
		"x": X_all,
		"y": y_all,
		"edge_index": edge_index,
		"edge_attr": edge_attr,
		"timestamps": timestamps,
		"train_mask": train_mask,
		"val_mask": val_mask,
		"test_mask": test_mask,
		"preprocessor": preprocessor,
	}


def build_bipartite_graph_splits(
	train_df: pl.DataFrame,
	val_df: pl.DataFrame,
	test_df: pl.DataFrame,
	schema: DatasetSchema,
	max_categories: int = 32,
) -> Dict[str, Any]:
	"""Build temporal-safe heterogeneous User <-> Transaction graph splits (zero future edge leakage)."""
	if not schema.user_col:
		raise ValueError("gnn_bipartite requires user_id column.")

	X_all, y_all, train_mask, val_mask, test_mask, preprocessor = _concat_splits_arrays(
		train_df, val_df, test_df, schema, max_categories=max_categories
	)

	user_col = schema.user_col
	tr_users = train_df[user_col].cast(pl.String).fill_null("__unknown_user__").to_list()
	va_users = val_df[user_col].cast(pl.String).fill_null("__unknown_user__").to_list()
	te_users = test_df[user_col].cast(pl.String).fill_null("__unknown_user__").to_list()
	all_users = tr_users + va_users + te_users

	unique_users = sorted(set(all_users))
	user_to_idx = {u: i for i, u in enumerate(unique_users)}
	num_users = len(unique_users)

	# Compute schema-agnostic user profile features STRICTLY from train_df (INV-009)
	has_amount = bool(schema.amount_col and schema.amount_col in train_df.columns)
	train_u_df = pl.DataFrame({
		"__user__": tr_users,
		"__amt__": (
			np.nan_to_num(
				train_df[schema.amount_col].cast(pl.Float64, strict=False).fill_null(0.0).to_numpy(),
				nan=0.0,
				posinf=0.0,
				neginf=0.0,
			)
			if has_amount
			else np.zeros(len(train_df), dtype=np.float64)
		),
	})

	if has_amount:
		user_stats = train_u_df.group_by("__user__").agg([
			pl.len().cast(pl.Float64).log1p().alias("log_tx_count"),
			pl.col("__amt__").mean().fill_null(0.0).alias("mean_amt"),
			pl.col("__amt__").std().fill_null(0.0).alias("std_amt"),
			pl.col("__amt__").max().fill_null(0.0).alias("max_amt"),
		])
		stat_cols = ["log_tx_count", "mean_amt", "std_amt", "max_amt"]
	else:
		user_stats = train_u_df.group_by("__user__").agg([
			pl.len().cast(pl.Float64).log1p().alias("log_tx_count"),
		])
		stat_cols = ["log_tx_count"]

	train_stat_mat = user_stats.select(stat_cols).to_numpy().astype(np.float64)
	train_stat_mat = np.nan_to_num(train_stat_mat, nan=0.0, posinf=0.0, neginf=0.0)
	user_scaler = StandardScaler()
	train_stat_scaled = (
		np.nan_to_num(user_scaler.fit_transform(train_stat_mat), nan=0.0, posinf=0.0, neginf=0.0)
		if len(train_stat_mat) > 0
		else train_stat_mat
	)

	# Unseen val/test users get zero vector (cold-start standardized mean, zero leakage)
	user_x = np.zeros((num_users, len(stat_cols)), dtype=np.float32)
	for row_u, feat_vec in zip(user_stats["__user__"].to_list(), train_stat_scaled):
		user_x[user_to_idx[row_u]] = feat_vec.astype(np.float32)

	tx_users_all = np.array([user_to_idx[u] for u in all_users], dtype=np.int64)
	tx_idx_all = np.arange(len(all_users), dtype=np.int64)

	n_tr = len(train_df)
	n_tr_va = n_tr + len(val_df)

	train_edges = np.vstack([tx_users_all[:n_tr], tx_idx_all[:n_tr]])
	val_edges = np.vstack([tx_users_all[:n_tr_va], tx_idx_all[:n_tr_va]])
	test_edges = np.vstack([tx_users_all, tx_idx_all])

	return {
		"user_x": user_x,
		"tx_x": X_all,
		"y": y_all,
		"train_edges": train_edges,
		"val_edges": val_edges,
		"test_edges": test_edges,
		"train_mask": train_mask,
		"val_mask": val_mask,
		"test_mask": test_mask,
		"preprocessor": preprocessor,
		"user_scaler": user_scaler,
	}


def _build_pyg_homogeneous_model(
	arch: str,
	in_channels: int,
	hidden_channels: int,
	num_layers: int,
	dropout: float,
) -> nn.Module:
	"""Lazily import torch_geometric and construct GraphSAGE, GAT, or GCN matching ccfd-models/gnn/models.py."""
	try:
		from torch_geometric.nn import GATConv, GCNConv, SAGEConv
	except ImportError as exc:
		raise ImportError(
			"torch_geometric is required to run GNN adapters. "
			"Install with `pip install torch_geometric` (or run bootstrap_colab.sh)."
		) from exc

	arch_l = arch.strip().lower()
	if arch_l == "graphsage":
		class _GraphSAGE(nn.Module):
			def __init__(self) -> None:
				super().__init__()
				self.convs = nn.ModuleList()
				self.bns = nn.ModuleList()
				self.convs.append(SAGEConv(in_channels, hidden_channels, aggr="mean"))
				self.bns.append(nn.BatchNorm1d(hidden_channels))
				for _ in range(max(num_layers - 1, 0)):
					self.convs.append(SAGEConv(hidden_channels, hidden_channels, aggr="mean"))
					self.bns.append(nn.BatchNorm1d(hidden_channels))
				self.classifier = nn.Sequential(
					nn.Linear(hidden_channels, max(hidden_channels // 2, 1)),
					nn.ReLU(),
					nn.Dropout(dropout),
					nn.Linear(max(hidden_channels // 2, 1), 1),
				)

			def forward(self, x: torch.Tensor, edge_index: torch.Tensor) -> torch.Tensor:
				for conv, bn in zip(self.convs, self.bns):
					x = F.dropout(F.relu(bn(conv(x, edge_index))), p=dropout, training=self.training)
				return self.classifier(x).squeeze(-1)

		return _GraphSAGE()

	if arch_l == "gat":
		heads = 2
		h_per_head = max(hidden_channels // heads, 8)

		class _GAT(nn.Module):
			def __init__(self) -> None:
				super().__init__()
				self.convs = nn.ModuleList()
				self.bns = nn.ModuleList()
				self.convs.append(GATConv(in_channels, h_per_head, heads=heads, concat=True, dropout=dropout))
				self.bns.append(nn.BatchNorm1d(h_per_head * heads))
				for _ in range(max(num_layers - 2, 0)):
					self.convs.append(GATConv(h_per_head * heads, h_per_head, heads=heads, concat=True, dropout=dropout))
					self.bns.append(nn.BatchNorm1d(h_per_head * heads))
				if num_layers > 1:
					self.convs.append(GATConv(h_per_head * heads, h_per_head, heads=1, concat=False, dropout=dropout))
					self.bns.append(nn.BatchNorm1d(h_per_head))
					out_dim = h_per_head
				else:
					out_dim = h_per_head * heads
				self.classifier = nn.Sequential(
					nn.Linear(out_dim, max(out_dim // 2, 1)),
					nn.ELU(),
					nn.Dropout(dropout),
					nn.Linear(max(out_dim // 2, 1), 1),
				)

			def forward(self, x: torch.Tensor, edge_index: torch.Tensor) -> torch.Tensor:
				for conv, bn in zip(self.convs, self.bns):
					x = F.dropout(F.elu(bn(conv(x, edge_index))), p=dropout, training=self.training)
				return self.classifier(x).squeeze(-1)

		return _GAT()

	if arch_l == "gcn":
		class _GCN(nn.Module):
			def __init__(self) -> None:
				super().__init__()
				self.convs = nn.ModuleList()
				self.bns = nn.ModuleList()
				self.convs.append(GCNConv(in_channels, hidden_channels))
				self.bns.append(nn.BatchNorm1d(hidden_channels))
				for _ in range(max(num_layers - 1, 0)):
					self.convs.append(GCNConv(hidden_channels, hidden_channels))
					self.bns.append(nn.BatchNorm1d(hidden_channels))
				self.classifier = nn.Sequential(
					nn.Linear(hidden_channels, max(hidden_channels // 2, 1)),
					nn.ReLU(),
					nn.Dropout(dropout),
					nn.Linear(max(hidden_channels // 2, 1), 1),
				)

			def forward(self, x: torch.Tensor, edge_index: torch.Tensor) -> torch.Tensor:
				for conv, bn in zip(self.convs, self.bns):
					x = F.dropout(F.relu(bn(conv(x, edge_index))), p=dropout, training=self.training)
				return self.classifier(x).squeeze(-1)

		return _GCN()

	raise ValueError(f"Unsupported GNN temporal architecture '{arch}'. Expected 'graphsage', 'gat', or 'gcn'.")


def _build_pyg_bipartite_model(
	user_in_dim: int,
	tx_in_dim: int,
	hidden_channels: int,
	num_layers: int,
	dropout: float,
) -> nn.Module:
	"""Lazily import torch_geometric and construct HeteroBipartiteGNN matching ccfd-models/gnn/models.py."""
	try:
		from torch_geometric.nn import HeteroConv, SAGEConv
	except ImportError as exc:
		raise ImportError(
			"torch_geometric is required to run GNN adapters. "
			"Install with `pip install torch_geometric` (or run bootstrap_colab.sh)."
		) from exc

	class _HeteroBipartiteGNN(nn.Module):
		def __init__(self) -> None:
			super().__init__()
			self.user_proj = nn.Linear(user_in_dim, hidden_channels)
			self.tx_proj = nn.Linear(tx_in_dim, hidden_channels)
			self.convs = nn.ModuleList([
				HeteroConv(
					{
						("user", "performs", "transaction"): SAGEConv(
							(hidden_channels, hidden_channels), hidden_channels, aggr="mean"
						),
						("transaction", "performed_by", "user"): SAGEConv(
							(hidden_channels, hidden_channels), hidden_channels, aggr="mean"
						),
					},
					aggr="sum",
				)
				for _ in range(num_layers)
			])
			self.classifier = nn.Sequential(
				nn.Linear(hidden_channels, max(hidden_channels // 2, 1)),
				nn.ReLU(),
				nn.Dropout(dropout),
				nn.Linear(max(hidden_channels // 2, 1), 1),
			)

		def forward(
			self,
			x_dict: Dict[str, torch.Tensor],
			edge_index_dict: Dict[Tuple[str, str, str], torch.Tensor],
		) -> torch.Tensor:
			h = {
				"user": F.relu(self.user_proj(x_dict["user"])),
				"transaction": F.relu(self.tx_proj(x_dict["transaction"])),
			}
			for conv in self.convs:
				out = conv(h, edge_index_dict)
				h = {
					k: F.dropout(F.relu(out[k] + h[k]) if k in out else h[k], p=dropout, training=self.training)
					for k in h
				}
			return self.classifier(h["transaction"]).squeeze(-1)

	return _HeteroBipartiteGNN()


def _resolve_gnn_pos_weight(raw_pw: Any, y_train: np.ndarray, dev: torch.device) -> Optional[torch.Tensor]:
	n_pos = int(np.sum(y_train == 1))
	n_neg = int(np.sum(y_train == 0))
	ratio = (n_neg / n_pos) if n_pos > 0 else 1.0
	if str(raw_pw).lower() == "auto":
		return torch.tensor([float(np.sqrt(ratio))], device=dev, dtype=torch.float32)
	if str(raw_pw).lower() in {"none", "null"}:
		return None
	return torch.tensor([float(raw_pw)], device=dev, dtype=torch.float32)


class GNNTemporalAdapter:
	name = "gnn_temporal"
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

		graph = build_temporal_graph_arrays(
			train_df,
			val_df,
			test_df,
			schema,
			max_prev_k=int(hyperparameters.get("max_prev_k", 2)),
			max_categories=int(hyperparameters.get("max_categories", 32)),
		)

		arch = str(hyperparameters.get("arch", "graphsage"))
		hidden_dim = int(hyperparameters.get("hidden_dim", 128))
		num_layers = int(hyperparameters.get("num_layers", 2))
		dropout = float(hyperparameters.get("dropout", 0.3))
		lr = float(hyperparameters.get("lr", 0.005))
		weight_decay = float(hyperparameters.get("weight_decay", 1e-4))
		epochs = int(hyperparameters.get("epochs", 50))
		if smoke:
			epochs = min(epochs, 2)
		patience = int(hyperparameters.get("patience", 10))
		use_amp = bool(hyperparameters.get("use_amp", False)) and device == "cuda"

		dev = torch.device(device)
		n_tr = int(graph["train_mask"].sum())
		n_va = int(graph["val_mask"].sum())
		n_tr_va = n_tr + n_va
		edge_np = graph["edge_index"]

		# Slice nodes & edges per phase so nn.BatchNorm1d during training NEVER sees val/test nodes (INV-009).
		x_full = torch.from_numpy(graph["x"]).to(dev)
		y_full = torch.from_numpy(graph["y"]).float().to(dev)
		x_train = x_full[:n_tr]
		y_train_t = y_full[:n_tr]
		x_val = x_full[:n_tr_va]

		train_edges_np = edge_np[:, edge_np[1] < n_tr]
		val_edges_np = edge_np[:, edge_np[1] < n_tr_va]
		train_edge_index = torch.from_numpy(train_edges_np).long().to(dev)
		val_edge_index = torch.from_numpy(val_edges_np).long().to(dev)
		test_edge_index = torch.from_numpy(edge_np).long().to(dev)

		model = _build_pyg_homogeneous_model(
			arch=arch,
			in_channels=int(x_full.shape[1]),
			hidden_channels=hidden_dim,
			num_layers=num_layers,
			dropout=dropout,
		).to(dev)

		pos_weight = _resolve_gnn_pos_weight(
			hyperparameters.get("pos_weight", "auto"),
			graph["y"][graph["train_mask"]],
			dev,
		)
		criterion = nn.BCEWithLogitsLoss(pos_weight=pos_weight)
		optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
		scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, mode="max", factor=0.5, patience=3)
		grad_scaler = torch.amp.GradScaler("cuda", enabled=use_amp) if use_amp else None

		y_val_np = graph["y"][graph["val_mask"]]
		best_val_prauc = -1.0
		best_epoch = 0
		best_state = None
		no_improve = 0

		t0_train = time.perf_counter()
		for epoch in range(1, epochs + 1):
			model.train()
			optimizer.zero_grad()
			if grad_scaler is not None:
				with torch.amp.autocast("cuda"):
					logits = model(x_train, train_edge_index)
					loss = criterion(logits, y_train_t)
				grad_scaler.scale(loss).backward()
				grad_scaler.step(optimizer)
				grad_scaler.update()
			else:
				logits = model(x_train, train_edge_index)
				loss = criterion(logits, y_train_t)
				loss.backward()
				optimizer.step()

			if n_va > 0:
				model.eval()
				with torch.no_grad():
					val_probs_ep = torch.sigmoid(model(x_val, val_edge_index)[n_tr:n_tr_va]).cpu().numpy()
				val_prauc = safe_val_pr_auc(y_val_np, val_probs_ep)
				scheduler.step(val_prauc)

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

		model.eval()
		with torch.no_grad():
			val_prob = (
				torch.sigmoid(model(x_val, val_edge_index)[n_tr:n_tr_va]).cpu().numpy().astype(np.float64)
				if n_va > 0
				else np.empty(0, dtype=np.float64)
			)
			t0_eval = time.perf_counter()
			test_prob = (
				torch.sigmoid(model(x_full, test_edge_index)[n_tr_va:]).cpu().numpy().astype(np.float64)
				if len(test_df) > 0
				else np.empty(0, dtype=np.float64)
			)
			eval_time = time.perf_counter() - t0_eval
		infer_latency_ms = (eval_time / len(test_prob)) * 1000.0 if len(test_prob) > 0 else 0.0

		artifact_dir.mkdir(parents=True, exist_ok=True)
		torch.save(
			{
				"model_state_dict": model.state_dict(),
				"arch": arch,
				"in_channels": int(x_full.shape[1]),
				"hidden_dim": hidden_dim,
				"num_layers": num_layers,
				"best_epoch": best_epoch,
			},
			artifact_dir / f"gnn_temporal_{arch}.pt",
		)
		joblib.dump(graph["preprocessor"], artifact_dir / "preprocessor.joblib")

		return ExperimentPrediction(
			val_prob=val_prob,
			test_prob=test_prob,
			train_time_sec=train_time,
			infer_latency_ms=infer_latency_ms,
			extra_meta={
				"arch": arch,
				"num_nodes": int(x_full.shape[0]),
				"train_edges": int(train_edge_index.shape[1]),
				"num_edges": int(test_edge_index.shape[1]),
				"eval_graph_mode": "causal_prefix_sliced",
				"best_epoch": best_epoch,
			},
		)


class GNNBipartiteAdapter:
	name = "gnn_bipartite"
	required_roles: frozenset[str] = frozenset({"user_id", "timestamp"})

	@staticmethod
	def _edge_dict(edges_u_tx: np.ndarray, dev: torch.device) -> Dict[Tuple[str, str, str], torch.Tensor]:
		u_src = torch.from_numpy(edges_u_tx[0]).long().to(dev)
		tx_dst = torch.from_numpy(edges_u_tx[1]).long().to(dev)
		return {
			("user", "performs", "transaction"): torch.stack([u_src, tx_dst], dim=0),
			("transaction", "performed_by", "user"): torch.stack([tx_dst, u_src], dim=0),
		}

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

		graph = build_bipartite_graph_splits(
			train_df,
			val_df,
			test_df,
			schema,
			max_categories=int(hyperparameters.get("max_categories", 32)),
		)

		hidden_dim = int(hyperparameters.get("hidden_dim", 64))
		num_layers = int(hyperparameters.get("num_layers", 2))
		dropout = float(hyperparameters.get("dropout", 0.3))
		lr = float(hyperparameters.get("lr", 0.005))
		weight_decay = float(hyperparameters.get("weight_decay", 1e-4))
		epochs = int(hyperparameters.get("epochs", 50))
		if smoke:
			epochs = min(epochs, 2)
		patience = int(hyperparameters.get("patience", 10))
		use_amp = bool(hyperparameters.get("use_amp", False)) and device == "cuda"

		dev = torch.device(device)
		x_dict = {
			"user": torch.from_numpy(graph["user_x"]).to(dev),
			"transaction": torch.from_numpy(graph["tx_x"]).to(dev),
		}
		y = torch.from_numpy(graph["y"]).float().to(dev)
		train_mask = torch.from_numpy(graph["train_mask"]).to(dev)
		val_mask = torch.from_numpy(graph["val_mask"]).to(dev)
		test_mask = torch.from_numpy(graph["test_mask"]).to(dev)

		# Temporal-safe inductive edge sets: train never sees val/test edges; val never sees test edges.
		train_edge_dict = self._edge_dict(graph["train_edges"], dev)
		val_edge_dict = self._edge_dict(graph["val_edges"], dev)
		test_edge_dict = self._edge_dict(graph["test_edges"], dev)

		model = _build_pyg_bipartite_model(
			user_in_dim=int(graph["user_x"].shape[1]),
			tx_in_dim=int(graph["tx_x"].shape[1]),
			hidden_channels=hidden_dim,
			num_layers=num_layers,
			dropout=dropout,
		).to(dev)

		pos_weight = _resolve_gnn_pos_weight(
			hyperparameters.get("pos_weight", "auto"),
			graph["y"][graph["train_mask"]],
			dev,
		)
		criterion = nn.BCEWithLogitsLoss(pos_weight=pos_weight)
		optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
		scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, mode="max", factor=0.5, patience=3)
		grad_scaler = torch.amp.GradScaler("cuda", enabled=use_amp) if use_amp else None

		y_val_np = graph["y"][graph["val_mask"]]
		best_val_prauc = -1.0
		best_epoch = 0
		best_state = None
		no_improve = 0

		t0_train = time.perf_counter()
		for epoch in range(1, epochs + 1):
			model.train()
			optimizer.zero_grad()
			if grad_scaler is not None:
				with torch.amp.autocast("cuda"):
					logits = model(x_dict, train_edge_dict)
					loss = criterion(logits[train_mask], y[train_mask])
				grad_scaler.scale(loss).backward()
				grad_scaler.step(optimizer)
				grad_scaler.update()
			else:
				logits = model(x_dict, train_edge_dict)
				loss = criterion(logits[train_mask], y[train_mask])
				loss.backward()
				optimizer.step()

			model.eval()
			with torch.no_grad():
				val_probs_ep = torch.sigmoid(model(x_dict, val_edge_dict)[val_mask]).cpu().numpy()
			val_prauc = safe_val_pr_auc(y_val_np, val_probs_ep)
			scheduler.step(val_prauc)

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

		model.eval()
		with torch.no_grad():
			val_prob = torch.sigmoid(model(x_dict, val_edge_dict)[val_mask]).cpu().numpy().astype(np.float64)
			t0_eval = time.perf_counter()
			test_prob = torch.sigmoid(model(x_dict, test_edge_dict)[test_mask]).cpu().numpy().astype(np.float64)
			eval_time = time.perf_counter() - t0_eval
		infer_latency_ms = (eval_time / len(test_prob)) * 1000.0 if len(test_prob) > 0 else 0.0

		artifact_dir.mkdir(parents=True, exist_ok=True)
		torch.save(
			{
				"model_state_dict": model.state_dict(),
				"user_in_dim": int(graph["user_x"].shape[1]),
				"tx_in_dim": int(graph["tx_x"].shape[1]),
				"hidden_dim": hidden_dim,
				"num_layers": num_layers,
				"best_epoch": best_epoch,
			},
			artifact_dir / "gnn_bipartite.pt",
		)
		joblib.dump(graph["preprocessor"], artifact_dir / "preprocessor.joblib")
		joblib.dump(graph["user_scaler"], artifact_dir / "user_scaler.joblib")

		return ExperimentPrediction(
			val_prob=val_prob,
			test_prob=test_prob,
			train_time_sec=train_time,
			infer_latency_ms=infer_latency_ms,
			extra_meta={
				"num_users": int(graph["user_x"].shape[0]),
				"num_transactions": int(graph["tx_x"].shape[0]),
				"train_edges": int(graph["train_edges"].shape[1]),
				"eval_graph_mode": "inductive_expanding_split_edges",
				"best_epoch": best_epoch,
			},
		)


register_model(GNNTemporalAdapter())
register_model(GNNBipartiteAdapter())
