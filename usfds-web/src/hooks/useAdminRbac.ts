import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { userAdminApi } from '@/api/userAdminApi';
import { useAuth } from '@/hooks/useAuth';
import type { RoleGrantDto } from '@/types/auth';

export const ADMIN_USERS_QUERY_KEY = ['admin-users'] as const;
export const RBAC_ROLES_QUERY_KEY = ['rbac-roles'] as const;
export const RBAC_PERMISSIONS_QUERY_KEY = ['rbac-permissions'] as const;

export interface UseAdminRbacOptions {
	enabledUsers: boolean;
	enabledRoles: boolean;
}

export function useAdminRbac({ enabledUsers, enabledRoles }: UseAdminRbacOptions) {
	const queryClient = useQueryClient();
	const { user: currentUser, refreshMe } = useAuth();

	const usersQuery = useQuery({
		queryKey: ADMIN_USERS_QUERY_KEY,
		enabled: enabledUsers,
		queryFn: async () => {
			const res = await userAdminApi.listUsers();
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể tải danh sách người dùng');
			}
			return res.data;
		},
	});

	const rolesQuery = useQuery({
		queryKey: RBAC_ROLES_QUERY_KEY,
		enabled: enabledRoles,
		queryFn: async () => {
			const res = await userAdminApi.listRoles();
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể tải danh sách vai trò');
			}
			return res.data;
		},
	});

	const permissionsQuery = useQuery({
		queryKey: RBAC_PERMISSIONS_QUERY_KEY,
		enabled: enabledRoles,
		queryFn: async () => {
			const res = await userAdminApi.listPermissions();
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể tải danh mục quyền');
			}
			return res.data;
		},
	});

	const invalidateUsersAndRoles = async () => {
		await Promise.all([
			queryClient.invalidateQueries({ queryKey: ADMIN_USERS_QUERY_KEY }),
			queryClient.invalidateQueries({ queryKey: RBAC_ROLES_QUERY_KEY }),
		]);
	};

	const createUserMutation = useMutation({
		mutationFn: async (payload: {
			username: string;
			password: string;
			email?: string | null;
			full_name?: string | null;
			system_roles?: string[];
		}) => {
			const res = await userAdminApi.createUser(payload);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể tạo người dùng');
			}
			return res.data;
		},
		onSuccess: invalidateUsersAndRoles,
	});

	const setUserStatusMutation = useMutation({
		mutationFn: async ({ userId, status }: { userId: string; status: 'ACTIVE' | 'DISABLED' }) => {
			const res = await userAdminApi.setUserStatus(userId, status);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể đổi trạng thái người dùng');
			}
			return res.data;
		},
		onSuccess: invalidateUsersAndRoles,
	});

	const resetPasswordMutation = useMutation({
		mutationFn: async ({ userId, newPassword }: { userId: string; newPassword: string }) => {
			const res = await userAdminApi.resetPassword(userId, newPassword);
			if (!res.success) {
				throw new Error(res.error || 'Không thể đặt lại mật khẩu');
			}
			return res.data;
		},
	});

	const setSystemRolesMutation = useMutation({
		mutationFn: async ({ userId, roleIds }: { userId: string; roleIds: string[] }) => {
			const res = await userAdminApi.setSystemRoles(userId, roleIds);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể cập nhật vai trò hệ thống');
			}
			return res.data;
		},
		onSuccess: async (_data, variables) => {
			await invalidateUsersAndRoles();
			if (currentUser && currentUser.user_id === variables.userId) {
				await refreshMe();
			}
		},
	});

	const createRoleMutation = useMutation({
		mutationFn: async (payload: {
			name: string;
			display_name: string;
			scope: 'SYSTEM' | 'PROJECT';
			description?: string | null;
			grants?: RoleGrantDto[];
		}) => {
			const res = await userAdminApi.createRole(payload);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể tạo vai trò');
			}
			return res.data;
		},
		onSuccess: async () => {
			await queryClient.invalidateQueries({ queryKey: RBAC_ROLES_QUERY_KEY });
		},
	});

	const updateRoleMutation = useMutation({
		mutationFn: async ({
			roleId,
			displayName,
			description,
			grants,
		}: {
			roleId: string;
			displayName: string;
			description?: string | null;
			grants: RoleGrantDto[];
		}) => {
			const metaRes = await userAdminApi.updateRole(roleId, {
				display_name: displayName,
				description: description ?? null,
			});
			if (!metaRes.success || !metaRes.data) {
				throw new Error(metaRes.error || 'Không thể cập nhật thông tin vai trò');
			}
			const permRes = await userAdminApi.setRolePermissions(roleId, grants);
			if (!permRes.success || !permRes.data) {
				throw new Error(permRes.error || 'Không thể cập nhật danh sách quyền của vai trò');
			}
			return permRes.data;
		},
		onSettled: async () => {
			await queryClient.invalidateQueries({ queryKey: RBAC_ROLES_QUERY_KEY });
		},
		onSuccess: async (updatedRole) => {
			const heldByMe =
				currentUser?.system_role_keys.includes(updatedRole.name) ||
				currentUser?.projects.some((p) => p.role_keys.includes(updatedRole.name));
			if (heldByMe) {
				await refreshMe();
			}
		},
	});

	const deleteRoleMutation = useMutation({
		mutationFn: async (roleId: string) => {
			const res = await userAdminApi.deleteRole(roleId);
			if (!res.success) {
				throw new Error(res.error || 'Không thể xóa vai trò');
			}
			return res.data;
		},
		onSuccess: async () => {
			await queryClient.invalidateQueries({ queryKey: RBAC_ROLES_QUERY_KEY });
		},
	});

	const loadError =
		(usersQuery.error instanceof Error && usersQuery.error.message) ||
		(rolesQuery.error instanceof Error && rolesQuery.error.message) ||
		(permissionsQuery.error instanceof Error && permissionsQuery.error.message) ||
		null;

	return {
		users: usersQuery.data ?? [],
		roles: rolesQuery.data ?? [],
		permissions: permissionsQuery.data ?? [],
		isLoading: usersQuery.isLoading || rolesQuery.isLoading || permissionsQuery.isLoading,
		loadError,
		createUser: createUserMutation.mutateAsync,
		setUserStatus: setUserStatusMutation.mutateAsync,
		resetPassword: resetPasswordMutation.mutateAsync,
		setSystemRoles: setSystemRolesMutation.mutateAsync,
		createRole: createRoleMutation.mutateAsync,
		updateRole: updateRoleMutation.mutateAsync,
		deleteRole: deleteRoleMutation.mutateAsync,
		isMutatingUser:
			createUserMutation.isPending ||
			setUserStatusMutation.isPending ||
			resetPasswordMutation.isPending ||
			setSystemRolesMutation.isPending,
		isMutatingRole:
			createRoleMutation.isPending || updateRoleMutation.isPending || deleteRoleMutation.isPending,
	};
}
