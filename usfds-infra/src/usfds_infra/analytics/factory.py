"""Shared factory building the AnalyticEngineRegistry for server and worker composition roots (P-02, ISS-067)."""

from typing import Any, Callable, Optional

from usfds_core.services.insight_report.olap_ports import AnalyticEngineRegistry
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.analytics.clickhouse_engine import ClickHouseAnalyticEngine, ClickHouseConfig
from usfds_infra.analytics.duckdb_engine import DuckDBAnalyticEngine


def build_analytic_engine_registry(
	file_storage: Optional[IFileStorage] = None,
	clickhouse_config: Optional[ClickHouseConfig] = None,
	clickhouse_client_factory: Optional[Callable[[Optional[str]], Any]] = None,
) -> AnalyticEngineRegistry:
	"""Register all built-in OLAP analytic engine adapters into a registry."""
	registry = AnalyticEngineRegistry()
	registry.register(DuckDBAnalyticEngine(file_storage=file_storage))
	registry.register(
		ClickHouseAnalyticEngine(
			config=clickhouse_config or ClickHouseConfig(),
			client_factory=clickhouse_client_factory,
		)
	)
	return registry
