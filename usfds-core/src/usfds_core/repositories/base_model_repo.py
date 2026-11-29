from abc import ABC, abstractmethod
from typing import List, Optional, Union
from uuid import UUID

from usfds_core.domain.entities.enums import ModelStatus
from usfds_core.domain.entities.model import Model


class IModelRepository(ABC):
    """Abstract interface for Model entity persistence."""

    @abstractmethod
    def save(self, model: Model) -> Model:
        """Persist or update a Model."""
        pass

    @abstractmethod
    def get_by_id(self, model_id: UUID) -> Optional[Model]:
        """Retrieve a Model by its ID."""
        pass

    @abstractmethod
    def list_models(
        self,
        include_archived: bool = False,
        status: Optional[Union[ModelStatus, str]] = None,
    ) -> List[Model]:
        """List registered models (hides ARCHIVED by default)."""
        pass
