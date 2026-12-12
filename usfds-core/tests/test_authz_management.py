"""M4 acceptance tests for Authz Management (anti-escalation & last project_admin guard)."""
from uuid import uuid4

import pytest

from usfds_core.domain.entities.auth import ActorContext, PermissionDeniedError, ProjectPermissions
from usfds_core.domain.entities.enums import GrantScope, RoleScope
from usfds_core.services.auth.access_logic import (
	assert_grant_scopes,
	assert_scope_change_allowed,
	delegation_refusal,
	super_admin_refusal,
)


def test_delegation_and_system_only_refusal():
	"""ISS-006: project_admin cannot assign system_admin or roles with permissions exceeding their own."""
	proj_a = uuid4()
	proj_b = uuid4()
	admin_id = uuid4()

	actor = ActorContext(
		user_id=admin_id,
		username="proj_admin",
		projects=[
			ProjectPermissions(
				project_id=proj_a,
				role_keys=["project_admin"],
				permissions={
					"project:read": [GrantScope.PROJECT],
					"project_member:manage": [GrantScope.PROJECT],
					"case:read": [GrantScope.PROJECT],
				},
			)
		],
		system_role_keys=["system_member"],
		system_permissions={"project:create": [GrantScope.SYSTEM]},
		is_system_admin=False,
	)

	# 1. Cannot assign system_admin
	refusal = delegation_refusal(
		actor=actor,
		caller_project_ids=[proj_a],
		project_id=proj_a,
		role_name="system_admin",
		role_scope=RoleScope.SYSTEM,
		grants=[],
	)
	assert refusal is not None

	# 2. Cannot assign a role in Project B (not a member/admin there)
	refusal_b = delegation_refusal(
		actor=actor,
		caller_project_ids=[proj_a],
		project_id=proj_b,
		role_name="fraud_analyst",
		role_scope=RoleScope.PROJECT,
		grants=[("case:read", GrantScope.PROJECT)],
	)
	assert refusal_b is not None

	# 3. Cannot assign a role granting a permission the caller doesn't hold (model:create)
	refusal_escalate = delegation_refusal(
		actor=actor,
		caller_project_ids=[proj_a],
		project_id=proj_a,
		role_name="data_scientist",
		role_scope=RoleScope.PROJECT,
		grants=[("model:create", GrantScope.PROJECT)],
	)
	assert refusal_escalate is not None

	# 4. Can assign a role whose grants are covered by caller's permissions
	ok = delegation_refusal(
		actor=actor,
		caller_project_ids=[proj_a],
		project_id=proj_a,
		role_name="case_viewer",
		role_scope=RoleScope.PROJECT,
		grants=[("case:read", GrantScope.PROJECT)],
	)
	assert ok is None

	# 5. PROJECT role cannot grant SYSTEM-only permission or SYSTEM scope
	with pytest.raises(PermissionDeniedError):
		assert_grant_scopes(RoleScope.PROJECT, [("user:create", GrantScope.PROJECT)])
	with pytest.raises(PermissionDeniedError):
		assert_grant_scopes(RoleScope.PROJECT, [("case:read", GrantScope.SYSTEM)])

	# 6. Non-system_admin cannot manage protected system_admin role
	assert super_admin_refusal(False, "system_admin", []) is not None
	assert super_admin_refusal(True, "system_admin", []) is None

	# 7. Cannot change role scope while assigned
	with pytest.raises(ValueError):
		assert_scope_change_allowed(RoleScope.PROJECT, RoleScope.SYSTEM, {"system": 0, "project": 1})


def test_cannot_remove_last_project_admin():
	"""ISS-006: Removing or downgrading the last project_admin in a project is rejected."""
	from unittest.mock import MagicMock
	from usfds_core.domain.entities.auth import Role
	from usfds_core.services.auth.authz_service import AuthzService

	proj_a = uuid4()
	user_id = uuid4()
	admin_role_id = uuid4()
	viewer_role_id = uuid4()

	user_repo = MagicMock()
	role_repo = MagicMock()
	perm_repo = MagicMock()
	member_repo = MagicMock()

	admin_role = Role(role_id=admin_role_id, name="project_admin", display_name="Project Admin", scope=RoleScope.PROJECT, is_system=True)
	viewer_role = Role(role_id=viewer_role_id, name="fraud_analyst", display_name="Fraud Analyst", scope=RoleScope.PROJECT, is_system=True)

	role_repo.get_by_id.side_effect = lambda rid: admin_role if rid == admin_role_id else viewer_role
	member_repo.list_user_roles_in_project.return_value = [admin_role]
	member_repo.count_role_members_in_project.return_value = 1

	sys_admin_actor = ActorContext(user_id=uuid4(), username="admin", is_system_admin=True)
	svc = AuthzService(user_repo, role_repo, perm_repo, member_repo)

	with pytest.raises(ValueError, match="last project_admin"):
		svc.remove_project_member(sys_admin_actor, proj_a, user_id, admin_role_id)

	with pytest.raises(ValueError, match="last project_admin"):
		svc.update_project_member_role(sys_admin_actor, proj_a, user_id, admin_role_id, viewer_role_id)


def test_system_metadata_manage_is_system_only():
	"""ISS-073: system_metadata:manage cannot be granted to a PROJECT role."""
	with pytest.raises(PermissionDeniedError):
		assert_grant_scopes(RoleScope.PROJECT, [("system_metadata:manage", GrantScope.PROJECT)])
	# Allowed on SYSTEM role with SYSTEM grant scope
	assert_grant_scopes(RoleScope.SYSTEM, [("system_metadata:manage", GrantScope.SYSTEM)])


def test_builtin_role_is_readonly_and_in_use_custom_role_delete_conflicts():
	"""ISS-073: Built-in roles are read-only; custom role metadata updates cleanly; in-use custom role delete raises 409."""
	from unittest.mock import MagicMock
	from usfds_core.domain.entities.auth import Permission, Role
	from usfds_core.domain.exceptions import ResourceConflictError
	from usfds_core.services.auth.authz_service import AuthzService

	builtin_id = uuid4()
	custom_id = uuid4()
	perm_id = uuid4()

	builtin_role = Role(
		role_id=builtin_id,
		name="fraud_analyst",
		display_name="Fraud Analyst",
		scope=RoleScope.PROJECT,
		is_system=True,
	)
	custom_role = Role(
		role_id=custom_id,
		name="case_reviewer",
		display_name="Case Reviewer",
		scope=RoleScope.PROJECT,
		is_system=False,
		description="Old desc",
	)
	case_read_perm = Permission(
		permission_id=perm_id,
		code="case:read",
		resource="case",
		action="read",
		scope=GrantScope.PROJECT,
	)

	user_repo = MagicMock()
	role_repo = MagicMock()
	perm_repo = MagicMock()
	member_repo = MagicMock()

	role_repo.get_by_id.side_effect = lambda rid: builtin_role if rid == builtin_id else custom_role
	role_repo.get_role_permissions.return_value = []
	role_repo.save.side_effect = lambda r: r
	perm_repo.list_all.return_value = [case_read_perm]

	sys_admin = ActorContext(user_id=uuid4(), username="admin", is_system_admin=True)
	svc = AuthzService(user_repo, role_repo, perm_repo, member_repo)

	# Built-in role is read-only for metadata, permissions, and delete
	with pytest.raises(PermissionDeniedError):
		svc.update_role(sys_admin, builtin_id, "Renamed", "Desc")
	with pytest.raises(PermissionDeniedError):
		svc.set_role_permissions(sys_admin, builtin_id, [("case:read", GrantScope.PROJECT)])
	with pytest.raises(PermissionDeniedError):
		svc.delete_role(sys_admin, builtin_id)

	# Custom role metadata updates while preserving name & scope
	updated = svc.update_role(sys_admin, custom_id, "Case Reviewer v2", "New desc")
	assert updated.display_name == "Case Reviewer v2"
	assert updated.description == "New desc"
	assert updated.name == "case_reviewer"
	assert updated.scope == RoleScope.PROJECT

	# Deleting in-use custom role raises ResourceConflictError
	role_repo.count_role_assignments.return_value = {"system": 0, "project": 1}
	with pytest.raises(ResourceConflictError):
		svc.delete_role(sys_admin, custom_id)

	# Deleting unused custom role succeeds
	role_repo.count_role_assignments.return_value = {"system": 0, "project": 0}
	role_repo.delete.return_value = True
	assert svc.delete_role(sys_admin, custom_id) is True
	role_repo.delete.assert_called_once_with(custom_id)


def test_last_active_system_admin_cannot_be_demoted_or_disabled():
	"""ISS-073: Empty SYSTEM role list fails (400), and demoting/disabling the last active system_admin raises ResourceConflictError."""
	from unittest.mock import MagicMock
	from usfds_core.domain.entities.auth import Role
	from usfds_core.domain.entities.enums import UserStatus
	from usfds_core.domain.entities.system import User
	from usfds_core.domain.exceptions import ResourceConflictError
	from usfds_core.services.auth.auth_service import AuthService
	from usfds_core.services.auth.authz_service import AuthzService

	admin_id = uuid4()
	sys_admin_role = Role(
		role_id=uuid4(),
		name="system_admin",
		display_name="System Admin",
		scope=RoleScope.SYSTEM,
		is_system=True,
	)
	sys_member_role = Role(
		role_id=uuid4(),
		name="system_member",
		display_name="System Member",
		scope=RoleScope.SYSTEM,
		is_system=True,
	)
	admin_user = User(user_id=admin_id, username="admin", status=UserStatus.ACTIVE)

	user_repo = MagicMock()
	role_repo = MagicMock()
	perm_repo = MagicMock()
	member_repo = MagicMock()
	session_repo = MagicMock()
	hasher = MagicMock()
	token_provider = MagicMock()

	user_repo.get_by_id.return_value = admin_user
	role_repo.get_by_id.side_effect = lambda rid: sys_admin_role if rid == sys_admin_role.role_id else sys_member_role
	role_repo.get_by_scope_and_name.side_effect = lambda scope, name: (
		sys_admin_role if name == "system_admin" else sys_member_role
	)
	role_repo.get_system_user_role_ids.return_value = [sys_admin_role.role_id]
	role_repo.get_role_permissions.return_value = []
	role_repo.count_active_system_role_users.return_value = 0

	sys_admin = ActorContext(user_id=admin_id, username="admin", is_system_admin=True)
	authz = AuthzService(user_repo, role_repo, perm_repo, member_repo)
	auth_svc = AuthService(user_repo, session_repo, role_repo, hasher, token_provider)

	with pytest.raises(ValueError, match="At least one SYSTEM role"):
		authz.set_system_user_roles(sys_admin, admin_id, [])

	with pytest.raises(ResourceConflictError, match="last active system administrator"):
		authz.set_system_user_roles(sys_admin, admin_id, ["system_member"])

	with pytest.raises(ResourceConflictError, match="last active system administrator"):
		auth_svc.set_user_status(admin_id, UserStatus.DISABLED)
