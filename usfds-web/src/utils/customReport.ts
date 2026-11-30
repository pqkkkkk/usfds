import type {
	CustomReportCatalog,
	CustomReportRow,
	CustomReportSpec,
	CustomValueFormat,
} from '@/types';
import { formatNumber, formatPercent } from './formatters';

export const EMPTY_VALUE = '—';

export function emptySpec(): CustomReportSpec {
	return {
		measures: ['tx_count'],
		dimensions: ['final_action'],
		time_grain: 'day',
		filters: [],
		limit: 100,
		chart_type: 'BAR',
	};
}

/**
 * Keeps a draft spec consistent after the user changes it: high-cardinality dimensions force a measure sort and a
 * smaller limit, and a sort key that is no longer selected is dropped. The server remains the authority (400 on violations).
 */
export function normalizeSpec(spec: CustomReportSpec, catalog?: CustomReportCatalog): CustomReportSpec {
	const next: CustomReportSpec = { ...spec };
	const selected = [...next.measures, ...next.dimensions];
	if (next.sort && !selected.includes(next.sort.key)) {
		delete next.sort;
	}
	const hasHighCardinality = next.dimensions.some(
		(key) => catalog?.dimensions.find((d) => d.key === key)?.high_cardinality
	);
	if (hasHighCardinality && catalog) {
		next.limit = Math.min(next.limit, catalog.limits.max_high_cardinality_row_limit);
		if (!next.sort || !next.measures.includes(next.sort.key)) {
			next.sort = { key: next.measures[0], direction: 'desc' };
		}
	}
	return next;
}

/** Client-side mirror of the server chart rules; returns a Vietnamese hint or null when the draft can run. */
export function describeSpecIssue(spec: CustomReportSpec, catalog?: CustomReportCatalog): string | null {
	if (spec.measures.length === 0) {
		return 'Chọn ít nhất 1 chỉ số.';
	}
	if (spec.filters.some((f) => f.values.length === 0)) {
		return 'Mỗi bộ lọc cần ít nhất 1 giá trị.';
	}
	const dimCount = spec.dimensions.length;
	switch (spec.chart_type) {
		case 'KPI':
			if (dimCount > 0) return 'Biểu đồ KPI không dùng chiều phân tích.';
			break;
		case 'BAR':
			if (dimCount === 0) return 'Biểu đồ cột cần ít nhất 1 chiều phân tích.';
			break;
		case 'LINE': {
			if (dimCount === 0) return 'Biểu đồ đường cần ít nhất 1 chiều phân tích.';
			const first = catalog?.dimensions.find((d) => d.key === spec.dimensions[0]);
			if (first && first.kind !== 'time') {
				return 'Biểu đồ đường cần chiều đầu tiên là thời gian (ngày giao dịch hoặc giờ).';
			}
			break;
		}
		case 'PIE':
			if (dimCount !== 1 || spec.measures.length !== 1) {
				return 'Biểu đồ tròn cần đúng 1 chiều và 1 chỉ số.';
			}
			break;
		default:
			break;
	}
	return null;
}

export function formatCustomValue(value: string | number | boolean | null | undefined, format: CustomValueFormat): string {
	if (value === null || value === undefined || value === '') return EMPTY_VALUE;
	if (typeof value !== 'number') return String(value);
	switch (format) {
		case 'count':
			return formatNumber(value);
		case 'currency':
			return `$${new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 2 }).format(value)}`;
		case 'rate':
			return formatPercent(value, 2);
		case 'score':
			return value.toFixed(3);
		default:
			return String(value);
	}
}

export interface ChartDataset {
	data: Record<string, string | number | null>[];
	series: string[];
}

/**
 * Shapes rows for a Recharts chart of one measure. One dimension -> one series; two dimensions -> the second
 * dimension's values become the series (first-appearance order, so the server's sort is preserved).
 */
export function buildChartDataset(rows: CustomReportRow[], dimensionKeys: string[], measureKey: string): ChartDataset {
	const [xKey, seriesKey] = dimensionKeys;
	if (!seriesKey) {
		return {
			data: rows.map((row) => ({ x: String(row[xKey]), [measureKey]: asNumber(row[measureKey]) })),
			series: [measureKey],
		};
	}
	const series: string[] = [];
	const byX = new Map<string, Record<string, string | number | null>>();
	for (const row of rows) {
		const x = String(row[xKey]);
		const name = String(row[seriesKey]);
		if (!series.includes(name)) series.push(name);
		const entry = byX.get(x) ?? { x };
		entry[name] = asNumber(row[measureKey]);
		byX.set(x, entry);
	}
	return { data: [...byX.values()], series };
}

function asNumber(value: string | number | boolean | null | undefined): number | null {
	return typeof value === 'number' ? value : null;
}
