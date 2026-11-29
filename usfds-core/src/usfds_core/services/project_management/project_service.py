from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple, Union
from uuid import UUID, uuid4

from usfds_core.domain.entities.enums import (
    DetectionJobStatus,
    ProjectStatus,
    RoleScope,
    TrainingRunStatus,
)
from usfds_core.domain.entities.system import Project
from usfds_core.domain.exceptions import ResourceConflictError
from usfds_core.repositories.base_dataset_artifact_repo import IDatasetArtifactRepository
from usfds_core.repositories.base_dataset_repo import IDatasetRepository
from usfds_core.repositories.base_detection_job_repo import IDetectionJobRepository
from usfds_core.repositories.base_project_repo import IProjectRepository
from usfds_core.repositories.base_rbac_repo import IProjectMemberRepository, IRoleRepository
from usfds_core.repositories.base_rule_repo import IRuleRepository
from usfds_core.repositories.base_training_run_repo import ITrainingRunRepository
from usfds_core.repositories.in_memory_repos import InMemoryProjectRepository
from usfds_core.storage.base_storage import IFileStorage


class ProjectManagementService:
    """Application Service managing Project lifecycle, cross-resource governance,
    and RAW schema locking/unlocking rules (BR-PM-01 through BR-PM-08).
    """

    def __init__(
        self,
        project_repo: Optional[IProjectRepository] = None,
        dataset_repo: Optional[IDatasetRepository] = None,
        artifact_repo: Optional[IDatasetArtifactRepository] = None,
        rule_repo: Optional[IRuleRepository] = None,
        training_run_repo: Optional[ITrainingRunRepository] = None,
        detection_job_repo: Optional[IDetectionJobRepository] = None,
        file_storage: Optional[IFileStorage] = None,
        member_repo: Optional[IProjectMemberRepository] = None,
        role_repo: Optional[IRoleRepository] = None,
    ) -> None:
        self.project_repo = project_repo or InMemoryProjectRepository()
        self.dataset_repo = dataset_repo
        self.artifact_repo = artifact_repo
        self.rule_repo = rule_repo
        self.training_run_repo = training_run_repo
        self.detection_job_repo = detection_job_repo
        self.file_storage = file_storage
        self.member_repo = member_repo
        self.role_repo = role_repo

    def _compute_project_stats(self, project_id: UUID) -> Dict[str, int]:
        datasets_count = (
            len(self.dataset_repo.list_by_project(project_id))
            if self.dataset_repo is not None
            else 0
        )
        rules_count = (
            len(
                [
                    r for r in self.rule_repo.list_by_project(project_id)
                    if str(r.status.value if hasattr(r.status, "value") else r.status) != "ARCHIVED"
                ]
            )
            if self.rule_repo is not None
            else 0
        )
        detection_jobs_count = (
            len(self.detection_job_repo.list_by_project(project_id))
            if self.detection_job_repo is not None
            else 0
        )
        return {
            "datasets_count": datasets_count,
            "rules_count": rules_count,
            "detection_jobs_count": detection_jobs_count,
        }

    def _check_active_workloads(self, project_id: UUID, action_label: str = "lưu trữ") -> None:
        """Enforces BR-PM-08: Prevents archiving a project with active/running jobs or training runs."""
        if self.detection_job_repo is not None:
            jobs = self.detection_job_repo.list_by_project(project_id)
            active_jobs = [
                j for j in jobs
                if str(j.status.value if hasattr(j.status, "value") else j.status)
                in (DetectionJobStatus.RUNNING.value, DetectionJobStatus.PENDING.value)
            ]
            if active_jobs:
                raise ResourceConflictError(
                    f"Không thể {action_label} dự án '{project_id}' khi đang có {len(active_jobs)} "
                    f"tác vụ DetectionJob ở trạng thái RUNNING/PENDING."
                )

        if self.training_run_repo is not None:
            runs = self.training_run_repo.list_active_by_project(project_id)
            if runs:
                raise ResourceConflictError(
                    f"Không thể {action_label} dự án '{project_id}' khi đang có {len(runs)} "
                    f"tiến trình huấn luyện (TrainingRun) ở trạng thái RUNNING/PENDING."
                )

    def create_project(
        self,
        project_name: str,
        user_id: Optional[Union[UUID, str]] = None,
        description: Optional[str] = None,
        project_id: Optional[Union[UUID, str]] = None,
    ) -> Project:
        """Creates a new Project with unlocked schema (raw_schema = None) and enforces BR-PM-07 uniqueness."""
        clean_name = (project_name or "").strip()
        if not clean_name:
            raise ValueError("Tên dự án (project_name) không được để trống.")

        effective_user_id = UUID(str(user_id)) if user_id else uuid4()
        effective_project_id = UUID(str(project_id)) if project_id else uuid4()

        existing = self.project_repo.get_by_name(effective_user_id, clean_name)
        if existing is not None:
            raise ValueError(
                f"Dự án với tên '{clean_name}' đã tồn tại cho người dùng này. Vui lòng chọn tên khác."
            )

        now = datetime.now(timezone.utc)
        project = Project(
            project_id=effective_project_id,
            project_name=clean_name,
            user_id=effective_user_id,
            description=description,
            status=ProjectStatus.ACTIVE,
            base_dataset_id=None,
            raw_schema=None,
            created_at=now,
            updated_at=now,
        )
        saved = self.project_repo.save(project)
        if self.member_repo is not None and self.role_repo is not None:
            proj_admin_role = self.role_repo.get_by_scope_and_name(RoleScope.PROJECT, "project_admin")
            if proj_admin_role is not None:
                self.member_repo.add_member(saved.project_id, effective_user_id, proj_admin_role.role_id, added_by=effective_user_id)
        return saved

    def get_project(self, project_id: Union[UUID, str]) -> Project:
        """Retrieves a Project by ID or raises LookupError if not found."""
        p_uuid = UUID(str(project_id))
        project = self.project_repo.get_by_id(p_uuid)
        if not project:
            raise LookupError(f"Dự án '{p_uuid}' không tồn tại.")
        return project

    def get_project_with_stats(self, project_id: Union[UUID, str]) -> Tuple[Project, Dict[str, int]]:
        """Retrieves a Project along with resource counts."""
        project = self.get_project(project_id)
        stats = self._compute_project_stats(project.project_id)
        return project, stats

    def list_projects(
        self,
        user_id: Optional[Union[UUID, str]] = None,
        status: Optional[Union[ProjectStatus, str]] = None,
        search: Optional[str] = None,
        include_archived: bool = False,
    ) -> List[Tuple[Project, Dict[str, int]]]:
        """Lists projects with optional filtering and attaches resource statistics."""
        u_uuid = UUID(str(user_id)) if user_id else None
        projects = self.project_repo.list_all(
            user_id=u_uuid,
            status=status,
            search=search,
            include_archived=include_archived,
        )
        return [(p, self._compute_project_stats(p.project_id)) for p in projects]

    def update_project(
        self,
        project_id: Union[UUID, str],
        project_name: Optional[str] = None,
        description: Optional[str] = None,
        status: Optional[Union[ProjectStatus, str]] = None,
    ) -> Project:
        """Updates Project metadata or status while enforcing BR-PM-07, BR-PM-08, and archive guards."""
        project = self.get_project(project_id)
        current_status = (
            project.status.value if hasattr(project.status, "value") else str(project.status)
        )
        target_status: Optional[ProjectStatus] = None
        if status is not None:
            target_status = (
                status
                if isinstance(status, ProjectStatus)
                else ProjectStatus(str(status).upper())
            )

        if current_status == ProjectStatus.ARCHIVED.value and target_status != ProjectStatus.ACTIVE:
            raise ResourceConflictError(
                f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể chỉnh sửa."
            )

        if project_name is not None:
            clean_name = project_name.strip()
            if not clean_name:
                raise ValueError("Tên dự án (project_name) không được để trống.")
            if clean_name.lower() != project.project_name.lower():
                existing = self.project_repo.get_by_name(project.user_id, clean_name)
                if existing is not None and existing.project_id != project.project_id:
                    raise ValueError(
                        f"Dự án với tên '{clean_name}' đã tồn tại cho người dùng này. Vui lòng chọn tên khác."
                    )
            project.project_name = clean_name

        if description is not None:
            project.description = description

        now = datetime.now(timezone.utc)
        if target_status is not None:
            if target_status == ProjectStatus.ARCHIVED and current_status != ProjectStatus.ARCHIVED.value:
                self._check_active_workloads(project.project_id, action_label="lưu trữ (ARCHIVE)")
                project.archived_at = now
            elif target_status == ProjectStatus.ACTIVE:
                project.archived_at = None
            project.status = target_status

        project.updated_at = now
        return self.project_repo.save(project)

    def reset_project_schema(self, project_id: Union[UUID, str]) -> Project:
        """Explicitly unlocks/resets `project.raw_schema = None` only when zero dependent resources (including ARCHIVED) exist (BR-PM-03 / ISS-065)."""
        project = self.get_project(project_id)
        current_status = (
            project.status.value if hasattr(project.status, "value") else str(project.status)
        )
        if current_status == ProjectStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Dự án '{project.project_name}' đang ở trạng thái ARCHIVED, không thể đặt lại RAW schema."
            )

        datasets_total = (
            len(self.dataset_repo.list_by_project(project.project_id, include_archived=True))
            if self.dataset_repo is not None
            else 0
        )
        rules_total = (
            len(self.rule_repo.list_by_project(project.project_id, include_archived=True))
            if self.rule_repo is not None
            else 0
        )
        jobs_total = (
            len(self.detection_job_repo.list_by_project(project.project_id))
            if self.detection_job_repo is not None
            else 0
        )

        if datasets_total > 0 or rules_total > 0 or jobs_total > 0:
            raise ResourceConflictError(
                f"Không thể đặt lại (reset) RAW schema khi dự án vẫn còn tài nguyên phụ thuộc "
                f"(kể cả bản ghi đã lưu trữ: datasets={datasets_total}, rules={rules_total}, "
                f"detection_jobs={jobs_total})."
            )

        project.raw_schema = None
        project.base_dataset_id = None
        project.updated_at = datetime.now(timezone.utc)
        return self.project_repo.save(project)

    def archive_project(self, project_id: Union[UUID, str]) -> Project:
        """Archives a Project without mutating child entities or deleting storage artifacts (BR-PM-08 / ISS-065)."""
        project = self.get_project(project_id)
        current_status = (
            project.status.value if hasattr(project.status, "value") else str(project.status)
        )
        if current_status == ProjectStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Dự án '{project.project_name}' đã ở trạng thái ARCHIVED."
            )

        self._check_active_workloads(project.project_id, action_label="lưu trữ (ARCHIVE)")

        now = datetime.now(timezone.utc)
        project.status = ProjectStatus.ARCHIVED
        project.archived_at = now
        project.updated_at = now
        return self.project_repo.save(project)

    def unarchive_project(self, project_id: Union[UUID, str]) -> Project:
        """Restores an ARCHIVED Project back to ACTIVE."""
        project = self.get_project(project_id)
        current_status = (
            project.status.value if hasattr(project.status, "value") else str(project.status)
        )
        if current_status != ProjectStatus.ARCHIVED.value:
            raise ResourceConflictError(
                f"Dự án '{project.project_name}' không ở trạng thái ARCHIVED."
            )

        now = datetime.now(timezone.utc)
        project.status = ProjectStatus.ACTIVE
        project.archived_at = None
        project.updated_at = now
        return self.project_repo.save(project)


__all__ = ["ProjectManagementService"]
