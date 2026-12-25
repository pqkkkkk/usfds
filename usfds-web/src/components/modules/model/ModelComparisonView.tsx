import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AlertTriangle, ArrowLeft, GitCompare, Plus, X } from 'lucide-react';
import { useModelComparison } from '@/hooks/useModelComparison';
import { useProject } from '@/hooks/useProjects';
import { useTheme } from '@/hooks/useTheme';
import { resolveRunMetricsAtThreshold } from '@/utils/comparisonExport';
import { PageHeader } from '../../layout/PageHeader';
import { ComparisonChartsPanel } from './comparison/ComparisonChartsPanel';
import { ComparisonConfigDiff } from './comparison/ComparisonConfigDiff';
import { ComparisonKpiTable } from './comparison/ComparisonKpiTable';
import { getComparisonSeriesColor } from './comparison/InteractiveCurveSvg';

export const ModelComparisonView: React.FC = () => {
	const navigate = useNavigate();
	const { currentProject } = useProject();
	const { isLight } = useTheme();
	const projectId = currentProject?.project_id;

	const {
		runIds,
		runs,
		sameDatasetArtifact,
		artifactsSummary,
		availableCompletedRuns,
		baselineRunId,
		setBaselineRunId,
		thresholdMode,
		setThresholdMode,
		sharedThreshold,
		setSharedThreshold,
		onlyDiff,
		setOnlyDiff,
		isLoading,
		errorMsg,
		addRunId,
		removeRunId,
	} = useModelComparison(projectId);

	const [runToAdd, setRunToAdd] = useState<string>('');
	const [sameDatasetOnly, setSameDatasetOnly] = useState<boolean>(false);

	const sharedArtifactId = useMemo(() => {
		const ids = Array.from(
			new Set(runs.map((r) => r.dataset_artifact_id).filter((id): id is string => Boolean(id)))
		);
		return ids.length === 1 ? ids[0] : null;
	}, [runs]);

	const unaddedCompletedRuns = useMemo(
		() =>
			availableCompletedRuns.filter((r) => {
				if (runIds.includes(r.run_id)) {
					return false;
				}
				if (sameDatasetOnly && sharedArtifactId) {
					return r.dataset_artifact_id === sharedArtifactId;
				}
				return true;
			}),
		[availableCompletedRuns, runIds, sameDatasetOnly, sharedArtifactId]
	);

	const runColorMap = useMemo(() => {
		const map: Record<string, string> = {};
		runs.forEach((run, idx) => {
			map[run.run_id] = getComparisonSeriesColor(idx, isLight);
		});
		return map;
	}, [runs, isLight]);

	const winnerCards = useMemo(() => {
		if (runs.length < 2) {
			return [];
		}
		const resolved = runs.map((run) => ({
			run,
			metrics: resolveRunMetricsAtThreshold(run, thresholdMode, sharedThreshold),
		}));

		const pickBest = (
			getter: (item: (typeof resolved)[number]) => number | null,
			lowerIsBetter = false
		) => {
			const valid = resolved.filter((item) => {
				const v = getter(item);
				return typeof v === 'number' && Number.isFinite(v);
			});
			if (valid.length === 0) {
				return null;
			}
			return valid.reduce((best, cur) => {
				const bv = getter(best) as number;
				const cv = getter(cur) as number;
				return lowerIsBetter ? (cv < bv ? cur : best) : cv > bv ? cur : best;
			}, valid[0]);
		};

		const bestPr = pickBest((x) => x.metrics.pr_auc);
		const bestRec1 = pickBest((x) => x.metrics.recall_at_fpr_1);
		const bestCp100 = pickBest((x) => x.metrics.cp_at_100);
		const fastest = pickBest((x) => x.metrics.duration_seconds, true);

		return [
			{
				title: 'PR-AUC cao nhất',
				value: bestPr?.metrics.pr_auc != null ? bestPr.metrics.pr_auc.toFixed(4) : '—',
				runName: bestPr?.run.run_name || '—',
				sub:
					bestPr?.metrics.roc_auc != null
						? `ROC-AUC ${bestPr.metrics.roc_auc.toFixed(4)}`
						: 'Chưa có ROC-AUC',
			},
			{
				title: 'Recall @ FPR ≤ 1%',
				value:
					bestRec1?.metrics.recall_at_fpr_1 != null
						? `${(bestRec1.metrics.recall_at_fpr_1 * 100).toFixed(1)}%`
						: '—',
				runName: bestRec1?.run.run_name || '—',
				sub:
					bestRec1?.metrics.recall_at_fpr_5 != null
						? `FPR ≤ 5%: ${(bestRec1.metrics.recall_at_fpr_5 * 100).toFixed(1)}%`
						: 'Từ đường cong ROC',
			},
			{
				title: 'Card Precision@100',
				value:
					bestCp100?.metrics.cp_at_100 != null
						? `${(bestCp100.metrics.cp_at_100 * 100).toFixed(1)}%`
						: '—',
				runName: bestCp100?.run.run_name || '—',
				sub:
					bestCp100?.metrics.precision_at_100 != null
						? `P@100: ${(bestCp100.metrics.precision_at_100 * 100).toFixed(1)}%`
						: 'Chưa có dữ liệu Top-100',
			},
			{
				title: 'Huấn luyện nhanh nhất',
				value:
					fastest?.metrics.duration_seconds != null
						? `${Math.round(fastest.metrics.duration_seconds)} giây`
						: '—',
				runName: fastest?.run.run_name || '—',
				sub:
					fastest?.metrics.pr_auc != null
						? `PR-AUC ${fastest.metrics.pr_auc.toFixed(4)}`
						: '—',
			},
		];
	}, [runs, thresholdMode, sharedThreshold]);

	return (
		<div className="flex-1 flex flex-col h-full overflow-hidden bg-dark-950">
			<PageHeader
				title="So sánh đa mô hình"
				subtitle="Đối chiếu chỉ số hiệu năng, đường cong ROC/PR/Top-K, khác biệt cấu hình và xuất bảng báo cáo"
				badge="Đánh giá mô hình"
				badgeColor="blue"
				breadcrumbs={[
					{ label: currentProject?.project_name || 'Dự án' },
					{ label: 'Quản lý mô hình', href: '/models' },
					{ label: 'So sánh đa mô hình' },
				]}
				actions={
					<button
						type="button"
						onClick={() => navigate('/models')}
						className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-slate-300 text-xs font-medium transition flex items-center gap-1.5 cursor-pointer"
					>
						<ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
						<span>Trung tâm mô hình</span>
					</button>
				}
			/>

			<div className="flex-1 overflow-y-auto p-5 space-y-4">
				{/* Selected runs bar (2..8 runs) */}
				<div className="bg-dark-900 border border-dark-800 rounded-xl p-3.5 flex flex-wrap items-center justify-between gap-3">
					<div className="flex flex-wrap items-center gap-2 min-w-0">
						<span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-400 shrink-0">
							<GitCompare className="w-3.5 h-3.5 text-brand-400" />
							<span>Đang so sánh ({runIds.length}/8)</span>
						</span>
						{runIds.map((rid, idx) => {
							const matched =
								runs.find((r) => r.run_id === rid) ||
								availableCompletedRuns.find((r) => r.run_id === rid);
							const label = matched?.run_name || `${rid.slice(0, 8)}...`;
							const prAuc = matched?.custom_metrics?.pr_auc;
							const dotColor = runColorMap[rid] || getComparisonSeriesColor(idx, isLight);
							return (
								<span
									key={rid}
									className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-dark-850 border border-dark-700 text-xs text-slate-100"
								>
									<span
										className="w-2.5 h-2.5 rounded-full shrink-0"
										style={{ backgroundColor: dotColor }}
									/>
									<span className="font-medium max-w-[180px] truncate">{label}</span>
									{typeof prAuc === 'number' && Number.isFinite(prAuc) && (
										<span className="font-mono tabular-nums text-slate-400">
											{prAuc.toFixed(3)}
										</span>
									)}
									{runIds.length > 2 && (
										<button
											type="button"
											onClick={() => removeRunId(rid)}
											aria-label={`Bỏ ${label}`}
											className="text-slate-400 hover:text-rose-400 transition ml-0.5 cursor-pointer"
										>
											<X className="w-3.5 h-3.5" />
										</button>
									)}
								</span>
							);
						})}
					</div>

					{runIds.length < 8 && availableCompletedRuns.length > runIds.length && (
						<div className="flex flex-wrap items-center gap-2 shrink-0">
							{sharedArtifactId && (
								<label className="inline-flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer select-none">
									<input
										type="checkbox"
										checked={sameDatasetOnly}
										onChange={(e) => setSameDatasetOnly(e.target.checked)}
										className="rounded border-dark-700 bg-dark-950 text-brand-500"
									/>
									<span>Chỉ hiện cùng tập dữ liệu</span>
								</label>
							)}
							<select
								value={runToAdd}
								onChange={(e) => setRunToAdd(e.target.value)}
								aria-label="Chọn lượt chạy hoàn tất để thêm vào so sánh"
								className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none max-w-[260px]"
							>
								<option value="">+ Thêm lượt chạy...</option>
								{unaddedCompletedRuns.map((r) => {
									const pr = r.custom_metrics?.pr_auc;
									const prText =
										typeof pr === 'number' && Number.isFinite(pr)
											? ` · PR-AUC ${pr.toFixed(3)}`
											: '';
									return (
										<option key={r.run_id} value={r.run_id}>
											{`${r.run_name}${prText}`}
										</option>
									);
								})}
							</select>
							<button
								type="button"
								disabled={!runToAdd}
								onClick={() => {
									if (runToAdd) {
										addRunId(runToAdd);
										setRunToAdd('');
									}
								}}
								className="px-3 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-white text-xs font-semibold transition flex items-center gap-1 cursor-pointer"
							>
								<Plus className="w-3.5 h-3.5" />
								<span>Thêm</span>
							</button>
						</div>
					)}
				</div>

				{runIds.length < 2 ? (
					<div className="p-8 rounded-xl bg-dark-900 border border-dark-800 text-center space-y-2">
						<p className="text-sm font-semibold text-slate-200">
							Cần chọn ít nhất 2 lượt huấn luyện COMPLETED để so sánh.
						</p>
						<p className="text-xs text-slate-400">
							Hãy thêm lượt chạy từ danh sách phía trên hoặc chọn nhiều lượt chạy từ Trung tâm mô hình.
						</p>
					</div>
				) : errorMsg ? (
					<div
						role="alert"
						className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300"
					>
						{errorMsg}
					</div>
				) : isLoading ? (
					<div className="p-8 rounded-xl bg-dark-900 border border-dark-800 text-center text-xs text-slate-400">
						Đang tải dữ liệu so sánh mô hình...
					</div>
				) : (
					<>
						{!sameDatasetArtifact && runs.length >= 2 && (
							<div className="p-3.5 rounded-xl bg-amber-500/10 border border-amber-500/30 flex items-start gap-2.5 text-xs text-amber-200">
								<AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
								<div>
									<span className="font-semibold">
										Cảnh báo: Các mô hình được đánh giá trên tập dữ liệu khác nhau.
									</span>{' '}
									<span className="text-amber-300/90">
										Kết quả đối chiếu chỉ mang tính tham khảo do phiên bản dữ liệu đầu vào không đồng nhất.
									</span>
								</div>
							</div>
						)}

						{/* 4-Card Winner Summary Strip */}
						{winnerCards.length > 0 && (
							<div
								className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3"
								aria-label="Tóm tắt mô hình dẫn đầu"
							>
								{winnerCards.map((card) => (
									<div
										key={card.title}
										className="bg-dark-900 border border-dark-800 rounded-xl p-3.5 min-w-0"
									>
										<div className="text-xs font-medium text-slate-400 mb-1">
											{card.title}
										</div>
										<div className="flex items-baseline justify-between gap-2">
											<span className="text-lg font-bold font-mono tabular-nums text-slate-100">
												{card.value}
											</span>
											<span
												className="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-400 text-xs font-medium truncate max-w-[140px]"
												title={card.runName}
											>
												{card.runName}
											</span>
										</div>
										<div className="text-xs text-slate-400 mt-1 font-mono tabular-nums">
											{card.sub}
										</div>
									</div>
								))}
							</div>
						)}

						<ComparisonKpiTable
							runs={runs}
							runColorMap={runColorMap}
							sameDatasetArtifact={sameDatasetArtifact}
							baselineRunId={baselineRunId}
							onChangeBaseline={setBaselineRunId}
							thresholdMode={thresholdMode}
							onChangeThresholdMode={setThresholdMode}
							sharedThreshold={sharedThreshold}
							onChangeSharedThreshold={setSharedThreshold}
						/>

						<ComparisonChartsPanel runs={runs} runColorMap={runColorMap} />

						<ComparisonConfigDiff
							runs={runs}
							artifactsSummary={artifactsSummary}
							onlyDiff={onlyDiff}
							onChangeOnlyDiff={setOnlyDiff}
						/>
					</>
				)}
			</div>
		</div>
	);
};
