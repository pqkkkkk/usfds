"""Model adapter protocol, shared data contracts, and pluggable registry (P-02)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol

import numpy as np


@dataclass(frozen=True)
class DatasetSchema:
	"""Canonical column roles resolved via usfds-core system metadata (INV-010)."""

	target_col: str
	time_col: Optional[str]
	user_col: Optional[str]
	amount_col: Optional[str]
	event_id_col: Optional[str]
	non_ml_cols: frozenset[str]
	present_roles: frozenset[str]

	def to_dict(self) -> Dict[str, Any]:
		return {
			"target_col": self.target_col,
			"time_col": self.time_col,
			"user_col": self.user_col,
			"amount_col": self.amount_col,
			"event_id_col": self.event_id_col,
			"non_ml_cols": sorted(self.non_ml_cols),
			"present_roles": sorted(self.present_roles),
		}

	@classmethod
	def from_dict(cls, raw: Dict[str, Any]) -> "DatasetSchema":
		return cls(
			target_col=str(raw["target_col"]),
			time_col=raw.get("time_col"),
			user_col=raw.get("user_col"),
			amount_col=raw.get("amount_col"),
			event_id_col=raw.get("event_id_col"),
			non_ml_cols=frozenset(raw.get("non_ml_cols", [])),
			present_roles=frozenset(raw.get("present_roles", [])),
		)


@dataclass
class ExperimentPrediction:
	"""Standard prediction payload returned by every ModelAdapter."""

	val_prob: np.ndarray
	test_prob: np.ndarray
	train_time_sec: float
	infer_latency_ms: float
	extra_meta: Dict[str, Any] = field(default_factory=dict)


class ModelAdapter(Protocol):
	"""Pluggable contract implemented by all experiment model families (P-02)."""

	name: str
	required_roles: frozenset[str]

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
		...


MODEL_REGISTRY: Dict[str, ModelAdapter] = {}


def register_model(adapter: ModelAdapter) -> ModelAdapter:
	"""Register a model adapter by its unique lowercase name."""
	key = adapter.name.strip().lower()
	MODEL_REGISTRY[key] = adapter
	return adapter


def get_model_adapter(name: str) -> ModelAdapter:
	"""Lookup a registered model adapter or fail fast with available keys."""
	key = name.strip().lower()
	if key not in MODEL_REGISTRY:
		available = sorted(MODEL_REGISTRY.keys())
		raise KeyError(f"Unknown model adapter '{name}'. Registered adapters: {available}")
	return MODEL_REGISTRY[key]


def list_registered_models() -> List[str]:
	"""Return sorted names of all registered model adapters."""
	return sorted(MODEL_REGISTRY.keys())
