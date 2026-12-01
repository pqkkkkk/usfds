"""M1 acceptance tests for the custom report semantic layer: spec validation + SQL compilation (ISS-069)."""
import pytest

from usfds_core.services.insight_report.custom_report.compiler import compile_spec
from usfds_core.services.insight_report.custom_report.spec import validate_spec


def _spec(**overrides):
	base = {"measures": ["tx_count"], "dimensions": ["final_action"], "chart_type": "BAR"}
	base.update(overrides)
	return base


def test_compile_rejects_unknown_measure_or_dimension_key():
	"""ISS-069: only catalog keys are accepted; an injection attempt never reaches SQL generation."""
	with pytest.raises(ValueError):
		validate_spec(_spec(measures=["amount; DROP TABLE v_transactions"]))
	with pytest.raises(ValueError):
		validate_spec(_spec(dimensions=["final_action, (SELECT 1)"]))
	with pytest.raises(ValueError):
		validate_spec(_spec(filters=[{"dimension": "1=1 --", "op": "eq", "values": ["x"]}]))
	with pytest.raises(ValueError):
		validate_spec(_spec(time_grain="year", dimensions=["tx_date"], chart_type="LINE"))
	with pytest.raises(ValueError):
		validate_spec(_spec(sort={"key": "amount", "direction": "desc"}))
	with pytest.raises(ValueError):
		validate_spec(_spec(sort={"key": "tx_count", "direction": "sideways"}))


def test_compile_binds_filter_values_as_parameters():
	"""ISS-069: filter values are bound `:pN` parameters; they never appear in the SQL text."""
	spec = validate_spec(_spec(
		filters=[
			{"dimension": "merchant_category", "op": "in", "values": ["a'--", "b"]},
			{"dimension": "final_action", "op": "not_in", "values": ["ALLOW"]},
		],
	))
	query = compile_spec(spec)
	assert "a'--" not in query.sql and "ALLOW" not in query.sql
	assert query.params == {"p0": "a'--", "p1": "b", "p2": "ALLOW"}
	for p_name in query.params:
		assert f":{p_name}" in query.sql
	assert "v_transactions" in query.sql
	assert [c["key"] for c in query.columns] == ["final_action", "tx_count"]
	assert [c["kind"] for c in query.columns] == ["dimension", "measure"]


def test_validate_enforces_chart_type_rules_and_limits():
	"""ISS-069: chart/dimension compatibility, count limits and high-cardinality guards."""
	invalid_specs = [
		_spec(chart_type="PIE", dimensions=["final_action", "rule_action"]),  # PIE needs exactly 1 dimension
		_spec(chart_type="PIE", measures=["tx_count", "total_amount"]),  # PIE needs exactly 1 measure
		_spec(chart_type="LINE", dimensions=["final_action"]),  # LINE needs a time-like first dimension
		_spec(chart_type="KPI", dimensions=["final_action"]),  # KPI has no dimension
		_spec(chart_type="BAR", dimensions=[]),  # BAR needs 1..2 dimensions
		_spec(chart_type="BAR", dimensions=["final_action", "rule_action", "case_status"]),  # max 2 dimensions
		_spec(measures=["tx_count", "total_amount", "avg_amount", "flag_rate"]),  # max 3 measures
		_spec(measures=[]),  # at least 1 measure
		_spec(dimensions=["merchant_id"]),  # high cardinality without sort
		_spec(dimensions=["merchant_id"], sort={"key": "tx_count", "direction": "desc"}, limit=51),  # high-card limit > 50
		_spec(limit=501),
		_spec(limit=0),
		_spec(filters=[{"dimension": "final_action", "op": "eq", "values": ["ALLOW"]}] * 6),  # max 5 filters
		_spec(filters=[{"dimension": "final_action", "op": "in", "values": []}]),
		_spec(filters=[{"dimension": "final_action", "op": "eq", "values": ["ALLOW", "REJECT"]}]),
		_spec(filters=[{"dimension": "final_action", "op": "in", "values": [str(i) for i in range(101)]}]),
		_spec(chart_type="DONUT"),
		_spec(sort={"key": "total_amount", "direction": "desc"}),  # sort key must be a selected column
	]
	for raw in invalid_specs:
		with pytest.raises(ValueError):
			validate_spec(raw)

	valid_specs = [
		_spec(chart_type="KPI", dimensions=[], measures=["tx_count", "total_amount", "flag_rate"]),
		_spec(chart_type="LINE", dimensions=["tx_date"], time_grain="week"),
		_spec(chart_type="LINE", dimensions=["hour_utc", "final_action"]),
		_spec(chart_type="PIE", dimensions=["case_priority"]),
		_spec(chart_type="TABLE", dimensions=[]),
		_spec(dimensions=["merchant_id"], sort={"key": "tx_count", "direction": "desc"}, limit=50),
	]
	for raw in valid_specs:
		compile_spec(validate_spec(raw))


def test_compile_time_grain_whitelisted_and_high_cardinality_limit_is_capped():
	"""ISS-069: time grain is a whitelisted literal; the query asks for limit + 1 rows to detect truncation."""
	query = compile_spec(validate_spec(_spec(chart_type="LINE", dimensions=["tx_date"], time_grain="month", limit=20)))
	assert "date_trunc('month'" in query.sql
	assert query.sql.rstrip().endswith("LIMIT 21")


def test_validate_rejects_non_string_filter_dimension_and_op_with_value_error():
	"""Review fix: unhashable / non-string filter fields are a 400-class `ValueError`, never a `TypeError` (500)."""
	for bad in (
		{"dimension": ["x"], "op": "eq", "values": ["a"]},
		{"dimension": "final_action", "op": ["eq"], "values": ["a"]},
		{"dimension": {"k": 1}, "op": "in", "values": ["a"]},
	):
		with pytest.raises(ValueError):
			validate_spec(_spec(filters=[bad]))


def test_tx_date_filter_uses_day_grain_when_tx_date_is_not_grouped():
	query = compile_spec(validate_spec(_spec(
		time_grain="week", filters=[{"dimension": "tx_date", "op": "eq", "values": ["2026-11-04"]}],
	)))
	assert "date_trunc('day'" in query.sql and "date_trunc('week'" not in query.sql
