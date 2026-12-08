"""Ports and DTOs for pluggable data source ingestion (P-02, P-04, ISS-070).

`usfds-core` never imports sqlalchemy, boto3 or external DB drivers: adapters live in `usfds_infra.ingestion`.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from usfds_core.domain.entities.enums import WatermarkType


class ISecretCipher(ABC):
	"""Symmetric encryption for connection secrets (INV-004)."""

	@abstractmethod
	def encrypt(self, secret: Dict[str, Any]) -> str:
		raise NotImplementedError

	@abstractmethod
	def decrypt(self, token: str) -> Dict[str, Any]:
		raise NotImplementedError


@dataclass(frozen=True)
class WatermarkWindow:
	"""Half-open incremental window `(from_value, to_value]` on one column."""

	column: str
	type: WatermarkType
	from_value: Optional[str] = None
	to_value: Optional[str] = None


@dataclass
class ConnectorHealthResult:
	ok: bool
	message: str = ""
	latency_ms: Optional[int] = None


@dataclass
class SourceResourceInfo:
	"""A pullable resource: a whitelisted table or an object prefix."""

	name: str
	kind: str  # "table" | "view" | "object" | "prefix"
	detail: Dict[str, Any] = field(default_factory=dict)


@dataclass
class SourcePreviewResult:
	columns: List[str] = field(default_factory=list)
	rows: List[Dict[str, Any]] = field(default_factory=list)
	truncated: bool = False


@dataclass
class ExtractResult:
	"""Outcome of `extract_to_parquet`. `row_count == 0` means nothing was written."""

	row_count: int = 0
	bytes_written: int = 0
	max_watermark: Optional[str] = None
	meta: Dict[str, Any] = field(default_factory=dict)


class IDataSourceConnector(ABC):
	"""Adapter port for one kind of external source (SQL database, external S3, ...)."""

	@property
	@abstractmethod
	def connector_type(self) -> str:
		raise NotImplementedError

	@abstractmethod
	def test_connection(self, config: Dict[str, Any], secret: Dict[str, Any]) -> ConnectorHealthResult:
		raise NotImplementedError

	@abstractmethod
	def list_resources(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		name_filter: Optional[str] = None,
	) -> List[SourceResourceInfo]:
		raise NotImplementedError

	@abstractmethod
	def preview(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		spec: Dict[str, Any],
		limit: int = 20,
	) -> SourcePreviewResult:
		raise NotImplementedError

	@abstractmethod
	def extract_to_parquet(
		self,
		config: Dict[str, Any],
		secret: Dict[str, Any],
		spec: Dict[str, Any],
		watermark: Optional[WatermarkWindow],
		dest_path: str,
		max_bytes: int,
		max_rows: int,
		batch_size: int,
	) -> ExtractResult:
		"""Stream the resource (filtered by `watermark`) into a Parquet file at the local `dest_path`.

		Must raise `ValueError` for invalid specs (resource outside the whitelist, bad column names)
		and when `max_bytes` / `max_rows` would be exceeded. Must not load the full result into memory.
		"""
		raise NotImplementedError


class DataSourceConnectorRegistry:
	"""Dispatch `connector_type` -> adapter without if/else chains (P-02)."""

	def __init__(self) -> None:
		self._connectors: Dict[str, IDataSourceConnector] = {}

	def register(self, connector: IDataSourceConnector) -> None:
		self._connectors[str(connector.connector_type)] = connector

	def resolve(self, connector_type: str) -> IDataSourceConnector:
		key = str(getattr(connector_type, "value", connector_type))
		try:
			return self._connectors[key]
		except KeyError:
			raise LookupError(
				f"Không có connector cho loại nguồn '{key}'. Loại khả dụng: {sorted(self._connectors)}"
			) from None

	def types(self) -> List[str]:
		return sorted(self._connectors)


def parse_watermark_datetime(value: str) -> datetime:
	"""Parse an ISO-8601 watermark (a trailing `Z` is accepted) into an aware or naive datetime."""
	return datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
