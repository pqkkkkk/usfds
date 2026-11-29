"""Feed-Forward Neural Network (FFNN / MLP) adapter ported from ccfd-models/feed_forward_nn.py."""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Dict, List, Optional

import joblib
import numpy as np
import polars as pl
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset

from usfds_experiments.data import extract_binary_labels
from usfds_experiments.models.base import DatasetSchema, ExperimentPrediction, register_model
from usfds_experiments.models.preprocessing import TabularExperimentPreprocessor, safe_val_pr_auc


class TabularFFNN(nn.Module):
	"""Deep Feed-Forward Neural Network for tabular fraud detection."""

	def __init__(
		self,
		in_features: int,
		hidden_dims: Optional[List[int]] = None,
		dropout: float = 0.2,
	) -> None:
		super().__init__()
		dims = list(hidden_dims) if hidden_dims is not None else [128, 64, 32]
		layers: List[nn.Module] = []
		prev_dim = in_features
		for h_dim in dims:
			layers.extend([
				nn.Linear(prev_dim, h_dim),
				nn.BatchNorm1d(h_dim),
				nn.ReLU(),
				nn.Dropout(dropout),
			])
			prev_dim = h_dim
		layers.append(nn.Linear(prev_dim, 1))
		self.network = nn.Sequential(*layers)

	def forward(self, x: torch.Tensor) -> torch.Tensor:
		return self.network(x).squeeze(-1)


def _predict_ffnn(model: nn.Module, X: np.ndarray, batch_size: int, dev: torch.device) -> np.ndarray:
	if len(X) == 0:
		return np.empty(0, dtype=np.float64)
	model.eval()
	loader = DataLoader(
		TensorDataset(torch.tensor(X, dtype=torch.float32)),
		batch_size=max(batch_size * 2, 64),
		shuffle=False,
	)
	probs: List[np.ndarray] = []
	with torch.no_grad():
		for (bx,) in loader:
			logits = model(bx.to(dev))
			probs.append(torch.sigmoid(logits).cpu().numpy())
	return np.concatenate(probs, axis=0).astype(np.float64) if probs else np.empty(0, dtype=np.float64)


class FFNNAdapter:
	name = "ffnn"
	required_roles: frozenset[str] = frozenset()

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

		preprocessor = TabularExperimentPreprocessor(
			schema=schema,
			scale_numeric=True,
			cat_encoding="ohe",
			max_categories=int(hyperparameters.get("max_categories", 32)),
		)
		X_train = preprocessor.fit_transform(train_df)
		X_val = preprocessor.transform(val_df)
		X_test = preprocessor.transform(test_df)

		n_pos = int(np.sum(y_train == 1))
		n_neg = int(np.sum(y_train == 0))
		imbalance_ratio = (n_neg / n_pos) if n_pos > 0 else 1.0

		raw_pw = hyperparameters.get("pos_weight", "auto")
		if str(raw_pw).lower() == "auto":
			pos_weight_val = imbalance_ratio if imbalance_ratio > 2.0 else 1.0
		else:
			pos_weight_val = float(raw_pw)

		raw_hidden = hyperparameters.get("hidden_dims", [128, 64, 32])
		if isinstance(raw_hidden, str):
			hidden_dims = [int(h.strip()) for h in raw_hidden.split(",") if h.strip()]
		else:
			hidden_dims = [int(h) for h in raw_hidden]

		epochs = int(hyperparameters.get("epochs", 15))
		if smoke:
			epochs = min(epochs, 2)
		batch_size = int(hyperparameters.get("batch_size", 1024))
		if smoke:
			batch_size = min(batch_size, 32)
		lr = float(hyperparameters.get("learning_rate", 0.001))
		weight_decay = float(hyperparameters.get("weight_decay", 1e-4))
		dropout = float(hyperparameters.get("dropout", 0.2))
		patience = int(hyperparameters.get("patience", 5))
		use_amp = bool(hyperparameters.get("use_amp", False)) and device == "cuda"

		dev = torch.device(device)
		model = TabularFFNN(
			in_features=X_train.shape[1],
			hidden_dims=hidden_dims,
			dropout=dropout,
		).to(dev)

		criterion = nn.BCEWithLogitsLoss(
			pos_weight=torch.tensor([pos_weight_val], dtype=torch.float32, device=dev)
		)
		optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
		grad_scaler = torch.amp.GradScaler("cuda", enabled=use_amp) if use_amp else None

		train_ds = TensorDataset(
			torch.tensor(X_train, dtype=torch.float32),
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
			for bx, by in train_loader:
				bx = bx.to(dev)
				by = by.to(dev)
				optimizer.zero_grad()
				if grad_scaler is not None:
					with torch.amp.autocast("cuda"):
						logits = model(bx)
						loss = criterion(logits, by)
					grad_scaler.scale(loss).backward()
					grad_scaler.step(optimizer)
					grad_scaler.update()
				else:
					logits = model(bx)
					loss = criterion(logits, by)
					loss.backward()
					optimizer.step()

			val_probs_ep = _predict_ffnn(model, X_val, batch_size, dev)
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

		val_prob = _predict_ffnn(model, X_val, batch_size, dev)

		t0_eval = time.perf_counter()
		test_prob = _predict_ffnn(model, X_test, batch_size, dev)
		eval_time = time.perf_counter() - t0_eval
		infer_latency_ms = (eval_time / len(test_prob)) * 1000.0 if len(test_prob) > 0 else 0.0

		artifact_dir.mkdir(parents=True, exist_ok=True)
		torch.save(
			{
				"model_state_dict": model.state_dict(),
				"in_features": X_train.shape[1],
				"hidden_dims": hidden_dims,
				"dropout": dropout,
				"best_epoch": best_epoch,
			},
			artifact_dir / "ffnn_model.pt",
		)
		joblib.dump(preprocessor, artifact_dir / "preprocessor.joblib")

		return ExperimentPrediction(
			val_prob=val_prob,
			test_prob=test_prob,
			train_time_sec=train_time,
			infer_latency_ms=infer_latency_ms,
			extra_meta={
				"feature_count": preprocessor.feature_dim_,
				"best_epoch": best_epoch,
				"pos_weight": round(pos_weight_val, 4),
			},
		)


register_model(FFNNAdapter())
