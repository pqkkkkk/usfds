"""Service managing configurable Label Feedback policies stored in system_configs (P-01, P-02)."""
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from uuid import uuid4

from usfds_core.domain.entities.feedback import FeedbackPolicyConfig, SystemConfig
from usfds_core.repositories.base_feedback_repo import ISystemConfigRepository
from usfds_core.services.feedback.policies import (
	READINESS_POLICY_REGISTRY,
	UNFLAGGED_POLICY_REGISTRY,
)

LABEL_FEEDBACK_CONFIG_KEY = "label_feedback"
LABEL_FEEDBACK_CATEGORY = "LABEL_FEEDBACK"


class LabelFeedbackConfigService:
	"""Loads, validates against pluggable registries, and persists label_feedback system config."""

	def __init__(self, config_repo: ISystemConfigRepository) -> None:
		self.config_repo = config_repo

	def get_config_record(self) -> Tuple[FeedbackPolicyConfig, Optional[datetime], Optional[str]]:
		record = self.config_repo.get_by_key(LABEL_FEEDBACK_CONFIG_KEY)
		if record is None:
			return FeedbackPolicyConfig(), None, None
		cfg = FeedbackPolicyConfig.from_dict(record.config_value)
		return cfg, record.updated_at, record.updated_by

	def get_config(self) -> FeedbackPolicyConfig:
		cfg, _, _ = self.get_config_record()
		return cfg

	def get_config_with_catalog(self) -> Dict[str, Any]:
		cfg, updated_at, updated_by = self.get_config_record()
		return {
			"config": cfg.to_dict(),
			"available_unflagged_policies": [d.to_dict() for d in UNFLAGGED_POLICY_REGISTRY.list_descriptors()],
			"available_readiness_policies": [d.to_dict() for d in READINESS_POLICY_REGISTRY.list_descriptors()],
			"updated_at": updated_at,
			"updated_by": updated_by,
		}

	def validate_and_normalize(self, raw_payload: Dict[str, Any]) -> FeedbackPolicyConfig:
		cfg = FeedbackPolicyConfig.from_dict(raw_payload)
		unflagged = UNFLAGGED_POLICY_REGISTRY.get(cfg.unflagged_policy)
		readiness = READINESS_POLICY_REGISTRY.get(cfg.readiness_policy)
		norm_unflagged = unflagged.validate_params(cfg.unflagged_params)
		norm_readiness = readiness.validate_params(cfg.readiness_params)
		return FeedbackPolicyConfig(
			unflagged_policy=cfg.unflagged_policy,
			unflagged_params=norm_unflagged,
			readiness_policy=cfg.readiness_policy,
			readiness_params=norm_readiness,
			min_labeled_rows=cfg.min_labeled_rows,
			min_positive_samples=cfg.min_positive_samples,
			min_negative_samples=cfg.min_negative_samples,
			debounce_seconds=cfg.debounce_seconds,
			allow_manual_promote=cfg.allow_manual_promote,
		)

	def update_config(self, payload: Dict[str, Any], updated_by: str) -> Dict[str, Any]:
		validated = self.validate_and_normalize(payload)
		existing = self.config_repo.get_by_key(LABEL_FEEDBACK_CONFIG_KEY)
		now = datetime.now(timezone.utc)
		if existing is None:
			entity = SystemConfig(
				config_id=uuid4(),
				config_key=LABEL_FEEDBACK_CONFIG_KEY,
				category=LABEL_FEEDBACK_CATEGORY,
				config_value=validated.to_dict(),
				description="Chính sách phản hồi nhãn tự động & điều kiện sẵn sàng huấn luyện",
				updated_by=updated_by,
				created_at=now,
				updated_at=now,
			)
		else:
			existing.config_value = validated.to_dict()
			existing.updated_by = updated_by
			existing.updated_at = now
			entity = existing
		self.config_repo.save(entity)
		return self.get_config_with_catalog()


__all__ = [
	"LABEL_FEEDBACK_CATEGORY",
	"LABEL_FEEDBACK_CONFIG_KEY",
	"LabelFeedbackConfigService",
]
