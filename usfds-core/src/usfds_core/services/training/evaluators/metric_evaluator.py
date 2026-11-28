from datetime import datetime, timezone
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
import numpy as np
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
	roc_curve,
)

CARD_COLUMN_PRIORITY: Tuple[str, ...] = (
	"card_id",
	"user_id",
	"customer_id",
	"client_id",
	"account_id",
)
PRECISION_AT_K_KS: Tuple[int, ...] = (50, 100, 200, 500)


def resolve_card_column(columns: Sequence[str]) -> Optional[str]:
	"""Resolves the card/account identifier column following TASK-105 priority."""
	lower_map = {str(col).lower(): str(col) for col in columns}
	for candidate in CARD_COLUMN_PRIORITY:
		if candidate in lower_map:
			return lower_map[candidate]
	return None


def _parse_day_key(value: Any) -> Optional[str]:
	"""Parse a timestamp value into YYYY-MM-DD using stdlib datetime (zero pandas)."""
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
		# Heuristic: epoch milliseconds vs epoch seconds
		if abs(num) > 1e11:
			num /= 1000.0
		try:
			return datetime.fromtimestamp(num, tz=timezone.utc).date().isoformat()
		except (OSError, OverflowError, ValueError):
			return None
	s = str(value).strip()
	if not s or s.lower() in ("nan", "nat", "none", "null"):
		return None
	# Fast ISO / prefix formats
	iso_candidate = s[:-1] + "+00:00" if s.endswith("Z") else s
	try:
		return datetime.fromisoformat(iso_candidate).date().isoformat()
	except ValueError:
		pass
	for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
		try:
			return datetime.strptime(s[:19], fmt).date().isoformat()
		except ValueError:
			continue
	return None


def _parse_day_keys(timestamps: Optional[Sequence[Any]], expected_len: int) -> Optional[List[Optional[str]]]:
	if timestamps is None or len(timestamps) != expected_len:
		return None
	parsed = [_parse_day_key(ts) for ts in timestamps]
	if not any(d is not None for d in parsed):
		return None
	return parsed


def _compute_mcc(tp: int, fp: int, fn: int, tn: int) -> float:
	denom_sq = float((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
	if denom_sq <= 0.0:
		return 0.0
	return float((tp * tn - fp * fn) / math.sqrt(denom_sq))


def _precision_at_k_single(y_true: np.ndarray, y_score: np.ndarray, k: int) -> float:
	n = len(y_true)
	if n == 0 or k <= 0:
		return 0.0
	eff_k = min(k, n)
	order = np.argsort(-y_score, kind="mergesort")[:eff_k]
	return float(np.sum(y_true[order] == 1) / eff_k)


def _compute_precision_at_k_block(
	y_true: np.ndarray,
	y_score: np.ndarray,
	day_keys: Optional[List[Optional[str]]] = None,
	ks: Tuple[int, ...] = PRECISION_AT_K_KS,
) -> Dict[str, Dict[str, Any]]:
	result: Dict[str, Dict[str, Any]] = {}
	day_indices: Dict[str, List[int]] = {}
	if day_keys is not None:
		for idx, dk in enumerate(day_keys):
			if dk is not None:
				day_indices.setdefault(dk, []).append(idx)

	for k in ks:
		overall = round(_precision_at_k_single(y_true, y_score, k), 4)
		daily_avg: Optional[float] = None
		days_evaluated = 0
		if day_indices:
			daily_scores: List[float] = []
			for idxs in day_indices.values():
				idx_arr = np.asarray(idxs, dtype=int)
				daily_scores.append(_precision_at_k_single(y_true[idx_arr], y_score[idx_arr], k))
			if daily_scores:
				days_evaluated = len(daily_scores)
				daily_avg = round(float(np.mean(daily_scores)), 4)
		result[str(k)] = {
			"overall": overall,
			"daily_avg": daily_avg,
			"days_evaluated": days_evaluated,
		}
	return result


def _compute_precision_at_partial_recall(
	y_true: np.ndarray,
	y_score: np.ndarray,
	max_recall: float = 0.2,
) -> float:
	"""Step-function AP-style integral normalized over R in [0, max_recall]."""
	if len(y_true) == 0 or int(np.sum(y_true == 1)) == 0 or max_recall <= 0.0:
		return 0.0
	precision, recall, _ = precision_recall_curve(y_true, y_score)
	# precision_recall_curve yields recall descending down to 0.0; reverse for ascending recall
	r = np.asarray(recall[::-1], dtype=float)
	p = np.asarray(precision[::-1], dtype=float)
	integral = 0.0
	for i in range(1, len(r)):
		lo = max(0.0, min(max_recall, r[i - 1]))
		hi = max(0.0, min(max_recall, r[i]))
		delta = hi - lo
		if delta > 0.0:
			integral += delta * float(p[i])
	return round(float(integral / max_recall), 4)


def _aggregate_card_arrays(
	y_true: np.ndarray,
	y_score: np.ndarray,
	card_ids: Sequence[Any],
	day_keys: Optional[List[Optional[str]]] = None,
) -> Tuple[np.ndarray, np.ndarray, Optional[Dict[str, Tuple[np.ndarray, np.ndarray]]]]:
	card_labels: Dict[str, int] = {}
	card_scores: Dict[str, float] = {}
	daily_cards: Dict[str, Dict[str, Tuple[int, float]]] = {}

	for idx, cid in enumerate(card_ids):
		if cid is None:
			continue
		cid_str = str(cid).strip()
		if not cid_str or cid_str.lower() in ("nan", "none", "null"):
			continue
		label_i = int(y_true[idx] == 1)
		score_i = float(y_score[idx])
		if cid_str not in card_labels:
			card_labels[cid_str] = label_i
			card_scores[cid_str] = score_i
		else:
			if label_i > card_labels[cid_str]:
				card_labels[cid_str] = label_i
			if score_i > card_scores[cid_str]:
				card_scores[cid_str] = score_i

		if day_keys is not None and day_keys[idx] is not None:
			dk = str(day_keys[idx])
			day_map = daily_cards.setdefault(dk, {})
			if cid_str not in day_map:
				day_map[cid_str] = (label_i, score_i)
			else:
				prev_l, prev_s = day_map[cid_str]
				day_map[cid_str] = (max(prev_l, label_i), max(prev_s, score_i))

	if not card_labels:
		return np.asarray([], dtype=int), np.asarray([], dtype=float), None

	keys = list(card_labels.keys())
	y_card = np.asarray([card_labels[k] for k in keys], dtype=int)
	s_card = np.asarray([card_scores[k] for k in keys], dtype=float)

	daily_arrays: Optional[Dict[str, Tuple[np.ndarray, np.ndarray]]] = None
	if daily_cards:
		daily_arrays = {}
		for dk, cmap in daily_cards.items():
			c_keys = list(cmap.keys())
			daily_arrays[dk] = (
				np.asarray([cmap[ck][0] for ck in c_keys], dtype=int),
				np.asarray([cmap[ck][1] for ck in c_keys], dtype=float),
			)
	return y_card, s_card, daily_arrays


class MetricEvaluator:
	"""Evaluates trained fraud classification models and produces TASK-105 metrics & UI plots (zero pandas)."""

	@staticmethod
	def evaluate(
		y_true: Union[np.ndarray, list],
		y_pred: Union[np.ndarray, list],
		y_prob: Optional[Union[np.ndarray, list]] = None,
		card_ids: Optional[Sequence[Any]] = None,
		timestamps: Optional[Sequence[Any]] = None,
		card_column: Optional[str] = None,
	) -> Dict[str, Any]:
		"""Compute standard and TASK-105 fraud-specific metrics, threshold grids, and card-level KPIs."""
		y_true_arr = np.asarray(y_true, dtype=int).ravel()
		y_pred_arr = np.asarray(y_pred, dtype=int).ravel()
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
			"confusion_matrix": {
				"tn": tn,
				"fp": fp,
				"fn": fn,
				"tp": tp,
			},
		}

		if y_prob is not None:
			y_prob_arr = np.clip(np.asarray(y_prob, dtype=float).ravel(), 0.0, 1.0)
			if len(np.unique(y_true_arr)) > 1:
				metrics["roc_auc"] = round(float(roc_auc_score(y_true_arr, y_prob_arr)), 4)
				metrics["pr_auc"] = round(float(average_precision_score(y_true_arr, y_prob_arr)), 4)
				metrics["roc_curve"] = MetricEvaluator.compute_roc_curve(y_true_arr, y_prob_arr)
				metrics["pr_curve"] = MetricEvaluator.compute_pr_curve(y_true_arr, y_prob_arr)
			else:
				metrics["roc_auc"] = None
				metrics["pr_auc"] = None
				metrics["roc_curve"] = None
				metrics["pr_curve"] = None

			grid = MetricEvaluator.compute_threshold_grid(y_true_arr, y_prob_arr, steps=100)
			recs = MetricEvaluator.compute_recommended_thresholds(y_true_arr, y_prob_arr, grid=grid)
			metrics["threshold_tuning_grid"] = grid
			metrics["recommended_thresholds"] = recs
			metrics["best_mcc"] = recs["best_mcc"]["mcc"] if "best_mcc" in recs else mcc_val

			day_keys = _parse_day_keys(timestamps, n)
			p_at_k = _compute_precision_at_k_block(y_true_arr, y_prob_arr, day_keys=day_keys)
			metrics["precision_at_k"] = p_at_k
			p100 = p_at_k["100"]
			metrics["precision_at_100"] = p100["daily_avg"] if p100["daily_avg"] is not None else p100["overall"]
			metrics["precision_at_0_2_recall"] = _compute_precision_at_partial_recall(y_true_arr, y_prob_arr, max_recall=0.2)

			# Card-level metrics (TASK-105)
			if card_ids is not None and len(card_ids) == n:
				y_card, s_card, daily_card_arrays = _aggregate_card_arrays(
					y_true_arr, y_prob_arr, card_ids, day_keys=day_keys
				)
				if len(y_card) > 0:
					if len(np.unique(y_card)) > 1:
						metrics["auc_pr_card"] = round(float(average_precision_score(y_card, s_card)), 4)
						metrics["pr_curve_card"] = MetricEvaluator.compute_pr_curve(y_card, s_card)
					else:
						metrics["auc_pr_card"] = 0.0
						metrics["pr_curve_card"] = None

					card_pak: Dict[str, Dict[str, Any]] = {}
					for k in PRECISION_AT_K_KS:
						overall_c = round(_precision_at_k_single(y_card, s_card, k), 4)
						daily_avg_c: Optional[float] = None
						days_c = 0
						if daily_card_arrays:
							day_scores = [
								_precision_at_k_single(yc_d, sc_d, k)
								for yc_d, sc_d in daily_card_arrays.values()
								if len(yc_d) > 0
							]
							if day_scores:
								days_c = len(day_scores)
								daily_avg_c = round(float(np.mean(day_scores)), 4)
						card_pak[str(k)] = {
							"overall": overall_c,
							"daily_avg": daily_avg_c,
							"days_evaluated": days_c,
						}
					metrics["card_precision_at_k"] = card_pak
					cp100 = card_pak["100"]
					metrics["cp_at_100"] = cp100["daily_avg"] if cp100["daily_avg"] is not None else cp100["overall"]
					metrics["card_metrics_meta"] = {
						"available": True,
						"card_column": card_column or "card_id",
						"unique_cards": int(len(y_card)),
						"fraud_cards": int(np.sum(y_card == 1)),
					}
				else:
					MetricEvaluator._set_null_card_metrics(metrics)
			else:
				MetricEvaluator._set_null_card_metrics(metrics)
		else:
			metrics["best_mcc"] = mcc_val
			MetricEvaluator._set_null_card_metrics(metrics)

		return MetricEvaluator._sanitize_for_json(metrics)

	@staticmethod
	def _set_null_card_metrics(metrics: Dict[str, Any]) -> None:
		metrics["auc_pr_card"] = None
		metrics["pr_curve_card"] = None
		metrics["card_precision_at_k"] = None
		metrics["cp_at_100"] = None
		metrics["card_metrics_meta"] = {
			"available": False,
			"card_column": None,
			"unique_cards": 0,
			"fraud_cards": 0,
		}

	@staticmethod
	def _sanitize_for_json(obj: Any) -> Any:
		"""Recursively replace non-finite floats (Infinity, -Infinity, NaN) so output is strict RFC 8259 JSON."""
		if isinstance(obj, float):
			if math.isnan(obj):
				return None
			if math.isinf(obj):
				return 1.0 if obj > 0 else 0.0
			return obj
		if isinstance(obj, dict):
			return {k: MetricEvaluator._sanitize_for_json(v) for k, v in obj.items()}
		if isinstance(obj, list):
			return [MetricEvaluator._sanitize_for_json(v) for v in obj]
		return obj

	@staticmethod
	def evaluate_at_threshold(
		y_true: Union[np.ndarray, list],
		y_prob: Union[np.ndarray, list],
		threshold: float = 0.5,
	) -> Dict[str, Any]:
		"""Compute metrics for a specific decision threshold."""
		y_true_arr = np.asarray(y_true)
		y_prob_arr = np.asarray(y_prob)
		y_pred_arr = (y_prob_arr >= threshold).astype(int)
		return MetricEvaluator.evaluate(y_true_arr, y_pred_arr, y_prob=None)

	@staticmethod
	def compute_threshold_grid(
		y_true: Union[np.ndarray, list],
		y_prob: Union[np.ndarray, list],
		steps: int = 100,
	) -> List[Dict[str, Any]]:
		"""Compute precision, recall, f1, f2, mcc, accuracy and confusion matrix across a uniform threshold grid."""
		y_true_arr = np.asarray(y_true)
		y_prob_arr = np.asarray(y_prob)
		thresholds = np.linspace(0.01, 0.99, steps)

		total_pos = int(np.sum(y_true_arr == 1))
		total_neg = int(np.sum(y_true_arr == 0))
		total = len(y_true_arr)

		grid: List[Dict[str, Any]] = []
		for t in thresholds:
			y_pred_t = y_prob_arr >= t
			tp = int(np.sum((y_pred_t == 1) & (y_true_arr == 1)))
			fp = int(np.sum((y_pred_t == 1) & (y_true_arr == 0)))
			fn = total_pos - tp
			tn = total_neg - fp

			prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
			rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
			f1 = 2 * prec * rec / (prec + rec) if (prec + rec) > 0 else 0.0
			f2 = 5 * prec * rec / (4 * prec + rec) if (4 * prec + rec) > 0 else 0.0
			mcc = _compute_mcc(tp, fp, fn, tn)
			acc = (tp + tn) / total if total > 0 else 0.0

			grid.append({
				"threshold": round(float(t), 4),
				"precision": round(float(prec), 4),
				"recall": round(float(rec), 4),
				"f1_score": round(float(f1), 4),
				"f2_score": round(float(f2), 4),
				"mcc": round(float(mcc), 4),
				"accuracy": round(float(acc), 4),
				"tp": tp,
				"fp": fp,
				"fn": fn,
				"tn": tn,
			})
		return grid

	@staticmethod
	def compute_recommended_thresholds(
		y_true: Union[np.ndarray, list],
		y_prob: Union[np.ndarray, list],
		grid: Optional[List[Dict[str, Any]]] = None,
	) -> Dict[str, Any]:
		"""Identify recommended operational thresholds: best_f1, best_f2, and best_mcc."""
		if grid is None:
			grid = MetricEvaluator.compute_threshold_grid(y_true, y_prob, steps=100)
		if not grid:
			return {}

		best_f1 = max(grid, key=lambda x: x["f1_score"])
		best_f2 = max(grid, key=lambda x: x["f2_score"])
		best_mcc = max(grid, key=lambda x: x.get("mcc", 0.0))

		return {
			"best_f1": best_f1,
			"best_f2": best_f2,
			"best_mcc": best_mcc,
		}

	@staticmethod
	def compute_roc_curve(
		y_true: Union[np.ndarray, list],
		y_prob: Union[np.ndarray, list],
		max_points: int = 100,
	) -> Dict[str, Any]:
		"""Compute downsampled ROC curve coordinates (fpr, tpr, thresholds)."""
		fpr, tpr, thresholds = roc_curve(y_true, y_prob)
		if len(fpr) > max_points:
			indices = np.linspace(0, len(fpr) - 1, max_points, dtype=int)
			fpr = fpr[indices]
			tpr = tpr[indices]
			thresholds = thresholds[indices]

		finite_thresh = [
			round(float(min(max(x, 0.0), 1.0)), 4) if np.isfinite(x) else 1.0
			for x in thresholds
		]
		return {
			"fpr": [round(float(x), 4) for x in fpr],
			"tpr": [round(float(x), 4) for x in tpr],
			"thresholds": finite_thresh,
		}

	@staticmethod
	def compute_pr_curve(
		y_true: Union[np.ndarray, list],
		y_prob: Union[np.ndarray, list],
		max_points: int = 100,
	) -> Dict[str, Any]:
		"""Compute downsampled Precision-Recall curve coordinates."""
		precision, recall, thresholds = precision_recall_curve(y_true, y_prob)
		if len(precision) > max_points:
			indices = np.linspace(0, len(precision) - 1, max_points, dtype=int)
			precision = precision[indices]
			recall = recall[indices]
			t_indices = np.minimum(indices, max(0, len(thresholds) - 1))
			thresholds_sampled = thresholds[t_indices] if len(thresholds) > 0 else np.array([])
		else:
			thresholds_sampled = thresholds

		return {
			"precision": [round(float(x), 4) for x in precision],
			"recall": [round(float(x), 4) for x in recall],
			"thresholds": [round(float(min(max(x, 0.0), 1.0)), 4) for x in thresholds_sampled],
		}
