import React, { useMemo, useState } from 'react';
import { useTheme } from '@/hooks/useTheme';
import type { ComparableTrainingRunItem } from '@/types/model';
import { interpolateRocRecallAtFpr } from '@/utils/comparisonExport';
import {
	getComparisonSeriesColor,
	InteractiveGroupedBarChart,
	InteractiveLineChart,
	InteractiveTradeoffScatter,
} from './InteractiveCurveSvg';

interface ComparisonChartsPanelProps {
	runs: ComparableTrainingRunItem[];
	runColorMap?: Record<string, string>;
}

type ChartTabId = 'rocpr' | 'cardpr' | 'topk' | 'tradeoff';

const CHART_TABS: Array<{ id: ChartTabId; label: string }> = [
	{ id: 'rocpr', label: 'Đường cong ROC & PR' },
	{ id: 'cardpr', label: 'PR theo thẻ (Card-level)' },
	{ id: 'topk', label: 'Top-K Cảnh báo (P@K & CP@K)' },
	{ id: 'tradeoff', label: 'Đánh đổi Hiệu năng / Thời gian' },
];

export const ComparisonChartsPanel: React.FC<ComparisonChartsPanelProps> = ({
	runs,
	runColorMap = {},
}) => {
	const { isLight } = useTheme();
	const [activeTab, setActiveTab] = useState<ChartTabId>('rocpr');
	const [rocZoom, setRocZoom] = useState<'full' | 'low'>('full');
	const [hiddenIds, setHiddenIds] = useState<Set<string>>(new Set());

	const colorOf = (run: ComparableTrainingRunItem, idx: number) =>
		runColorMap[run.run_id] || getComparisonSeriesColor(idx, isLight);

	const visibleRuns = useMemo(() => {
		const filtered = runs.filter((r) => !hiddenIds.has(r.run_id));
		return filtered.length > 0 ? filtered : runs;
	}, [runs, hiddenIds]);

	const toggleRunVisibility = (runId: string) => {
		setHiddenIds((prev) => {
			const next = new Set(prev);
			if (next.has(runId)) {
				next.delete(runId);
				return next;
			}
			const currentlyVisible = runs.filter((r) => !next.has(r.run_id)).length;
			if (currentlyVisible <= 1) {
				return next;
			}
			next.add(runId);
			return next;
		});
	};

	const prevalenceBaseline = useMemo(() => {
		for (const run of runs) {
			const cm = run.custom_metrics?.confusion_matrix;
			if (cm) {
				const total = cm.tp + cm.fp + cm.fn + cm.tn;
				if (total > 0) {
					return (cm.tp + cm.fn) / total;
				}
			}
		}
		return null;
	}, [runs]);

	const rocSeries = useMemo(
		() =>
			visibleRuns.map((run, idx) => {
				const fpr = run.custom_metrics?.roc_curve?.fpr || [];
				const tpr = run.custom_metrics?.roc_curve?.tpr || [];
				const len = Math.min(fpr.length, tpr.length);
				const auc = run.custom_metrics?.roc_auc;
				return {
					id: run.run_id,
					label: `${run.run_name}${typeof auc === 'number' ? ` (${auc.toFixed(3)})` : ''}`,
					color: colorOf(run, runs.indexOf(run) >= 0 ? runs.indexOf(run) : idx),
					points: Array.from({ length: len }, (_, i) => ({ x: fpr[i], y: tpr[i] })),
				};
			}),
		[visibleRuns, runs, runColorMap, isLight]
	);

	const prSeries = useMemo(
		() =>
			visibleRuns.map((run, idx) => {
				const rec = run.custom_metrics?.pr_curve?.recall || [];
				const prec = run.custom_metrics?.pr_curve?.precision || [];
				const len = Math.min(rec.length, prec.length);
				const auc = run.custom_metrics?.pr_auc;
				return {
					id: run.run_id,
					label: `${run.run_name}${typeof auc === 'number' ? ` (${auc.toFixed(3)})` : ''}`,
					color: colorOf(run, runs.indexOf(run) >= 0 ? runs.indexOf(run) : idx),
					points: Array.from({ length: len }, (_, i) => ({ x: rec[i], y: prec[i] })),
				};
			}),
		[visibleRuns, runs, runColorMap, isLight]
	);

	const cardPrSeries = useMemo(
		() =>
			visibleRuns.map((run, idx) => {
				const rec = run.custom_metrics?.pr_curve_card?.recall || [];
				const prec = run.custom_metrics?.pr_curve_card?.precision || [];
				const len = Math.min(rec.length, prec.length);
				const auc = run.custom_metrics?.auc_pr_card;
				return {
					id: run.run_id,
					label: `${run.run_name}${typeof auc === 'number' ? ` (${auc.toFixed(3)})` : ''}`,
					color: colorOf(run, runs.indexOf(run) >= 0 ? runs.indexOf(run) : idx),
					points: Array.from({ length: len }, (_, i) => ({ x: rec[i], y: prec[i] })),
				};
			}),
		[visibleRuns, runs, runColorMap, isLight]
	);

	const kBuckets = ['50', '100', '200', '500'];

	const pAtKSeries = useMemo(
		() =>
			visibleRuns.map((run, idx) => {
				const values: Record<string, number | null> = {};
				kBuckets.forEach((k) => {
					const overall = run.custom_metrics?.precision_at_k?.[k]?.overall;
					values[k] = typeof overall === 'number' && Number.isFinite(overall) ? overall : null;
				});
				return {
					id: run.run_id,
					label: run.run_name,
					color: colorOf(run, runs.indexOf(run) >= 0 ? runs.indexOf(run) : idx),
					values,
				};
			}),
		[visibleRuns, runs, runColorMap, isLight]
	);

	const cpAtKSeries = useMemo(
		() =>
			visibleRuns.map((run, idx) => {
				const values: Record<string, number | null> = {};
				kBuckets.forEach((k) => {
					const overall = run.custom_metrics?.card_precision_at_k?.[k]?.overall;
					values[k] = typeof overall === 'number' && Number.isFinite(overall) ? overall : null;
				});
				return {
					id: run.run_id,
					label: run.run_name,
					color: colorOf(run, runs.indexOf(run) >= 0 ? runs.indexOf(run) : idx),
					values,
				};
			}),
		[visibleRuns, runs, runColorMap, isLight]
	);

	const tradeoffPoints = useMemo(
		() =>
			visibleRuns
				.filter(
					(r) =>
						typeof r.duration_seconds === 'number' &&
						Number.isFinite(r.duration_seconds) &&
						typeof r.custom_metrics?.pr_auc === 'number' &&
						Number.isFinite(r.custom_metrics.pr_auc)
				)
				.map((run, idx) => ({
					id: run.run_id,
					label: run.run_name,
					color: colorOf(run, runs.indexOf(run) >= 0 ? runs.indexOf(run) : idx),
					durationSeconds: run.duration_seconds as number,
					prAuc: run.custom_metrics!.pr_auc as number,
					recallAtFpr1: interpolateRocRecallAtFpr(run.custom_metrics?.roc_curve, 0.01),
				})),
		[visibleRuns, runs, runColorMap, isLight]
	);

	const handleTabKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
		let nextIdx: number | null = null;
		if (event.key === 'ArrowRight') {
			nextIdx = (index + 1) % CHART_TABS.length;
		} else if (event.key === 'ArrowLeft') {
			nextIdx = (index - 1 + CHART_TABS.length) % CHART_TABS.length;
		} else if (event.key === 'Home') {
			nextIdx = 0;
		} else if (event.key === 'End') {
			nextIdx = CHART_TABS.length - 1;
		}
		if (nextIdx !== null) {
			event.preventDefault();
			const nextTab = CHART_TABS[nextIdx];
			setActiveTab(nextTab.id);
			const btn = document.getElementById(`cmp-chart-tab-${nextTab.id}`);
			btn?.focus();
		}
	};

	return (
		<div className="bg-dark-900 border border-dark-800 rounded-xl overflow-hidden">
			{/* Accessible underline tablist */}
			<div
				className="flex items-center gap-1 px-3 border-b border-dark-800 overflow-x-auto"
				role="tablist"
				aria-label="Biểu đồ đánh giá đa mô hình"
			>
				{CHART_TABS.map((tab, idx) => {
					const selected = activeTab === tab.id;
					return (
						<button
							key={tab.id}
							id={`cmp-chart-tab-${tab.id}`}
							type="button"
							role="tab"
							aria-selected={selected}
							aria-controls={`cmp-chart-panel-${tab.id}`}
							tabIndex={selected ? 0 : -1}
							onClick={() => setActiveTab(tab.id)}
							onKeyDown={(e) => handleTabKeyDown(e, idx)}
							className={`px-3.5 py-2.5 text-xs font-medium border-b-2 -mb-px whitespace-nowrap transition cursor-pointer ${
								selected
									? 'border-brand-500 text-brand-400 font-semibold'
									: 'border-transparent text-slate-400 hover:text-slate-100'
							}`}
						>
							{tab.label}
						</button>
					);
				})}
			</div>

			{/* Clickable legend to toggle series */}
			<div className="px-4 pt-3 pb-1 flex flex-wrap items-center gap-1.5">
				{runs.map((run, idx) => {
					const isHidden = hiddenIds.has(run.run_id);
					const prAuc = run.custom_metrics?.pr_auc;
					return (
						<button
							key={run.run_id}
							type="button"
							aria-pressed={!isHidden}
							onClick={() => toggleRunVisibility(run.run_id)}
							className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-xs transition cursor-pointer ${
								isHidden
									? 'bg-transparent border-dark-800 text-slate-500 line-through opacity-55'
									: 'bg-dark-850 border-dark-700 text-slate-200 hover:border-brand-500/40'
							}`}
						>
							<span
								className="w-2.5 h-2.5 rounded-full shrink-0"
								style={{ backgroundColor: colorOf(run, idx) }}
							/>
							<span className="font-medium max-w-[150px] truncate">{run.run_name}</span>
							{typeof prAuc === 'number' && Number.isFinite(prAuc) && (
								<span className="font-mono tabular-nums text-slate-400">
									PR {prAuc.toFixed(3)}
								</span>
							)}
						</button>
					);
				})}
			</div>

			{/* Panel 1: ROC & PR */}
			<div
				role="tabpanel"
				id="cmp-chart-panel-rocpr"
				aria-labelledby="cmp-chart-tab-rocpr"
				hidden={activeTab !== 'rocpr'}
			>
				<div className="p-4 grid grid-cols-1 xl:grid-cols-2 gap-4">
					<div className="rounded-xl border border-dark-800 bg-dark-950 p-3.5 min-w-0 space-y-2">
						<div className="flex items-center justify-between gap-2">
							<h3 className="text-xs font-semibold text-slate-200">Đường cong ROC</h3>
							<div className="inline-flex rounded-md bg-dark-900 border border-dark-700 p-0.5 text-xs">
								<button
									type="button"
									onClick={() => setRocZoom('full')}
									className={`px-2 py-0.5 rounded transition cursor-pointer ${
										rocZoom === 'full'
											? 'bg-dark-800 text-slate-100 font-semibold'
											: 'text-slate-400 hover:text-slate-200'
									}`}
								>
									Toàn bộ [0–1]
								</button>
								<button
									type="button"
									onClick={() => setRocZoom('low')}
									className={`px-2 py-0.5 rounded transition cursor-pointer ${
										rocZoom === 'low'
											? 'bg-dark-800 text-slate-100 font-semibold'
											: 'text-slate-400 hover:text-slate-200'
									}`}
								>
									FPR thấp [0–10%]
								</button>
							</div>
						</div>
						<InteractiveLineChart
							series={rocSeries}
							xLabel="Tỷ lệ dương tính giả (FPR)"
							yLabel="Tỷ lệ dương tính thật (TPR)"
							xShortLabel="FPR"
							xMax={rocZoom === 'low' ? 0.1 : 1}
							yMax={1}
							diagRef
							emptyText="Chưa có dữ liệu đường cong ROC."
						/>
					</div>

					<div className="rounded-xl border border-dark-800 bg-dark-950 p-3.5 min-w-0 space-y-2">
						<div className="flex items-center justify-between gap-2">
							<h3 className="text-xs font-semibold text-slate-200">
								Đường cong PR (Cấp giao dịch)
							</h3>
							{prevalenceBaseline !== null && (
								<span className="text-xs text-slate-400 font-mono tabular-nums">
									Đường nền: {(prevalenceBaseline * 100).toFixed(2)}%
								</span>
							)}
						</div>
						<InteractiveLineChart
							series={prSeries}
							xLabel="Recall (Độ bao phủ)"
							yLabel="Precision (Độ chính xác)"
							xShortLabel="Recall"
							xMax={1}
							yMax={1}
							hRef={prevalenceBaseline}
							emptyText="Chưa có dữ liệu đường cong PR."
						/>
					</div>
				</div>
			</div>

			{/* Panel 2: Card-level PR */}
			<div
				role="tabpanel"
				id="cmp-chart-panel-cardpr"
				aria-labelledby="cmp-chart-tab-cardpr"
				hidden={activeTab !== 'cardpr'}
			>
				<div className="p-4">
					<div className="rounded-xl border border-dark-800 bg-dark-950 p-3.5 space-y-2 max-w-4xl">
						<div className="flex flex-wrap items-center justify-between gap-2">
							<h3 className="text-xs font-semibold text-slate-200">
								Đường cong Precision–Recall cấp thẻ
							</h3>
							<span className="text-xs text-slate-400">
								Đánh giá khả năng bắt thẻ gian lận trước khi phát sinh thêm giao dịch
							</span>
						</div>
						<InteractiveLineChart
							series={cardPrSeries}
							xLabel="Recall theo thẻ"
							yLabel="Precision theo thẻ"
							xShortLabel="Recall thẻ"
							width={720}
							height={310}
							emptyText="Chưa có dữ liệu đường cong PR theo thẻ ở các lượt chạy đã chọn."
						/>
					</div>
				</div>
			</div>

			{/* Panel 3: Top-K */}
			<div
				role="tabpanel"
				id="cmp-chart-panel-topk"
				aria-labelledby="cmp-chart-tab-topk"
				hidden={activeTab !== 'topk'}
			>
				<div className="p-4 grid grid-cols-1 xl:grid-cols-2 gap-4">
					<div className="rounded-xl border border-dark-800 bg-dark-950 p-3.5 min-w-0 space-y-2">
						<h3 className="text-xs font-semibold text-slate-200">
							Precision@K (Cảnh báo giao dịch)
						</h3>
						<InteractiveGroupedBarChart
							series={pAtKSeries}
							buckets={kBuckets}
							yLabel="Precision@K"
							emptyText="Chưa có dữ liệu Precision@K cho các lượt chạy đã chọn."
						/>
					</div>
					<div className="rounded-xl border border-dark-800 bg-dark-950 p-3.5 min-w-0 space-y-2">
						<h3 className="text-xs font-semibold text-slate-200">
							Card Precision@K (Cảnh báo cấp thẻ)
						</h3>
						<InteractiveGroupedBarChart
							series={cpAtKSeries}
							buckets={kBuckets}
							yLabel="Card Precision@K"
							emptyText="Chưa có dữ liệu Card Precision@K cho các lượt chạy đã chọn."
						/>
					</div>
				</div>
			</div>

			{/* Panel 4: Tradeoff Pareto */}
			<div
				role="tabpanel"
				id="cmp-chart-panel-tradeoff"
				aria-labelledby="cmp-chart-tab-tradeoff"
				hidden={activeTab !== 'tradeoff'}
			>
				<div className="p-4">
					<div className="rounded-xl border border-dark-800 bg-dark-950 p-3.5 space-y-2 max-w-4xl">
						<div className="flex flex-wrap items-center justify-between gap-2">
							<h3 className="text-xs font-semibold text-slate-200">
								PR-AUC so với thời gian huấn luyện (đường biên Pareto nét đứt)
							</h3>
							<span className="text-xs text-slate-400">
								Kích thước điểm tỉ lệ với Recall @ FPR ≤ 1%
							</span>
						</div>
						<InteractiveTradeoffScatter points={tradeoffPoints} />
					</div>
				</div>
			</div>
		</div>
	);
};
