"""SQLAlchemy repository for unified generic system settings (ISS-070 / ISS-071 / P-01)."""
from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.repositories.base_system_settings_repo import ISystemSettingsRepository
from usfds_infra.database.repos.model import SqliteTrainingRunRepository
from usfds_infra.database.tables.system_settings import SystemSettingModel


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
	if dt is None:
		return None
	return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class SqlSystemSettingsRepository(ISystemSettingsRepository):
	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(row: SystemSettingModel) -> SystemSetting:
		now = datetime.now(timezone.utc)
		updated_at = _utc(row.updated_at) or now
		created_at = _utc(row.created_at) or updated_at
		return SystemSetting(
			setting_key=row.setting_key,
			category=row.category,
			value=dict(row.value or {}),
			description=row.description,
			updated_by=row.updated_by,
			updated_by_user_id=UUID(row.updated_by_user_id) if row.updated_by_user_id else None,
			created_at=created_at,
			updated_at=updated_at,
		)

	def get(self, setting_key: str) -> Optional[SystemSetting]:
		row = self.session.get(SystemSettingModel, setting_key)
		return self._to_entity(row) if row is not None else None

	def get_for_update(self, setting_key: str) -> Optional[SystemSetting]:
		dialect = self.session.bind.dialect.name if self.session.bind is not None else ""
		if dialect == "sqlite":
			return self.get(setting_key)
		stmt = (
			select(SystemSettingModel)
			.where(SystemSettingModel.setting_key == setting_key)
			.with_for_update()
		)
		row = self.session.execute(stmt).scalar_one_or_none()
		return self._to_entity(row) if row is not None else None

	def list_by_category(self, category: Optional[str] = None) -> List[SystemSetting]:
		stmt = select(SystemSettingModel).order_by(SystemSettingModel.setting_key)
		if category is not None:
			stmt = stmt.where(SystemSettingModel.category == category)
		return [self._to_entity(r) for r in self.session.execute(stmt).scalars().all()]

	def upsert(self, setting: SystemSetting) -> SystemSetting:
		row = self.session.get(SystemSettingModel, setting.setting_key)
		user_id = str(setting.updated_by_user_id) if setting.updated_by_user_id else None
		sanitized_val = SqliteTrainingRunRepository._sanitize_json(dict(setting.value or {}))
		now = datetime.now(timezone.utc)
		if row is None:
			row = SystemSettingModel(
				setting_key=setting.setting_key,
				created_at=_utc(setting.created_at) or now,
			)
			self.session.add(row)
		row.category = setting.category
		row.value = sanitized_val
		row.description = setting.description
		row.updated_by = setting.updated_by
		row.updated_by_user_id = user_id
		row.updated_at = _utc(setting.updated_at) or now
		self.session.flush()
		return self._to_entity(row)
