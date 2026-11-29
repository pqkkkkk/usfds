"""Deterministic random seed setup across Python, NumPy, and PyTorch."""
from __future__ import annotations

import os
import random
import sys

import numpy as np


def set_global_seed(seed: int = 42) -> None:
	"""Pin random seeds across standard library, NumPy, and PyTorch (if installed)."""
	os.environ["PYTHONHASHSEED"] = str(seed)
	random.seed(seed)
	np.random.seed(seed)

	try:
		import torch

		torch.manual_seed(seed)
		if torch.cuda.is_available():
			torch.cuda.manual_seed_all(seed)
		# Avoid libomp thread-pool SIGSEGV on macOS ARM64 when XGBoost and PyTorch
		# run sequentially in the same Python process.
		if sys.platform == "darwin" and not os.environ.get("CCFD_TORCH_NUM_THREADS"):
			torch.set_num_threads(1)
	except ImportError:
		pass
