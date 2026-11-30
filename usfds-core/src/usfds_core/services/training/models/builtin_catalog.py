"""Single source of truth for system built-in models (P-02, ISS-068).

Seeding, `ModelTrainerFactory`, `register_builtin_model` and compute routing all read this catalog.
Trainer classes are referenced as "module:Class" strings and imported lazily so that importing the
catalog never pulls in heavy optional frameworks (torch, torch_geometric).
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

	def load_trainer_class(self) -> type:
		module_name, _, class_name = self.trainer_ref.partition(":")
		return getattr(importlib.import_module(module_name), class_name)


def _schema(**properties: Dict[str, Any]) -> Dict[str, Any]:
	return {"type": "object", "properties": properties}


_INT = "integer"
_NUM = "number"
_DEEP_TRAINERS = "usfds_core.services.training.models.deep.trainers"
_DEEP_COMMON_DEFAULTS: Dict[str, Any] = {"pos_weight": "auto", "max_categories": 32, "random_state": 42}
_DEEP_COMMON_SCHEMA: Dict[str, Dict[str, Any]] = {
	"pos_weight": {"type": "string", "default": "auto", "description": "'auto' = n_neg/n_pos khi lệch lớp > 2, hoặc một số dương."},
	"max_categories": {"type": _INT, "default": 32, "minimum": 2},
	"random_state": {"type": _INT, "default": 42},
}
_GNN_COMMON_SCHEMA: Dict[str, Dict[str, Any]] = {
	**_DEEP_COMMON_SCHEMA,
	"pos_weight": {"type": "string", "default": "auto", "description": "'auto' = sqrt(n_neg/n_pos), 'none', hoặc một số dương."},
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
		default_hyperparameters={"n_estimators": 100, "max_depth": 10, "random_state": 42},
		hyperparameter_schema=_schema(
			n_estimators={"type": _INT, "default": 100, "minimum": 1},
			max_depth={"type": _INT, "default": 10, "minimum": 1},
			random_state={"type": _INT, "default": 42},
			class_weight={
				"type": "string", "default": "none", "enum": ["none", "auto", "balanced"],
				"description": "'auto' = 'balanced' khi n_neg/n_pos > 2.",
			},
		),
	),
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000002"),
		model_name="xgboost",
		aliases=("xgb",),
		trainer_ref="usfds_core.services.training.models.builtin_trainer:XGBoostTrainer",
		display_name="XGBoost Classifier",
		description="Built-in XGBoost gradient boosting classifier with automated tabular preprocessing.",
		framework="xgboost",
		default_hyperparameters={"n_estimators": 100, "max_depth": 6, "learning_rate": 0.1, "random_state": 42},
		hyperparameter_schema=_schema(
			n_estimators={"type": _INT, "default": 100, "minimum": 1},
			max_depth={"type": _INT, "default": 6, "minimum": 1},
			learning_rate={"type": _NUM, "default": 0.1, "minimum": 0.0001},
			random_state={"type": _INT, "default": 42},
			scale_pos_weight={
				"type": "string", "default": "1",
				"description": "'auto' = n_neg/n_pos của tập train, hoặc một số dương.",
			},
		),
	),
	BuiltinModelSpec(
		model_id=UUID("00000000-0000-0000-0000-000000000003"),
		model_name="ffnn",
		trainer_ref=f"{_DEEP_TRAINERS}:FFNNTrainer",
		display_name="Feed-Forward Neural Network (FFNN)",
		description="Built-in PyTorch MLP on tabular features (median impute, scaling, one-hot). Requires torch.",
		framework="pytorch",
		default_hyperparameters={
			"hidden_dims": "128,64,32", "epochs": 15, "batch_size": 1024, "learning_rate": 0.001,
			"weight_decay": 0.0001, "dropout": 0.2, **_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			hidden_dims={"type": "string", "default": "128,64,32", "description": "Số neuron mỗi lớp ẩn, cách nhau bởi dấu phẩy."},
			epochs={"type": _INT, "default": 15, "minimum": 1},
			batch_size={"type": _INT, "default": 1024, "minimum": 1},
			learning_rate={"type": _NUM, "default": 0.001, "minimum": 0.000001},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0},
			dropout={"type": _NUM, "default": 0.2, "minimum": 0.0, "maximum": 0.9},
			**_DEEP_COMMON_SCHEMA,
		),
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
			"weight_decay": 0.0001, "dropout": 0.25, "use_tabular_branch": True, **_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			windows={"type": "string", "default": "1d,2d,3d,7d,14d,30d,60d,90d", "description": "Cửa sổ hành vi, dạng <N>d hoặc <N>h, cách nhau bởi dấu phẩy."},
			epochs={"type": _INT, "default": 12, "minimum": 1},
			batch_size={"type": _INT, "default": 512, "minimum": 2},
			learning_rate={"type": _NUM, "default": 0.001, "minimum": 0.000001},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0},
			dropout={"type": _NUM, "default": 0.25, "minimum": 0.0, "maximum": 0.9},
			use_tabular_branch={"type": "boolean", "default": True, "enum": [True, False]},
			**_DEEP_COMMON_SCHEMA,
		),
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
			"learning_rate": 0.001, "weight_decay": 0.0001, "dropout": 0.2, **_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			hidden_dim={"type": _INT, "default": 64, "minimum": 1},
			num_layers={"type": _INT, "default": 2, "minimum": 1},
			fc_dim={"type": _INT, "default": 32, "minimum": 1},
			epochs={"type": _INT, "default": 15, "minimum": 1},
			batch_size={"type": _INT, "default": 64, "minimum": 1},
			learning_rate={"type": _NUM, "default": 0.001, "minimum": 0.000001},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0},
			dropout={"type": _NUM, "default": 0.2, "minimum": 0.0, "maximum": 0.9},
			**_DEEP_COMMON_SCHEMA,
		),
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
			"learning_rate": 0.005, "weight_decay": 0.0001, "max_prev_k": 2, **_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			arch={"type": "string", "default": "graphsage", "enum": ["graphsage", "gat", "gcn"]},
			hidden_dim={"type": _INT, "default": 128, "minimum": 1},
			num_layers={"type": _INT, "default": 2, "minimum": 1},
			dropout={"type": _NUM, "default": 0.3, "minimum": 0.0, "maximum": 0.9},
			epochs={"type": _INT, "default": 50, "minimum": 1},
			learning_rate={"type": _NUM, "default": 0.005, "minimum": 0.000001},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0},
			max_prev_k={"type": _INT, "default": 2, "minimum": 1},
			**_GNN_COMMON_SCHEMA,
		),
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
			"learning_rate": 0.005, "weight_decay": 0.0001, **_DEEP_COMMON_DEFAULTS,
		},
		hyperparameter_schema=_schema(
			hidden_dim={"type": _INT, "default": 64, "minimum": 1},
			num_layers={"type": _INT, "default": 2, "minimum": 1},
			dropout={"type": _NUM, "default": 0.3, "minimum": 0.0, "maximum": 0.9},
			epochs={"type": _INT, "default": 50, "minimum": 1},
			learning_rate={"type": _NUM, "default": 0.005, "minimum": 0.000001},
			weight_decay={"type": _NUM, "default": 0.0001, "minimum": 0.0},
			**_GNN_COMMON_SCHEMA,
		),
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
