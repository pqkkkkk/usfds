"""Idempotent seeding of default canonical system columns (5 CORE + 2 DOMAIN) and label feedback config."""
from typing import List
from sqlalchemy.orm import Session

from usfds_core.domain.entities.feedback import FeedbackPolicyConfig
from usfds_core.domain.entities.system_metadata import SystemColumnMetadata
from usfds_core.domain.entities.system_settings import SystemSetting
from usfds_core.domain.schemas.system_metadata import build_default_system_columns
from usfds_infra.database.repos.system_metadata import SqlSystemColumnMetadataRepository
from usfds_infra.database.repos.system_settings import SqlSystemSettingsRepository


def seed_system_metadata(session: Session) -> List[SystemColumnMetadata]:
	"""Idempotently seed the 5 CORE columns, 2 DOMAIN columns, and default label_feedback config."""
	repo = SqlSystemColumnMetadataRepository(session)
	seeded: List[SystemColumnMetadata] = []
	for default_col in build_default_system_columns():
		existing = repo.get_by_key(default_col.column_key)
		if existing is None:
			seeded.append(repo.save(default_col))
		else:
			seeded.append(existing)

	settings_repo = SqlSystemSettingsRepository(session)
	if settings_repo.get("label_feedback") is None:
		settings_repo.upsert(
			SystemSetting(
				setting_key="label_feedback",
				category="LABEL_FEEDBACK",
				value=FeedbackPolicyConfig().to_dict(),
				description="Chính sách phản hồi nhãn tự động & điều kiện sẵn sàng huấn luyện",
				updated_by="system",
			)
		)

	session.flush()
	return seeded


__all__ = ["seed_system_metadata"]
