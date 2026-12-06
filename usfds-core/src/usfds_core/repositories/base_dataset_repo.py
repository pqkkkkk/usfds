from abc import ABC, abstractmethod
from typing import List, Optional, Union
from uuid import UUID

from usfds_core.domain.entities.dataset import Dataset
from usfds_core.domain.entities.enums import DatasetPurpose, DatasetStatus, TrainingReadiness


class IDatasetRepository(ABC):
    """Abstract interface for Dataset persistence."""

    @abstractmethod
    def save(self, dataset: Dataset) -> Dataset:
        """Persist or update a Dataset entity."""
        pass

    @abstractmethod
    def get_by_id(self, dataset_id: UUID) -> Optional[Dataset]:
        """Retrieve a Dataset entity by its ID."""
        pass

    @abstractmethod
    def get_by_name(self, project_id: UUID, dataset_name: str) -> Optional[Dataset]:
        """Retrieve a Dataset entity by its name within a project."""
        pass

    @abstractmethod
    def list_by_project(
        self,
        project_id: UUID,
        include_archived: bool = False,
    ) -> List[Dataset]:
        """List datasets belonging to a given project."""
        pass

    @abstractmethod
    def list_all(
        self,
        project_id: Optional[UUID] = None,
        search: Optional[str] = None,
        include_archived: bool = False,
        status: Optional[Union[DatasetStatus, str]] = None,
        purpose: Optional[Union[DatasetPurpose, str]] = None,
        readiness: Optional[Union[TrainingReadiness, str]] = None,
    ) -> List[Dataset]:
        """List datasets with optional filtering by project, status, purpose, readiness, search query, or include_archived."""
        pass

    @abstractmethod
    def delete(self, dataset_id: UUID) -> bool:
        """Delete a dataset by ID. Returns True if deleted, False otherwise."""
        pass


__all__ = ["IDatasetRepository"]
