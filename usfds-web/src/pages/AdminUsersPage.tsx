import { useNavigate, useSearchParams } from 'react-router-dom';
import { Users, Shield, Database, ArrowLeft, Plug, HardDrive } from 'lucide-react';
import { SystemMetadataAdminTab } from '@/components/modules/data_management/SystemMetadataAdminTab';
import { IngestionConfigAdminTab } from '@/components/modules/data_management/IngestionConfigAdminTab';
import { RolesPermissionsTab } from '@/components/modules/admin/RolesPermissionsTab';
import { StorageEnginesAdminTab } from '@/components/modules/admin/StorageEnginesAdminTab';
import { UsersAdminTab } from '@/components/modules/admin/UsersAdminTab';
import { useActorContext } from '@/hooks/useActorContext';
import { useAdminRbac } from '@/hooks/useAdminRbac';
import { useAuth } from '@/hooks/useAuth';

type AdminTab = 'users' | 'roles' | 'metadata' | 'ingestion' | 'storage-engines';

function parseAdminTab(raw: string | null): AdminTab {
	if (raw === 'roles' || raw === 'metadata' || raw === 'ingestion' || raw === 'storage-engines') {
		return raw;
	}
	return 'users';
}

export function AdminUsersPage() {
	const navigate = useNavigate();
	const [searchParams, setSearchParams] = useSearchParams();
	const { hasPermission } = useAuth();
	const { actor, loading: authLoading, features } = useActorContext();
	const tab = parseAdminTab(searchParams.get('tab'));

	const selectTab = (next: AdminTab) => {
		const updated = new URLSearchParams(searchParams);
		updated.set('tab', next);
		setSearchParams(updated, { replace: true });
	};

	const canViewUsersTab = Boolean(actor?.is_system_admin || hasPermission('user:read'));
	const canViewRolesTab = features.viewRoles.allowed;
	const canManageRoles = features.manageRoles.allowed;
	const canManageMetadataTab = features.manageSystemMetadata.allowed;
	const canAccessPage = canViewUsersTab || canViewRolesTab || canManageMetadataTab;
	const canCreateUser = features.createUser.allowed;
	const canUpdateUser = features.updateUser.allowed;
	const canResetPassword = features.resetUserPassword.allowed;

	const firstAllowedTab: AdminTab = canViewUsersTab
		? 'users'
		: canViewRolesTab
			? 'roles'
			: 'metadata';
	const activeTab: AdminTab =
		(tab === 'users' && canViewUsersTab) ||
		(tab === 'roles' && canViewRolesTab) ||
		((tab === 'metadata' || tab === 'ingestion' || tab === 'storage-engines') && canManageMetadataTab)
			? tab
			: firstAllowedTab;

	const {
		users,
		roles,
		permissions,
		isLoading,
		loadError,
		createUser,
		setUserStatus,
		resetPassword,
		setSystemRoles,
		createRole,
		updateRole,
		deleteRole,
		isMutatingUser,
		isMutatingRole,
	} = useAdminRbac({
		enabledUsers: !authLoading && canViewUsersTab && activeTab !== 'storage-engines',
		enabledRoles: !authLoading && canViewRolesTab && activeTab !== 'storage-engines',
	});

	if (authLoading) {
		return (
			<div className="flex-1 min-h-0 overflow-y-auto bg-dark-950 text-slate-300 flex items-center justify-center p-6 text-xs">
				Đang kiểm tra quyền truy cập...
			</div>
		);
	}

	if (!canAccessPage) {
		return (
			<div className="flex-1 min-h-0 overflow-y-auto bg-dark-950 text-slate-100 flex flex-col items-center justify-center gap-4 p-6">
				<p className="text-sm text-red-400">Bạn không có quyền truy cập trang quản trị hệ thống.</p>
				<button
					type="button"
					onClick={() => navigate('/projects')}
					className="px-4 py-2 rounded-lg bg-dark-800 border border-dark-700 text-xs text-slate-200"
				>
					Quay lại dự án
				</button>
			</div>
		);
	}

	return (
		<div className="flex-1 min-h-0 overflow-y-auto bg-dark-950 text-slate-100 p-6">
			<div className="max-w-6xl mx-auto space-y-6">
				<div className="flex flex-wrap items-center justify-between gap-3">
					<div className="flex items-center gap-3">
						<button
							type="button"
							aria-label="Quay lại dự án"
							onClick={() => navigate('/projects')}
							className="p-2 rounded-lg bg-dark-900 border border-dark-700 text-slate-300 hover:text-slate-100"
						>
							<ArrowLeft className="w-4 h-4" />
						</button>
						<div>
							<h1 className="text-lg font-bold text-slate-100">Quản trị hệ thống</h1>
							<p className="text-xs text-slate-400">Quản lý tài khoản, phân quyền RBAC và siêu dữ liệu hệ thống</p>
						</div>
					</div>
					<div className="flex flex-wrap gap-2">
						{canViewUsersTab && (
							<button
								type="button"
								onClick={() => selectTab('users')}
								className={`px-3 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 ${
									activeTab === 'users'
										? 'bg-brand-600 text-white'
										: 'bg-dark-900 border border-dark-700 text-slate-300'
								}`}
							>
								<Users className="w-3.5 h-3.5" />
								Người dùng ({users.length})
							</button>
						)}
						{canViewRolesTab && (
							<button
								type="button"
								onClick={() => selectTab('roles')}
								className={`px-3 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 ${
									activeTab === 'roles'
										? 'bg-brand-600 text-white'
										: 'bg-dark-900 border border-dark-700 text-slate-300'
								}`}
							>
								<Shield className="w-3.5 h-3.5" />
								Vai trò & Quyền ({roles.length})
							</button>
						)}
						{canManageMetadataTab && (
							<button
								type="button"
								onClick={() => selectTab('metadata')}
								className={`px-3 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 ${
									activeTab === 'metadata'
										? 'bg-brand-600 text-white'
										: 'bg-dark-900 border border-dark-700 text-slate-300'
								}`}
							>
								<Database className="w-3.5 h-3.5" />
								Siêu dữ liệu hệ thống
							</button>
						)}
						{canManageMetadataTab && (
							<button
								type="button"
								onClick={() => selectTab('ingestion')}
								className={`px-3 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 ${
									activeTab === 'ingestion'
										? 'bg-brand-600 text-white'
										: 'bg-dark-900 border border-dark-700 text-slate-300'
								}`}
							>
								<Plug className="w-3.5 h-3.5" />
								Nguồn dữ liệu & Nạp tự động
							</button>
						)}
						{canManageMetadataTab && (
							<button
								type="button"
								onClick={() => selectTab('storage-engines')}
								className={`px-3 py-1.5 rounded-lg text-xs font-medium flex items-center gap-1.5 ${
									activeTab === 'storage-engines'
										? 'bg-brand-600 text-white'
										: 'bg-dark-900 border border-dark-700 text-slate-300'
								}`}
							>
								<HardDrive className="w-3.5 h-3.5" />
								Động cơ lưu trữ & Bảo trì
							</button>
						)}
					</div>
				</div>

				{loadError && activeTab !== 'storage-engines' && (
					<div role="alert" className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
						{loadError}
					</div>
				)}

				{activeTab === 'metadata' && canManageMetadataTab ? (
					<SystemMetadataAdminTab />
				) : activeTab === 'ingestion' && canManageMetadataTab ? (
					<IngestionConfigAdminTab />
				) : activeTab === 'storage-engines' && canManageMetadataTab ? (
					<StorageEnginesAdminTab />
				) : isLoading ? (
					<div className="text-xs text-slate-400">Đang tải dữ liệu...</div>
				) : activeTab === 'users' && canViewUsersTab ? (
					<UsersAdminTab
						users={users}
						roles={roles}
						canCreateUser={canCreateUser}
						canUpdateUser={canUpdateUser}
						canResetPassword={canResetPassword}
						isMutating={isMutatingUser}
						onCreateUser={createUser}
						onToggleStatus={setUserStatus}
						onResetPassword={resetPassword}
						onSetSystemRoles={setSystemRoles}
					/>
				) : activeTab === 'roles' && canViewRolesTab ? (
					<RolesPermissionsTab
						roles={roles}
						permissions={permissions}
						canManageRoles={canManageRoles}
						isMutating={isMutatingRole}
						onCreateRole={createRole}
						onUpdateRole={updateRole}
						onDeleteRole={deleteRole}
					/>
				) : null}
			</div>
		</div>
	);
}
