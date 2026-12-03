"""Domain entity for OLAP analytic engine synchronization state (ISS-067)."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID, uuid4

from usfds_core.domain.entities.enums import OlapSyncStatus


@dataclass
class OlapSyncRecord:
	"""Tracks synchronization of a single DetectionJob into a configured OLAP engine."""

	project_id: UUID
	engine_id: str
	detection_job_id: UUID
	status: OlapSyncStatus = OlapSyncStatus.PENDING
	records_synced: int = 0
	source_fingerprint: Optional[str] = None
	error_message: Optional[str] = None
	attempt_count: int = 0
	synced_at: Optional[datetime] = None
	sync_id: UUID = field(default_factory=uuid4)
	created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
	updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
