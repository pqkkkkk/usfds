"""SQLAlchemy repository for saved custom reports (ISS-069)."""
from typing import List, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from usfds_core.domain.entities.custom_report import CustomReport
from usfds_core.repositories.base_custom_report_repo import ICustomReportRepository
from usfds_infra.database.models import CustomReportModel


class SqlCustomReportRepository(ICustomReportRepository):
	"""SQLAlchemy implementation of ICustomReportRepository; every lookup is keyed by project_id (INV-002)."""

	def __init__(self, session: Session) -> None:
		self.session = session

	@staticmethod
	def _to_entity(model: CustomReportModel) -> CustomReport:
		return CustomReport(
			custom_report_id=UUID(model.custom_report_id),
			project_id=UUID(model.project_id),
			owner_id=UUID(model.owner_id),
			name=model.name,
			description=model.description or "",
			spec=dict(model.spec or {}),
			spec_version=model.spec_version,
			created_at=model.created_at,
			updated_at=model.updated_at,
		)

	def _get_model(self, project_id: UUID, custom_report_id: UUID) -> Optional[CustomReportModel]:
		model = self.session.get(CustomReportModel, str(custom_report_id))
		return model if model is not None and model.project_id == str(project_id) else None

	def save(self, report: CustomReport) -> CustomReport:
		model = self.session.get(CustomReportModel, str(report.custom_report_id))
		if model is None:
			model = CustomReportModel(
				custom_report_id=str(report.custom_report_id),
				project_id=str(report.project_id),
				owner_id=str(report.owner_id),
			)
			self.session.add(model)
		elif model.project_id != str(report.project_id):
			raise ValueError("Báo cáo tùy chỉnh không thuộc dự án này.")
		model.name = report.name
		model.description = report.description
		model.spec = report.spec
		model.spec_version = report.spec_version
		self.session.flush()
		self.session.refresh(model)
		return self._to_entity(model)

	def get_by_id(self, project_id: UUID, custom_report_id: UUID) -> Optional[CustomReport]:
		model = self._get_model(project_id, custom_report_id)
		return self._to_entity(model) if model else None

	def get_by_name(self, project_id: UUID, name: str) -> Optional[CustomReport]:
		model = self.session.scalars(
			select(CustomReportModel).where(CustomReportModel.project_id == str(project_id), CustomReportModel.name == name)
		).first()
		return self._to_entity(model) if model else None

	def list_by_project(self, project_id: UUID, owner_id: Optional[UUID] = None) -> List[CustomReport]:
		stmt = select(CustomReportModel).where(CustomReportModel.project_id == str(project_id))
		if owner_id is not None:
			stmt = stmt.where(CustomReportModel.owner_id == str(owner_id))
		models = self.session.scalars(
			stmt.order_by(CustomReportModel.created_at.desc(), CustomReportModel.name)
		).all()
		return [self._to_entity(m) for m in models]

	def delete(self, project_id: UUID, custom_report_id: UUID) -> bool:
		model = self._get_model(project_id, custom_report_id)
		if model is None:
			return False
		self.session.delete(model)
		self.session.flush()
		return True
