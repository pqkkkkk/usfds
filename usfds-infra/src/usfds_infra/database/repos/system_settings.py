"""SQLAlchemy repository for generic system settings (ISS-070)."""
from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.repositories.base_system_settings_repo import ISystemSettingsRepository
from usfds_infra.database.tables.system_settings import SystemSettingModel


class SqlSystemSettingsRepository(ISystemSettingsRepository):
	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(row: SystemSettingModel) -> SystemSetting:
		updated_at = row.updated_at if row.updated_at.tzinfo else row.updated_at.replace(tzinfo=timezone.utc)
		return SystemSetting(
			setting_key=row.setting_key,
			category=row.category,
			value=dict(row.value or {}),
			description=row.description,
			updated_by_user_id=UUID(row.updated_by_user_id) if row.updated_by_user_id else None,
			updated_at=updated_at,
		)

	def get(self, setting_key: str) -> Optional[SystemSetting]:
		row = self.session.get(SystemSettingModel, setting_key)
		return self._to_entity(row) if row is not None else None

	def list_by_category(self, category: Optional[str] = None) -> List[SystemSetting]:
		stmt = select(SystemSettingModel).order_by(SystemSettingModel.setting_key)
		if category is not None:
			stmt = stmt.where(SystemSettingModel.category == category)
		return [self._to_entity(r) for r in self.session.execute(stmt).scalars().all()]

	def upsert(self, setting: SystemSetting) -> SystemSetting:
		row = self.session.get(SystemSettingModel, setting.setting_key)
		user_id = str(setting.updated_by_user_id) if setting.updated_by_user_id else None
		if row is None:
			row = SystemSettingModel(setting_key=setting.setting_key)
			self.session.add(row)
		row.category = setting.category
		row.value = dict(setting.value)
		row.description = setting.description
		row.updated_by_user_id = user_id
		row.updated_at = datetime.now(timezone.utc)
		self.session.flush()
		return self._to_entity(row)
