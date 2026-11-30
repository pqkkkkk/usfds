"""Deep-learning built-in trainers ported from usfds-experiments (ISS-068).

Template: load train/test FEATURE_ENGINEERED frames -> fit a `FrameScoringModel` on train only ->
score the test split exactly like Detection (no train history) -> write `model.joblib` + shared metrics.
There is no validation split: the dataset artifact is already split into train/test, so networks
train for a fixed number of epochs.
"""
from abc import abstractmethod
import logging
from typing import Any, Dict, List, Optional, Set

import joblib
import numpy as np

from usfds_core.services.training.models.base_trainer import BaseTrainer
from usfds_core.services.training.models.builtin_trainer import BuiltinModelTrainer
from usfds_core.services.training.models.deep import frame_features as ff
from usfds_core.services.training.models.deep.frame_models import (
	FRAME_MODEL_ARTIFACT_FORMAT,
	CNNFrameModel,
	FFNNFrameModel,
	FrameScoringModel,
	GNNBipartiteFrameModel,
	GNNTemporalFrameModel,
	LSTMFrameModel,
	scale_behavior_matrix,
	scale_user_stats,
	validate_probabilities,
)
from usfds_core.services.training.workspace import TrainingRunWorkspace

logger = logging.getLogger(__name__)


def resolve_pos_weight(raw: Any, y_train: np.ndarray) -> float:
	"""'auto' -> n_neg / n_pos when the imbalance ratio exceeds 2 (else 1.0); otherwise a positive float."""
	if raw is None or str(raw).strip().lower() == "auto":
		n_pos = int(np.sum(y_train == 1))
		ratio = (int(np.sum(y_train == 0)) / n_pos) if n_pos > 0 else 1.0
		return float(ratio) if ratio > 2.0 else 1.0
	value = float(raw)
	if not np.isfinite(value) or value <= 0:
		raise ValueError(f"pos_weight must be 'auto' or a positive number, got {raw!r}.")
	return value


def resolve_gnn_pos_weight(raw: Any, y_train: np.ndarray) -> Optional[float]:
	"""GNN variant from usfds-experiments: 'auto' -> sqrt(n_neg / n_pos); 'none' -> unweighted."""
	text = str(raw).strip().lower() if raw is not None else "auto"
	if text == "auto":
		n_pos = int(np.sum(y_train == 1))
		ratio = (int(np.sum(y_train == 0)) / n_pos) if n_pos > 0 else 1.0
		return float(np.sqrt(ratio))
	if text in {"none", "null"}:
		return None
	return resolve_pos_weight(raw, y_train)


def parse_int_list(raw: Any, default: List[int]) -> List[int]:
	if raw is None or raw == "":
		return list(default)
	items = raw.split(",") if isinstance(raw, str) else list(raw)
	values = [int(str(v).strip()) for v in items if str(v).strip()]
	if not values or any(v < 1 for v in values):
		raise ValueError(f"Expected a comma-separated list of positive integers, got {raw!r}.")
	return values


class DeepFrameTrainer(BaseTrainer):
	"""Base trainer for built-ins persisted as `frame_model_joblib`."""

	framework: str = "pytorch"
	artifact_format: str = FRAME_MODEL_ARTIFACT_FORMAT
	primary_artifact_filename: str = "model.joblib"
	export_artifacts: List = []

	def train(
		self,
		workspace: TrainingRunWorkspace,
		target_column: str,
		hyperparameters: Dict[str, Any],
		**kwargs,
	) -> Dict[str, Any]:
		hp = dict(hyperparameters or {})
		train_df, eval_df, target_col, eval_is_train = ff.load_train_test(workspace, target_column)
		y_train = ff.binary_labels(train_df[target_col])
		y_eval = y_train if eval_is_train else ff.binary_labels(eval_df[target_col])
		if len(np.unique(y_train)) < 2:
			raise ValueError("Tập train cần có cả nhãn 0 và 1 để huấn luyện mô hình.")

		excluded = ff.feature_exclusions(kwargs.get("non_ml_columns"), target_col)
		train_x = ff.drop_label_columns(train_df, target_col)
		eval_x = train_x if eval_is_train else ff.drop_label_columns(eval_df, target_col)

		logger.info(f"Training {self.__class__.__name__} on {len(train_x)} rows...")
		model = self.fit_frame_model(train_x, y_train, hp, excluded)
		# Evaluate exactly as Detection scores (scored batch only, no train history) so registry metrics are honest.
		y_prob = validate_probabilities(model.predict_proba_frame(eval_x), len(eval_x))

		workspace.model_dir.mkdir(parents=True, exist_ok=True)
		joblib.dump(model, workspace.model_dir / self.primary_artifact_filename)

		card_ids, card_col = BuiltinModelTrainer._extract_eval_card_ids(eval_x)
		return BuiltinModelTrainer.write_evaluation(
			workspace,
			y_eval,
			(y_prob >= 0.5).astype(int),
			y_prob,
			card_ids=card_ids,
			timestamps=BuiltinModelTrainer._extract_eval_timestamps(eval_x),
			card_column=card_col,
		)

	@abstractmethod
	def fit_frame_model(
		self,
		train_x: Any,
		y_train: np.ndarray,
		hp: Dict[str, Any],
		excluded: Set[str],
	) -> FrameScoringModel:
		"""Fit on the train frame only and return a picklable frame model."""


class FFNNTrainer(DeepFrameTrainer):
	"""Feed-forward network on tabular features (ported from usfds-experiments `ffnn`)."""

	def fit_frame_model(self, train_x: Any, y_train: np.ndarray, hp: Dict[str, Any], excluded: Set[str]) -> FrameScoringModel:
		from usfds_core.services.training.models.deep import networks

		encoder = ff.TabularEncoder(excluded, max_categories=int(hp.get("max_categories", ff.DEFAULT_MAX_CATEGORIES)))
		x_train = encoder.fit_transform(train_x)
		hidden_dims = parse_int_list(hp.get("hidden_dims"), [128, 64, 32])
		dropout = float(hp.get("dropout", 0.2))
		net = networks.fit_classifier(
			networks.TabularFFNN(encoder.feature_dim, hidden_dims, dropout),
			[x_train],
			y_train,
			epochs=int(hp.get("epochs", 15)),
			batch_size=int(hp.get("batch_size", 1024)),
			learning_rate=float(hp.get("learning_rate", 0.001)),
			weight_decay=float(hp.get("weight_decay", 1e-4)),
			pos_weight=resolve_pos_weight(hp.get("pos_weight", "auto"), y_train),
			seed=int(hp.get("random_state", 42)),
		)
		return FFNNFrameModel(encoder, networks.cpu_state_dict(net), hidden_dims, dropout)


def _as_bool(raw: Any, default: bool) -> bool:
	if raw is None:
		return default
	if isinstance(raw, str):
		return raw.strip().lower() in {"1", "true", "yes", "on"}
	return bool(raw)


class CNNTrainer(DeepFrameTrainer):
	"""2D behavior-matrix CNN with tabular fusion (ported from usfds-experiments `cnn`)."""

	def fit_frame_model(self, train_x: Any, y_train: np.ndarray, hp: Dict[str, Any], excluded: Set[str]) -> FrameScoringModel:
		from sklearn.preprocessing import StandardScaler

		from usfds_core.services.training.models.deep import networks

		roles = ff.resolve_roles(train_x.columns)
		ff.require_user_and_time(roles, "CNN")
		windows = ff.parse_windows(hp.get("windows"))
		raw = ff.behavior_matrix(train_x, roles, windows)
		matrix_scaler = StandardScaler().fit(raw)
		inputs = [scale_behavior_matrix(matrix_scaler, raw, len(windows))]

		encoder = None
		if _as_bool(hp.get("use_tabular_branch"), True):
			encoder = ff.TabularEncoder(excluded, max_categories=int(hp.get("max_categories", ff.DEFAULT_MAX_CATEGORIES)))
			inputs.append(encoder.fit_transform(train_x))
		net_kwargs = {
			"conv_channels": parse_int_list(hp.get("conv_channels"), [32, 64, 128]),
			"cnn_fc_dim": int(hp.get("cnn_fc_dim", 64)),
			"tabular_in_features": encoder.feature_dim if encoder is not None else 0,
			"tab_hidden_dim": int(hp.get("tab_hidden_dim", 32)),
			"final_fc_dim": int(hp.get("final_fc_dim", 32)),
			"dropout": float(hp.get("dropout", 0.25)),
		}
		net = networks.fit_classifier(
			networks.FraudCNN2D(**net_kwargs),
			inputs,
			y_train,
			epochs=int(hp.get("epochs", 12)),
			batch_size=int(hp.get("batch_size", 512)),
			learning_rate=float(hp.get("learning_rate", 0.001)),
			weight_decay=float(hp.get("weight_decay", 1e-4)),
			pos_weight=resolve_pos_weight(hp.get("pos_weight", "auto"), y_train),
			seed=int(hp.get("random_state", 42)),
			cosine_schedule=True,
		)
		return CNNFrameModel(roles, windows, matrix_scaler, encoder, networks.cpu_state_dict(net), net_kwargs)


class LSTMTrainer(DeepFrameTrainer):
	"""Per-user transaction-sequence LSTM, BiLSTM feature-sequence fallback without user/timestamp."""

	def fit_frame_model(self, train_x: Any, y_train: np.ndarray, hp: Dict[str, Any], excluded: Set[str]) -> FrameScoringModel:
		from usfds_core.services.training.models.deep import networks

		roles = ff.resolve_roles(train_x.columns)
		encoder = ff.TabularEncoder(excluded, max_categories=int(hp.get("max_categories", ff.DEFAULT_MAX_CATEGORIES)))
		x_train = encoder.fit_transform(train_x)
		net_kwargs = {
			"hidden_dim": int(hp.get("hidden_dim", 64)),
			"num_layers": int(hp.get("num_layers", 2)),
			"fc_dim": int(hp.get("fc_dim", 32)),
			"dropout": float(hp.get("dropout", 0.2)),
		}
		batch_size = int(hp.get("batch_size", 64))
		common = {
			"epochs": int(hp.get("epochs", 15)),
			"learning_rate": float(hp.get("learning_rate", 0.001)),
			"weight_decay": float(hp.get("weight_decay", 1e-4)),
			"pos_weight": resolve_pos_weight(hp.get("pos_weight", "auto"), y_train),
			"seed": int(hp.get("random_state", 42)),
		}
		if roles.user_col and roles.time_col:
			net = networks.fit_sequence_classifier(
				networks.TransactionLSTM(encoder.feature_dim, **net_kwargs),
				x_train,
				y_train,
				ff.user_sequences(train_x, roles),
				batch_size=batch_size,
				**common,
			)
			mode = "sequence"
		else:
			logger.info("LSTM: no user_id/timestamp columns; using tabular BiLSTM fallback.")
			net = networks.fit_classifier(
				networks.TabularLSTM(encoder.feature_dim, **net_kwargs),
				[x_train],
				y_train,
				batch_size=min(batch_size * 16, 1024),
				**common,
			)
			mode = "tabular"
		return LSTMFrameModel(mode, roles, encoder, networks.cpu_state_dict(net), net_kwargs)


class _GNNTrainer(DeepFrameTrainer):
	framework: str = "pyg"

	@staticmethod
	def _common(hp: Dict[str, Any], y_train: np.ndarray) -> Dict[str, Any]:
		return {
			"epochs": int(hp.get("epochs", 50)),
			"learning_rate": float(hp.get("learning_rate", 0.005)),
			"weight_decay": float(hp.get("weight_decay", 1e-4)),
			"pos_weight": resolve_gnn_pos_weight(hp.get("pos_weight", "auto"), y_train),
			"seed": int(hp.get("random_state", 42)),
		}


class GNNTemporalTrainer(_GNNTrainer):
	"""Transaction graph with causal intra-user edges (ported from usfds-experiments `gnn_temporal`)."""

	def fit_frame_model(self, train_x: Any, y_train: np.ndarray, hp: Dict[str, Any], excluded: Set[str]) -> FrameScoringModel:
		from usfds_core.services.training.models.deep import networks

		roles = ff.resolve_roles(train_x.columns)
		ff.require_user_and_time(roles, "GNN temporal")
		encoder = ff.TabularEncoder(excluded, max_categories=int(hp.get("max_categories", ff.DEFAULT_MAX_CATEGORIES)))
		x_train = encoder.fit_transform(train_x)
		max_prev_k = int(hp.get("max_prev_k", 2))
		edges = ff.temporal_edges(train_x, roles, max_prev_k)
		net_kwargs = {
			"arch": str(hp.get("arch", "graphsage")),
			"hidden_channels": int(hp.get("hidden_dim", 128)),
			"num_layers": int(hp.get("num_layers", 2)),
			"dropout": float(hp.get("dropout", 0.3)),
		}
		net = networks.fit_full_batch(
			networks.TemporalGNN(in_channels=encoder.feature_dim, **net_kwargs),
			[x_train, edges],
			y_train,
			**self._common(hp, y_train),
		)
		return GNNTemporalFrameModel(roles, encoder, max_prev_k, networks.cpu_state_dict(net), net_kwargs)


class GNNBipartiteTrainer(_GNNTrainer):
	"""User <-> transaction heterogeneous GNN (ported from usfds-experiments `gnn_bipartite`)."""

	def fit_frame_model(self, train_x: Any, y_train: np.ndarray, hp: Dict[str, Any], excluded: Set[str]) -> FrameScoringModel:
		from sklearn.preprocessing import StandardScaler

		from usfds_core.services.training.models.deep import networks

		roles = ff.resolve_roles(train_x.columns)
		ff.require_user_and_time(roles, "GNN bipartite")
		encoder = ff.TabularEncoder(excluded, max_categories=int(hp.get("max_categories", ff.DEFAULT_MAX_CATEGORIES)))
		tx_x = encoder.fit_transform(train_x)
		tx_user, user_stats, seen = ff.bipartite_graph(train_x, roles)
		user_scaler = StandardScaler().fit(user_stats[seen])
		user_x = scale_user_stats(user_scaler, user_stats, seen)
		net_kwargs = {
			"hidden_channels": int(hp.get("hidden_dim", 64)),
			"num_layers": int(hp.get("num_layers", 2)),
			"dropout": float(hp.get("dropout", 0.3)),
		}
		net = networks.fit_full_batch(
			networks.BipartiteGNN(user_in_dim=user_x.shape[1], tx_in_dim=encoder.feature_dim, **net_kwargs),
			[user_x, tx_x, tx_user],
			y_train,
			**self._common(hp, y_train),
		)
		return GNNBipartiteFrameModel(roles, encoder, user_scaler, networks.cpu_state_dict(net), net_kwargs)
