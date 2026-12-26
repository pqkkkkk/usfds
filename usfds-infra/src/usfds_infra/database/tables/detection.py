"""ORM tables for the `detection` domain (moved from database/models.py, 26-11-14)."""
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import uuid4
from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from usfds_infra.database.base import Base


class DetectionJobModel(Base):
	"""SQLAlchemy model for batch fraud detection jobs (SUC-15, SUC-16, SUC-19)."""
	__tablename__ = "detection_jobs"
	__table_args__ = (
		UniqueConstraint(
			"project_id",
			"idempotency_key",
			name="uq_detection_jobs_project_idempotency_key",
		),
	)

	job_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_detection_jobs_project_id_projects"),
		nullable=False,
		index=True,
	)
	user_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("users.user_id", ondelete="RESTRICT", name="fk_detection_jobs_user_id_users"),
		nullable=False,
		index=True,
	)
	deployment_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
	target_artifact_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
	model_version_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
	job_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
	input_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
	output_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
	score_threshold: Mapped[float] = mapped_column(Float, default=0.5, nullable=False)
	use_rules: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
	decision_policy: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
	status: Mapped[str] = mapped_column(String(50), default="PENDING", nullable=False, index=True)
	total_records: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
	fraud_records: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
	fraud_rate: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
	summary_metrics: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSON, nullable=True)
	execution_time_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
	error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		default=lambda: datetime.now(timezone.utc),
		nullable=False,
	)
	started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
	policy_fingerprint: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)

