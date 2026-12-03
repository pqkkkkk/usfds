"""Domain entity tracking per-job synchronization state into external graph engines (ISS-066)."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID, uuid4

from usfds_core.domain.entities.enums import GraphSyncStatus


@dataclass
class GraphSyncRecord:
	"""Tracks whether a completed DetectionJob has been synchronized to a given Graph Engine."""

	project_id: UUID
	engine_id: str
	detection_job_id: UUID
	sync_id: UUID = field(default_factory=uuid4)
	status: GraphSyncStatus = GraphSyncStatus.PENDING
	nodes_synced: int = 0
	edges_synced: int = 0
	source_fingerprint: Optional[str] = None
	error_message: Optional[str] = None
	attempt_count: int = 0
	synced_at: Optional[datetime] = None
	created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
	updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
