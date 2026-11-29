#!/usr/bin/env bash
# Bootstrap usfds-experiments on Google Colab CLI without overwriting pre-installed CUDA PyTorch
# or pulling backend-only dependencies (duckdb, ladybug, shap, pyarrow>=26).
#
# Usage (from repo root after sparse-checkout):
#   git clone --depth 1 --filter=blob:none --sparse <repo_url> usfds
#   cd usfds && git sparse-checkout set usfds-core usfds-experiments
#   bash usfds-experiments/scripts/bootstrap_colab.sh
#
# Optional env vars:
#   CCFD_DRIVE_DATA_DIR   Mounted Drive dataset path to rsync to /content/data (a Drive folder ID is
#                         skipped here; the runner copies each needed dataset on demand)
#   CCFD_DATA_DIR         Local SSD target directory (default: /content/data)
#   CCFD_INSTALL_PYG      Set to 0 to skip torch_geometric installation (default: 1)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${CCFD_DATA_DIR:-/content/data}"
DRIVE_DATA_DIR="${CCFD_DRIVE_DATA_DIR:-}"
INSTALL_PYG="${CCFD_INSTALL_PYG:-1}"

echo "=== [1/4] Installing lightweight Colab requirements (preserving pre-installed torch) ==="
python3 -m pip install -q -r "$REPO_ROOT/usfds-experiments/requirements-colab.txt"

echo "=== [2/4] Installing usfds-core (--no-deps) and usfds-experiments (--no-deps) ==="
python3 -m pip install -q --no-deps --ignore-requires-python -e "$REPO_ROOT/usfds-core"
python3 -m pip install -q --no-deps -e "$REPO_ROOT/usfds-experiments"

if [[ "$INSTALL_PYG" == "1" ]]; then
	echo "=== [3/4] Installing torch_geometric matching current PyTorch/CUDA build ==="
	python3 -m pip install -q torch_geometric
	TORCH_INFO="$(python3 -c 'import torch; print(torch.__version__.split("+")[0], torch.version.cuda or "cpu")' 2>/dev/null || true)"
	if [[ -n "$TORCH_INFO" ]]; then
		echo "    Detected PyTorch: $TORCH_INFO"
	fi
else
	echo "=== [3/4] Skipping torch_geometric (CCFD_INSTALL_PYG=0) ==="
fi

if [[ -n "$DRIVE_DATA_DIR" && -d "$DRIVE_DATA_DIR" ]]; then
	echo "=== [4/4] Syncing datasets from Drive ($DRIVE_DATA_DIR) to local SSD ($DATA_DIR) ==="
	mkdir -p "$DATA_DIR"
	rsync -ah --info=progress2 "$DRIVE_DATA_DIR/" "$DATA_DIR/"
else
	echo "=== [4/4] No CCFD_DRIVE_DATA_DIR configured; skipping Drive rsync ==="
fi

echo "=== Verifying imports ==="
python3 -c "
import usfds_core
from usfds_core.services.preprocessing.splitters import TemporalDataSplitter
from usfds_core.services.training.evaluators import MetricEvaluator
import usfds_experiments
print('Bootstrap OK: usfds-core + usfds-experiments ready.')
"
