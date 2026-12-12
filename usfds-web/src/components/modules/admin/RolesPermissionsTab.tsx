import { useEffect, useMemo, useState } from 'react';
import type { FormEvent } from 'react';
import { Copy, Lock, Plus, Save, Search, Shield, Trash2, Users } from 'lucide-react';
import { Badge } from '@/components/common/Badge';
import { Button } from '@/components/common/Button';
import {
	PermissionMatrixEditor,
	type GrantScopeSelection,
} from '@/components/modules/admin/PermissionMatrixEditor';
import {
	isPermissionAllowedForScope,
	ROLE_KEY_PATTERN,
	slugifyRoleKey,
} from '@/lib/rbacCatalog';
import type { PermissionDto, RoleDto, RoleGrantDto } from '@/types/auth';

export interface RolesPermissionsTabProps {
	roles: RoleDto[];
	permissions: PermissionDto[];
	canManageRoles: boolean;
	isMutating: boolean;
	onCreateRole: (payload: {
		name: string;
		display_name: string;
		scope: 'SYSTEM' | 'PROJECT';
		description?: string | null;
		grants?: RoleGrantDto[];
	}) => Promise<RoleDto>;
	onUpdateRole: (payload: {
		roleId: string;
		displayName: string;
		description?: string | null;
		grants: RoleGrantDto[];
	}) => Promise<RoleDto>;
	onDeleteRole: (roleId: string) => Promise<unknown>;
}

type ScopeFilter = 'ALL' | 'SYSTEM' | 'PROJECT';

function buildGrantsMap(role: RoleDto | null): Record<string, GrantScopeSelection> {
	if (!role) {
		return {};
	}
	const map: Record<string, GrantScopeSelection> = {};
	for (const g of role.grants) {
		if (g.permission_code) {
			if (g.grant_scope === 'OWN' || g.grant_scope === 'PROJECT' || g.grant_scope === 'SYSTEM') {
				map[g.permission_code] = g.grant_scope;
			}
		}
	}
	return map;
}

function toRoleGrantsPayload(
	grantsMap: Record<string, GrantScopeSelection>,
	scope: 'SYSTEM' | 'PROJECT'
): RoleGrantDto[] {
	return Object.entries(grantsMap)
		.filter(([code, gs]) => {
			if (!isPermissionAllowedForScope(code, scope)) {
				return false;
			}
			return scope === 'SYSTEM' ? gs === 'SYSTEM' : gs === 'OWN' || gs === 'PROJECT';
		})
		.sort(([a], [b]) => a.localeCompare(b))
		.map(([permission_code, grant_scope]) => ({
			permission_code,
			grant_scope,
		}));
}

export function RolesPermissionsTab({
	roles,
	permissions,
	canManageRoles,
	isMutating,
	onCreateRole,
	onUpdateRole,
	onDeleteRole,
}: RolesPermissionsTabProps) {
	const [scopeFilter, setScopeFilter] = useState<ScopeFilter>('ALL');
	const [roleSearch, setRoleSearch] = useState('');
	const [selectedRoleId, setSelectedRoleId] = useState<string | null>(null);
	const [mode, setMode] = useState<'inspect' | 'create'>('inspect');

	// Form state (used for Create/Clone and Custom Edit)
	const [displayName, setDisplayName] = useState('');
	const [keyName, setKeyName] = useState('');
	const [keyTouched, setKeyTouched] = useState(false);
	const [roleScope, setRoleScope] = useState<'SYSTEM' | 'PROJECT'>('PROJECT');
	const [description, setDescription] = useState('');
	const [grantsMap, setGrantsMap] = useState<Record<string, GrantScopeSelection>>({});

	const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
	const [feedbackError, setFeedbackError] = useState<string | null>(null);
	const [feedbackSuccess, setFeedbackSuccess] = useState<string | null>(null);

	const filteredRoles = useMemo(() => {
		const q = roleSearch.trim().toLowerCase();
		return roles.filter((r) => {
			if (scopeFilter !== 'ALL' && r.scope !== scopeFilter) {
				return false;
			}
			if (!q) {
				return true;
			}
			return (
				r.display_name.toLowerCase().includes(q) ||
				r.name.toLowerCase().includes(q) ||
				(r.description || '').toLowerCase().includes(q)
			);
		});
	}, [roles, scopeFilter, roleSearch]);

	const selectedRole = useMemo(() => {
		if (!selectedRoleId) {
			return filteredRoles[0] ?? roles[0] ?? null;
		}
		return roles.find((r) => r.role_id === selectedRoleId) ?? filteredRoles[0] ?? roles[0] ?? null;
	}, [roles, filteredRoles, selectedRoleId]);

	// Sync inspector form whenever switching selected role in inspect mode
	useEffect(() => {
		if (mode !== 'inspect' || !selectedRole) {
			return;
		}
		setDisplayName(selectedRole.display_name);
		setKeyName(selectedRole.name);
		setKeyTouched(true);
		setRoleScope(selectedRole.scope === 'SYSTEM' ? 'SYSTEM' : 'PROJECT');
		setDescription(selectedRole.description || '');
		setGrantsMap(buildGrantsMap(selectedRole));
		setConfirmDeleteOpen(false);
	}, [mode, selectedRole]);

	const startCreate = (template?: RoleDto) => {
		setFeedbackError(null);
		setFeedbackSuccess(null);
		setConfirmDeleteOpen(false);
		setMode('create');
		if (template) {
			const nextScope = template.scope === 'SYSTEM' ? 'SYSTEM' : 'PROJECT';
			setDisplayName(`${template.display_name} (Bản sao)`);
			setKeyName(`${template.name}_copy`);
			setKeyTouched(false);
			setRoleScope(nextScope);
			setDescription(template.description || '');
			setGrantsMap(buildGrantsMap(template));
		} else {
			setDisplayName('');
			setKeyName('');
			setKeyTouched(false);
			setRoleScope('PROJECT');
			setDescription('');
			setGrantsMap({});
		}
	};

	const handleSelectRole = (role: RoleDto) => {
		setFeedbackError(null);
		setFeedbackSuccess(null);
		setMode('inspect');
		setSelectedRoleId(role.role_id);
	};

	const handleDisplayNameChange = (val: string) => {
		setDisplayName(val);
		if (mode === 'create' && !keyTouched) {
			setKeyName(slugifyRoleKey(val));
		}
	};

	const handleScopeChange = (nextScope: 'SYSTEM' | 'PROJECT') => {
		setRoleScope(nextScope);
		setGrantsMap((prev) => {
			const next: Record<string, GrantScopeSelection> = {};
			for (const [code, gs] of Object.entries(prev)) {
				if (!isPermissionAllowedForScope(code, nextScope)) {
					continue;
				}
				next[code] = nextScope === 'SYSTEM' ? 'SYSTEM' : gs === 'SYSTEM' ? 'PROJECT' : gs;
			}
			return next;
		});
	};

	const handleChangeGrant = (code: string, scope: GrantScopeSelection | null) => {
		setGrantsMap((prev) => {
			const next = { ...prev };
			if (scope === null) {
				delete next[code];
			} else {
				next[code] = scope;
			}
			return next;
		});
	};

	const handleBatchChange = (updates: Record<string, GrantScopeSelection | null>) => {
		setGrantsMap((prev) => {
			const next = { ...prev };
			for (const [code, scope] of Object.entries(updates)) {
				if (scope === null) {
					delete next[code];
				} else {
					next[code] = scope;
				}
			}
			return next;
		});
	};

	const handleCreateSubmit = async (e: FormEvent) => {
		e.preventDefault();
		setFeedbackError(null);
		setFeedbackSuccess(null);
		const cleanDisplay = displayName.trim();
		const cleanKey = keyName.trim();
		if (!cleanDisplay) {
			setFeedbackError('Vui lòng nhập tên hiển thị cho vai trò.');
			return;
		}
		if (!ROLE_KEY_PATTERN.test(cleanKey)) {
			setFeedbackError('Mã định danh (key) phải dài 2–64 ký tự, chỉ gồm chữ thường a-z, số 0-9, dấu gạch dưới (_) hoặc gạch ngang (-).');
			return;
		}
		try {
			const created = await onCreateRole({
				name: cleanKey,
				display_name: cleanDisplay,
				scope: roleScope,
				description: description.trim() || null,
				grants: toRoleGrantsPayload(grantsMap, roleScope),
			});
			setMode('inspect');
			setSelectedRoleId(created.role_id);
			setFeedbackSuccess(`Đã tạo vai trò "${created.display_name}".`);
		} catch (err) {
			setFeedbackError(err instanceof Error ? err.message : 'Không thể tạo vai trò mới.');
		}
	};

	const handleSaveEdit = async (e: FormEvent) => {
		e.preventDefault();
		if (!selectedRole || selectedRole.is_system) {
			return;
		}
		setFeedbackError(null);
		setFeedbackSuccess(null);
		const cleanDisplay = displayName.trim();
		if (!cleanDisplay) {
			setFeedbackError('Tên hiển thị vai trò không được để trống.');
			return;
		}
		const scope = selectedRole.scope === 'SYSTEM' ? 'SYSTEM' : 'PROJECT';
		try {
			const updated = await onUpdateRole({
				roleId: selectedRole.role_id,
				displayName: cleanDisplay,
				description: description.trim() || null,
				grants: toRoleGrantsPayload(grantsMap, scope),
			});
			setFeedbackSuccess(`Đã lưu thay đổi cho vai trò "${updated.display_name}".`);
		} catch (err) {
			setFeedbackError(err instanceof Error ? err.message : 'Không thể cập nhật vai trò.');
		}
	};

	const handleConfirmDelete = async () => {
		if (!selectedRole || selectedRole.is_system) {
			return;
		}
		setFeedbackError(null);
		setFeedbackSuccess(null);
		try {
			const deletedName = selectedRole.display_name;
			await onDeleteRole(selectedRole.role_id);
			setConfirmDeleteOpen(false);
			setSelectedRoleId(null);
			setFeedbackSuccess(`Đã xóa vai trò "${deletedName}".`);
		} catch (err) {
			setFeedbackError(err instanceof Error ? err.message : 'Không thể xóa vai trò.');
		}
	};

	const assignedCount = selectedRole
		? (selectedRole.assignment_counts?.system ?? 0) + (selectedRole.assignment_counts?.project ?? 0)
		: 0;

	const isReadOnlyEditor = mode === 'inspect' && (!canManageRoles || Boolean(selectedRole?.is_system));

	return (
		<div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
			{/* Left Master Column: Role List */}
			<aside className="lg:col-span-4 min-w-0 bg-dark-900 border border-dark-700/80 rounded-xl p-4 space-y-3">
				<div className="flex items-center justify-between gap-2">
					<h2 className="text-sm font-semibold text-slate-100">Danh sách vai trò ({filteredRoles.length})</h2>
					{canManageRoles && (
						<Button
							type="button"
							size="sm"
							leftIcon={<Plus className="w-3.5 h-3.5" />}
							onClick={() => startCreate()}
						>
							Tạo vai trò mới
						</Button>
					)}
				</div>

				<div className="flex gap-1 bg-dark-950 p-1 rounded-lg border border-dark-800">
					{(['ALL', 'PROJECT', 'SYSTEM'] as const).map((tab) => (
						<button
							key={tab}
							type="button"
							onClick={() => setScopeFilter(tab)}
							className={`flex-1 px-2.5 py-1 rounded-md text-xs font-medium transition-colors ${
								scopeFilter === tab
									? 'bg-brand-600 text-white'
									: 'text-slate-400 hover:text-slate-200'
							}`}
						>
							{tab === 'ALL' ? 'Tất cả' : tab}
						</button>
					))}
				</div>

				<div className="relative">
					<Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
					<input
						type="search"
						aria-label="Tìm kiếm vai trò"
						value={roleSearch}
						onChange={(e) => setRoleSearch(e.target.value)}
						placeholder="Tìm theo tên hoặc mã vai trò..."
						className="w-full pl-8 pr-3 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 placeholder:text-slate-500 focus:outline-none focus:ring-2 focus:ring-brand-500/50"
					/>
				</div>

				<div className="space-y-1.5 max-h-[34rem] overflow-y-auto pr-0.5">
					{filteredRoles.length === 0 ? (
						<div className="p-4 text-center text-xs text-slate-400 border border-dark-800 rounded-lg bg-dark-950/50">
							Không có vai trò nào khớp bộ lọc.
						</div>
					) : (
						filteredRoles.map((r) => {
							const isSelected = mode === 'inspect' && selectedRole?.role_id === r.role_id;
							const count = (r.assignment_counts?.system ?? 0) + (r.assignment_counts?.project ?? 0);
							return (
								<button
									key={r.role_id}
									type="button"
									onClick={() => handleSelectRole(r)}
									className={`w-full text-left p-3 rounded-lg border transition-colors ${
										isSelected
											? 'bg-brand-500/10 border-brand-500/50'
											: 'bg-dark-950/60 border-dark-800 hover:border-dark-700 hover:bg-dark-800/50'
									}`}
								>
									<div className="flex items-start justify-between gap-2">
										<div className="min-w-0">
											<div className="text-xs font-semibold text-slate-100 truncate">{r.display_name}</div>
											<div className="text-[11px] font-mono text-slate-400 truncate">{r.name}</div>
										</div>
										<Badge variant={r.scope === 'SYSTEM' ? 'purple' : 'info'} size="sm">
											{r.scope}
										</Badge>
									</div>
									<div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
										<div className="flex items-center gap-1.5">
											<Badge variant={r.is_system ? 'neutral' : 'success'} size="sm">
												{r.is_system ? 'Mặc định' : 'Tùy chỉnh'}
											</Badge>
											<span className="tabular-nums">{r.grants.length} quyền</span>
										</div>
										<span className="inline-flex items-center gap-1 tabular-nums text-slate-400">
											<Users className="w-3 h-3" />
											{count}
										</span>
									</div>
								</button>
							);
						})
					)}
				</div>
			</aside>

			{/* Right Detail Column: Create / Clone / Inspect / Edit */}
			<section className="lg:col-span-8 min-w-0 bg-dark-900 border border-dark-700/80 rounded-xl p-5 space-y-4">
				{feedbackError && (
					<div role="alert" className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
						{feedbackError}
					</div>
				)}
				{feedbackSuccess && (
					<div role="status" className="p-3 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-400">
						{feedbackSuccess}
					</div>
				)}

				{mode === 'create' ? (
					<form onSubmit={handleCreateSubmit} className="space-y-4">
						<div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-dark-800">
							<div>
								<h3 className="text-sm font-semibold text-slate-100">Tạo vai trò tùy chỉnh mới</h3>
								<p className="text-xs text-slate-400">
									Đặt tên, chọn phạm vi và thiết lập chi tiết quyền truy cập bên dưới.
								</p>
							</div>
							<div className="flex items-center gap-2">
								<Button
									type="button"
									variant="outline"
									size="sm"
									onClick={() => setMode('inspect')}
								>
									Hủy
								</Button>
								<Button type="submit" size="sm" isLoading={isMutating} leftIcon={<Plus className="w-3.5 h-3.5" />}>
									Tạo vai trò
								</Button>
							</div>
						</div>

						<div className="grid grid-cols-1 md:grid-cols-2 gap-3">
							<div>
								<label htmlFor="role-display-name" className="block text-xs text-slate-300 mb-1">
									Tên hiển thị vai trò
								</label>
								<input
									id="role-display-name"
									type="text"
									required
									maxLength={150}
									value={displayName}
									onChange={(e) => handleDisplayNameChange(e.target.value)}
									placeholder="vd: Kiểm duyệt vụ việc"
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
								/>
							</div>
							<div>
								<label htmlFor="role-key-name" className="block text-xs text-slate-300 mb-1">
									Mã định danh (key)
								</label>
								<input
									id="role-key-name"
									type="text"
									required
									value={keyName}
									onChange={(e) => {
										setKeyTouched(true);
										setKeyName(e.target.value);
									}}
									placeholder="vd: case_reviewer"
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-slate-100"
								/>
							</div>
							<div>
								<label htmlFor="role-scope-select" className="block text-xs text-slate-300 mb-1">
									Phạm vi vai trò
								</label>
								<select
									id="role-scope-select"
									value={roleScope}
									onChange={(e) => handleScopeChange(e.target.value === 'SYSTEM' ? 'SYSTEM' : 'PROJECT')}
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
								>
									<option value="PROJECT">PROJECT — Phân quyền trong từng dự án</option>
									<option value="SYSTEM">SYSTEM — Phân quyền cấp toàn hệ thống</option>
								</select>
							</div>
							<div>
								<label htmlFor="role-description" className="block text-xs text-slate-300 mb-1">
									Mô tả
								</label>
								<input
									id="role-description"
									type="text"
									value={description}
									onChange={(e) => setDescription(e.target.value)}
									placeholder="Mô tả ngắn gọn trách nhiệm của vai trò"
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
								/>
							</div>
						</div>

						<PermissionMatrixEditor
							permissions={permissions}
							roleScope={roleScope}
							grantsMap={grantsMap}
							readOnly={false}
							onChangeGrant={handleChangeGrant}
							onBatchChange={handleBatchChange}
						/>
					</form>
				) : !selectedRole ? (
					<div className="p-8 text-center space-y-2">
						<Shield className="w-8 h-8 text-slate-500 mx-auto" />
						<p className="text-xs text-slate-400">Chọn một vai trò ở cột bên trái để xem hoặc cấu hình quyền.</p>
					</div>
				) : (
					<form onSubmit={handleSaveEdit} className="space-y-4">
						<div className="flex flex-wrap items-start justify-between gap-3 pb-3 border-b border-dark-800">
							<div className="space-y-1 min-w-0">
								<div className="flex flex-wrap items-center gap-2">
									<h3 className="text-sm font-semibold text-slate-100">{selectedRole.display_name}</h3>
									<Badge variant={selectedRole.scope === 'SYSTEM' ? 'purple' : 'info'} size="sm">
										{selectedRole.scope}
									</Badge>
									<Badge variant={selectedRole.is_system ? 'neutral' : 'success'} size="sm">
										{selectedRole.is_system ? 'Mặc định hệ thống' : 'Tùy chỉnh'}
									</Badge>
								</div>
								<div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
									<span className="font-mono">{selectedRole.name}</span>
									<span className="tabular-nums">Đang gán: {assignedCount} người dùng</span>
								</div>
							</div>

							{canManageRoles && (
								<div className="flex flex-wrap items-center gap-2 shrink-0">
									<Button
										type="button"
										variant="secondary"
										size="sm"
										leftIcon={<Copy className="w-3.5 h-3.5" />}
										onClick={() => startCreate(selectedRole)}
									>
										Nhân bản
									</Button>
									{!selectedRole.is_system && (
										<>
											<Button
												type="submit"
												size="sm"
												isLoading={isMutating}
												leftIcon={<Save className="w-3.5 h-3.5" />}
											>
												Lưu thay đổi
											</Button>
											<Button
												type="button"
												variant="danger"
												size="sm"
												disabled={assignedCount > 0 || isMutating}
												title={
													assignedCount > 0
														? `Vai trò đang được gán cho ${assignedCount} người dùng, cần gỡ khỏi người dùng trước khi xóa.`
														: 'Xóa vai trò tùy chỉnh này'
												}
												leftIcon={<Trash2 className="w-3.5 h-3.5" />}
												onClick={() => setConfirmDeleteOpen(true)}
											>
												Xóa vai trò
											</Button>
										</>
									)}
								</div>
							)}
						</div>

						{selectedRole.is_system ? (
							<div className="p-3 rounded-lg bg-dark-950/70 border border-dark-800 flex items-center gap-2.5 text-xs text-slate-300">
								<Lock className="w-4 h-4 text-slate-400 shrink-0" />
								<span>
									Đây là vai trò mặc định của hệ thống (chỉ xem). Dùng nút <strong>Nhân bản</strong> để tạo vai trò tùy chỉnh mới từ bộ quyền này.
								</span>
							</div>
						) : canManageRoles ? (
							<div className="grid grid-cols-1 md:grid-cols-2 gap-3">
								<div>
									<label htmlFor="role-display-name" className="block text-xs text-slate-300 mb-1">
										Tên hiển thị vai trò
									</label>
									<input
										id="role-display-name"
										type="text"
										required
										maxLength={150}
										value={displayName}
										onChange={(e) => setDisplayName(e.target.value)}
										className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
									/>
								</div>
								<div>
									<label htmlFor="role-description" className="block text-xs text-slate-300 mb-1">
										Mô tả
									</label>
									<input
										id="role-description"
										type="text"
										value={description}
										onChange={(e) => setDescription(e.target.value)}
										placeholder="Mô tả vai trò"
										className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
									/>
								</div>
							</div>
						) : (
							<p className="text-xs text-slate-400">{selectedRole.description || 'Không có mô tả'}</p>
						)}

						{confirmDeleteOpen && !selectedRole.is_system && (
							<div className="p-3.5 rounded-lg bg-red-500/10 border border-red-500/30 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
								<div className="text-xs text-red-300">
									Xác nhận xóa vĩnh viễn vai trò <strong>{selectedRole.display_name}</strong> ({selectedRole.name})? Thao tác này không thể hoàn tác.
								</div>
								<div className="flex items-center gap-2 shrink-0">
									<Button
										type="button"
										variant="outline"
										size="sm"
										onClick={() => setConfirmDeleteOpen(false)}
									>
										Hủy
									</Button>
									<Button
										type="button"
										variant="danger"
										size="sm"
										isLoading={isMutating}
										onClick={() => void handleConfirmDelete()}
									>
										Xác nhận xóa vai trò
									</Button>
								</div>
							</div>
						)}

						<PermissionMatrixEditor
							permissions={permissions}
							roleScope={selectedRole.scope === 'SYSTEM' ? 'SYSTEM' : 'PROJECT'}
							grantsMap={grantsMap}
							readOnly={isReadOnlyEditor}
							onChangeGrant={handleChangeGrant}
							onBatchChange={handleBatchChange}
						/>
					</form>
				)}
			</section>
		</div>
	);
}
