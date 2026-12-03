import { describe, expect, it } from 'vitest';
import type { CustomReportCatalog, CustomReportRow } from '@/types';
import { buildChartDataset, describeSpecIssue, emptySpec, formatCustomValue, normalizeSpec } from './customReport';

const CATALOG = {
	dimensions: [
		{ key: 'final_action', kind: 'category', high_cardinality: false },
		{ key: 'tx_date', kind: 'time', high_cardinality: false },
		{ key: 'merchant_id', kind: 'category', high_cardinality: true },
	],
	limits: { max_high_cardinality_row_limit: 50 },
} as unknown as CustomReportCatalog;

describe('custom report utils', () => {
	it('normalizeSpec forces measure sort and lower limit for high-cardinality dimensions', () => {
		const next = normalizeSpec({ ...emptySpec(), dimensions: ['merchant_id'], limit: 200 }, CATALOG);
		expect(next.limit).toBe(50);
		expect(next.sort).toEqual({ key: 'tx_count', direction: 'desc' });
	});

	it('normalizeSpec drops a sort key that is no longer selected', () => {
		const next = normalizeSpec({ ...emptySpec(), sort: { key: 'total_amount', direction: 'asc' } }, CATALOG);
		expect(next.sort).toBeUndefined();
	});

	it('describeSpecIssue mirrors the chart rules', () => {
		expect(describeSpecIssue({ ...emptySpec(), measures: [] }, CATALOG)).toMatch(/chỉ số/);
		expect(describeSpecIssue({ ...emptySpec(), chart_type: 'KPI' }, CATALOG)).toMatch(/KPI/);
		expect(describeSpecIssue({ ...emptySpec(), chart_type: 'LINE' }, CATALOG)).toMatch(/thời gian/);
		expect(describeSpecIssue({ ...emptySpec(), chart_type: 'LINE', dimensions: ['tx_date'] }, CATALOG)).toBeNull();
		expect(describeSpecIssue({ ...emptySpec(), chart_type: 'PIE', measures: ['tx_count', 'total_amount'] }, CATALOG)).toMatch(/tròn/);
	});

	it('formatCustomValue renders nulls as a dash and formats by kind', () => {
		expect(formatCustomValue(null, 'rate')).toBe('—');
		expect(formatCustomValue(0.25, 'rate')).toBe('25.00%');
		expect(formatCustomValue(0.12345, 'score')).toBe('0.123');
		expect(formatCustomValue('ALLOW', 'text')).toBe('ALLOW');
	});

	it('buildChartDataset pivots the second dimension into series', () => {
		const rows = [
			{ day: 'A', action: 'ALLOW', n: 1, is_small_sample: false },
			{ day: 'A', action: 'REJECT', n: 2, is_small_sample: false },
			{ day: 'B', action: 'ALLOW', n: 3, is_small_sample: false },
		] as CustomReportRow[];
		expect(buildChartDataset(rows, ['day', 'action'], 'n')).toEqual({
			data: [{ x: 'A', ALLOW: 1, REJECT: 2 }, { x: 'B', ALLOW: 3 }],
			series: ['ALLOW', 'REJECT'],
		});
		expect(buildChartDataset(rows.slice(0, 1), ['day'], 'n')).toEqual({ data: [{ x: 'A', n: 1 }], series: ['n'] });
	});
});
