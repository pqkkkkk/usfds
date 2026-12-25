import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
	Play,
	Plus,
	Search,
	CheckCircle2,
	XCircle,
	Clock,
	ChevronDown,
	ChevronRight,
	Rocket,
	Eye,
	Code2,
	Cpu,
	Layers,
	Award,
	RefreshCw,
	GitBranch,
	GitCompare,
	Archive,
	ArchiveRestore,
	ShieldAlert,
} from 'lucide-react';
import { useModelHub } from '../../../hooks/useModelHub';
import { useProject } from '../../../hooks/useProjects';
import { useActorContext } from '@/hooks/useActorContext';
import { formatModelVersion } from '@/utils/formatters';
import { OwnerBadge } from '../../common/OwnerBadge';
import { ArchiveConfirmModal } from '../../common/ArchiveConfirmModal';
import { MetricStrip } from '../../common/MetricStrip';
import { Spinner } from '../../common/Spinner';
import { EmptyState } from '../../common/EmptyState';
import { Button } from '../../common/Button';
import type {
	ModelResponse,
	ModelVersionResponse,
} from '../../../types/model';
import { ImportCustomModelModal } from './ImportCustomModelModal';
import { ActivateModelModal } from './ActivateModelModal';
import { ModelLineageModal } from './ModelLineageModal';
import { PageHeader } from '../../layout/PageHeader';

export const ModelHubView: React.FC = () => {
	const navigate = useNavigate();
	const { currentProject } = useProject();
	const projectId = currentProject?.project_id;
	const { features, canAccessRecord } = useActorContext(projectId);
	const canCreateModel = features.createModel.allowed || features.manageBuiltinModels.allowed;
	const canCreateTraining = features.createTraining.allowed;

	const {
		models,
		runs,
		versionsByModel,
		isLoading,
		includeArchived,
		setIncludeArchived,
		actionError,
		setActionError,
		fetchHubData,
		archiveModel,
		unarchiveModel,
		archiveModelVersion,
		unarchiveModelVersion,
		modelMap,
		versionByIdMap,
		kpiStats,
	} = useModelHub(projectId);

	const [activeTab, setActiveTab] = useState<'runs' | 'registry'>('runs');
	const [expandedModels, setExpandedModels] = useState<Record<string, boolean>>({});
	const [archiveTarget, setArchiveTarget] = useState<
		| { kind: 'model'; model: ModelResponse }
		| { kind: 'version'; model: ModelResponse; version: ModelVersionResponse }
		| null
	>(null);
	const [isArchiving, setIsArchiving] = useState<boolean>(false);

	// Filters
	const [searchQuery, setSearchQuery] = useState<string>('');
	const [statusFilter, setStatusFilter] = useState<string>('ALL');
	const [modelFilter, setModelFilter] = useState<string>('ALL');
	const [selectedCompareRunIds, setSelectedCompareRunIds] = useState<string[]>([]);

	const toggleCompareRun = (runId: string) => {
		setSelectedCompareRunIds((prev) => {
			if (prev.includes(runId)) {
				return prev.filter((id) => id !== runId);
			}
			if (prev.length >= 8) {
				return prev;
			}
			return [...prev, runId];
		});
	};

	// Modals
	const [isImportModalOpen, setIsImportModalOpen] = useState<boolean>(false);
	const [activatingVersion, setActivatingVersion] = useState<{
		version: ModelVersionResponse;
		model?: ModelResponse | null;
	} | null>(null);
	const [lineageVersion, setLineageVersion] = useState<ModelVersionResponse | null>(null);

	const filteredRuns = useMemo(() => {
		return runs.filter((run) => {
			if (statusFilter !== 'ALL' && run.status !== statusFilter) {
				return false;
			}
			if (modelFilter !== 'ALL' && run.model_id !== modelFilter) {
				return false;
			}
			if (searchQuery.trim()) {
				const q = searchQuery.toLowerCase();
				const modelName = run.model_id ? modelMap[run.model_id]?.display_name || modelMap[run.model_id]?.model_name || '' : '';
				return (
					run.run_name.toLowerCase().includes(q) ||
					modelName.toLowerCase().includes(q) ||
					run.run_id.toLowerCase().includes(q)
				);
			}
			return true;
		});
	}, [runs, statusFilter, modelFilter, searchQuery, modelMap]);

	const filteredModels = useMemo(() => {
		if (!searchQuery.trim()) {
			return models;
		}
		const q = searchQuery.toLowerCase();
		return models.filter(
			(m) =>
				m.model_name.toLowerCase().includes(q) ||
				(m.display_name || '').toLowerCase().includes(q) ||
				(m.description || '').toLowerCase().includes(q)
		);
	}, [models, searchQuery]);

	const toggleExpandModel = (modelId: string) => {
		setExpandedModels((prev) => ({
			...prev,
			[modelId]: !prev[modelId],
		}));
	};

	const renderRunStatusBadge = (status: string) => {
		switch (status) {
			case 'COMPLETED':
				return (
					<span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-md text-[11px] font-mono font-semibold bg-emerald-500/15 text-emerald-400">
						<CheckCircle2 className="w-3 h-3" />
						COMPLETED
					</span>
				);
			case 'FAILED':
				return (
					<span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-md text-[11px] font-mono font-semibold bg-rose-500/15 text-rose-400">
						<XCircle className="w-3 h-3" />
						FAILED
					</span>
				);
			default:
				return (
					<span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-md text-[11px] font-mono font-semibold bg-amber-500/15 text-amber-400">
						<Clock className="w-3 h-3" />
						{status}
					</span>
				);
		}
	};

	const renderVersionStatusBadge = (status: string) => {
		if (status === 'APPROVED') {
			return (
				<span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-mono font-bold bg-emerald-500/15 text-emerald-400">
					<CheckCircle2 className="w-3 h-3" />
					APPROVED
				</span>
			);
		}
		if (status === 'ARCHIVED') {
			return (
				<span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300">
					<Archive className="w-3 h-3 text-amber-400" />
					Đã lưu trữ
				</span>
			);
		}
		return (
			<span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-mono font-semibold bg-brand-500/15 text-brand-400">
				{status}
			</span>
		);
	};

	const handleConfirmArchiveTarget = async () => {
		if (!archiveTarget) return;
		setIsArchiving(true);
		try {
			if (archiveTarget.kind === 'model') {
				await archiveModel(archiveTarget.model.model_id);
			} else {
				await archiveModelVersion(archiveTarget.model.model_id, archiveTarget.version.version_id);
			}
			setArchiveTarget(null);
		} finally {
			setIsArchiving(false);
		}
	};

	return (
		<div className="flex-1 flex flex-col h-full overflow-hidden bg-dark-950">
			<PageHeader
				title="Quản lý mô hình"
				subtitle={
					currentProject
						? `Quản lý danh mục mô hình học máy (BUILTIN & SCRIPT), khởi chạy huấn luyện và kích hoạt phiên bản cho dự án "${currentProject.project_name}"`
						: 'Quản lý danh mục mô hình học máy (BUILTIN & SCRIPT), khởi chạy huấn luyện và kích hoạt phiên bản mô hình'
				}
				breadcrumbs={[
					{ label: 'Quản lý mô hình' },
				]}
				actions={
					<div className="flex items-center gap-2.5">
						<button
							type="button"
							onClick={() => void fetchHubData()}
							disabled={isLoading}
							title="Làm mới dữ liệu"
							className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-300 transition flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
						>
							<RefreshCw className={`w-3.5 h-3.5 text-slate-400 ${isLoading ? 'animate-spin' : ''}`} />
							<span>Làm mới</span>
						</button>
						{canCreateModel && (
							<button
								type="button"
								onClick={() => setIsImportModalOpen(true)}
								className="px-3.5 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-semibold text-slate-200 transition flex items-center gap-2 cursor-pointer"
							>
								<Code2 className="w-3.5 h-3.5 text-brand-400" />
								<span>Nhập mô hình tùy chỉnh</span>
							</button>
						)}
						{canCreateTraining && (
							<button
								type="button"
								onClick={() => navigate('/models/train')}
								className="px-3.5 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-semibold shadow-glow-blue transition flex items-center gap-2 cursor-pointer"
							>
								<Plus className="w-3.5 h-3.5" />
								<span>Lượt huấn luyện mới</span>
							</button>
						)}
					</div>
				}
			/>

			{/* Main Content */}
			<div className="flex-1 overflow-y-auto p-6 space-y-5">
				{actionError && (
					<div
						role="alert"
						className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-center justify-between gap-3"
					>
						<div className="flex items-center gap-2.5">
							<ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />
							<span>{actionError}</span>
						</div>
						<button
							type="button"
							onClick={() => setActionError(null)}
							className="text-[11px] text-rose-300 hover:text-slate-100 underline"
						>
							Đóng
						</button>
					</div>
				)}
				{/* KPI Summary Strip */}
				<MetricStrip
					aria-label="Thống kê mô hình"
					items={[
						{
							label: 'Lượt huấn luyện',
							value: kpiStats.totalRuns,
							subtext: `${kpiStats.completedCount} hoàn tất`,
							subtextClassName: 'text-emerald-400 font-mono',
							icon: <Play className="w-4 h-4" aria-hidden="true" />,
							iconClassName: 'bg-brand-500/15 text-brand-400',
						},
						{
							label: 'Mô hình đã đăng ký',
							value: kpiStats.registeredModelsCount,
							subtext: 'Plugin tích hợp & tùy chỉnh',
							icon: <Cpu className="w-4 h-4" aria-hidden="true" />,
							iconClassName: 'bg-purple-500/15 text-purple-400',
						},
						{
							label: 'Phiên bản đã duyệt',
							value: kpiStats.approvedCount,
							valueClassName: 'text-emerald-400',
							subtext: 'Sẵn sàng cho phát hiện',
							icon: <Layers className="w-4 h-4" aria-hidden="true" />,
							iconClassName: 'bg-emerald-500/15 text-emerald-400',
						},
						{
							label: 'PR-AUC tốt nhất',
							value: kpiStats.bestPrAuc !== null ? kpiStats.bestPrAuc.toFixed(4) : '—',
							valueClassName: 'text-amber-400',
							subtext: kpiStats.bestRunName,
							icon: <Award className="w-4 h-4" aria-hidden="true" />,
							iconClassName: 'bg-amber-500/15 text-amber-400',
						},
					]}
				/>

				{/* Tabs & Filter Bar */}
				<div className="flex flex-wrap items-center justify-between gap-3">
					<div className="flex items-center gap-2">
						<button
							type="button"
							onClick={() => setActiveTab('runs')}
							className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition focus-ring ${activeTab === 'runs'
								? 'bg-brand-600 text-white shadow-sm'
								: 'bg-dark-900 text-slate-300 hover:text-slate-100 border border-dark-700/60'
								}`}
						>
							Lượt huấn luyện ({runs.length})
						</button>
						<button
							type="button"
							onClick={() => setActiveTab('registry')}
							className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold transition focus-ring ${activeTab === 'registry'
								? 'bg-brand-600 text-white shadow-sm'
								: 'bg-dark-900 text-slate-300 hover:text-slate-100 border border-dark-700/60'
								}`}
						>
							Model Registry ({models.length})
						</button>
					</div>

					<div className="flex flex-wrap items-center gap-2">
						<div className="relative">
							<Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" aria-hidden="true" />
							<input
								type="text"
								value={searchQuery}
								onChange={(e) => setSearchQuery(e.target.value)}
								placeholder="Tìm tên lần chạy hoặc mô hình..."
								className="pl-8 pr-3 py-1.5 bg-dark-900 border border-dark-700/80 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none w-64"
							/>
						</div>

						{activeTab === 'registry' && (
							<label className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-dark-900 border border-dark-700/80 text-xs text-slate-300 cursor-pointer select-none">
								<input
									type="checkbox"
									checked={includeArchived}
									onChange={(e) => setIncludeArchived(e.target.checked)}
									className="rounded border-dark-700 text-amber-500 focus:ring-amber-500"
								/>
								<span>Hiển thị đã lưu trữ</span>
							</label>
						)}

						{activeTab === 'runs' && (
							<>
								<select
									value={statusFilter}
									onChange={(e) => setStatusFilter(e.target.value)}
									aria-label="Lọc theo trạng thái"
									className="px-2.5 py-1.5 bg-dark-900 border border-dark-700/80 rounded-lg text-xs text-slate-200 focus:border-brand-500 focus:outline-none"
								>
									<option value="ALL">Trạng thái: Tất cả</option>
									<option value="COMPLETED">Hoàn tất</option>
									<option value="FAILED">Thất bại</option>
									<option value="RUNNING">Đang chạy</option>
								</select>

								<select
									value={modelFilter}
									onChange={(e) => setModelFilter(e.target.value)}
									aria-label="Lọc theo mô hình"
									className="px-2.5 py-1.5 bg-dark-900 border border-dark-700/80 rounded-lg text-xs text-slate-200 focus:border-brand-500 focus:outline-none"
								>
									<option value="ALL">Mô hình: Tất cả</option>
									{models.map((m) => (
										<option key={m.model_id} value={m.model_id}>
											{m.display_name || m.model_name}
										</option>
									))}
								</select>

								<button
									type="button"
									disabled={selectedCompareRunIds.length < 2}
									onClick={() =>
										navigate(`/models/compare?runs=${selectedCompareRunIds.join(',')}`)
									}
									className="px-3 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-white text-xs font-semibold transition inline-flex items-center gap-1.5"
								>
									<GitCompare className="w-3.5 h-3.5" />
									<span>So sánh ({selectedCompareRunIds.length})</span>
								</button>
							</>
						)}
					</div>
				</div>

				{/* Tab 1: Training Runs Table */}
				{activeTab === 'runs' ? (
					<div className="bg-dark-900 border border-dark-700/60 rounded-xl overflow-hidden shadow-sm">
						{isLoading && runs.length === 0 ? (
							<div className="py-12">
								<Spinner label="Đang tải các lượt huấn luyện..." />
							</div>
						) : filteredRuns.length === 0 ? (
							<EmptyState
								title={
									runs.length === 0
										? 'Chưa có lượt huấn luyện nào'
										: 'Không tìm thấy lượt huấn luyện phù hợp'
								}
								description={
									runs.length === 0
										? 'Khởi chạy lượt huấn luyện mới để đánh giá mô hình và đăng ký phiên bản APPROVED.'
										: 'Thử điều chỉnh từ khóa tìm kiếm hoặc bộ lọc trạng thái/mô hình.'
								}
								action={
									runs.length === 0 && canCreateTraining ? (
										<Button onClick={() => navigate('/models/train')}>
											<Plus className="w-3.5 h-3.5" aria-hidden="true" />
											<span>Khởi tạo lượt huấn luyện đầu tiên</span>
										</Button>
									) : runs.length > 0 ? (
										<Button
											variant="secondary"
											onClick={() => {
												setSearchQuery('');
												setStatusFilter('ALL');
												setModelFilter('ALL');
											}}
										>
											Đặt lại bộ lọc
										</Button>
									) : undefined
								}
							/>
						) : (
						<div className="overflow-x-auto">
							<table className="w-full text-left border-collapse">
								<caption className="sr-only">Danh sách các lần chạy huấn luyện mô hình</caption>
								<thead>
									<tr className="border-b border-dark-800 bg-dark-950/40 text-[10px] font-bold uppercase tracking-wide text-slate-400">
										<th scope="col" className="py-2.5 px-2 w-8 text-center">Chọn</th>
										<th scope="col" className="py-2.5 px-2">Lượt chạy</th>
										<th scope="col" className="py-2.5 px-2">Mô hình</th>
										<th scope="col" className="py-2.5 px-2 whitespace-nowrap">Phiên bản</th>
										<th scope="col" className="py-2.5 px-2 whitespace-nowrap">Trạng thái</th>
										<th scope="col" className="py-2.5 px-1.5 text-right whitespace-nowrap">PR-AUC</th>
										<th scope="col" className="py-2.5 px-1.5 text-right whitespace-nowrap">ROC-AUC</th>
										<th scope="col" className="py-2.5 px-1.5 text-right whitespace-nowrap">F1</th>
										<th scope="col" className="py-2.5 px-1.5 text-right whitespace-nowrap">CP@100</th>
										<th scope="col" className="py-2.5 px-1.5 text-right whitespace-nowrap">P@100</th>
										<th scope="col" className="py-2.5 px-1.5 text-right whitespace-nowrap">Best MCC</th>
										<th scope="col" className="py-2.5 px-1.5 text-right whitespace-nowrap">Tgian</th>
										<th scope="col" className="py-2.5 px-2 text-right whitespace-nowrap">Thao tác</th>
									</tr>
								</thead>
								<tbody className="divide-y divide-dark-800/70 text-[11px]">
									{filteredRuns.map((run) => {
											const modelObj = run.model_id ? modelMap[run.model_id] : undefined;
											const versionObj = run.version_id ? versionByIdMap[run.version_id] : undefined;
											const prAuc = run.custom_metrics?.pr_auc;
											const rocAuc = run.custom_metrics?.roc_auc;
											const cpAt100 = run.custom_metrics?.cp_at_100;
											const pAt100 = run.custom_metrics?.precision_at_100;
											const bestMcc = run.custom_metrics?.best_mcc;
											const isChecked = selectedCompareRunIds.includes(run.run_id);

											return (
												<tr
													key={run.run_id}
													className="hover:bg-dark-800/40 transition"
												>
													<td className="py-2.5 px-2 text-center">
														<input
															type="checkbox"
															aria-label={`Chọn lượt chạy ${run.run_name}`}
															checked={isChecked}
															disabled={
																run.status !== 'COMPLETED' ||
																(!isChecked && selectedCompareRunIds.length >= 8)
															}
															onChange={() => toggleCompareRun(run.run_id)}
															className="rounded border-dark-700 bg-dark-950 text-brand-500 disabled:opacity-30"
														/>
													</td>
													<td className="py-2.5 px-2 max-w-[190px]">
														<button
															type="button"
															onClick={() => navigate(`/models/runs/${run.run_id}`)}
															className="font-semibold text-slate-100 hover:text-brand-400 transition text-left truncate block max-w-full"
															title={run.run_name}
														>
															{run.run_name}
														</button>
														<div className="flex items-center flex-wrap gap-x-2 gap-y-0.5 mt-0.5">
															<span className="text-[10px] font-mono text-slate-500 whitespace-nowrap">
																{new Date(run.created_at).toLocaleString('vi-VN')}
															</span>
															<OwnerBadge owner={run.owner} userId={run.user_id} />
														</div>
													</td>
													<td className="py-2.5 px-2 max-w-[150px]">
														<div
															className="font-medium text-slate-200 truncate"
															title={modelObj?.display_name || modelObj?.model_name || 'Mô hình không xác định'}
														>
															{modelObj?.display_name || modelObj?.model_name || 'Mô hình không xác định'}
														</div>
														{modelObj && (
															<span className="text-[10px] font-mono text-slate-400">
																{modelObj.execution_type}
															</span>
														)}
													</td>
													<td className="py-2.5 px-2 font-mono whitespace-nowrap">
														{versionObj ? (
															<div className="flex items-center gap-1">
																<span className="text-slate-200">{formatModelVersion(versionObj.semver)}</span>
																{renderVersionStatusBadge(versionObj.status)}
															</div>
														) : (
															<span className="text-slate-500">—</span>
														)}
													</td>
													<td className="py-2.5 px-2 whitespace-nowrap">{renderRunStatusBadge(run.status)}</td>
													<td className="py-2.5 px-1.5 text-right font-mono tabular-nums text-slate-100 whitespace-nowrap">
														{typeof prAuc === 'number' ? prAuc.toFixed(4) : '—'}
													</td>
													<td className="py-2.5 px-2 text-right font-mono tabular-nums text-slate-200 whitespace-nowrap">
														{typeof rocAuc === 'number' ? rocAuc.toFixed(4) : '—'}
													</td>
													<td className="py-2.5 px-2 text-right font-mono tabular-nums text-slate-200 whitespace-nowrap">
														{typeof run.f1_score === 'number' ? run.f1_score.toFixed(4) : '—'}
													</td>
													<td className="py-2.5 px-2 text-right font-mono tabular-nums text-emerald-300 whitespace-nowrap">
														{typeof cpAt100 === 'number' ? cpAt100.toFixed(4) : '—'}
													</td>
													<td className="py-2.5 px-2 text-right font-mono tabular-nums text-brand-300 whitespace-nowrap">
														{typeof pAt100 === 'number' ? pAt100.toFixed(4) : '—'}
													</td>
													<td className="py-2.5 px-2 text-right font-mono tabular-nums text-amber-300 whitespace-nowrap">
														{typeof bestMcc === 'number' ? bestMcc.toFixed(4) : '—'}
													</td>
													<td className="py-2.5 px-2 text-right font-mono text-slate-400 whitespace-nowrap">
														{typeof run.duration_seconds === 'number'
															? `${run.duration_seconds}s`
															: '—'}
													</td>
													<td className="py-2.5 px-2.5 text-right whitespace-nowrap">
														<div className="inline-flex items-center gap-1">
															<button
																type="button"
																onClick={() => navigate(`/models/runs/${run.run_id}`)}
																className="px-2 py-1 rounded-lg bg-dark-800/70 hover:bg-dark-700 text-[11px] font-medium text-slate-200 transition inline-flex items-center gap-1"
															>
																<Eye className="w-3.5 h-3.5 text-brand-400" />
																<span>Xem</span>
															</button>
															{versionObj &&
																versionObj.status !== 'APPROVED' &&
																versionObj.status !== 'ARCHIVED' &&
																canAccessRecord('deployModel', versionObj.user_id ?? run.user_id) && (
																<button
																	type="button"
																	onClick={() =>
																		setActivatingVersion({
																			version: versionObj,
																			model: modelObj,
																		})
																	}
																	className="px-2 py-1 rounded-lg bg-emerald-500/15 hover:bg-emerald-500/25 text-[11px] font-semibold text-emerald-300 transition inline-flex items-center gap-1"
																>
																	<Rocket className="w-3 h-3" />
																	<span>Kích hoạt</span>
																</button>
															)}
														</div>
													</td>
												</tr>
											);
										})}
								</tbody>
							</table>
						</div>
						)}
					</div>
				) : (
					/* Tab 2: Model Registry */
					<div className="space-y-3">
						{isLoading && models.length === 0 ? (
							<div className="bg-dark-900 border border-dark-700/60 rounded-xl py-12">
								<Spinner label="Đang tải danh mục mô hình..." />
							</div>
						) : filteredModels.length === 0 ? (
							<div className="bg-dark-900 border border-dark-700/60 rounded-xl">
								<EmptyState
									title={models.length === 0 ? 'Chưa có mô hình nào' : 'Không tìm thấy mô hình phù hợp'}
									description={
										models.length === 0
											? 'Nhập plugin mô hình tùy chỉnh hoặc kích hoạt các mô hình tích hợp sẵn.'
											: 'Thử điều chỉnh từ khóa tìm kiếm hoặc hiển thị mô hình đã lưu trữ.'
									}
								/>
							</div>
						) : filteredModels.map((model) => {
							const versions = versionsByModel[model.model_id] || [];
							const isExpanded = Boolean(expandedModels[model.model_id]);
							const approvedCount = versions.filter((v) => v.status === 'APPROVED').length;

							return (
								<div
									key={model.model_id}
									className="bg-dark-900 border border-dark-700/60 rounded-xl overflow-hidden shadow-sm"
								>
									<div
										onClick={() => toggleExpandModel(model.model_id)}
										className="p-4 flex flex-wrap items-center justify-between gap-4 cursor-pointer hover:bg-dark-800/40 transition"
									>
										<div className="flex items-start gap-3">
											<button
												type="button"
												aria-label="Mở rộng danh sách phiên bản"
												className="mt-0.5 text-slate-400 hover:text-slate-200"
											>
												{isExpanded ? (
													<ChevronDown className="w-4 h-4 text-brand-400" />
												) : (
													<ChevronRight className="w-4 h-4" />
												)}
											</button>
											<div>
												<div className="flex items-center gap-2">
													<span className="text-sm font-bold text-slate-100">
														{model.display_name || model.model_name}
													</span>
													<span className="text-xs font-mono text-slate-400">
														({model.model_name})
													</span>
													<span
														className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold ${model.execution_type === 'BUILTIN'
															? 'bg-brand-500/15 text-brand-400'
															: 'bg-purple-500/15 text-purple-400'
															}`}
													>
														{model.execution_type}
													</span>
													{approvedCount > 0 && (
														<span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/15 text-emerald-400">
															{approvedCount} APPROVED
														</span>
													)}
													{model.status === 'ARCHIVED' && (
														<span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300">
															<Archive className="w-3 h-3 text-amber-400" />
															Đã lưu trữ
														</span>
													)}
												</div>
												<p className="text-xs text-slate-400 mt-1">
													{model.description || 'Không có mô tả'}
												</p>
											</div>
										</div>

										<div className="flex items-center gap-3" onClick={(e) => e.stopPropagation()}>
											<OwnerBadge owner={model.owner} userId={model.user_id} />
											<span className="text-xs font-mono text-slate-400">
												{versions.length} phiên bản
											</span>
											{canCreateTraining && model.status !== 'ARCHIVED' && (
												<button
													type="button"
													onClick={() => navigate(`/models/train?modelId=${model.model_id}`)}
													className="px-3 py-1.5 rounded-lg bg-brand-500/15 hover:bg-brand-500/20 text-xs font-semibold text-brand-300 transition flex items-center gap-1.5"
												>
													<Play className="w-3.5 h-3.5" aria-hidden="true" />
													<span>Huấn luyện mô hình</span>
												</button>
											)}
											{(model.project_id
												? canAccessRecord('archiveModel', model.user_id)
												: features.manageBuiltinModels.allowed) && (
												model.status === 'ARCHIVED' ? (
													<button
														type="button"
														onClick={() => void unarchiveModel(model.model_id)}
														title="Khôi phục mô hình"
														aria-label={`Khôi phục ${model.display_name || model.model_name}`}
														className="p-1.5 rounded-lg bg-dark-800/80 hover:bg-emerald-500/20 text-slate-400 hover:text-emerald-300 transition"
													>
														<ArchiveRestore className="w-3.5 h-3.5" />
													</button>
												) : (
													<button
														type="button"
														onClick={() => {
															setActionError(null);
															setArchiveTarget({ kind: 'model', model });
														}}
														title="Lưu trữ mô hình"
														aria-label={`Lưu trữ ${model.display_name || model.model_name}`}
														className="p-1.5 rounded-lg bg-dark-800/80 hover:bg-amber-500/20 text-slate-400 hover:text-amber-300 transition"
													>
														<Archive className="w-3.5 h-3.5" />
													</button>
												)
											)}
										</div>
									</div>

									{isExpanded && (
										<div className="border-t border-dark-800 bg-dark-950/60 p-4">
											{versions.length === 0 ? (
												<p className="text-xs text-slate-500 text-center py-4">
													Mô hình này chưa có phiên bản (`ModelVersion`) nào được huấn luyện.
												</p>
											) : (
												<div className="overflow-x-auto">
													<table className="w-full text-left border-collapse text-xs">
														<caption className="sr-only">
															Danh sách phiên bản của mô hình {model.display_name || model.model_name}
														</caption>
														<thead>
															<tr className="border-b border-dark-800 text-[10px] font-bold uppercase tracking-wider text-slate-400">
																<th scope="col" className="py-2 px-3">Phiên bản</th>
																<th scope="col" className="py-2 px-3">Trạng thái</th>
																<th scope="col" className="py-2 px-3">Chủ sở hữu</th>
																<th scope="col" className="py-2 px-3">Framework</th>
																<th scope="col" className="py-2 px-3">Ngưỡng</th>
																<th scope="col" className="py-2 px-3">Mã băm SHA-256</th>
																<th scope="col" className="py-2 px-3">Thời gian đăng ký</th>
																<th scope="col" className="py-2 px-3 text-right">Thao tác</th>
															</tr>
														</thead>
														<tbody className="divide-y divide-dark-800/60">
															{versions.map((ver) => (
																<tr key={ver.version_id} className="hover:bg-dark-800/40">
																	<td className="py-2.5 px-3 font-mono font-bold text-slate-100">
																		{formatModelVersion(ver.semver)}
																	</td>
																	<td className="py-2.5 px-3">
																		{renderVersionStatusBadge(ver.status)}
																	</td>
																	<td className="py-2.5 px-3">
																		<OwnerBadge owner={ver.owner} userId={ver.user_id} />
																	</td>
																	<td className="py-2.5 px-3 font-mono text-slate-300">
																		{ver.framework || 'scikit-learn'}
																	</td>
																	<td className="py-2.5 px-3 font-mono text-amber-400">
																		{Number(ver.decision_threshold).toFixed(4)}
																	</td>
																	<td className="py-2.5 px-3 font-mono text-[11px] text-slate-400">
																		{ver.checksum_sha256
																			? `${ver.checksum_sha256.slice(0, 12)}...`
																			: '—'}
																	</td>
																	<td className="py-2.5 px-3 font-mono text-[11px] text-slate-400">
																		{new Date(ver.registered_at).toLocaleString('vi-VN')}
																	</td>
																	<td className="py-2.5 px-3 text-right">
																		<div className="inline-flex items-center gap-1.5">
																			{ver.run_id && (
																				<button
																					type="button"
																					onClick={() => navigate(`/models/runs/${ver.run_id}`)}
																					className="px-2.5 py-1 rounded-lg bg-dark-800/80 hover:bg-dark-700 text-[11px] text-slate-200 transition"
																				>
																					Xem lượt huấn luyện
																				</button>
																			)}
																			<button
																				type="button"
																				onClick={() => setLineageVersion(ver)}
																				className="px-2.5 py-1 rounded-lg bg-dark-800/80 hover:bg-dark-700 text-[11px] text-cyan-300 transition inline-flex items-center gap-1"
																			>
																				<GitBranch className="w-3 h-3" />
																				<span>Phả hệ</span>
																			</button>
																			{ver.status !== 'ARCHIVED' &&
																				model.status !== 'ARCHIVED' &&
																				canAccessRecord('deployModel', ver.user_id) && (
																				<button
																					type="button"
																					onClick={() =>
																						setActivatingVersion({
																							version: ver,
																							model,
																						})
																					}
																					className="px-2.5 py-1 rounded-lg bg-emerald-500/15 hover:bg-emerald-500/25 text-[11px] font-semibold text-emerald-300 transition inline-flex items-center gap-1"
																				>
																					<Rocket className="w-3 h-3" aria-hidden="true" />
																					<span>
																						{ver.status === 'APPROVED'
																							? 'Cập nhật ngưỡng'
																							: 'Kích hoạt'}
																					</span>
																				</button>
																			)}
																			{canAccessRecord('archiveModel', ver.user_id) && (
																				ver.status === 'ARCHIVED' ? (
																					<button
																						type="button"
																						onClick={() => void unarchiveModelVersion(model.model_id, ver.version_id)}
																						title="Khôi phục phiên bản"
																						aria-label={`Khôi phục phiên bản ${formatModelVersion(ver.semver)}`}
																						className="p-1.5 rounded-lg bg-dark-800/80 hover:bg-emerald-500/20 text-slate-400 hover:text-emerald-300 transition"
																					>
																						<ArchiveRestore className="w-3.5 h-3.5" />
																					</button>
																				) : (
																					<button
																						type="button"
																						disabled={ver.status === 'APPROVED'}
																						onClick={() => {
																							setActionError(null);
																							setArchiveTarget({ kind: 'version', model, version: ver });
																						}}
																						title={
																							ver.status === 'APPROVED'
																								? 'Không thể lưu trữ phiên bản đang APPROVED'
																								: 'Lưu trữ phiên bản'
																						}
																						aria-label={`Lưu trữ phiên bản ${formatModelVersion(ver.semver)}`}
																						className="p-1.5 rounded-lg bg-dark-800/80 hover:bg-amber-500/20 text-slate-400 hover:text-amber-300 transition disabled:opacity-40 disabled:cursor-not-allowed"
																					>
																						<Archive className="w-3.5 h-3.5" />
																					</button>
																				)
																			)}
																		</div>
																	</td>
																</tr>
															))}
														</tbody>
													</table>
												</div>
											)}
										</div>
									)}
								</div>
							);
						})}
					</div>
				)}
			</div>

			{/* Modal nhập plugin mô hình tùy chỉnh (SUC-17) */}
			<ImportCustomModelModal
				isOpen={isImportModalOpen}
				projectId={projectId}
				onClose={() => setIsImportModalOpen(false)}
				onSuccess={() => {
					fetchHubData();
				}}
			/>

			{/* Activate Model Version Modal (SUC-10) */}
			<ActivateModelModal
				isOpen={Boolean(activatingVersion)}
				version={activatingVersion?.version || null}
				model={activatingVersion?.model}
				onClose={() => setActivatingVersion(null)}
				onSuccess={() => {
					fetchHubData();
				}}
			/>

			{/* Model Version Lineage Modal (ISS-008) */}
			<ModelLineageModal
				isOpen={Boolean(lineageVersion)}
				version={lineageVersion}
				onClose={() => setLineageVersion(null)}
			/>

			{/* Confirm Archive Model / ModelVersion Modal */}
			<ArchiveConfirmModal
				isOpen={Boolean(archiveTarget)}
				title={archiveTarget?.kind === 'model' ? 'Lưu trữ mô hình' : 'Lưu trữ phiên bản mô hình'}
				description={
					archiveTarget?.kind === 'model'
						? `Bạn có chắc muốn lưu trữ mô hình "${archiveTarget.model.display_name || archiveTarget.model.model_name}"? Lịch sử huấn luyện và artifact sẽ được giữ nguyên và có thể khôi phục sau.`
						: archiveTarget?.kind === 'version'
							? `Bạn có chắc muốn lưu trữ phiên bản ${formatModelVersion(archiveTarget.version.semver)} của mô hình "${archiveTarget.model.display_name || archiveTarget.model.model_name}"? Phiên bản có thể được khôi phục về trạng thái ban đầu.`
							: ''
				}
				isSubmitting={isArchiving}
				onConfirm={handleConfirmArchiveTarget}
				onCancel={() => setArchiveTarget(null)}
			/>
		</div>
	);
};
