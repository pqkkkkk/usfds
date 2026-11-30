"""Compiles a validated `CustomReportSpec` into a parameterized DuckDB query over `v_transactions` (ISS-069).

Only identifiers/expressions from the catalog and whitelisted literals (time grain, integer limit) are inlined;
every user-supplied filter value is a bound `?` parameter.
"""
from dataclasses import dataclass
from typing import Any

from usfds_core.services.insight_report.custom_report.catalog import DIMENSIONS, MEASURES
from usfds_core.services.insight_report.custom_report.spec import CustomReportSpec

SAMPLE_COLUMN_PREFIX = "__n_"


@dataclass(frozen=True)
class CompiledQuery:
	sql: str
	params: list[str]
	columns: list[dict[str, Any]]  # visible columns, in SELECT order
	sample_columns: dict[str, str]  # hidden `__n_<measure>` column -> measure key
	row_limit: int


def _dimension_expr(key: str, spec: CustomReportSpec, grain: str = "") -> str:
	return DIMENSIONS[key].expr.replace("{grain}", grain or spec.time_grain)


def _order_by(spec: CustomReportSpec) -> str:
	if not spec.dimensions:
		return ""
	selected = [*spec.dimensions, *spec.measures]
	if spec.sort_key:
		position = selected.index(spec.sort_key) + 1
		first = f"{position} {spec.sort_direction.upper()} NULLS LAST"
	elif DIMENSIONS[spec.dimensions[0]].natural_order:
		first = "1 ASC NULLS LAST"
	else:
		first = f"{len(spec.dimensions) + 1} DESC NULLS LAST"
	tie_breakers = ", ".join(f"{i + 1} ASC NULLS LAST" for i in range(len(spec.dimensions)))
	return f" ORDER BY {first}, {tie_breakers}"


def compile_spec(spec: CustomReportSpec) -> CompiledQuery:
	select_parts: list[str] = []
	columns: list[dict[str, Any]] = []
	for key in spec.dimensions:
		dim = DIMENSIONS[key]
		select_parts.append(f'{_dimension_expr(key, spec)} AS "{key}"')
		columns.append({"key": key, "label": dim.label, "kind": "dimension", "format": "text"})
	sample_columns: dict[str, str] = {}
	for key in spec.measures:
		measure = MEASURES[key]
		select_parts.append(f'{measure.expr} AS "{key}"')
		columns.append({"key": key, "label": measure.label, "kind": "measure", "format": measure.format})
	for key in spec.measures:
		if MEASURES[key].sample_expr:
			alias = f"{SAMPLE_COLUMN_PREFIX}{key}"
			select_parts.append(f'{MEASURES[key].sample_expr} AS "{alias}"')
			sample_columns[alias] = key

	where_parts: list[str] = []
	params: list[str] = []
	for flt in spec.filters:
		# A `tx_date` filter compares calendar days unless the user also groups by `tx_date` at a coarser grain.
		grain = spec.time_grain if "tx_date" in spec.dimensions else "day"
		target = f"COALESCE(CAST({_dimension_expr(flt.dimension, spec, grain)} AS VARCHAR), '')"
		if flt.op == "eq":
			where_parts.append(f"{target} = ?")
		else:
			placeholders = ", ".join("?" for _ in flt.values)
			where_parts.append(f"{target} {'NOT IN' if flt.op == 'not_in' else 'IN'} ({placeholders})")
		params.extend(flt.values)

	sql = f"SELECT {', '.join(select_parts)} FROM v_transactions"
	if where_parts:
		sql += f" WHERE {' AND '.join(where_parts)}"
	if spec.dimensions:
		sql += f" GROUP BY {', '.join(str(i + 1) for i in range(len(spec.dimensions)))}"
	sql += _order_by(spec)
	sql += f" LIMIT {int(spec.limit) + 1}"
	return CompiledQuery(sql=sql, params=params, columns=columns, sample_columns=sample_columns, row_limit=spec.limit)
