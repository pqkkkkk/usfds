"""System Runner Wrapper template (_usfds_runner.py) injected into the execution workspace.

Provides CLI argument parsing, format adaptation (Parquet/CSV), target column alias resolution,
standardized metric evaluation, and execution of user-defined `run_training` and `run_inference`
functions in `main.py`.
"""

from pathlib import Path

RUNNER_SCRIPT_FILENAME = "_usfds_runner.py"

RUNNER_SCRIPT_TEMPLATE = '''"""Auto-generated USFDS Plugin Runner Wrapper."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import math
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple
import numpy as np
import pandas as pd
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    confusion_matrix,
    f1_score,
    fbeta_score,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
)


def _resolve_target_column(file_path: Path, requested_target: str) -> str:
    """Resolve the actual target column name present in the dataset."""
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        cols = list(pd.read_csv(file_path, nrows=1).columns)
    else:
        cols = list(pd.read_parquet(file_path).columns)

    if requested_target in cols:
        return requested_target

    for c in cols:
        if c.lower() == requested_target.lower():
            return c

    for candidate in ["label", "is_fraud", "target", "fraud", "Class", "class"]:
        if candidate in cols:
            return candidate

    return requested_target


_CARD_PRIORITY = ("card_id", "user_id", "customer_id", "client_id", "account_id")
_TS_PRIORITY = ("timestamp", "transaction_time", "tx_time", "event_timestamp", "datetime", "created_at")


def _parse_day_key(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if hasattr(value, "date") and callable(value.date) and not isinstance(value, str):
        try:
            return value.date().isoformat()
        except Exception:
            pass
    if isinstance(value, (int, float, np.integer, np.floating)):
        num = float(value)
        if math.isnan(num) or math.isinf(num):
            return None
        if abs(num) > 1e11:
            num /= 1000.0
        try:
            return datetime.fromtimestamp(num, tz=timezone.utc).date().isoformat()
        except (OSError, OverflowError, ValueError):
            return None
    s = str(value).strip()
    if not s or s.lower() in ("nan", "nat", "none", "null"):
        return None
    iso_cand = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        return datetime.fromisoformat(iso_cand).date().isoformat()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:19], fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _sanitize_for_json(obj: Any) -> Any:
    if isinstance(obj, float):
        if math.isnan(obj):
            return None
        if math.isinf(obj):
            return 1.0 if obj > 0 else 0.0
        return obj
    if isinstance(obj, dict):
        return {k: _sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_for_json(v) for v in obj]
    return obj


def _compute_mcc(tp: int, fp: int, fn: int, tn: int) -> float:
    denom_sq = float((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    if denom_sq <= 0.0:
        return 0.0
    return float((tp * tn - fp * fn) / math.sqrt(denom_sq))


def _precision_at_k(y_true: np.ndarray, y_score: np.ndarray, k: int) -> float:
    n = len(y_true)
    if n == 0 or k <= 0:
        return 0.0
    eff_k = min(k, n)
    order = np.argsort(-y_score, kind="mergesort")[:eff_k]
    return float(np.sum(y_true[order] == 1) / eff_k)


def _downsample_pr_curve(
    prec: np.ndarray,
    rec: np.ndarray,
    thresh: np.ndarray,
    max_points: int = 100,
) -> Dict[str, List[float]]:
    if len(prec) > max_points:
        indices = np.linspace(0, len(prec) - 1, max_points, dtype=int)
        prec_s = prec[indices]
        rec_s = rec[indices]
        t_indices = np.minimum(indices, max(0, len(thresh) - 1))
        thresh_s = thresh[t_indices] if len(thresh) > 0 else np.array([])
    else:
        prec_s, rec_s, thresh_s = prec, rec, thresh
    return {
        "precision": [round(float(x), 4) for x in prec_s],
        "recall": [round(float(x), 4) for x in rec_s],
        "thresholds": [round(float(min(max(x, 0.0), 1.0)), 4) for x in thresh_s],
    }


def _compute_standard_metrics(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    card_ids: Optional[Sequence[Any]] = None,
    timestamps: Optional[Sequence[Any]] = None,
    card_column: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute standardized USFDS TASK-105 evaluation metrics from y_true and y_prob."""
    y_true_arr = np.asarray(y_true, dtype=int).ravel()
    y_prob_arr = np.clip(np.asarray(y_prob, dtype=float).ravel(), 0.0, 1.0)
    y_pred_arr = (y_prob_arr >= 0.5).astype(int)
    n = len(y_true_arr)

    cm = confusion_matrix(y_true_arr, y_pred_arr, labels=[0, 1])
    tn, fp, fn, tp = (int(cm[0, 0]), int(cm[0, 1]), int(cm[1, 0]), int(cm[1, 1]))
    mcc_val = round(_compute_mcc(tp, fp, fn, tn), 4)

    metrics: Dict[str, Any] = {
        "accuracy": round(float(accuracy_score(y_true_arr, y_pred_arr)), 4),
        "precision": round(float(precision_score(y_true_arr, y_pred_arr, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true_arr, y_pred_arr, zero_division=0)), 4),
        "f1_score": round(float(f1_score(y_true_arr, y_pred_arr, zero_division=0)), 4),
        "f2_score": round(float(fbeta_score(y_true_arr, y_pred_arr, beta=2.0, zero_division=0)), 4),
        "mcc": mcc_val,
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
    }

    if len(np.unique(y_true_arr)) > 1:
        metrics["roc_auc"] = round(float(roc_auc_score(y_true_arr, y_prob_arr)), 4)
        metrics["pr_auc"] = round(float(average_precision_score(y_true_arr, y_prob_arr)), 4)
    else:
        metrics["roc_auc"] = 0.0
        metrics["pr_auc"] = 0.0

    # Partial AUC-PR up to R=0.2
    if n > 0 and int(np.sum(y_true_arr == 1)) > 0:
        prec_c, rec_c, th_c = precision_recall_curve(y_true_arr, y_prob_arr)
        r_asc = np.asarray(rec_c[::-1], dtype=float)
        p_asc = np.asarray(prec_c[::-1], dtype=float)
        integral = 0.0
        for idx in range(1, len(r_asc)):
            lo = max(0.0, min(0.2, r_asc[idx - 1]))
            hi = max(0.0, min(0.2, r_asc[idx]))
            if hi > lo:
                integral += (hi - lo) * float(p_asc[idx])
        metrics["precision_at_0_2_recall"] = round(float(integral / 0.2), 4)
        metrics["pr_curve"] = _downsample_pr_curve(prec_c, rec_c, th_c)
    else:
        metrics["precision_at_0_2_recall"] = 0.0
        metrics["pr_curve"] = None

    # Recommended thresholds (best_f1, best_f2, best_mcc)
    best_th_f1, best_f1 = 0.5, metrics["f1_score"]
    best_th_f2, best_f2 = 0.5, metrics["f2_score"]
    best_th_mcc, best_mcc = 0.5, mcc_val
    for th in np.linspace(0.05, 0.95, 19):
        preds_th = (y_prob_arr >= th).astype(int)
        f1_th = float(f1_score(y_true_arr, preds_th, zero_division=0))
        f2_th = float(fbeta_score(y_true_arr, preds_th, beta=2.0, zero_division=0))
        cm_th = confusion_matrix(y_true_arr, preds_th, labels=[0, 1])
        mcc_th = _compute_mcc(int(cm_th[1, 1]), int(cm_th[0, 1]), int(cm_th[1, 0]), int(cm_th[0, 0]))
        if f1_th > best_f1:
            best_f1, best_th_f1 = f1_th, float(round(th, 4))
        if f2_th > best_f2:
            best_f2, best_th_f2 = f2_th, float(round(th, 4))
        if mcc_th > best_mcc:
            best_mcc, best_th_mcc = mcc_th, float(round(th, 4))

    metrics["best_mcc"] = round(float(best_mcc), 4)
    metrics["recommended_thresholds"] = {
        "best_f1": {"threshold": best_th_f1, "f1_score": round(best_f1, 4)},
        "best_f2": {"threshold": best_th_f2, "f2_score": round(best_f2, 4)},
        "best_mcc": {"threshold": best_th_mcc, "mcc": round(best_mcc, 4)},
    }

    day_keys: Optional[List[Optional[str]]] = None
    day_indices: Dict[str, List[int]] = {}
    if timestamps is not None and len(timestamps) == n:
        day_keys = [_parse_day_key(ts) for ts in timestamps]
        for idx, dk in enumerate(day_keys):
            if dk is not None:
                day_indices.setdefault(dk, []).append(idx)

    p_at_k: Dict[str, Dict[str, Any]] = {}
    for k in (50, 100, 200, 500):
        overall = round(_precision_at_k(y_true_arr, y_prob_arr, k), 4)
        daily_avg = None
        days_eval = 0
        if day_indices:
            scores = [_precision_at_k(y_true_arr[np.asarray(idxs, dtype=int)], y_prob_arr[np.asarray(idxs, dtype=int)], k) for idxs in day_indices.values()]
            if scores:
                days_eval = len(scores)
                daily_avg = round(float(np.mean(scores)), 4)
        p_at_k[str(k)] = {"overall": overall, "daily_avg": daily_avg, "days_evaluated": days_eval}
    metrics["precision_at_k"] = p_at_k
    metrics["precision_at_100"] = p_at_k["100"]["daily_avg"] if p_at_k["100"]["daily_avg"] is not None else p_at_k["100"]["overall"]

    if card_ids is not None and len(card_ids) == n:
        card_labels: Dict[str, int] = {}
        card_scores: Dict[str, float] = {}
        daily_cards: Dict[str, Dict[str, Tuple[int, float]]] = {}
        for idx, cid in enumerate(card_ids):
            if cid is None:
                continue
            cs = str(cid).strip()
            if not cs or cs.lower() in ("nan", "none", "null"):
                continue
            li, si = int(y_true_arr[idx] == 1), float(y_prob_arr[idx])
            card_labels[cs] = max(card_labels.get(cs, 0), li)
            card_scores[cs] = max(card_scores.get(cs, si), si)
            if day_keys is not None and day_keys[idx] is not None:
                dmap = daily_cards.setdefault(str(day_keys[idx]), {})
                if cs not in dmap:
                    dmap[cs] = (li, si)
                else:
                    dmap[cs] = (max(dmap[cs][0], li), max(dmap[cs][1], si))
        if card_labels:
            ckeys = list(card_labels.keys())
            yc = np.asarray([card_labels[k] for k in ckeys], dtype=int)
            sc = np.asarray([card_scores[k] for k in ckeys], dtype=float)
            if len(np.unique(yc)) > 1:
                metrics["auc_pr_card"] = round(float(average_precision_score(yc, sc)), 4)
                pc, rc, tc = precision_recall_curve(yc, sc)
                metrics["pr_curve_card"] = _downsample_pr_curve(pc, rc, tc)
            else:
                metrics["auc_pr_card"] = 0.0
                metrics["pr_curve_card"] = None
            cpak: Dict[str, Dict[str, Any]] = {}
            for k in (50, 100, 200, 500):
                ov_c = round(_precision_at_k(yc, sc, k), 4)
                da_c = None
                dc_c = 0
                if daily_cards:
                    dscores = []
                    for cmap in daily_cards.values():
                        dk_keys = list(cmap.keys())
                        if dk_keys:
                            dscores.append(_precision_at_k(np.asarray([cmap[x][0] for x in dk_keys], dtype=int), np.asarray([cmap[x][1] for x in dk_keys], dtype=float), k))
                    if dscores:
                        dc_c = len(dscores)
                        da_c = round(float(np.mean(dscores)), 4)
                cpak[str(k)] = {"overall": ov_c, "daily_avg": da_c, "days_evaluated": dc_c}
            metrics["card_precision_at_k"] = cpak
            metrics["cp_at_100"] = cpak["100"]["daily_avg"] if cpak["100"]["daily_avg"] is not None else cpak["100"]["overall"]
            metrics["card_metrics_meta"] = {
                "available": True,
                "card_column": card_column or "card_id",
                "unique_cards": int(len(yc)),
                "fraud_cards": int(np.sum(yc == 1)),
            }
            return metrics

    metrics["auc_pr_card"] = None
    metrics["pr_curve_card"] = None
    metrics["card_precision_at_k"] = None
    metrics["cp_at_100"] = None
    metrics["card_metrics_meta"] = {"available": False, "card_column": None, "unique_cards": 0, "fraud_cards": 0}
    return metrics


def _load_entrypoint_module(entrypoint_path: Path):
    """Dynamically import the user entrypoint module with its parent directory on sys.path."""
    plugin_dir = str(entrypoint_path.parent.resolve())
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)

    spec = importlib.util.spec_from_file_location("usfds_user_plugin_main", str(entrypoint_path.resolve()))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load module specification from {entrypoint_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["usfds_user_plugin_main"] = module
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description="USFDS System Runner Wrapper")
    parser.add_argument("--mode", choices=["train", "inference"], required=True)
    parser.add_argument("--entrypoint", required=True, help="Path to user main.py")
    parser.add_argument("--train-file", help="Path to training dataset file")
    parser.add_argument("--test-file", help="Path to testing dataset file")
    parser.add_argument("--config-file", help="Path to config.json")
    parser.add_argument("--output-dir", help="Path to output directory (for train mode)")
    parser.add_argument("--input-file", help="Path to unlabeled input file (for inference mode)")
    parser.add_argument("--artifact-dir", help="Path to model artifact directory (for inference mode)")
    parser.add_argument("--output-file", help="Path to output predictions parquet file (for inference mode)")
    args = parser.parse_args()

    entrypoint_path = Path(args.entrypoint).resolve()
    user_module = _load_entrypoint_module(entrypoint_path)

    if args.mode == "train":
        if not hasattr(user_module, "run_training"):
            raise AttributeError(f"Entrypoint '{entrypoint_path.name}' must define 'run_training(...)'")

        train_file = Path(args.train_file).resolve()
        test_file = Path(args.test_file).resolve() if args.test_file else train_file
        output_dir = Path(args.output_dir).resolve()
        artifact_dir = output_dir / "model"
        artifact_dir.mkdir(parents=True, exist_ok=True)

        cfg: Dict[str, Any] = {}
        if args.config_file and Path(args.config_file).exists():
            with open(args.config_file, "r", encoding="utf-8") as f:
                cfg = json.load(f)

        requested_target = cfg.get("target_column", "label")
        resolved_target = _resolve_target_column(train_file, requested_target)
        hyperparameters = cfg.get("hyperparameters", {}) or {}

        raw_result = user_module.run_training(
            train_file=str(train_file),
            test_file=str(test_file),
            artifact_dir=str(artifact_dir),
            target_column=resolved_target,
            hyperparameters=hyperparameters,
        )

        if not isinstance(raw_result, dict):
            raise TypeError(f"run_training() must return a dict, got {type(raw_result).__name__}")

        y_true = raw_result.get("y_true")
        y_prob = raw_result.get("y_prob")
        user_metrics = raw_result.get("metrics")

        if isinstance(user_metrics, dict):
            final_metrics = dict(user_metrics)
        else:
            final_metrics = {
                k: v for k, v in raw_result.items() if k not in ("y_true", "y_prob", "metrics")
            }

        if y_true is not None and y_prob is not None:
            y_true_arr = np.asarray(y_true, dtype=int).ravel()
            y_prob_arr = np.asarray(y_prob, dtype=float).ravel()

            eval_card_ids = None
            eval_card_col = None
            eval_timestamps = None
            try:
                test_df = pd.read_parquet(test_file) if str(test_file).lower().endswith((".parquet", ".pq")) else pd.read_csv(test_file)
                if len(test_df) == len(y_true_arr):
                    lower_cols = {str(c).lower(): str(c) for c in test_df.columns}
                    for cand in _CARD_PRIORITY:
                        if cand in lower_cols:
                            eval_card_col = lower_cols[cand]
                            eval_card_ids = test_df[eval_card_col].tolist()
                            break
                    for cand_ts in _TS_PRIORITY:
                        if cand_ts in lower_cols:
                            eval_timestamps = test_df[lower_cols[cand_ts]].tolist()
                            break
            except Exception:
                pass

            computed = _compute_standard_metrics(
                y_true_arr,
                y_prob_arr,
                card_ids=eval_card_ids,
                timestamps=eval_timestamps,
                card_column=eval_card_col,
            )
            for k, v in computed.items():
                final_metrics.setdefault(k, v)

            eval_df = pd.DataFrame({
                "y_true": y_true_arr,
                "y_prob": np.clip(y_prob_arr, 0.0, 1.0),
            })
            eval_df.to_parquet(output_dir / "eval_predictions.parquet", index=False)

        with open(output_dir / "metrics.json", "w", encoding="utf-8") as f:
            json.dump(_sanitize_for_json(final_metrics), f, indent=2, allow_nan=False)

    elif args.mode == "inference":
        if not hasattr(user_module, "run_inference"):
            raise AttributeError(f"Entrypoint '{entrypoint_path.name}' must define 'run_inference(...)'")

        input_file = Path(args.input_file).resolve()
        artifact_dir = Path(args.artifact_dir).resolve()
        output_file = Path(args.output_file).resolve()

        y_prob = user_module.run_inference(
            input_file=str(input_file),
            artifact_dir=str(artifact_dir),
        )

        y_prob_arr = np.asarray(y_prob, dtype=float).ravel()
        if np.isnan(y_prob_arr).any() or np.isinf(y_prob_arr).any():
            raise ValueError("run_inference() returned NaN or Inf values in probability output.")

        y_prob_arr = np.clip(y_prob_arr, 0.0, 1.0)
        output_file.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"y_prob": y_prob_arr}).to_parquet(output_file, index=False)


if __name__ == "__main__":
    main()
'''


def write_runner_script(target_dir: Path) -> Path:
    """Write the `_usfds_runner.py` script into `target_dir` and return its path."""
    target_dir.mkdir(parents=True, exist_ok=True)
    runner_path = target_dir / RUNNER_SCRIPT_FILENAME
    runner_path.write_text(RUNNER_SCRIPT_TEMPLATE, encoding="utf-8")
    return runner_path
