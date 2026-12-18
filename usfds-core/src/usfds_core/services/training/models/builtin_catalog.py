"""Single source of truth for system built-in models (P-02, ISS-068, ISS-077).

Seeding, `ModelTrainerFactory`, `register_builtin_model`, capability resolution, and compute routing
all read this catalog. Trainer classes are referenced as "module:Class" strings and imported lazily
so that importing the catalog never pulls in heavy optional frameworks (torch, torch_geometric).
"""
from dataclasses import dataclass, field
import importlib
from typing import Any, Dict, Optional, Tuple
from uuid import UUID


@dataclass(frozen=True, eq=False)
class BuiltinModelSpec:
	model_id: UUID
	model_name: str
	trainer_ref: str
	display_name: str
	description: str
	framework: str
	aliases: Tuple[str, ...] = ()
	required_roles: Tuple[str, ...] = ()
	default_hyperparameters: Dict[str, Any] = field(default_factory=dict)
	hyperparameter_schema: Dict[str, Any] = field(default_factory=dict)
	training_capabilities: Dict[str, Any] = field(default_factory=dict)
	default_preprocessing_config: Dict[str, Any] = field(default_factory=dict)

	def load_trainer_class(self) -> type:
		module_name, _, class_name = self.trainer_ref.partition(":")
		return getattr(importlib.import_module(module_name), class_name)


def _schema(**properties: Dict[str, Any]) -> Dict[str, Any]:
	return {"type": "object", "properties": properties}


_INT = "integer"
_NUM = "number"
_BOOL = "boolean"
_STR = "string"
_DEEP_TRAINERS = "usfds_core.services.training.models.deep.trainers"

_SEQ_GRAPH_RESAMPLING_REASON = (
	"Mô hình chuỗi/hành vi/đồ thị cần giữ nguyên thứ tự thời gian và cấu trúc cạnh giữa các giao dịch; "
	"hãy dùng tham số pos_weight để xử lý lệch lớp."
)
_RF_EARLY_STOPPING_REASON = "Random Forest huấn luyện các cây độc lập song song, không dùng vòng lặp epoch/boosting."

_TABULAR_TREE_DEFAULT_PREP: Dict[str, Any] = {
	"imputation": {"numeric_strategy": "median", "numeric_fill_value": 0.0, "categorical_strategy": "most_frequent", "categorical_fill_value": "missing"},
	"outlier_clipping": {"enabled": False, "lower_percentile": 0.01, "upper_percentile": 0.99},
	"scaler": "none",
	"categorical_encoder": "one_hot",
	"max_categories": 32,
	"dim_reduction": {"method": "none", "n_components": 10, "k_features": 15},
	"resampling": {"method": "none", "sampling_strategy": "auto", "random_state": 42},
	"validation": {"val_ratio": 0.0, "early_stopping_patience": None},
}

_DEEP_DEFAULT_PREP: Dict[str, Any] = {
	**_TABULAR_TREE_DEFAULT_PREP,
	"scaler": "standard",
}

_DEEP_COMMON_DEFAULTS: Dict[str, Any] = {
	"pos_weight": "auto",
	"max_categories": 32,
	"random_state": 42,
	"activation": "relu",
	"optimizer": "adamw",
}
_DEEP_COMMON_SCHEMA: Dict[str, Dict[str, Any]] = {
	"pos_weight": {"type": _STR, "default": "auto", "ui_group": "basic", "description": "'auto' = n_neg/n_pos khi lệch lớp > 2, hoặc một số dương."},
	"max_categories": {"type": _INT, "default": 32, "minimum": 2, "ui_group": "advanced"},
	"random_state": {"type": _INT, "default": 42, "ui_group": "basic"},
	"activation": {"type": _STR, "default": "relu", "enum": ["relu", "gelu", "leaky_relu"], "ui_group": "advanced"},
	"optimizer": {"type": _STR, "default": "adamw", "enum": ["adamw", "adam"], "ui_group": "advanced"},
}
_GNN_COMMON_SCHEMA: Dict[str, Dict[str, Any]] = {
	**_DEEP_COMMON_SCHEMA,
	"pos_weight": {"type": _STR, "default": "auto", "ui_group": "basic", "description": "'auto' = sqrt(n_neg/n_pos), 'none', hoặc một số dương."},
}

BUILTIN_MODEL_CATALOG: Tuple[BuiltinModelSpec, ...] = (
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000001"),
		model_name="random_forest",
		aliases=("rf", "randomforest"),
		trainer_ref="usfds_core.services.training.models.builtin_trainer:RandomForestTrainer",
		display_name="Random Forest Classifier",
		description="Built-in Random Forest classifier with automated tabular preprocessing.",
		framework="scikit-learn",
		default_hyperparameters={
			"n_estimators": 100,
			"max_depth": 10,
			"class_weight": "none",
			"random_state": 42,
			"min_samples_split": 2,
			"min_samples_leaf": 1,
			"max_features": "sqrt",
			"criterion": "gini",
			"bootstrap": True,
		},
		hyperparameter_schema=_schema(
			n_estimators={"type": _INT, "default": 100, "minimum": 1, "ui_group": "basic"},
			max_depth={"type": _INT, "default": 10, "minimum": 1, "ui_group": "basic"},
			class_weight={
				"type": _STR, "default": "none", "enum": ["none", "auto", "balanced"], "ui_group": "basic",
				"description": "'auto' = 'balanced' khi n_neg/n_pos > 2.",
			},
			random_state={"type": _INT, "default": 42, "ui_group": "basic"},
			min_samples_split={"type": _INT, "default": 2, "minimum": 2, "ui_group": "advanced"},
			min_samples_leaf={"type": _INT, "default": 1, "minimum": 1, "ui_group": "advanced"},
			max_features={"type": _STR, "default": "sqrt", "enum": ["sqrt", "log2", "none"], "ui_group": "advanced"},
			criterion={"type": _STR, "default": "gini", "enum": ["gini", "entropy", "log_loss"], "ui_group": "advanced"},
			bootstrap={"type": _BOOL, "default": True, "enum": [True, False], "ui_group": "advanced"},
		),
		training_capabilities={
			"supports_builtin_preprocessing": True,
			"supports_resampling": True,
			"supports_early_stopping": False,
			"resampling_disabled_reason": None,
			"early_stopping_disabled_reason": _RF_EARLY_STOPPING_REASON,
		},
		default_preprocessing_config=dict(_TABULAR_TREE_DEFAULT_PREP),
	),
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000002"),
		model_name="xgboost",
		aliases=("xgb",),
		trainer_ref="usfds_core.services.training.models.builtin_trainer:XGBoostTrainer",
		display_name="XGBoost Classifier",
		description="Built-in XGBoost gradient boosting classifier with automated tabular preprocessing.",
		framework="xgboost",
		default_hyperparameters={
			"n_estimators": 100,
			"max_depth": 6,
			"learning_rate": 0.1,
			"scale_pos_weight": "1",
			"random_state": 42,
			"subsample": 1.0,
			"colsample_bytree": 1.0,
			"min_child_weight": 1.0,
			"gamma": 0.0,
			"reg_alpha": 0.0,
			"reg_lambda": 1.0,
			"max_delta_step": 0.0,
		},
		hyperparameter_schema=_schema(
			n_estimators={"type": _INT, "default": 100, "minimum": 1, "ui_group": "basic"},
			max_depth={"type": _INT, "default": 6, "minimum": 1, "ui_group": "basic"},
			learning_rate={"type": _NUM, "default": 0.1, "minimum": 0.0001, "ui_group": "basic"},
			scale_pos_weight={
				"type": _STR, "default": "1", "ui_group": "basic",
				"description": "'auto' = n_neg/n_pos của tập train, hoặc một số dương.",
			},
			random_state={"type": _INT, "default": 42, "ui_group": "basic"},
			subsample={"type": _NUM, "default": 1.0, "minimum": 0.1, "maximum": 1.0, "ui_group": "advanced"},
			colsample_bytree={"type": _NUM, "default": 1.0, "minimum": 0.1, "maximum": 1.0, "ui_group": "advanced"},
			min_child_weight={"type": _NUM, "default": 1.0, "minimum": 0.0, "ui_group": "advanced"},
			gamma={"type": _NUM, "default": 0.0, "minimum": 0.0, "ui_group": "advanced"},
			reg_alpha={"type": _NUM, "default": 0.0, "minimum": 0.0, "ui_group": "advanced"},
			reg_lambda={"type": _NUM, "default": 1.0, "minimum": 0.0, "ui_group": "advanced"},
			max_delta_step={"type": _NUM, "default": 0.0, "minimum": 0.0, "ui_group": "advanced"},
		),
		training_capabilities={
			"supports_builtin_preprocessing": True,
			"supports_resampling": True,
			"supports_early_stopping": True,
			"resampling_disabled_reason": None,
		},
		default_preprocessing_config=dict(_TABULAR_TREE_DEFAULT_PREP),
	),
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000003"),
		model_name="ffnn",
		trainer_ref=f"{_DEEP_TRAINERS}:FFNNTrainer",
		display_name="Feed-Forward Neural Network (FFNN)",
		description="Built-in PyTorch MLP on tabular features (configurable imputation, scaling, encoding & resampling). Requires torch.",
		framework="pytorch",
		default_hyperparameters={
			"hidden_dims": "128,64,32", "epochs": 15, "batch_size": 1024, "learning_rate": 0.001,
			"weight_decay": 0.0001, "dropout": 0.2, "use_batch_norm": True, **_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			hidden_dims={"type": _STR, "default": "128,64,32", "ui_group": "basic", "description": "Số neuron mỗi lớp ẩn, cách nhau bởi dấu phẩy."},
			epochs={"type": _INT, "default": 15, "minimum": 1, "ui_group": "basic"},
			batch_size={"type": _INT, "default": 1024, "minimum": 1, "ui_group": "basic"},
			learning_rate={"type": _NUM, "default": 0.001, "minimum": 0.000001, "ui_group": "basic"},
			dropout={"type": _NUM, "default": 0.2, "minimum": 0.0, "maximum": 0.9, "ui_group": "basic"},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0, "ui_group": "advanced"},
			use_batch_norm={"type": _BOOL, "default": True, "enum": [True, False], "ui_group": "advanced"},
			**_DEEP_COMMON_SCHEMA,
		),
		training_capabilities={
			"supports_builtin_preprocessing": True,
			"supports_resampling": True,
			"supports_early_stopping": True,
			"resampling_disabled_reason": None,
		},
		default_preprocessing_config=dict(_DEEP_DEFAULT_PREP),
	),
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000004"),
		model_name="cnn",
		trainer_ref=f"{_DEEP_TRAINERS}:CNNTrainer",
		display_name="Behavioral 2D CNN",
		description=(
			"Built-in PyTorch 2D CNN over per-user rolling behavior windows (1d..90d) fused with tabular features. "
			"Requires user_id + timestamp; scoring uses history inside the scored batch only. Requires torch."
		),
		framework="pytorch",
		required_roles=("user_id", "timestamp"),
		default_hyperparameters={
			"windows": "1d,2d,3d,7d,14d,30d,60d,90d", "epochs": 12, "batch_size": 512, "learning_rate": 0.001,
			"weight_decay": 0.0001, "dropout": 0.25, "use_tabular_branch": True,
			"conv_channels": "32,64,128", "cnn_fc_dim": 64, "tab_hidden_dim": 32, "final_fc_dim": 32,
			**_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			windows={"type": _STR, "default": "1d,2d,3d,7d,14d,30d,60d,90d", "ui_group": "basic", "description": "Cửa sổ hành vi, dạng <N>d hoặc <N>h, cách nhau bởi dấu phẩy."},
			epochs={"type": _INT, "default": 12, "minimum": 1, "ui_group": "basic"},
			batch_size={"type": _INT, "default": 512, "minimum": 2, "ui_group": "basic"},
			learning_rate={"type": _NUM, "default": 0.001, "minimum": 0.000001, "ui_group": "basic"},
			dropout={"type": _NUM, "default": 0.25, "minimum": 0.0, "maximum": 0.9, "ui_group": "basic"},
			use_tabular_branch={"type": _BOOL, "default": True, "enum": [True, False], "ui_group": "basic"},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0, "ui_group": "advanced"},
			conv_channels={"type": _STR, "default": "32,64,128", "ui_group": "advanced", "description": "3 số kênh Conv2d, cách nhau bởi dấu phẩy."},
			cnn_fc_dim={"type": _INT, "default": 64, "minimum": 4, "ui_group": "advanced"},
			tab_hidden_dim={"type": _INT, "default": 32, "minimum": 4, "ui_group": "advanced"},
			final_fc_dim={"type": _INT, "default": 32, "minimum": 4, "ui_group": "advanced"},
			**_DEEP_COMMON_SCHEMA,
		),
		training_capabilities={
			"supports_builtin_preprocessing": True,
			"supports_resampling": False,
			"supports_early_stopping": True,
			"resampling_disabled_reason": _SEQ_GRAPH_RESAMPLING_REASON,
		},
		default_preprocessing_config=dict(_DEEP_DEFAULT_PREP),
	),
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000005"),
		model_name="lstm",
		trainer_ref=f"{_DEEP_TRAINERS}:LSTMTrainer",
		display_name="Transaction-Sequence LSTM",
		description=(
			"Built-in PyTorch LSTM over each user's chronological transactions (falls back to a tabular BiLSTM "
			"without user_id/timestamp). Scoring uses sequences inside the scored batch only. Requires torch."
		),
		framework="pytorch",
		default_hyperparameters={
			"hidden_dim": 64, "num_layers": 2, "fc_dim": 32, "epochs": 15, "batch_size": 64,
			"learning_rate": 0.001, "weight_decay": 0.0001, "dropout": 0.2, "bidirectional": False, **_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			hidden_dim={"type": _INT, "default": 64, "minimum": 1, "ui_group": "basic"},
			num_layers={"type": _INT, "default": 2, "minimum": 1, "ui_group": "basic"},
			fc_dim={"type": _INT, "default": 32, "minimum": 1, "ui_group": "advanced"},
			epochs={"type": _INT, "default": 15, "minimum": 1, "ui_group": "basic"},
			batch_size={"type": _INT, "default": 64, "minimum": 1, "ui_group": "basic"},
			learning_rate={"type": _NUM, "default": 0.001, "minimum": 0.000001, "ui_group": "basic"},
			dropout={"type": _NUM, "default": 0.2, "minimum": 0.0, "maximum": 0.9, "ui_group": "basic"},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0, "ui_group": "advanced"},
			bidirectional={"type": _BOOL, "default": False, "enum": [True, False], "ui_group": "advanced"},
			**_DEEP_COMMON_SCHEMA,
		),
		training_capabilities={
			"supports_builtin_preprocessing": True,
			"supports_resampling": False,
			"supports_early_stopping": True,
			"resampling_disabled_reason": _SEQ_GRAPH_RESAMPLING_REASON,
		},
		default_preprocessing_config=dict(_DEEP_DEFAULT_PREP),
	),
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000006"),
		model_name="gnn_temporal",
		trainer_ref=f"{_DEEP_TRAINERS}:GNNTemporalTrainer",
		display_name="Temporal Transaction GNN",
		description=(
			"Built-in PyTorch Geometric GNN (GraphSAGE / GAT / GCN) over a graph linking each transaction to the "
			"same user's previous ones. Requires user_id + timestamp; scoring uses the scored batch only. "
			"Requires torch-geometric."
		),
		framework="pyg",
		required_roles=("user_id", "timestamp"),
		default_hyperparameters={
			"arch": "graphsage", "hidden_dim": 128, "num_layers": 2, "dropout": 0.3, "epochs": 50,
			"learning_rate": 0.005, "weight_decay": 0.0001, "max_prev_k": 2, "heads": 2, "aggr": "mean",
			**_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			arch={"type": _STR, "default": "graphsage", "enum": ["graphsage", "gat", "gcn"], "ui_group": "basic"},
			hidden_dim={"type": _INT, "default": 128, "minimum": 1, "ui_group": "basic"},
			num_layers={"type": _INT, "default": 2, "minimum": 1, "ui_group": "basic"},
			dropout={"type": _NUM, "default": 0.3, "minimum": 0.0, "maximum": 0.9, "ui_group": "basic"},
			epochs={"type": _INT, "default": 50, "minimum": 1, "ui_group": "basic"},
			learning_rate={"type": _NUM, "default": 0.005, "minimum": 0.000001, "ui_group": "basic"},
			max_prev_k={"type": _INT, "default": 2, "minimum": 1, "ui_group": "basic"},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0, "ui_group": "advanced"},
			heads={"type": _INT, "default": 2, "minimum": 1, "ui_group": "advanced", "description": "Số attention heads (chỉ dùng khi arch = gat)."},
			aggr={"type": _STR, "default": "mean", "enum": ["mean", "max", "add"], "ui_group": "advanced", "description": "Phép tổng hợp láng giềng (GraphSAGE)."},
			**_GNN_COMMON_SCHEMA,
		),
		training_capabilities={
			"supports_builtin_preprocessing": True,
			"supports_resampling": False,
			"supports_early_stopping": True,
			"resampling_disabled_reason": _SEQ_GRAPH_RESAMPLING_REASON,
		},
		default_preprocessing_config=dict(_DEEP_DEFAULT_PREP),
	),
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000007"),
		model_name="gnn_bipartite",
		trainer_ref=f"{_DEEP_TRAINERS}:GNNBipartiteTrainer",
		display_name="User-Transaction Bipartite GNN",
		description=(
			"Built-in PyTorch Geometric heterogeneous GraphSAGE over a user <-> transaction graph with user amount "
			"profiles. Requires user_id + timestamp; scoring uses the scored batch only. Requires torch-geometric."
		),
		framework="pyg",
		required_roles=("user_id", "timestamp"),
		default_hyperparameters={
			"hidden_dim": 64, "num_layers": 2, "dropout": 0.3, "epochs": 50,
			"learning_rate": 0.005, "weight_decay": 0.0001, "aggr": "mean", **_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			hidden_dim={"type": _INT, "default": 64, "minimum": 1, "ui_group": "basic"},
			num_layers={"type": _INT, "default": 2, "minimum": 1, "ui_group": "basic"},
			dropout={"type": _NUM, "default": 0.3, "minimum": 0.0, "maximum": 0.9, "ui_group": "basic"},
			epochs={"type": _INT, "default": 50, "minimum": 1, "ui_group": "basic"},
			learning_rate={"type": _NUM, "default": 0.005, "minimum": 0.000001, "ui_group": "basic"},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0, "ui_group": "advanced"},
			aggr={"type": _STR, "default": "mean", "enum": ["mean", "max", "add"], "ui_group": "advanced"},
			**_GNN_COMMON_SCHEMA,
		),
		training_capabilities={
			"supports_builtin_preprocessing": True,
			"supports_resampling": False,
			"supports_early_stopping": True,
			"resampling_disabled_reason": _SEQ_GRAPH_RESAMPLING_REASON,
		},
		default_preprocessing_config=dict(_DEEP_DEFAULT_PREP),
	),
)

_LOOKUP: Dict[str, BuiltinModelSpec] = {
	name: spec
	for spec in BUILTIN_MODEL_CATALOG
	for name in (spec.model_name, *spec.aliases)
}


def get_builtin_spec(name: Optional[str]) -> Optional[BuiltinModelSpec]:
	"""Look up a built-in spec by model name or alias (case/whitespace-insensitive)."""
	if not name:
		return None
	return _LOOKUP.get(str(name).strip().lower())


def supported_builtin_names() -> Tuple[str, ...]:
	return tuple(sorted(_LOOKUP))


def resolve_model_training_metadata(
	execution_type: str,
	model_name: Optional[str],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
	"""Return `(training_capabilities, default_preprocessing_config)` for BUILTIN or SCRIPT models (P-02)."""
	exec_upper = str(execution_type or "BUILTIN").strip().upper()
	if exec_upper == "BUILTIN":
		spec = get_builtin_spec(model_name)
		if spec is not None:
			return dict(spec.training_capabilities), dict(spec.default_preprocessing_config)
		return (
			{
				"supports_builtin_preprocessing": True,
				"supports_resampling": True,
				"supports_early_stopping": False,
				"resampling_disabled_reason": None,
			},
			dict(_TABULAR_TREE_DEFAULT_PREP),
		)

	return (
		{
			"supports_builtin_preprocessing": False,
			"supports_resampling": False,
			"supports_early_stopping": False,
			"resampling_disabled_reason": "Plugin SCRIPT tự quản lý pipeline tiền xử lý bên trong mã nguồn của mình.",
		},
		dict(_TABULAR_TREE_DEFAULT_PREP),
	)
