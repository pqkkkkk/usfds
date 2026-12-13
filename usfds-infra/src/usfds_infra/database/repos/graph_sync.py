"""SQLAlchemy repository for graph_sync_state persistence (ISS-066)."""
from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from usfds_core.domain.entities.enums import GraphSyncStatus
from usfds_core.domain.entities.graph_sync import GraphSyncRecord
from usfds_core.repositories.base_graph_sync_repo import IGraphSyncRepository
from usfds_infra.database.tables.graph_sync import GraphSyncStateModel


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
	if value is None:
		return None
	return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


class SqlGraphSyncRepository(IGraphSyncRepository):
	"""PostgreSQL/SQLite compatible SQLAlchemy repository for GraphSyncRecord."""

	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(row: GraphSyncStateModel) -> GraphSyncRecord:
		try:
			status = GraphSyncStatus(row.status)
		except ValueError:
			status = GraphSyncStatus.PENDING
		return GraphSyncRecord(
			sync_id=UUID(row.sync_id),
			project_id=UUID(row.project_id),
			engine_id=row.engine_id,
			detection_job_id=UUID(row.detection_job_id),
			status=status,
			nodes_synced=int(row.nodes_synced),
			edges_synced=int(row.edges_synced),
			source_fingerprint=row.source_fingerprint,
			error_message=row.error_message,
			attempt_count=int(row.attempt_count),
			synced_at=_as_utc(row.synced_at),
			created_at=_as_utc(row.created_at) or datetime.now(timezone.utc),
			updated_at=_as_utc(row.updated_at) or datetime.now(timezone.utc),
		)

	def get_by_key(
		self,
		project_id: UUID,
		engine_id: str,
		detection_job_id: UUID,
	) -> Optional[GraphSyncRecord]:
		stmt = select(GraphSyncStateModel).where(
			GraphSyncStateModel.project_id == str(project_id),
			GraphSyncStateModel.engine_id == engine_id,
			GraphSyncStateModel.detection_job_id == str(detection_job_id),
		)
		row = self.session.execute(stmt).scalar_one_or_none()
		return self._to_entity(row) if row is not None else None

	def list_by_project(
		self,
		project_id: UUID,
		engine_id: Optional[str] = None,
	) -> List[GraphSyncRecord]:
		stmt = select(GraphSyncStateModel).where(GraphSyncStateModel.project_id == str(project_id))
		if engine_id is not None:
			stmt = stmt.where(GraphSyncStateModel.engine_id == engine_id)
		stmt = stmt.order_by(GraphSyncStateModel.updated_at.desc(), GraphSyncStateModel.sync_id.asc())
		rows = self.session.execute(stmt).scalars().all()
		return [self._to_entity(r) for r in rows]

	def list_by_engine(self, engine_id: str) -> List[GraphSyncRecord]:
		stmt = (
			select(GraphSyncStateModel)
			.where(GraphSyncStateModel.engine_id == engine_id.strip().lower())
			.order_by(GraphSyncStateModel.updated_at.desc(), GraphSyncStateModel.sync_id.asc())
		)
		rows = self.session.execute(stmt).scalars().all()
		return [self._to_entity(r) for r in rows]

	def fail_stale_syncing(
		self,
		engine_id: Optional[str],
		older_than: datetime,
		error_message: str,
	) -> int:
		cutoff = _as_utc(older_than) or datetime.now(timezone.utc)
		now = datetime.now(timezone.utc)
		stmt = update(GraphSyncStateModel).where(
			GraphSyncStateModel.status == GraphSyncStatus.SYNCING.value,
			GraphSyncStateModel.updated_at < cutoff,
		)
		if engine_id is not None:
			stmt = stmt.where(GraphSyncStateModel.engine_id == engine_id.strip().lower())
		stmt = stmt.values(
			status=GraphSyncStatus.FAILED.value,
			error_message=str(error_message or "")[:2000],
			updated_at=now,
		)
		result = self.session.execute(stmt)
		self.session.flush()
		return int(result.rowcount or 0)

	def upsert(self, record: GraphSyncRecord) -> GraphSyncRecord:
		stmt = select(GraphSyncStateModel).where(
			GraphSyncStateModel.project_id == str(record.project_id),
			GraphSyncStateModel.engine_id == record.engine_id,
			GraphSyncStateModel.detection_job_id == str(record.detection_job_id),
		)
		row = self.session.execute(stmt).scalar_one_or_none()
		status_str = record.status.value if hasattr(record.status, "value") else str(record.status)
		now = datetime.now(timezone.utc)

		if row is None:
			row = GraphSyncStateModel(
				sync_id=str(record.sync_id),
				project_id=str(record.project_id),
				engine_id=record.engine_id,
				detection_job_id=str(record.detection_job_id),
				status=status_str,
				nodes_synced=int(record.nodes_synced),
				edges_synced=int(record.edges_synced),
				source_fingerprint=record.source_fingerprint,
				error_message=record.error_message,
				attempt_count=int(record.attempt_count),
				synced_at=_as_utc(record.synced_at),
				created_at=_as_utc(record.created_at) or now,
				updated_at=_as_utc(record.updated_at) or now,
			)
			self.session.add(row)
		else:
			row.status = status_str
			row.nodes_synced = int(record.nodes_synced)
			row.edges_synced = int(record.edges_synced)
			row.source_fingerprint = record.source_fingerprint
			row.error_message = record.error_message
			row.attempt_count = int(record.attempt_count)
			row.synced_at = _as_utc(record.synced_at)
			row.updated_at = _as_utc(record.updated_at) or now

		self.session.flush()
		return self._to_entity(row)

	def delete_by_project(
		self,
		project_id: UUID,
		engine_id: Optional[str] = None,
	) -> int:
		stmt = delete(GraphSyncStateModel).where(GraphSyncStateModel.project_id == str(project_id))
		if engine_id is not None:
			stmt = stmt.where(GraphSyncStateModel.engine_id == engine_id)
		result = self.session.execute(stmt)
		self.session.flush()
		return int(result.rowcount or 0)
