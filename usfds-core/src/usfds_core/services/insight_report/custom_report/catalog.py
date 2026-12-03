"""Governed catalog of measures and dimensions for user-built reports (ISS-069).

Users only pick keys from this catalog; SQL fragments here are the single source of metric math (`INV-013`).
Label-based measures use `effective_label IN (0, 1)` only, so unlabeled rows never enter a denominator (`BR-IR-04`).
"""
from dataclasses import dataclass
from typing import Any, Callable, Optional, Union

from usfds_core.domain.entities.case import CaseStatus
from usfds_core.domain.entities.enums import RiskLevel
from usfds_core.services.insight_report.engine import AMOUNT_BRACKET_SPECS
from usfds_core.services.insight_report.olap_ports import ISqlDialect

# TODO: ISS-058 — these limits are business values that should become system metadata (P-01).
MAX_MEASURES = 3
MAX_DIMENSIONS = 2
MAX_FILTERS = 5
MAX_FILTER_VALUES = 100
MAX_FILTER_VALUE_LENGTH = 200
DEFAULT_ROW_LIMIT = 100
MAX_ROW_LIMIT = 500
MAX_HIGH_CARDINALITY_ROW_LIMIT = 50
SMALL_SAMPLE_THRESHOLD = 30
SPEC_VERSION = 1

TIME_GRAINS: tuple[str, ...] = ("day", "week", "month")
CHART_TYPES: tuple[str, ...] = ("KPI", "BAR", "LINE", "PIE", "TABLE")
FILTER_OPS: tuple[str, ...] = ("eq", "in", "not_in")
UNKNOWN_DIMENSION_LABEL = "(Không xác định)"


SqlExpr = Union[str, Callable[[ISqlDialect], str]]


@dataclass(frozen=True)
class Measure:
	key: str
	label: str
	format: str  # count | currency | rate | score
	expr: SqlExpr
	description: str
	requires_label: bool = False
	sample_expr: Optional[SqlExpr] = None  # labeled sample size, only for rates (small-sample flag)

	def render_expr(self, dialect: ISqlDialect) -> str:
		return self.expr(dialect) if callable(self.expr) else self.expr

	def render_sample_expr(self, dialect: ISqlDialect) -> Optional[str]:
		if self.sample_expr is None:
			return None
		return self.sample_expr(dialect) if callable(self.sample_expr) else self.sample_expr


@dataclass(frozen=True)
class Dimension:
	key: str
	label: str
	expr: Union[str, Callable[[ISqlDialect, str], str]]  # dialect-aware SQL expression
	description: str
	kind: str = "category"  # category | time
	high_cardinality: bool = False
	natural_order: bool = False  # default sort is the dimension itself ascending
	options: Optional[tuple[tuple[str, str], ...]] = None  # (value, label) pairs for pickers

	def render_expr(self, dialect: ISqlDialect, grain: str = "day") -> str:
		if callable(self.expr):
			return self.expr(dialect, grain)
		return self.expr.replace("{grain}", grain)


def _text(column: str) -> Callable[[ISqlDialect, str], str]:
	return lambda d, _grain="": f"NULLIF(COALESCE({d.cast_str(column)}, ''), '')"


_LABELED = "effective_label IN (0, 1)"

MEASURES: dict[str, Measure] = {m.key: m for m in (
	Measure("tx_count", "Số giao dịch", "count", "COUNT(*)", "Số giao dịch duy nhất (đã loại trùng theo event_id)."),
	Measure("total_amount", "Tổng giá trị", "currency", "COALESCE(SUM(amount), 0.0)", "Tổng số tiền của các giao dịch."),
	Measure("avg_amount", "Giá trị trung bình", "currency", "AVG(amount)", "Số tiền trung bình mỗi giao dịch."),
	Measure("flagged_count", "Số giao dịch bị gắn cờ", "count", "COALESCE(SUM(is_flagged), 0)", "Giao dịch bị luật hoặc mô hình gắn cờ."),
	Measure(
		"flag_rate", "Tỷ lệ gắn cờ", "rate",
		lambda d: f"{d.cast_float('SUM(is_flagged)')} / NULLIF(COUNT(*), 0)",
		"Giao dịch bị gắn cờ / tổng giao dịch.",
	),
	Measure("review_count", "Số giao dịch REVIEW", "count", "SUM(CASE WHEN final_action = 'REVIEW' THEN 1 ELSE 0 END)", "Giao dịch có quyết định cuối là REVIEW."),
	Measure("reject_count", "Số giao dịch REJECT", "count", "SUM(CASE WHEN final_action = 'REJECT' THEN 1 ELSE 0 END)", "Giao dịch có quyết định cuối là REJECT."),
	Measure("case_count", "Số hồ sơ điều tra", "count", "COALESCE(SUM(has_case), 0)", "Giao dịch đã có hồ sơ điều tra (Case)."),
	Measure("avg_model_score", "Điểm mô hình trung bình", "score", "AVG(model_score)", "Điểm rủi ro trung bình của mô hình AI (0–1)."),
	Measure("distinct_users", "Số người dùng", "count", "COUNT(DISTINCT user_id)", "Số user_id khác nhau."),
	Measure(
		"confirmed_fraud_count", "Số giao dịch gian lận", "count", "SUM(CASE WHEN effective_label = 1 THEN 1 ELSE 0 END)",
		"Giao dịch có nhãn gian lận (hồ sơ đã xác minh, hoặc nhãn tập dữ liệu nếu bật fallback).", requires_label=True,
	),
	Measure(
		"confirmed_fraud_amount", "Giá trị gian lận", "currency", "COALESCE(SUM(CASE WHEN effective_label = 1 THEN amount ELSE 0.0 END), 0.0)",
		"Tổng tiền của giao dịch có nhãn gian lận.", requires_label=True,
	),
	Measure(
		"labeled_fraud_rate", "Tỷ lệ gian lận (trên giao dịch có nhãn)", "rate",
		lambda d: f"{d.cast_float('SUM(CASE WHEN effective_label = 1 THEN 1 ELSE 0 END)')} / NULLIF(SUM(CASE WHEN {_LABELED} THEN 1 ELSE 0 END), 0)",
		"Gian lận / giao dịch đã có nhãn. Giao dịch chưa có nhãn không nằm trong mẫu số.",
		requires_label=True, sample_expr=f"SUM(CASE WHEN {_LABELED} THEN 1 ELSE 0 END)",
	),
	Measure(
		"verified_precision", "Precision của cảnh báo", "rate",
		lambda d: (
			f"{d.cast_float('SUM(CASE WHEN is_flagged = 1 AND effective_label = 1 THEN 1 ELSE 0 END)')} "
			f"/ NULLIF(SUM(CASE WHEN is_flagged = 1 AND {_LABELED} THEN 1 ELSE 0 END), 0)"
		),
		"Cảnh báo đúng / cảnh báo đã có nhãn (TP / (TP + FP)).",
		requires_label=True, sample_expr=f"SUM(CASE WHEN is_flagged = 1 AND {_LABELED} THEN 1 ELSE 0 END)",
	),
)}

_AMOUNT_BAND_EXPR = "CASE " + " ".join(
	f"WHEN amount < {high} THEN {idx}" if idx < len(AMOUNT_BRACKET_SPECS) - 1 else f"ELSE {idx}"
	for idx, (_, _, _, high) in enumerate(AMOUNT_BRACKET_SPECS)
) + " END"

AMOUNT_BAND_LABELS: dict[str, str] = {str(idx): label for idx, (_, label, _, _) in enumerate(AMOUNT_BRACKET_SPECS)}

DIMENSIONS: dict[str, Dimension] = {d.key: d for d in (
	Dimension(
		"tx_date", "Ngày giao dịch", lambda d, grain: d.format_date_grain("tx_timestamp", grain),
		"Thời điểm giao dịch, gom theo ngày / tuần / tháng.", kind="time", natural_order=True,
	),
	Dimension(
		"hour_utc", "Giờ trong ngày (UTC)", "hour_utc", "Giờ giao dịch theo UTC (0–23).",
		kind="time", natural_order=True, options=tuple((str(h), f"{h:02d}h") for h in range(24)),
	),
	Dimension(
		"final_action", "Quyết định cuối", _text("final_action"), "ALLOW / REVIEW / REJECT sau khi kết hợp luật và AI.",
		options=(("ALLOW", "ALLOW"), ("REVIEW", "REVIEW"), ("REJECT", "REJECT")),
	),
	Dimension(
		"rule_action", "Hành động của luật", _text("rule_action"), "Hành động do tập luật đề xuất.",
		options=(("ALLOW", "ALLOW"), ("REVIEW", "REVIEW"), ("REJECT", "REJECT")),
	),
	Dimension(
		"label_origin", "Nguồn nhãn", _text("label_origin"), "Nhãn đến từ hồ sơ đã xác minh, nhãn tập dữ liệu hay chưa có nhãn.",
		options=(("VERIFIED_CASE", "Hồ sơ đã xác minh"), ("DATASET_FALLBACK", "Nhãn tập dữ liệu"), ("UNVERIFIED", "Chưa có nhãn")),
	),
	Dimension(
		"case_status", "Trạng thái hồ sơ", _text("case_status"), "Trạng thái Case điều tra.",
		options=tuple((s.value, s.value) for s in CaseStatus),
	),
	Dimension(
		"case_priority", "Mức ưu tiên hồ sơ", _text("case_priority"), "Mức ưu tiên của Case điều tra.",
		options=tuple((r.value, r.value) for r in RiskLevel),
	),
	Dimension("model_version", "Phiên bản mô hình", _text("model_version_id"), "Phiên bản mô hình AI đã chấm điểm giao dịch."),
	Dimension("job_name", "Phiên quét", _text("job_name"), "Tên phiên phát hiện (DetectionJob) gần nhất chấm điểm giao dịch."),
	Dimension(
		"amount_band", "Khoảng số tiền", _AMOUNT_BAND_EXPR, "Nhóm số tiền giao dịch (cùng khoảng với tab Xu hướng & Mẫu hình).",
		natural_order=True, options=tuple(AMOUNT_BAND_LABELS.items()),
	),
	Dimension("merchant_category", "Ngành hàng (MCC)", _text("merchant_category"), "Nhóm ngành hàng của đơn vị chấp nhận thẻ."),
	Dimension("merchant_id", "Merchant", _text("merchant_id"), "Đơn vị chấp nhận thẻ.", high_cardinality=True),
	Dimension("device_id", "Thiết bị", _text("device_id"), "Mã thiết bị.", high_cardinality=True),
	Dimension("ip_address", "Địa chỉ IP", _text("ip_address"), "Địa chỉ IP.", high_cardinality=True),
	Dimension("card_id", "Thẻ", _text("card_id"), "Mã thẻ thanh toán.", high_cardinality=True),
	Dimension("user_id", "Người dùng", _text("user_id"), "Mã người dùng.", high_cardinality=True),
)}


def describe_catalog() -> dict[str, Any]:
	"""Static, JSON-ready catalog for the builder UI (no DuckDB involved)."""
	return {
		"spec_version": SPEC_VERSION,
		"measures": [
			{
				"key": m.key, "label": m.label, "format": m.format, "description": m.description,
				"requires_label": m.requires_label, "has_sample_size": m.sample_expr is not None,
			}
			for m in MEASURES.values()
		],
		"dimensions": [
			{
				"key": d.key, "label": d.label, "description": d.description, "kind": d.kind,
				"high_cardinality": d.high_cardinality,
				"options": [{"value": v, "label": lbl} for v, lbl in d.options] if d.options else None,
			}
			for d in DIMENSIONS.values()
		],
		"chart_types": list(CHART_TYPES),
		"time_grains": list(TIME_GRAINS),
		"filter_ops": list(FILTER_OPS),
		"limits": {
			"max_measures": MAX_MEASURES,
			"max_dimensions": MAX_DIMENSIONS,
			"max_filters": MAX_FILTERS,
			"max_filter_values": MAX_FILTER_VALUES,
			"default_row_limit": DEFAULT_ROW_LIMIT,
			"max_row_limit": MAX_ROW_LIMIT,
			"max_high_cardinality_row_limit": MAX_HIGH_CARDINALITY_ROW_LIMIT,
			"small_sample_threshold": SMALL_SAMPLE_THRESHOLD,
		},
	}
