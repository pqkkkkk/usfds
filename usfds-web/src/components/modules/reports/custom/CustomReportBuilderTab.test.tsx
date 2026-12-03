import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { beforeAll, describe, expect, it } from 'vitest';
import { renderWithProviders } from '@/test/renderWithProviders';
import { API, server } from '@/test/server';
import type { CustomReportCatalog, CustomReportResult, SavedCustomReport } from '@/types';
import { CustomReportBuilderTab } from './CustomReportBuilderTab';

const PROJECT_ID = '11111111-1111-1111-1111-111111111111';

beforeAll(() => {
	if (typeof globalThis.ResizeObserver === 'undefined') {
		globalThis.ResizeObserver = class ResizeObserver {
			observe() {}
			unobserve() {}
			disconnect() {}
		};
	}
});

const CATALOG: CustomReportCatalog = {
	spec_version: 1,
	measures: [
		{ key: 'tx_count', label: 'Số giao dịch', format: 'count', description: 'Số giao dịch duy nhất.', requires_label: false, has_sample_size: false },
		{ key: 'total_amount', label: 'Tổng giá trị', format: 'currency', description: 'Tổng số tiền.', requires_label: false, has_sample_size: false },
		{ key: 'labeled_fraud_rate', label: 'Tỷ lệ gian lận (trên giao dịch có nhãn)', format: 'rate', description: 'Gian lận / có nhãn.', requires_label: true, has_sample_size: true },
	],
	dimensions: [
		{ key: 'final_action', label: 'Quyết định cuối', description: 'ALLOW / REVIEW / REJECT.', kind: 'category', high_cardinality: false, options: [{ value: 'ALLOW', label: 'ALLOW' }, { value: 'REVIEW', label: 'REVIEW' }, { value: 'REJECT', label: 'REJECT' }] },
		{ key: 'tx_date', label: 'Ngày giao dịch', description: 'Theo ngày.', kind: 'time', high_cardinality: false, options: null },
		{ key: 'merchant_id', label: 'Merchant', description: 'Merchant.', kind: 'category', high_cardinality: true, options: null },
	],
	chart_types: ['KPI', 'BAR', 'LINE', 'PIE', 'TABLE'],
	time_grains: ['day', 'week', 'month'],
	filter_ops: ['eq', 'in', 'not_in'],
	limits: {
		max_measures: 3, max_dimensions: 2, max_filters: 5, max_filter_values: 100, default_row_limit: 100,
		max_row_limit: 500, max_high_cardinality_row_limit: 50, small_sample_threshold: 30,
	},
};

const RESULT: CustomReportResult = {
	columns: [
		{ key: 'final_action', label: 'Quyết định cuối', kind: 'dimension', format: 'text' },
		{ key: 'tx_count', label: 'Số giao dịch', kind: 'measure', format: 'count' },
		{ key: 'total_amount', label: 'Tổng giá trị', kind: 'measure', format: 'currency' },
	],
	rows: [
		{ final_action: 'REVIEW', tx_count: 7, total_amount: 1234.5, is_small_sample: false },
		{ final_action: 'ALLOW', tx_count: 3, total_amount: 99, is_small_sample: false },
	],
	truncated: false,
	row_limit: 100,
	label_source: 'VERIFIED_WITH_DATASET_FALLBACK',
	generated_at: '2026-11-30T10:00:00Z',
};

const SAVED: SavedCustomReport = {
	custom_report_id: '33333333-3333-3333-3333-333333333333',
	project_id: PROJECT_ID,
	owner_id: '22222222-2222-2222-2222-222222222222',
	name: 'Theo hành động',
	description: '',
	spec: { measures: ['tx_count'], dimensions: ['final_action'], time_grain: 'day', filters: [], limit: 100, chart_type: 'BAR' },
	spec_version: 1,
	created_at: '2026-11-30T09:00:00Z',
	updated_at: '2026-11-30T09:00:00Z',
};

function useHandlers({ saved = [] as SavedCustomReport[], result = RESULT, onQuery = (_body: unknown) => {} } = {}) {
	server.use(
		http.get(`${API}/v1/reports/custom/catalog`, () => HttpResponse.json({ success: true, data: CATALOG })),
		http.get(`${API}/v1/reports/custom`, () => HttpResponse.json({ success: true, data: saved })),
		http.post(`${API}/v1/reports/custom/query`, async ({ request }) => {
			onQuery(await request.json());
			return HttpResponse.json({ success: true, data: result });
		})
	);
}

const SCOPE = { useDatasetFallback: true };

describe('CustomReportBuilderTab', () => {
	it('renders custom tab and runs query from config', async () => {
		let body: { project_id: string; spec: { measures: string[]; chart_type: string }; label_source: string } | undefined;
		useHandlers({ onQuery: (b) => { body = b as typeof body; } });
		renderWithProviders(<CustomReportBuilderTab projectId={PROJECT_ID} scope={SCOPE} canSave />);

		const totalAmount = await screen.findByRole('checkbox', { name: 'Tổng giá trị' });
		fireEvent.click(totalAmount);
		fireEvent.click(screen.getByRole('button', { name: 'Biểu đồ cột' }));
		fireEvent.click(screen.getByRole('button', { name: 'Chạy báo cáo' }));

		expect(await screen.findByRole('img', { name: /Biểu đồ cột: Số giao dịch theo Quyết định cuối/ })).toBeInTheDocument();
		expect(screen.getAllByText('REVIEW').length).toBeGreaterThan(0);
		expect(screen.getByText('$1.234,5')).toBeInTheDocument();
		expect(body?.project_id).toBe(PROJECT_ID);
		expect(body?.spec.measures).toEqual(['tx_count', 'total_amount']);
		expect(body?.spec.chart_type).toBe('BAR');
		expect(body?.label_source).toBe('VERIFIED_WITH_DATASET_FALLBACK');
	});

	it('hides save and delete actions without report:create', async () => {
		useHandlers({ saved: [SAVED] });
		const readOnly = renderWithProviders(<CustomReportBuilderTab projectId={PROJECT_ID} scope={SCOPE} canSave={false} />);
		expect(await screen.findByRole('button', { name: 'Theo hành động' })).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Chạy báo cáo' })).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Lưu báo cáo' })).not.toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Xóa báo cáo Theo hành động' })).not.toBeInTheDocument();
		readOnly.unmount();

		renderWithProviders(<CustomReportBuilderTab projectId={PROJECT_ID} scope={SCOPE} canSave />);
		expect(await screen.findByRole('button', { name: 'Lưu báo cáo' })).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Xóa báo cáo Theo hành động' })).toBeInTheDocument();
	});

	it('shows small-sample badge and truncated notice', async () => {
		useHandlers({
			result: {
				...RESULT,
				truncated: true,
				row_limit: 2,
				rows: [
					{ final_action: 'REVIEW', tx_count: 7, total_amount: 10, is_small_sample: true },
					{ final_action: 'ALLOW', tx_count: 3, total_amount: 5, is_small_sample: false },
				],
			},
		});
		renderWithProviders(<CustomReportBuilderTab projectId={PROJECT_ID} scope={SCOPE} canSave />);
		fireEvent.click(await screen.findByRole('button', { name: 'Chạy báo cáo' }));

		expect(await screen.findByText('Mẫu nhỏ')).toBeInTheDocument();
		expect(screen.getByText(/chỉ hiển thị 2 dòng/)).toBeInTheDocument();
	});

	it('shows an empty state when the query returns no rows', async () => {
		useHandlers({ result: { ...RESULT, rows: [] } });
		renderWithProviders(<CustomReportBuilderTab projectId={PROJECT_ID} scope={SCOPE} canSave />);
		fireEvent.click(await screen.findByRole('button', { name: 'Chạy báo cáo' }));
		expect(await screen.findByText(/Không có dữ liệu phù hợp/)).toBeInTheDocument();
	});

	it('saves the draft with a trimmed name and lists it afterwards', async () => {
		let saved: SavedCustomReport[] = [];
		let body: { project_id: string; name: string; spec: { chart_type: string } } | undefined;
		server.use(
			http.get(`${API}/v1/reports/custom/catalog`, () => HttpResponse.json({ success: true, data: CATALOG })),
			http.get(`${API}/v1/reports/custom`, () => HttpResponse.json({ success: true, data: saved })),
			http.post(`${API}/v1/reports/custom`, async ({ request }) => {
				body = (await request.json()) as typeof body;
				saved = [{ ...SAVED, name: body!.name }];
				return HttpResponse.json({ success: true, statusCode: 201, data: saved[0] }, { status: 201 });
			})
		);
		renderWithProviders(<CustomReportBuilderTab projectId={PROJECT_ID} scope={SCOPE} canSave />);

		const nameInput = await screen.findByRole('textbox', { name: 'Tên báo cáo' });
		fireEvent.change(nameInput, { target: { value: '  Báo cáo mới của tôi  ' } });
		fireEvent.click(screen.getByRole('button', { name: 'Lưu báo cáo' }));

		expect(await screen.findByRole('button', { name: 'Báo cáo mới của tôi' })).toBeInTheDocument();
		expect(body?.project_id).toBe(PROJECT_ID);
		expect(body?.name).toBe('Báo cáo mới của tôi');
		expect(body?.spec.chart_type).toBe('BAR');
	});

	it('shows api error message for invalid saved spec', async () => {
		useHandlers({ saved: [SAVED] });
		server.use(
			http.post(`${API}/v1/reports/custom/query`, () =>
				HttpResponse.json({ detail: 'Chỉ số không hợp lệ: \'old_metric\'.' }, { status: 400 })
			)
		);
		renderWithProviders(<CustomReportBuilderTab projectId={PROJECT_ID} scope={SCOPE} canSave />);
		fireEvent.click(await screen.findByRole('button', { name: 'Theo hành động' }));

		const alert = await screen.findByRole('alert');
		await waitFor(() => expect(alert).toHaveTextContent(/Chỉ số không hợp lệ/));
	});
});
