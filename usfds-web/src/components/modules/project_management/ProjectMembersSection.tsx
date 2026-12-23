import { useState } from 'react';
import type { FormEvent } from 'react';
import { Users, UserPlus, Trash2, X, Search, Check } from 'lucide-react';
import { useAuth } from '@/hooks/useAuth';
import { useDebounce } from '@/hooks/useDebounce';
import { useProjectMemberCandidates, useProjectMembers } from '@/hooks/useProjectMembers';
import type { ProjectMemberCandidateDto } from '@/types/auth';

type AddMemberMode = 'create' | 'existing';

export function ProjectMembersSection({ projectId }: { projectId: string }) {
	const { hasPermission } = useAuth();
	const canManage = hasPermission('project_member:manage', projectId);
	const {
		members,
		projectRoles,
		isLoading,
		error,
		createMember,
		addExistingMember,
		assignRole,
		revokeRole,
		removeMember,
		isAddingExisting,
		isCreatingMember,
		mutationError,
	} = useProjectMembers(projectId, canManage);

	const [addMode, setAddMode] = useState<AddMemberMode>('create');

	// Create-new-user form state
	const [username, setUsername] = useState('');
	const [password, setPassword] = useState('');
	const [fullName, setFullName] = useState('');
	const [email, setEmail] = useState('');
	const [selectedRoleId, setSelectedRoleId] = useState('');

	// Existing-user search & attach state
	const [candidateQuery, setCandidateQuery] = useState('');
	const debouncedCandidateQuery = useDebounce(candidateQuery, 200);
	const [selectedCandidate, setSelectedCandidate] = useState<ProjectMemberCandidateDto | null>(null);
	const [existingRoleId, setExistingRoleId] = useState('');

	const { candidates, isLoadingCandidates, candidatesError } = useProjectMemberCandidates(
		projectId,
		debouncedCandidateQuery,
		canManage && addMode === 'existing'
	);

	const handleCreateAndAdd = async (e: FormEvent) => {
		e.preventDefault();
		if (!username.trim() || !password || !selectedRoleId) {
			return;
		}
		try {
			await createMember({
				username: username.trim(),
				password,
				full_name: fullName.trim() || null,
				email: email.trim() || null,
				role_id: selectedRoleId,
			});
			setUsername('');
			setPassword('');
			setFullName('');
			setEmail('');
			setSelectedRoleId('');
		} catch {
			// mutationError surfaces the error in UI
		}
	};

	const handleAddExisting = async (e: FormEvent) => {
		e.preventDefault();
		if (!selectedCandidate || !existingRoleId) {
			return;
		}
		try {
			await addExistingMember({
				userId: selectedCandidate.user_id,
				roleId: existingRoleId,
			});
			setSelectedCandidate(null);
			setCandidateQuery('');
			setExistingRoleId('');
		} catch {
			// mutationError surfaces the error in UI
		}
	};

	const handleRevokeRole = async (userId: string, roleId: string) => {
		try {
			await revokeRole({ userId, roleId });
		} catch {
			// mutationError surfaces the error in UI
		}
	};

	const handleAssignRole = async (userId: string, roleId: string) => {
		try {
			await assignRole({ userId, roleId });
		} catch {
			// mutationError surfaces the error in UI
		}
	};

	const handleRemoveMember = async (userId: string) => {
		try {
			await removeMember(userId);
		} catch {
			// mutationError surfaces the error in UI
		}
	};

	return (
		<div className="rounded-2xl bg-dark-900 border border-dark-800 overflow-hidden shadow-xl">
			<div className="p-5 border-b border-dark-800 bg-dark-950/60 flex flex-wrap items-center justify-between gap-3">
				<div className="flex items-center gap-2">
					<Users className="w-4 h-4 text-brand-400" />
					<div>
						<h3 className="text-sm font-bold text-slate-100">Thành viên & Phân quyền dự án</h3>
						<p className="text-xs text-slate-400">
							Thêm người dùng có sẵn hoặc tạo tài khoản mới và gán vai trò trong dự án
						</p>
					</div>
				</div>
				{canManage && (
					<div className="inline-flex rounded-lg border border-dark-700 bg-dark-900 p-0.5">
						<button
							type="button"
							onClick={() => setAddMode('create')}
							className={`px-3 py-1 rounded-md text-xs font-medium transition-colors ${
								addMode === 'create'
									? 'bg-brand-600 text-white'
									: 'text-slate-300 hover:text-slate-100'
							}`}
						>
							Tạo tài khoản mới &amp; thêm
						</button>
						<button
							type="button"
							onClick={() => setAddMode('existing')}
							className={`px-3 py-1 rounded-md text-xs font-medium transition-colors ${
								addMode === 'existing'
									? 'bg-brand-600 text-white'
									: 'text-slate-300 hover:text-slate-100'
							}`}
						>
							Thêm người dùng có sẵn
						</button>
					</div>
				)}
			</div>

			<div className="p-5 space-y-4">
				{(error || mutationError || candidatesError) && (
					<div role="alert" className="p-2.5 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
						{mutationError || error || candidatesError}
					</div>
				)}

				{canManage && addMode === 'create' && (
					<form onSubmit={handleCreateAndAdd} className="grid grid-cols-1 md:grid-cols-6 gap-3 items-end">
						<div>
							<label htmlFor="pm-new-username" className="block text-xs text-slate-400 mb-1">
								Tên đăng nhập
							</label>
							<input
								id="pm-new-username"
								type="text"
								required
								value={username}
								onChange={(e) => setUsername(e.target.value)}
								placeholder="vd: analyst2"
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>
						<div>
							<label htmlFor="pm-new-password" className="block text-xs text-slate-400 mb-1">
								Mật khẩu
							</label>
							<input
								id="pm-new-password"
								type="password"
								required
								minLength={6}
								value={password}
								onChange={(e) => setPassword(e.target.value)}
								placeholder=">= 6 ký tự"
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>
						<div>
							<label htmlFor="pm-new-fullname" className="block text-xs text-slate-400 mb-1">
								Họ tên
							</label>
							<input
								id="pm-new-fullname"
								type="text"
								value={fullName}
								onChange={(e) => setFullName(e.target.value)}
								placeholder="Tùy chọn"
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>
						<div>
							<label htmlFor="pm-new-email" className="block text-xs text-slate-400 mb-1">
								Email
							</label>
							<input
								id="pm-new-email"
								type="email"
								value={email}
								onChange={(e) => setEmail(e.target.value)}
								placeholder="Tùy chọn"
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							/>
						</div>
						<div>
							<label htmlFor="pm-new-role" className="block text-xs text-slate-400 mb-1">
								Vai trò dự án
							</label>
							<select
								id="pm-new-role"
								required
								value={selectedRoleId}
								onChange={(e) => setSelectedRoleId(e.target.value)}
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
							>
								<option value="">-- Chọn vai trò --</option>
								{projectRoles.map((r) => (
									<option key={r.role_id} value={r.role_id}>
										{r.display_name} ({r.name})
									</option>
								))}
							</select>
						</div>
						<button
							type="submit"
							disabled={isCreatingMember}
							className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-medium flex items-center justify-center gap-1.5 disabled:opacity-50"
						>
							<UserPlus className="w-3.5 h-3.5" />
							Tạo &amp; thêm
						</button>
					</form>
				)}

				{canManage && addMode === 'existing' && (
					<form onSubmit={handleAddExisting} className="space-y-3 p-3.5 rounded-xl bg-dark-950/60 border border-dark-800">
						<div className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
							<div className="md:col-span-1">
								<label htmlFor="pm-candidate-search" className="block text-xs text-slate-400 mb-1">
									Tìm người dùng khả dụng
								</label>
								<div className="relative">
									<Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
									<input
										id="pm-candidate-search"
										type="search"
										value={candidateQuery}
										onChange={(e) => setCandidateQuery(e.target.value)}
										placeholder="Tìm theo tên đăng nhập, họ tên hoặc email..."
										className="w-full pl-8 pr-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
									/>
								</div>
							</div>
							<div>
								<label htmlFor="pm-existing-role" className="block text-xs text-slate-400 mb-1">
									Vai trò dự án
								</label>
								<select
									id="pm-existing-role"
									required
									value={existingRoleId}
									onChange={(e) => setExistingRoleId(e.target.value)}
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100"
								>
									<option value="">-- Chọn vai trò --</option>
									{projectRoles.map((r) => (
										<option key={r.role_id} value={r.role_id}>
											{r.display_name} ({r.name})
										</option>
									))}
								</select>
							</div>
							<button
								type="submit"
								disabled={!selectedCandidate || !existingRoleId || isAddingExisting}
								className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-medium flex items-center justify-center gap-1.5 disabled:opacity-50"
							>
								<UserPlus className="w-3.5 h-3.5" />
								Thêm vào dự án
							</button>
						</div>

						{selectedCandidate && (
							<div className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-brand-500/10 border border-brand-500/30 text-xs text-slate-100">
								<span>
									Đã chọn: <strong>{selectedCandidate.full_name || selectedCandidate.username}</strong>{' '}
									<span className="font-mono text-slate-400">(@{selectedCandidate.username})</span>
								</span>
								<button
									type="button"
									onClick={() => setSelectedCandidate(null)}
									className="text-slate-400 hover:text-slate-100"
									aria-label="Bỏ chọn người dùng"
								>
									<X className="w-3.5 h-3.5" />
								</button>
							</div>
						)}

						<div className="max-h-44 overflow-y-auto rounded-lg border border-dark-800 divide-y divide-dark-800 bg-dark-900/60">
							{isLoadingCandidates ? (
								<div className="p-3 text-xs text-slate-400">Đang tìm người dùng khả dụng...</div>
							) : candidates.length === 0 ? (
								<div className="p-3 text-xs text-slate-400">
									Không có người dùng hoạt động nào phù hợp ngoài dự án này.
								</div>
							) : (
								candidates.map((cand) => {
									const isPicked = selectedCandidate?.user_id === cand.user_id;
									return (
										<button
											key={cand.user_id}
											type="button"
											onClick={() => setSelectedCandidate(cand)}
											className={`w-full text-left px-3 py-2 flex items-center justify-between gap-2 text-xs transition-colors ${
												isPicked ? 'bg-brand-500/15 text-slate-100' : 'hover:bg-dark-800/50 text-slate-200'
											}`}
										>
											<div className="min-w-0">
												<span className="font-medium">{cand.full_name || cand.username}</span>{' '}
												<span className="font-mono text-[11px] text-slate-400">@{cand.username}</span>
												{cand.email && (
													<span className="ml-2 text-[11px] text-slate-400">{cand.email}</span>
												)}
											</div>
											{isPicked && <Check className="w-3.5 h-3.5 text-brand-400 shrink-0" />}
										</button>
									);
								})
							)}
						</div>
					</form>
				)}

				{isLoading ? (
					<div className="text-xs text-slate-400">Đang tải danh sách thành viên...</div>
				) : (
					<table className="w-full text-left text-xs">
						<caption className="sr-only">Danh sách thành viên dự án</caption>
						<thead className="bg-dark-950/60 text-slate-400 border-b border-dark-800">
							<tr>
								<th scope="col" className="py-2.5 px-3">Người dùng</th>
								<th scope="col" className="py-2.5 px-3">Vai trò trong dự án</th>
								{canManage && <th scope="col" className="py-2.5 px-3 text-right">Thao tác</th>}
							</tr>
						</thead>
						<tbody className="divide-y divide-dark-800">
							{members.map((m) => {
								const heldIds = new Set(m.roles.map((r) => r.role_id));
								const availableRoles = projectRoles.filter((r) => !heldIds.has(r.role_id));
								return (
									<tr key={m.user_id}>
										<td className="py-2.5 px-3">
											<div className="text-slate-200 font-medium">{m.full_name || m.username}</div>
											<div className="text-[11px] text-slate-400 font-mono">@{m.username}</div>
										</td>
										<td className="py-2.5 px-3">
											<div className="flex flex-wrap items-center gap-1.5">
												{m.roles.map((r) => (
													<span
														key={r.role_id}
														className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-brand-500/10 border border-brand-500/30 text-brand-300 text-[11px]"
													>
														{r.display_name}
														{canManage && (
															<button
																type="button"
																title={`Gỡ vai trò ${r.display_name}`}
																aria-label={`Gỡ vai trò ${r.display_name}`}
																onClick={() => void handleRevokeRole(m.user_id, r.role_id)}
																className="hover:text-red-400 transition"
															>
																<X className="w-3 h-3" />
															</button>
														)}
													</span>
												))}
												{canManage && availableRoles.length > 0 && (
													<select
														aria-label={`Thêm vai trò cho ${m.username}`}
														value=""
														onChange={(e) => {
															const rid = e.target.value;
															if (rid) {
																void handleAssignRole(m.user_id, rid);
															}
														}}
														className="px-2 py-0.5 bg-dark-950 border border-dark-700 rounded text-[11px] text-slate-300"
													>
														<option value="">+ Thêm vai trò</option>
														{availableRoles.map((r) => (
															<option key={r.role_id} value={r.role_id}>
																{r.display_name}
															</option>
														))}
													</select>
												)}
											</div>
										</td>
										{canManage && (
											<td className="py-2.5 px-3 text-right">
												<button
													type="button"
													onClick={() => void handleRemoveMember(m.user_id)}
													className="inline-flex items-center gap-1 px-2 py-1 rounded bg-dark-800 border border-dark-700 text-red-400 hover:bg-red-500/10"
												>
													<Trash2 className="w-3 h-3" />
													Xóa khỏi dự án
												</button>
											</td>
										)}
									</tr>
								);
							})}
						</tbody>
					</table>
				)}
			</div>
		</div>
	);
}
