import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, ArrowUp, ArrowUpDown, Check, Copy, Download, Sliders, Trophy, X } from 'lucide-react';
import type { ComparableTrainingRunItem } from '@/types/model';
import { formatModelVersion } from '@/utils/formatters';
import {
	exportComparisonToCsv,
	exportComparisonToLatex,
	exportComparisonToMarkdown,
	resolveRunMetricsAtThreshold,
	triggerTextDownload,
	type ResolvedComparisonMetrics,
	type ThresholdComparisonMode,
} from '@/utils/comparisonExport';

interface ComparisonKpiTableProps {
	runs: ComparableTrainingRunItem[];
	runColorMap?: Record<string, string>;
	sameDatasetArtifact: boolean;
	baselineRunId: string;
	onChangeBaseline: (runId: string) => void;
	thresholdMode: ThresholdComparisonMode;
	onChangeThresholdMode: (mode: ThresholdComparisonMode) => void;
	sharedThreshold: number;
	onChangeSharedThreshold: (val: number) => void;
}

type SortableMetricKey =
	| 'pr_auc'
	| 'roc_auc'
	| 'auc_pr_card'
	| 'pr_auc_at_0_2'
	| 'precision'
	| 'recall'
	| 'f1_score'
	| 'f2_score'
	| 'mcc'
	| 'best_mcc'
	| 'fpr'
	| 'recall_at_fpr_1'
	| 'recall_at_fpr_5'
	| 'precision_at_100'
	| 'cp_at_100'
	| 'duration_seconds';

interface KpiColumnDef {
	key: SortableMetricKey;
	label: string;
	decimals: number;
	higherIsBetter: boolean;
	isPercent?: boolean;
	isDuration?: boolean;
}

export const ComparisonKpiTable: React.FC<ComparisonKpiTableProps> = ({
	runs,
	runColorMap = {},
	sameDatasetArtifact,
	baselineRunId,
	onChangeBaseline,
	thresholdMode,
	onChangeThresholdMode,
	sharedThreshold,
	onChangeSharedThreshold,
}) => {
	const [colMode, setColMode] = useState<'core' | 'full'>('core');
	const [sortKey, setSortKey] = useState<SortableMetricKey>('pr_auc');
	const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc');
	const [sortAnnouncement, setSortAnnouncement] = useState<string>('');
	const [exportModal, setExportModal] = useState<{
		fmt: 'csv' | 'md' | 'tex';
		filename: string;
		mimeType: string;
		content: string;
	} | null>(null);
	const [copied, setCopied] = useState<boolean>(false);
	const copyTimerRef = useRef<number | null>(null);

	useEffect(() => {
		return () => {
			if (copyTimerRef.current !== null) {
				window.clearTimeout(copyTimerRef.current);
			}
		};
	}, []);

	const isFixedOrFprMode =
		thresholdMode === 'shared' || thresholdMode === 'fpr_1' || thresholdMode === 'fpr_5';

	const columns = useMemo<KpiColumnDef[]>(() => {
		const f1Label = isFixedOrFprMode ? 'F1 @ ngưỡng' : 'F1';
		const mccKey: SortableMetricKey = isFixedOrFprMode ? 'mcc' : 'best_mcc';
		const mccLabel = isFixedOrFprMode ? 'MCC @ ngưỡng' : 'Best MCC';

		if (colMode === 'core') {
			return [
				{ key: 'pr_auc', label: 'PR-AUC', decimals: 4, higherIsBetter: true },
				{ key: 'roc_auc', label: 'ROC-AUC', decimals: 4, higherIsBetter: true },
				{ key: 'auc_pr_card', label: 'PR Thẻ', decimals: 4, higherIsBetter: true },
				{ key: 'recall_at_fpr_1', label: 'R@FPR1%', decimals: 1, higherIsBetter: true, isPercent: true },
				{ key: 'f1_score', label: f1Label, decimals: 4, higherIsBetter: true },
				{ key: mccKey, label: mccLabel, decimals: 4, higherIsBetter: true },
				{ key: 'precision_at_100', label: 'P@100', decimals: 4, higherIsBetter: true },
				{ key: 'cp_at_100', label: 'CP@100', decimals: 4, higherIsBetter: true },
				{ key: 'duration_seconds', label: 'Tgian', decimals: 0, higherIsBetter: false, isDuration: true },
			];
		}

		return [
			{ key: 'pr_auc', label: 'PR-AUC', decimals: 4, higherIsBetter: true },
			{ key: 'roc_auc', label: 'ROC-AUC', decimals: 4, higherIsBetter: true },
			{ key: 'auc_pr_card', label: 'AUC-PR Thẻ', decimals: 4, higherIsBetter: true },
			{ key: 'pr_auc_at_0_2', label: 'PR-AUC@0.2R', decimals: 4, higherIsBetter: true },
			{ key: 'precision', label: 'Precision', decimals: 1, higherIsBetter: true, isPercent: true },
			{ key: 'recall', label: 'Recall', decimals: 1, higherIsBetter: true, isPercent: true },
			{ key: 'f1_score', label: f1Label, decimals: 4, higherIsBetter: true },
			{ key: 'f2_score', label: 'F2', decimals: 4, higherIsBetter: true },
			{ key: mccKey, label: mccLabel, decimals: 4, higherIsBetter: true },
			{ key: 'fpr', label: 'FPR (%)', decimals: 2, higherIsBetter: false, isPercent: true },
			{ key: 'recall_at_fpr_1', label: 'Recall @ FPR 1%', decimals: 1, higherIsBetter: true, isPercent: true },
			{ key: 'recall_at_fpr_5', label: 'Recall @ FPR 5%', decimals: 1, higherIsBetter: true, isPercent: true },
			{ key: 'precision_at_100', label: 'P@100', decimals: 4, higherIsBetter: true },
			{ key: 'cp_at_100', label: 'CP@100', decimals: 4, higherIsBetter: true },
			{ key: 'duration_seconds', label: 'Thời gian', decimals: 0, higherIsBetter: false, isDuration: true },
		];
	}, [colMode, isFixedOrFprMode]);

	const resolvedRows = useMemo(
		() =>
			runs.map((run) => ({
				run,
				metrics: resolveRunMetricsAtThreshold(run, thresholdMode, sharedThreshold),
			})),
		[runs, thresholdMode, sharedThreshold]
	);

	const sortedRows = useMemo(() => {
		const copy = [...resolvedRows];
		copy.sort((a, b) => {
			const va = a.metrics[sortKey];
			const vb = b.metrics[sortKey];
			if (va === null && vb === null) {
				return 0;
			}
			if (va === null) {
				return 1;
			}
			if (vb === null) {
				return -1;
			}
			return sortDir === 'asc' ? va - vb : vb - va;
		});
		return copy;
	}, [resolvedRows, sortKey, sortDir]);

	const baselineMetrics = useMemo(() => {
		const found = resolvedRows.find((r) => r.run.run_id === baselineRunId);
		return found?.metrics ?? resolvedRows[0]?.metrics ?? null;
	}, [resolvedRows, baselineRunId]);

	const bestValues = useMemo(() => {
		const best: Partial<Record<keyof ResolvedComparisonMetrics, number>> = {};
		for (const col of columns) {
			const values = resolvedRows
				.map((r) => r.metrics[col.key])
				.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
			if (values.length > 0) {
				best[col.key] = col.higherIsBetter ? Math.max(...values) : Math.min(...values);
			}
		}
		return best;
	}, [resolvedRows, columns]);

	const exportOptions = useMemo(
		() => ({ thresholdMode, sharedThreshold, sameDatasetArtifact }),
		[thresholdMode, sharedThreshold, sameDatasetArtifact]
	);

	const openExportPreview = (fmt: 'csv' | 'md' | 'tex') => {
		if (fmt === 'csv') {
			setExportModal({
				fmt,
				filename: 'model-comparison.csv',
				mimeType: 'text/csv;charset=utf-8',
				content: exportComparisonToCsv(runs, exportOptions),
			});
			return;
		}
		if (fmt === 'md') {
			setExportModal({
				fmt,
				filename: 'model-comparison.md',
				mimeType: 'text/markdown;charset=utf-8',
				content: exportComparisonToMarkdown(runs, exportOptions),
			});
			return;
		}
		setExportModal({
			fmt,
			filename: 'model-comparison.tex',
			mimeType: 'application/x-tex;charset=utf-8',
			content: exportComparisonToLatex(runs, exportOptions),
		});
	};

	const handleCopyModalContent = async () => {
		if (!exportModal) {
			return;
		}
		try {
			if (navigator.clipboard?.writeText) {
				await navigator.clipboard.writeText(exportModal.content);
			}
			setCopied(true);
			if (copyTimerRef.current !== null) {
				window.clearTimeout(copyTimerRef.current);
			}
			copyTimerRef.current = window.setTimeout(() => setCopied(false), 1500);
		} catch {
			setCopied(false);
		}
	};

	const handleSort = (col: KpiColumnDef) => {
		const nextDir: 'asc' | 'desc' =
			sortKey === col.key
				? sortDir === 'desc'
					? 'asc'
					: 'desc'
				: col.higherIsBetter
				? 'desc'
				: 'asc';
		setSortKey(col.key);
		setSortDir(nextDir);
		setSortAnnouncement(
			`Đã sắp xếp bảng theo ${col.label} ${nextDir === 'asc' ? 'tăng dần' : 'giảm dần'}.`
		);
	};

	const formatValue = (col: KpiColumnDef, val: number | null): string => {
		if (val === null || !Number.isFinite(val)) {
			return '—';
		}
		if (col.isDuration) {
			return `${Math.round(val)}s`;
		}
		if (col.isPercent) {
			return `${(val * 100).toFixed(col.decimals)}%`;
		}
		return val.toFixed(col.decimals);
	};

	const formatDelta = (col: KpiColumnDef, delta: number | null): string | null => {
		if (delta === null || !Number.isFinite(delta) || Math.abs(delta) < 1e-6) {
			return null;
		}
		const sign = delta > 0 ? '+' : '';
		if (col.isDuration) {
			return `${sign}${Math.round(delta)}s`;
		}
		if (col.isPercent) {
			return `${sign}${(delta * 100).toFixed(col.decimals)}%`;
		}
		return `${sign}${delta.toFixed(col.decimals)}`;
	};

	return (
		<div className="bg-dark-900 border border-dark-800 rounded-xl overflow-hidden">
			<div role="status" aria-live="polite" className="sr-only">
				{sortAnnouncement}
			</div>

			{/* Unified toolbar */}
			<div className="px-4 py-3 border-b border-dark-800 flex flex-wrap items-center justify-between gap-3">
				<div className="flex flex-wrap items-center gap-2.5">
					<Trophy className="w-4 h-4 text-amber-400 shrink-0" />
					<label htmlFor="cmp-threshold-select" className="text-xs font-medium text-slate-300">
						Chế độ ngưỡng
					</label>
					<select
						id="cmp-threshold-select"
						aria-label="Chế độ ngưỡng"
						value={thresholdMode === 'best_f1' ? 'optimal' : thresholdMode}
						onChange={(e) => onChangeThresholdMode(e.target.value as ThresholdComparisonMode)}
						className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
					>
						<option value="optimal">Tối ưu F1</option>
						<option value="best_f2">Tối ưu F2</option>
						<option value="best_mcc">Tối ưu MCC</option>
						<option value="fpr_1">FPR ≤ 1%</option>
						<option value="fpr_5">FPR ≤ 5%</option>
						<option value="shared">Ngưỡng chung</option>
					</select>

					{thresholdMode === 'shared' && (
						<div className="flex items-center gap-2 px-2.5 py-1 rounded-lg bg-dark-950 border border-dark-700 text-xs">
							<Sliders className="w-3.5 h-3.5 text-brand-400" />
							<input
								type="range"
								min={0.05}
								max={0.95}
								step={0.01}
								aria-label="Thanh trượt ngưỡng chung"
								value={sharedThreshold}
								onChange={(e) => onChangeSharedThreshold(parseFloat(e.target.value))}
								className="w-24 accent-brand-500 cursor-pointer"
							/>
							<span className="font-mono font-bold tabular-nums text-slate-100 w-10 text-right">
								{sharedThreshold.toFixed(2)}
							</span>
						</div>
					)}
				</div>

				<div className="flex flex-wrap items-center gap-2">
					<div
						className="inline-flex rounded-lg bg-dark-950 border border-dark-700 p-0.5 text-xs"
						role="group"
						aria-label="Mật độ cột bảng"
					>
						<button
							type="button"
							onClick={() => setColMode('core')}
							className={`px-2.5 py-1 rounded-md font-medium transition cursor-pointer ${
								colMode === 'core'
									? 'bg-dark-800 text-slate-100 font-semibold'
									: 'text-slate-400 hover:text-slate-200'
							}`}
						>
							Cốt lõi
						</button>
						<button
							type="button"
							onClick={() => setColMode('full')}
							className={`px-2.5 py-1 rounded-md font-medium transition cursor-pointer ${
								colMode === 'full'
									? 'bg-dark-800 text-slate-100 font-semibold'
									: 'text-slate-400 hover:text-slate-200'
							}`}
						>
							Đầy đủ
						</button>
					</div>

					<div className="flex items-center gap-1.5">
						{(['csv', 'md', 'tex'] as const).map((fmt) => (
							<button
								key={fmt}
								type="button"
								onClick={() => openExportPreview(fmt)}
								className="px-2.5 py-1.5 rounded-lg bg-dark-950 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-200 transition flex items-center gap-1 cursor-pointer"
							>
								<Download className="w-3.5 h-3.5 text-brand-400" />
								<span>{fmt === 'csv' ? 'CSV' : fmt === 'md' ? 'Markdown' : 'LaTeX'}</span>
							</button>
						))}
					</div>
				</div>
			</div>

			<div className="overflow-x-auto">
				<table className="w-full text-left border-collapse text-xs">
					<caption className="sr-only">Bảng xếp hạng chỉ số hiệu năng các lượt huấn luyện mô hình</caption>
					<thead>
						<tr className="border-b border-dark-800 text-[11px] font-semibold text-slate-400 bg-dark-850">
							<th scope="col" className="py-2.5 px-2 whitespace-nowrap">
								Chuẩn
							</th>
							<th scope="col" className="py-2.5 px-2 whitespace-nowrap">
								Lượt chạy / Mô hình
							</th>
							<th scope="col" className="py-2.5 px-1.5 text-right whitespace-nowrap">
								Ngưỡng
							</th>
							{columns.map((col) => {
								const isSorted = sortKey === col.key;
								const ariaSort = isSorted
									? sortDir === 'asc'
										? 'ascending'
										: 'descending'
									: 'none';
								return (
									<th
										key={col.key}
										scope="col"
										aria-sort={ariaSort}
										className="py-2.5 px-1.5 text-right whitespace-nowrap"
									>
										<button
											type="button"
											onClick={() => handleSort(col)}
											className={`inline-flex items-center justify-end gap-0.5 hover:text-slate-100 transition cursor-pointer ${
												isSorted ? 'text-brand-400 font-bold' : ''
											}`}
										>
											<span>{col.label}</span>
											{isSorted ? (
												sortDir === 'asc' ? (
													<ArrowUp className="w-3 h-3 shrink-0" />
												) : (
													<ArrowDown className="w-3 h-3 shrink-0" />
												)
											) : (
												<ArrowUpDown className="w-3 h-3 shrink-0 opacity-45" />
											)}
										</button>
									</th>
								);
							})}
							{colMode === 'full' && (
								<th scope="col" className="py-2.5 px-2 text-right whitespace-nowrap">
									TP / FP / FN
								</th>
							)}
						</tr>
					</thead>
					<tbody className="divide-y divide-dark-800">
						{sortedRows.map(({ run, metrics }) => {
							const isBaseline = run.run_id === baselineRunId;
							const dotColor = runColorMap[run.run_id];
							return (
								<tr
									key={run.run_id}
									className={
										isBaseline
											? 'bg-brand-500/10'
											: 'hover:bg-dark-800/50 transition'
									}
								>
									<td className="py-2 px-2">
										<label className="inline-flex items-center gap-1 cursor-pointer">
											<input
												type="radio"
												name="comparison-baseline"
												aria-label={`Chọn ${run.run_name} làm Baseline`}
												checked={isBaseline}
												onChange={() => onChangeBaseline(run.run_id)}
												className="accent-brand-500"
											/>
											<span className="sr-only">Baseline</span>
										</label>
									</td>
									<td className="py-2 px-2 max-w-[205px]">
										<div className="flex items-center gap-1.5 min-w-0">
											{dotColor && (
												<span
													className="w-2.5 h-2.5 rounded-full shrink-0"
													style={{ backgroundColor: dotColor }}
												/>
											)}
											<div className="min-w-0">
												<div className="flex items-center gap-1.5 min-w-0">
													<span className="font-semibold text-slate-100 truncate" title={run.run_name}>
														{run.run_name}
													</span>
													{isBaseline && (
														<span className="px-1 py-0.5 rounded bg-brand-500/15 border border-brand-500/30 text-[10px] font-medium text-brand-300 shrink-0 whitespace-nowrap">
															Base
														</span>
													)}
												</div>
												<div className="text-[11px] text-slate-400 truncate">
													{run.display_name || run.model_name || '—'}
													{run.version_semver
														? ` · ${formatModelVersion(run.version_semver)}`
														: ''}
												</div>
											</div>
										</div>
									</td>
									<td className="py-2 px-1.5 text-right font-mono tabular-nums text-slate-200 whitespace-nowrap">
										{metrics.threshold.toFixed(2)}
									</td>
									{columns.map((col) => {
										const val = metrics[col.key];
										const baseVal = baselineMetrics ? baselineMetrics[col.key] : null;
										const delta =
											!isBaseline &&
											val !== null &&
											baseVal !== null &&
											Number.isFinite(val) &&
											Number.isFinite(baseVal)
												? val - baseVal
												: null;
										const bestVal = bestValues[col.key];
										const isBest =
											val !== null &&
											bestVal !== undefined &&
											Math.abs(val - bestVal) < 1e-9;
										const deltaText = formatDelta(col, delta);
										const deltaGood = col.higherIsBetter
											? (delta ?? 0) > 0
											: (delta ?? 0) < 0;

										return (
											<td
												key={col.key}
												className={`py-2 px-1.5 text-right font-mono tabular-nums align-top whitespace-nowrap ${
													isBest ? 'bg-emerald-500/10' : ''
												}`}
											>
												<div
													className={
														isBest
															? 'font-bold text-emerald-400'
															: 'text-slate-100'
													}
												>
													{formatValue(col, val)}
												</div>
												{deltaText && (
													<div
														className={`text-xs ${
															deltaGood
																? 'text-emerald-400'
																: 'text-rose-400'
														}`}
													>
														{deltaText}
													</div>
												)}
											</td>
										);
									})}
									{colMode === 'full' && (
										<td className="py-2.5 px-3 text-right font-mono tabular-nums text-xs text-slate-200 whitespace-nowrap">
											{metrics.tp !== null && metrics.fp !== null && metrics.fn !== null
												? `${Math.round(metrics.tp).toLocaleString()} / ${Math.round(
														metrics.fp
												  ).toLocaleString()} / ${Math.round(metrics.fn).toLocaleString()}`
												: '—'}
										</td>
									)}
								</tr>
							);
						})}
					</tbody>
				</table>
			</div>

			{/* Export preview modal */}
			{exportModal && (
				<div
					className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
					role="dialog"
					aria-modal="true"
					aria-labelledby="cmp-export-modal-title"
				>
					<div className="w-full max-w-2xl rounded-xl bg-dark-900 border border-dark-700 overflow-hidden shadow-xl">
						<div className="px-4 py-3 border-b border-dark-800 flex items-center justify-between gap-2">
							<h3
								id="cmp-export-modal-title"
								className="text-sm font-bold text-slate-100"
							>
								Xuất bảng so sánh ({exportModal.filename})
							</h3>
							<button
								type="button"
								onClick={() => setExportModal(null)}
								aria-label="Đóng hộp thoại xuất bảng"
								className="text-slate-400 hover:text-slate-100 p-1 cursor-pointer"
							>
								<X className="w-4 h-4" />
							</button>
						</div>
						<div className="p-4 space-y-3">
							<pre className="p-3 rounded-lg bg-dark-950 border border-dark-800 text-xs font-mono text-slate-100 overflow-auto max-h-80 whitespace-pre">
								{exportModal.content}
							</pre>
							<div className="flex items-center justify-end gap-2">
								<button
									type="button"
									onClick={() => void handleCopyModalContent()}
									className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-100 flex items-center gap-1.5 cursor-pointer"
								>
									{copied ? (
										<Check className="w-3.5 h-3.5 text-emerald-400" />
									) : (
										<Copy className="w-3.5 h-3.5" />
									)}
									<span>{copied ? 'Đã sao chép' : 'Sao chép'}</span>
								</button>
								<button
									type="button"
									onClick={() =>
										triggerTextDownload(
											exportModal.filename,
											exportModal.content,
											exportModal.mimeType
										)
									}
									className="px-3.5 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-semibold flex items-center gap-1.5 cursor-pointer"
								>
									<Download className="w-3.5 h-3.5" />
									<span>Tải tệp</span>
								</button>
							</div>
						</div>
					</div>
				</div>
			)}
		</div>
	);
};
