"""Shared factory building the DataSourceConnectorRegistry for server and worker composition roots (P-02, ISS-070)."""

from typing import Iterable

from usfds_core.services.data_management.ingestion_ports import DataSourceConnectorRegistry
from usfds_infra.ingestion.external_s3_connector import ExternalS3Connector
from usfds_infra.ingestion.network_guard import DEFAULT_BLOCKED_CIDRS
from usfds_infra.ingestion.sql_connector import SqlDatabaseConnector


def build_data_source_registry(
	*,
	allow_sqlite: bool = False,
	allow_private_networks: bool = True,
	blocked_cidrs: Iterable[str] = DEFAULT_BLOCKED_CIDRS,
	forbidden_database_urls: Iterable[str] = (),
) -> DataSourceConnectorRegistry:
	"""Register all built-in pull connectors (SQL database, external S3) into a registry."""
	cidrs = tuple(blocked_cidrs)
	registry = DataSourceConnectorRegistry()
	registry.register(
		SqlDatabaseConnector(
			allow_sqlite=allow_sqlite,
			blocked_cidrs=cidrs,
			allow_private_networks=allow_private_networks,
			forbidden_database_urls=tuple(forbidden_database_urls),
		)
	)
	registry.register(ExternalS3Connector(blocked_cidrs=cidrs, allow_private_networks=allow_private_networks))
	return registry
