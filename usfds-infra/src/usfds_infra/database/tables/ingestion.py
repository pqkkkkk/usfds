"""ORM tables for pluggable data source ingestion (ISS-070)."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import uuid4

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from usfds_infra.database.base import Base, TimestampMixin


class DataSourceConnectionModel(Base, TimestampMixin):
	"""Saved connection to an external source. `encrypted_secret` holds Fernet ciphertext only."""

	__tablename__ = "data_source_connections"

	connection_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[Optional[str]] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_data_source_connections_project_id_projects"),
		nullable=True,
		index=True,
	)
	user_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("users.user_id", ondelete="RESTRICT", name="fk_data_source_connections_user_id_users"),
		nullable=False,
		index=True,
	)
	name: Mapped[str] = mapped_column(String(255), nullable=False)
	connector_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
	non_secret_config: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
	encrypted_secret: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class IngestionScheduleModel(Base, TimestampMixin):
	"""Auto-Pull schedule with incremental watermark state."""

	__tablename__ = "ingestion_schedules"
	__table_args__ = (Index("ix_ingestion_schedules_enabled_next_run", "is_enabled", "next_run_at"),)

	schedule_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_ingestion_schedules_project_id_projects"),
		nullable=False,
		index=True,
	)
	connection_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey(
			"data_source_connections.connection_id",
			ondelete="RESTRICT",
			name="fk_ingestion_schedules_connection_id_data_source_connections",
		),
		nullable=False,
		index=True,
	)
	user_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("users.user_id", ondelete="RESTRICT", name="fk_ingestion_schedules_user_id_users"),
		nullable=False,
		index=True,
	)
	name: Mapped[str] = mapped_column(String(255), nullable=False)
	resource_spec: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
	watermark_column: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
	watermark_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
	last_watermark: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
	interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
	is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
	next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
	options: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class IngestionRunModel(Base):
	"""One ingestion execution (pull, auto-pull or push)."""

	__tablename__ = "ingestion_runs"
	__table_args__ = (
		UniqueConstraint("project_id", "idempotency_key", name="uq_ingestion_runs_project_idempotency_key"),
		Index(
			"uq_active_ingestion_run_per_schedule",
			"schedule_id",
			unique=True,
			sqlite_where=text("schedule_id IS NOT NULL AND status IN ('PENDING', 'RUNNING')"),
			postgresql_where=text("schedule_id IS NOT NULL AND status IN ('PENDING', 'RUNNING')"),
		),
	)

	run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_ingestion_runs_project_id_projects"),
		nullable=False,
		index=True,
	)
	user_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("users.user_id", ondelete="RESTRICT", name="fk_ingestion_runs_user_id_users"),
		nullable=False,
		index=True,
	)
	source_type: Mapped[str] = mapped_column(String(32), nullable=False)
	status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
	connection_id: Mapped[Optional[str]] = mapped_column(
		String(36),
		ForeignKey(
			"data_source_connections.connection_id",
			ondelete="SET NULL",
			name="fk_ingestion_runs_connection_id_data_source_connections",
		),
		nullable=True,
		index=True,
	)
	schedule_id: Mapped[Optional[str]] = mapped_column(
		String(36),
		ForeignKey(
			"ingestion_schedules.schedule_id",
			ondelete="SET NULL",
			name="fk_ingestion_runs_schedule_id_ingestion_schedules",
		),
		nullable=True,
		index=True,
	)
	idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
	watermark_from: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
	watermark_to: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
	dataset_id: Mapped[Optional[str]] = mapped_column(
		String(36),
		ForeignKey("datasets.dataset_id", ondelete="SET NULL", name="fk_ingestion_runs_dataset_id_datasets"),
		nullable=True,
		index=True,
	)
	artifact_id: Mapped[Optional[str]] = mapped_column(
		String(36),
		ForeignKey(
			"dataset_artifacts.artifact_id",
			ondelete="SET NULL",
			name="fk_ingestion_runs_artifact_id_dataset_artifacts",
		),
		nullable=True,
		index=True,
	)
	rows_ingested: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
	bytes_ingested: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
	staged_path: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
	options: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
	result_meta: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
	error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
	started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class IngestionApiKeyModel(Base):
	"""Project-scoped Push API key. Only the SHA-256 hash and a short prefix are stored."""

	__tablename__ = "ingestion_api_keys"

	key_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_ingestion_api_keys_project_id_projects"),
		nullable=False,
		index=True,
	)
	user_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("users.user_id", ondelete="RESTRICT", name="fk_ingestion_api_keys_user_id_users"),
		nullable=False,
		index=True,
	)
	name: Mapped[str] = mapped_column(String(255), nullable=False)
	key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
	key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
	scopes: Mapped[List[str]] = mapped_column(JSON, default=list, nullable=False)
	is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
	expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
	created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
