from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4


@dataclass
class CustomReport:
	"""A user-defined report/chart configuration (measures, dimensions, filters, chart type) saved per project."""
	project_id: UUID
	owner_id: UUID
	name: str
	spec: dict[str, Any]
	description: str = ""
	spec_version: int = 1
	custom_report_id: UUID = field(default_factory=uuid4)
	created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
	updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
