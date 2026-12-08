"""Service for generic system settings, with a typed ingestion policy shortcut (ISS-070 / ISS-058)."""
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import UUID

from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.domain.schemas.ingestion_policy import (
	INGESTION_POLICY_CATEGORY,
	INGESTION_POLICY_KEY,
	IngestionPolicyConfig,
)
from usfds_core.repositories.base_system_settings_repo import ISystemSettingsRepository


class SystemSettingsService:
	"""Reads and validates JSON configuration documents stored in `system_settings`."""

	def __init__(self, settings_repo: ISystemSettingsRepository) -> None:
		self.settings_repo = settings_repo

	def get_ingestion_policy(self) -> IngestionPolicyConfig:
		"""Return the stored policy, or defaults when the key was never saved."""
		row = self.settings_repo.get(INGESTION_POLICY_KEY)
		return IngestionPolicyConfig.model_validate(row.value if row else {})

	def update_ingestion_policy(
		self,
		changes: Dict[str, Any],
		updated_by_user_id: Optional[UUID] = None,
		updated_by: Optional[str] = None,
	) -> IngestionPolicyConfig:
		"""Merge `changes` into the current policy; validation errors surface as `ValueError`."""
		merged = {**self.get_ingestion_policy().model_dump(), **changes}
		try:
			policy = IngestionPolicyConfig.model_validate(merged)
		except Exception as exc:  # pydantic.ValidationError subclasses ValueError
			raise ValueError(f"Chính sách nạp dữ liệu không hợp lệ: {exc}") from exc
		if policy.default_interval_minutes < policy.min_interval_minutes:
			raise ValueError("default_interval_minutes phải lớn hơn hoặc bằng min_interval_minutes.")
		now = datetime.now(timezone.utc)
		existing = self.settings_repo.get(INGESTION_POLICY_KEY)
		self.settings_repo.upsert(
			SystemSetting(
				setting_key=INGESTION_POLICY_KEY,
				category=INGESTION_POLICY_CATEGORY,
				value=policy.model_dump(),
				description="Data source ingestion policy",
				updated_by=updated_by,
				updated_by_user_id=updated_by_user_id,
				created_at=existing.created_at if existing else now,
				updated_at=now,
			)
		)
		return policy
