"""Compiles a validated `CustomReportSpec` into a parameterized portable OLAP query over `v_transactions` (ISS-069).

Only identifiers/expressions from the catalog and whitelisted literals (time grain, integer limit) are inlined;
every user-supplied filter value is a bound `:pN` parameter.
"""
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from usfds_core.services.insight_report.custom_report.catalog import DIMENSIONS, MEASURES
from usfds_core.services.insight_report.custom_report.spec import CustomReportSpec
from usfds_core.services.insight_report.olap_ports import ISqlDialect

SAMPLE_COLUMN_PREFIX = "__n_"


class _DefaultDuckDBDialect(ISqlDialect):
	"""Pure-string DuckDB dialect fallback used when compile_spec() is called without an active session."""

	def format_date_day(self, col: str) -> str:
		return f"strftime({col}, '%Y-%m-%d')"

	def format_date_grain(self, col: str, grain: str) -> str:
		if grain not in ("day", "week", "month"):
			raise ValueError(f"Unsupported time grain: {grain}")
		return f"strftime(date_trunc('{grain}', {col}), '%Y-%m-%d')"

	def cast_float(self, expr: str) -> str:
		return f"CAST({expr} AS DOUBLE)"

	def cast_str(self, expr: str) -> str:
		return f"CAST({expr} AS VARCHAR)"

	def cast_int(self, expr: str) -> str:
		return f"CAST({expr} AS INTEGER)"

	def safe_cast_timestamp(self, expr: str) -> str:
		return f"TRY_CAST({expr} AS TIMESTAMP)"

	def array_length(self, col: str) -> str:
		return f"COALESCE(len({col}), 0)"

	def array_first(self, col: str) -> str:
		return f"list_extract({col}, 1)"

	def unnest_rule_codes_subquery(self, table: str, cols: Sequence[str], where: Optional[str] = None) -> str:
		col_list = ", ".join(cols)
		where_sql = f" WHERE {where}" if where else ""
		return f"(SELECT unnest(rule_codes) AS code, {col_list} FROM {table}{where_sql})"


_DEFAULT_DIALECT = _DefaultDuckDBDialect()


@dataclass(frozen=True)
class CompiledQuery:
	sql: str
	params: dict[str, str]
	columns: list[dict[str, Any]]  # visible columns, in SELECT order
	sample_columns: dict[str, str]  # hidden `__n_<measure>` column -> measure key
	row_limit: int


def _dimension_expr(key: str, spec: CustomReportSpec, dialect: ISqlDialect, grain: str = "") -> str:
	return DIMENSIONS[key].render_expr(dialect, grain or spec.time_grain)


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


def compile_spec(spec: CustomReportSpec, dialect: Optional[ISqlDialect] = None) -> CompiledQuery:
	d = dialect or _DEFAULT_DIALECT
	select_parts: list[str] = []
	columns: list[dict[str, Any]] = []
	for key in spec.dimensions:
		dim = DIMENSIONS[key]
		select_parts.append(f'{_dimension_expr(key, spec, d)} AS "{key}"')
		columns.append({"key": key, "label": dim.label, "kind": "dimension", "format": "text"})
	sample_columns: dict[str, str] = {}
	for key in spec.measures:
		measure = MEASURES[key]
		select_parts.append(f'{measure.render_expr(d)} AS "{key}"')
		columns.append({"key": key, "label": measure.label, "kind": "measure", "format": measure.format})
	for key in spec.measures:
		sample_sql = MEASURES[key].render_sample_expr(d)
		if sample_sql is not None:
			alias = f"{SAMPLE_COLUMN_PREFIX}{key}"
			select_parts.append(f'{sample_sql} AS "{alias}"')
			sample_columns[alias] = key

	where_parts: list[str] = []
	params: dict[str, str] = {}
	param_idx = 0
	for flt in spec.filters:
		# A `tx_date` filter compares calendar days unless the user also groups by `tx_date` at a coarser grain.
		grain = spec.time_grain if "tx_date" in spec.dimensions else "day"
		target = f"COALESCE({d.cast_str(_dimension_expr(flt.dimension, spec, d, grain))}, '')"
		if flt.op == "eq":
			p_name = f"p{param_idx}"
			param_idx += 1
			where_parts.append(f"{target} = :{p_name}")
			params[p_name] = flt.values[0]
		else:
			placeholders: list[str] = []
			for val in flt.values:
				p_name = f"p{param_idx}"
				param_idx += 1
				placeholders.append(f":{p_name}")
				params[p_name] = val
			where_parts.append(f"{target} {'NOT IN' if flt.op == 'not_in' else 'IN'} ({', '.join(placeholders)})")

	sql = f"SELECT {', '.join(select_parts)} FROM v_transactions"
	if where_parts:
		sql += f" WHERE {' AND '.join(where_parts)}"
	if spec.dimensions:
		sql += f" GROUP BY {', '.join(str(i + 1) for i in range(len(spec.dimensions)))}"
	sql += _order_by(spec)
	sql += f" LIMIT {int(spec.limit) + 1}"
	return CompiledQuery(sql=sql, params=params, columns=columns, sample_columns=sample_columns, row_limit=spec.limit)
