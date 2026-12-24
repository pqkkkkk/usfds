import React, { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
	AlertTriangle,
	BarChart3,
	CheckCircle2,
	Database,
	FileCheck2,
	Gauge,
	Radar,
	RefreshCw,
	RotateCcw,
	SlidersHorizontal,
} from 'lucide-react';
import { PageHeader } from '@/components/layout/PageHeader';
import { useActorContext } from '@/hooks/useActorContext';
import { useInsightEngineStatus } from '@/hooks/useInsightEngineStatus';
import { useProject } from '@/hooks/useProjects';
import { insightReportApi } from '@/api';
import type { ReportScopeFilter } from '@/types';
import { ReportScopeToolbar } from './reports/ReportScopeToolbar';
import { ExecutiveOverviewTab } from './reports/ExecutiveOverviewTab';
import { EffectivenessTab } from './reports/EffectivenessTab';
import { TypologiesPatternsTab } from './reports/TypologiesPatternsTab';
import { ComplianceReportCenterTab } from './reports/ComplianceReportCenterTab';
import { CustomReportBuilderTab } from './reports/custom/CustomReportBuilderTab';

type ReportTabKey = 'overview' | 'effectiveness' | 'patterns' | 'custom' | 'compliance';

const REPORT_TABS: { key: ReportTabKey; label: string; icon: React.ReactNode }[] = [
	{ key: 'overview', label: 'Tổng quan điều hành', icon: <BarChart3 size={14} /> },
	{ key: 'effectiveness', label: 'Hiệu quả mô hình & luật', icon: <Gauge size={14} /> },
	{ key: 'patterns', label: 'Loại hình & mẫu hình', icon: <Radar size={14} /> },
	{ key: 'custom', label: 'Báo cáo tùy chỉnh', icon: <SlidersHorizontal size={14} /> },
	{ key: 'compliance', label: 'Trung tâm tuân thủ & SAR', icon: <FileCheck2 size={14} /> },
];

export const InsightReportModule: React.FC = () => {
	const { currentProjectId, currentProject, isLoading: isProjectLoading } = useProject();
	const { features } = useActorContext(currentProjectId);
	const canCreateReport = features.createReport.allowed;
	const visibleTabs = useMemo(
		() => REPORT_TABS.filter((tab) => tab.key !== 'compliance' || canCreateReport),
		[canCreateReport]
	);
	const [searchParams, setSearchParams] = useSearchParams();
	const initialTabParam = (searchParams.get('tab') as ReportTabKey) || 'overview';
	const caseIdParam = searchParams.get('caseId') || undefined;

	const [activeTab, setActiveTab] = useState<ReportTabKey>(
		REPORT_TABS.some((t) => t.key === initialTabParam) ? initialTabParam : 'overview'
	);
	const effectiveTab: ReportTabKey =
		activeTab === 'compliance' && !canCreateReport ? 'overview' : activeTab;
	const [scope, setScope] = useState<ReportScopeFilter>({
		useDatasetFallback: true,
	});

	useEffect(() => {
		const tabFromUrl = searchParams.get('tab') as ReportTabKey | null;
		if (tabFromUrl && REPORT_TABS.some((t) => t.key === tabFromUrl)) {
			setActiveTab(tabFromUrl);
		}
	}, [searchParams]);

	const handleTabChange = (nextTab: ReportTabKey) => {
		setActiveTab(nextTab);
		const nextParams = new URLSearchParams(searchParams);
		nextParams.set('tab', nextTab);
		if (nextTab !== 'compliance') {
			nextParams.delete('caseId');
		}
		setSearchParams(nextParams, { replace: true });
	};

	// Overview query
	const {
		data: overviewData,
		isLoading: isOverviewLoading,
		error: overviewError,
	} = useQuery({
		queryKey: ['insight-overview', currentProjectId, scope],
		queryFn: () => insightReportApi.getOverview(currentProjectId!, scope),
		enabled: Boolean(currentProjectId && effectiveTab === 'overview'),
	});

	// Effectiveness query
	const {
		data: effectivenessData,
		isLoading: isEffectivenessLoading,
		error: effectivenessError,
	} = useQuery({
		queryKey: ['insight-effectiveness', currentProjectId, scope],
		queryFn: () => insightReportApi.getEffectiveness(currentProjectId!, scope),
		enabled: Boolean(currentProjectId && effectiveTab === 'effectiveness'),
	});

	// Patterns query
	const {
		data: patternsData,
		isLoading: isPatternsLoading,
		error: patternsError,
	} = useQuery({
		queryKey: ['insight-patterns', currentProjectId, scope],
		queryFn: () => insightReportApi.getPatterns(currentProjectId!, scope),
		enabled: Boolean(currentProjectId && effectiveTab === 'patterns'),
	});

	const {
		status: engineStatus,
		syncEngine,
		isSyncing,
		syncError,
		lastSyncResult,
	} = useInsightEngineStatus(currentProjectId);

	const activeTabError =
		effectiveTab === 'overview'
			? overviewError
			: effectiveTab === 'effectiveness'
				? effectivenessError
				: effectiveTab === 'patterns'
					? patternsError
					: null;

	const activeTabMeta = visibleTabs.find((t) => t.key === effectiveTab) || visibleTabs[0];

	return (
		<div className="flex min-w-0 flex-1 flex-col overflow-hidden bg-dark-950 text-slate-100">
			<PageHeader
				title="Phân tích & báo cáo tuân thủ"
				subtitle={
					currentProject
						? `Phân tích hiệu quả tài chính, đối chuẩn mô hình AI/luật, nhận diện xu hướng gian lận và trích xuất hồ sơ SAR cho dự án "${currentProject.project_name}"`
						: 'Trung tâm phân tích hiệu quả phòng chống gian lận, kiểm định chính sách và báo cáo tuân thủ'
				}
				breadcrumbs={[
					{ label: 'Phân tích & Báo cáo', href: '/reports' },
					{ label: activeTabMeta.label },
				]}
			/>

			<div className="border-b border-dark-700/80 bg-dark-900/60 px-6 shrink-0">
				<nav
					className="flex items-center gap-1 overflow-x-auto -mb-px text-xs"
					aria-label="Thẻ phân tích & báo cáo"
				>
					{visibleTabs.map((tab) => {
						const isActive = effectiveTab === tab.key;
						return (
							<button
								key={tab.key}
								type="button"
								aria-current={isActive ? 'page' : undefined}
								onClick={() => handleTabChange(tab.key)}
								className={`inline-flex items-center gap-1.5 border-b-2 px-3.5 py-2.5 font-medium transition-colors cursor-pointer whitespace-nowrap focus-ring ${
									isActive
										? 'border-brand-500 text-brand-400 font-semibold'
										: 'border-transparent text-slate-400 hover:text-slate-200'
								}`}
							>
								{tab.icon}
								<span>{tab.label}</span>
							</button>
						);
					})}
				</nav>
			</div>

			<div className="min-w-0 flex-1 overflow-y-auto p-4 sm:p-6 space-y-5">
				{isProjectLoading ? (
					<div className="rounded-xl border border-dark-700/80 bg-dark-900 p-6 text-sm text-slate-300">
						Đang tải ngữ cảnh dự án...
					</div>
				) : !currentProjectId ? (
					<div className="rounded-xl border border-dark-700/80 bg-dark-900 p-6 text-sm text-slate-300">
						Chọn một dự án trên thanh điều hướng phía trên để xem phân tích và báo cáo tuân thủ.
					</div>
				) : (
					<>
						{engineStatus && (
							<div className="rounded-xl border border-dark-700/80 bg-dark-900 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs">
								<div className="flex flex-wrap items-center gap-2.5">
									<span className="inline-flex items-center gap-1.5 rounded-md border border-brand-500/30 bg-brand-500/10 px-2.5 py-1 font-medium text-brand-300">
										<Database size={13} />
										<span>{engineStatus.display_name}</span>
									</span>

									{engineStatus.available ? (
										<span className="inline-flex items-center gap-1 text-emerald-300">
											<CheckCircle2 size={13} />
											<span>Sẵn sàng</span>
										</span>
									) : (
										<span className="inline-flex items-center gap-1.5 text-amber-300">
											<AlertTriangle size={13} />
											<span>
												Không khả dụng
												{engineStatus.unavailable_reason ? `: ${engineStatus.unavailable_reason}` : ''}
											</span>
										</span>
									)}

									{engineStatus.requires_sync && (
										<div className="flex flex-wrap items-center gap-2 border-l border-dark-700 pl-2.5 text-slate-300 font-mono tabular-nums">
											<span>
												Đã đồng bộ {engineStatus.sync_summary.synced_jobs}/
												{engineStatus.sync_summary.total_completed_jobs} phiên
											</span>
											{engineStatus.sync_summary.pending_jobs > 0 && (
												<span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-300">
													{engineStatus.sync_summary.pending_jobs} chờ đồng bộ
												</span>
											)}
											{engineStatus.sync_summary.syncing_jobs > 0 && (
												<span className="rounded bg-brand-500/15 px-1.5 py-0.5 text-brand-300">
													{engineStatus.sync_summary.syncing_jobs} đang đồng bộ
												</span>
											)}
											{engineStatus.sync_summary.failed_jobs > 0 && (
												<span className="rounded bg-rose-500/15 px-1.5 py-0.5 text-rose-300">
													{engineStatus.sync_summary.failed_jobs} lỗi đồng bộ
												</span>
											)}
										</div>
									)}
								</div>

								{engineStatus.requires_sync && canCreateReport && (
									<div className="flex flex-wrap items-center gap-2">
										<button
											type="button"
											disabled={!engineStatus.available || isSyncing}
											onClick={() => void syncEngine('incremental').catch(() => {})}
											className="inline-flex items-center gap-1.5 rounded-lg border border-brand-500/40 bg-brand-600/20 px-2.5 py-1.5 font-medium text-brand-200 hover:bg-brand-600/30 disabled:opacity-50 disabled:cursor-not-allowed transition-colors cursor-pointer"
										>
											<RefreshCw size={12} className={isSyncing ? 'animate-spin' : ''} />
											<span>{isSyncing ? 'Đang đồng bộ...' : 'Đồng bộ OLAP'}</span>
										</button>
										<button
											type="button"
											disabled={!engineStatus.available || isSyncing}
											onClick={() => void syncEngine('full_rebuild').catch(() => {})}
											className="inline-flex items-center gap-1.5 rounded-lg border border-dark-700 bg-dark-800 px-2.5 py-1.5 font-medium text-slate-300 hover:bg-dark-700 disabled:opacity-50 disabled:cursor-not-allowed transition-colors cursor-pointer"
										>
											<RotateCcw size={12} />
											<span>Tái tạo toàn bộ</span>
										</button>
									</div>
								)}
							</div>
						)}

						{engineStatus &&
							engineStatus.requires_sync &&
							engineStatus.available &&
							engineStatus.sync_summary.total_completed_jobs > 0 &&
							engineStatus.sync_summary.synced_jobs < engineStatus.sync_summary.total_completed_jobs && (
								<div
									role="status"
									className="rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200 flex items-center gap-2"
								>
									<AlertTriangle size={14} className="shrink-0 text-amber-300" aria-hidden="true" />
									<span>
										Dữ liệu báo cáo chưa đồng bộ đầy đủ (
										{engineStatus.sync_summary.synced_jobs}/{engineStatus.sync_summary.total_completed_jobs} phiên).
										Một số phiên mới nhất có thể chưa xuất hiện trên {engineStatus.display_name}.
									</span>
								</div>
							)}

						{lastSyncResult?.queued && (
							<div
								role="status"
								className="rounded-xl border border-brand-500/35 bg-brand-500/10 px-4 py-2.5 text-xs text-brand-200 flex items-center gap-2"
							>
								<RefreshCw size={14} className="shrink-0 text-brand-300" aria-hidden="true" />
								<span>
									Đã đưa yêu cầu đồng bộ OLAP vào hàng đợi xử lý nền ({lastSyncResult.jobs_targeted} phiên).
								</span>
							</div>
						)}

						{syncError && (
							<div
								role="alert"
								className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200 flex items-center gap-2"
							>
								<AlertTriangle size={14} className="shrink-0" />
								<span>Đồng bộ OLAP thất bại: {syncError.message}</span>
							</div>
						)}

						{activeTabError && (
							<div
								role="alert"
								className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200 flex items-center gap-2"
							>
								<AlertTriangle size={14} className="shrink-0" />
								<span>Không thể tải dữ liệu phân tích: {activeTabError.message}</span>
							</div>
						)}

						<ReportScopeToolbar
							scope={scope}
							onChange={setScope}
							scannedJobsCount={overviewData?.available_jobs?.length ?? engineStatus?.sync_summary?.total_completed_jobs}
						/>

						{effectiveTab === 'overview' && (
							<ExecutiveOverviewTab data={overviewData} isLoading={isOverviewLoading} />
						)}

						{effectiveTab === 'effectiveness' && (
							<EffectivenessTab data={effectivenessData} isLoading={isEffectivenessLoading} />
						)}

						{effectiveTab === 'patterns' && (
							<TypologiesPatternsTab data={patternsData} isLoading={isPatternsLoading} />
						)}

						{effectiveTab === 'custom' && (
							<CustomReportBuilderTab key={currentProjectId} projectId={currentProjectId} scope={scope} canSave={canCreateReport} />
						)}

						{effectiveTab === 'compliance' && canCreateReport && (
							<ComplianceReportCenterTab
								projectId={currentProjectId}
								scope={scope}
								initialCaseId={caseIdParam}
							/>
						)}
					</>
				)}
			</div>
		</div>
	);
};
