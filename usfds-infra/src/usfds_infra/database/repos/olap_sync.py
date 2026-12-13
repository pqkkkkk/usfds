"""SQLAlchemy repository for olap_sync_state persistence (ISS-067)."""

from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from usfds_core.domain.entities.enums import OlapSyncStatus
from usfds_core.domain.entities.olap_sync import OlapSyncRecord
from usfds_core.repositories.base_olap_sync_repo import IOlapSyncRepository
from usfds_infra.database.tables.olap_sync import OlapSyncStateModel


def _to_utc(dt: Optional[datetime]) -> Optional[datetime]:
	if dt is None:
		return None
	return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class SqlOlapSyncRepository(IOlapSyncRepository):
	"""PostgreSQL/SQLite compatible repository for OLAP sync state records."""

	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(row: OlapSyncStateModel) -> OlapSyncRecord:
		try:
			status_val = OlapSyncStatus(row.status)
		except ValueError:
			status_val = OlapSyncStatus.PENDING
		return OlapSyncRecord(
			sync_id=UUID(row.sync_id),
			project_id=UUID(row.project_id),
			engine_id=row.engine_id,
			detection_job_id=UUID(row.detection_job_id),
			status=status_val,
			records_synced=int(row.records_synced or 0),
			source_fingerprint=row.source_fingerprint,
			error_message=row.error_message,
			attempt_count=int(row.attempt_count or 0),
			synced_at=_to_utc(row.synced_at),
			created_at=_to_utc(row.created_at) or datetime.now(timezone.utc),
			updated_at=_to_utc(row.updated_at) or datetime.now(timezone.utc),
		)

	def upsert(self, record: OlapSyncRecord) -> OlapSyncRecord:
		engine_key = record.engine_id.strip().lower()
		status_str = record.status.value if hasattr(record.status, "value") else str(record.status)
		now = datetime.now(timezone.utc)

		stmt = select(OlapSyncStateModel).where(
			OlapSyncStateModel.project_id == str(record.project_id),
			OlapSyncStateModel.engine_id == engine_key,
			OlapSyncStateModel.detection_job_id == str(record.detection_job_id),
		)
		existing = self.session.execute(stmt).scalar_one_or_none()

		if existing is None:
			existing = OlapSyncStateModel(
				sync_id=str(record.sync_id),
				project_id=str(record.project_id),
				engine_id=engine_key,
				detection_job_id=str(record.detection_job_id),
				status=status_str,
				records_synced=int(record.records_synced or 0),
				source_fingerprint=record.source_fingerprint,
				error_message=record.error_message,
				attempt_count=int(record.attempt_count or 0),
				synced_at=_to_utc(record.synced_at),
				created_at=_to_utc(record.created_at) or now,
				updated_at=_to_utc(record.updated_at) or now,
			)
			self.session.add(existing)
		else:
			existing.status = status_str
			existing.records_synced = int(record.records_synced or 0)
			existing.source_fingerprint = record.source_fingerprint
			existing.error_message = record.error_message
			existing.attempt_count = int(record.attempt_count or 0)
			existing.synced_at = _to_utc(record.synced_at)
			existing.updated_at = _to_utc(record.updated_at) or now

		try:
			self.session.flush()
		except Exception:
			self.session.rollback()
			raise
		return self._to_entity(existing)

	def get_by_project_engine_job(
		self,
		project_id: UUID,
		engine_id: str,
		detection_job_id: UUID,
	) -> Optional[OlapSyncRecord]:
		stmt = select(OlapSyncStateModel).where(
			OlapSyncStateModel.project_id == str(project_id),
			OlapSyncStateModel.engine_id == engine_id.strip().lower(),
			OlapSyncStateModel.detection_job_id == str(detection_job_id),
		)
		row = self.session.execute(stmt).scalar_one_or_none()
		return self._to_entity(row) if row else None

	def list_by_project(
		self,
		project_id: UUID,
		engine_id: Optional[str] = None,
	) -> List[OlapSyncRecord]:
		stmt = select(OlapSyncStateModel).where(OlapSyncStateModel.project_id == str(project_id))
		if engine_id is not None:
			stmt = stmt.where(OlapSyncStateModel.engine_id == engine_id.strip().lower())
		stmt = stmt.order_by(OlapSyncStateModel.updated_at.desc(), OlapSyncStateModel.sync_id.asc())
		rows = self.session.execute(stmt).scalars().all()
		return [self._to_entity(r) for r in rows]

	def list_by_engine(self, engine_id: str) -> List[OlapSyncRecord]:
		stmt = (
			select(OlapSyncStateModel)
			.where(OlapSyncStateModel.engine_id == engine_id.strip().lower())
			.order_by(OlapSyncStateModel.updated_at.desc(), OlapSyncStateModel.sync_id.asc())
		)
		rows = self.session.execute(stmt).scalars().all()
		return [self._to_entity(r) for r in rows]

	def fail_stale_syncing(
		self,
		engine_id: Optional[str],
		older_than: datetime,
		error_message: str,
	) -> int:
		cutoff = _to_utc(older_than) or datetime.now(timezone.utc)
		now = datetime.now(timezone.utc)
		stmt = update(OlapSyncStateModel).where(
			OlapSyncStateModel.status == OlapSyncStatus.SYNCING.value,
			OlapSyncStateModel.updated_at < cutoff,
		)
		if engine_id is not None:
			stmt = stmt.where(OlapSyncStateModel.engine_id == engine_id.strip().lower())
		stmt = stmt.values(
			status=OlapSyncStatus.FAILED.value,
			error_message=str(error_message or "")[:2000],
			updated_at=now,
		)
		res = self.session.execute(stmt)
		self.session.flush()
		return int(res.rowcount or 0)

	def delete_by_project(
		self,
		project_id: UUID,
		engine_id: Optional[str] = None,
	) -> int:
		stmt = delete(OlapSyncStateModel).where(OlapSyncStateModel.project_id == str(project_id))
		if engine_id is not None:
			stmt = stmt.where(OlapSyncStateModel.engine_id == engine_id.strip().lower())
		res = self.session.execute(stmt)
		self.session.flush()
		return int(res.rowcount or 0)
