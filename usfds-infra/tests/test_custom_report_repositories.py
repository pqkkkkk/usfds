"""M1 acceptance tests for the custom report repository (ISS-069)."""
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from usfds_core.domain.entities.custom_report import CustomReport
from usfds_core.domain.entities.system import Project, User
from usfds_core.domain.entities.enums import UserStatus
from usfds_infra.database.repos.auth import SqlUserRepository
from usfds_infra.database.repos.custom_report import SqlCustomReportRepository
from usfds_infra.database.repos.project import SqliteProjectRepository

_SPEC = {"measures": ["tx_count"], "dimensions": ["final_action"], "chart_type": "BAR"}


def test_custom_report_repo_crud_is_project_scoped(db_session):
	"""ISS-069, INV-002: every lookup is keyed by (project_id, custom_report_id); names are unique per project."""
	owner = SqlUserRepository(db_session).save(User(
		user_id=uuid4(), username="cr_owner", email="cr@usfds.local", full_name="CR Owner",
		password_hash="h", status=UserStatus.ACTIVE,
	))
	proj_repo = SqliteProjectRepository(db_session)
	project_a = proj_repo.save(Project(project_name="A", user_id=owner.user_id))
	project_b = proj_repo.save(Project(project_name="B", user_id=owner.user_id))
	repo = SqlCustomReportRepository(db_session)

	report = repo.save(CustomReport(project_id=project_a.project_id, owner_id=owner.user_id, name="Theo hành động", spec=_SPEC, description="d"))
	fetched = repo.get_by_id(project_a.project_id, report.custom_report_id)
	assert fetched is not None and fetched.spec == _SPEC and fetched.owner_id == owner.user_id
	assert repo.get_by_id(project_b.project_id, report.custom_report_id) is None  # cross-project lookup misses
	assert repo.get_by_name(project_a.project_id, "Theo hành động").custom_report_id == report.custom_report_id
	assert [r.name for r in repo.list_by_project(project_a.project_id)] == ["Theo hành động"]
	assert repo.list_by_project(project_b.project_id) == []

	report.name = "Đã đổi tên"
	report.spec = {**_SPEC, "chart_type": "PIE"}
	repo.save(report)
	assert repo.get_by_id(project_a.project_id, report.custom_report_id).spec["chart_type"] == "PIE"

	assert repo.delete(project_b.project_id, report.custom_report_id) is False  # cannot delete across projects
	assert repo.delete(project_a.project_id, report.custom_report_id) is True
	assert repo.get_by_id(project_a.project_id, report.custom_report_id) is None

	repo.save(CustomReport(project_id=project_a.project_id, owner_id=owner.user_id, name="Trùng tên", spec=_SPEC))
	repo.save(CustomReport(project_id=project_b.project_id, owner_id=owner.user_id, name="Trùng tên", spec=_SPEC))  # same name, other project
	with pytest.raises(IntegrityError):
		repo.save(CustomReport(project_id=project_a.project_id, owner_id=owner.user_id, name="Trùng tên", spec=_SPEC))
