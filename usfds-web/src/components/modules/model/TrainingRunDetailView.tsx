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
} from 'lucide-react';
import { useTrainingRunDetail } from '../../../hooks/useTrainingRunDetail';
import { useProject } from '../../../hooks/useProjects';
import { useTheme } from '../../../hooks/useTheme';
import { useActorContext } from '@/hooks/useActorContext';
import { formatModelVersion } from '@/utils/formatters';
import { PageHeader } from '../../layout/PageHeader';
import { OwnerBadge } from '../../common/OwnerBadge';
import type { ThresholdGridPoint, TrainingRunResponse } from '../../../types/model';
import { ActivateModelModal } from './ActivateModelModal';
import { ModelLineagePanel } from './ModelLineagePanel';

export const TrainingRunDetailView: React.FC = () => {
	const { runId } = useParams<{ runId: string }>();
	const navigate = useNavigate();
	const { currentProject, isLoading: isProjectLoading } = useProject();
	const { chartTokens } = useTheme();
	const { features, canAccessRecord } = useActorContext(currentProject?.project_id);
	const canCreateTraining = features.createTraining.allowed;

	// Interactive Threshold Simulator state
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

	// Find closest grid point for current slider value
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

	const renderPolylinePoints = (xArr: number[], yArr: number[]): string => {
		const len = Math.min(xArr.length, yArr.length);
		if (len === 0) {
			return '';
		}
		const pts: string[] = [];
		for (let i = 0; i < len; i++) {
			const x = Math.max(0, Math.min(1, xArr[i])) * 240 + 30;
			const y = (1 - Math.max(0, Math.min(1, yArr[i]))) * 180 + 15;
			pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
		}
		return pts.join(' ');
	};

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
						className="px-4 py-2 rounded-xl bg-dark-800 hover:bg-dark-700 text-xs text-slate-200"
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

	return (
		<div className="flex-1 flex flex-col h-full overflow-hidden bg-dark-950">
			<PageHeader
				title={run.run_name}
				subtitle={`Model: ${model?.display_name || model?.model_name || run.model_id}${typeof run.duration_seconds === 'number' ? ` • Duration: ${run.duration_seconds}s` : ''}${run.dataset_artifact_id ? ` • Artifact: ${run.dataset_artifact_id.slice(0, 8)}...` : ''}`}
				badge={version ? `${formatModelVersion(version.semver)} • ${version.status}` : run.status}
				badgeColor={run.status === 'COMPLETED' ? 'green' : 'amber'}
				breadcrumbs={[
					{ label: currentProject?.project_name || 'Project' },
					{ label: 'Quản lý mô hình', href: '/models' },
					{ label: run.run_name },
				]}
				actions={
					<div className="flex items-center gap-2.5">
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
								className="px-3 py-1.5 rounded-lg bg-brand-500/15 hover:bg-brand-500/25 border border-brand-500/30 text-xs font-medium text-brand-300 transition flex items-center gap-1.5 cursor-pointer"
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
								className="px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold shadow-glow-green transition flex items-center gap-1.5 cursor-pointer"
							>
								<Rocket className="w-3.5 h-3.5" />
								<span>
									{version.status === 'APPROVED'
										? `Update Active Threshold (${activePoint.threshold.toFixed(2)})`
										: `Activate Model @ ${activePoint.threshold.toFixed(2)}`}
								</span>
							</button>
						)}
					</div>
				}
			/>

			{/* Main Content */}
			<div className="flex-1 overflow-y-auto p-6 space-y-6">
				{(run.compute_target || run.compute_metadata || run.external_job_id) && (
					<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800 flex flex-wrap items-center justify-between gap-3 text-xs">
						<div className="flex flex-wrap items-center gap-3">
							<span className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
								Môi trường tính toán:
							</span>
							<span className="px-2 py-0.5 rounded-md bg-brand-500/15 border border-brand-500/30 font-mono text-brand-300 font-semibold">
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
							<div className="flex items-center gap-1.5 text-[11px] text-slate-400">
								<span>External Job ID:</span>
								<span className="font-mono text-slate-200">{run.external_job_id}</span>
							</div>
						)}
					</div>
				)}
				{isFailed ? (
					/* EXCEPTION FLOW 2a: FAILED TRAINING RUN */
					<div className="bg-dark-900 border border-rose-500/30 rounded-xl p-6 space-y-4">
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
									className="px-4 py-2 rounded-xl bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold transition flex items-center gap-2"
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
						<div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3.5">
							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									PR-AUC (Độ chính xác trung bình)
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-amber-400 mt-1">
									{typeof customMetrics.pr_auc === 'number'
										? customMetrics.pr_auc.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									ROC-AUC
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-brand-400 mt-1">
									{typeof customMetrics.roc_auc === 'number'
										? customMetrics.roc_auc.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									F1-Score (mặc định)
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-emerald-400 mt-1">
									{typeof run.f1_score === 'number' ? run.f1_score.toFixed(4) : '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									Best MCC
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-emerald-300 mt-1">
									{typeof customMetrics.best_mcc === 'number'
										? customMetrics.best_mcc.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									P@0.2-R
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-purple-400 mt-1">
									{typeof customMetrics.precision_at_0_2_recall === 'number'
										? customMetrics.precision_at_0_2_recall.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									CP@100 (Thẻ)
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-emerald-400 mt-1">
									{typeof customMetrics.cp_at_100 === 'number'
										? customMetrics.cp_at_100.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									P@100 (Giao dịch)
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-brand-300 mt-1">
									{typeof customMetrics.precision_at_100 === 'number'
										? customMetrics.precision_at_100.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									MCC (mặc định)
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-slate-100 mt-1">
									{typeof customMetrics.mcc === 'number'
										? customMetrics.mcc.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									Precision (mặc định)
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-slate-100 mt-1">
									{typeof run.precision_score === 'number'
										? run.precision_score.toFixed(4)
										: '—'}
								</div>
							</div>

							<div className="p-3.5 rounded-xl bg-dark-900 border border-dark-800">
								<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
									Recall (mặc định)
								</div>
								<div className="text-lg font-bold font-mono tabular-nums text-slate-100 mt-1">
									{typeof run.recall_score === 'number'
										? run.recall_score.toFixed(4)
										: '—'}
								</div>
							</div>
						</div>

						{/* 2. Interactive Threshold Simulator & 2x2 Confusion Matrix */}
						<div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
							{/* Left: Threshold Slider & Presets (6 cols) */}
							<div className="lg:col-span-6 bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-4">
								<div className="flex items-center justify-between border-b border-dark-800 pb-3">
									<div className="flex items-center gap-2">
										<Sliders className="w-4 h-4 text-amber-400" />
										<h2 className="text-xs font-bold uppercase tracking-wider text-slate-100">
											Mô phỏng ngưỡng quyết định
										</h2>
									</div>
									<span className="px-2.5 py-0.5 rounded-lg font-mono text-xs font-bold bg-amber-500/15 text-amber-400 border border-amber-500/30">
										Threshold = {activePoint.threshold.toFixed(4)}
									</span>
								</div>

								{/* Slider */}
								<div className="space-y-2">
									<input
										type="range"
										min="0.01"
										max="0.99"
										step="0.01"
										value={selectedThreshold}
										onChange={(e) => setSelectedThreshold(parseFloat(e.target.value))}
										aria-label="Thanh chọn ngưỡng quyết định"
										className="w-full accent-amber-400 cursor-pointer"
									/>
									<div className="flex justify-between text-[10px] font-mono text-slate-500">
										<span>0,01 — độ nhạy tối đa</span>
										<span>0,50 (mặc định)</span>
										<span>0,99 — độ chính xác (Precision) tối đa</span>
									</div>
								</div>

								{/* Recommended Threshold Preset Pills */}
								<div className="space-y-1.5">
									<div className="text-[10px] font-bold uppercase tracking-wider text-slate-400 flex items-center gap-1">
										<Star className="w-3 h-3 text-amber-400" />
										<span>Mức ngưỡng vận hành khuyến nghị:</span>
									</div>
									<div className="flex flex-wrap gap-2">
										{recommendedThresholds.best_f1 && (
											<button
												type="button"
												onClick={() =>
													setSelectedThreshold(recommendedThresholds.best_f1!.threshold)
												}
												className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-dark-950 hover:bg-dark-800 border border-dark-700 text-[11px] font-mono text-slate-200 transition"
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
												className="px-2.5 py-1 rounded-lg bg-dark-950 hover:bg-dark-800 border border-dark-700 text-[11px] font-mono text-slate-200 transition"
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
												className="px-2.5 py-1 rounded-lg bg-dark-950 hover:bg-dark-800 border border-dark-700 text-[11px] font-mono text-slate-200 transition"
											>
												Best MCC ({recommendedThresholds.best_mcc.threshold.toFixed(2)})
											</button>
										)}
									</div>
								</div>

								{/* Dynamic Metrics at Selected Threshold */}
								<div className="grid grid-cols-2 sm:grid-cols-6 gap-2.5 pt-2">
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 text-center">
										<div className="text-[10px] text-slate-400">Precision</div>
										<div className="text-xs font-bold font-mono tabular-nums text-slate-100 mt-0.5">
											{activePoint.precision.toFixed(4)}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 text-center">
										<div className="text-[10px] text-slate-400">Recall</div>
										<div className="text-xs font-bold font-mono tabular-nums text-emerald-400 mt-0.5">
											{activePoint.recall.toFixed(4)}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 text-center">
										<div className="text-[10px] text-slate-400">F1-Score</div>
										<div className="text-xs font-bold font-mono tabular-nums text-brand-400 mt-0.5">
											{activePoint.f1_score.toFixed(4)}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 text-center">
										<div className="text-[10px] text-slate-400">F2-Score</div>
										<div className="text-xs font-bold font-mono tabular-nums text-purple-400 mt-0.5">
											{activePoint.f2_score.toFixed(4)}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 text-center">
										<div className="text-[10px] text-slate-400">MCC</div>
										<div className="text-xs font-bold font-mono tabular-nums text-amber-300 mt-0.5">
											{typeof activePoint.mcc === 'number' ? activePoint.mcc.toFixed(4) : '—'}
										</div>
									</div>
									<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 text-center">
										<div className="text-[10px] text-slate-400">FPR</div>
										<div className="text-xs font-bold font-mono tabular-nums text-rose-400 mt-0.5">
											{(fprAtThreshold * 100).toFixed(2)}%
										</div>
									</div>
								</div>
							</div>

							{/* Right: Confusion Matrix @ Threshold (6 cols) */}
							<div className="lg:col-span-6 bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-4">
								<div className="flex items-center justify-between border-b border-dark-800 pb-3">
									<h2 className="text-xs font-bold uppercase tracking-wider text-slate-100">
										Confusion Matrix @ Threshold {activePoint.threshold.toFixed(2)}
									</h2>
									<div className="flex items-center gap-1 bg-dark-950 p-1 rounded-lg border border-dark-800 text-[10px] font-mono">
										<button
											type="button"
											onClick={() => setCmDisplayMode('count')}
											className={`px-2 py-0.5 rounded ${
												cmDisplayMode === 'count'
													? 'bg-brand-500 text-white font-bold'
													: 'text-slate-400'
											}`}
										>
											Số lượng
										</button>
										<button
											type="button"
											onClick={() => setCmDisplayMode('percent')}
											className={`px-2 py-0.5 rounded ${
												cmDisplayMode === 'percent'
													? 'bg-brand-500 text-white font-bold'
													: 'text-slate-400'
											}`}
										>
											Row %
										</button>
									</div>
								</div>

								<div className="grid grid-cols-2 gap-3">
									{/* TN */}
									<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 flex flex-col justify-between">
										<div className="flex items-center justify-between gap-2 flex-wrap text-[11px] text-slate-400">
											<span>Thực tế hợp lệ → Dự đoán hợp lệ</span>
											<span className="font-mono font-bold text-slate-300 shrink-0">TN</span>
										</div>
										<div className="text-xl font-bold font-mono text-slate-100 mt-2">
											{cmDisplayMode === 'count'
												? activePoint.tn.toLocaleString()
												: actualLegitTotal > 0
												? `${((activePoint.tn / actualLegitTotal) * 100).toFixed(1)}%`
												: '0.0%'}
										</div>
										<div className="text-[10px] text-slate-500 mt-1">
											Giao dịch hợp lệ phân loại đúng
										</div>
									</div>

									{/* FP */}
									<div className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/30 flex flex-col justify-between">
										<div className="flex items-center justify-between gap-2 flex-wrap text-[11px] text-amber-300">
											<span>Thực tế hợp lệ → Dự đoán gian lận</span>
											<span className="font-mono font-bold shrink-0">FP (Cảnh báo sai)</span>
										</div>
										<div className="text-xl font-bold font-mono text-amber-400 mt-2">
											{cmDisplayMode === 'count'
												? activePoint.fp.toLocaleString()
												: actualLegitTotal > 0
												? `${((activePoint.fp / actualLegitTotal) * 100).toFixed(1)}%`
												: '0.0%'}
										</div>
										<div className="text-[10px] text-amber-300/80 mt-1">
											Báo động giả (Cần rà soát thủ công)
										</div>
									</div>

									{/* FN */}
									<div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 flex flex-col justify-between">
										<div className="flex items-center justify-between gap-2 flex-wrap text-[11px] text-rose-300">
											<span>Thực tế gian lận → Dự đoán hợp lệ</span>
											<span className="font-mono font-bold shrink-0">FN (Bỏ sót gian lận)</span>
										</div>
										<div className="text-xl font-bold font-mono text-rose-400 mt-2">
											{cmDisplayMode === 'count'
												? activePoint.fn.toLocaleString()
												: actualFraudTotal > 0
												? `${((activePoint.fn / actualFraudTotal) * 100).toFixed(1)}%`
												: '0.0%'}
										</div>
										<div className="text-[10px] text-rose-300/80 mt-1">
											Bỏ sót gian lận (Rủi ro thất thoát)
										</div>
									</div>

									{/* TP */}
									<div className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/30 flex flex-col justify-between">
										<div className="flex items-center justify-between gap-2 flex-wrap text-[11px] text-emerald-300">
											<span>Thực tế gian lận → Dự đoán gian lận</span>
											<span className="font-mono font-bold shrink-0">TP (Bắt được gian lận)</span>
										</div>
										<div className="text-xl font-bold font-mono text-emerald-400 mt-2">
											{cmDisplayMode === 'count'
												? activePoint.tp.toLocaleString()
												: actualFraudTotal > 0
												? `${((activePoint.tp / actualFraudTotal) * 100).toFixed(1)}%`
												: '0.0%'}
										</div>
										<div className="text-[10px] text-emerald-300/80 mt-1">
											Bắt đúng giao dịch gian lận
										</div>
									</div>
								</div>
							</div>
						</div>

						{/* 3. Visual Curves: ROC Curve, PR Curve, Score Distribution */}
						<div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
							{/* ROC Curve */}
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-3">
								<div className="flex items-center justify-between">
									<span className="text-xs font-bold uppercase tracking-wider text-slate-200 flex items-center gap-1.5">
										<Activity className="w-4 h-4 text-brand-400" />
										Đường cong ROC
									</span>
									<span className="text-xs font-mono text-brand-400 font-bold">
										AUC = {typeof customMetrics.roc_auc === 'number' ? customMetrics.roc_auc.toFixed(4) : '—'}
									</span>
								</div>
								{rocCurve && rocCurve.fpr?.length ? (
									<svg viewBox="0 0 290 220" className="w-full h-48 bg-dark-950 rounded-lg border border-dark-800">
										{/* Axes */}
										<line x1="30" y1="15" x2="30" y2="195" stroke={chartTokens.gridStroke} strokeWidth="1" />
										<line x1="30" y1="195" x2="270" y2="195" stroke={chartTokens.gridStroke} strokeWidth="1" />
										{/* Diagonal Baseline */}
										<line
											x1="30"
											y1="195"
											x2="270"
											y2="15"
											stroke={chartTokens.axisStroke}
											strokeDasharray="4 4"
											strokeWidth="1"
										/>
										{/* ROC Polyline */}
										<polyline
											fill="none"
											stroke={chartTokens.primary}
											strokeWidth="2.2"
											points={renderPolylinePoints(rocCurve.fpr, rocCurve.tpr)}
										/>
										<text x="150" y="213" textAnchor="middle" fill={chartTokens.axisLabel} fontSize="9">
											Tỷ lệ dương tính giả (FPR)
										</text>
										<text
											x="12"
											y="105"
											textAnchor="middle"
											fill={chartTokens.axisLabel}
											fontSize="9"
											transform="rotate(-90 12 105)"
										>
											Tỷ lệ dương tính thật (TPR)
										</text>
									</svg>
								) : (
									<div className="h-48 flex items-center justify-center bg-dark-950 rounded-lg border border-dark-800 text-xs text-slate-500">
										Không có dữ liệu đường cong ROC
									</div>
								)}
							</div>

							{/* Precision-Recall Curve */}
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-3">
								<div className="flex items-center justify-between">
									<span className="text-xs font-bold uppercase tracking-wider text-slate-200 flex items-center gap-1.5">
										<Activity className="w-4 h-4 text-emerald-400" />
										Đường cong độ chính xác (Precision) – độ nhạy
									</span>
									<span className="text-xs font-mono text-emerald-400 font-bold">
										PR-AUC = {typeof customMetrics.pr_auc === 'number' ? customMetrics.pr_auc.toFixed(4) : '—'}
									</span>
								</div>
								{prCurve && prCurve.recall?.length ? (
									<svg viewBox="0 0 290 220" className="w-full h-48 bg-dark-950 rounded-lg border border-dark-800">
										<line x1="30" y1="15" x2="30" y2="195" stroke={chartTokens.gridStroke} strokeWidth="1" />
										<line x1="30" y1="195" x2="270" y2="195" stroke={chartTokens.gridStroke} strokeWidth="1" />
										<polyline
											fill="none"
											stroke={chartTokens.success}
											strokeWidth="2.2"
											points={renderPolylinePoints(prCurve.recall, prCurve.precision)}
										/>
										<text x="150" y="213" textAnchor="middle" fill={chartTokens.axisLabel} fontSize="9">
											Recall
										</text>
										<text
											x="12"
											y="105"
											textAnchor="middle"
											fill={chartTokens.axisLabel}
											fontSize="9"
											transform="rotate(-90 12 105)"
										>
											Precision
										</text>
									</svg>
								) : (
									<div className="h-48 flex items-center justify-center bg-dark-950 rounded-lg border border-dark-800 text-xs text-slate-500">
										Không có dữ liệu PR Curve
									</div>
								)}
							</div>

							{/* Card-Level Precision-Recall Curve */}
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-3">
								<div className="flex items-center justify-between">
									<span className="text-xs font-bold uppercase tracking-wider text-slate-200 flex items-center gap-1.5">
										<BarChart3 className="w-4 h-4 text-amber-400" />
										Đường cong PR theo Thẻ
									</span>
									<span className="text-xs font-mono tabular-nums text-amber-400 font-bold">
										AUC-PR ={' '}
										{typeof customMetrics.auc_pr_card === 'number'
											? customMetrics.auc_pr_card.toFixed(4)
											: '—'}
									</span>
								</div>
								{prCurveCard && prCurveCard.recall?.length ? (
									<svg viewBox="0 0 290 220" className="w-full h-48 bg-dark-950 rounded-lg border border-dark-800">
										<line x1="30" y1="15" x2="30" y2="195" stroke={chartTokens.gridStroke} strokeWidth="1" />
										<line x1="30" y1="195" x2="270" y2="195" stroke={chartTokens.gridStroke} strokeWidth="1" />
										<polyline
											fill="none"
											stroke={chartTokens.warning}
											strokeWidth="2.2"
											points={renderPolylinePoints(prCurveCard.recall, prCurveCard.precision)}
										/>
										<text x="150" y="213" textAnchor="middle" fill={chartTokens.axisLabel} fontSize="9">
											Card Recall
										</text>
										<text
											x="12"
											y="105"
											textAnchor="middle"
											fill={chartTokens.axisLabel}
											fontSize="9"
											transform="rotate(-90 12 105)"
										>
											Card Precision
										</text>
									</svg>
								) : (
									<div className="h-48 flex items-center justify-center bg-dark-950 rounded-lg border border-dark-800 text-xs text-slate-500">
										Không có dữ liệu đường cong PR theo thẻ
									</div>
								)}
							</div>
						</div>

						{/* 3.5. Ranking Metrics (Precision@k & Card-Precision@k) */}
						<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-4">
							<div className="flex flex-wrap items-center justify-between gap-2 border-b border-dark-800 pb-3">
								<span className="text-xs font-bold uppercase tracking-wider text-slate-200 flex items-center gap-1.5">
									<BarChart3 className="w-4 h-4 text-brand-400" />
									Chỉ số xếp hạng Top-k (Precision@k &amp; Card-Precision@k)
								</span>
								<div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-400">
									<span>
										Cột thẻ:{' '}
										<strong className="text-slate-200">
											{cardMetricsMeta?.card_column || '—'}
										</strong>
									</span>
									<span>
										Số thẻ:{' '}
										<strong className="text-slate-200 tabular-nums">
											{typeof cardCount === 'number'
												? cardCount.toLocaleString()
												: '—'}
										</strong>
									</span>
									<span>
										Số ngày:{' '}
										<strong className="text-slate-200 tabular-nums">
											{typeof dayCount === 'number'
												? dayCount
												: '—'}
										</strong>
									</span>
								</div>
							</div>
							<div className="overflow-x-auto">
								<table className="w-full text-left border-collapse text-xs">
									<caption className="sr-only">Chỉ số Precision và Card Precision theo Top-k</caption>
									<thead>
										<tr className="border-b border-dark-800 text-[10px] font-bold uppercase tracking-wider text-slate-400">
											<th scope="col" className="py-2 px-3">Top-k</th>
											<th scope="col" className="py-2 px-3 text-right">P@k (Tổng thể)</th>
											<th scope="col" className="py-2 px-3 text-right">P@k (TB/ngày)</th>
											<th scope="col" className="py-2 px-3 text-right">CP@k (Tổng thể)</th>
											<th scope="col" className="py-2 px-3 text-right">CP@k (TB/ngày)</th>
										</tr>
									</thead>
									<tbody className="divide-y divide-dark-800/70 font-mono tabular-nums">
										{kBuckets.map((k) => {
											const pEntry = precisionAtK[k];
											const cpEntry = cardPrecisionAtK[k];
											return (
												<tr key={k} className="hover:bg-dark-850/40">
													<td className="py-2 px-3 font-bold text-slate-200">Top {k}</td>
													<td className="py-2 px-3 text-right text-brand-300">
														{typeof pEntry?.overall === 'number'
															? pEntry.overall.toFixed(4)
															: '—'}
													</td>
													<td className="py-2 px-3 text-right text-slate-300">
														{typeof pEntry?.daily_avg === 'number'
															? pEntry.daily_avg.toFixed(4)
															: '—'}
													</td>
													<td className="py-2 px-3 text-right text-emerald-300">
														{typeof cpEntry?.overall === 'number'
															? cpEntry.overall.toFixed(4)
															: '—'}
													</td>
													<td className="py-2 px-3 text-right text-slate-300">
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

						{/* 4. Configuration & Lineage Metadata */}
						<div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-3">
								<div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200 border-b border-dark-800 pb-2.5">
									<ShieldCheck className="w-4 h-4 text-emerald-400" />
									<span>Phiên bản mô hình & toàn vẹn artifact</span>
								</div>
								<div className="space-y-2 text-xs">
									<div className="flex justify-between">
										<span className="text-slate-400">Version ID:</span>
										<span className="font-mono text-slate-200">{version?.version_id || '—'}</span>
									</div>
									<div className="flex justify-between">
										<span className="text-slate-400">Artifact URI:</span>
										<span className="font-mono text-slate-200 truncate max-w-xs" title={version?.artifact_uri}>
											{version?.artifact_uri || '—'}
										</span>
									</div>
									<div className="flex justify-between">
										<span className="text-slate-400">SHA-256 Checksum:</span>
										<span className="font-mono text-emerald-400 text-[11px]">
											{version?.checksum_sha256
												? `${version.checksum_sha256.slice(0, 16)}...${version.checksum_sha256.slice(-8)}`
												: '—'}
										</span>
									</div>
									<div className="flex justify-between">
										<span className="text-slate-400">Saved Decision Threshold:</span>
										<span className="font-mono font-bold text-amber-400">
											{version ? Number(version.decision_threshold).toFixed(4) : '—'}
										</span>
									</div>
								</div>
							</div>

							<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-3">
								<div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200 border-b border-dark-800 pb-2.5">
									<FileCode2 className="w-4 h-4 text-brand-400" />
									<span>Cấu hình siêu tham số</span>
								</div>
								<pre className="p-3 rounded-xl bg-dark-950 border border-dark-800 text-[11px] font-mono text-slate-200 overflow-x-auto max-h-36">
									{JSON.stringify(run.hyperparameters || {}, null, 2)}
								</pre>
							</div>
						</div>

						{/* 4.5 Preprocessing & Feature Ablation Summary (ISS-077) */}
						{(run.preprocessing_config || (run.selected_features && run.selected_features.length > 0)) && (
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-3">
								<div className="flex items-center justify-between gap-2 border-b border-dark-800 pb-2.5">
									<div className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
										<FileCode2 className="w-4 h-4 text-brand-400" />
										<span>Tiền xử lý &amp; Đặc trưng (ISS-077)</span>
									</div>
									{run.selected_features && (
										<span className="text-[11px] font-mono text-slate-400">
											{run.selected_features.length} đặc trưng đã chọn
										</span>
									)}
								</div>
								{run.preprocessing_config && (
									<div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs">
										<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
											<div className="text-[10px] text-slate-400">Scaler</div>
											<div className="font-mono font-semibold text-slate-100 mt-0.5">
												{run.preprocessing_config.scaler || 'standard'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
											<div className="text-[10px] text-slate-400">Encoder</div>
											<div className="font-mono font-semibold text-slate-100 mt-0.5">
												{run.preprocessing_config.categorical_encoder || 'one_hot'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
											<div className="text-[10px] text-slate-400">Giảm chiều</div>
											<div className="font-mono font-semibold text-slate-100 mt-0.5">
												{run.preprocessing_config.dim_reduction?.method || 'none'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-950 border border-dark-800">
											<div className="text-[10px] text-slate-400">Resampling</div>
											<div className="font-mono font-semibold text-slate-100 mt-0.5">
												{run.preprocessing_config.resampling?.method || 'none'}
											</div>
										</div>
									</div>
								)}
								{run.selected_features && run.selected_features.length > 0 && (
									<div className="flex flex-wrap gap-1.5 pt-1">
										{run.selected_features.map((feat) => (
											<span
												key={feat}
												className="px-2 py-0.5 rounded bg-dark-950 border border-dark-800 text-[11px] font-mono text-slate-200"
											>
												{feat}
											</span>
										))}
									</div>
								)}
							</div>
						)}

						{/* 5. Data & Model Lineage Visualization (ISS-008) */}
						<ModelLineagePanel runId={run.run_id} projectId={run.project_id || currentProject?.project_id} />
					</>
				)}
			</div>

			{/* Activate Model Modal (SUC-10) */}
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
				<div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
					<div className="w-full max-w-lg rounded-xl bg-dark-900 border border-dark-700 p-5 space-y-4 shadow-xl">
						<div className="flex items-center justify-between border-b border-dark-800 pb-3">
							<div className="flex items-center gap-2 text-sm font-bold text-slate-100">
								<GitCompare className="w-4 h-4 text-brand-400" />
								<span>Chọn lượt chạy COMPLETED để so sánh</span>
							</div>
							<button
								type="button"
								onClick={() => setIsCompareModalOpen(false)}
								className="text-slate-400 hover:text-slate-200"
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
											<span className="font-mono text-[11px] text-slate-400 shrink-0">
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
								className="px-3 py-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 text-xs text-slate-300"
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
								className="px-4 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-white text-xs font-semibold"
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
