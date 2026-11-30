"""PyTorch networks and the shared fit / predict loop for deep built-ins (ISS-068).

Architectures are ported from usfds-experiments. This module imports torch at import time, so only
frame models and trainers import it, lazily.
"""
import sys
from typing import List, Optional, Sequence

import numpy as np


def import_torch():
	"""Import torch with a clear error when the optional `dl` extra is missing."""
	if sys.platform == "darwin":
		# macOS ARM64: libxgboost must load its OpenMP runtime before libtorch or the process can
		# SIGSEGV (learned in usfds-experiments); also pin torch to 1 thread for the same reason.
		try:
			import xgboost  # noqa: F401
		except ImportError:
			pass
	try:
		import torch
	except ImportError as exc:
		raise RuntimeError(
			"Mô hình built-in deep learning cần PyTorch: cài `usfds-core[dl]` (hoặc `usfds-core[gnn]` cho GNN)."
		) from exc
	if sys.platform == "darwin":
		torch.set_num_threads(1)
	return torch


torch = import_torch()
nn = torch.nn


def resolve_device() -> "torch.device":
	return torch.device("cuda" if torch.cuda.is_available() else "cpu")


class TabularFFNN(nn.Module):
	"""Feed-forward network (Linear -> BatchNorm -> ReLU -> Dropout) x N -> logit."""

	def __init__(self, in_features: int, hidden_dims: Optional[Sequence[int]] = None, dropout: float = 0.2) -> None:
		super().__init__()
		layers: List[nn.Module] = []
		prev = in_features
		for h_dim in list(hidden_dims or [128, 64, 32]):
			layers.extend([nn.Linear(prev, h_dim), nn.BatchNorm1d(h_dim), nn.ReLU(), nn.Dropout(dropout)])
			prev = h_dim
		layers.append(nn.Linear(prev, 1))
		self.network = nn.Sequential(*layers)

	def forward(self, x: "torch.Tensor") -> "torch.Tensor":
		return self.network(x).squeeze(-1)


def fit_classifier(
	net: "nn.Module",
	inputs: Sequence[np.ndarray],
	y: np.ndarray,
	epochs: int,
	batch_size: int,
	learning_rate: float,
	weight_decay: float,
	pos_weight: float,
	seed: int,
) -> "nn.Module":
	"""Train with BCE-with-logits + AdamW for a fixed number of epochs (no validation split, ISS-068)."""
	torch.manual_seed(seed)
	device = resolve_device()
	net = net.to(device)
	tensors = [torch.as_tensor(a) for a in inputs] + [torch.as_tensor(y, dtype=torch.float32)]
	dataset = torch.utils.data.TensorDataset(*tensors)
	# Avoid a trailing batch of size 1 (BatchNorm cannot train on it).
	drop_last = len(dataset) > batch_size and len(dataset) % batch_size == 1
	loader = torch.utils.data.DataLoader(
		dataset,
		batch_size=batch_size,
		shuffle=True,
		drop_last=drop_last,
		generator=torch.Generator().manual_seed(seed),
	)
	criterion = nn.BCEWithLogitsLoss(pos_weight=torch.tensor([pos_weight], dtype=torch.float32, device=device))
	optimizer = torch.optim.AdamW(net.parameters(), lr=learning_rate, weight_decay=weight_decay)
	for _ in range(max(1, int(epochs))):
		net.train()
		for batch in loader:
			*xs, by = [t.to(device) for t in batch]
			optimizer.zero_grad()
			loss = criterion(net(*xs), by)
			loss.backward()
			optimizer.step()
	return net.to("cpu").eval()


def predict_proba(net: "nn.Module", inputs: Sequence[np.ndarray], batch_size: int = 2048) -> np.ndarray:
	"""Sigmoid probabilities in input row order (CPU inference)."""
	n_rows = len(inputs[0])
	if n_rows == 0:
		return np.empty(0, dtype=np.float64)
	net = net.to("cpu").eval()
	tensors = [torch.as_tensor(a) for a in inputs]
	out: List[np.ndarray] = []
	with torch.no_grad():
		for start in range(0, n_rows, batch_size):
			logits = net(*[t[start:start + batch_size] for t in tensors])
			out.append(torch.sigmoid(logits).reshape(-1).numpy())
	return np.concatenate(out).astype(np.float64)


def cpu_state_dict(net: "nn.Module") -> dict:
	return {k: v.detach().cpu().clone() for k, v in net.state_dict().items()}
