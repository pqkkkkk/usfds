"""ORM table for saved custom reports of the Insight & Report module (ISS-069)."""
from typing import Any, Dict, Optional
from uuid import uuid4

from sqlalchemy import JSON, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from usfds_infra.database.base import Base, TimestampMixin


class CustomReportModel(Base, TimestampMixin):
	"""A user-defined report/chart configuration (JSON spec) scoped to one project."""
	__tablename__ = "custom_reports"

	custom_report_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
	project_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("projects.project_id", ondelete="CASCADE", name="fk_custom_reports_project_id_projects"),
		nullable=False,
		index=True,
	)
	owner_id: Mapped[str] = mapped_column(
		String(36),
		ForeignKey("users.user_id", ondelete="RESTRICT", name="fk_custom_reports_owner_id_users"),
		nullable=False,
		index=True,
	)
	name: Mapped[str] = mapped_column(String(255), nullable=False)
	description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
	spec: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
	spec_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

	__table_args__ = (
		UniqueConstraint("project_id", "name", name="uq_custom_reports_project_name"),
	)
