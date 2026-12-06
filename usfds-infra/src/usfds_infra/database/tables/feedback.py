"""SQLAlchemy ORM tables for system_configs and append-only label_feedback_jobs (ISS-070)."""
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import uuid4

from sqlalchemy import DateTime, Float, ForeignKey, Index, JSON, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from usfds_infra.database.base import Base, TimestampMixin


class SystemConfigModel(Base, TimestampMixin):
	"""Key-value configuration record persisted in `system_configs` (P-01)."""
	__tablename__ = "system_configs"

	config_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	config_key: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
	category: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
	config_value: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False)
	description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	updated_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)


class LabelFeedbackJobModel(Base):
	"""Append-only execution record for closed-loop label feedback sync (NO attempt_count column)."""
	__tablename__ = "label_feedback_jobs"

	job_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_feedback_jobs_project_id"),
		nullable=False,
		index=True,
	)
	dataset_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("datasets.dataset_id", ondelete="CASCADE", name="fk_feedback_jobs_dataset_id"),
		nullable=False,
		index=True,
	)
	trigger_source: Mapped[str] = mapped_column(String(32), nullable=False)
	status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
	source_watermark: Mapped[str] = mapped_column(String(128), nullable=False)
	planned_artifact_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
	result_artifact_id: Mapped[Optional[str]] = mapped_column(
		String(36),
		ForeignKey("dataset_artifacts.artifact_id", ondelete="SET NULL", name="fk_feedback_jobs_result_artifact_id"),
		nullable=True,
	)
	label_fingerprint: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
	policy_snapshot: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
	summary: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
	next_maturity_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		default=lambda: datetime.now(timezone.utc),
		nullable=False,
	)
	started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

	__table_args__ = (
		Index(
			"uq_active_feedback_job_per_dataset",
			"dataset_id",
			unique=True,
			sqlite_where=text("status IN ('PENDING', 'RUNNING')"),
			postgresql_where=text("status IN ('PENDING', 'RUNNING')"),
		),
		Index("ix_label_feedback_jobs_dataset_created", "dataset_id", "created_at"),
	)


__all__ = ["LabelFeedbackJobModel", "SystemConfigModel"]
