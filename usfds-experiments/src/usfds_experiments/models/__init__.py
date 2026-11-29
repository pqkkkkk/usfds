"""Model adapter registry for usfds-experiments (imports register all 7 model families)."""
import os
import sys

from usfds_experiments.models.base import (
	MODEL_REGISTRY,
	DatasetSchema,
	ExperimentPrediction,
	ModelAdapter,
	get_model_adapter,
	list_registered_models,
	register_model,
)

# IMPORTANT: Import xgb_model before any PyTorch module so libxgboost loads its OpenMP
# runtime before libtorch on macOS ARM64 (importing torch before xgboost can SIGSEGV).
from usfds_experiments.models import xgb_model  # noqa: E402, F401
from usfds_experiments.models import rf_model  # noqa: E402, F401
from usfds_experiments.models import (  # noqa: E402, F401
	cnn_model,
	ffnn_model,
	gnn_models,
	lstm_model,
)

# Prevent macOS ARM64 libomp SIGSEGV even when callers invoke torch models directly
# without calling set_global_seed() first.
if sys.platform == "darwin" and not os.environ.get("CCFD_TORCH_NUM_THREADS"):
	try:
		import torch

		torch.set_num_threads(1)
	except ImportError:
		pass

__all__ = [
	"DatasetSchema",
	"ExperimentPrediction",
	"MODEL_REGISTRY",
	"ModelAdapter",
	"get_model_adapter",
	"list_registered_models",
	"register_model",
]
