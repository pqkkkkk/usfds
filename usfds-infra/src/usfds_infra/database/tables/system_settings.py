"""ORM table for generic system-wide JSON settings (ISS-070 / ISS-058)."""
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from usfds_infra.database.base import Base


class SystemSettingModel(Base):
	"""One configuration document per `setting_key` (e.g. `ingestion.policy`, `label_feedback`)."""

	__tablename__ = "system_settings"

	setting_key: Mapped[str] = mapped_column(String(128), primary_key=True)
	category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
	value: Mapped[Dict[str, Any]] = mapped_column(
		JSON().with_variant(JSONB(), "postgresql"),
		nullable=False,
		default=dict,
	)
	description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	updated_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
	updated_by_user_id: Mapped[Optional[str]] = mapped_column(
		String(36),
		ForeignKey("users.user_id", ondelete="RESTRICT", name="fk_system_settings_updated_by_user_id_users"),
		nullable=True,
	)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		default=lambda: datetime.now(timezone.utc),
		nullable=False,
	)
	updated_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		default=lambda: datetime.now(timezone.utc),
		onupdate=lambda: datetime.now(timezone.utc),
		nullable=False,
	)
