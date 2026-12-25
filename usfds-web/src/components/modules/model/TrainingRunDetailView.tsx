import React, { useCallback, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import {
	ArrowLeft,
	XCircle,
	Rocket,
	Sliders,
	Activity,
	BarChart3,
	ShieldCheck,
	AlertTriangle,
	RotateCcw,
	Loader2,
	FileCode2,
	GitCompare,
	Star,
	X,
	ChevronRight,
} from 'lucide-react';
import { useTrainingRunDetail } from '../../../hooks/useTrainingRunDetail';
import { useProject } from '../../../hooks/useProjects';
import { useTheme } from '../../../hooks/useTheme';
import { useActorContext } from '@/hooks/useActorContext';
import { formatModelVersion } from '@/utils/formatters';
import { findGridPointAtMaxFpr, interpolateRocRecallAtFpr } from '@/utils/comparisonExport';
import { PageHeader } from '../../layout/PageHeader';
import { OwnerBadge } from '../../common/OwnerBadge';
import type { ThresholdGridPoint, TrainingRunResponse } from '../../../types/model';
import { ActivateModelModal } from './ActivateModelModal';
import { ModelLineagePanel } from './ModelLineagePanel';
import { InteractiveLineChart } from './comparison/InteractiveCurveSvg';

function interpolateCardPrecision(
	curve: { recall?: number[]; precision?: number[] } | null | undefined,
	targetRecall: number
): number | null {
	const recalls = curve?.recall;
	const precs = curve?.precision;
	if (!Array.isArray(recalls) || !Array.isArray(precs) || recalls.length < 2 || recalls.length !== precs.length) {
		return null;
	}
	const pairs = recalls
		.map((r, i) => ({ r: Number(r), p: Number(precs[i]) }))
		.filter((pt) => Number.isFinite(pt.r) && Number.isFinite(pt.p))
		.sort((a, b) => a.r - b.r);
	if (pairs.length < 2) {
		return null;
	}
	if (targetRecall <= pairs[0].r) {
		return pairs[0].p;
	}
	const last = pairs[pairs.length - 1];
	if (targetRecall >= last.r) {
		return last.p;
	}
	for (let i = 1; i < pairs.length; i++) {
		if (pairs[i].r >= targetRecall) {
			const left = pairs[i - 1];
			const right = pairs[i];
			const span = right.r - left.r;
			const ratio = span > 0 ? (targetRecall - left.r) / span : 0;
			return left.p + (right.p - left.p) * ratio;
		}
	}
	return last.p;
}

export const TrainingRunDetailView: React.FC = () => {
	const { runId } = useParams<{ runId: string }>();
	const navigate = useNavigate();
	const { currentProject, isLoading: isProjectLoading } = useProject();
	const { chartTokens } = useTheme();
	const { features, canAccessRecord } = useActorContext(currentProject?.project_id);
	const canCreateTraining = features.createTraining.allowed;

	const [selectedThreshold, setSelectedThreshold] = useState<number>(0.5);
	const [cmDisplayMode, setCmDisplayMode] = useState<'count' | 'percent'>('count');
	const [isActivateModalOpen, setIsActivateModalOpen] = useState<boolean>(false);
	const [isCompareModalOpen, setIsCompareModalOpen] = useState<boolean>(false);
	const [comparableRuns, setComparableRuns] = useState<TrainingRunResponse[]>([]);
	const [selectedPeerRunIds, setSelectedPeerRunIds] = useState<string[]>([]);
	const [isLoadingComparable, setIsLoadingComparable] = useState<boolean>(false);
	const [comparableError, setComparableError] = useState<string | null>(null);
	const compareModalReqRef = useRef<number>(0);

	const handleInitialThreshold = useCallback((threshold: number) => {
		setSelectedThreshold(threshold);
	}, []);

	const { run, model, version, setVersion, isLoading, errorMsg, loadComparableRuns } =
		useTrainingRunDetail({
			runId,
			projectId: currentProject?.project_id,
			onInitialThreshold: handleInitialThreshold,
		});

	const handleOpenCompareModal = async () => {
		const reqId = ++compareModalReqRef.current;
		setIsCompareModalOpen(true);
		setSelectedPeerRunIds([]);
		setComparableError(null);
		setIsLoadingComparable(true);
		try {
			const peers = await loadComparableRuns();
			if (reqId === compareModalReqRef.current) {
				setComparableRuns(peers);
			}
		} catch (err: unknown) {
			if (reqId === compareModalReqRef.current) {
				const msg =
					err instanceof Error
						? err.message
						: 'Không thể tải danh sách lượt huấn luyện để so sánh.';
				setComparableError(msg);
			}
		} finally {
			if (reqId === compareModalReqRef.current) {
				setIsLoadingComparable(false);
			}
		}
	};

	const togglePeerRun = (peerId: string) => {
		setSelectedPeerRunIds((prev) => {
			if (prev.includes(peerId)) {
				return prev.filter((id) => id !== peerId);
			}
			if (prev.length >= 7) {
				return prev;
			}
			return [...prev, peerId];
		});
	};
	const canDeployModel = canAccessRecord('deployModel', version?.user_id ?? run?.user_id);

	const customMetrics = useMemo(() => run?.custom_metrics ?? {}, [run]);
	const thresholdGrid: ThresholdGridPoint[] = useMemo(
		() => customMetrics.threshold_tuning_grid ?? [],
		[customMetrics]
	);
	const recommendedThresholds = customMetrics.recommended_thresholds || {};

	const activePoint: ThresholdGridPoint = useMemo(() => {
		if (thresholdGrid.length > 0) {
			let closest = thresholdGrid[0];
			let minDiff = Math.abs(closest.threshold - selectedThreshold);
			for (const pt of thresholdGrid) {
				const diff = Math.abs(pt.threshold - selectedThreshold);
				if (diff < minDiff) {
					minDiff = diff;
					closest = pt;
				}
			}
			return closest;
		}
		const cm = customMetrics.confusion_matrix || { tp: 0, fp: 0, tn: 0, fn: 0 };
		return {
			threshold: selectedThreshold,
			precision: run?.precision_score ?? customMetrics.precision ?? 0,
			recall: run?.recall_score ?? customMetrics.recall ?? 0,
			f1_score: run?.f1_score ?? customMetrics.f1_score ?? 0,
			f2_score: customMetrics.f2_score ?? 0,
			accuracy: run?.accuracy ?? customMetrics.accuracy ?? 0,
			mcc: customMetrics.mcc,
			tp: cm.tp,
			fp: cm.fp,
			tn: cm.tn,
			fn: cm.fn,
		};
	}, [thresholdGrid, selectedThreshold, customMetrics, run]);

	const fprAtThreshold = useMemo(() => {
		const totalLegit = activePoint.fp + activePoint.tn;
		return totalLegit > 0 ? activePoint.fp / totalLegit : 0;
	}, [activePoint]);

	const recallAtFpr1 = useMemo(
		() => interpolateRocRecallAtFpr(customMetrics.roc_curve, 0.01),
		[customMetrics.roc_curve]
	);

	const fpr1PresetPoint = useMemo(
		() => findGridPointAtMaxFpr(thresholdGrid, 0.01),
		[thresholdGrid]
	);

	const prevalenceBaseline = useMemo(() => {
		const total = activePoint.tp + activePoint.fp + activePoint.fn + activePoint.tn;
		return total > 0 ? (activePoint.tp + activePoint.fn) / total : null;
	}, [activePoint]);

	if (isLoading || (isProjectLoading && !currentProject)) {
		return (
			<div className="flex-1 flex items-center justify-center bg-dark-950 text-xs text-slate-400 gap-2.5">
				<Loader2 className="w-4 h-4 animate-spin text-brand-400" />
				<span>Đang tải kết quả huấn luyện mô hình...</span>
			</div>
		);
	}

	if (errorMsg || !run) {
		return (
			<div className="flex-1 p-6 bg-dark-950">
				<div className="max-w-xl mx-auto p-6 rounded-xl bg-dark-900 border border-rose-500/30 text-center space-y-3">
					<XCircle className="w-8 h-8 text-rose-400 mx-auto" />
					<h2 className="text-sm font-bold text-slate-100">Không thể tải kết quả huấn luyện</h2>
					<p className="text-xs text-rose-300">{errorMsg}</p>
					<button
						type="button"
						onClick={() => navigate('/models')}
						className="px-4 py-2 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-200 cursor-pointer"
					>
						Quay lại trung tâm mô hình
					</button>
				</div>
			</div>
		);
	}

	const isFailed = run.status === 'FAILED';
	const rocCurve = customMetrics.roc_curve;
	const prCurve = customMetrics.pr_curve;
	const prCurveCard = customMetrics.pr_curve_card;
	const cardMetricsMeta = customMetrics.card_metrics_meta;
	const precisionAtK = customMetrics.precision_at_k || {};
	const cardPrecisionAtK = customMetrics.card_precision_at_k || {};
	const cardCount = cardMetricsMeta?.unique_cards ?? cardMetricsMeta?.n_cards;
	const dayCount =
		cardMetricsMeta?.n_days ??
		cardMetricsMeta?.days_evaluated ??
		cardPrecisionAtK?.['100']?.days_evaluated ??
		precisionAtK?.['100']?.days_evaluated;
	const kBuckets = ['50', '100', '200', '500'];

	const actualLegitTotal = activePoint.tn + activePoint.fp;
	const actualFraudTotal = activePoint.fn + activePoint.tp;
	const modelLabel = model?.display_name || model?.model_name || run.model_id || '—';
	const markerLabel = `@${activePoint.threshold.toFixed(2)}`;

	const rocSeries =
		rocCurve?.fpr?.length && rocCurve?.tpr?.length
			? [
					{
						id: 'roc',
						label: modelLabel,
						color: chartTokens.primary,
						points: rocCurve.fpr.map((x, idx) => ({ x, y: rocCurve.tpr[idx] ?? 0 })),
					},
			  ]
			: [];

	const prSeries =
		prCurve?.recall?.length && prCurve?.precision?.length
			? [
					{
						id: 'pr',
						label: modelLabel,
						color: chartTokens.success,
						points: prCurve.recall.map((x, idx) => ({ x, y: prCurve.precision[idx] ?? 0 })),
					},
			  ]
			: [];

	const prCardSeries =
		prCurveCard?.recall?.length && prCurveCard?.precision?.length
			? [
					{
						id: 'pr-card',
						label: modelLabel,
						color: chartTokens.warning,
						points: prCurveCard.recall.map((x, idx) => ({
							x,
							y: prCurveCard.precision[idx] ?? 0,
						})),
					},
			  ]
			: [];

	const cardMarkerY = interpolateCardPrecision(prCurveCard, activePoint.recall);

	return (
		<div className="flex-1 flex flex-col h-full overflow-hidden bg-dark-950">
			<PageHeader
				title={run.run_name}
				subtitle={`Mô hình: ${modelLabel}${typeof run.duration_seconds === 'number' ? ` • Thời lượng: ${run.duration_seconds}s` : ''}${run.dataset_artifact_id ? ` • Dữ liệu: ${run.dataset_artifact_id.slice(0, 8)}...` : ''}`}
				badge={version ? `${formatModelVersion(version.semver)} • ${version.status}` : run.status}
				badgeColor={run.status === 'COMPLETED' ? 'green' : 'amber'}
				breadcrumbs={[
					{ label: currentProject?.project_name || 'Dự án' },
					{ label: 'Quản lý mô hình', href: '/models' },
					{ label: run.run_name },
				]}
				actions={
					<div className="flex flex-wrap items-center gap-2">
						<OwnerBadge
							owner={version?.owner ?? run.owner}
							userId={version?.user_id ?? run.user_id}
							className="px-2.5 py-1 rounded-lg bg-dark-900 border border-dark-700"
						/>
						<button
							type="button"
							onClick={() => navigate('/models')}
							className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-slate-300 text-xs font-medium transition flex items-center gap-1.5 cursor-pointer"
						>
							<ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
							<span>Trung tâm mô hình</span>
						</button>
						{run.status === 'COMPLETED' && (
							<button
								type="button"
								onClick={() => void handleOpenCompareModal()}
								className="px-3 py-1.5 rounded-lg bg-brand-500/15 hover:bg-brand-500/25 border border-brand-500/30 text-xs font-medium text-brand-400 transition flex items-center gap-1.5 cursor-pointer"
							>
								<GitCompare className="w-3.5 h-3.5" />
								<span>So sánh với mô hình khác</span>
							</button>
						)}
						{canCreateTraining && (
							<button
								type="button"
								onClick={() =>
									navigate(
										`/models/train?modelId=${run.model_id || ''}&artifactId=${run.dataset_artifact_id || ''}&cloneFromRunId=${run.run_id}`
									)
								}
								className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-200 transition flex items-center gap-1.5 cursor-pointer"
							>
								<RotateCcw className="w-3.5 h-3.5 text-slate-400" />
								<span>Huấn luyện lại / Clone</span>
							</button>
						)}
						{version && !isFailed && canDeployModel && (
							<button
								type="button"
								onClick={() => setIsActivateModalOpen(true)}
								className="px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold transition flex items-center gap-1.5 cursor-pointer"
							>
								<Rocket className="w-3.5 h-3.5" />
								<span>
									{version.status === 'APPROVED'
										? `Cập nhật ngưỡng hoạt động (${activePoint.threshold.toFixed(2)})`
										: `Kích hoạt mô hình @ ${activePoint.threshold.toFixed(2)}`}
								</span>
							</button>
						)}
					</div>
				}
			/>

			<div className="flex-1 overflow-y-auto p-5 space-y-5">
				{(run.compute_target || run.compute_metadata || run.external_job_id) && (
					<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800 flex flex-wrap items-center justify-between gap-3 text-xs">
						<div className="flex flex-wrap items-center gap-2.5">
							<span className="font-semibold text-slate-400">Môi trường thực thi:</span>
							<span className="px-2 py-0.5 rounded-md bg-brand-500/15 border border-brand-500/30 font-mono text-brand-400 font-semibold">
								{run.compute_target || 'local'}
								{run.compute_metadata?.resource_tier
									? ` (${String(run.compute_metadata.resource_tier).toUpperCase()})`
									: ''}
							</span>
							{run.compute_metadata?.selection_reason && (
								<span className="text-slate-300">
									{run.compute_metadata.selection_reason}
								</span>
							)}
						</div>
						{run.external_job_id && (
							<div className="flex items-center gap-1.5 text-xs text-slate-400">
								<span>Mã tác vụ ngoài:</span>
								<span className="font-mono text-slate-200">{run.external_job_id}</span>
							</div>
						)}
					</div>
				)}

				{isFailed ? (
					<div className="bg-dark-900 border border-rose-500/30 rounded-xl p-5 space-y-4">
						<div className="flex items-center gap-2.5 text-rose-400">
							<AlertTriangle className="w-5 h-5" />
							<h2 className="text-sm font-bold">
								Nhật ký lỗi thực thi — Quá trình huấn luyện thất bại
							</h2>
						</div>
						<pre className="p-4 rounded-xl bg-dark-950 border border-dark-800 text-xs font-mono text-rose-300 whitespace-pre-wrap overflow-x-auto">
							{run.error_message || 'Không có nhật ký lỗi chi tiết.'}
						</pre>
						{canCreateTraining && (
							<div className="flex justify-end">
								<button
									type="button"
									onClick={() =>
										navigate(
											`/models/train?modelId=${run.model_id || ''}&artifactId=${run.dataset_artifact_id || ''}&cloneFromRunId=${run.run_id}`
										)
									}
									className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-semibold transition flex items-center gap-2 cursor-pointer"
								>
									<RotateCcw className="w-3.5 h-3.5" />
									<span>Thử lại trong trình huấn luyện</span>
								</button>
							</div>
						)}
					</div>
				) : (
					<>
						{/* 1. Core Performance KPIs */}
						<div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs font-medium text-slate-400">PR-AUC</div>
								<div className="text-lg font-bold font-mono tabular-nums text-amber-400 mt-1">
									{typeof customMetrics.pr_auc === 'number'
										? customMetrics.pr_auc.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs font-medium text-slate-400">ROC-AUC</div>
								<div className="text-lg font-bold font-mono tabular-nums text-brand-400 mt-1">
									{typeof customMetrics.roc_auc === 'number'
										? customMetrics.roc_auc.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs font-medium text-slate-400">AUC-PR Thẻ</div>
								<div className="text-lg font-bold font-mono tabular-nums text-purple-400 mt-1">
									{typeof customMetrics.auc_pr_card === 'number'
										? customMetrics.auc_pr_card.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs font-medium text-slate-400">Recall @ FPR 1%</div>
								<div className="text-lg font-bold font-mono tabular-nums text-emerald-400 mt-1">
									{recallAtFpr1 !== null
										? `${(recallAtFpr1 * 100).toFixed(1)}%`
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs font-medium text-slate-400">Best MCC</div>
								<div className="text-lg font-bold font-mono tabular-nums text-emerald-400 mt-1">
									{typeof customMetrics.best_mcc === 'number'
										? customMetrics.best_mcc.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs font-medium text-slate-400">P@0.2-R</div>
								<div className="text-lg font-bold font-mono tabular-nums text-slate-100 mt-1">
									{typeof customMetrics.precision_at_0_2_recall === 'number'
										? customMetrics.precision_at_0_2_recall.toFixed(4)
										: '—'}
								</div>
							</div>
						</div>

						{/* Secondary metrics strip */}
						<div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
							<div className="p-3 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs text-slate-400">F1 (mặc định)</div>
								<div className="text-sm font-bold font-mono tabular-nums text-slate-100 mt-0.5">
									{typeof run.f1_score === 'number' ? run.f1_score.toFixed(4) : '—'}
								</div>
							</div>
							<div className="p-3 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs text-slate-400">CP@100 (Thẻ)</div>
								<div className="text-sm font-bold font-mono tabular-nums text-emerald-400 mt-0.5">
									{typeof customMetrics.cp_at_100 === 'number'
										? customMetrics.cp_at_100.toFixed(4)
										: '—'}
								</div>
							</div>
							<div className="p-3 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs text-slate-400">P@100 (Giao dịch)</div>
								<div className="text-sm font-bold font-mono tabular-nums text-brand-400 mt-0.5">
									{typeof customMetrics.precision_at_100 === 'number'
										? customMetrics.precision_at_100.toFixed(4)
										: '—'}
								</div>
							</div>
							<div className="p-3 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs text-slate-400">Precision (mặc định)</div>
								<div className="text-sm font-bold font-mono tabular-nums text-slate-100 mt-0.5">
									{typeof run.precision_score === 'number'
										? run.precision_score.toFixed(4)
										: '—'}
								</div>
							</div>
							<div className="p-3 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-xs text-slate-400">Recall (mặc định)</div>
								<div className="text-sm font-bold font-mono tabular-nums text-slate-100 mt-0.5">
									{typeof run.recall_score === 'number'
										? run.recall_score.toFixed(4)
										: '—'}
								</div>
							</div>
						</div>

						{/* 2. Interactive Threshold Simulator & 2x2 Confusion Matrix */}
						<div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
							<div className="lg:col-span-6 bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-4">
								<div className="flex items-center justify-between border-b border-dark-800 pb-2.5">
									<div className="flex items-center gap-2">
										<Sliders className="w-4 h-4 text-amber-400" />
										<h2 className="text-sm font-semibold text-slate-100">
											Mô phỏng ngưỡng phân loại
										</h2>
									</div>
									<span className="px-2.5 py-0.5 rounded-md font-mono tabular-nums text-xs font-bold bg-amber-500/15 text-amber-400">
										Ngưỡng = {activePoint.threshold.toFixed(4)}
									</span>
								</div>

								<div className="space-y-1.5">
									<input
										type="range"
										min="0.01"
										max="0.99"
										step="0.01"
										value={selectedThreshold}
										onChange={(e) => setSelectedThreshold(parseFloat(e.target.value))}
										aria-label="Thanh chọn ngưỡng quyết định"
										className="w-full accent-brand-500 cursor-pointer"
									/>
									<div className="flex justify-between text-xs font-mono text-slate-400">
										<span>0.01 — bao phủ cao</span>
										<span>0.50</span>
										<span>0.99 — chính xác cao</span>
									</div>
								</div>

								<div className="flex flex-wrap gap-2">
									{recommendedThresholds.best_f1 && (
										<button
											type="button"
											onClick={() =>
												setSelectedThreshold(recommendedThresholds.best_f1!.threshold)
											}
											className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-mono text-slate-200 transition cursor-pointer"
										>
											<Star className="w-3 h-3 text-amber-400 shrink-0" aria-hidden="true" />
											<span>Best F1 ({recommendedThresholds.best_f1.threshold.toFixed(2)})</span>
										</button>
									)}
									{recommendedThresholds.best_f2 && (
										<button
											type="button"
											onClick={() =>
												setSelectedThreshold(recommendedThresholds.best_f2!.threshold)
											}
											className="px-2.5 py-1 rounded-md bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-mono text-slate-200 transition cursor-pointer"
										>
											Best F2 ({recommendedThresholds.best_f2.threshold.toFixed(2)})
										</button>
									)}
									{recommendedThresholds.best_mcc && (
										<button
											type="button"
											onClick={() =>
												setSelectedThreshold(recommendedThresholds.best_mcc!.threshold)
											}
											className="px-2.5 py-1 rounded-md bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-mono text-slate-200 transition cursor-pointer"
										>
											Best MCC ({recommendedThresholds.best_mcc.threshold.toFixed(2)})
										</button>
									)}
									{fpr1PresetPoint && (
										<button
											type="button"
											onClick={() => setSelectedThreshold(fpr1PresetPoint.threshold)}
											className="px-2.5 py-1 rounded-md bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-mono text-slate-200 transition cursor-pointer"
										>
											FPR ≤ 1% ({fpr1PresetPoint.threshold.toFixed(2)})
										</button>
									)}
								</div>

								<div className="grid grid-cols-3 gap-2.5 pt-2 border-t border-dark-800">
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
										<div className="text-xs text-slate-400">Precision</div>
										<div className="text-sm font-bold font-mono tabular-nums text-slate-100 mt-0.5">
											{activePoint.precision.toFixed(4)}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
										<div className="text-xs text-slate-400">Recall</div>
										<div className="text-sm font-bold font-mono tabular-nums text-emerald-400 mt-0.5">
											{activePoint.recall.toFixed(4)}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
										<div className="text-xs text-slate-400">F1</div>
										<div className="text-sm font-bold font-mono tabular-nums text-brand-400 mt-0.5">
											{activePoint.f1_score.toFixed(4)}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
										<div className="text-xs text-slate-400">F2</div>
										<div className="text-sm font-bold font-mono tabular-nums text-purple-400 mt-0.5">
											{activePoint.f2_score.toFixed(4)}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
										<div className="text-xs text-slate-400">MCC</div>
										<div className="text-sm font-bold font-mono tabular-nums text-amber-400 mt-0.5">
											{typeof activePoint.mcc === 'number' ? activePoint.mcc.toFixed(4) : '—'}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
										<div className="text-xs text-slate-400">FPR</div>
										<div className="text-sm font-bold font-mono tabular-nums text-rose-400 mt-0.5">
											{(fprAtThreshold * 100).toFixed(2)}%
										</div>
									</div>
								</div>
							</div>

							<div className="lg:col-span-6 bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-4">
								<div className="flex items-center justify-between border-b border-dark-800 pb-2.5">
									<h2 className="text-sm font-semibold text-slate-100">
										Ma trận nhầm lẫn @ Ngưỡng {activePoint.threshold.toFixed(2)}
									</h2>
									<div className="inline-flex rounded-md bg-dark-950 p-0.5 border border-dark-700 text-xs">
										<button
											type="button"
											onClick={() => setCmDisplayMode('count')}
											className={`px-2.5 py-1 rounded transition cursor-pointer ${
												cmDisplayMode === 'count'
													? 'bg-dark-800 text-slate-100 font-semibold'
													: 'text-slate-400 hover:text-slate-200'
											}`}
										>
											Số lượng
										</button>
										<button
											type="button"
											onClick={() => setCmDisplayMode('percent')}
											className={`px-2.5 py-1 rounded transition cursor-pointer ${
												cmDisplayMode === 'percent'
													? 'bg-dark-800 text-slate-100 font-semibold'
													: 'text-slate-400 hover:text-slate-200'
											}`}
										>
											Tỷ lệ %
										</button>
									</div>
								</div>

								<div className="grid grid-cols-2 gap-3">
									<div className="p-4 rounded-xl bg-dark-950 border border-dark-800">
										<div className="text-xs text-slate-400 flex items-center justify-between gap-2">
											<span>Âm tính đúng (TN)</span>
										</div>
										<div className="text-xl font-bold font-mono tabular-nums text-slate-100 mt-1.5">
											{cmDisplayMode === 'count'
												? activePoint.tn.toLocaleString()
												: actualLegitTotal > 0
												? `${((activePoint.tn / actualLegitTotal) * 100).toFixed(1)}%`
												: '0.0%'}
										</div>
										<div className="text-xs text-slate-500 mt-1">
											Giao dịch hợp lệ phân loại đúng
										</div>
									</div>

									<div className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/30">
										<div className="text-xs text-amber-300">Báo động nhầm (FP)</div>
										<div className="text-xl font-bold font-mono tabular-nums text-amber-400 mt-1.5">
											{cmDisplayMode === 'count'
												? activePoint.fp.toLocaleString()
												: actualLegitTotal > 0
												? `${((activePoint.fp / actualLegitTotal) * 100).toFixed(1)}%`
												: '0.0%'}
										</div>
										<div className="text-xs text-amber-300/80 mt-1">
											Hợp lệ bị đánh dấu xem xét
										</div>
									</div>

									<div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30">
										<div className="text-xs text-rose-300">Bỏ sót gian lận (FN)</div>
										<div className="text-xl font-bold font-mono tabular-nums text-rose-400 mt-1.5">
											{cmDisplayMode === 'count'
												? activePoint.fn.toLocaleString()
												: actualFraudTotal > 0
												? `${((activePoint.fn / actualFraudTotal) * 100).toFixed(1)}%`
												: '0.0%'}
										</div>
										<div className="text-xs text-rose-300/80 mt-1">
											Gian lận chưa bị phát hiện
										</div>
									</div>

									<div className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/30">
										<div className="text-xs text-emerald-300">Phát hiện đúng (TP)</div>
										<div className="text-xl font-bold font-mono tabular-nums text-emerald-400 mt-1.5">
											{cmDisplayMode === 'count'
												? activePoint.tp.toLocaleString()
												: actualFraudTotal > 0
												? `${((activePoint.tp / actualFraudTotal) * 100).toFixed(1)}%`
												: '0.0%'}
										</div>
										<div className="text-xs text-emerald-300/80 mt-1">
											Bắt đúng giao dịch gian lận
										</div>
									</div>
								</div>
							</div>
						</div>

						{/* 3. Interactive Curves with Live Operating Point Marker */}
						<div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-2 min-w-0">
								<div className="flex items-center justify-between gap-2">
									<span className="text-xs font-semibold text-slate-200 flex items-center gap-1.5">
										<Activity className="w-4 h-4 text-brand-400" />
										<span>Đường cong ROC</span>
									</span>
									<span className="text-xs font-mono tabular-nums text-brand-400 font-bold">
										AUC = {typeof customMetrics.roc_auc === 'number' ? customMetrics.roc_auc.toFixed(4) : '—'}
									</span>
								</div>
								<InteractiveLineChart
									series={rocSeries}
									xLabel="Tỷ lệ dương tính giả (FPR)"
									yLabel="Tỷ lệ dương tính thật (TPR)"
									xShortLabel="FPR"
									width={400}
									height={250}
									diagRef
									marker={
										rocSeries.length > 0
											? { x: fprAtThreshold, y: activePoint.recall, color: chartTokens.primary, label: markerLabel }
											: null
									}
									emptyText="Không có dữ liệu đường cong ROC"
								/>
							</div>

							<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-2 min-w-0">
								<div className="flex items-center justify-between gap-2">
									<span className="text-xs font-semibold text-slate-200 flex items-center gap-1.5">
										<Activity className="w-4 h-4 text-emerald-400" />
										<span>Đường cong PR (Giao dịch)</span>
									</span>
									<span className="text-xs font-mono tabular-nums text-emerald-400 font-bold">
										PR-AUC = {typeof customMetrics.pr_auc === 'number' ? customMetrics.pr_auc.toFixed(4) : '—'}
									</span>
								</div>
								<InteractiveLineChart
									series={prSeries}
									xLabel="Recall"
									yLabel="Precision"
									xShortLabel="Recall"
									width={400}
									height={250}
									hRef={prevalenceBaseline}
									marker={
										prSeries.length > 0
											? { x: activePoint.recall, y: activePoint.precision, color: chartTokens.success, label: markerLabel }
											: null
									}
									emptyText="Không có dữ liệu đường cong PR"
								/>
							</div>

							<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-2 min-w-0">
								<div className="flex items-center justify-between gap-2">
									<span className="text-xs font-semibold text-slate-200 flex items-center gap-1.5">
										<BarChart3 className="w-4 h-4 text-amber-400" />
										<span>Đường cong PR theo Thẻ</span>
									</span>
									<span className="text-xs font-mono tabular-nums text-amber-400 font-bold">
										AUC-PR ={' '}
										{typeof customMetrics.auc_pr_card === 'number'
											? customMetrics.auc_pr_card.toFixed(4)
											: '—'}
									</span>
								</div>
								<InteractiveLineChart
									series={prCardSeries}
									xLabel="Recall thẻ"
									yLabel="Precision thẻ"
									xShortLabel="Recall thẻ"
									width={400}
									height={250}
									marker={
										prCardSeries.length > 0 && cardMarkerY !== null
											? { x: activePoint.recall, y: cardMarkerY, color: chartTokens.warning, label: markerLabel }
											: null
									}
									emptyText="Không có dữ liệu đường cong PR theo thẻ"
								/>
							</div>
						</div>

						{/* 4. Top-K Ranking Metrics */}
						<div className="bg-dark-900 border border-dark-800 rounded-xl overflow-hidden">
							<div className="px-4 py-3 border-b border-dark-800 flex flex-wrap items-center justify-between gap-2">
								<span className="text-sm font-semibold text-slate-100 flex items-center gap-1.5">
									<BarChart3 className="w-4 h-4 text-brand-400" />
									Hiệu năng Top-K cảnh báo
								</span>
								<div className="flex flex-wrap items-center gap-3 text-xs font-mono text-slate-400">
									<span>
										Cột thẻ:{' '}
										<strong className="text-slate-200">
											{cardMetricsMeta?.card_column || '—'}
										</strong>
									</span>
									<span>
										Số thẻ:{' '}
										<strong className="text-slate-200 tabular-nums">
											{typeof cardCount === 'number' ? cardCount.toLocaleString() : '—'}
										</strong>
									</span>
									<span>
										Số ngày:{' '}
										<strong className="text-slate-200 tabular-nums">
											{typeof dayCount === 'number' ? dayCount : '—'}
										</strong>
									</span>
								</div>
							</div>
							<div className="overflow-x-auto">
								<table className="w-full text-left border-collapse text-xs">
									<caption className="sr-only">Chỉ số Precision và Card Precision theo Top-k</caption>
									<thead>
										<tr className="border-b border-dark-800 text-xs font-semibold text-slate-400 bg-dark-850">
											<th scope="col" className="py-2.5 px-4">Mức cảnh báo</th>
											<th scope="col" className="py-2.5 px-4 text-right">P@k (Tổng thể)</th>
											<th scope="col" className="py-2.5 px-4 text-right">P@k (TB/ngày)</th>
											<th scope="col" className="py-2.5 px-4 text-right">CP@k (Tổng thể)</th>
											<th scope="col" className="py-2.5 px-4 text-right">CP@k (TB/ngày)</th>
										</tr>
									</thead>
									<tbody className="divide-y divide-dark-800 font-mono tabular-nums">
										{kBuckets.map((k) => {
											const pEntry = precisionAtK[k];
											const cpEntry = cardPrecisionAtK[k];
											return (
												<tr key={k} className="hover:bg-dark-800/40">
													<td className="py-2.5 px-4 font-sans font-medium text-slate-200">Top {k}</td>
													<td className="py-2.5 px-4 text-right text-brand-400">
														{typeof pEntry?.overall === 'number'
															? pEntry.overall.toFixed(4)
															: '—'}
													</td>
													<td className="py-2.5 px-4 text-right text-slate-300">
														{typeof pEntry?.daily_avg === 'number'
															? pEntry.daily_avg.toFixed(4)
															: '—'}
													</td>
													<td className="py-2.5 px-4 text-right text-emerald-400">
														{typeof cpEntry?.overall === 'number'
															? cpEntry.overall.toFixed(4)
															: '—'}
													</td>
													<td className="py-2.5 px-4 text-right text-slate-300">
														{typeof cpEntry?.daily_avg === 'number'
															? cpEntry.daily_avg.toFixed(4)
															: '—'}
													</td>
												</tr>
											);
										})}
									</tbody>
								</table>
							</div>
						</div>

						{/* 5. Configuration & Metadata */}
						<div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-3">
								<div className="flex items-center gap-2 text-sm font-semibold text-slate-100 border-b border-dark-800 pb-2">
									<ShieldCheck className="w-4 h-4 text-emerald-400" />
									<span>Phiên bản mô hình &amp; toàn vẹn tệp</span>
								</div>
								<div className="space-y-2 text-xs">
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Mã phiên bản</span>
										<span className="font-mono text-slate-200 truncate">{version?.version_id || '—'}</span>
									</div>
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Đường dẫn tệp</span>
										<span className="font-mono text-slate-200 truncate max-w-xs" title={version?.artifact_uri}>
											{version?.artifact_uri || '—'}
										</span>
									</div>
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Mã kiểm tra SHA-256</span>
										<span className="font-mono text-emerald-400">
											{version?.checksum_sha256
												? `${version.checksum_sha256.slice(0, 16)}...${version.checksum_sha256.slice(-8)}`
												: '—'}
										</span>
									</div>
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Ngưỡng quyết định đã lưu</span>
										<span className="font-mono font-bold tabular-nums text-amber-400">
											{version ? Number(version.decision_threshold).toFixed(4) : '—'}
										</span>
									</div>
								</div>
							</div>

							<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-3">
								<div className="flex items-center gap-2 text-sm font-semibold text-slate-100 border-b border-dark-800 pb-2">
									<FileCode2 className="w-4 h-4 text-brand-400" />
									<span>Cấu hình siêu tham số</span>
								</div>
								<pre className="p-3 rounded-lg bg-dark-950 border border-dark-800 text-xs font-mono text-slate-200 overflow-x-auto max-h-36">
									{JSON.stringify(run.hyperparameters || {}, null, 2)}
								</pre>
							</div>
						</div>

						{(run.preprocessing_config || (run.selected_features && run.selected_features.length > 0)) && (
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-3">
								<div className="flex items-center justify-between gap-2 border-b border-dark-800 pb-2">
									<div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
										<FileCode2 className="w-4 h-4 text-brand-400" />
										<span>Tiền xử lý &amp; Đặc trưng</span>
									</div>
									{run.selected_features && (
										<span className="text-xs font-mono text-slate-400">
											{run.selected_features.length} đặc trưng đã chọn
										</span>
									)}
								</div>
								{run.preprocessing_config && (
									<div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs">
										<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
											<div className="text-xs text-slate-400">Chuẩn hóa số</div>
											<div className="font-mono font-semibold text-slate-100 mt-0.5">
												{run.preprocessing_config.scaler || 'standard'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
											<div className="text-xs text-slate-400">Mã hóa phân loại</div>
											<div className="font-mono font-semibold text-slate-100 mt-0.5">
												{run.preprocessing_config.categorical_encoder || 'one_hot'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
											<div className="text-xs text-slate-400">Giảm chiều</div>
											<div className="font-mono font-semibold text-slate-100 mt-0.5">
												{run.preprocessing_config.dim_reduction?.method || 'none'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
											<div className="text-xs text-slate-400">Cân bằng lớp</div>
											<div className="font-mono font-semibold text-slate-100 mt-0.5">
												{run.preprocessing_config.resampling?.method || 'none'}
											</div>
										</div>
									</div>
								)}
								{run.selected_features && run.selected_features.length > 0 && (
									run.selected_features.length > 12 ? (
										<details className="group rounded-lg border border-dark-800 bg-dark-950 px-3 py-2 text-xs">
											<summary className="list-none cursor-pointer flex items-center justify-between text-slate-200 font-medium">
												<span>Xem {run.selected_features.length} đặc trưng đã chọn</span>
												<ChevronRight className="w-4 h-4 text-slate-400 transition-transform group-open:rotate-90" />
											</summary>
											<div className="flex flex-wrap gap-1.5 pt-2 mt-2 border-t border-dark-800 max-h-40 overflow-y-auto">
												{run.selected_features.map((feat) => (
													<span
														key={feat}
														className="px-2 py-0.5 rounded bg-dark-900 border border-dark-700 text-xs font-mono text-slate-200"
													>
														{feat}
													</span>
												))}
											</div>
										</details>
									) : (
										<div className="flex flex-wrap gap-1.5 pt-1">
											{run.selected_features.map((feat) => (
												<span
													key={feat}
													className="px-2 py-0.5 rounded bg-dark-950 border border-dark-800 text-xs font-mono text-slate-200"
												>
													{feat}
												</span>
											))}
										</div>
									)
								)}
							</div>
						)}

						<ModelLineagePanel runId={run.run_id} projectId={run.project_id || currentProject?.project_id} />
					</>
				)}
			</div>

			<ActivateModelModal
				isOpen={isActivateModalOpen}
				version={version}
				model={model}
				initialThreshold={activePoint.threshold}
				onClose={() => setIsActivateModalOpen(false)}
				onSuccess={(updatedVer) => {
					setVersion(updatedVer);
				}}
			/>

			{isCompareModalOpen && (
				<div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
					<div className="w-full max-w-lg rounded-xl bg-dark-900 border border-dark-700 p-5 space-y-4 shadow-xl">
						<div className="flex items-center justify-between border-b border-dark-800 pb-3">
							<div className="flex items-center gap-2 text-sm font-bold text-slate-100">
								<GitCompare className="w-4 h-4 text-brand-400" />
								<span>Chọn lượt chạy COMPLETED để so sánh</span>
							</div>
							<button
								type="button"
								onClick={() => setIsCompareModalOpen(false)}
								className="text-slate-400 hover:text-slate-200 cursor-pointer"
								aria-label="Đóng hộp thoại so sánh"
							>
								<X className="w-4 h-4" />
							</button>
						</div>

						{isLoadingComparable ? (
							<div className="py-6 text-center text-xs text-slate-400">
								Đang tải danh sách lượt huấn luyện...
							</div>
						) : comparableError ? (
							<div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300">
								{comparableError}
							</div>
						) : comparableRuns.length === 0 ? (
							<div className="py-6 text-center text-xs text-slate-400">
								Chưa có lượt huấn luyện COMPLETED nào khác trong dự án để so sánh.
							</div>
						) : (
							<div className="max-h-64 overflow-y-auto space-y-1.5 pr-1">
								{comparableRuns.map((peer) => {
									const checked = selectedPeerRunIds.includes(peer.run_id);
									return (
										<label
											key={peer.run_id}
											className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 hover:border-dark-700 flex items-center justify-between gap-2 text-xs cursor-pointer"
										>
											<div className="flex items-center gap-2 min-w-0">
												<input
													type="checkbox"
													checked={checked}
													onChange={() => togglePeerRun(peer.run_id)}
													className="rounded border-dark-700 bg-dark-900 text-brand-500"
												/>
												<span className="font-semibold text-slate-100 truncate">
													{peer.run_name}
												</span>
											</div>
											<span className="font-mono tabular-nums text-xs text-slate-400 shrink-0">
												{typeof peer.custom_metrics?.pr_auc === 'number'
													? `PR-AUC ${peer.custom_metrics.pr_auc.toFixed(4)}`
													: '—'}
											</span>
										</label>
									);
								})}
							</div>
						)}

						<div className="flex items-center justify-end gap-2 pt-2 border-t border-dark-800">
							<button
								type="button"
								onClick={() => setIsCompareModalOpen(false)}
								className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-200 cursor-pointer"
							>
								Hủy
							</button>
							<button
								type="button"
								disabled={selectedPeerRunIds.length === 0}
								onClick={() => {
									const allIds = [run.run_id, ...selectedPeerRunIds].slice(0, 8);
									setIsCompareModalOpen(false);
									navigate(`/models/compare?runs=${allIds.join(',')}`);
								}}
								className="px-4 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-white text-xs font-semibold cursor-pointer"
							>
								Mở màn hình so sánh ({selectedPeerRunIds.length + 1})
							</button>
						</div>
					</div>
				</div>
			)}
		</div>
	);
};
