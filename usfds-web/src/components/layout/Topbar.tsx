import { useEffect, useRef, useState } from 'react';
import {
	ShieldAlert,
	ChevronDown,
	Search,
	Sun,
	Moon,
	CheckCircle2,
	Layers,
	Plus,
	Settings2,
	Lock,
	Unlock,
} from 'lucide-react';
import { useTheme } from '../../hooks/useTheme';
import { useActorContext } from '@/hooks/useActorContext';
import { UserAccountMenu } from './UserAccountMenu';
import type { ProjectResponse } from '../../types/project';

interface TopbarProps {
	projects: ProjectResponse[];
	currentProject: ProjectResponse | null;
	onSelectProject: (proj: ProjectResponse) => void;
	onCreateProjectClick: () => void;
	onManageProjectsClick: () => void;
	onOpenOmnisearch: () => void;
}

export const Topbar = ({
	projects,
	currentProject,
	onSelectProject,
	onCreateProjectClick,
	onManageProjectsClick,
	onOpenOmnisearch,
}: TopbarProps) => {
	const [dropdownOpen, setDropdownOpen] = useState(false);
	const dropdownRef = useRef<HTMLDivElement>(null);
	const { isLight, toggleTheme } = useTheme();
	const { features } = useActorContext();
	const canCreateProject = features.createProject.allowed;

	useEffect(() => {
		if (!dropdownOpen) {
			return;
		}
		const handleClickOutside = (event: MouseEvent) => {
			if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
				setDropdownOpen(false);
			}
		};
		const handleEscape = (event: KeyboardEvent) => {
			if (event.key === 'Escape') {
				setDropdownOpen(false);
			}
		};
		document.addEventListener('mousedown', handleClickOutside);
		document.addEventListener('keydown', handleEscape);
		return () => {
			document.removeEventListener('mousedown', handleClickOutside);
			document.removeEventListener('keydown', handleEscape);
		};
	}, [dropdownOpen]);

	return (
		<header className="h-[56px] min-h-[56px] bg-dark-900 border-b border-dark-700/80 px-4 flex items-center justify-between select-none z-30">
			{/* Brand & Project Selector */}
			<div className="flex items-center gap-4">
				{/* USFDS Logo (Click to return to Project Portal) */}
				<button
					type="button"
					onClick={onManageProjectsClick}
					className="flex items-center gap-2.5 pr-4 border-r border-dark-700/80 hover:opacity-90 transition text-left focus-ring rounded"
					title="Quay lại tất cả dự án"
				>
					<div className="w-8 h-8 rounded-lg bg-brand-500/15 border border-brand-500/30 flex items-center justify-center text-brand-400 shadow-glow-blue">
						<ShieldAlert className="w-5 h-5 text-brand-400" aria-hidden="true" />
					</div>
					<div className="flex flex-col">
						<span className="font-bold tracking-wider text-sm text-slate-100 flex items-center gap-1.5 font-mono">
							USFDS
						</span>
					</div>
				</button>

				{/* Project Context Switcher */}
				<div className="relative" ref={dropdownRef}>
					<button
						type="button"
						onClick={() => setDropdownOpen(!dropdownOpen)}
						className="flex items-center gap-2.5 px-2.5 py-1.5 rounded-md bg-dark-850 hover:bg-dark-800 border border-dark-700/80 text-xs text-slate-200 transition focus-ring"
						aria-label="Chọn dự án"
						aria-expanded={dropdownOpen}
					>
						<Layers className="w-3.5 h-3.5 text-brand-400 shrink-0" aria-hidden="true" />
						<div className="flex flex-col text-left">
							<span className="text-[10px] text-slate-400 leading-none flex items-center gap-1.5">
								<span>Dự án</span>
								{currentProject && (
									<span
										className={`inline-flex items-center gap-0.5 text-[9px] font-mono ${
											currentProject.is_schema_locked
												? 'text-emerald-400'
												: 'text-amber-400'
										}`}
									>
										{currentProject.is_schema_locked ? (
											<Lock className="w-2.5 h-2.5" aria-hidden="true" />
										) : (
											<Unlock className="w-2.5 h-2.5" aria-hidden="true" />
										)}
										{currentProject.is_schema_locked ? 'Đã khóa' : 'Chưa khóa'}
									</span>
								)}
							</span>
							<span className="font-medium text-slate-100 max-w-[190px] truncate mt-0.5">
								{currentProject ? currentProject.project_name : 'Chưa chọn dự án'}
							</span>
						</div>
						<ChevronDown className="w-3.5 h-3.5 text-slate-400 ml-1 shrink-0" aria-hidden="true" />
					</button>

					{dropdownOpen && (
						<div className="absolute top-full left-0 mt-1.5 w-72 bg-dark-850 border border-dark-700 rounded-xl shadow-2xl py-1.5 z-50 overflow-hidden">
							<div className="px-3 py-1.5 text-[10px] uppercase font-semibold text-slate-400 border-b border-dark-700/60 flex items-center justify-between font-mono">
								<span>Dự án trong không gian làm việc ({projects.length})</span>
							</div>

							<div className="max-h-64 overflow-y-auto divide-y divide-dark-800/60">
								{projects.length === 0 ? (
									<div className="px-3 py-4 text-center text-xs text-slate-400">
										Chưa có dự án nào. Hãy tạo dự án mới.
									</div>
								) : (
									projects.map((proj) => {
										const isSelected = proj.project_id === currentProject?.project_id;
										return (
											<button
												type="button"
												key={proj.project_id}
												onClick={() => {
													onSelectProject(proj);
													setDropdownOpen(false);
												}}
												className={`w-full text-left px-3 py-2 text-xs flex items-center justify-between gap-2 hover:bg-dark-800 transition focus-ring ${
													isSelected
														? 'text-brand-400 font-semibold bg-dark-800/70'
														: 'text-slate-300'
												}`}
											>
												<div className="truncate flex-1">
													<div className="flex items-center gap-1.5 truncate">
														<span className="truncate">{proj.project_name}</span>
														{proj.status === 'ARCHIVED' && (
															<span className="px-1.5 py-0.5 rounded text-[9px] font-mono bg-amber-500/15 text-amber-300 border border-amber-500/30">
																Đã lưu trữ
															</span>
														)}
													</div>
													<div className="text-[10px] text-slate-500 font-mono flex items-center gap-2 mt-0.5">
														<span
															className={
																proj.is_schema_locked
																	? 'text-emerald-400'
																	: 'text-amber-400'
															}
														>
															{proj.is_schema_locked ? 'Lược đồ đã khóa' : 'Chưa khóa'}
														</span>
														<span>•</span>
														<span>{proj.datasets_count} tập dữ liệu</span>
														<span>•</span>
														<span>{proj.rules_count} luật</span>
													</div>
												</div>
												{isSelected && (
													<CheckCircle2 className="w-3.5 h-3.5 text-brand-400 shrink-0" aria-hidden="true" />
												)}
											</button>
										);
									})
								)}
							</div>

							{/* Dropdown Footer Actions */}
							<div className="p-1.5 border-t border-dark-700/80 bg-dark-900/90 flex items-center gap-1.5">
								{canCreateProject && (
									<button
										type="button"
										onClick={() => {
											setDropdownOpen(false);
											onCreateProjectClick();
										}}
										className="flex-1 py-1.5 px-2.5 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-[11px] font-semibold transition flex items-center justify-center gap-1.5 focus-ring"
									>
										<Plus className="w-3.5 h-3.5" aria-hidden="true" />
										<span>Dự án mới</span>
									</button>
								)}
								<button
									type="button"
									onClick={() => {
										setDropdownOpen(false);
										onManageProjectsClick();
									}}
									className="py-1.5 px-2.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-slate-200 text-[11px] font-medium transition flex items-center justify-center gap-1.5 focus-ring"
								>
									<Settings2 className="w-3.5 h-3.5 text-slate-400" aria-hidden="true" />
									<span>Quản lý dự án</span>
								</button>
							</div>
						</div>
					)}
				</div>
			</div>

			{/* Global Omnisearch (Ctrl+K) */}
			<div className="flex-1 max-w-md mx-6 hidden lg:block min-w-0">
				<button
					type="button"
					onClick={onOpenOmnisearch}
					aria-label="Mở tìm kiếm nhanh mô-đun (Ctrl+K)"
					className="w-full flex items-center justify-between gap-2 px-3 py-1.5 rounded-lg bg-dark-950/80 hover:bg-dark-950 border border-dark-700/70 hover:border-dark-600 text-xs text-slate-400 transition group focus-ring min-w-0"
				>
					<div className="flex items-center gap-2 min-w-0 flex-1">
						<Search className="w-3.5 h-3.5 text-slate-500 group-hover:text-slate-400 shrink-0" aria-hidden="true" />
						<span className="truncate whitespace-nowrap min-w-0 flex-1 text-left">Chuyển nhanh mô-đun hoặc tính năng...</span>
					</div>
					<kbd className="px-1.5 py-0.5 rounded text-[10px] bg-dark-850 border border-dark-700 text-slate-400 font-mono shrink-0">
						Ctrl+K
					</kbd>
				</button>
			</div>

			{/* Controls */}
			<div className="flex items-center gap-2.5 shrink-0">
				<button
					type="button"
					onClick={onOpenOmnisearch}
					className="p-1.5 text-slate-400 hover:text-slate-200 hover:bg-dark-800 rounded-md transition lg:hidden focus-ring"
					title="Tìm nhanh mô-đun"
					aria-label="Tìm nhanh mô-đun"
				>
					<Search className="w-4 h-4" aria-hidden="true" />
				</button>

				<button
					type="button"
					onClick={toggleTheme}
					className="p-1.5 text-slate-400 hover:text-slate-200 hover:bg-dark-800 rounded-md transition focus-ring"
					title={isLight ? 'Chuyển sang chế độ tối' : 'Chuyển sang chế độ sáng'}
					aria-label={isLight ? 'Chuyển sang chế độ tối' : 'Chuyển sang chế độ sáng'}
				>
					{isLight ? (
						<Moon className="w-4 h-4" aria-hidden="true" />
					) : (
						<Sun className="w-4 h-4" aria-hidden="true" />
					)}
				</button>

				<UserAccountMenu />
			</div>
		</header>
	);
};
