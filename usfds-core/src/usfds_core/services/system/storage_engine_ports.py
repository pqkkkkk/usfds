"""Ports for system maintenance workload inspection and runtime storage engine resolution (P-04, ISS-074)."""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Optional

from usfds_core.domain.schemas.storage_engine_config import (
	ActiveWorkloadSummary,
	GraphStorageSettings,
	OlapStorageSettings,
	StorageEngineDomain,
)
from usfds_core.services.insight_report.olap_ports import AnalyticEngineRegistry
from usfds_core.services.investigation.graph_ports import GraphEngineRegistry


@dataclass(frozen=True)
class EngineConnectionTestResult:
	"""Result of probing an OLAP or Graph storage engine connection."""

	ok: bool
	engine_id: str
	domain: str
	message: str
	latency_ms: Optional[int] = None


class IActiveWorkloadInspector(ABC):
	"""Port counting live PENDING/RUNNING workloads before maintenance drain completes."""

	@abstractmethod
	def get_active_workloads(self) -> ActiveWorkloadSummary:
		raise NotImplementedError


class IStorageEngineRuntimeResolver(ABC):
	"""Port bridging core config/migration services with infra adapters, Fernet cipher & SSRF checks."""

	@abstractmethod
	def get_olap_env_defaults(self) -> OlapStorageSettings:
		raise NotImplementedError

	@abstractmethod
	def get_graph_env_defaults(self) -> GraphStorageSettings:
		raise NotImplementedError

	@abstractmethod
	def has_env_clickhouse_secret(self) -> bool:
		raise NotImplementedError

	@abstractmethod
	def has_env_age_secret(self) -> bool:
		raise NotImplementedError

	@abstractmethod
	def get_masked_env_age_url(self) -> Optional[str]:
		raise NotImplementedError

	@abstractmethod
	def get_deployment_info(self) -> Dict[str, Any]:
		raise NotImplementedError

	@abstractmethod
	def validate_engine_target(
		self,
		domain: StorageEngineDomain,
		engine_id: str,
		settings_dict: Dict[str, Any],
		secret_patch: Optional[Dict[str, Any]] = None,
	) -> None:
		raise NotImplementedError

	@abstractmethod
	def build_olap_registry(
		self,
		olap_settings: Optional[OlapStorageSettings] = None,
	) -> AnalyticEngineRegistry:
		raise NotImplementedError

	@abstractmethod
	def build_graph_registry(
		self,
		graph_settings: Optional[GraphStorageSettings] = None,
	) -> GraphEngineRegistry:
		raise NotImplementedError

	@abstractmethod
	def test_engine_connection(
		self,
		domain: StorageEngineDomain,
		engine_id: str,
		settings_dict: Dict[str, Any],
		plain_secrets: Optional[Dict[str, Any]] = None,
	) -> EngineConnectionTestResult:
		raise NotImplementedError
