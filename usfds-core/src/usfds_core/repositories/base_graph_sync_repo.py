"""Repository port for GraphSyncRecord persistence (ISS-066)."""
from abc import ABC, abstractmethod
from datetime import datetime
from typing import List, Optional
from uuid import UUID

from usfds_core.domain.entities.graph_sync import GraphSyncRecord


class IGraphSyncRepository(ABC):
	"""Persistence port for graph_sync_state records."""

	@abstractmethod
	def get_by_key(
		self,
		project_id: UUID,
		engine_id: str,
		detection_job_id: UUID,
	) -> Optional[GraphSyncRecord]:
		raise NotImplementedError

	@abstractmethod
	def list_by_project(
		self,
		project_id: UUID,
		engine_id: Optional[str] = None,
	) -> List[GraphSyncRecord]:
		raise NotImplementedError

	@abstractmethod
	def list_by_engine(self, engine_id: str) -> List[GraphSyncRecord]:
		raise NotImplementedError

	@abstractmethod
	def fail_stale_syncing(
		self,
		engine_id: Optional[str],
		older_than: datetime,
		error_message: str,
	) -> int:
		raise NotImplementedError

	@abstractmethod
	def upsert(self, record: GraphSyncRecord) -> GraphSyncRecord:
		raise NotImplementedError

	@abstractmethod
	def delete_by_project(
		self,
		project_id: UUID,
		engine_id: Optional[str] = None,
	) -> int:
		raise NotImplementedError
