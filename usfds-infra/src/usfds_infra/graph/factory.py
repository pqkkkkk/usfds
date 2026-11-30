"""Shared factory building the GraphEngineRegistry & DuckDBGraphFactSource for server and worker (ISS-066)."""
from typing import Optional

from usfds_core.services.investigation.graph_ports import GraphEngineRegistry
from usfds_core.storage.base_storage import IFileStorage
from usfds_infra.graph.apache_age_engine import ApacheAgeGraphEngine
from usfds_infra.graph.fact_source import DuckDBGraphFactSource
from usfds_infra.graph.ladybug_engine import LadybugGraphEngine


def build_graph_engine_registry(
	file_storage: IFileStorage,
	*,
	age_db_url: Optional[str] = None,
	fallback_db_url: Optional[str] = None,
	age_graph_name: str = "usfds_graph",
	graph_sync_batch_size: int = 500,
	cache_max_entries: int = 4,
	cache_ttl_seconds: int = 600,
	buffer_pool_mb: int = 256,
	super_node_degree_threshold: int = 50,
) -> tuple[GraphEngineRegistry, DuckDBGraphFactSource]:
	"""Create a GraphEngineRegistry with built-in adapters (`ladybug`, `apache_age`) and shared DuckDB fact source."""
	fact_source = DuckDBGraphFactSource(file_storage)
	registry = GraphEngineRegistry()
	registry.register(
		LadybugGraphEngine(
			fact_source=fact_source,
			cache_max_entries=cache_max_entries,
			cache_ttl_seconds=cache_ttl_seconds,
			buffer_pool_mb=buffer_pool_mb,
			super_node_degree_threshold=super_node_degree_threshold,
		)
	)
	effective_age_url = age_db_url or fallback_db_url
	registry.register(
		ApacheAgeGraphEngine(
			db_url=effective_age_url,
			graph_name=age_graph_name,
			batch_size=graph_sync_batch_size,
		)
	)
	return registry, fact_source
