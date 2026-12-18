"""Picklable `model.joblib` objects for the `frame_model_joblib` artifact contract (C3, ISS-068).

A frame model receives the full FEATURE_ENGINEERED batch frame (identifiers kept, label removed)
and returns fraud probabilities in input row order. It owns all model-side preprocessing, so
inference never applies a separate `preprocessor.joblib`.
"""
from typing import Any, List, Optional

import numpy as np

FRAME_MODEL_ARTIFACT_FORMAT = "frame_model_joblib"


def validate_probabilities(probs: Any, n_rows: int) -> np.ndarray:
	"""Fail fast unless `probs` has one finite value in [0, 1] per input row."""
	arr = np.asarray(probs, dtype=np.float64).reshape(-1)
	if arr.shape[0] != n_rows:
		raise ValueError(f"Mô hình trả về {arr.shape[0]} xác suất cho {n_rows} dòng dữ liệu.")
	if not np.all(np.isfinite(arr)) or np.any((arr < 0.0) | (arr > 1.0)):
		raise ValueError("Mô hình trả về xác suất không hợp lệ (NaN/Inf hoặc ngoài khoảng [0, 1]).")
	return arr


class FrameScoringModel:
	"""Base class; `history` is optional earlier context (e.g. the train split when scoring test)."""

	def predict_proba_frame(self, df: Any, history: Optional[Any] = None) -> np.ndarray:
		raise NotImplementedError


class FFNNFrameModel(FrameScoringModel):
	def __init__(
		self,
		encoder: Any,
		state_dict: dict,
		hidden_dims: List[int],
		dropout: float,
		activation: str = "relu",
		use_batch_norm: bool = True,
	) -> None:
		self.encoder = encoder
		self.state_dict = state_dict
		self.hidden_dims = list(hidden_dims)
		self.dropout = float(dropout)
		self.activation = activation
		self.use_batch_norm = use_batch_norm

	def predict_proba_frame(self, df: Any, history: Optional[Any] = None) -> np.ndarray:
		from usfds_core.services.training.models.deep import networks

		net = networks.TabularFFNN(
			self.encoder.feature_dim,
			self.hidden_dims,
			self.dropout,
			activation=getattr(self, "activation", "relu"),
			use_batch_norm=getattr(self, "use_batch_norm", True),
		)
		net.load_state_dict(self.state_dict)
		return networks.predict_proba(net, [self.encoder.transform(df)])


class CNNFrameModel(FrameScoringModel):
	"""Behavior-matrix CNN; `history` (e.g. train split) only adds earlier context rows."""

	def __init__(self, roles: Any, windows: List[str], matrix_scaler: Any, encoder: Optional[Any], state_dict: dict, net_kwargs: dict) -> None:
		self.roles = roles
		self.windows = list(windows)
		self.matrix_scaler = matrix_scaler
		self.encoder = encoder
		self.state_dict = state_dict
		self.net_kwargs = dict(net_kwargs)

	def predict_proba_frame(self, df: Any, history: Optional[Any] = None) -> np.ndarray:
		from usfds_core.services.training.models.deep import frame_features as ff
		from usfds_core.services.training.models.deep import networks

		inputs = [scale_behavior_matrix(self.matrix_scaler, ff.behavior_matrix(df, self.roles, self.windows, history=history), len(self.windows))]
		if self.encoder is not None:
			inputs.append(self.encoder.transform(df))
		net = networks.FraudCNN2D(**self.net_kwargs)
		net.load_state_dict(self.state_dict)
		return networks.predict_proba(net, inputs)


def scale_behavior_matrix(scaler: Any, raw: np.ndarray, n_windows: int) -> np.ndarray:
	"""Apply the train-fitted scaler and reshape to (N, 1, features, windows)."""
	if len(raw) == 0:
		return raw.reshape(0, 1, -1, n_windows)
	scaled = np.nan_to_num(scaler.transform(raw), nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
	return scaled.reshape(len(raw), 1, -1, n_windows)


class LSTMFrameModel(FrameScoringModel):
	"""Per-user sequence LSTM ("sequence") or feature-sequence BiLSTM fallback ("tabular")."""

	def __init__(self, mode: str, roles: Any, encoder: Any, state_dict: dict, net_kwargs: dict) -> None:
		self.mode = mode
		self.roles = roles
		self.encoder = encoder
		self.state_dict = state_dict
		self.net_kwargs = dict(net_kwargs)

	def predict_proba_frame(self, df: Any, history: Optional[Any] = None) -> np.ndarray:
		from usfds_core.services.training.models.deep import frame_features as ff
		from usfds_core.services.training.models.deep import networks

		x = self.encoder.transform(df)
		if self.mode == "sequence":
			net = networks.TransactionLSTM(self.encoder.feature_dim, **self.net_kwargs)
			net.load_state_dict(self.state_dict)
			return networks.predict_sequences(net, x, ff.user_sequences(df, self.roles))
		net = networks.TabularLSTM(self.encoder.feature_dim, **self.net_kwargs)
		net.load_state_dict(self.state_dict)
		return networks.predict_proba(net, [x])


def _stack_encoded(encoder: Any, df: Any, history: Optional[Any]) -> np.ndarray:
	parts = [encoder.transform(history)] if history is not None else []
	parts.append(encoder.transform(df))
	return np.concatenate(parts, axis=0) if len(parts) > 1 else parts[0]


class GNNTemporalFrameModel(FrameScoringModel):
	"""Transaction graph with causal intra-user edges; nodes = history (context) + scored rows."""

	def __init__(self, roles: Any, encoder: Any, max_prev_k: int, state_dict: dict, net_kwargs: dict) -> None:
		self.roles = roles
		self.encoder = encoder
		self.max_prev_k = int(max_prev_k)
		self.state_dict = state_dict
		self.net_kwargs = dict(net_kwargs)

	def predict_proba_frame(self, df: Any, history: Optional[Any] = None) -> np.ndarray:
		from usfds_core.services.training.models.deep import frame_features as ff
		from usfds_core.services.training.models.deep import networks

		if len(df) == 0:
			return np.empty(0, dtype=np.float64)
		x = _stack_encoded(self.encoder, df, history)
		edges = ff.temporal_edges(df, self.roles, self.max_prev_k, history=history)
		net = networks.TemporalGNN(in_channels=self.encoder.feature_dim, **self.net_kwargs)
		net.load_state_dict(self.state_dict)
		return networks.predict_full_batch(net, [x, edges])[len(x) - len(df):]


class GNNBipartiteFrameModel(FrameScoringModel):
	"""User <-> transaction graph; user profiles from history when given, else from the scored batch."""

	def __init__(self, roles: Any, encoder: Any, user_scaler: Any, state_dict: dict, net_kwargs: dict) -> None:
		self.roles = roles
		self.encoder = encoder
		self.user_scaler = user_scaler
		self.state_dict = state_dict
		self.net_kwargs = dict(net_kwargs)

	def predict_proba_frame(self, df: Any, history: Optional[Any] = None) -> np.ndarray:
		from usfds_core.services.training.models.deep import frame_features as ff
		from usfds_core.services.training.models.deep import networks

		if len(df) == 0:
			return np.empty(0, dtype=np.float64)
		tx_x = _stack_encoded(self.encoder, df, history)
		tx_user, user_stats, seen = ff.bipartite_graph(df, self.roles, history=history)
		user_x = scale_user_stats(self.user_scaler, user_stats, seen)
		net = networks.BipartiteGNN(user_in_dim=user_x.shape[1], tx_in_dim=self.encoder.feature_dim, **self.net_kwargs)
		net.load_state_dict(self.state_dict)
		return networks.predict_full_batch(net, [user_x, tx_x, tx_user])[len(tx_x) - len(df):]


def scale_user_stats(scaler: Any, user_stats: np.ndarray, seen: np.ndarray) -> np.ndarray:
	"""Scale user profiles with the train-fitted scaler; users without statistics stay at zero (cold start)."""
	out = np.zeros(user_stats.shape, dtype=np.float32)
	if seen.any():
		out[seen] = np.nan_to_num(scaler.transform(user_stats[seen]), nan=0.0, posinf=0.0, neginf=0.0)
	return out
