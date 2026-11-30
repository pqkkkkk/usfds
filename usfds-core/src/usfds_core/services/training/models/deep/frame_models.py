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

	framework: str = "pytorch"

	def predict_proba_frame(self, df: Any, history: Optional[Any] = None) -> np.ndarray:
		raise NotImplementedError


class FFNNFrameModel(FrameScoringModel):
	def __init__(self, encoder: Any, state_dict: dict, hidden_dims: List[int], dropout: float) -> None:
		self.encoder = encoder
		self.state_dict = state_dict
		self.hidden_dims = list(hidden_dims)
		self.dropout = float(dropout)

	def predict_proba_frame(self, df: Any, history: Optional[Any] = None) -> np.ndarray:
		from usfds_core.services.training.models.deep import networks

		net = networks.TabularFFNN(self.encoder.feature_dim, self.hidden_dims, self.dropout)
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
