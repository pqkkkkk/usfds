"""Generic system-wide configuration entry stored as JSON by key (ISS-070 / ISS-058)."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import UUID


@dataclass
class SystemSetting:
	"""One configuration document, e.g. key `ingestion.policy` in category `ingestion`."""

	setting_key: str
	category: str
	value: Dict[str, Any] = field(default_factory=dict)
	description: Optional[str] = None
	updated_by_user_id: Optional[UUID] = None
	updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
