"""ORM table for tracking per-job Graph Engine synchronization state (ISS-066)."""
from datetime import datetime
from typing import Optional
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from usfds_infra.database.base import Base, TimestampMixin


class GraphSyncStateModel(Base, TimestampMixin):
	"""Tracks synchronization status of a completed DetectionJob into an external Graph Engine."""

	__tablename__ = "graph_sync_state"
	__table_args__ = (
		UniqueConstraint(
			"project_id",
			"engine_id",
			"detection_job_id",
			name="uq_graph_sync_state_project_engine_job",
		),
	)

	sync_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_graph_sync_state_project_id_projects"),
		nullable=False,
		index=True,
	)
	engine_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
	detection_job_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey(
			"detection_jobs.job_id",
			ondelete="CASCADE",
			name="fk_graph_sync_state_detection_job_id_detection_jobs",
		),
		nullable=False,
		index=True,
	)
	status: Mapped[str] = mapped_column(String(16), default="PENDING", nullable=False, index=True)
	nodes_synced: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
	edges_synced: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
	source_fingerprint: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
	error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
	synced_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
