import { useEffect, useMemo, useState } from 'react';
import {
	Search,
	Database,
	Sparkles,
	BrainCircuit,
	ShieldCheck,
	ArrowRight,
	X,
	Terminal,
	SearchCheck,
	BarChart2,
	Settings,
} from 'lucide-react';
import type { AppModule } from '../../types/navigation';
import { useProject } from '@/hooks/useProjects';
import { useActorContext } from '@/hooks/useActorContext';
import { MODULE_FEATURE_MAP } from '@/lib/feature-policy';

interface OmnisearchModalProps {
	isOpen: boolean;
	onClose: () => void;
	onNavigateModule: (module: AppModule) => void;
}

const QUICK_ACTIONS = [
	{ label: 'Quản lý dữ liệu — tập dữ liệu, cây nguồn gốc, lược đồ', module: 'data-management' as AppModule, type: 'Chuẩn bị dữ liệu', icon: Database },
	{ label: 'Quản lý đặc trưng — kho đặc trưng, trình tạo & gói đặc trưng', module: 'feature-management' as AppModule, type: 'Chuẩn bị dữ liệu', icon: Sparkles },
	{ label: 'Quản lý mô hình — trình huấn luyện, siêu tham số, đánh giá', module: 'model-management' as AppModule, type: 'Mô hình & Luật', icon: BrainCircuit },
	{ label: 'Quản lý luật — thiết kế trực quan, kiểm thử lịch sử', module: 'rule-management' as AppModule, type: 'Mô hình & Luật', icon: ShieldCheck },
	{ label: 'Phát hiện gian lận — tác vụ suy luận hàng loạt & chấm điểm', module: 'detection' as AppModule, type: 'Phát hiện & Điều tra', icon: Terminal },
	{ label: 'Điều tra — hàng đợi cảnh báo, đồ thị & hồ sơ', module: 'investigation' as AppModule, type: 'Phát hiện & Điều tra', icon: SearchCheck },
	{ label: 'Phân tích & Báo cáo — hiệu quả mô hình, xu hướng, SAR', module: 'insight-report' as AppModule, type: 'Báo cáo & Dự án', icon: BarChart2 },
	{ label: 'Cài đặt dự án — thành viên, lược đồ thô & lưu trữ', module: 'project-settings' as AppModule, type: 'Báo cáo & Dự án', icon: Settings },
];

export const OmnisearchModal = ({
	isOpen,
	onClose,
	onNavigateModule,
}: OmnisearchModalProps) => {
	const [query, setQuery] = useState('');
	const [activeIndex, setActiveIndex] = useState(0);
	const { currentProjectId } = useProject();
	const { actor, loading, canOpenFeature: can } = useActorContext(currentProjectId);

	const allowedActions = useMemo(
		() =>
			loading && !actor
				? QUICK_ACTIONS
				: QUICK_ACTIONS.filter((item) => can(MODULE_FEATURE_MAP[item.module], currentProjectId)),
		[actor, can, currentProjectId, loading]
	);

	const filtered = useMemo(() => {
		const q = query.trim().toLowerCase();
		if (!q) {
			return allowedActions;
		}
		return allowedActions.filter(
			(item) =>
				item.label.toLowerCase().includes(q) ||
				item.type.toLowerCase().includes(q)
		);
	}, [allowedActions, query]);

	useEffect(() => {
		if (!isOpen) {
			setQuery('');
			setActiveIndex(0);
			return;
		}
		const handleKeyDown = (event: KeyboardEvent) => {
			if (event.key === 'Escape') {
				event.preventDefault();
				onClose();
			} else if (event.key === 'ArrowDown') {
				event.preventDefault();
				setActiveIndex((prev) => (filtered.length > 0 ? (prev + 1) % filtered.length : 0));
			} else if (event.key === 'ArrowUp') {
				event.preventDefault();
				setActiveIndex((prev) => (filtered.length > 0 ? (prev - 1 + filtered.length) % filtered.length : 0));
			} else if (event.key === 'Enter' && filtered[activeIndex]) {
				event.preventDefault();
				onNavigateModule(filtered[activeIndex].module);
				onClose();
			}
		};
		window.addEventListener('keydown', handleKeyDown);
		return () => window.removeEventListener('keydown', handleKeyDown);
	}, [isOpen, onClose, filtered, activeIndex, onNavigateModule]);

	if (!isOpen) return null;

	return (
		<div
			className="fixed inset-0 z-50 flex items-start justify-center pt-20 px-4 bg-black/60 backdrop-blur-sm animate-fade-in"
			onClick={onClose}
		>
			<div
				role="dialog"
				aria-modal="true"
				aria-label="Tìm kiếm nhanh"
				onClick={(e) => e.stopPropagation()}
				className="w-full max-w-xl bg-dark-900 border border-dark-700 rounded-xl shadow-2xl overflow-hidden animate-zoom-in flex flex-col"
			>
				{/* Input Bar */}
				<div className="flex items-center gap-3 px-4 py-3.5 border-b border-dark-700/80 bg-dark-850">
					<Search className="w-4 h-4 text-brand-400 shrink-0" aria-hidden="true" />
					<input
						autoFocus
						type="text"
						value={query}
						onChange={(e) => {
							setQuery(e.target.value);
							setActiveIndex(0);
						}}
						placeholder="Chuyển nhanh mô-đun hoặc tính năng..."
						aria-label="Tìm kiếm mô-đun hoặc tính năng"
						className="flex-1 bg-transparent border-none outline-none text-xs text-slate-100 placeholder:text-slate-500 font-sans"
					/>
					<button
						type="button"
						onClick={onClose}
						aria-label="Đóng tìm kiếm nhanh"
						className="p-1 text-slate-400 hover:text-slate-200 rounded focus-ring"
					>
						<X className="w-4 h-4" aria-hidden="true" />
					</button>
				</div>

				{/* Results List */}
				<div className="max-h-[65vh] overflow-y-auto p-2 space-y-1">
					{filtered.length > 0 ? (
						filtered.map((item, idx) => {
							const Icon = item.icon;
							const isSelected = idx === activeIndex;
							return (
								<button
									key={item.module}
									type="button"
									onMouseEnter={() => setActiveIndex(idx)}
									onClick={() => {
										onNavigateModule(item.module);
										onClose();
									}}
									className={`w-full flex items-center justify-between p-2.5 rounded-lg text-left transition group focus-ring text-xs ${
										isSelected ? 'bg-dark-800 text-slate-100' : 'hover:bg-dark-800/70'
									}`}
								>
									<div className="flex items-center gap-3 truncate">
										<div
											className={`w-7 h-7 rounded-md bg-dark-800 border border-dark-700 flex items-center justify-center shrink-0 ${
												isSelected ? 'text-brand-400 border-brand-500/40' : 'text-slate-400 group-hover:text-brand-400'
											}`}
										>
											<Icon className="w-3.5 h-3.5" aria-hidden="true" />
										</div>
										<div className="truncate">
											<div className="text-slate-200 font-medium group-hover:text-slate-100 truncate">
												{item.label}
											</div>
											<div className="text-[10px] text-slate-500">
												{item.type}
											</div>
										</div>
									</div>

									<ArrowRight
										className={`w-3.5 h-3.5 transition shrink-0 ${
											isSelected ? 'text-brand-400' : 'text-slate-600 group-hover:text-brand-400'
										}`}
										aria-hidden="true"
									/>
								</button>
							);
						})
					) : (
						<div className="py-8 text-center text-xs text-slate-500">
							Không tìm thấy kết quả cho &ldquo;{query}&rdquo;
						</div>
					)}
				</div>

				{/* Modal Footer Key Guide */}
				<div className="px-4 py-2 border-t border-dark-800 bg-dark-950/60 flex items-center justify-between text-[11px] text-slate-500 font-mono">
					<span>Trình khởi chạy nhanh USFDS</span>
					<div className="flex items-center gap-3">
						<span>[↑↓] di chuyển</span>
						<span>[Enter] mở</span>
						<span>[Esc] đóng</span>
					</div>
				</div>
			</div>
		</div>
	);
};
