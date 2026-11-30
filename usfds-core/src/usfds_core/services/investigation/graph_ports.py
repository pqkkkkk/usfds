"""Pluggable Graph Engine ports, fact-source port, registry, and engine-agnostic DTOs (ISS-066 / P-02 / P-04)."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from usfds_core.domain.entities.detection import DetectionJob

SUPPORTED_ENTITY_TYPES: tuple[str, ...] = (
	"USER_ID",
	"DEVICE_ID",
	"IP_ADDRESS",
	"CARD_ID",
	"MERCHANT_ID",
)

# entity_type -> (warehouse column, graph node label/table, graph rel type/table)
SECONDARY_ENTITY_SPECS: dict[str, tuple[str, str, str]] = {
	"DEVICE_ID": ("device_id", "Device", "USED_DEVICE"),
	"IP_ADDRESS": ("ip_address", "IpAddress", "USED_IP"),
	"CARD_ID": ("card_id", "Card", "USED_CARD"),
	"MERCHANT_ID": ("merchant_id", "Merchant", "TRANSACTED_AT"),
}

MISSING_ENTITY_MESSAGE = (
	"Tập dữ liệu hiện tại chỉ chứa định danh chủ thể đơn lẻ (user_id), "
	"chưa có các trường thực thể liên kết (như device_id, ip_address, card_id, merchant_id) "
	"để dựng đồ thị đa thực thể."
)


def make_node_id(entity_type: str, entity_value: str) -> str:
	return f"{entity_type}:{entity_value}"


def split_node_id(node_id: str) -> tuple[str, str]:
	if ":" not in node_id:
		raise ValueError(f"Invalid node_id '{node_id}'")
	entity_type, entity_value = node_id.split(":", 1)
	if entity_type not in SUPPORTED_ENTITY_TYPES or not entity_value:
		raise ValueError(f"Invalid node_id '{node_id}'")
	return entity_type, entity_value


class GraphEngineUnavailableError(RuntimeError):
	"""Raised when the explicitly configured graph engine is not available."""


@dataclass(frozen=True)
class GraphQueryContext:
	"""Scoped query context passed to IGraphEngineProvider read operations."""

	project_id: UUID
	jobs: tuple[DetectionJob, ...] = ()
	days: int = 90
	artifact_path: Optional[str] = None


@dataclass(frozen=True)
class GraphSnapshotInfo:
	"""Readiness & summary stats of the graph snapshot for a query."""

	available: bool
	message: Optional[str] = None
	total_nodes: int = 0
	total_edges: int = 0


@dataclass(frozen=True)
class GraphUserRecord:
	"""Engine-agnostic User vertex aggregate."""

	id: str
	tx_count: int
	flagged_tx_count: int
	total_amount: float = 0.0
	max_model_score: float = 0.0
	first_tx_at: str = ""
	last_tx_at: str = ""


@dataclass(frozen=True)
class GraphUserDayRecord:
	"""Daily-bucketed User aggregate for exact days-windowed queries on persistent graph engines."""

	user_id: str
	day_bucket: str
	tx_count: int
	flagged_tx_count: int
	total_amount: float = 0.0
	max_model_score: float = 0.0
	first_tx_at: str = ""
	last_tx_at: str = ""


@dataclass(frozen=True)
class GraphSecondaryRecord:
	"""Engine-agnostic secondary entity (Device/IpAddress/Card/Merchant) aggregate."""

	entity_type: str
	id: str
	tx_count: int
	flagged_tx_count: int
	distinct_users: int
	max_model_score: float = 0.0
	merchant_category: Optional[str] = None


@dataclass(frozen=True)
class GraphEdgeRecord:
	"""Engine-agnostic User -> Secondary entity edge aggregate (optionally daily-bucketed for sync)."""

	user_id: str
	entity_type: str
	entity_value: str
	rel_type: str
	tx_count: int
	flagged_tx_count: int
	total_amount: float = 0.0
	max_model_score: float = 0.0
	first_tx_at: str = ""
	last_tx_at: str = ""
	day_bucket: str = ""


@dataclass(frozen=True)
class GraphUserRiskBrief:
	"""Minimal risk counters for a User connected to a secondary entity (used by pattern detection)."""

	user_id: str
	user_flagged_tx_count: int
	edge_flagged_tx_count: int


@dataclass
class GraphSyncBatch:
	"""Deduplicated node & daily-bucketed edge payload ready to sync into an external graph engine."""

	project_id: UUID
	users: List[GraphUserRecord] = field(default_factory=list)
	user_days: List[GraphUserDayRecord] = field(default_factory=list)
	secondary_nodes: Dict[str, List[GraphSecondaryRecord]] = field(default_factory=dict)
	edges: List[GraphEdgeRecord] = field(default_factory=list)
	source_fingerprint: str = ""
	has_secondary_entities: bool = True

	@property
	def total_nodes(self) -> int:
		return len(self.users) + sum(len(items) for items in self.secondary_nodes.values())

	@property
	def total_edges(self) -> int:
		return len(self.edges)


@dataclass(frozen=True)
class GraphSyncStats:
	"""Result counts returned by IGraphEngineProvider.sync_batch."""

	nodes_synced: int = 0
	edges_synced: int = 0


@dataclass(frozen=True)
class GraphEngineStatus:
	"""Non-secret runtime status reported by a graph engine (never exposes URLs/credentials)."""

	engine_id: str
	display_name: str
	requires_sync: bool
	available: bool
	unavailable_reason: Optional[str] = None
	graph_name: Optional[str] = None


class IGraphFactSource(ABC):
	"""Port for reading deduplicated transaction facts and edge details from warehouse/artifacts."""

	@abstractmethod
	def sync_missing_jobs(self, jobs: Sequence[DetectionJob]) -> None:
		"""Ensure warehouse fact files exist for completed jobs."""
		raise NotImplementedError

	@abstractmethod
	def extract_sync_batch(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		target_job_id: Optional[UUID] = None,
		artifact_path: Optional[str] = None,
		days: int = 0,
	) -> GraphSyncBatch:
		"""Extract deduplicated users, secondary entities, and daily edge buckets for sync."""
		raise NotImplementedError

	@abstractmethod
	def query_edge_transactions(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		user_id: str,
		entity_type: str,
		entity_value: str,
		days: int = 90,
		limit: int = 100,
		artifact_path: Optional[str] = None,
	) -> Tuple[bool, Optional[str], int, List[Dict[str, Any]]]:
		"""Return (available, message, total_count, raw_transactions) for a User->Secondary edge."""
		raise NotImplementedError


class IGraphEngineProvider(ABC):
	"""Pluggable port for a Fraud Network Graph engine (e.g. LadybugDB, Apache AGE, Neo4j)."""

	@property
	@abstractmethod
	def engine_id(self) -> str:
		raise NotImplementedError

	@property
	@abstractmethod
	def display_name(self) -> str:
		raise NotImplementedError

	@property
	@abstractmethod
	def requires_sync(self) -> bool:
		"""True for persistent external graph DBs (Apache AGE, Neo4j); False for on-demand in-memory engines."""
		raise NotImplementedError

	@abstractmethod
	def is_available(self) -> Tuple[bool, Optional[str]]:
		"""Return (True, None) if configured and reachable, else (False, reason)."""
		raise NotImplementedError

	@abstractmethod
	def health_check(self) -> GraphEngineStatus:
		raise NotImplementedError

	@abstractmethod
	def ensure_schema(self) -> None:
		"""Ensure graph schema/graph catalog exists (idempotent)."""
		raise NotImplementedError

	@abstractmethod
	def sync_batch(self, batch: GraphSyncBatch) -> GraphSyncStats:
		"""Idempotently upsert nodes & daily-bucketed edges scoped by batch.project_id."""
		raise NotImplementedError

	@abstractmethod
	def purge_project(self, project_id: UUID) -> None:
		"""Delete all vertices & edges belonging to project_id (used by full_rebuild)."""
		raise NotImplementedError

	@abstractmethod
	def prepare_query(self, ctx: GraphQueryContext) -> GraphSnapshotInfo:
		"""Prepare/check graph availability and totals for a scoped query."""
		raise NotImplementedError

	@abstractmethod
	def query_hub_candidates(
		self,
		ctx: GraphQueryContext,
		limit: int,
	) -> List[GraphSecondaryRecord]:
		"""Return secondary entity candidates with distinct_users >= 2 or flagged_tx_count > 0."""
		raise NotImplementedError

	@abstractmethod
	def query_node(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> Optional[GraphUserRecord | GraphSecondaryRecord]:
		raise NotImplementedError

	@abstractmethod
	def query_1hop_from_user(
		self,
		ctx: GraphQueryContext,
		user_id: str,
		allowed_types: Sequence[str],
	) -> Tuple[List[GraphSecondaryRecord], List[GraphEdgeRecord]]:
		raise NotImplementedError

	@abstractmethod
	def query_1hop_from_secondary(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> Tuple[List[GraphUserRecord], List[GraphEdgeRecord]]:
		raise NotImplementedError

	@abstractmethod
	def query_secondary_users_risk(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
	) -> List[GraphUserRiskBrief]:
		"""Return risk counters of all Users connected to (entity_type, entity_value) in ctx window."""
		raise NotImplementedError


class GraphEngineRegistry:
	"""In-process registry mapping engine_id -> IGraphEngineProvider (P-02)."""

	def __init__(self) -> None:
		self._engines: Dict[str, IGraphEngineProvider] = {}

	def register(self, provider: IGraphEngineProvider) -> None:
		key = provider.engine_id.strip().lower()
		if not key:
			raise ValueError("Graph engine_id must be non-empty")
		self._engines[key] = provider

	def get(self, engine_id: str) -> Optional[IGraphEngineProvider]:
		if not engine_id:
			return None
		return self._engines.get(engine_id.strip().lower())

	def resolve(self, engine_id: str) -> IGraphEngineProvider:
		provider = self.get(engine_id)
		if provider is None:
			supported = ", ".join(sorted(self._engines)) or "(none)"
			raise ValueError(f"Unknown graph engine '{engine_id}'. Registered engines: {supported}")
		return provider

	def list_engines(self) -> List[IGraphEngineProvider]:
		return list(self._engines.values())
