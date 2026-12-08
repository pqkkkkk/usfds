"""Repository ports for pluggable data source ingestion (ISS-070)."""
from abc import ABC, abstractmethod
from datetime import datetime
from typing import List, Optional
from uuid import UUID

from usfds_core.domain.entities.ingestion import (
	DataSourceConnection,
	IngestionApiKey,
	IngestionRun,
	IngestionSchedule,
)


class IDataSourceConnectionRepository(ABC):
	@abstractmethod
	def save(self, connection: DataSourceConnection) -> DataSourceConnection:
		raise NotImplementedError

	@abstractmethod
	def get_by_id(self, connection_id: UUID) -> Optional[DataSourceConnection]:
		raise NotImplementedError

	@abstractmethod
	def list_all(self, project_id: Optional[UUID] = None, active_only: bool = False) -> List[DataSourceConnection]:
		"""With `project_id`, return global connections plus those bound to that project."""
		raise NotImplementedError

	@abstractmethod
	def delete(self, connection_id: UUID) -> bool:
		raise NotImplementedError


class IIngestionScheduleRepository(ABC):
	@abstractmethod
	def save(self, schedule: IngestionSchedule) -> IngestionSchedule:
		raise NotImplementedError

	@abstractmethod
	def get_by_id(self, schedule_id: UUID) -> Optional[IngestionSchedule]:
		raise NotImplementedError

	@abstractmethod
	def list_by_project(self, project_id: UUID, owner_id: Optional[UUID] = None) -> List[IngestionSchedule]:
		raise NotImplementedError

	@abstractmethod
	def count_enabled_by_connection(self, connection_id: UUID) -> int:
		raise NotImplementedError

	@abstractmethod
	def delete(self, schedule_id: UUID) -> bool:
		raise NotImplementedError

	@abstractmethod
	def claim_due_schedules(self, now: datetime, stale_before: datetime, limit: int = 50) -> List[IngestionSchedule]:
		"""Atomically claim due, enabled schedules that have no live PENDING/RUNNING run.

		A claimed schedule has `next_run_at` advanced to `now + interval_minutes`. Two concurrent callers
		never claim the same schedule for the same due time. Runs created before `stale_before` are
		treated as dead and do not block the schedule.
		"""
		raise NotImplementedError


class IIngestionRunRepository(ABC):
	@abstractmethod
	def save(self, run: IngestionRun) -> IngestionRun:
		raise NotImplementedError

	@abstractmethod
	def get_by_id(self, run_id: UUID) -> Optional[IngestionRun]:
		raise NotImplementedError

	@abstractmethod
	def get_by_idempotency_key(self, project_id: UUID, idempotency_key: str) -> Optional[IngestionRun]:
		raise NotImplementedError

	@abstractmethod
	def list_by_project(
		self,
		project_id: UUID,
		owner_id: Optional[UUID] = None,
		schedule_id: Optional[UUID] = None,
		limit: int = 100,
	) -> List[IngestionRun]:
		raise NotImplementedError

	@abstractmethod
	def has_live_run_for_schedule(self, schedule_id: UUID, stale_before: datetime) -> bool:
		raise NotImplementedError

	def create_active_run(self, run: IngestionRun) -> IngestionRun:
		"""Insert an active PENDING/RUNNING scheduled run, raising ResourceConflictError on duplicate active run."""
		return self.save(run)

	def expire_stale_runs_for_schedule(self, schedule_id: UUID, stale_before: datetime, now: datetime) -> int:
		"""Mark timed-out PENDING/RUNNING runs for `schedule_id` as FAILED so a fresh run can proceed."""
		return 0


class IIngestionApiKeyRepository(ABC):
	@abstractmethod
	def save(self, key: IngestionApiKey) -> IngestionApiKey:
		raise NotImplementedError

	@abstractmethod
	def get_by_id(self, key_id: UUID) -> Optional[IngestionApiKey]:
		raise NotImplementedError

	@abstractmethod
	def get_by_hash(self, key_hash: str) -> Optional[IngestionApiKey]:
		raise NotImplementedError

	@abstractmethod
	def list_by_project(self, project_id: UUID) -> List[IngestionApiKey]:
		raise NotImplementedError
