import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Check, Copy, Download, Sliders, Trophy } from 'lucide-react';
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
	sameDatasetArtifact: boolean;
	baselineRunId: string;
	onChangeBaseline: (runId: string) => void;
	thresholdMode: ThresholdComparisonMode;
	onChangeThresholdMode: (mode: ThresholdComparisonMode) => void;
	sharedThreshold: number;
	onChangeSharedThreshold: (val: number) => void;
}

interface KpiColumnDef {
	key: keyof ResolvedComparisonMetrics;
	label: string;
	decimals: number;
	higherIsBetter: boolean;
	isDuration?: boolean;
}

const KPI_COLUMNS: KpiColumnDef[] = [
	{ key: 'pr_auc', label: 'PR-AUC', decimals: 4, higherIsBetter: true },
	{ key: 'roc_auc', label: 'ROC-AUC', decimals: 4, higherIsBetter: true },
	{ key: 'pr_auc_at_0_2', label: 'PR-AUC@0.2R', decimals: 4, higherIsBetter: true },
	{ key: 'f1_score', label: 'F1', decimals: 4, higherIsBetter: true },
	{ key: 'f2_score', label: 'F2', decimals: 4, higherIsBetter: true },
	{ key: 'best_mcc', label: 'Best MCC', decimals: 4, higherIsBetter: true },
	{ key: 'precision_at_100', label: 'P@100', decimals: 4, higherIsBetter: true },
	{ key: 'cp_at_100', label: 'CP@100', decimals: 4, higherIsBetter: true },
	{ key: 'duration_seconds', label: 'Thời lượng', decimals: 0, higherIsBetter: false, isDuration: true },
];

export const ComparisonKpiTable: React.FC<ComparisonKpiTableProps> = ({
	runs,
	sameDatasetArtifact,
	baselineRunId,
	onChangeBaseline,
	thresholdMode,
	onChangeThresholdMode,
	sharedThreshold,
	onChangeSharedThreshold,
}) => {
	const [copiedFormat, setCopiedFormat] = useState<'csv' | 'md' | 'tex' | null>(null);
	const copyTimerRef = useRef<number | null>(null);

	useEffect(() => {
		return () => {
			if (copyTimerRef.current !== null) {
				window.clearTimeout(copyTimerRef.current);
			}
		};
	}, []);

	const resolvedRows = useMemo(
		() =>
			runs.map((run) => ({
				run,
				metrics: resolveRunMetricsAtThreshold(run, thresholdMode, sharedThreshold),
			})),
		[runs, thresholdMode, sharedThreshold]
	);

	const baselineMetrics = useMemo(() => {
		const found = resolvedRows.find((r) => r.run.run_id === baselineRunId);
		return found?.metrics ?? resolvedRows[0]?.metrics ?? null;
	}, [resolvedRows, baselineRunId]);

	const bestValues = useMemo(() => {
		const best: Partial<Record<keyof ResolvedComparisonMetrics, number>> = {};
		for (const col of KPI_COLUMNS) {
			if (!col.higherIsBetter) {
				continue;
			}
			const values = resolvedRows
				.map((r) => r.metrics[col.key])
				.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
			if (values.length > 0) {
				best[col.key] = Math.max(...values);
			}
		}
		return best;
	}, [resolvedRows]);

	const exportOptions = useMemo(
		() => ({ thresholdMode, sharedThreshold, sameDatasetArtifact }),
		[thresholdMode, sharedThreshold, sameDatasetArtifact]
	);

	const handleExportDownload = (fmt: 'csv' | 'md' | 'tex') => {
		if (fmt === 'csv') {
			triggerTextDownload(
				'model-comparison.csv',
				exportComparisonToCsv(runs, exportOptions),
				'text/csv;charset=utf-8'
			);
			return;
		}
		if (fmt === 'md') {
			triggerTextDownload(
				'model-comparison.md',
				exportComparisonToMarkdown(runs, exportOptions),
				'text/markdown;charset=utf-8'
			);
			return;
		}
		triggerTextDownload(
			'model-comparison.tex',
			exportComparisonToLatex(runs, exportOptions),
			'application/x-tex;charset=utf-8'
		);
	};

	const handleCopyFormat = async (fmt: 'csv' | 'md' | 'tex') => {
		const content =
			fmt === 'csv'
				? exportComparisonToCsv(runs, exportOptions)
				: fmt === 'md'
				? exportComparisonToMarkdown(runs, exportOptions)
				: exportComparisonToLatex(runs, exportOptions);
		try {
			if (navigator.clipboard?.writeText) {
				await navigator.clipboard.writeText(content);
			}
			setCopiedFormat(fmt);
			if (copyTimerRef.current !== null) {
				window.clearTimeout(copyTimerRef.current);
			}
			copyTimerRef.current = window.setTimeout(() => setCopiedFormat(null), 1500);
		} catch {
			setCopiedFormat(null);
		}
	};

	return (
		<div className="bg-dark-900 border border-dark-700/60 rounded-xl p-5 space-y-4">
			<div className="flex flex-wrap items-center justify-between gap-3 border-b border-dark-800 pb-3">
				<div className="flex items-center gap-2">
					<Trophy className="w-4 h-4 text-amber-400" />
					<h2 className="text-xs font-bold uppercase tracking-wider text-slate-200">
						Bảng xếp hạng hiệu năng &amp; Delta theo Baseline
					</h2>
				</div>

				<div className="flex flex-wrap items-center gap-2">
					<div className="inline-flex rounded-lg bg-dark-950 border border-dark-800 p-0.5 text-[11px]">
						<button
							type="button"
							onClick={() => onChangeThresholdMode('optimal')}
							className={`px-2.5 py-1 rounded-md font-medium transition ${
								thresholdMode === 'optimal'
									? 'bg-brand-600 text-white'
									: 'text-slate-400 hover:text-slate-200'
							}`}
						>
							Ngưỡng tối ưu riêng
						</button>
						<button
							type="button"
							onClick={() => onChangeThresholdMode('shared')}
							className={`px-2.5 py-1 rounded-md font-medium transition ${
								thresholdMode === 'shared'
									? 'bg-brand-600 text-white'
									: 'text-slate-400 hover:text-slate-200'
							}`}
						>
							Ngưỡng chung
						</button>
					</div>

					{thresholdMode === 'shared' && (
						<div className="flex items-center gap-2 px-2.5 py-1 rounded-lg bg-dark-950 border border-dark-800 text-[11px]">
							<Sliders className="w-3.5 h-3.5 text-brand-400" />
							<input
								type="range"
								min={0.05}
								max={0.95}
								step={0.01}
								aria-label="Thanh trượt ngưỡng chung"
								value={sharedThreshold}
								onChange={(e) => onChangeSharedThreshold(parseFloat(e.target.value))}
								className="w-24 accent-brand-500"
							/>
							<span className="font-mono font-bold text-slate-100 w-10 text-right">
								{sharedThreshold.toFixed(2)}
							</span>
						</div>
					)}

					<div className="flex items-center gap-1.5">
						{(['csv', 'md', 'tex'] as const).map((fmt) => (
							<div
								key={fmt}
								className="inline-flex items-center rounded-lg bg-dark-950 border border-dark-700 overflow-hidden"
							>
								<button
									type="button"
									onClick={() => handleExportDownload(fmt)}
									className="px-2 py-1 text-[11px] font-mono text-slate-200 hover:bg-dark-800 transition flex items-center gap-1"
									title={`Tải xuống ${fmt.toUpperCase()}`}
								>
									<Download className="w-3 h-3 text-brand-400" />
									<span>{fmt.toUpperCase()}</span>
								</button>
								<button
									type="button"
									onClick={() => void handleCopyFormat(fmt)}
									aria-label={`Sao chép ${fmt.toUpperCase()}`}
									className="px-1.5 py-1 border-l border-dark-800 text-slate-400 hover:text-slate-100 hover:bg-dark-800 transition"
								>
									{copiedFormat === fmt ? (
										<Check className="w-3 h-3 text-emerald-400" />
									) : (
										<Copy className="w-3 h-3" />
									)}
								</button>
							</div>
						))}
					</div>
				</div>
			</div>

			<div className="overflow-x-auto">
				<table className="w-full text-left border-collapse text-xs">
					<caption className="sr-only">Bảng xếp hạng chỉ số hiệu năng các lượt huấn luyện mô hình</caption>
					<thead>
						<tr className="border-b border-dark-800 text-[11px] font-bold uppercase tracking-wider text-slate-400 bg-dark-950/50">
							<th scope="col" className="py-2.5 px-3">Baseline</th>
							<th scope="col" className="py-2.5 px-3">Lượt chạy / Mô hình</th>
							<th scope="col" className="py-2.5 px-3 text-right">Ngưỡng</th>
							{KPI_COLUMNS.map((col) => (
								<th key={col.key} scope="col" className="py-2.5 px-3 text-right whitespace-nowrap">
									{col.label}
								</th>
							))}
						</tr>
					</thead>
					<tbody className="divide-y divide-dark-800/70">
						{resolvedRows.map(({ run, metrics }) => {
							const isBaseline = run.run_id === baselineRunId;
							return (
								<tr
									key={run.run_id}
									className={
										isBaseline ? 'bg-brand-500/10' : 'hover:bg-dark-800/40 transition'
									}
								>
									<td className="py-2.5 px-3">
										<label className="inline-flex items-center gap-1.5 cursor-pointer text-[11px] text-slate-300">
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
									<td className="py-2.5 px-3">
										<div className="flex items-center gap-2">
											<span className="font-semibold text-slate-100">
												{run.run_name}
											</span>
											{isBaseline && (
												<span className="px-1.5 py-0.5 rounded bg-brand-500/15 border border-brand-500/30 text-[10px] font-mono text-brand-300">
													Baseline
												</span>
											)}
										</div>
										<div className="text-[11px] text-slate-400">
											{run.display_name || run.model_name || '—'}
											{run.version_semver ? ` · ${formatModelVersion(run.version_semver)}` : ''}
										</div>
									</td>
									<td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-300">
										{metrics.threshold.toFixed(2)}
									</td>
									{KPI_COLUMNS.map((col) => {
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
											col.higherIsBetter &&
											val !== null &&
											bestVal !== undefined &&
											Math.abs(val - bestVal) < 1e-9;

										const formatted =
											val === null
												? '—'
												: col.isDuration
												? `${Math.round(val)}s`
												: val.toFixed(col.decimals);

										const deltaText =
											delta === null
												? null
												: col.isDuration
												? `${delta >= 0 ? '+' : ''}${Math.round(delta)}s`
												: `${delta >= 0 ? '+' : ''}${delta.toFixed(col.decimals)}`;

										const deltaPositiveGood = col.higherIsBetter
											? (delta ?? 0) > 0
											: (delta ?? 0) < 0;

										return (
											<td
												key={col.key}
												className="py-2.5 px-3 text-right font-mono tabular-nums align-top"
											>
												<div
													className={
														isBest
															? 'font-bold text-emerald-400'
															: 'text-slate-100'
													}
												>
													{formatted}
												</div>
												{deltaText !== null && delta !== 0 && (
													<div
														className={`text-[10px] ${
															deltaPositiveGood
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
								</tr>
							);
						})}
					</tbody>
				</table>
			</div>
		</div>
	);
};
