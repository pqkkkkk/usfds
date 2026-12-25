import type {
	ComparableArtifactSummary,
	ComparableTrainingRunItem,
	ThresholdGridPoint,
} from '@/types/model';

export type ThresholdComparisonMode =
	| 'optimal'
	| 'best_f1'
	| 'best_f2'
	| 'best_mcc'
	| 'fpr_1'
	| 'fpr_5'
	| 'shared';

export interface ResolvedComparisonMetrics {
	threshold: number;
	pr_auc: number | null;
	roc_auc: number | null;
	auc_pr_card: number | null;
	pr_auc_at_0_2: number | null;
	precision: number | null;
	recall: number | null;
	f1_score: number | null;
	f2_score: number | null;
	mcc: number | null;
	best_mcc: number | null;
	fpr: number | null;
	recall_at_fpr_1: number | null;
	recall_at_fpr_5: number | null;
	precision_at_100: number | null;
	cp_at_100: number | null;
	duration_seconds: number | null;
	tp: number | null;
	fp: number | null;
	fn: number | null;
	tn: number | null;
}

export interface ConfigDiffRow {
	key: string;
	label: string;
	group: 'dataset' | 'features' | 'preprocessing' | 'hyperparameters';
	values: Record<string, string>;
	featureDetails?: Record<string, string[]>;
	differs: boolean;
}

export interface ComparisonExportOptions {
	thresholdMode: ThresholdComparisonMode;
	sharedThreshold: number;
	sameDatasetArtifact: boolean;
}

function asFiniteNumber(val: unknown): number | null {
	return typeof val === 'number' && Number.isFinite(val) ? val : null;
}

function computeFpr(fp: number | null, tn: number | null): number | null {
	if (fp === null || tn === null) {
		return null;
	}
	const denom = fp + tn;
	return denom > 0 ? fp / denom : null;
}

export function interpolateRocRecallAtFpr(
	rocCurve: { fpr?: number[]; tpr?: number[] } | null | undefined,
	targetFpr: number
): number | null {
	const fprs = rocCurve?.fpr;
	const tprs = rocCurve?.tpr;
	if (!Array.isArray(fprs) || !Array.isArray(tprs) || fprs.length < 2 || fprs.length !== tprs.length) {
		return null;
	}
	const pairs = fprs
		.map((fpr, idx) => ({ fpr: Number(fpr), tpr: Number(tprs[idx]) }))
		.filter((p) => Number.isFinite(p.fpr) && Number.isFinite(p.tpr))
		.sort((a, b) => a.fpr - b.fpr || a.tpr - b.tpr);
	if (pairs.length < 2) {
		return null;
	}
	if (targetFpr <= pairs[0].fpr) {
		return pairs[0].tpr;
	}
	const last = pairs[pairs.length - 1];
	if (targetFpr >= last.fpr) {
		return last.tpr;
	}
	for (let i = 1; i < pairs.length; i++) {
		if (pairs[i].fpr >= targetFpr) {
			const left = pairs[i - 1];
			const right = pairs[i];
			const span = right.fpr - left.fpr;
			const ratio = span > 0 ? (targetFpr - left.fpr) / span : 0;
			return left.tpr + (right.tpr - left.tpr) * ratio;
		}
	}
	return last.tpr;
}

export function findGridPointAtMaxFpr(
	grid: ThresholdGridPoint[] | undefined,
	maxFpr: number
): ThresholdGridPoint | null {
	if (!Array.isArray(grid) || grid.length === 0) {
		return null;
	}
	const candidates = grid.filter((pt) => {
		const fpr = computeFpr(asFiniteNumber(pt.fp), asFiniteNumber(pt.tn));
		return fpr !== null && fpr <= maxFpr + 1e-9;
	});
	if (candidates.length === 0) {
		return null;
	}
	return candidates.reduce((best, pt) => {
		if (pt.recall > best.recall + 1e-9) {
			return pt;
		}
		if (Math.abs(pt.recall - best.recall) <= 1e-9 && pt.f1_score > best.f1_score) {
			return pt;
		}
		return best;
	}, candidates[0]);
}

function findMaxPointByField(
	grid: ThresholdGridPoint[] | undefined,
	field: 'f1_score' | 'f2_score' | 'mcc'
): ThresholdGridPoint | null {
	if (!Array.isArray(grid) || grid.length === 0) {
		return null;
	}
	const valid = grid.filter((pt) => typeof pt[field] === 'number' && Number.isFinite(pt[field]));
	if (valid.length === 0) {
		return null;
	}
	return valid.reduce((best, pt) => ((pt[field] ?? -Infinity) > (best[field] ?? -Infinity) ? pt : best), valid[0]);
}

function interpolateGridMetrics(
	grid: ThresholdGridPoint[],
	targetThreshold: number
): ThresholdGridPoint | null {
	if (!Array.isArray(grid) || grid.length === 0) {
		return null;
	}
	const sorted = [...grid].sort((a, b) => a.threshold - b.threshold);
	if (targetThreshold <= sorted[0].threshold) {
		return sorted[0];
	}
	const last = sorted[sorted.length - 1];
	if (targetThreshold >= last.threshold) {
		return last;
	}
	for (let i = 0; i < sorted.length - 1; i++) {
		const left = sorted[i];
		const right = sorted[i + 1];
		if (targetThreshold === left.threshold) {
			return left;
		}
		if (targetThreshold === right.threshold) {
			return right;
		}
		if (targetThreshold > left.threshold && targetThreshold < right.threshold) {
			const span = right.threshold - left.threshold;
			const ratio = span > 0 ? (targetThreshold - left.threshold) / span : 0;
			const lerp = (a?: number, b?: number): number => {
				const va = typeof a === 'number' ? a : 0;
				const vb = typeof b === 'number' ? b : 0;
				return va + (vb - va) * ratio;
			};
			return {
				threshold: targetThreshold,
				precision: lerp(left.precision, right.precision),
				recall: lerp(left.recall, right.recall),
				f1_score: lerp(left.f1_score, right.f1_score),
				f2_score: lerp(left.f2_score, right.f2_score),
				accuracy: lerp(left.accuracy, right.accuracy),
				mcc:
					typeof left.mcc === 'number' && typeof right.mcc === 'number'
						? lerp(left.mcc, right.mcc)
						: left.mcc ?? right.mcc,
				tp: Math.round(lerp(left.tp, right.tp)),
				fp: Math.round(lerp(left.fp, right.fp)),
				fn: Math.round(lerp(left.fn, right.fn)),
				tn: Math.round(lerp(left.tn, right.tn)),
			};
		}
	}
	return sorted[0];
}

function buildMetricsFromGridPoint(
	point: ThresholdGridPoint | null,
	threshold: number,
	base: {
		pr_auc: number | null;
		roc_auc: number | null;
		auc_pr_card: number | null;
		pr_auc_at_0_2: number | null;
		recall_at_fpr_1: number | null;
		recall_at_fpr_5: number | null;
		precision_at_100: number | null;
		cp_at_100: number | null;
		duration_seconds: number | null;
	}
): ResolvedComparisonMetrics {
	const tp = point ? asFiniteNumber(point.tp) : null;
	const fp = point ? asFiniteNumber(point.fp) : null;
	const fn = point ? asFiniteNumber(point.fn) : null;
	const tn = point ? asFiniteNumber(point.tn) : null;
	const mccVal = point ? asFiniteNumber(point.mcc) : null;
	return {
		threshold,
		...base,
		precision: point ? asFiniteNumber(point.precision) : null,
		recall: point ? asFiniteNumber(point.recall) : null,
		f1_score: point ? asFiniteNumber(point.f1_score) : null,
		f2_score: point ? asFiniteNumber(point.f2_score) : null,
		mcc: mccVal,
		best_mcc: mccVal,
		fpr: computeFpr(fp, tn),
		tp,
		fp,
		fn,
		tn,
	};
}

export function resolveRunMetricsAtThreshold(
	run: ComparableTrainingRunItem,
	mode: ThresholdComparisonMode,
	sharedThreshold: number
): ResolvedComparisonMetrics {
	const cm = run.custom_metrics ?? {};
	const base = {
		pr_auc: asFiniteNumber(cm.pr_auc),
		roc_auc: asFiniteNumber(cm.roc_auc),
		auc_pr_card: asFiniteNumber(cm.auc_pr_card),
		pr_auc_at_0_2: asFiniteNumber(cm.pr_auc_at_0_2 ?? cm.precision_at_0_2_recall),
		recall_at_fpr_1: interpolateRocRecallAtFpr(cm.roc_curve, 0.01),
		recall_at_fpr_5: interpolateRocRecallAtFpr(cm.roc_curve, 0.05),
		precision_at_100: asFiniteNumber(cm.precision_at_100),
		cp_at_100: asFiniteNumber(cm.cp_at_100),
		duration_seconds: asFiniteNumber(run.duration_seconds),
	};
	const grid = cm.threshold_tuning_grid ?? [];

	if (mode === 'shared') {
		const point = interpolateGridMetrics(grid, sharedThreshold);
		return buildMetricsFromGridPoint(point, sharedThreshold, base);
	}

	if (mode === 'fpr_1' || mode === 'fpr_5') {
		const point = findGridPointAtMaxFpr(grid, mode === 'fpr_1' ? 0.01 : 0.05);
		return buildMetricsFromGridPoint(point, point?.threshold ?? sharedThreshold, base);
	}

	if (mode === 'best_f2') {
		const point = cm.recommended_thresholds?.best_f2 ?? findMaxPointByField(grid, 'f2_score');
		if (point) {
			return buildMetricsFromGridPoint(point, point.threshold, base);
		}
	}

	if (mode === 'best_mcc') {
		const point = cm.recommended_thresholds?.best_mcc ?? findMaxPointByField(grid, 'mcc');
		if (point) {
			return buildMetricsFromGridPoint(point, point.threshold, base);
		}
	}

	const bestF1 = cm.recommended_thresholds?.best_f1;
	const optimalThreshold =
		asFiniteNumber(run.recommended_threshold) ??
		asFiniteNumber(bestF1?.threshold) ??
		asFiniteNumber(run.default_threshold) ??
		0.5;
	const optimalGridPoint = interpolateGridMetrics(grid, optimalThreshold);
	const exactBestF1Matches =
		bestF1 !== undefined && Math.abs(bestF1.threshold - optimalThreshold) < 1e-6;
	const activePoint = exactBestF1Matches ? bestF1 : optimalGridPoint;
	const conf = cm.confusion_matrix;
	const tp = asFiniteNumber(activePoint?.tp ?? conf?.tp);
	const fp = asFiniteNumber(activePoint?.fp ?? conf?.fp);
	const fn = asFiniteNumber(activePoint?.fn ?? conf?.fn);
	const tn = asFiniteNumber(activePoint?.tn ?? conf?.tn);
	const resolvedMcc = asFiniteNumber(activePoint?.mcc ?? cm.mcc);

	return {
		threshold: optimalThreshold,
		...base,
		precision: asFiniteNumber(activePoint?.precision ?? cm.precision),
		recall: asFiniteNumber(activePoint?.recall ?? cm.recall),
		f1_score: asFiniteNumber(
			(exactBestF1Matches ? bestF1?.f1_score : undefined) ??
				optimalGridPoint?.f1_score ??
				cm.f1_score ??
				bestF1?.f1_score
		),
		f2_score: asFiniteNumber(
			(exactBestF1Matches ? bestF1?.f2_score : undefined) ??
				optimalGridPoint?.f2_score ??
				cm.f2_score ??
				bestF1?.f2_score
		),
		mcc: resolvedMcc,
		best_mcc: asFiniteNumber(cm.best_mcc ?? bestF1?.mcc ?? optimalGridPoint?.mcc ?? cm.mcc),
		fpr: computeFpr(fp, tn),
		tp,
		fp,
		fn,
		tn,
	};
}

const CONFIG_KEY_LABELS: Record<string, string> = {
	dataset_artifact: 'Tập dữ liệu',
	selected_features: 'Đặc trưng đã chọn',
	'preprocessing_config.imputation.numeric_strategy': 'Điền thiếu (Số)',
	'preprocessing_config.imputation.numeric_fill_value': 'Giá trị điền (Số)',
	'preprocessing_config.imputation.categorical_strategy': 'Điền thiếu (Phân loại)',
	'preprocessing_config.imputation.categorical_fill_value': 'Giá trị điền (Phân loại)',
	'preprocessing_config.outlier_clipping.enabled': 'Cắt ngoại lai',
	'preprocessing_config.outlier_clipping.lower_percentile': 'Phân vị dưới',
	'preprocessing_config.outlier_clipping.upper_percentile': 'Phân vị trên',
	'preprocessing_config.scaler': 'Chuẩn hóa số',
	'preprocessing_config.categorical_encoder': 'Mã hóa phân loại',
	'preprocessing_config.max_categories': 'Số nhãn tối đa',
	'preprocessing_config.dim_reduction.method': 'Giảm chiều',
	'preprocessing_config.dim_reduction.n_components': 'Số thành phần PCA',
	'preprocessing_config.dim_reduction.k_features': 'Số đặc trưng giữ lại',
	'preprocessing_config.resampling.method': 'Cân bằng lớp',
	'preprocessing_config.resampling.sampling_strategy': 'Tỷ lệ lấy mẫu',
	'preprocessing_config.resampling.random_state': 'Hạt giống ngẫu nhiên',
	'preprocessing_config.validation.val_ratio': 'Tỷ lệ kiểm định',
	'preprocessing_config.validation.early_stopping_patience': 'Dừng sớm (Patience)',
};

function getFriendlyConfigLabel(key: string): string {
	if (CONFIG_KEY_LABELS[key]) {
		return CONFIG_KEY_LABELS[key];
	}
	return key.replace(/^hyperparameters\./, '').replace(/^preprocessing_config\./, '');
}

function flattenConfigObject(
	prefix: string,
	obj: unknown,
	out: Record<string, string>
): void {
	if (obj === null || obj === undefined) {
		return;
	}
	if (Array.isArray(obj)) {
		out[prefix] = JSON.stringify(obj);
		return;
	}
	if (typeof obj !== 'object') {
		out[prefix] = String(obj);
		return;
	}
	for (const [k, v] of Object.entries(obj as Record<string, unknown>)) {
		const path = prefix ? `${prefix}.${k}` : k;
		if (v !== null && typeof v === 'object' && !Array.isArray(v)) {
			flattenConfigObject(path, v, out);
		} else {
			out[path] = Array.isArray(v) ? JSON.stringify(v) : v === null || v === undefined ? '—' : String(v);
		}
	}
}

export function buildConfigDiffRows(
	runs: ComparableTrainingRunItem[],
	artifactsSummary: Record<string, ComparableArtifactSummary>
): ConfigDiffRow[] {
	const datasetValues: Record<string, string> = {};
	const featureValues: Record<string, string> = {};
	const featureDetails: Record<string, string[]> = {};
	const prepFlatByRun: Record<string, Record<string, string>> = {};
	const hpFlatByRun: Record<string, Record<string, string>> = {};
	const prepKeys = new Set<string>();
	const hpKeys = new Set<string>();

	for (const run of runs) {
		const artSummary = run.dataset_artifact_id
			? artifactsSummary[run.dataset_artifact_id]
			: undefined;
		const dsName = artSummary?.dataset_name || run.dataset_name || '—';
		const artShort = run.dataset_artifact_id ? run.dataset_artifact_id.slice(0, 8) : '—';
		datasetValues[run.run_id] =
			run.dataset_artifact_id ? `${dsName} (${artShort})` : '—';

		if (run.selected_features && run.selected_features.length > 0) {
			featureValues[run.run_id] = `${run.selected_features.length} cột`;
			featureDetails[run.run_id] = run.selected_features;
		} else {
			featureValues[run.run_id] = 'Toàn bộ đặc trưng ML';
		}

		const prepMap: Record<string, string> = {};
		flattenConfigObject('preprocessing_config', run.preprocessing_config || {}, prepMap);
		prepFlatByRun[run.run_id] = prepMap;
		for (const k of Object.keys(prepMap)) {
			prepKeys.add(k);
		}

		const hpMap: Record<string, string> = {};
		flattenConfigObject('hyperparameters', run.hyperparameters || {}, hpMap);
		hpFlatByRun[run.run_id] = hpMap;
		for (const k of Object.keys(hpMap)) {
			hpKeys.add(k);
		}
	}

	const rows: ConfigDiffRow[] = [];
	const pushRow = (
		key: string,
		group: ConfigDiffRow['group'],
		values: Record<string, string>,
		details?: Record<string, string[]>
	) => {
		const compareValues =
			key === 'selected_features' && details
				? runs.map((r) => (details[r.run_id] ? details[r.run_id].join(',') : values[r.run_id] ?? '—'))
				: runs.map((r) => values[r.run_id] ?? '—');
		const distinct = new Set(compareValues);
		rows.push({
			key,
			label: getFriendlyConfigLabel(key),
			group,
			values,
			featureDetails: details,
			differs: distinct.size > 1,
		});
	};

	pushRow('dataset_artifact', 'dataset', datasetValues);
	pushRow('selected_features', 'features', featureValues, featureDetails);

	for (const key of Array.from(prepKeys).sort()) {
		const values: Record<string, string> = {};
		for (const run of runs) {
			values[run.run_id] = prepFlatByRun[run.run_id]?.[key] ?? '—';
		}
		pushRow(key, 'preprocessing', values);
	}

	for (const key of Array.from(hpKeys).sort()) {
		const values: Record<string, string> = {};
		for (const run of runs) {
			values[run.run_id] = hpFlatByRun[run.run_id]?.[key] ?? '—';
		}
		pushRow(key, 'hyperparameters', values);
	}

	return rows;
}

interface MetricExportColumn {
	key: keyof ResolvedComparisonMetrics;
	label: string;
	decimals: number;
	isHigherBetter?: boolean;
}

const EXPORT_METRICS: MetricExportColumn[] = [
	{ key: 'threshold', label: 'Ngưỡng', decimals: 2 },
	{ key: 'pr_auc', label: 'PR-AUC', decimals: 4, isHigherBetter: true },
	{ key: 'roc_auc', label: 'ROC-AUC', decimals: 4, isHigherBetter: true },
	{ key: 'auc_pr_card', label: 'AUC-PR Thẻ', decimals: 4, isHigherBetter: true },
	{ key: 'pr_auc_at_0_2', label: 'PR-AUC@0.2R', decimals: 4, isHigherBetter: true },
	{ key: 'precision', label: 'Precision', decimals: 4, isHigherBetter: true },
	{ key: 'recall', label: 'Recall', decimals: 4, isHigherBetter: true },
	{ key: 'f1_score', label: 'F1', decimals: 4, isHigherBetter: true },
	{ key: 'f2_score', label: 'F2', decimals: 4, isHigherBetter: true },
	{ key: 'best_mcc', label: 'Best MCC', decimals: 4, isHigherBetter: true },
	{ key: 'fpr', label: 'FPR', decimals: 4 },
	{ key: 'recall_at_fpr_1', label: 'Recall@FPR1%', decimals: 4, isHigherBetter: true },
	{ key: 'precision_at_100', label: 'P@100', decimals: 4, isHigherBetter: true },
	{ key: 'cp_at_100', label: 'CP@100', decimals: 4, isHigherBetter: true },
	{ key: 'duration_seconds', label: 'Thời lượng (s)', decimals: 0 },
];

function computeBestPerMetric(
	resolvedByRun: Array<{ run: ComparableTrainingRunItem; metrics: ResolvedComparisonMetrics }>
): Partial<Record<keyof ResolvedComparisonMetrics, number>> {
	const best: Partial<Record<keyof ResolvedComparisonMetrics, number>> = {};
	for (const col of EXPORT_METRICS) {
		if (!col.isHigherBetter) {
			continue;
		}
		const nums = resolvedByRun
			.map((r) => r.metrics[col.key])
			.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
		if (nums.length > 0) {
			best[col.key] = Math.max(...nums);
		}
	}
	return best;
}

function formatMetricCell(val: number | null, decimals: number): string {
	if (val === null || !Number.isFinite(val)) {
		return '—';
	}
	return decimals === 0 ? `${Math.round(val)}` : val.toFixed(decimals);
}

function escapeCsvCell(raw: string, protectFormula = false): string {
	const safe =
		protectFormula && /^[=+@\t\r]/.test(raw)
			? `'${raw}`
			: raw;
	const escaped = safe.replace(/"/g, '""');
	return `"${escaped}"`;
}

function escapeMarkdownCell(raw: string): string {
	return raw.replace(/\|/g, '\\|').replace(/[\r\n]+/g, ' ');
}

const LATEX_ESCAPE_MAP: Record<string, string> = {
	'\\': '\\textbackslash{}',
	_: '\\_',
	'%': '\\%',
	'&': '\\&',
	'#': '\\#',
	$: '\\$',
	'{': '\\{',
	'}': '\\}',
	'^': '\\^{}',
	'~': '\\~{}',
};

export function escapeLatexText(raw: string): string {
	return raw.replace(/[\\_%&#${}^~]/g, (ch) => LATEX_ESCAPE_MAP[ch] ?? ch);
}

export function exportComparisonToCsv(
	runs: ComparableTrainingRunItem[],
	options: ComparisonExportOptions
): string {
	const rowsData = runs.map((run) => ({
		run,
		metrics: resolveRunMetricsAtThreshold(run, options.thresholdMode, options.sharedThreshold),
	}));
	const headers = ['Run', 'Mô hình', ...EXPORT_METRICS.map((m) => m.label)];
	const lines: string[] = [headers.map((h) => escapeCsvCell(h)).join(',')];

	for (const { run, metrics } of rowsData) {
		const textCells = [
			escapeCsvCell(run.run_name, true),
			escapeCsvCell(run.display_name || run.model_name || '—', true),
		];
		const numericCells = EXPORT_METRICS.map((m) =>
			escapeCsvCell(formatMetricCell(metrics[m.key], m.decimals))
		);
		lines.push([...textCells, ...numericCells].join(','));
	}
	if (!options.sameDatasetArtifact) {
		lines.push(
			escapeCsvCell(
				'Cảnh báo: Các mô hình được đánh giá trên tập dữ liệu khác nhau.'
			)
		);
	}
	return lines.join('\n');
}

export function exportComparisonToMarkdown(
	runs: ComparableTrainingRunItem[],
	options: ComparisonExportOptions
): string {
	const rowsData = runs.map((run) => ({
		run,
		metrics: resolveRunMetricsAtThreshold(run, options.thresholdMode, options.sharedThreshold),
	}));
	const best = computeBestPerMetric(rowsData);

	const lines: string[] = [];
	if (!options.sameDatasetArtifact) {
		lines.push(
			'> **Cảnh báo:** Các mô hình được đánh giá trên tập dữ liệu khác nhau; không nên so sánh trực tiếp như cùng benchmark.\n'
		);
	}

	const headers = ['Run', 'Mô hình', ...EXPORT_METRICS.map((m) => m.label)];
	lines.push(`| ${headers.join(' | ')} |`);
	lines.push(`| ${headers.map(() => '---').join(' | ')} |`);

	for (const { run, metrics } of rowsData) {
		const metricCells = EXPORT_METRICS.map((col) => {
			const val = metrics[col.key];
			const formatted = formatMetricCell(val, col.decimals);
			const bestVal = best[col.key];
			if (
				col.isHigherBetter &&
				val !== null &&
				bestVal !== undefined &&
				Math.abs(val - bestVal) < 1e-9
			) {
				return `**${formatted}**`;
			}
			return formatted;
		});
		const row = [
			escapeMarkdownCell(run.run_name),
			escapeMarkdownCell(run.display_name || run.model_name || '—'),
			...metricCells,
		];
		lines.push(`| ${row.join(' | ')} |`);
	}

	return lines.join('\n');
}

export function exportComparisonToLatex(
	runs: ComparableTrainingRunItem[],
	options: ComparisonExportOptions
): string {
	const rowsData = runs.map((run) => ({
		run,
		metrics: resolveRunMetricsAtThreshold(run, options.thresholdMode, options.sharedThreshold),
	}));
	const best = computeBestPerMetric(rowsData);
	const colSpec = `ll${'r'.repeat(EXPORT_METRICS.length)}`;

	const lines: string[] = [];
	if (!options.sameDatasetArtifact) {
		lines.push(
			'% Cảnh báo: Các mô hình được đánh giá trên tập dữ liệu khác nhau.'
		);
	}
	lines.push('\\begin{table}[htbp]');
	lines.push('\\centering');
	lines.push('\\caption{So sánh hiệu năng các lượt huấn luyện mô hình}');
	lines.push(`\\begin{tabular}{${colSpec}}`);
	lines.push('\\toprule');
	const headerCols = [
		'Run',
		'Mô hình',
		...EXPORT_METRICS.map((m) => escapeLatexText(m.label)),
	];
	lines.push(`${headerCols.join(' & ')} \\\\`);
	lines.push('\\midrule');

	for (const { run, metrics } of rowsData) {
		const metricCells = EXPORT_METRICS.map((col) => {
			const val = metrics[col.key];
			const formatted = formatMetricCell(val, col.decimals);
			const bestVal = best[col.key];
			if (
				col.isHigherBetter &&
				val !== null &&
				bestVal !== undefined &&
				Math.abs(val - bestVal) < 1e-9
			) {
				return `\\textbf{${formatted}}`;
			}
			return formatted === '—' ? '--' : formatted;
		});
		const cells = [
			escapeLatexText(run.run_name),
			escapeLatexText(run.display_name || run.model_name || '--'),
			...metricCells,
		];
		lines.push(`${cells.join(' & ')} \\\\`);
	}

	lines.push('\\bottomrule');
	lines.push('\\end{tabular}');
	lines.push('\\end{table}');
	return lines.join('\n');
}

export function triggerTextDownload(
	filename: string,
	content: string,
	mimeType = 'text/plain;charset=utf-8'
): void {
	const blob = new Blob([content], { type: mimeType });
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement('a');
	anchor.href = url;
	anchor.download = filename;
	document.body.appendChild(anchor);
	anchor.click();
	document.body.removeChild(anchor);
	URL.revokeObjectURL(url);
}
