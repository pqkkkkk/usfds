"""Deep-learning built-in trainers ported from usfds-experiments (ISS-068, ISS-077).

Template: load train/test FEATURE_ENGINEERED frames -> optional temporal-tail validation split ->
fit a `FrameScoringModel` on train_core only -> score test split exactly like Detection ->
write `model.joblib` + shared metrics (including `preprocessing_summary`).
"""
from abc import abstractmethod
import inspect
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
from usfds_core.services.training.preprocessing_builder import coerce_preprocessing_config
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


def _as_bool(raw: Any, default: bool) -> bool:
	if raw is None:
		return default
	if isinstance(raw, str):
		return raw.strip().lower() in {"1", "true", "yes", "on"}
	return bool(raw)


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
		preprocessing_config = kwargs.get("preprocessing_config")
		selected_features = kwargs.get("selected_features")
		train_df, eval_df, target_col, eval_is_train = ff.load_train_test(workspace, target_column)
		y_train = ff.binary_labels(train_df[target_col])
		y_eval = y_train if eval_is_train else ff.binary_labels(eval_df[target_col])
		if len(np.unique(y_train)) < 2:
			raise ValueError("Tập train cần có cả nhãn 0 và 1 để huấn luyện mô hình.")

		excluded = ff.feature_exclusions(kwargs.get("non_ml_columns"), target_col)
		train_x = ff.drop_label_columns(train_df, target_col)
		eval_x = train_x if eval_is_train else ff.drop_label_columns(eval_df, target_col)

		logger.info(f"Training {self.__class__.__name__} on {len(train_x)} rows...")
		sig = inspect.signature(self.fit_frame_model)
		if "preprocessing_config" in sig.parameters:
			model = self.fit_frame_model(
				train_x,
				y_train,
				hp,
				excluded,
				preprocessing_config=preprocessing_config,
				selected_features=selected_features,
			)
		else:
			model = self.fit_frame_model(train_x, y_train, hp, excluded)

		y_prob = validate_probabilities(model.predict_proba_frame(eval_x), len(eval_x))

		prep_summary = getattr(model, "_preprocessing_summary", None)
		# Strip transient summary before persisting model artifact
		if hasattr(model, "_preprocessing_summary"):
			delattr(model, "_preprocessing_summary")

		workspace.model_dir.mkdir(parents=True, exist_ok=True)
		joblib.dump(model, workspace.model_dir / self.primary_artifact_filename)

		card_ids, card_col = BuiltinModelTrainer._extract_eval_card_ids(eval_x)
		extra_metrics = {"preprocessing_summary": prep_summary} if prep_summary else None
		return BuiltinModelTrainer.write_evaluation(
			workspace,
			y_eval,
			(y_prob >= 0.5).astype(int),
			y_prob,
			card_ids=card_ids,
			timestamps=BuiltinModelTrainer._extract_eval_timestamps(eval_x),
			card_column=card_col,
			extra_metrics=extra_metrics,
		)

	@abstractmethod
	def fit_frame_model(
		self,
		train_x: Any,
		y_train: np.ndarray,
		hp: Dict[str, Any],
		excluded: Set[str],
		preprocessing_config: Optional[Dict[str, Any]] = None,
		selected_features: Optional[List[str]] = None,
	) -> FrameScoringModel:
		"""Fit on the train frame only and return a picklable frame model."""


class FFNNTrainer(DeepFrameTrainer):
	"""Feed-forward network on tabular features (supports 5-group preprocessing & resampling)."""

	def fit_frame_model(
		self,
		train_x: Any,
		y_train: np.ndarray,
		hp: Dict[str, Any],
		excluded: Set[str],
		preprocessing_config: Optional[Dict[str, Any]] = None,
		selected_features: Optional[List[str]] = None,
	) -> FrameScoringModel:
		from usfds_core.services.training.models.deep import networks

		cfg = coerce_preprocessing_config(preprocessing_config, default_raw={"scaler": "standard"})
		max_cat = int(hp.get("max_categories", cfg.max_categories or ff.DEFAULT_MAX_CATEGORIES))
		roles = ff.resolve_roles(train_x.columns)
		val_ratio = float(cfg.validation.val_ratio or 0.0)
		patience = cfg.validation.early_stopping_patience
		train_core, y_core, val_x, y_val = ff.split_train_val_frames(
			train_x, y_train, roles, val_ratio if patience is not None else 0.0
		)

		encoder = ff.TabularEncoder(
			excluded,
			max_categories=max_cat,
			preprocessing_config=cfg,
			selected_features=selected_features,
		)
		x_train, y_train_fit = encoder.fit_resample_transform(train_core, y_core)
		x_val = encoder.transform(val_x) if val_x is not None else None
		hidden_dims = parse_int_list(hp.get("hidden_dims"), [128, 64, 32])
		dropout = float(hp.get("dropout", 0.2))
		activation = str(hp.get("activation", "relu"))
		use_batch_norm = _as_bool(hp.get("use_batch_norm"), True)
		net = networks.fit_classifier(
			networks.TabularFFNN(encoder.feature_dim, hidden_dims, dropout, activation=activation, use_batch_norm=use_batch_norm),
			[x_train],
			y_train_fit,
			epochs=int(hp.get("epochs", 15)),
			batch_size=int(hp.get("batch_size", 1024)),
			learning_rate=float(hp.get("learning_rate", 0.001)),
			weight_decay=float(hp.get("weight_decay", 1e-4)),
			pos_weight=resolve_pos_weight(hp.get("pos_weight", "auto"), y_train_fit),
			seed=int(hp.get("random_state", 42)),
			optimizer_name=str(hp.get("optimizer", "adamw")),
			val_inputs=[x_val] if x_val is not None else None,
			val_y=y_val,
			early_stopping_patience=patience,
		)
		model = FFNNFrameModel(
			encoder,
			networks.cpu_state_dict(net),
			hidden_dims,
			dropout,
			activation=activation,
			use_batch_norm=use_batch_norm,
		)
		summary = dict(encoder.summary_)
		summary["selected_features"] = list(selected_features) if selected_features else None
		summary["val_ratio"] = val_ratio
		summary["val_rows"] = int(len(val_x)) if val_x is not None else 0
		summary["early_stopping_used"] = bool(getattr(net, "_used_early_stopping", False))
		model._preprocessing_summary = summary  # type: ignore[attr-defined]
		return model


class CNNTrainer(DeepFrameTrainer):
	"""2D behavior-matrix CNN with tabular fusion."""

	def fit_frame_model(
		self,
		train_x: Any,
		y_train: np.ndarray,
		hp: Dict[str, Any],
		excluded: Set[str],
		preprocessing_config: Optional[Dict[str, Any]] = None,
		selected_features: Optional[List[str]] = None,
	) -> FrameScoringModel:
		from sklearn.preprocessing import StandardScaler

		from usfds_core.services.training.models.deep import networks

		cfg = coerce_preprocessing_config(preprocessing_config, default_raw={"scaler": "standard"})
		if str(cfg.resampling.method or "none").strip().lower() != "none":
			raise ValueError("Mô hình CNN không hỗ trợ Resampling; hãy dùng pos_weight.")
		max_cat = int(hp.get("max_categories", cfg.max_categories or ff.DEFAULT_MAX_CATEGORIES))
		roles = ff.resolve_roles(train_x.columns)
		ff.require_user_and_time(roles, "CNN")

		val_ratio = float(cfg.validation.val_ratio or 0.0)
		patience = cfg.validation.early_stopping_patience
		train_core, y_core, val_x, y_val = ff.split_train_val_frames(
			train_x, y_train, roles, val_ratio if patience is not None else 0.0
		)

		windows = ff.parse_windows(hp.get("windows"))
		raw = ff.behavior_matrix(train_core, roles, windows)
		matrix_scaler = StandardScaler().fit(raw)
		inputs = [scale_behavior_matrix(matrix_scaler, raw, len(windows))]
		val_inputs: Optional[List[np.ndarray]] = None
		if val_x is not None:
			raw_val = ff.behavior_matrix(val_x, roles, windows, history=train_core)
			val_inputs = [scale_behavior_matrix(matrix_scaler, raw_val, len(windows))]

		encoder = None
		if _as_bool(hp.get("use_tabular_branch"), True):
			encoder = ff.TabularEncoder(
				excluded,
				max_categories=max_cat,
				preprocessing_config=cfg,
				selected_features=selected_features,
			)
			inputs.append(encoder.fit_transform(train_core, y_train=y_core))
			if val_inputs is not None and val_x is not None:
				val_inputs.append(encoder.transform(val_x))

		activation = str(hp.get("activation", "relu"))
		net_kwargs = {
			"conv_channels": parse_int_list(hp.get("conv_channels"), [32, 64, 128]),
			"cnn_fc_dim": int(hp.get("cnn_fc_dim", 64)),
			"tabular_in_features": encoder.feature_dim if encoder is not None else 0,
			"tab_hidden_dim": int(hp.get("tab_hidden_dim", 32)),
			"final_fc_dim": int(hp.get("final_fc_dim", 32)),
			"dropout": float(hp.get("dropout", 0.25)),
			"activation": activation,
		}
		net = networks.fit_classifier(
			networks.FraudCNN2D(**net_kwargs),
			inputs,
			y_core,
			epochs=int(hp.get("epochs", 12)),
			batch_size=int(hp.get("batch_size", 512)),
			learning_rate=float(hp.get("learning_rate", 0.001)),
			weight_decay=float(hp.get("weight_decay", 1e-4)),
			pos_weight=resolve_pos_weight(hp.get("pos_weight", "auto"), y_core),
			seed=int(hp.get("random_state", 42)),
			cosine_schedule=True,
			optimizer_name=str(hp.get("optimizer", "adamw")),
			val_inputs=val_inputs,
			val_y=y_val,
			early_stopping_patience=patience,
		)
		model = CNNFrameModel(roles, windows, matrix_scaler, encoder, networks.cpu_state_dict(net), net_kwargs)
		summary = dict(encoder.summary_) if encoder is not None else {"resampling_applied": "none"}
		summary["selected_features"] = list(selected_features) if selected_features else None
		summary["val_ratio"] = val_ratio
		summary["val_rows"] = int(len(val_x)) if val_x is not None else 0
		summary["early_stopping_used"] = bool(getattr(net, "_used_early_stopping", False))
		model._preprocessing_summary = summary  # type: ignore[attr-defined]
		return model


class LSTMTrainer(DeepFrameTrainer):
	"""Per-user transaction-sequence LSTM, BiLSTM feature-sequence fallback without user/timestamp."""

	def fit_frame_model(
		self,
		train_x: Any,
		y_train: np.ndarray,
		hp: Dict[str, Any],
		excluded: Set[str],
		preprocessing_config: Optional[Dict[str, Any]] = None,
		selected_features: Optional[List[str]] = None,
	) -> FrameScoringModel:
		from usfds_core.services.training.models.deep import networks

		cfg = coerce_preprocessing_config(preprocessing_config, default_raw={"scaler": "standard"})
		if str(cfg.resampling.method or "none").strip().lower() != "none":
			raise ValueError("Mô hình LSTM không hỗ trợ Resampling; hãy dùng pos_weight.")
		max_cat = int(hp.get("max_categories", cfg.max_categories or ff.DEFAULT_MAX_CATEGORIES))
		roles = ff.resolve_roles(train_x.columns)

		val_ratio = float(cfg.validation.val_ratio or 0.0)
		patience = cfg.validation.early_stopping_patience
		train_core, y_core, val_x, y_val = ff.split_train_val_frames(
			train_x, y_train, roles, val_ratio if patience is not None else 0.0
		)

		encoder = ff.TabularEncoder(
			excluded,
			max_categories=max_cat,
			preprocessing_config=cfg,
			selected_features=selected_features,
		)
		x_train = encoder.fit_transform(train_core, y_train=y_core)
		x_val = encoder.transform(val_x) if val_x is not None else None
		net_kwargs = {
			"hidden_dim": int(hp.get("hidden_dim", 64)),
			"num_layers": int(hp.get("num_layers", 2)),
			"fc_dim": int(hp.get("fc_dim", 32)),
			"dropout": float(hp.get("dropout", 0.2)),
			"bidirectional": _as_bool(hp.get("bidirectional"), False),
			"activation": str(hp.get("activation", "relu")),
		}
		batch_size = int(hp.get("batch_size", 64))
		common = {
			"epochs": int(hp.get("epochs", 15)),
			"learning_rate": float(hp.get("learning_rate", 0.001)),
			"weight_decay": float(hp.get("weight_decay", 1e-4)),
			"pos_weight": resolve_pos_weight(hp.get("pos_weight", "auto"), y_core),
			"seed": int(hp.get("random_state", 42)),
			"optimizer_name": str(hp.get("optimizer", "adamw")),
		}
		if roles.user_col and roles.time_col:
			net = networks.fit_sequence_classifier(
				networks.TransactionLSTM(encoder.feature_dim, **net_kwargs),
				x_train,
				y_core,
				ff.user_sequences(train_core, roles),
				batch_size=batch_size,
				val_x=x_val,
				val_y=y_val,
				val_sequences=ff.user_sequences(val_x, roles) if val_x is not None else None,
				early_stopping_patience=patience,
				**common,
			)
			mode = "sequence"
		else:
			logger.info("LSTM: no user_id/timestamp columns; using tabular BiLSTM fallback.")
			net = networks.fit_classifier(
				networks.TabularLSTM(encoder.feature_dim, **net_kwargs),
				[x_train],
				y_core,
				batch_size=min(batch_size * 16, 1024),
				val_inputs=[x_val] if x_val is not None else None,
				val_y=y_val,
				early_stopping_patience=patience,
				**common,
			)
			mode = "tabular"
		model = LSTMFrameModel(mode, roles, encoder, networks.cpu_state_dict(net), net_kwargs)
		summary = dict(encoder.summary_)
		summary["selected_features"] = list(selected_features) if selected_features else None
		summary["val_ratio"] = val_ratio
		summary["val_rows"] = int(len(val_x)) if val_x is not None else 0
		summary["early_stopping_used"] = bool(getattr(net, "_used_early_stopping", False))
		model._preprocessing_summary = summary  # type: ignore[attr-defined]
		return model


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
			"optimizer_name": str(hp.get("optimizer", "adamw")),
		}


class GNNTemporalTrainer(_GNNTrainer):
	"""Transaction graph with causal intra-user edges."""

	def fit_frame_model(
		self,
		train_x: Any,
		y_train: np.ndarray,
		hp: Dict[str, Any],
		excluded: Set[str],
		preprocessing_config: Optional[Dict[str, Any]] = None,
		selected_features: Optional[List[str]] = None,
	) -> FrameScoringModel:
		from usfds_core.services.training.models.deep import networks

		cfg = coerce_preprocessing_config(preprocessing_config, default_raw={"scaler": "standard"})
		if str(cfg.resampling.method or "none").strip().lower() != "none":
			raise ValueError("Mô hình GNN không hỗ trợ Resampling; hãy dùng pos_weight.")
		max_cat = int(hp.get("max_categories", cfg.max_categories or ff.DEFAULT_MAX_CATEGORIES))
		roles = ff.resolve_roles(train_x.columns)
		ff.require_user_and_time(roles, "GNN temporal")

		val_ratio = float(cfg.validation.val_ratio or 0.0)
		patience = cfg.validation.early_stopping_patience
		train_core, y_core, val_x, y_val = ff.split_train_val_frames(
			train_x, y_train, roles, val_ratio if patience is not None else 0.0
		)

		encoder = ff.TabularEncoder(
			excluded,
			max_categories=max_cat,
			preprocessing_config=cfg,
			selected_features=selected_features,
		)
		x_train = encoder.fit_transform(train_core, y_train=y_core)
		max_prev_k = int(hp.get("max_prev_k", 2))
		edges = ff.temporal_edges(train_core, roles, max_prev_k)

		val_inputs = None
		if val_x is not None:
			x_all = np.concatenate([x_train, encoder.transform(val_x)], axis=0)
			edges_all = ff.temporal_edges(val_x, roles, max_prev_k, history=train_core)
			val_inputs = [x_all, edges_all]

		net_kwargs = {
			"arch": str(hp.get("arch", "graphsage")),
			"hidden_channels": int(hp.get("hidden_dim", 128)),
			"num_layers": int(hp.get("num_layers", 2)),
			"dropout": float(hp.get("dropout", 0.3)),
			"heads": int(hp.get("heads", 2)),
			"aggr": str(hp.get("aggr", "mean")),
			"activation": str(hp.get("activation", "relu")),
		}
		net = networks.fit_full_batch(
			networks.TemporalGNN(in_channels=encoder.feature_dim, **net_kwargs),
			[x_train, edges],
			y_core,
			val_inputs=val_inputs,
			val_y=y_val,
			early_stopping_patience=patience,
			**self._common(hp, y_core),
		)
		model = GNNTemporalFrameModel(roles, encoder, max_prev_k, networks.cpu_state_dict(net), net_kwargs)
		summary = dict(encoder.summary_)
		summary["selected_features"] = list(selected_features) if selected_features else None
		summary["val_ratio"] = val_ratio
		summary["val_rows"] = int(len(val_x)) if val_x is not None else 0
		summary["early_stopping_used"] = bool(getattr(net, "_used_early_stopping", False))
		model._preprocessing_summary = summary  # type: ignore[attr-defined]
		return model


class GNNBipartiteTrainer(_GNNTrainer):
	"""User <-> transaction heterogeneous GNN."""

	def fit_frame_model(
		self,
		train_x: Any,
		y_train: np.ndarray,
		hp: Dict[str, Any],
		excluded: Set[str],
		preprocessing_config: Optional[Dict[str, Any]] = None,
		selected_features: Optional[List[str]] = None,
	) -> FrameScoringModel:
		from sklearn.preprocessing import StandardScaler

		from usfds_core.services.training.models.deep import networks

		cfg = coerce_preprocessing_config(preprocessing_config, default_raw={"scaler": "standard"})
		if str(cfg.resampling.method or "none").strip().lower() != "none":
			raise ValueError("Mô hình GNN không hỗ trợ Resampling; hãy dùng pos_weight.")
		max_cat = int(hp.get("max_categories", cfg.max_categories or ff.DEFAULT_MAX_CATEGORIES))
		roles = ff.resolve_roles(train_x.columns)
		ff.require_user_and_time(roles, "GNN bipartite")

		val_ratio = float(cfg.validation.val_ratio or 0.0)
		patience = cfg.validation.early_stopping_patience
		train_core, y_core, val_x, y_val = ff.split_train_val_frames(
			train_x, y_train, roles, val_ratio if patience is not None else 0.0
		)

		encoder = ff.TabularEncoder(
			excluded,
			max_categories=max_cat,
			preprocessing_config=cfg,
			selected_features=selected_features,
		)
		tx_x = encoder.fit_transform(train_core, y_train=y_core)
		tx_user, user_stats, seen = ff.bipartite_graph(train_core, roles)
		user_scaler = StandardScaler().fit(user_stats[seen])
		user_x = scale_user_stats(user_scaler, user_stats, seen)

		val_inputs = None
		if val_x is not None:
			tx_all = np.concatenate([tx_x, encoder.transform(val_x)], axis=0)
			tx_user_all, u_stats_all, seen_all = ff.bipartite_graph(val_x, roles, history=train_core)
			user_x_all = scale_user_stats(user_scaler, u_stats_all, seen_all)
			val_inputs = [user_x_all, tx_all, tx_user_all]

		net_kwargs = {
			"hidden_channels": int(hp.get("hidden_dim", 64)),
			"num_layers": int(hp.get("num_layers", 2)),
			"dropout": float(hp.get("dropout", 0.3)),
			"aggr": str(hp.get("aggr", "mean")),
			"activation": str(hp.get("activation", "relu")),
		}
		net = networks.fit_full_batch(
			networks.BipartiteGNN(user_in_dim=user_x.shape[1], tx_in_dim=encoder.feature_dim, **net_kwargs),
			[user_x, tx_x, tx_user],
			y_core,
			val_inputs=val_inputs,
			val_y=y_val,
			early_stopping_patience=patience,
			**self._common(hp, y_core),
		)
		model = GNNBipartiteFrameModel(roles, encoder, user_scaler, networks.cpu_state_dict(net), net_kwargs)
		summary = dict(encoder.summary_)
		summary["selected_features"] = list(selected_features) if selected_features else None
		summary["val_ratio"] = val_ratio
		summary["val_rows"] = int(len(val_x)) if val_x is not None else 0
		summary["early_stopping_used"] = bool(getattr(net, "_used_early_stopping", False))
		model._preprocessing_summary = summary  # type: ignore[attr-defined]
		return model
