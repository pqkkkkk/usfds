"""Custom report spec: parsing + validation against the governed catalog (ISS-069)."""
from dataclasses import dataclass, field
from typing import Any, Optional

from usfds_core.services.insight_report.custom_report.catalog import (
	CHART_TYPES,
	DEFAULT_ROW_LIMIT,
	DIMENSIONS,
	FILTER_OPS,
	MAX_DIMENSIONS,
	MAX_FILTER_VALUE_LENGTH,
	MAX_FILTER_VALUES,
	MAX_FILTERS,
	MAX_HIGH_CARDINALITY_ROW_LIMIT,
	MAX_MEASURES,
	MAX_ROW_LIMIT,
	MEASURES,
	SPEC_VERSION,
	TIME_GRAINS,
)

_ALLOWED_KEYS = {"spec_version", "measures", "dimensions", "time_grain", "filters", "sort", "limit", "chart_type"}


@dataclass(frozen=True)
class CustomReportFilter:
	dimension: str
	op: str
	values: tuple[str, ...]


@dataclass(frozen=True)
class CustomReportSpec:
	measures: tuple[str, ...]
	chart_type: str
	dimensions: tuple[str, ...] = ()
	time_grain: str = "day"
	filters: tuple[CustomReportFilter, ...] = ()
	sort_key: Optional[str] = None
	sort_direction: str = "desc"
	limit: int = DEFAULT_ROW_LIMIT
	spec_version: int = SPEC_VERSION

	def to_dict(self) -> dict[str, Any]:
		data: dict[str, Any] = {
			"spec_version": self.spec_version,
			"measures": list(self.measures),
			"dimensions": list(self.dimensions),
			"time_grain": self.time_grain,
			"filters": [{"dimension": f.dimension, "op": f.op, "values": list(f.values)} for f in self.filters],
			"limit": self.limit,
			"chart_type": self.chart_type,
		}
		if self.sort_key:
			data["sort"] = {"key": self.sort_key, "direction": self.sort_direction}
		return data


def _key_list(raw: Any, name: str, catalog: dict[str, Any], label: str) -> tuple[str, ...]:
	if raw is None:
		raw = []
	if not isinstance(raw, (list, tuple)) or not all(isinstance(k, str) for k in raw):
		raise ValueError(f"'{name}' phải là danh sách khóa.")
	unknown = [k for k in raw if k not in catalog]
	if unknown:
		raise ValueError(f"{label} không hợp lệ: {', '.join(repr(k[:60]) for k in unknown)}.")
	if len(set(raw)) != len(raw):
		raise ValueError(f"'{name}' không được chứa khóa trùng lặp.")
	return tuple(raw)


def _parse_filter(raw: Any) -> CustomReportFilter:
	if not isinstance(raw, dict):
		raise ValueError("Mỗi bộ lọc phải là một đối tượng.")
	dimension, op, values = raw.get("dimension"), raw.get("op"), raw.get("values")
	if not isinstance(dimension, str) or dimension not in DIMENSIONS:
		raise ValueError(f"Chiều lọc không hợp lệ: {str(dimension)[:60]!r}.")
	if not isinstance(op, str) or op not in FILTER_OPS:
		raise ValueError(f"Toán tử lọc không hợp lệ: {str(op)[:20]!r}.")
	if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= MAX_FILTER_VALUES:
		raise ValueError(f"Bộ lọc cần từ 1 đến {MAX_FILTER_VALUES} giá trị.")
	if op == "eq" and len(values) != 1:
		raise ValueError("Toán tử 'eq' chỉ nhận đúng 1 giá trị.")
	clean: list[str] = []
	for value in values:
		if isinstance(value, bool) or not isinstance(value, (str, int, float)):
			raise ValueError("Giá trị lọc phải là chuỗi hoặc số.")
		text = str(value)
		if len(text) > MAX_FILTER_VALUE_LENGTH:
			raise ValueError(f"Giá trị lọc dài tối đa {MAX_FILTER_VALUE_LENGTH} ký tự.")
		clean.append(text)
	return CustomReportFilter(dimension=dimension, op=op, values=tuple(clean))


def validate_spec(raw: Any) -> CustomReportSpec:
	"""Parse and validate a user-supplied spec. Raises `ValueError` (Vietnamese message) on any violation."""
	if not isinstance(raw, dict):
		raise ValueError("Cấu hình báo cáo phải là một đối tượng JSON.")
	extra = set(raw) - _ALLOWED_KEYS
	if extra:
		raise ValueError(f"Cấu hình có trường không được hỗ trợ: {', '.join(sorted(str(k)[:40] for k in extra))}.")
	if raw.get("spec_version", SPEC_VERSION) != SPEC_VERSION:
		raise ValueError(f"Chỉ hỗ trợ spec_version = {SPEC_VERSION}.")

	measures = _key_list(raw.get("measures"), "measures", MEASURES, "Chỉ số")
	dimensions = _key_list(raw.get("dimensions"), "dimensions", DIMENSIONS, "Chiều phân tích")
	if not 1 <= len(measures) <= MAX_MEASURES:
		raise ValueError(f"Cần chọn từ 1 đến {MAX_MEASURES} chỉ số.")
	if len(dimensions) > MAX_DIMENSIONS:
		raise ValueError(f"Chỉ được chọn tối đa {MAX_DIMENSIONS} chiều phân tích.")

	chart_type = raw.get("chart_type")
	if chart_type not in CHART_TYPES:
		raise ValueError(f"Loại biểu đồ không hợp lệ: {str(chart_type)[:20]!r}.")
	time_grain = raw.get("time_grain", "day")
	if time_grain not in TIME_GRAINS:
		raise ValueError(f"Độ chi tiết thời gian không hợp lệ: {str(time_grain)[:20]!r}.")

	limit = raw.get("limit", DEFAULT_ROW_LIMIT)
	if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_ROW_LIMIT:
		raise ValueError(f"Giới hạn số dòng phải từ 1 đến {MAX_ROW_LIMIT}.")

	raw_filters = raw.get("filters") or []
	if not isinstance(raw_filters, (list, tuple)) or len(raw_filters) > MAX_FILTERS:
		raise ValueError(f"Chỉ được dùng tối đa {MAX_FILTERS} bộ lọc.")
	filters = tuple(_parse_filter(f) for f in raw_filters)

	sort_key: Optional[str] = None
	sort_direction = "desc"
	raw_sort = raw.get("sort")
	if raw_sort is not None:
		if not isinstance(raw_sort, dict):
			raise ValueError("'sort' phải là đối tượng {key, direction}.")
		sort_key = raw_sort.get("key")
		sort_direction = raw_sort.get("direction", "desc")
		if sort_key not in measures and sort_key not in dimensions:
			raise ValueError("Khóa sắp xếp phải là một chỉ số hoặc chiều đã chọn.")
		if sort_direction not in ("asc", "desc"):
			raise ValueError("Chiều sắp xếp phải là 'asc' hoặc 'desc'.")

	_validate_chart_rules(chart_type, measures, dimensions)
	if any(DIMENSIONS[d].high_cardinality for d in dimensions):
		if sort_key not in measures:
			raise ValueError("Chiều có nhiều giá trị (merchant, thiết bị, IP, thẻ, user) bắt buộc sắp xếp theo một chỉ số.")
		if limit > MAX_HIGH_CARDINALITY_ROW_LIMIT:
			raise ValueError(f"Chiều có nhiều giá trị chỉ cho phép tối đa {MAX_HIGH_CARDINALITY_ROW_LIMIT} dòng.")

	return CustomReportSpec(
		measures=measures, chart_type=chart_type, dimensions=dimensions, time_grain=time_grain,
		filters=filters, sort_key=sort_key, sort_direction=sort_direction, limit=limit,
	)


def _validate_chart_rules(chart_type: str, measures: tuple[str, ...], dimensions: tuple[str, ...]) -> None:
	n_dim = len(dimensions)
	if chart_type == "KPI" and n_dim != 0:
		raise ValueError("Biểu đồ KPI không dùng chiều phân tích.")
	if chart_type in ("BAR", "LINE") and not 1 <= n_dim <= MAX_DIMENSIONS:
		raise ValueError(f"Biểu đồ {chart_type} cần từ 1 đến {MAX_DIMENSIONS} chiều phân tích.")
	if chart_type == "PIE" and (n_dim != 1 or len(measures) != 1):
		raise ValueError("Biểu đồ tròn cần đúng 1 chiều và 1 chỉ số.")
	if chart_type == "LINE" and DIMENSIONS[dimensions[0]].kind != "time":
		raise ValueError("Biểu đồ đường cần chiều đầu tiên là thời gian (ngày giao dịch hoặc giờ).")
