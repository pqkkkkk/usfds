"""Zero-pandas JsonLogic -> DuckDB SQL predicate compiler for scalable rule backtests (ISS-083, INV-016)."""

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

_STRIPPED_PREFIXES = (
	"raw.",
	"raw_features.",
	"mapped.",
	"mapped_features.",
	"enriched.",
	"enriched_features.",
)
_NUMERIC_TYPES = {
	"TINYINT",
	"SMALLINT",
	"INTEGER",
	"INT",
	"INT1",
	"INT2",
	"INT4",
	"INT8",
	"BIGINT",
	"HUGEINT",
	"UTINYINT",
	"USMALLINT",
	"UINTEGER",
	"UBIGINT",
	"UHUGEINT",
	"FLOAT",
	"FLOAT4",
	"FLOAT8",
	"DOUBLE",
	"REAL",
}
_INT_TYPES = {
	"TINYINT",
	"SMALLINT",
	"INTEGER",
	"INT",
	"INT1",
	"INT2",
	"INT4",
	"INT8",
	"BIGINT",
	"HUGEINT",
	"UTINYINT",
	"USMALLINT",
	"UINTEGER",
	"UBIGINT",
	"UHUGEINT",
}
_BOOL_TYPES = {"BOOLEAN", "BOOL"}
_VARCHAR_TYPES = {"VARCHAR", "TEXT", "STRING", "CHAR", "BPCHAR"}
# Patterns unsupported by DuckDB's RE2 engine -> fall back to Python `re.search` via PyArrow batches.
_NON_RE2_PATTERN_RE = re.compile(r"\(\?[=!<]|\\[1-9]")


def _quote_ident(name: str) -> str:
	return '"' + str(name).replace('"', '""') + '"'


def _is_numeric_duckdb_type(duckdb_type: str) -> bool:
	upper = str(duckdb_type or "").strip().upper()
	return upper in _NUMERIC_TYPES or upper.startswith(("DECIMAL", "NUMERIC"))


def _is_integer_duckdb_type(duckdb_type: str) -> bool:
	return str(duckdb_type or "").strip().upper() in _INT_TYPES


def _is_bool_duckdb_type(duckdb_type: str) -> bool:
	return str(duckdb_type or "").strip().upper() in _BOOL_TYPES


def _is_varchar_duckdb_type(duckdb_type: str) -> bool:
	upper = str(duckdb_type or "").strip().upper()
	return upper in _VARCHAR_TYPES or upper.startswith("VARCHAR")


def _is_scalar_literal(value: Any) -> bool:
	return value is None or isinstance(value, (bool, int, float, str))


def _is_finite_number(value: Any) -> bool:
	return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_var_node(node: Any) -> bool:
	return isinstance(node, dict) and len(node) == 1 and "var" in node


def _resolve_var_column(
	var_spec: Any,
	column_types: Dict[str, str],
	resolved_id_col: Optional[str] = None,
) -> Optional[Tuple[str, str]]:
	"""Resolve a simple JsonLogic `var` node to `(column_name, duckdb_type)` or None to trigger fallback."""
	if isinstance(var_spec, list):
		# Default values alter NULL semantics -> handle in Python batch fallback
		if len(var_spec) != 1:
			return None
		var_path = var_spec[0]
	else:
		var_path = var_spec

	if not isinstance(var_path, str):
		return None
	path = var_path.strip()
	if not path:
		return None

	for prefix in _STRIPPED_PREFIXES:
		if path.startswith(prefix):
			path = path[len(prefix):]
			break

	if path in column_types:
		return path, column_types[path]
	if path == "transaction_id" and resolved_id_col and resolved_id_col in column_types:
		return resolved_id_col, column_types[resolved_id_col]
	return None


def _compile_bool_expr(
	node: Any,
	column_types: Dict[str, str],
	params: List[Any],
	resolved_id_col: Optional[str] = None,
) -> Optional[str]:
	if isinstance(node, bool):
		return "TRUE" if node else "FALSE"
	if not isinstance(node, dict) or len(node) != 1:
		return None

	op, raw_args = next(iter(node.items()))
	args = raw_args if isinstance(raw_args, list) else [raw_args]

	if op == "and":
		if not args:
			return "TRUE"
		compiled = [_compile_bool_expr(a, column_types, params, resolved_id_col) for a in args]
		if any(c is None for c in compiled):
			return None
		return "(" + " AND ".join(f"COALESCE({c}, FALSE)" for c in compiled) + ")"

	if op == "or":
		if not args:
			return "FALSE"
		compiled = [_compile_bool_expr(a, column_types, params, resolved_id_col) for a in args]
		if any(c is None for c in compiled):
			return None
		return "(" + " OR ".join(f"COALESCE({c}, FALSE)" for c in compiled) + ")"

	if op == "!":
		if len(args) != 1:
			return None
		# Special fast path for truthiness negation of a column (numeric 0 / empty string / NULL -> TRUE)
		if _is_var_node(args[0]):
			resolved = _resolve_var_column(args[0]["var"], column_types, resolved_id_col)
			if resolved is None:
				return None
			col_name, col_type = resolved
			col_ident = _quote_ident(col_name)
			if _is_bool_duckdb_type(col_type):
				return f"NOT COALESCE({col_ident}, FALSE)"
			if _is_numeric_duckdb_type(col_type):
				return f"({col_ident} IS NULL OR isnan(CAST({col_ident} AS DOUBLE)) OR {col_ident} = 0)"
			if _is_varchar_duckdb_type(col_type):
				return f"({col_ident} IS NULL OR {col_ident} = '')"
			return None
		sub = _compile_bool_expr(args[0], column_types, params, resolved_id_col)
		if sub is None:
			return None
		return f"(NOT COALESCE({sub}, FALSE))"

	if op == "!!":
		if len(args) != 1:
			return None
		if _is_var_node(args[0]):
			resolved = _resolve_var_column(args[0]["var"], column_types, resolved_id_col)
			if resolved is None:
				return None
			col_name, col_type = resolved
			col_ident = _quote_ident(col_name)
			if _is_bool_duckdb_type(col_type):
				return f"COALESCE({col_ident}, FALSE)"
			if _is_numeric_duckdb_type(col_type):
				return f"({col_ident} IS NOT NULL AND NOT isnan(CAST({col_ident} AS DOUBLE)) AND {col_ident} <> 0)"
			if _is_varchar_duckdb_type(col_type):
				return f"({col_ident} IS NOT NULL AND {col_ident} <> '')"
			return None
		sub = _compile_bool_expr(args[0], column_types, params, resolved_id_col)
		if sub is None:
			return None
		return f"COALESCE({sub}, FALSE)"

	if op in ("==", "===", "!=", "!=="):
		if len(args) != 2:
			return None
		return _compile_equality(op, args[0], args[1], column_types, params, resolved_id_col)

	if op in (">", ">=", "<", "<="):
		if len(args) == 2:
			return _compile_comparison(op, args[0], args[1], column_types, params, resolved_id_col)
		if op in ("<", "<=") and len(args) == 3:
			left = _compile_comparison(op, args[0], args[1], column_types, params, resolved_id_col)
			right = _compile_comparison(op, args[1], args[2], column_types, params, resolved_id_col)
			if left is None or right is None:
				return None
			return f"(COALESCE({left}, FALSE) AND COALESCE({right}, FALSE))"
		return None

	if op == "in":
		if len(args) != 2:
			return None
		return _compile_in(args[0], args[1], column_types, params, resolved_id_col)

	if op == "regex":
		if len(args) != 2:
			return None
		pattern, target = args[0], args[1]
		if not isinstance(pattern, str) or not _is_var_node(target):
			return None
		if _NON_RE2_PATTERN_RE.search(pattern):
			return None
		resolved = _resolve_var_column(target["var"], column_types, resolved_id_col)
		if resolved is None:
			return None
		col_name, _ = resolved
		params.append(pattern)
		return f"COALESCE(regexp_matches(CAST({_quote_ident(col_name)} AS VARCHAR), ?), FALSE)"

	return None


def _compile_equality(
	op: str,
	left: Any,
	right: Any,
	column_types: Dict[str, str],
	params: List[Any],
	resolved_id_col: Optional[str],
) -> Optional[str]:
	is_neg = op in ("!=", "!==")
	strict = op in ("===", "!==")

	# Normalize so `var` is on the left
	if _is_var_node(right) and not _is_var_node(left):
		left, right = right, left

	if not _is_var_node(left) or not _is_scalar_literal(right):
		return None

	resolved = _resolve_var_column(left["var"], column_types, resolved_id_col)
	if resolved is None:
		return None
	col_name, col_type = resolved
	col_ident = _quote_ident(col_name)

	if right is None:
		return f"({col_ident} IS NOT NULL)" if is_neg else f"({col_ident} IS NULL)"

	if isinstance(right, bool):
		# Loose bool-vs-numeric falls back: JsonLogicEvaluator compares str(1) != str(True)
		if _is_bool_duckdb_type(col_type):
			params.append(right)
			sql_op = "<>" if is_neg else "="
			return f"COALESCE({col_ident} {sql_op} ?, {'TRUE' if is_neg else 'FALSE'})"
		return None

	if _is_finite_number(right):
		if not _is_numeric_duckdb_type(col_type):
			return None
		# Match Python JsonLogicEvaluator.evaluate loose str(a) == str(b) semantics (e.g. 10 != 10.0 as str)
		col_is_int = _is_integer_duckdb_type(col_type)
		lit_is_int = isinstance(right, int)
		if not strict and col_is_int != lit_is_int:
			return None
		num_val = float(right)
		sql_op = "<>" if is_neg else "="
		params.append(num_val)
		return (
			f"CASE WHEN {col_ident} IS NULL THEN {'TRUE' if is_neg else 'FALSE'} "
			f"WHEN isnan(CAST({col_ident} AS DOUBLE)) THEN {'TRUE' if is_neg else 'FALSE'} "
			f"ELSE CAST({col_ident} AS DOUBLE) {sql_op} ? END"
		)

	if isinstance(right, str):
		# Numeric-vs-str falls back: JsonLogicEvaluator compares str(a) == str(b) (e.g. "10.00" != 10)
		if _is_numeric_duckdb_type(col_type) or not _is_varchar_duckdb_type(col_type):
			return None
		params.append(right)
		sql_op = "<>" if is_neg else "="
		return (
			f"CASE WHEN {col_ident} IS NULL THEN {'TRUE' if is_neg else 'FALSE'} "
			f"ELSE {col_ident} {sql_op} ? END"
		)

	return None


def _compile_comparison(
	op: str,
	left: Any,
	right: Any,
	column_types: Dict[str, str],
	params: List[Any],
	resolved_id_col: Optional[str],
) -> Optional[str]:
	left_is_var = _is_var_node(left)
	right_is_var = _is_var_node(right)

	if left_is_var and _is_finite_number(right):
		resolved = _resolve_var_column(left["var"], column_types, resolved_id_col)
		if resolved is None:
			return None
		col_name, col_type = resolved
		col_ident = _quote_ident(col_name)
		cast_expr = (
			f"CAST({col_ident} AS DOUBLE)"
			if (_is_numeric_duckdb_type(col_type) or _is_bool_duckdb_type(col_type))
			else f"TRY_CAST({col_ident} AS DOUBLE)"
		)
		params.append(float(right))
		return (
			f"COALESCE({cast_expr} IS NOT NULL AND NOT isnan({cast_expr}) AND {cast_expr} {op} ?, FALSE)"
		)

	if right_is_var and _is_finite_number(left):
		resolved = _resolve_var_column(right["var"], column_types, resolved_id_col)
		if resolved is None:
			return None
		col_name, col_type = resolved
		col_ident = _quote_ident(col_name)
		cast_expr = (
			f"CAST({col_ident} AS DOUBLE)"
			if (_is_numeric_duckdb_type(col_type) or _is_bool_duckdb_type(col_type))
			else f"TRY_CAST({col_ident} AS DOUBLE)"
		)
		params.append(float(left))
		return (
			f"COALESCE({cast_expr} IS NOT NULL AND NOT isnan({cast_expr}) AND ? {op} {cast_expr}, FALSE)"
		)

	if left_is_var and isinstance(right, str):
		resolved = _resolve_var_column(left["var"], column_types, resolved_id_col)
		if resolved is None:
			return None
		col_name, col_type = resolved
		if _is_numeric_duckdb_type(col_type):
			try:
				num_val = float(right)
			except ValueError:
				return None
			if not math.isfinite(num_val):
				return None
			col_ident = _quote_ident(col_name)
			params.append(num_val)
			return (
				f"COALESCE(NOT isnan(CAST({col_ident} AS DOUBLE)) AND CAST({col_ident} AS DOUBLE) {op} ?, FALSE)"
			)
		if not _is_varchar_duckdb_type(col_type):
			return None
		col_ident = _quote_ident(col_name)
		params.append(right)
		return f"COALESCE({col_ident} {op} ?, FALSE)"

	return None


def _compile_in(
	needle: Any,
	haystack: Any,
	column_types: Dict[str, str],
	params: List[Any],
	resolved_id_col: Optional[str],
) -> Optional[str]:
	if not _is_var_node(needle):
		return None
	resolved = _resolve_var_column(needle["var"], column_types, resolved_id_col)
	if resolved is None:
		return None
	col_name, col_type = resolved
	col_ident = _quote_ident(col_name)

	if isinstance(haystack, str):
		# JsonLogic {"in": [needle, haystack]} checks needle in haystack -> DuckDB contains(haystack, needle)
		if not _is_varchar_duckdb_type(col_type):
			return None
		params.append(haystack)
		return f"COALESCE(contains(?, {col_ident}), FALSE)"

	if isinstance(haystack, (list, tuple)):
		if not haystack:
			return "FALSE"
		if not all(_is_scalar_literal(item) and not isinstance(item, bool) for item in haystack):
			return None
		non_null = [item for item in haystack if item is not None]
		if not non_null:
			return "FALSE"
		if all(_is_finite_number(x) for x in non_null) and _is_numeric_duckdb_type(col_type):
			placeholders = ", ".join("?" for _ in non_null)
			params.extend(float(x) for x in non_null)
			return (
				f"({col_ident} IS NOT NULL AND NOT isnan(CAST({col_ident} AS DOUBLE)) "
				f"AND CAST({col_ident} AS DOUBLE) IN ({placeholders}))"
			)
		if all(isinstance(x, str) for x in non_null) and _is_varchar_duckdb_type(col_type):
			placeholders = ", ".join("?" for _ in non_null)
			params.extend(non_null)
			return f"({col_ident} IS NOT NULL AND {col_ident} IN ({placeholders}))"
		return None

	return None


def compile_jsonlogic_to_duckdb_sql(
	condition: Dict[str, Any],
	column_types: Dict[str, str],
	resolved_id_col: Optional[str] = None,
) -> Optional[Tuple[str, List[Any]]]:
	"""Compile a JsonLogic condition into `(where_sql, params)` for DuckDB, or `None` if fallback is required."""
	if not isinstance(condition, dict) or not condition:
		return None
	params: List[Any] = []
	sql = _compile_bool_expr(condition, column_types, params, resolved_id_col=resolved_id_col)
	if sql is None:
		return None
	return f"COALESCE({sql}, FALSE)", params


def extract_referenced_var_names(condition: Any) -> List[str]:
	"""Collect bare column/feature names referenced via JsonLogic `var` nodes."""
	found: List[str] = []

	def _walk(node: Any) -> None:
		if isinstance(node, dict):
			for k, v in node.items():
				if k == "var":
					raw = v[0] if isinstance(v, list) and v else v
					if isinstance(raw, str) and raw.strip():
						p = raw.strip()
						for prefix in _STRIPPED_PREFIXES:
							if p.startswith(prefix):
								p = p[len(prefix):]
								break
						found.append(p)
				else:
					_walk(v)
		elif isinstance(node, list):
			for item in node:
				_walk(item)

	_walk(condition)
	return found


__all__ = ["compile_jsonlogic_to_duckdb_sql", "extract_referenced_var_names"]
