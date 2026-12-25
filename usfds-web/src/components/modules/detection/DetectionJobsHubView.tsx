import { useState, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import {
	Play,
	Search,
	RefreshCw,
	ShieldAlert,
	CheckCircle2,
	Clock,
	AlertTriangle,
	Database,
	FileSpreadsheet,
	Cpu,
	ShieldCheck,
	ArrowUpRight,
	Layers,
	Briefcase,
} from 'lucide-react';
import { PageHeader } from '../../layout/PageHeader';
import { OwnerBadge } from '../../common/OwnerBadge';
import { MetricStrip } from '../../common/MetricStrip';
import { Spinner } from '../../common/Spinner';
import { EmptyState } from '../../common/EmptyState';
import { Button } from '../../common/Button';
import { detectionApi } from '@/api';
import { investigationApi } from '../../../api/investigationApi';
import { useProject, useActorContext } from '@/hooks';
import { formatModelVersion } from '@/utils/formatters';
import type { DetectionJobResponse, DetectionJobStatusType } from '@/types';

const STATUS_BADGE_MAP: Record<
	DetectionJobStatusType,
	{ label: string; className: string; icon: typeof CheckCircle2 }
> = {
	COMPLETED: {
		label: 'Hoàn tất',
		className: 'bg-emerald-500/15 text-emerald-400',
		icon: CheckCircle2,
	},
	RUNNING: {
		label: 'Đang chạy',
		className: 'bg-brand-500/15 text-brand-400',
		icon: RefreshCw,
	},
	PENDING: {
		label: 'Đang chờ',
		className: 'bg-amber-500/15 text-amber-400',
		icon: Clock,
	},
	FAILED: {
		label: 'Thất bại',
		className: 'bg-rose-500/15 text-rose-400',
		icon: AlertTriangle,
	},
};

export function DetectionJobsHubView() {
	const navigate = useNavigate();
	const { currentProject } = useProject();
	const projectId = currentProject?.project_id || '';
	const { features } = useActorContext(currentProject?.project_id);
	const canCreateDetection = features.createDetection.allowed;

	const [searchQuery, setSearchQuery] = useState('');
	const [statusFilter, setStatusFilter] = useState<string>('ALL');

	const {
		data: jobsPages,
		isLoading,
		refetch,
		isFetching,
		hasNextPage = false,
		isFetchingNextPage,
		fetchNextPage,
	} = useInfiniteQuery({
		queryKey: ['detection-jobs', projectId],
		initialPageParam: undefined as string | undefined,
		queryFn: async ({ pageParam }) => {
			const res = await detectionApi.listJobs({ projectId, cursor: pageParam });
			return res.data ?? { items: [], nextCursor: null };
		},
		getNextPageParam: (lastPage) => lastPage.nextCursor ?? undefined,
		enabled: Boolean(projectId),
		refetchInterval: (query) => {
			const list = query.state.data?.pages.flatMap((p) => p.items) || [];
			return list.some((j) => j.status === 'PENDING' || j.status === 'RUNNING')
				? 2500
				: false;
		},
	});

	const { data: casesRes } = useQuery({
		queryKey: ['investigation', projectId, 'detection-count'],
		queryFn: () => investigationApi.list(projectId, { size: 1 }),
		enabled: Boolean(projectId),
	});

	const jobs: DetectionJobResponse[] = useMemo(() => {
		return jobsPages?.pages.flatMap((p) => p.items) || [];
	}, [jobsPages]);

	const totalCases = casesRes?.total || 0;

	const filteredJobs = useMemo(() => {
		return jobs.filter((job) => {
			if (statusFilter !== 'ALL' && job.status !== statusFilter) {
				return false;
			}
			if (searchQuery.trim()) {
				const q = searchQuery.trim().toLowerCase();
				const nameMatch = (job.job_name || '').toLowerCase().includes(q);
				const idMatch = job.job_id.toLowerCase().includes(q);
				const inputLabel = (
					job.summary_metrics?.input_label ||
					job.input_path ||
					''
				).toLowerCase();
				const modelLabel = (
					job.summary_metrics?.model_display_name ||
					job.summary_metrics?.model_name ||
					''
				).toLowerCase();
				return (
					nameMatch ||
					idMatch ||
					inputLabel.includes(q) ||
					modelLabel.includes(q)
				);
			}
			return true;
		});
	}, [jobs, statusFilter, searchQuery]);

	const kpis = useMemo(() => {
		const completed = jobs.filter((j) => j.status === 'COMPLETED');
		const totalScanned = completed.reduce((acc, j) => acc + (j.total_records || 0), 0);
		const totalFlagged = completed.reduce((acc, j) => acc + (j.fraud_records || 0), 0);
		const overallFlagRate =
			totalScanned > 0 ? ((totalFlagged / totalScanned) * 100).toFixed(2) : '0.00';

		return {
			totalJobs: jobs.length,
			completedJobs: completed.length,
			totalScanned,
			totalFlagged,
			overallFlagRate,
		};
	}, [jobs]);

	return (
		<div className="flex-1 flex flex-col overflow-hidden bg-dark-950">
			<PageHeader
				title="Phát hiện gian lận & suy luận theo lô"
				subtitle={
					currentProject
						? `Quản lý các phiên quét phát hiện gian lận kết hợp mô hình AI & luật đang hoạt động cho dự án "${currentProject.project_name}"`
						: 'Quản lý các phiên quét phát hiện gian lận theo lô'
				}
				breadcrumbs={[
					{ label: 'Các phiên phát hiện' },
				]}
				actions={
					<div className="flex items-center gap-2.5">
						<button
							type="button"
							onClick={() => refetch()}
							disabled={isFetching}
							className="px-3 py-2 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-300 flex items-center gap-1.5 transition"
						>
							<RefreshCw
								className={`w-3.5 h-3.5 ${isFetching ? 'animate-spin text-brand-400' : ''}`}
							/>
							Làm mới
						</button>
						{canCreateDetection && (
							<button
								type="button"
								onClick={() => navigate('/detection/new')}
								className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 text-xs font-semibold text-white flex items-center gap-2 shadow-lg shadow-brand-600/20 transition"
							>
								<Play className="w-3.5 h-3.5 fill-current" />
								Phiên phát hiện mới
							</button>
						)}
					</div>
				}
			/>

			<div className="flex-1 overflow-y-auto p-6 space-y-5">
				{/* KPI Summary Strip */}
				<MetricStrip
					aria-label="Thống kê phiên phát hiện"
					items={[
						{
							label: 'Tổng số phiên phát hiện',
							value: kpis.totalJobs,
							subtext: `${kpis.completedJobs} phiên hoàn tất`,
							icon: <Layers className="w-4 h-4" aria-hidden="true" />,
							iconClassName: 'bg-brand-500/15 text-brand-400',
						},
						{
							label: 'Số giao dịch đã quét',
							value: kpis.totalScanned.toLocaleString(),
							subtext: 'Tập dữ liệu & tệp tải lên',
							icon: <Database className="w-4 h-4" aria-hidden="true" />,
							iconClassName: 'bg-sky-500/15 text-sky-400',
						},
						{
							label: 'Bất thường bị gắn cờ',
							value: kpis.totalFlagged.toLocaleString(),
							valueClassName: 'text-rose-400',
							subtext: `Tỷ lệ gắn cờ: ${kpis.overallFlagRate}%`,
							icon: <ShieldAlert className="w-4 h-4" aria-hidden="true" />,
							iconClassName: 'bg-rose-500/15 text-rose-400',
						},
						{
							label: 'Hồ sơ đã chuyển',
							value: totalCases,
							valueClassName: 'text-amber-400',
							subtext: 'Xem trong hàng đợi điều tra →',
							icon: <Briefcase className="w-4 h-4" aria-hidden="true" />,
							iconClassName: 'bg-amber-500/15 text-amber-400',
							onClick: () => navigate('/investigation'),
						},
					]}
				/>

				{/* Filter & Search Toolbar */}
				<div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
					<div className="relative flex-1 max-w-md">
						<Search className="w-4 h-4 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" aria-hidden="true" />
						<input
							type="text"
							value={searchQuery}
							onChange={(e) => setSearchQuery(e.target.value)}
							placeholder="Tìm theo tên phiên, tập dữ liệu/tệp đầu vào hoặc mô hình..."
							className="w-full pl-9 pr-3 py-1.5 rounded-lg bg-dark-900 border border-dark-700/80 text-xs text-slate-200 placeholder:text-slate-500 focus:outline-none focus:border-brand-500"
						/>
					</div>

					<div className="flex items-center gap-1.5">
						{([
							{ id: 'ALL', label: 'Tất cả' },
							{ id: 'COMPLETED', label: 'Hoàn tất' },
							{ id: 'RUNNING', label: 'Đang chạy' },
							{ id: 'FAILED', label: 'Thất bại' },
						] as const).map((st) => (
							<button
								key={st.id}
								type="button"
								onClick={() => setStatusFilter(st.id)}
								className={`px-3 py-1.5 rounded-lg text-xs font-medium transition focus-ring ${statusFilter === st.id
									? 'bg-brand-600/20 text-brand-300'
									: 'bg-dark-900 text-slate-400 border border-dark-700/60 hover:text-slate-200'
									}`}
							>
								{st.label}
							</button>
						))}
					</div>
				</div>

				{/* Jobs Table */}
				<div className="rounded-xl bg-dark-900 border border-dark-700/60 overflow-hidden shadow-sm">
					{isLoading ? (
						<div className="py-12">
							<Spinner label="Đang tải các phiên phát hiện..." />
						</div>
					) : filteredJobs.length === 0 ? (
						<EmptyState
							icon={<ShieldCheck className="w-5 h-5 text-brand-400" aria-hidden="true" />}
							title={
								jobs.length === 0
									? 'Chưa có phiên phát hiện nào'
									: 'Không tìm thấy phiên phát hiện phù hợp'
							}
							description={
								jobs.length === 0
									? 'Khởi tạo một phiên quét phát hiện gian lận mới bằng cách chọn tập dữ liệu ở bước dữ liệu thô hoặc tải trực tiếp tệp giao dịch lên để chấm điểm với mô hình AI và bộ luật đang hoạt động.'
									: 'Thử điều chỉnh từ khóa tìm kiếm hoặc bộ lọc trạng thái.'
							}
							action={
								jobs.length === 0 && canCreateDetection ? (
									<Button onClick={() => navigate('/detection/new')}>
										<Play className="w-3.5 h-3.5 fill-current" aria-hidden="true" />
										<span>Bắt đầu phiên phát hiện đầu tiên</span>
									</Button>
								) : jobs.length > 0 ? (
									<Button
										variant="secondary"
										onClick={() => {
											setSearchQuery('');
											setStatusFilter('ALL');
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
								<caption className="sr-only">Danh sách phiên phát hiện gian lận</caption>
								<thead>
									<tr className="border-b border-dark-800 bg-dark-950/60 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
										<th scope="col" className="py-3 px-2.5">Phiên phát hiện</th>
										<th scope="col" className="py-3 px-2.5">Nguồn đầu vào</th>
										<th scope="col" className="py-3 px-2.5">Cấu hình kết hợp</th>
										<th scope="col" className="py-3 px-2.5">Trạng thái</th>
										<th scope="col" className="py-3 px-2.5 text-right whitespace-nowrap">Bản ghi</th>
										<th scope="col" className="py-3 px-2.5 text-right whitespace-nowrap">Phân bổ quyết định</th>
										<th scope="col" className="py-3 px-2.5 text-right whitespace-nowrap">Thời lượng</th>
										<th scope="col" className="py-3 px-2.5 text-right whitespace-nowrap">Thao tác</th>
									</tr>
								</thead>
								<tbody className="divide-y divide-dark-800/70 text-xs">
									{filteredJobs.map((job) => {
										const meta = job.summary_metrics || {};
										const statusInfo =
											STATUS_BADGE_MAP[job.status] || STATUS_BADGE_MAP.PENDING;
										const StatusIcon = statusInfo.icon;

										const isArtifactSource =
											meta.input_source_type === 'ARTIFACT' ||
											Boolean(job.target_artifact_id);
										const inputLabel =
											meta.input_label ||
											meta.dataset_name ||
											meta.input_file_name ||
											job.input_path.split(/[/\\]/).pop() ||
											'Đầu vào theo lô';

										const hasModel = Boolean(job.model_version_id);
										const modelTitle = hasModel
											? `${meta.model_display_name || meta.model_name || 'Mô hình AI'} (${formatModelVersion(meta.semver)})`
											: 'Chỉ dùng luật';

										const rejectCount = meta.reject_count ?? 0;
										const reviewCount = meta.review_count ?? 0;
										const allowCount =
											meta.allow_count ??
											Math.max(0, (job.total_records || 0) - (job.fraud_records || 0));
										const flagPct = (((job.fraud_rate ?? 0)) * 100).toFixed(1);

										return (
											<tr
												key={job.job_id}
												onClick={() => navigate(`/detection/jobs/${job.job_id}`)}
												className="hover:bg-dark-850/70 cursor-pointer transition group"
											>
												<td className="py-3 px-2.5 max-w-[205px]">
													<div
														className="font-semibold text-slate-100 group-hover:text-brand-300 transition truncate"
														title={job.job_name || `Phiên-${job.job_id.slice(0, 8)}`}
													>
														{job.job_name || `Phiên-${job.job_id.slice(0, 8)}`}
													</div>
													<div className="text-[11px] text-slate-500 font-mono mt-0.5 whitespace-nowrap">
														{new Date(job.created_at).toLocaleString()}
													</div>
													<OwnerBadge owner={job.owner} userId={job.user_id} className="mt-1" />
													{job.status === 'FAILED' && job.error_message && (
														<div
															className="text-[11px] text-rose-400 mt-1 max-w-xs truncate"
															title={job.error_message}
														>
															Lỗi: {job.error_message}
														</div>
													)}
												</td>

												<td className="py-3 px-2.5">
													<div className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md bg-dark-850 text-[11px] text-slate-300">
														{isArtifactSource ? (
															<Database className="w-3 h-3 text-sky-400 shrink-0" />
														) : (
															<FileSpreadsheet className="w-3 h-3 text-emerald-400 shrink-0" />
														)}
														<span className="truncate max-w-[140px]" title={inputLabel}>
															{inputLabel}
														</span>
													</div>
													<div className="text-[10px] text-slate-500 mt-0.5 whitespace-nowrap">
														{isArtifactSource
															? 'Artifact RAW của dự án'
															: 'Tải tệp trực tiếp'}
													</div>
												</td>

												<td className="py-3 px-2.5 max-w-[180px]">
													<div className="flex items-center gap-1.5 text-slate-200 font-medium">
														<Cpu className="w-3.5 h-3.5 text-brand-400 shrink-0" />
														<span className="truncate" title={modelTitle}>{modelTitle}</span>
													</div>
													<div className="flex flex-wrap items-center gap-1.5 mt-1 text-[11px] text-slate-400">
														{hasModel && (
															<span className="font-mono text-slate-300 whitespace-nowrap">
																θ={job.score_threshold != null ? job.score_threshold.toFixed(2) : '0.50'}
															</span>
														)}
														<span
															className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${job.use_rules
																? 'bg-amber-500/15 text-amber-300'
																: 'bg-dark-800 text-slate-500'
																}`}
														>
															{job.use_rules
																? `Luật: ${meta.active_rules_count ?? 'ACTIVE'}`
																: 'Đã tắt luật'}
														</span>
													</div>
												</td>

												<td className="py-3 px-2.5 whitespace-nowrap">
													<span
														className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] font-semibold whitespace-nowrap ${statusInfo.className}`}
													>
														<StatusIcon className="w-3 h-3 shrink-0" />
														{statusInfo.label}
													</span>
												</td>

												<td className="py-3 px-2.5 text-right font-mono text-slate-200 whitespace-nowrap">
													{job.total_records != null ? job.total_records.toLocaleString() : '—'}
												</td>

												<td className="py-3 px-2.5 text-right whitespace-nowrap">
													{job.status === 'FAILED' ? (
														<div className="text-[11px] text-rose-400 font-mono flex items-center justify-end gap-1">
															<AlertTriangle className="w-3.5 h-3.5 shrink-0" />
															<span>Quét thất bại</span>
														</div>
													) : (
														<>
															<div className="flex items-center justify-end gap-1 font-mono text-[10px] whitespace-nowrap">
																<span
																	title="Chặn ngay (REJECT)"
																	className="px-1.5 py-0.5 rounded bg-rose-500/15 text-rose-300 whitespace-nowrap"
																>
																	R: {rejectCount}
																</span>
																<span
																	title="Xem xét thủ công (REVIEW)"
																	className="px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 whitespace-nowrap"
																>
																	V: {reviewCount}
																</span>
																<span
																	title="Sạch (ALLOW)"
																	className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-400 whitespace-nowrap"
																>
																	A: {allowCount}
																</span>
															</div>
															<div className="text-[10px] text-slate-400 font-mono mt-1">
																Flagged: {job.fraud_records != null ? job.fraud_records.toLocaleString() : 0} ({flagPct}%)
															</div>
														</>
													)}
												</td>

												<td className="py-3 px-2.5 text-right font-mono text-slate-400 whitespace-nowrap">
													{job.execution_time_seconds != null
														? `${job.execution_time_seconds.toFixed(1)}s`
														: '—'}
												</td>

												<td
													className="py-3 px-2.5 text-right whitespace-nowrap"
													onClick={(e) => e.stopPropagation()}
												>
													<button
														type="button"
														onClick={() =>
															navigate(`/detection/jobs/${job.job_id}`)
														}
														className="px-2 py-1.5 rounded-lg bg-dark-800 hover:bg-brand-600 text-slate-200 hover:text-white text-[11px] font-medium inline-flex items-center gap-1 transition whitespace-nowrap"
													>
														Xem kết quả
														<ArrowUpRight className="w-3.5 h-3.5 shrink-0" />
													</button>
												</td>
											</tr>
										);
									})}
								</tbody>
							</table>
						</div>
					)}
					{hasNextPage && (
						<div className="p-3 border-t border-dark-800 flex justify-center bg-dark-950/40">
							<button
								type="button"
								disabled={isFetchingNextPage}
								onClick={() => void fetchNextPage()}
								className="px-4 py-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-xs text-slate-200 font-medium disabled:opacity-50"
							>
								{isFetchingNextPage ? 'Đang tải...' : 'Tải thêm'}
							</button>
						</div>
					)}
				</div>
			</div>
		</div>
	);
}
