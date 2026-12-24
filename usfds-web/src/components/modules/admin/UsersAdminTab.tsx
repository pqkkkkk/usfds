import { useEffect, useMemo, useState } from 'react';
import type { FormEvent } from 'react';
import { KeyRound, Plus, Power, ShieldCheck, X } from 'lucide-react';
import { Badge } from '@/components/common/Badge';
import { Button } from '@/components/common/Button';
import type { AdminUserResponse, RoleDto } from '@/types/auth';

export interface UsersAdminTabProps {
	users: AdminUserResponse[];
	roles: RoleDto[];
	canCreateUser: boolean;
	canUpdateUser: boolean;
	canResetPassword: boolean;
	isMutating: boolean;
	onCreateUser: (payload: {
		username: string;
		password: string;
		email?: string | null;
		full_name?: string | null;
		system_roles?: string[];
	}) => Promise<AdminUserResponse>;
	onToggleStatus: (payload: { userId: string; status: 'ACTIVE' | 'DISABLED' }) => Promise<AdminUserResponse>;
	onResetPassword: (payload: { userId: string; newPassword: string }) => Promise<unknown>;
	onSetSystemRoles: (payload: { userId: string; roleIds: string[] }) => Promise<string[]>;
}

export function UsersAdminTab({
	users,
	roles,
	canCreateUser,
	canUpdateUser,
	canResetPassword,
	isMutating,
	onCreateUser,
	onToggleStatus,
	onResetPassword,
	onSetSystemRoles,
}: UsersAdminTabProps) {
	const systemRoles = useMemo(
		() => roles.filter((r) => r.scope === 'SYSTEM'),
		[roles]
	);
	const roleById = useMemo(
		() => new Map(systemRoles.map((r) => [r.role_id, r])),
		[systemRoles]
	);

	const [newUsername, setNewUsername] = useState('');
	const [newPassword, setNewPassword] = useState('');
	const [newFullName, setNewFullName] = useState('');
	const [newEmail, setNewEmail] = useState('');
	const [selectedCreateRoleKeys, setSelectedCreateRoleKeys] = useState<string[]>(['system_member']);

	const [editingUser, setEditingUser] = useState<AdminUserResponse | null>(null);
	const [editingRoleIds, setEditingRoleIds] = useState<string[]>([]);
	const [modalError, setModalError] = useState<string | null>(null);

	const [resetUser, setResetUser] = useState<AdminUserResponse | null>(null);
	const [resetNewPassword, setResetNewPassword] = useState('');
	const [resetError, setResetError] = useState<string | null>(null);

	const [formError, setFormError] = useState<string | null>(null);
	const [feedbackSuccess, setFeedbackSuccess] = useState<string | null>(null);

	useEffect(() => {
		if (!editingUser && !resetUser) {
			return;
		}
		const handleKeyDown = (event: KeyboardEvent) => {
			if (event.key === 'Escape') {
				setEditingUser(null);
				setResetUser(null);
			}
		};
		window.addEventListener('keydown', handleKeyDown);
		return () => window.removeEventListener('keydown', handleKeyDown);
	}, [editingUser, resetUser]);

	const hasUserRowActions = canUpdateUser || canResetPassword;

	const toggleCreateRoleKey = (roleKey: string) => {
		setSelectedCreateRoleKeys((prev) =>
			prev.includes(roleKey) ? prev.filter((k) => k !== roleKey) : [...prev, roleKey]
		);
	};

	const handleCreateUser = async (e: FormEvent) => {
		e.preventDefault();
		setFormError(null);
		setFeedbackSuccess(null);
		if (selectedCreateRoleKeys.length === 0) {
			setFormError('Vui lòng chọn ít nhất 1 vai trò hệ thống cho tài khoản mới.');
			return;
		}
		try {
			await onCreateUser({
				username: newUsername.trim(),
				password: newPassword,
				full_name: newFullName.trim() || null,
				email: newEmail.trim() || null,
				system_roles: selectedCreateRoleKeys,
			});
			setNewUsername('');
			setNewPassword('');
			setNewFullName('');
			setNewEmail('');
			setSelectedCreateRoleKeys(['system_member']);
			setFeedbackSuccess('Đã tạo tài khoản người dùng mới.');
		} catch (err) {
			setFormError(err instanceof Error ? err.message : 'Không thể tạo người dùng');
		}
	};

	const handleToggleStatusClick = async (u: AdminUserResponse) => {
		setFormError(null);
		setFeedbackSuccess(null);
		const next = u.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE';
		try {
			await onToggleStatus({ userId: u.user_id, status: next });
			setFeedbackSuccess(
				next === 'DISABLED' ? `Đã khóa tài khoản ${u.username}.` : `Đã mở khóa tài khoản ${u.username}.`
			);
		} catch (err) {
			setFormError(err instanceof Error ? err.message : 'Không thể đổi trạng thái tài khoản');
		}
	};

	const openSystemRolesModal = (u: AdminUserResponse) => {
		setEditingUser(u);
		setEditingRoleIds(u.system_role_ids ?? []);
		setModalError(null);
	};

	const toggleEditingRoleId = (roleId: string) => {
		setEditingRoleIds((prev) =>
			prev.includes(roleId) ? prev.filter((id) => id !== roleId) : [...prev, roleId]
		);
	};

	const handleSaveSystemRoles = async (e: FormEvent) => {
		e.preventDefault();
		if (!editingUser) {
			return;
		}
		setModalError(null);
		if (editingRoleIds.length === 0) {
			setModalError('Mỗi người dùng phải có ít nhất 1 vai trò hệ thống.');
			return;
		}
		try {
			await onSetSystemRoles({ userId: editingUser.user_id, roleIds: editingRoleIds });
			setFeedbackSuccess(`Đã cập nhật vai trò hệ thống cho ${editingUser.username}.`);
			setEditingUser(null);
		} catch (err) {
			setModalError(err instanceof Error ? err.message : 'Không thể cập nhật vai trò hệ thống');
		}
	};

	const openResetPasswordModal = (u: AdminUserResponse) => {
		setResetUser(u);
		setResetNewPassword('');
		setResetError(null);
	};

	const handleConfirmResetPassword = async (e: FormEvent) => {
		e.preventDefault();
		if (!resetUser) {
			return;
		}
		setResetError(null);
		if (resetNewPassword.length < 6) {
			setResetError('Mật khẩu mới phải có ít nhất 6 ký tự.');
			return;
		}
		try {
			await onResetPassword({ userId: resetUser.user_id, newPassword: resetNewPassword });
			setFeedbackSuccess(`Đã đặt lại mật khẩu cho ${resetUser.username}.`);
			setResetUser(null);
		} catch (err) {
			setResetError(err instanceof Error ? err.message : 'Không thể đặt lại mật khẩu');
		}
	};

	return (
		<div className="space-y-5">
			{formError && (
				<div role="alert" className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
					{formError}
				</div>
			)}
			{feedbackSuccess && (
				<div role="status" className="p-3 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-400">
					{feedbackSuccess}
				</div>
			)}

			{canCreateUser && (
				<form
					onSubmit={handleCreateUser}
					className="bg-dark-900 border border-dark-700/80 rounded-xl p-4 space-y-3"
				>
					<div className="grid grid-cols-1 md:grid-cols-5 gap-3 items-end">
						<div>
							<label htmlFor="admin-create-username" className="block text-xs text-slate-400 mb-1">
								Tên đăng nhập
							</label>
							<input
								id="admin-create-username"
								type="text"
								required
								value={newUsername}
								onChange={(e) => setNewUsername(e.target.value)}
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>
						<div>
							<label htmlFor="admin-create-password" className="block text-xs text-slate-400 mb-1">
								Mật khẩu
							</label>
							<input
								id="admin-create-password"
								type="password"
								required
								minLength={6}
								value={newPassword}
								onChange={(e) => setNewPassword(e.target.value)}
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>
						<div>
							<label htmlFor="admin-create-fullname" className="block text-xs text-slate-400 mb-1">
								Họ tên
							</label>
							<input
								id="admin-create-fullname"
								type="text"
								value={newFullName}
								onChange={(e) => setNewFullName(e.target.value)}
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>
						<div>
							<label htmlFor="admin-create-email" className="block text-xs text-slate-400 mb-1">
								Email
							</label>
							<input
								id="admin-create-email"
								type="email"
								value={newEmail}
								onChange={(e) => setNewEmail(e.target.value)}
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>
						<Button type="submit" isLoading={isMutating} leftIcon={<Plus className="w-3.5 h-3.5" />}>
							Tạo người dùng
						</Button>
					</div>

					<fieldset className="space-y-1.5">
						<legend className="text-xs text-slate-400">Vai trò hệ thống (chọn một hoặc nhiều)</legend>
						<div className="flex flex-wrap gap-2">
							{systemRoles.map((r) => {
								const checked = selectedCreateRoleKeys.includes(r.name);
								const inputId = `create-sys-role-${r.role_id}`;
								return (
									<label
										key={r.role_id}
										htmlFor={inputId}
										className={`inline-flex items-center gap-2 px-2.5 py-1.5 rounded-lg border text-xs cursor-pointer transition-colors ${
											checked
												? 'bg-brand-500/15 border-brand-500/40 text-slate-100'
												: 'bg-dark-950 border-dark-700 text-slate-300 hover:border-dark-600'
										}`}
									>
										<input
											id={inputId}
											type="checkbox"
											checked={checked}
											onChange={() => toggleCreateRoleKey(r.name)}
											className="rounded border-dark-600 text-brand-500 focus:ring-brand-500"
										/>
										<span>{r.display_name}</span>
										<span className="text-[11px] font-mono text-slate-400">({r.name})</span>
									</label>
								);
							})}
						</div>
					</fieldset>
				</form>
			)}

			<div className="bg-dark-900 border border-dark-700/80 rounded-xl overflow-x-auto">
				<table className="w-full text-left text-xs">
					<caption className="sr-only">Danh sách tài khoản người dùng hệ thống</caption>
					<thead className="bg-dark-800/70 text-slate-400 border-b border-dark-700">
						<tr>
							<th scope="col" className="px-4 py-3">Tên đăng nhập</th>
							<th scope="col" className="px-4 py-3">Họ tên</th>
							<th scope="col" className="px-4 py-3">Email</th>
							<th scope="col" className="px-4 py-3">Vai trò hệ thống</th>
							<th scope="col" className="px-4 py-3">Trạng thái</th>
							{hasUserRowActions && <th scope="col" className="px-4 py-3 text-right">Thao tác</th>}
						</tr>
					</thead>
					<tbody className="divide-y divide-dark-800">
						{users.map((u) => {
							const roleIds = u.system_role_ids ?? [];
							return (
								<tr key={u.user_id} className="hover:bg-dark-800/40">
									<td className="px-4 py-3 font-medium text-slate-100">{u.username}</td>
									<td className="px-4 py-3 text-slate-300">{u.full_name || '—'}</td>
									<td className="px-4 py-3 text-slate-400">{u.email || '—'}</td>
									<td className="px-4 py-3">
										<div className="flex flex-wrap gap-1">
											{roleIds.length === 0 ? (
												<span className="text-slate-500">—</span>
											) : (
												roleIds.map((rid) => {
													const role = roleById.get(rid);
													return (
														<Badge
															key={rid}
															variant={role?.name === 'system_admin' ? 'purple' : 'info'}
															size="sm"
														>
															{role ? role.display_name : rid}
														</Badge>
													);
												})
											)}
										</div>
									</td>
									<td className="px-4 py-3">
										<span
											className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${
												u.status === 'ACTIVE'
													? 'bg-emerald-500/15 text-emerald-400'
													: 'bg-red-500/15 text-red-400'
											}`}
										>
											{u.status === 'ACTIVE' ? 'Hoạt động' : 'Đã khóa'}
										</span>
									</td>
									{hasUserRowActions && (
										<td className="px-4 py-3 text-right">
											<div className="inline-flex flex-wrap justify-end gap-2">
												{canUpdateUser && (
													<>
														<button
															type="button"
															onClick={() => openSystemRolesModal(u)}
															className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-dark-800 border border-dark-700 text-slate-300 hover:text-slate-100"
														>
															<ShieldCheck className="w-3 h-3" />
															Phân quyền
														</button>
														<button
															type="button"
															onClick={() => void handleToggleStatusClick(u)}
															className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-dark-800 border border-dark-700 text-slate-300 hover:text-slate-100"
														>
															<Power className="w-3 h-3" />
															{u.status === 'ACTIVE' ? 'Khóa' : 'Mở khóa'}
														</button>
													</>
												)}
												{canResetPassword && (
													<button
														type="button"
														onClick={() => openResetPasswordModal(u)}
														className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-dark-800 border border-dark-700 text-slate-300 hover:text-slate-100"
													>
														<KeyRound className="w-3 h-3" />
														Đặt lại MK
													</button>
												)}
											</div>
										</td>
									)}
								</tr>
							);
						})}
					</tbody>
				</table>
			</div>

			{/* Assign SYSTEM roles dialog */}
			{editingUser && (
				<div
					role="dialog"
					aria-modal="true"
					aria-labelledby="assign-system-roles-title"
					className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4"
				>
					<form
						onSubmit={handleSaveSystemRoles}
						className="w-full max-w-md rounded-xl bg-dark-900 border border-dark-700 p-5 space-y-4 shadow-xl"
					>
						<div className="flex items-start justify-between gap-2">
							<div>
								<h3 id="assign-system-roles-title" className="text-sm font-semibold text-slate-100">
									Phân quyền hệ thống — {editingUser.username}
								</h3>
								<p className="text-xs text-slate-400">
									Chọn một hoặc nhiều vai trò cấp hệ thống cho tài khoản này.
								</p>
							</div>
							<button
								type="button"
								aria-label="Đóng hộp thoại phân quyền"
								onClick={() => setEditingUser(null)}
								className="p-1 rounded text-slate-400 hover:text-slate-100"
							>
								<X className="w-4 h-4" />
							</button>
						</div>

						{modalError && (
							<div role="alert" className="p-2.5 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
								{modalError}
							</div>
						)}

						<div className="space-y-2 max-h-64 overflow-y-auto">
							{systemRoles.map((r) => {
								const checked = editingRoleIds.includes(r.role_id);
								const inputId = `edit-sys-role-${r.role_id}`;
								return (
									<label
										key={r.role_id}
										htmlFor={inputId}
										className={`flex items-start gap-2.5 p-2.5 rounded-lg border cursor-pointer transition-colors ${
											checked
												? 'bg-brand-500/10 border-brand-500/40'
												: 'bg-dark-950/60 border-dark-800 hover:border-dark-700'
										}`}
									>
										<input
											id={inputId}
											type="checkbox"
											checked={checked}
											onChange={() => toggleEditingRoleId(r.role_id)}
											className="mt-0.5 rounded border-dark-600 text-brand-500 focus:ring-brand-500"
										/>
										<div className="min-w-0">
											<div className="flex items-center gap-2">
												<span className="text-xs font-medium text-slate-100">{r.display_name}</span>
												<span className="text-[11px] font-mono text-slate-400">{r.name}</span>
											</div>
											{r.description && (
												<div className="text-[11px] text-slate-400 mt-0.5">{r.description}</div>
											)}
										</div>
									</label>
								);
							})}
						</div>

						<div className="flex justify-end gap-2 pt-2 border-t border-dark-800">
							<Button type="button" variant="outline" size="sm" onClick={() => setEditingUser(null)}>
								Hủy
							</Button>
							<Button type="submit" size="sm" isLoading={isMutating}>
								Lưu phân quyền
							</Button>
						</div>
					</form>
				</div>
			)}

			{/* Reset password dialog */}
			{resetUser && (
				<div
					role="dialog"
					aria-modal="true"
					aria-labelledby="reset-password-title"
					className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4"
				>
					<form
						onSubmit={handleConfirmResetPassword}
						className="w-full max-w-sm rounded-xl bg-dark-900 border border-dark-700 p-5 space-y-4 shadow-xl"
					>
						<div className="flex items-start justify-between gap-2">
							<div>
								<h3 id="reset-password-title" className="text-sm font-semibold text-slate-100">
									Đặt lại mật khẩu — {resetUser.username}
								</h3>
								<p className="text-xs text-slate-400">
									Nhập mật khẩu mới (tối thiểu 6 ký tự). Phiên đăng nhập cũ sẽ bị thu hồi.
								</p>
							</div>
							<button
								type="button"
								aria-label="Đóng hộp thoại đặt lại mật khẩu"
								onClick={() => setResetUser(null)}
								className="p-1 rounded text-slate-400 hover:text-slate-100"
							>
								<X className="w-4 h-4" />
							</button>
						</div>

						{resetError && (
							<div role="alert" className="p-2.5 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
								{resetError}
							</div>
						)}

						<div>
							<label htmlFor="reset-new-password" className="block text-xs text-slate-300 mb-1">
								Mật khẩu mới
							</label>
							<input
								id="reset-new-password"
								type="password"
								required
								minLength={6}
								value={resetNewPassword}
								onChange={(e) => setResetNewPassword(e.target.value)}
								placeholder="Nhập mật khẩu mới"
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>

						<div className="flex justify-end gap-2 pt-2 border-t border-dark-800">
							<Button type="button" variant="outline" size="sm" onClick={() => setResetUser(null)}>
								Hủy
							</Button>
							<Button type="submit" size="sm" isLoading={isMutating}>
								Xác nhận đặt lại mật khẩu
							</Button>
						</div>
					</form>
				</div>
			)}
		</div>
	);
}
