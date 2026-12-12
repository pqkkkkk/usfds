import { useMemo, useState } from 'react';
import { Search, ShieldCheck } from 'lucide-react';
import { groupPermissions, PERMISSION_LABELS_VI } from '@/lib/rbacCatalog';
import type { PermissionDto } from '@/types/auth';

export type GrantScopeSelection = 'OWN' | 'PROJECT' | 'SYSTEM';

export interface PermissionMatrixEditorProps {
	permissions: PermissionDto[];
	roleScope: 'SYSTEM' | 'PROJECT';
	grantsMap: Record<string, GrantScopeSelection>;
	readOnly: boolean;
	onChangeGrant: (permissionCode: string, scope: GrantScopeSelection | null) => void;
	onBatchChange?: (updates: Record<string, GrantScopeSelection | null>) => void;
}

export function PermissionMatrixEditor({
	permissions,
	roleScope,
	grantsMap,
	readOnly,
	onChangeGrant,
	onBatchChange,
}: PermissionMatrixEditorProps) {
	const [searchQuery, setSearchQuery] = useState('');

	const groups = useMemo(
		() => groupPermissions(permissions, roleScope, searchQuery),
		[permissions, roleScope, searchQuery]
	);

	const totalVisible = useMemo(
		() => groups.reduce((acc, g) => acc + g.items.length, 0),
		[groups]
	);

	const selectedCount = useMemo(() => {
		const visibleCodes = new Set(
			groupPermissions(permissions, roleScope, '').flatMap((g) => g.items.map((p) => p.code))
		);
		return Object.keys(grantsMap).filter((code) => visibleCodes.has(code)).length;
	}, [permissions, roleScope, grantsMap]);

	const handleGroupBatch = (items: PermissionDto[], nextScope: GrantScopeSelection | null) => {
		if (readOnly) {
			return;
		}
		if (onBatchChange) {
			const updates: Record<string, GrantScopeSelection | null> = {};
			for (const item of items) {
				updates[item.code] = nextScope;
			}
			onBatchChange(updates);
			return;
		}
		for (const item of items) {
			onChangeGrant(item.code, nextScope);
		}
	};

	return (
		<div className="space-y-3 min-w-0">
			<div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
				<div className="relative flex-1 min-w-0">
					<Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
					<input
						type="search"
						aria-label="Tìm quyền trong ma trận"
						value={searchQuery}
						onChange={(e) => setSearchQuery(e.target.value)}
						placeholder="Tìm theo mã hoặc mô tả quyền..."
						className="w-full pl-8 pr-3 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 placeholder:text-slate-500 focus:outline-none focus:ring-2 focus:ring-brand-500/50"
					/>
				</div>
				<div className="inline-flex items-center gap-1.5 text-xs text-slate-400 shrink-0 tabular-nums">
					<ShieldCheck className="w-3.5 h-3.5 text-brand-400" />
					<span>
						Đã cấp <strong className="text-slate-100">{selectedCount}</strong> quyền
					</span>
				</div>
			</div>

			{totalVisible === 0 ? (
				<div className="p-6 rounded-lg border border-dark-800 bg-dark-950/50 text-center text-xs text-slate-400">
					Không tìm thấy quyền nào phù hợp với từ khóa &ldquo;{searchQuery}&rdquo;.
				</div>
			) : (
				<div className="space-y-3 max-h-[28rem] overflow-y-auto pr-1">
					{groups.map((group) => (
						<section
							key={group.id}
							className="rounded-xl border border-dark-800 bg-dark-950/60 overflow-hidden"
						>
							<header className="px-3.5 py-2.5 bg-dark-900/90 border-b border-dark-800 flex flex-wrap items-center justify-between gap-2">
								<div className="flex items-center gap-2 min-w-0">
									<h4 className="text-xs font-semibold text-slate-200 truncate">{group.label}</h4>
									<span className="text-[11px] text-slate-500 tabular-nums">({group.items.length})</span>
								</div>
								{!readOnly && (
									<div className="flex items-center gap-1.5">
										{roleScope === 'PROJECT' ? (
											<>
												<button
													type="button"
													onClick={() => handleGroupBatch(group.items, 'PROJECT')}
													className="px-2 py-0.5 rounded text-[11px] bg-dark-800 hover:bg-dark-750 border border-dark-700 text-slate-300"
												>
													Tất cả PROJECT
												</button>
												<button
													type="button"
													onClick={() => handleGroupBatch(group.items, 'OWN')}
													className="px-2 py-0.5 rounded text-[11px] bg-dark-800 hover:bg-dark-750 border border-dark-700 text-slate-300"
												>
													Tất cả OWN
												</button>
											</>
										) : (
											<button
												type="button"
												onClick={() => handleGroupBatch(group.items, 'SYSTEM')}
												className="px-2 py-0.5 rounded text-[11px] bg-dark-800 hover:bg-dark-750 border border-dark-700 text-slate-300"
											>
												Chọn tất cả
											</button>
										)}
										<button
											type="button"
											onClick={() => handleGroupBatch(group.items, null)}
											className="px-2 py-0.5 rounded text-[11px] bg-dark-950 hover:bg-dark-800 border border-dark-700 text-slate-400"
										>
											Bỏ chọn
										</button>
									</div>
								)}
							</header>

							<div className="divide-y divide-dark-800/80">
								{group.items.map((perm) => {
									const activeScope = grantsMap[perm.code] ?? null;
									const labelVi = PERMISSION_LABELS_VI[perm.code] || perm.description || perm.code;
									return (
										<div
											key={perm.permission_id}
											data-permission-code={perm.code}
											className="px-3.5 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 hover:bg-dark-900/40 transition-colors"
										>
											<div className="min-w-0">
												<div className="text-xs font-medium text-slate-200">{labelVi}</div>
												<div className="text-[11px] font-mono text-slate-400 truncate">{perm.code}</div>
											</div>

											{roleScope === 'PROJECT' ? (
												<div
													role="group"
													aria-label={`Phạm vi quyền ${perm.code}`}
													className="inline-flex rounded-lg border border-dark-700 bg-dark-900 p-0.5 shrink-0"
												>
													{(['OFF', 'OWN', 'PROJECT'] as const).map((option) => {
														const isActive =
															option === 'OFF' ? activeScope === null : activeScope === option;
														const activeClass =
															option === 'OFF'
																? 'bg-dark-700 text-slate-200'
																: option === 'OWN'
																	? 'bg-amber-500/20 text-amber-300 border border-amber-500/40'
																	: 'bg-brand-600 text-white';
														return (
															<button
																key={option}
																type="button"
																disabled={readOnly}
																aria-pressed={isActive}
																onClick={() =>
																	onChangeGrant(perm.code, option === 'OFF' ? null : option)
																}
																className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition-colors disabled:opacity-60 disabled:cursor-not-allowed ${
																	isActive
																		? activeClass
																		: 'text-slate-400 hover:text-slate-200'
																}`}
															>
																{option === 'OFF' ? 'Tắt' : option}
															</button>
														);
													})}
												</div>
											) : (
												<div
													role="group"
													aria-label={`Phạm vi quyền ${perm.code}`}
													className="inline-flex rounded-lg border border-dark-700 bg-dark-900 p-0.5 shrink-0"
												>
													{(['OFF', 'SYSTEM'] as const).map((option) => {
														const isActive =
															option === 'OFF' ? activeScope === null : activeScope === 'SYSTEM';
														const activeClass =
															option === 'OFF'
																? 'bg-dark-700 text-slate-200'
																: 'bg-brand-600 text-white';
														return (
															<button
																key={option}
																type="button"
																disabled={readOnly}
																aria-pressed={isActive}
																onClick={() =>
																	onChangeGrant(perm.code, option === 'OFF' ? null : 'SYSTEM')
																}
																className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition-colors disabled:opacity-60 disabled:cursor-not-allowed ${
																	isActive
																		? activeClass
																		: 'text-slate-400 hover:text-slate-200'
																}`}
															>
																{option === 'OFF' ? 'Tắt' : 'SYSTEM'}
															</button>
														);
													})}
												</div>
											)}
										</div>
									);
								})}
							</div>
						</section>
					))}
				</div>
			)}
		</div>
	);
}
