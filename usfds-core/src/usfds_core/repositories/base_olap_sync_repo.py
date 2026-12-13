"""Repository port for OLAP synchronization state persistence (ISS-067)."""

from abc import ABC, abstractmethod
from datetime import datetime
from typing import List, Optional
from uuid import UUID

from usfds_core.domain.entities.olap_sync import OlapSyncRecord


class IOlapSyncRepository(ABC):
	"""Abstract interface for persisting per-(project, engine, detection_job) OLAP sync status."""

	@abstractmethod
	def upsert(self, record: OlapSyncRecord) -> OlapSyncRecord:
		"""Insert or update a sync record keyed by (project_id, engine_id, detection_job_id)."""
		pass

	@abstractmethod
	def get_by_project_engine_job(
		self,
		project_id: UUID,
		engine_id: str,
		detection_job_id: UUID,
	) -> Optional[OlapSyncRecord]:
		"""Fetch a single sync record for the given composite key."""
		pass

	@abstractmethod
	def list_by_project(
		self,
		project_id: UUID,
		engine_id: Optional[str] = None,
	) -> List[OlapSyncRecord]:
		"""List all sync records for a project, optionally filtered by engine_id."""
		pass

	@abstractmethod
	def list_by_engine(self, engine_id: str) -> List[OlapSyncRecord]:
		"""List all sync records across projects for the given engine_id."""
		pass

	@abstractmethod
	def fail_stale_syncing(
		self,
		engine_id: Optional[str],
		older_than: datetime,
		error_message: str,
	) -> int:
		"""Mark SYNCING records older than `older_than` as FAILED (optionally across all engines if engine_id is None)."""
		pass

	@abstractmethod
	def delete_by_project(
		self,
		project_id: UUID,
		engine_id: Optional[str] = None,
	) -> int:
		"""Delete sync records for a project (and optional engine_id). Returns number of rows removed."""
		pass
