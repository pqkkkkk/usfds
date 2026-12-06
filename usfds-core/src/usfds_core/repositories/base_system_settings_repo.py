"""Repository port for generic system settings (ISS-070)."""
from abc import ABC, abstractmethod
from typing import List, Optional

from usfds_core.domain.entities.system_settings import SystemSetting


class ISystemSettingsRepository(ABC):
	"""Persistence port for system_settings rows."""

	@abstractmethod
	def get(self, setting_key: str) -> Optional[SystemSetting]:
		raise NotImplementedError

	@abstractmethod
	def list_by_category(self, category: Optional[str] = None) -> List[SystemSetting]:
		raise NotImplementedError

	@abstractmethod
	def upsert(self, setting: SystemSetting) -> SystemSetting:
		raise NotImplementedError
