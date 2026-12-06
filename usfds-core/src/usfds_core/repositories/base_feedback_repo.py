"""Repository interfaces for SystemConfig and append-only LabelFeedbackJob (ISS-070)."""
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Dict, List, Optional, Sequence
from uuid import UUID

from usfds_core.domain.entities.dataset import Dataset
from usfds_core.domain.entities.feedback import (
	DatasetWatermarkSnapshot,
	LabelFeedbackJob,
	SystemConfig,
)


class ISystemConfigRepository(ABC):
	"""Abstract persistence port for key-value system configurations."""

	@abstractmethod
	def get_by_key(self, config_key: str) -> Optional[SystemConfig]:
		pass

	@abstractmethod
	def save(self, config: SystemConfig) -> SystemConfig:
		pass

	@abstractmethod
	def list_by_category(self, category: str) -> List[SystemConfig]:
		pass


class ILabelFeedbackJobRepository(ABC):
	"""Abstract persistence port for append-only LabelFeedbackJob execution records."""

	@abstractmethod
	def save(self, job: LabelFeedbackJob) -> LabelFeedbackJob:
		pass

	@abstractmethod
	def create_active_job(self, job: LabelFeedbackJob) -> LabelFeedbackJob:
		"""Insert an active PENDING/RUNNING job, raising ResourceConflictError if one is already active for dataset_id."""
		pass

	@abstractmethod
	def get_by_id(self, job_id: UUID) -> Optional[LabelFeedbackJob]:
		pass

	@abstractmethod
	def get_active_by_dataset(self, dataset_id: UUID) -> Optional[LabelFeedbackJob]:
		pass

	@abstractmethod
	def get_latest_by_dataset(self, dataset_id: UUID) -> Optional[LabelFeedbackJob]:
		pass

	@abstractmethod
	def get_latest_completed_by_dataset(self, dataset_id: UUID) -> Optional[LabelFeedbackJob]:
		pass

	@abstractmethod
	def list_by_dataset(self, dataset_id: UUID, limit: int = 20) -> List[LabelFeedbackJob]:
		pass

	@abstractmethod
	def list_latest_by_datasets(self, dataset_ids: Sequence[UUID]) -> Dict[UUID, LabelFeedbackJob]:
		pass

	@abstractmethod
	def compute_dataset_watermarks(
		self,
		datasets: Sequence[Dataset],
		policy_updated_at: Optional[datetime],
	) -> Dict[UUID, DatasetWatermarkSnapshot]:
		pass


__all__ = ["ILabelFeedbackJobRepository", "ISystemConfigRepository"]
