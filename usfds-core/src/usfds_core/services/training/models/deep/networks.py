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


class FraudCNN2D(nn.Module):
	"""2D CNN over (1, features, windows) behavior matrices with an optional tabular fusion branch."""

	def __init__(
		self,
		conv_channels: Optional[Sequence[int]] = None,
		cnn_fc_dim: int = 64,
		tabular_in_features: int = 0,
		tab_hidden_dim: int = 32,
		final_fc_dim: int = 32,
		dropout: float = 0.25,
	) -> None:
		super().__init__()
		ch = list(conv_channels or [32, 64, 128])
		if len(ch) != 3:
			raise ValueError(f"conv_channels must have exactly 3 values, got {ch}.")
		self.use_tabular = tabular_in_features > 0
		self.conv1 = nn.Sequential(nn.Conv2d(1, ch[0], kernel_size=3, padding=1), nn.BatchNorm2d(ch[0]), nn.ReLU(inplace=True))
		self.conv2 = nn.Sequential(
			nn.Conv2d(ch[0], ch[1], kernel_size=3, padding=1), nn.BatchNorm2d(ch[1]), nn.ReLU(inplace=True),
			nn.MaxPool2d(kernel_size=2, stride=2),
		)
		self.conv3 = nn.Sequential(
			nn.Conv2d(ch[1], ch[2], kernel_size=3, padding=1), nn.BatchNorm2d(ch[2]), nn.ReLU(inplace=True),
			nn.AdaptiveAvgPool2d((2, 2)),
		)
		self.cnn_dense = nn.Sequential(nn.Linear(ch[2] * 4, cnn_fc_dim), nn.BatchNorm1d(cnn_fc_dim), nn.ReLU(inplace=True), nn.Dropout(dropout))
		cls_in = cnn_fc_dim
		self.tabular_branch: Optional[nn.Module] = None
		if self.use_tabular:
			self.tabular_branch = nn.Sequential(
				nn.Linear(tabular_in_features, tab_hidden_dim), nn.BatchNorm1d(tab_hidden_dim), nn.ReLU(inplace=True), nn.Dropout(dropout),
			)
			cls_in += tab_hidden_dim
		self.classifier = nn.Sequential(
			nn.Linear(cls_in, final_fc_dim), nn.BatchNorm1d(final_fc_dim), nn.ReLU(inplace=True), nn.Dropout(dropout),
			nn.Linear(final_fc_dim, 1),
		)

	def forward(self, x_matrix: "torch.Tensor", x_tabular: Optional["torch.Tensor"] = None) -> "torch.Tensor":
		emb = self.cnn_dense(torch.flatten(self.conv3(self.conv2(self.conv1(x_matrix))), 1))
		if self.tabular_branch is not None and x_tabular is not None:
			emb = torch.cat([emb, self.tabular_branch(x_tabular)], dim=1)
		return self.classifier(emb).squeeze(-1)


class TransactionLSTM(nn.Module):
	"""Stacked LSTM over per-user chronological transaction sequences; one logit per step."""

	def __init__(self, in_features: int, hidden_dim: int = 64, num_layers: int = 2, fc_dim: int = 32, dropout: float = 0.2) -> None:
		super().__init__()
		self.lstm = nn.LSTM(
			input_size=in_features, hidden_size=hidden_dim, num_layers=num_layers,
			batch_first=True, dropout=dropout if num_layers > 1 else 0.0,
		)
		self.classifier = nn.Sequential(
			nn.Linear(hidden_dim, fc_dim), nn.LayerNorm(fc_dim), nn.ReLU(), nn.Dropout(dropout), nn.Linear(fc_dim, 1),
		)

	def forward(self, x: "torch.Tensor") -> "torch.Tensor":
		out, _ = self.lstm(x)
		return self.classifier(out).squeeze(-1)


class TabularLSTM(nn.Module):
	"""Fallback bidirectional LSTM reading the feature vector as a sequence (no user / timestamp)."""

	def __init__(self, in_features: int, hidden_dim: int = 64, num_layers: int = 2, fc_dim: int = 32, dropout: float = 0.2) -> None:
		super().__init__()
		self.lstm = nn.LSTM(
			input_size=1, hidden_size=hidden_dim, num_layers=num_layers, batch_first=True,
			bidirectional=True, dropout=dropout if num_layers > 1 else 0.0,
		)
		self.classifier = nn.Sequential(
			nn.Linear(hidden_dim * 4, fc_dim), nn.BatchNorm1d(fc_dim), nn.ReLU(), nn.Dropout(dropout), nn.Linear(fc_dim, 1),
		)

	def forward(self, x: "torch.Tensor") -> "torch.Tensor":
		out, _ = self.lstm(x.unsqueeze(-1))
		return self.classifier(torch.cat([out[:, -1, :], torch.mean(out, dim=1)], dim=-1)).squeeze(-1)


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
	cosine_schedule: bool = False,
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
	n_epochs = max(1, int(epochs))
	scheduler = (
		torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=n_epochs, eta_min=learning_rate * 0.1)
		if cosine_schedule
		else None
	)
	for _ in range(n_epochs):
		net.train()
		for batch in loader:
			*xs, by = [t.to(device) for t in batch]
			optimizer.zero_grad()
			loss = criterion(net(*xs), by)
			loss.backward()
			optimizer.step()
		if scheduler is not None:
			scheduler.step()
	return net.to("cpu").eval()


def _pad_sequences(x: np.ndarray, sequences: Sequence[np.ndarray]) -> tuple:
	lengths = [len(seq) for seq in sequences]
	padded = np.zeros((len(sequences), max(lengths), x.shape[1]), dtype=np.float32)
	mask = np.zeros((len(sequences), max(lengths)), dtype=bool)
	for i, seq in enumerate(sequences):
		padded[i, : len(seq)] = x[seq]
		mask[i, : len(seq)] = True
	return padded, mask


def fit_sequence_classifier(
	net: "nn.Module",
	x: np.ndarray,
	y: np.ndarray,
	sequences: Sequence[np.ndarray],
	epochs: int,
	batch_size: int,
	learning_rate: float,
	weight_decay: float,
	pos_weight: float,
	seed: int,
) -> "nn.Module":
	"""Train a per-step sequence model on padded user sequences; loss only on real (masked) steps."""
	torch.manual_seed(seed)
	rng = np.random.default_rng(seed)
	device = resolve_device()
	net = net.to(device)
	criterion = nn.BCEWithLogitsLoss(pos_weight=torch.tensor([pos_weight], dtype=torch.float32, device=device))
	optimizer = torch.optim.AdamW(net.parameters(), lr=learning_rate, weight_decay=weight_decay)
	y = np.asarray(y, dtype=np.float32)
	for _ in range(max(1, int(epochs))):
		net.train()
		order = rng.permutation(len(sequences))
		for start in range(0, len(order), batch_size):
			batch = [sequences[i] for i in order[start:start + batch_size]]
			bx, mask = _pad_sequences(x, batch)
			by = np.zeros(mask.shape, dtype=np.float32)
			for i, seq in enumerate(batch):
				by[i, : len(seq)] = y[seq]
			mask_t = torch.as_tensor(mask, device=device)
			optimizer.zero_grad()
			logits = net(torch.as_tensor(bx, device=device))
			loss = criterion(logits[mask_t], torch.as_tensor(by, device=device)[mask_t])
			loss.backward()
			optimizer.step()
	return net.to("cpu").eval()


def predict_sequences(net: "nn.Module", x: np.ndarray, sequences: Sequence[np.ndarray], batch_size: int = 64) -> np.ndarray:
	"""Per-row probabilities from padded user sequences, restored to original row order."""
	out = np.zeros(len(x), dtype=np.float64)
	net = net.to("cpu").eval()
	with torch.no_grad():
		for start in range(0, len(sequences), batch_size):
			batch = list(sequences[start:start + batch_size])
			bx, mask = _pad_sequences(x, batch)
			probs = torch.sigmoid(net(torch.as_tensor(bx))).numpy()
			for i, seq in enumerate(batch):
				out[seq] = probs[i, mask[i]]
	return out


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
