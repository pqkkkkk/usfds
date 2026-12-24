import { useNavigate, useSearchParams } from 'react-router-dom';
import { Users, Shield, Database, Plug, HardDrive } from 'lucide-react';
import { StandaloneTopbar } from '@/components/layout/StandaloneTopbar';
import { Spinner } from '@/components/common/Spinner';
import { Button } from '@/components/common/Button';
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
			<div className="flex-1 min-h-0 flex flex-col overflow-hidden bg-dark-950 text-slate-300">
				<StandaloneTopbar
					subtitle="Quản trị hệ thống"
					onBack={() => navigate('/projects')}
					backLabel="Quay lại dự án"
				/>
				<div className="flex-1 flex items-center justify-center p-6">
					<Spinner label="Đang kiểm tra quyền truy cập..." />
				</div>
			</div>
		);
	}

	if (!canAccessPage) {
		return (
			<div className="flex-1 min-h-0 flex flex-col overflow-hidden bg-dark-950 text-slate-100">
				<StandaloneTopbar
					subtitle="Quản trị hệ thống"
					onBack={() => navigate('/projects')}
					backLabel="Quay lại dự án"
				/>
				<div className="flex-1 flex flex-col items-center justify-center gap-4 p-6">
					<p className="text-sm text-red-400">Bạn không có quyền truy cập trang quản trị hệ thống.</p>
					<Button variant="secondary" onClick={() => navigate('/projects')}>
						Quay lại dự án
					</Button>
				</div>
			</div>
		);
	}

	return (
		<div className="flex-1 min-h-0 flex flex-col overflow-hidden bg-dark-950 text-slate-100">
			<StandaloneTopbar
				subtitle="Quản trị hệ thống"
				onBack={() => navigate('/projects')}
				backLabel="Quay lại dự án"
				onBrandClick={() => navigate('/projects')}
			/>

			<div className="border-b border-dark-700/80 bg-dark-900/50 px-6 pt-4 shrink-0">
				<div className="max-w-6xl mx-auto space-y-3">
					<div>
						<h1 className="text-lg md:text-xl font-bold text-slate-100 tracking-tight">Quản trị hệ thống</h1>
						<p className="text-xs text-slate-400 mt-0.5">
							Quản lý tài khoản, phân quyền RBAC, siêu dữ liệu, nguồn nạp và động cơ lưu trữ
						</p>
					</div>

					<nav aria-label="Khu vực quản trị hệ thống" className="flex items-center gap-1 overflow-x-auto -mb-px">
						{canViewUsersTab && (
							<button
								type="button"
								aria-current={activeTab === 'users' ? 'page' : undefined}
								onClick={() => selectTab('users')}
								className={`px-3.5 py-2 text-xs font-medium inline-flex items-center gap-1.5 border-b-2 transition whitespace-nowrap focus-ring ${
									activeTab === 'users'
										? 'border-brand-500 text-brand-400 font-semibold'
										: 'border-transparent text-slate-400 hover:text-slate-200'
								}`}
							>
								<Users className="w-3.5 h-3.5" aria-hidden="true" />
								<span>Người dùng ({users.length})</span>
							</button>
						)}
						{canViewRolesTab && (
							<button
								type="button"
								aria-current={activeTab === 'roles' ? 'page' : undefined}
								onClick={() => selectTab('roles')}
								className={`px-3.5 py-2 text-xs font-medium inline-flex items-center gap-1.5 border-b-2 transition whitespace-nowrap focus-ring ${
									activeTab === 'roles'
										? 'border-brand-500 text-brand-400 font-semibold'
										: 'border-transparent text-slate-400 hover:text-slate-200'
								}`}
							>
								<Shield className="w-3.5 h-3.5" aria-hidden="true" />
								<span>Vai trò &amp; Quyền ({roles.length})</span>
							</button>
						)}
						{canManageMetadataTab && (
							<button
								type="button"
								aria-current={activeTab === 'metadata' ? 'page' : undefined}
								onClick={() => selectTab('metadata')}
								className={`px-3.5 py-2 text-xs font-medium inline-flex items-center gap-1.5 border-b-2 transition whitespace-nowrap focus-ring ${
									activeTab === 'metadata'
										? 'border-brand-500 text-brand-400 font-semibold'
										: 'border-transparent text-slate-400 hover:text-slate-200'
								}`}
							>
								<Database className="w-3.5 h-3.5" aria-hidden="true" />
								<span>Siêu dữ liệu hệ thống</span>
							</button>
						)}
						{canManageMetadataTab && (
							<button
								type="button"
								aria-current={activeTab === 'ingestion' ? 'page' : undefined}
								onClick={() => selectTab('ingestion')}
								className={`px-3.5 py-2 text-xs font-medium inline-flex items-center gap-1.5 border-b-2 transition whitespace-nowrap focus-ring ${
									activeTab === 'ingestion'
										? 'border-brand-500 text-brand-400 font-semibold'
										: 'border-transparent text-slate-400 hover:text-slate-200'
								}`}
							>
								<Plug className="w-3.5 h-3.5" aria-hidden="true" />
								<span>Nguồn dữ liệu &amp; Nạp tự động</span>
							</button>
						)}
						{canManageMetadataTab && (
							<button
								type="button"
								aria-current={activeTab === 'storage-engines' ? 'page' : undefined}
								onClick={() => selectTab('storage-engines')}
								className={`px-3.5 py-2 text-xs font-medium inline-flex items-center gap-1.5 border-b-2 transition whitespace-nowrap focus-ring ${
									activeTab === 'storage-engines'
										? 'border-brand-500 text-brand-400 font-semibold'
										: 'border-transparent text-slate-400 hover:text-slate-200'
								}`}
							>
								<HardDrive className="w-3.5 h-3.5" aria-hidden="true" />
								<span>Động cơ lưu trữ &amp; Bảo trì</span>
							</button>
						)}
					</nav>
				</div>
			</div>

			<div className="flex-1 min-h-0 overflow-y-auto p-6">
				<div className="max-w-6xl mx-auto space-y-6">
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
						<Spinner label="Đang tải dữ liệu quản trị..." />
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
		</div>
	);
}
