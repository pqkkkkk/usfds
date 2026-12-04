import { describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { Route, Routes } from 'react-router-dom';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import type { Case, Workbench } from '@/types/investigation';
import { CaseQueueView } from './CaseQueueView';
import { CaseWorkbenchView } from './CaseWorkbenchView';
import { DecisionAndAuditColumn } from './WorkbenchResolutionColumn';

const PROJECT_ID = 'p-1';

const BASE_CASE: Case = {
	case_id: 'c-1',
	case_code: 'CASE-2026-0001',
	project_id: PROJECT_ID,
	event_id: 'EV-100',
	user_id: 'U-100',
	tx_timestamp: '2026-11-22T01:00:00Z',
	amount: 1500,
	model_score: 0.91,
	final_action: 'REJECT',
	dataset_artifact_id: null,
	detection_job_id: 'j-1',
	model_version_id: null,
	triggered_rules: [
		{
			rule_id: 'r-1',
			rule_version_id: 'rv-1',
			rule_code: 'R-001',
			version_number: 2,
			rule_name: 'High Velocity Night Transfer',
			action: 'REJECT',
			trigger_reason: 'Giao dịch ban đêm vượt ngưỡng chuẩn',
			matched_clauses: ['amount > 1000', 'hour_utc < 5'],
		},
	],
	triggered_rule_codes: ['R-001'],
	feature_contributions: [
		{ feature_name: 'tx_amount', feature_value: 1500, contribution: 0.42 },
	],
	attributes: {
		device_id: 'DEV-99',
		ip_address: '10.0.0.12',
	},
	status: 'OPEN',
	priority: 'HIGH',
	priority_score: 72,
	resolution_reason: null,
	resolution_summary: null,
	resolved_by: null,
	resolved_at: null,
	verified_label: null,
	version: 1,
	created_at: '2026-11-22T01:05:00Z',
	updated_at: '2026-11-22T01:05:00Z',
};

const BASE_WORKBENCH: Workbench = {
	case: BASE_CASE,
	subject_status: 'ACTIVE',
	related_cases: [
		{
			...BASE_CASE,
			case_id: 'c-2',
			case_code: 'CASE-2026-0002',
			event_id: 'EV-099',
			amount: 850,
		},
	],
	related_total: 1,
	profile: {
		available: true,
		avg_amount: 300,
		max_amount: 900,
		history_count: 14,
		transactions_per_day: 1.5,
		common_hours_utc: [9, 14],
		comparison: [
			{ field: 'amount', current: 1500, baseline: 300, is_anomalous: true },
			{ field: 'hour_utc', current: 1, baseline: [9, 14], is_anomalous: false },
		],
		timeline: [],
	},
	audit_logs: [
		{
			log_id: 'log-1',
			action: 'CASE_CREATED',
			actor: 'system',
			note: 'Khởi tạo hồ sơ từ phiên phát hiện',
			details: {},
			created_at: '2026-11-22T01:05:00Z',
		},
	],
};

describe('Investigation workflow without Assign/Claim (ISS-045)', () => {
	it('CaseQueueView & WorkbenchResolutionColumn: no assign/claim UI and escalate requires only note', async () => {
		server.use(
			http.get(`${API}/v1/cases`, () =>
				HttpResponse.json({
					success: true,
					data: { items: [BASE_CASE], total: 1, page: 1, size: 50 },
				})
			),
			http.get(`${API}/v1/cases/kpis`, () =>
				HttpResponse.json({
					success: true,
					data: {
						open: 1,
						in_progress: 0,
						pending_customer: 0,
						critical: 0,
						resolved: 0,
						confirmed_fraud_ratio: null,
					},
				})
			)
		);

		const queueRender = renderWithProviders(<CaseQueueView projectId={PROJECT_ID} readOnly={false} />);
		expect(await screen.findByText('CASE-2026-0001')).toBeInTheDocument();

		expect(screen.queryByLabelText('Phân công')).not.toBeInTheDocument();
		expect(screen.queryByText('Assignee')).not.toBeInTheDocument();
		expect(screen.queryByRole('button', { name: /Nhận xử lý/i })).not.toBeInTheDocument();
		expect(screen.getByRole('link', { name: /Điều tra/i })).toHaveAttribute(
			'href',
			'/investigation/cases/c-1'
		);
		queueRender.unmount();

		const onMutate = vi.fn();
		renderWithProviders(
			<DecisionAndAuditColumn
				projectId={PROJECT_ID}
				data={BASE_WORKBENCH}
				disabled={false}
				draftPending={false}
				onMutate={onMutate}
				onCreateRuleDraft={vi.fn()}
			/>
		);

		const workflowTab = await screen.findByRole('tab', { name: /Thao tác & ghi chú/i });
		fireEvent.click(workflowTab);

		await waitFor(() =>
			expect(screen.getByRole('button', { name: /Leo thang lên mức ưu tiên nghiêm trọng/i })).toBeInTheDocument()
		);
		expect(screen.queryByRole('button', { name: /Nhận \/ giao cho tôi/i })).not.toBeInTheDocument();
		expect(screen.queryByLabelText('Phân công cho chuyên viên')).not.toBeInTheDocument();
		expect(screen.queryByText('Người được giao leo thang')).not.toBeInTheDocument();

		const noteInput = screen.getByPlaceholderText(/Nhập kết quả liên hệ khách hàng hoặc lý do leo thang/i);
		fireEvent.change(noteInput, { target: { value: 'Phát hiện chuỗi giao dịch bất thường cần ưu tiên' } });

		const escalateBtn = screen.getByRole('button', { name: /Leo thang lên mức ưu tiên nghiêm trọng/i });
		expect(escalateBtn).toBeEnabled();
		fireEvent.click(escalateBtn);

		expect(onMutate).toHaveBeenCalledWith('escalate', {
			expected_version: 1,
			summary: 'Phát hiện chuỗi giao dịch bất thường cần ưu tiên',
		});
	});

	it('CaseQueueView displays API error notice on HTTP 500', async () => {
		server.use(
			http.get(`${API}/v1/cases`, () =>
				HttpResponse.json({ detail: 'Case queue unavailable' }, { status: 500 })
			),
			http.get(`${API}/v1/cases/kpis`, () =>
				HttpResponse.json({
					success: true,
					data: {
						open: 0,
						in_progress: 0,
						pending_customer: 0,
						critical: 0,
						resolved: 0,
						confirmed_fraud_ratio: null,
					},
				})
			)
		);

		renderWithProviders(<CaseQueueView projectId={PROJECT_ID} readOnly={false} />);
		expect(await screen.findByRole('alert')).toHaveTextContent('Case queue unavailable');
	});
});

describe('CaseWorkbenchView redesigned layout', () => {
	it('renders unified header KPI strip and switches cleanly across workspace & rail tabs', async () => {
		server.use(
			http.get(`${API}/v1/cases/c-1/workbench`, () =>
				HttpResponse.json({
					success: true,
					data: BASE_WORKBENCH,
				})
			)
		);

		renderWithProviders(
			<Routes>
				<Route
					path="/investigation/cases/:caseId"
					element={<CaseWorkbenchView projectId={PROJECT_ID} readOnly={false} />}
				/>
			</Routes>,
			{ initialEntries: ['/investigation/cases/c-1'] }
		);

		expect(await screen.findByRole('heading', { name: 'CASE-2026-0001' })).toBeInTheDocument();
		expect(screen.getByText('5.0x TB')).toBeInTheDocument();
		expect(screen.getAllByText('91.0%').length).toBeGreaterThan(0);
		expect(screen.getByText('1 luật')).toBeInTheDocument();

		// Default evidence tab is active
		expect(screen.getByText('Giải thích mô hình AI (SHAP)')).toBeInTheDocument();
		expect(screen.getByText('Giao dịch ban đêm vượt ngưỡng chuẩn')).toBeInTheDocument();

		// Switch to behavior & baseline tab
		fireEvent.click(screen.getByRole('tab', { name: /Hành vi & đường cơ sở/i }));
		expect(screen.getByText('Chênh lệch hiện tại so với đường cơ sở')).toBeInTheDocument();
		expect(screen.getByText('Bất thường')).toBeInTheDocument();

		// Switch to details & related tab
		fireEvent.click(screen.getByRole('tab', { name: /Thuộc tính & liên quan/i }));
		expect(screen.getByText('CASE-2026-0002')).toBeInTheDocument();
		expect(screen.getByText('ip_address')).toBeInTheDocument();
		expect(screen.getAllByText('DEV-99').length).toBeGreaterThan(0);

		// Switch right-rail to audit tab
		fireEvent.click(screen.getByRole('tab', { name: /Nhật ký \(1\)/i }));
		expect(screen.getByText('Khởi tạo hồ sơ từ phiên phát hiện')).toBeInTheDocument();
	});

	it('displays error notice and back link when workbench API fails', async () => {
		server.use(
			http.get(`${API}/v1/cases/c-1/workbench`, () =>
				HttpResponse.json({ detail: 'Workbench unavailable' }, { status: 500 })
			)
		);

		renderWithProviders(
			<Routes>
				<Route
					path="/investigation/cases/:caseId"
					element={<CaseWorkbenchView projectId={PROJECT_ID} readOnly={false} />}
				/>
			</Routes>,
			{ initialEntries: ['/investigation/cases/c-1'] }
		);

		expect(await screen.findByRole('alert')).toHaveTextContent('Workbench unavailable');
		expect(screen.getByRole('link', { name: /Quay lại hàng đợi hồ sơ/i })).toHaveAttribute(
			'href',
			'/investigation'
		);
	});
});
