from abc import ABC, abstractmethod
from typing import List, Optional
from uuid import UUID

from usfds_core.domain.entities.custom_report import CustomReport


class ICustomReportRepository(ABC):
	"""Abstract interface for saved custom report persistence. Every lookup is scoped by `project_id`."""

	@abstractmethod
	def save(self, report: CustomReport) -> CustomReport:
		"""Insert or update a CustomReport."""
		pass

	@abstractmethod
	def get_by_id(self, project_id: UUID, custom_report_id: UUID) -> Optional[CustomReport]:
		"""Retrieve a report only if it belongs to `project_id`."""
		pass

	@abstractmethod
	def get_by_name(self, project_id: UUID, name: str) -> Optional[CustomReport]:
		"""Retrieve a report by its unique (project, name) pair."""
		pass

	@abstractmethod
	def list_by_project(self, project_id: UUID, owner_id: Optional[UUID] = None) -> List[CustomReport]:
		"""List reports of a project, newest first."""
		pass

	@abstractmethod
	def delete(self, project_id: UUID, custom_report_id: UUID) -> bool:
		"""Delete a report of `project_id`; False when it does not exist in that project."""
		pass
