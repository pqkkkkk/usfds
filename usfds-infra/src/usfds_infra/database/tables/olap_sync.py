"""ORM table for OLAP analytic engine sync state (ISS-067)."""

from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from usfds_infra.database.base import Base


class OlapSyncStateModel(Base):
	"""Tracks synchronization of each DetectionJob into an external OLAP engine (Module 6)."""

	__tablename__ = "olap_sync_state"
	__table_args__ = (
		UniqueConstraint(
			"project_id",
			"engine_id",
			"detection_job_id",
			name="uq_olap_sync_state_project_engine_job",
		),
	)

	sync_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_olap_sync_state_project_id_projects"),
		nullable=False,
		index=True,
	)
	engine_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
	detection_job_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("detection_jobs.job_id", ondelete="CASCADE", name="fk_olap_sync_state_job_id_detection_jobs"),
		nullable=False,
		index=True,
	)
	status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING", index=True)
	records_synced: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
	source_fingerprint: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
	error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
	synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		default=lambda: datetime.now(timezone.utc),
		nullable=False,
	)
	updated_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		default=lambda: datetime.now(timezone.utc),
		nullable=False,
	)
