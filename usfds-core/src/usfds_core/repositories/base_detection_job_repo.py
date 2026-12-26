from abc import ABC, abstractmethod
from typing import List, Optional
from uuid import UUID

from usfds_core.domain.entities.detection import DetectionJob


class DuplicateDetectionIdempotencyKeyError(ValueError):
    """Raised when saving a DetectionJob violates UQ(project_id, idempotency_key)."""


class IDetectionJobRepository(ABC):
    """Abstract interface for DetectionJob persistence."""

    @abstractmethod
    def save(self, job: DetectionJob) -> DetectionJob:
        """Persist or update a DetectionJob."""
        pass

    @abstractmethod
    def get_by_id(self, job_id: UUID) -> Optional[DetectionJob]:
        """Retrieve a DetectionJob by ID."""
        pass

    @abstractmethod
    def list_by_deployment(self, deployment_id: UUID) -> List[DetectionJob]:
        """List all detection jobs associated with a deployment."""
        pass

    @abstractmethod
    def list_by_project(self, project_id: UUID) -> List[DetectionJob]:
        """List all detection jobs associated with a project."""
        pass

    @abstractmethod
    def list_active_by_target_artifact_ids(self, artifact_ids: List[UUID]) -> List[DetectionJob]:
        """List PENDING or RUNNING detection jobs targeting any of the given dataset artifact IDs."""
        pass

    def get_by_idempotency_key(self, project_id: UUID, idempotency_key: str) -> Optional[DetectionJob]:
        """Retrieve a DetectionJob matching (project_id, idempotency_key) if present."""
        return None

    def find_active_duplicate(self, project_id: UUID, policy_fingerprint: str) -> Optional[DetectionJob]:
        """Find an in-flight PENDING/RUNNING DetectionJob in project_id with the same policy_fingerprint."""
        return None
