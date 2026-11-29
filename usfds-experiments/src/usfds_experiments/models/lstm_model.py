"""Transaction-Sequence & Tabular LSTM adapter ported from ccfd-models/lstm.py.

Fixes over legacy ccfd-models/lstm.py:
- Tracks __orig_idx per user sequence and scatters predictions back into exact original row order.
- Adds validation early stopping on Val PR-AUC and train-only TabularExperimentPreprocessor (INV-009).
- Preserves TabularLSTM fallback when a dataset lacks user_id/timestamp (e.g. creditcard-ulb).
"""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Dict, List, Tuple

import joblib
import numpy as np
import polars as pl
import torch
import torch.nn as nn
from torch.nn.utils.rnn import pad_sequence
from torch.utils.data import DataLoader, Dataset, TensorDataset

from usfds_experiments.data import extract_binary_labels
from usfds_experiments.models.base import DatasetSchema, ExperimentPrediction, register_model
from usfds_experiments.models.preprocessing import (
	TabularExperimentPreprocessor,
	safe_val_pr_auc,
	to_epoch_seconds,
)


class TransactionLSTM(nn.Module):
	"""Stacked LSTM over per-user chronological transaction sequences."""

	def __init__(
		self,
		in_features: int,
		hidden_dim: int = 64,
		num_layers: int = 2,
		fc_dim: int = 32,
		dropout: float = 0.2,
	) -> None:
		super().__init__()
		self.lstm = nn.LSTM(
			input_size=in_features,
			hidden_size=hidden_dim,
			num_layers=num_layers,
			batch_first=True,
			dropout=dropout if num_layers > 1 else 0.0,
		)
		self.classifier = nn.Sequential(
			nn.Linear(hidden_dim, fc_dim),
			nn.LayerNorm(fc_dim),
			nn.ReLU(),
			nn.Dropout(dropout),
			nn.Linear(fc_dim, 1),
		)

	def forward(self, x: torch.Tensor) -> torch.Tensor:
		lstm_out, _ = self.lstm(x)
		return self.classifier(lstm_out).squeeze(-1)


class TabularLSTM(nn.Module):
	"""Fallback Bidirectional LSTM when dataset has no user_id/timestamp columns."""

	def __init__(
		self,
		in_features: int,
		hidden_dim: int = 64,
		num_layers: int = 2,
		fc_dim: int = 32,
		dropout: float = 0.2,
	) -> None:
		super().__init__()
		self.lstm = nn.LSTM(
			input_size=1,
			hidden_size=hidden_dim,
			num_layers=num_layers,
			batch_first=True,
			bidirectional=True,
			dropout=dropout if num_layers > 1 else 0.0,
		)
		lstm_out_dim = hidden_dim * 2
		self.classifier = nn.Sequential(
			nn.Linear(lstm_out_dim * 2, fc_dim),
			nn.BatchNorm1d(fc_dim),
			nn.ReLU(),
			nn.Dropout(dropout),
			nn.Linear(fc_dim, 1),
		)

	def forward(self, x: torch.Tensor) -> torch.Tensor:
		out, _ = self.lstm(x.unsqueeze(-1))
		last_step = out[:, -1, :]
		mean_pool = torch.mean(out, dim=1)
		return self.classifier(torch.cat([last_step, mean_pool], dim=-1)).squeeze(-1)


class _IndexedUserSequenceDataset(Dataset):
	def __init__(self, sequences: List[Tuple[torch.Tensor, torch.Tensor, np.ndarray]]) -> None:
		self.sequences = sequences

	def __len__(self) -> int:
		return len(self.sequences)

	def __getitem__(self, idx: int) -> Tuple[torch.Tensor, torch.Tensor, np.ndarray]:
		return self.sequences[idx]


def _collate_indexed_sequences(
	batch: List[Tuple[torch.Tensor, torch.Tensor, np.ndarray]],
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, List[np.ndarray]]:
	xs = [item[0] for item in batch]
	ys = [item[1] for item in batch]
	orig_indices = [item[2] for item in batch]
	lengths = torch.tensor([len(x) for x in xs], dtype=torch.long)

	padded_x = pad_sequence(xs, batch_first=True, padding_value=0.0)
	padded_y = pad_sequence(ys, batch_first=True, padding_value=0.0)

	bs, max_len, _ = padded_x.shape
	mask = torch.arange(max_len).expand(bs, max_len) < lengths.unsqueeze(1)
	return padded_x, padded_y, mask, orig_indices


def build_indexed_user_sequences(
	df: pl.DataFrame,
	features: np.ndarray,
	user_col: str,
	time_col: str,
	target_col: str,
) -> List[Tuple[torch.Tensor, torch.Tensor, np.ndarray]]:
	"""Group transactions by user in chronological order while preserving original row indices."""
	if len(df) == 0:
		return []
	ts_sec = to_epoch_seconds(df[time_col])
	labels = extract_binary_labels(df[target_col]).astype(np.float32)
	meta = pl.DataFrame({
		"__user__": df[user_col].cast(pl.String).fill_null("__unknown_user__"),
		"__ts__": ts_sec,
		"__orig_idx__": np.arange(len(df), dtype=np.int64),
		"__y__": labels,
	}).sort(["__user__", "__ts__", "__orig_idx__"])

	groups = meta.partition_by("__user__", as_dict=False, maintain_order=True)
	sequences: List[Tuple[torch.Tensor, torch.Tensor, np.ndarray]] = []
	for grp in groups:
		row_idx = grp["__orig_idx__"].to_numpy()
		x_seq = torch.tensor(features[row_idx], dtype=torch.float32)
		y_seq = torch.tensor(grp["__y__"].to_numpy(), dtype=torch.float32)
		sequences.append((x_seq, y_seq, row_idx))
	return sequences


def _predict_sequence_ordered(
	model: TransactionLSTM,
	loader: DataLoader,
	n_rows: int,
	dev: torch.device,
) -> np.ndarray:
	"""Predict probabilities on padded user sequences and restore exact original row order."""
	if n_rows == 0:
		return np.empty(0, dtype=np.float64)
	model.eval()
	ordered = np.zeros(n_rows, dtype=np.float64)
	with torch.no_grad():
		for bx, _, mask, orig_idx_list in loader:
			logits = model(bx.to(dev))
			probs = torch.sigmoid(logits).cpu().numpy()
			mask_np = mask.numpy()
			for i, row_idx in enumerate(orig_idx_list):
				ordered[row_idx] = probs[i, mask_np[i]]
	return ordered


def _predict_tabular_lstm(
	model: TabularLSTM,
	X: np.ndarray,
	batch_size: int,
	dev: torch.device,
) -> np.ndarray:
	if len(X) == 0:
		return np.empty(0, dtype=np.float64)
	model.eval()
	loader = DataLoader(
		TensorDataset(torch.tensor(X, dtype=torch.float32)),
		batch_size=max(batch_size * 4, 128),
		shuffle=False,
	)
	probs: List[np.ndarray] = []
	with torch.no_grad():
		for (bx,) in loader:
			probs.append(torch.sigmoid(model(bx.to(dev))).cpu().numpy())
	return np.concatenate(probs, axis=0).astype(np.float64) if probs else np.empty(0, dtype=np.float64)


class LSTMAdapter:
	name = "lstm"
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
		pos_weight_val = (imbalance_ratio if imbalance_ratio > 2.0 else 1.0) if str(raw_pw).lower() == "auto" else float(raw_pw)

		hidden_dim = int(hyperparameters.get("hidden_dim", 64))
		num_layers = int(hyperparameters.get("num_layers", 2))
		fc_dim = int(hyperparameters.get("fc_dim", 32))
		dropout = float(hyperparameters.get("dropout", 0.2))
		epochs = int(hyperparameters.get("epochs", 15))
		if smoke:
			epochs = min(epochs, 2)
		batch_size = int(hyperparameters.get("batch_size", 64))
		if smoke:
			batch_size = min(batch_size, 16)
		lr = float(hyperparameters.get("learning_rate", 0.001))
		weight_decay = float(hyperparameters.get("weight_decay", 1e-4))
		patience = int(hyperparameters.get("patience", 5))
		use_amp = bool(hyperparameters.get("use_amp", False)) and device == "cuda"

		dev = torch.device(device)
		is_sequence_mode = bool(schema.user_col and schema.time_col)
		criterion = nn.BCEWithLogitsLoss(
			pos_weight=torch.tensor([pos_weight_val], dtype=torch.float32, device=dev)
		)
		grad_scaler = torch.amp.GradScaler("cuda", enabled=use_amp) if use_amp else None

		if is_sequence_mode:
			assert schema.user_col is not None and schema.time_col is not None
			tr_seqs = build_indexed_user_sequences(train_df, X_train, schema.user_col, schema.time_col, schema.target_col)
			va_seqs = build_indexed_user_sequences(val_df, X_val, schema.user_col, schema.time_col, schema.target_col)
			te_seqs = build_indexed_user_sequences(test_df, X_test, schema.user_col, schema.time_col, schema.target_col)

			train_loader = DataLoader(
				_IndexedUserSequenceDataset(tr_seqs),
				batch_size=batch_size,
				shuffle=True,
				collate_fn=_collate_indexed_sequences,
			)
			val_loader = DataLoader(
				_IndexedUserSequenceDataset(va_seqs),
				batch_size=max(batch_size * 2, 32),
				shuffle=False,
				collate_fn=_collate_indexed_sequences,
			)
			test_loader = DataLoader(
				_IndexedUserSequenceDataset(te_seqs),
				batch_size=max(batch_size * 2, 32),
				shuffle=False,
				collate_fn=_collate_indexed_sequences,
			)
			model: nn.Module = TransactionLSTM(
				in_features=X_train.shape[1],
				hidden_dim=hidden_dim,
				num_layers=num_layers,
				fc_dim=fc_dim,
				dropout=dropout,
			).to(dev)
		else:
			tab_bs = min(batch_size * 16, 1024) if not smoke else min(batch_size, 32)
			tr_ds = TensorDataset(
				torch.tensor(X_train, dtype=torch.float32),
				torch.tensor(y_train, dtype=torch.float32),
			)
			drop_last = len(tr_ds) > tab_bs and (len(tr_ds) % tab_bs == 1)
			train_loader = DataLoader(tr_ds, batch_size=tab_bs, shuffle=True, drop_last=drop_last)
			val_loader = None
			test_loader = None
			model = TabularLSTM(
				in_features=X_train.shape[1],
				hidden_dim=hidden_dim,
				num_layers=num_layers,
				fc_dim=fc_dim,
				dropout=dropout,
			).to(dev)

		optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)

		best_val_prauc = -1.0
		best_epoch = 0
		best_state = None
		no_improve = 0

		t0_train = time.perf_counter()
		for epoch in range(1, epochs + 1):
			model.train()
			if is_sequence_mode:
				for bx, by, mask, _ in train_loader:
					bx = bx.to(dev)
					by = by.to(dev)
					mask_d = mask.to(dev)
					optimizer.zero_grad()
					if grad_scaler is not None:
						with torch.amp.autocast("cuda"):
							logits = model(bx)
							loss = criterion(logits[mask_d], by[mask_d])
						grad_scaler.scale(loss).backward()
						grad_scaler.step(optimizer)
						grad_scaler.update()
					else:
						logits = model(bx)
						loss = criterion(logits[mask_d], by[mask_d])
						loss.backward()
						optimizer.step()
				assert val_loader is not None
				val_probs_ep = _predict_sequence_ordered(model, val_loader, len(val_df), dev)  # type: ignore[arg-type]
			else:
				for bx, by in train_loader:
					bx = bx.to(dev)
					by = by.to(dev)
					optimizer.zero_grad()
					if grad_scaler is not None:
						with torch.amp.autocast("cuda"):
							loss = criterion(model(bx), by)
						grad_scaler.scale(loss).backward()
						grad_scaler.step(optimizer)
						grad_scaler.update()
					else:
						loss = criterion(model(bx), by)
						loss.backward()
						optimizer.step()
				val_probs_ep = _predict_tabular_lstm(model, X_val, batch_size, dev)  # type: ignore[arg-type]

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

		if is_sequence_mode:
			assert val_loader is not None and test_loader is not None
			val_prob = _predict_sequence_ordered(model, val_loader, len(val_df), dev)  # type: ignore[arg-type]
			t0_eval = time.perf_counter()
			test_prob = _predict_sequence_ordered(model, test_loader, len(test_df), dev)  # type: ignore[arg-type]
			eval_time = time.perf_counter() - t0_eval
		else:
			val_prob = _predict_tabular_lstm(model, X_val, batch_size, dev)  # type: ignore[arg-type]
			t0_eval = time.perf_counter()
			test_prob = _predict_tabular_lstm(model, X_test, batch_size, dev)  # type: ignore[arg-type]
			eval_time = time.perf_counter() - t0_eval

		infer_latency_ms = (eval_time / len(test_prob)) * 1000.0 if len(test_prob) > 0 else 0.0

		artifact_dir.mkdir(parents=True, exist_ok=True)
		torch.save(
			{
				"model_state_dict": model.state_dict(),
				"in_features": X_train.shape[1],
				"hidden_dim": hidden_dim,
				"num_layers": num_layers,
				"fc_dim": fc_dim,
				"dropout": dropout,
				"is_sequence_mode": is_sequence_mode,
				"best_epoch": best_epoch,
			},
			artifact_dir / "lstm_model.pt",
		)
		joblib.dump(preprocessor, artifact_dir / "preprocessor.joblib")

		return ExperimentPrediction(
			val_prob=val_prob,
			test_prob=test_prob,
			train_time_sec=train_time,
			infer_latency_ms=infer_latency_ms,
			extra_meta={
				"execution_mode": "user_transaction_sequence" if is_sequence_mode else "tabular_feature_sequence",
				"feature_count": preprocessor.feature_dim_,
				"best_epoch": best_epoch,
			},
		)


register_model(LSTMAdapter())
