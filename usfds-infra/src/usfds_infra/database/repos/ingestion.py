"""SQLAlchemy repositories for pluggable data source ingestion (ISS-070)."""
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from usfds_core.domain.entities.enums import DataSourceType, IngestionRunStatus, WatermarkType
from usfds_core.domain.entities.ingestion import (
	DataSourceConnection,
	IngestionApiKey,
	IngestionRun,
	IngestionSchedule,
)
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.repositories.base_ingestion_repo import (
	IDataSourceConnectionRepository,
	IIngestionApiKeyRepository,
	IIngestionRunRepository,
	IIngestionScheduleRepository,
)
from usfds_infra.database.tables.ingestion import (
	DataSourceConnectionModel,
	IngestionApiKeyModel,
	IngestionRunModel,
	IngestionScheduleModel,
)

_LIVE_STATUSES = (IngestionRunStatus.PENDING.value, IngestionRunStatus.RUNNING.value)


def _utc(value: Optional[datetime]) -> Optional[datetime]:
	if value is None:
		return None
	return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _uuid(value: Optional[str]) -> Optional[UUID]:
	return UUID(value) if value else None


def _str(value: Optional[UUID]) -> Optional[str]:
	return str(value) if value else None


class SqlDataSourceConnectionRepository(IDataSourceConnectionRepository):
	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(row: DataSourceConnectionModel) -> DataSourceConnection:
		return DataSourceConnection(
			connection_id=UUID(row.connection_id),
			project_id=_uuid(row.project_id),
			user_id=UUID(row.user_id),
			name=row.name,
			connector_type=DataSourceType(row.connector_type),
			non_secret_config=dict(row.non_secret_config or {}),
			encrypted_secret=row.encrypted_secret,
			is_active=bool(row.is_active),
			created_at=_utc(row.created_at),
			updated_at=_utc(row.updated_at),
		)

	def save(self, connection: DataSourceConnection) -> DataSourceConnection:
		row = self.session.get(DataSourceConnectionModel, str(connection.connection_id))
		if row is None:
			row = DataSourceConnectionModel(connection_id=str(connection.connection_id))
			self.session.add(row)
		row.project_id = _str(connection.project_id)
		row.user_id = str(connection.user_id)
		row.name = connection.name
		row.connector_type = DataSourceType(connection.connector_type).value
		row.non_secret_config = dict(connection.non_secret_config)
		row.encrypted_secret = connection.encrypted_secret
		row.is_active = bool(connection.is_active)
		self.session.flush()
		return self._to_entity(row)

	def get_by_id(self, connection_id: UUID) -> Optional[DataSourceConnection]:
		row = self.session.get(DataSourceConnectionModel, str(connection_id))
		return self._to_entity(row) if row is not None else None

	def list_all(self, project_id: Optional[UUID] = None, active_only: bool = False) -> List[DataSourceConnection]:
		stmt = select(DataSourceConnectionModel).order_by(
			DataSourceConnectionModel.name, DataSourceConnectionModel.connection_id
		)
		if project_id is not None:
			stmt = stmt.where(
				or_(
					DataSourceConnectionModel.project_id.is_(None),
					DataSourceConnectionModel.project_id == str(project_id),
				)
			)
		if active_only:
			stmt = stmt.where(DataSourceConnectionModel.is_active.is_(True))
		return [self._to_entity(r) for r in self.session.execute(stmt).scalars().all()]

	def delete(self, connection_id: UUID) -> bool:
		result = self.session.execute(
			delete(DataSourceConnectionModel).where(DataSourceConnectionModel.connection_id == str(connection_id))
		)
		self.session.flush()
		return bool(result.rowcount)


class SqlIngestionScheduleRepository(IIngestionScheduleRepository):
	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(row: IngestionScheduleModel) -> IngestionSchedule:
		return IngestionSchedule(
			schedule_id=UUID(row.schedule_id),
			project_id=UUID(row.project_id),
			connection_id=UUID(row.connection_id),
			user_id=UUID(row.user_id),
			name=row.name,
			resource_spec=dict(row.resource_spec or {}),
			watermark_column=row.watermark_column,
			watermark_type=WatermarkType(row.watermark_type) if row.watermark_type else None,
			last_watermark=row.last_watermark,
			interval_minutes=int(row.interval_minutes),
			is_enabled=bool(row.is_enabled),
			next_run_at=_utc(row.next_run_at),
			options=dict(row.options or {}),
			created_at=_utc(row.created_at),
			updated_at=_utc(row.updated_at),
		)

	def save(self, schedule: IngestionSchedule) -> IngestionSchedule:
		row = self.session.get(IngestionScheduleModel, str(schedule.schedule_id))
		if row is None:
			row = IngestionScheduleModel(schedule_id=str(schedule.schedule_id))
			self.session.add(row)
		row.project_id = str(schedule.project_id)
		row.connection_id = str(schedule.connection_id)
		row.user_id = str(schedule.user_id)
		row.name = schedule.name
		row.resource_spec = dict(schedule.resource_spec)
		row.watermark_column = schedule.watermark_column
		row.watermark_type = WatermarkType(schedule.watermark_type).value if schedule.watermark_type else None
		row.last_watermark = schedule.last_watermark
		row.interval_minutes = int(schedule.interval_minutes)
		row.is_enabled = bool(schedule.is_enabled)
		row.next_run_at = schedule.next_run_at
		row.options = dict(schedule.options)
		self.session.flush()
		return self._to_entity(row)

	def get_by_id(self, schedule_id: UUID) -> Optional[IngestionSchedule]:
		row = self.session.get(IngestionScheduleModel, str(schedule_id))
		return self._to_entity(row) if row is not None else None

	def list_by_project(self, project_id: UUID, owner_id: Optional[UUID] = None) -> List[IngestionSchedule]:
		stmt = select(IngestionScheduleModel).where(IngestionScheduleModel.project_id == str(project_id))
		if owner_id is not None:
			stmt = stmt.where(IngestionScheduleModel.user_id == str(owner_id))
		stmt = stmt.order_by(IngestionScheduleModel.name, IngestionScheduleModel.schedule_id)
		return [self._to_entity(r) for r in self.session.execute(stmt).scalars().all()]

	def count_enabled_by_connection(self, connection_id: UUID) -> int:
		stmt = select(func.count()).select_from(IngestionScheduleModel).where(
			IngestionScheduleModel.connection_id == str(connection_id),
			IngestionScheduleModel.is_enabled.is_(True),
		)
		return int(self.session.execute(stmt).scalar_one())

	def delete(self, schedule_id: UUID) -> bool:
		result = self.session.execute(
			delete(IngestionScheduleModel).where(IngestionScheduleModel.schedule_id == str(schedule_id))
		)
		self.session.flush()
		return bool(result.rowcount)

	def claim_due_schedules(self, now: datetime, stale_before: datetime, limit: int = 50) -> List[IngestionSchedule]:
		live_run = (
			select(IngestionRunModel.run_id)
			.where(
				IngestionRunModel.schedule_id == IngestionScheduleModel.schedule_id,
				IngestionRunModel.status.in_(_LIVE_STATUSES),
				IngestionRunModel.created_at >= stale_before,
			)
			.exists()
		)
		due = self.session.execute(
			select(IngestionScheduleModel)
			.where(
				IngestionScheduleModel.is_enabled.is_(True),
				IngestionScheduleModel.next_run_at <= now,
				~live_run,
			)
			.order_by(IngestionScheduleModel.next_run_at, IngestionScheduleModel.schedule_id)
			.limit(limit)
		).scalars().all()
		claimed: List[IngestionSchedule] = []
		for row in due:
			# Compare-and-set on next_run_at: a concurrent replica that already claimed this cycle moved it forward.
			result = self.session.execute(
				update(IngestionScheduleModel)
				.where(
					IngestionScheduleModel.schedule_id == row.schedule_id,
					IngestionScheduleModel.is_enabled.is_(True),
					IngestionScheduleModel.next_run_at == row.next_run_at,
				)
				.values(next_run_at=now + timedelta(minutes=int(row.interval_minutes)))
				.execution_options(synchronize_session=False)
			)
			if result.rowcount == 1:
				self.session.refresh(row)
				claimed.append(self._to_entity(row))
		self.session.flush()
		return claimed


class SqlIngestionRunRepository(IIngestionRunRepository):
	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(row: IngestionRunModel) -> IngestionRun:
		return IngestionRun(
			run_id=UUID(row.run_id),
			project_id=UUID(row.project_id),
			user_id=UUID(row.user_id),
			source_type=DataSourceType(row.source_type),
			status=IngestionRunStatus(row.status),
			connection_id=_uuid(row.connection_id),
			schedule_id=_uuid(row.schedule_id),
			idempotency_key=row.idempotency_key,
			watermark_from=row.watermark_from,
			watermark_to=row.watermark_to,
			dataset_id=_uuid(row.dataset_id),
			artifact_id=_uuid(row.artifact_id),
			rows_ingested=int(row.rows_ingested),
			bytes_ingested=int(row.bytes_ingested),
			staged_path=row.staged_path,
			options=dict(row.options or {}),
			result_meta=dict(row.result_meta or {}),
			error_message=row.error_message,
			created_at=_utc(row.created_at),
			started_at=_utc(row.started_at),
			finished_at=_utc(row.finished_at),
		)

	def save(self, run: IngestionRun) -> IngestionRun:
		row = self.session.get(IngestionRunModel, str(run.run_id))
		if row is None:
			row = IngestionRunModel(run_id=str(run.run_id))
			self.session.add(row)
		row.project_id = str(run.project_id)
		row.user_id = str(run.user_id)
		row.source_type = DataSourceType(run.source_type).value
		row.status = IngestionRunStatus(run.status).value
		row.connection_id = _str(run.connection_id)
		row.schedule_id = _str(run.schedule_id)
		row.idempotency_key = run.idempotency_key
		row.watermark_from = run.watermark_from
		row.watermark_to = run.watermark_to
		row.dataset_id = _str(run.dataset_id)
		row.artifact_id = _str(run.artifact_id)
		row.rows_ingested = int(run.rows_ingested)
		row.bytes_ingested = int(run.bytes_ingested)
		row.staged_path = run.staged_path
		row.options = dict(run.options)
		row.result_meta = dict(run.result_meta)
		row.error_message = run.error_message
		row.created_at = run.created_at
		row.started_at = run.started_at
		row.finished_at = run.finished_at
		self.session.flush()
		return self._to_entity(row)

	def get_by_id(self, run_id: UUID) -> Optional[IngestionRun]:
		row = self.session.get(IngestionRunModel, str(run_id))
		return self._to_entity(row) if row is not None else None

	def get_by_idempotency_key(self, project_id: UUID, idempotency_key: str) -> Optional[IngestionRun]:
		row = self.session.execute(
			select(IngestionRunModel).where(
				IngestionRunModel.project_id == str(project_id),
				IngestionRunModel.idempotency_key == idempotency_key,
			)
		).scalar_one_or_none()
		return self._to_entity(row) if row is not None else None

	def list_by_project(
		self,
		project_id: UUID,
		owner_id: Optional[UUID] = None,
		schedule_id: Optional[UUID] = None,
		limit: int = 100,
	) -> List[IngestionRun]:
		stmt = select(IngestionRunModel).where(IngestionRunModel.project_id == str(project_id))
		if owner_id is not None:
			stmt = stmt.where(IngestionRunModel.user_id == str(owner_id))
		if schedule_id is not None:
			stmt = stmt.where(IngestionRunModel.schedule_id == str(schedule_id))
		stmt = stmt.order_by(IngestionRunModel.created_at.desc(), IngestionRunModel.run_id).limit(limit)
		return [self._to_entity(r) for r in self.session.execute(stmt).scalars().all()]

	def has_live_run_for_schedule(self, schedule_id: UUID, stale_before: datetime) -> bool:
		stmt = select(func.count()).select_from(IngestionRunModel).where(
			IngestionRunModel.schedule_id == str(schedule_id),
			IngestionRunModel.status.in_(_LIVE_STATUSES),
			IngestionRunModel.created_at >= stale_before,
		)
		return int(self.session.execute(stmt).scalar_one()) > 0

	def create_active_run(self, run: IngestionRun) -> IngestionRun:
		try:
			with self.session.begin_nested():
				return self.save(run)
		except IntegrityError as exc:
			raise ResourceConflictError(
				"Lịch này đang có lượt nạp chưa hoàn tất; vui lòng đợi lượt hiện tại kết thúc."
			) from exc

	def expire_stale_runs_for_schedule(self, schedule_id: UUID, stale_before: datetime, now: datetime) -> int:
		result = self.session.execute(
			update(IngestionRunModel)
			.where(
				IngestionRunModel.schedule_id == str(schedule_id),
				IngestionRunModel.status.in_(_LIVE_STATUSES),
				IngestionRunModel.created_at < stale_before,
			)
			.values(
				status=IngestionRunStatus.FAILED.value,
				finished_at=now,
				error_message="Lượt nạp quá thời gian chờ (stale timeout).",
			)
			.execution_options(synchronize_session=False)
		)
		self.session.flush()
		return int(result.rowcount or 0)


class SqlIngestionApiKeyRepository(IIngestionApiKeyRepository):
	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(row: IngestionApiKeyModel) -> IngestionApiKey:
		return IngestionApiKey(
			key_id=UUID(row.key_id),
			project_id=UUID(row.project_id),
			user_id=UUID(row.user_id),
			name=row.name,
			key_prefix=row.key_prefix,
			key_hash=row.key_hash,
			scopes=list(row.scopes or []),
			is_active=bool(row.is_active),
			expires_at=_utc(row.expires_at),
			last_used_at=_utc(row.last_used_at),
			created_at=_utc(row.created_at),
		)

	def save(self, key: IngestionApiKey) -> IngestionApiKey:
		row = self.session.get(IngestionApiKeyModel, str(key.key_id))
		if row is None:
			row = IngestionApiKeyModel(key_id=str(key.key_id))
			self.session.add(row)
		row.project_id = str(key.project_id)
		row.user_id = str(key.user_id)
		row.name = key.name
		row.key_prefix = key.key_prefix
		row.key_hash = key.key_hash
		row.scopes = list(key.scopes)
		row.is_active = bool(key.is_active)
		row.expires_at = key.expires_at
		row.last_used_at = key.last_used_at
		row.created_at = key.created_at
		self.session.flush()
		return self._to_entity(row)

	def get_by_id(self, key_id: UUID) -> Optional[IngestionApiKey]:
		row = self.session.get(IngestionApiKeyModel, str(key_id))
		return self._to_entity(row) if row is not None else None

	def get_by_hash(self, key_hash: str) -> Optional[IngestionApiKey]:
		row = self.session.execute(
			select(IngestionApiKeyModel).where(IngestionApiKeyModel.key_hash == key_hash)
		).scalar_one_or_none()
		return self._to_entity(row) if row is not None else None

	def list_by_project(self, project_id: UUID) -> List[IngestionApiKey]:
		stmt = (
			select(IngestionApiKeyModel)
			.where(IngestionApiKeyModel.project_id == str(project_id))
			.order_by(IngestionApiKeyModel.created_at.desc(), IngestionApiKeyModel.key_id)
		)
		return [self._to_entity(r) for r in self.session.execute(stmt).scalars().all()]
