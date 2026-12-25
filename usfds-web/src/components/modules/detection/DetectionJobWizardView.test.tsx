import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { Route, Routes } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { DetectionJobWizardView } from './DetectionJobWizardView';
import { DetectionResultExplorerView } from './DetectionResultExplorerView';
import { EvidenceTabPanel } from '../investigation/WorkbenchPanels';
import type { Workbench } from '@/types/investigation';

describe('Decision Engine Multi-Model UI (ISS-079)', () => {
	it('test_detection_wizard_and_result_explorer_multimodel_ui', async () => {
		let capturedPayload: Record<string, unknown> | null = null;

		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								project_id: 'proj-1',
								project_name: 'MultiModel Proj',
								user_id: '00000000-0000-0000-0000-000000000001',
								status: 'ACTIVE',
								is_schema_locked: true,
								raw_schema: { version: 1, locked_at: '2026-12-23T00:00:00Z', columns: {} },
								datasets_count: 1,
								rules_count: 1,
								detection_jobs_count: 0,
								created_at: '2026-12-23T00:00:00Z',
								updated_at: '2026-12-23T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/datasets`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [{ dataset_id: 'ds-1', dataset_name: 'tx_raw', display_name: 'Transactions Raw' }],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/datasets/ds-1`, () =>
				HttpResponse.json({
					success: true,
					data: {
						dataset: { dataset_id: 'ds-1', dataset_name: 'tx_raw', display_name: 'Transactions Raw' },
						artifacts: [
							{
								artifact_id: 'art-raw-1',
								dataset_id: 'ds-1',
								pipeline_stage: 'RAW',
								storage_path: 'datasets/ds-1/raw.csv',
								row_count: 100,
								column_count: 6,
								created_at: '2026-12-23T00:00:00Z',
							},
						],
					},
				})
			),
			http.get(`${API}/v1/training/models`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								model_id: 'm-xgb',
								model_name: 'xgboost',
								display_name: 'XGBoost',
								execution_type: 'BUILTIN',
							},
							{
								model_id: 'm-lstm',
								model_name: 'lstm',
								display_name: 'LSTM Sequence',
								execution_type: 'BUILTIN',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/models/m-xgb/versions`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								version_id: 'ver-xgb-1',
								model_id: 'm-xgb',
								project_id: 'proj-1',
								semver: 'v1.0.0',
								status: 'APPROVED',
								decision_threshold: 0.45,
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/models/m-lstm/versions`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								version_id: 'ver-lstm-1',
								model_id: 'm-lstm',
								project_id: 'proj-1',
								semver: 'v1.0.0',
								status: 'APPROVED',
								decision_threshold: 0.55,
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/rules`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								rule_id: 'r-1',
								project_id: 'proj-1',
								rule_code: 'R_AMT',
								name: 'High Amount',
								description: '',
								status: 'ACTIVE',
								created_at: '2026-12-23T00:00:00Z',
								updated_at: '2026-12-23T00:00:00Z',
								current_version: {
									rule_version_id: 'rv-1',
									rule_id: 'r-1',
									version_number: 1,
									condition: {},
									action: 'REVIEW',
									risk_weight: 55,
									created_at: '2026-12-23T00:00:00Z',
								},
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/features`, () =>
				HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
			),
			http.get(`${API}/v1/projects/proj-1/decision-policy`, () =>
				HttpResponse.json({
					success: true,
					data: {
						models: [],
						model_aggregation: 'WEIGHTED_AVERAGE',
						hybrid_mode: 'PRIORITY_WATERFALL',
						use_rules: true,
						use_blacklist: true,
					},
				})
			),
			http.post(`${API}/v1/detection/jobs`, async ({ request }) => {
				capturedPayload = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						success: true,
						data: {
							job_id: 'job-created-1',
							project_id: 'proj-1',
							status: 'COMPLETED',
							input_path: 'raw.csv',
							score_threshold: 0.5,
							use_rules: true,
							created_at: '2026-12-23T00:00:00Z',
							decision_policy: capturedPayload.decision_policy,
						},
					},
					{ status: 201 }
				);
			}),
			http.get(`${API}/v1/detection/jobs/job-created-1/results`, () =>
				HttpResponse.json({
					success: true,
					data: {
						job: {
							job_id: 'job-created-1',
							project_id: 'proj-1',
							status: 'COMPLETED',
							input_path: 'raw.csv',
							score_threshold: 0.5,
							use_rules: true,
							created_at: '2026-12-23T00:00:00Z',
							decision_policy: {
								model_aggregation: 'THRESHOLD_CALIBRATED',
								hybrid_mode: 'MATRIX_2D',
								models: [
									{ model_version_id: 'ver-xgb-1', model_name: 'XGBoost', weight: 1, threshold: 0.45, role: 'ACTIVE' },
									{ model_version_id: 'ver-lstm-1', model_name: 'LSTM Sequence', weight: 1, threshold: 0.55, role: 'ACTIVE' },
								],
							},
						},
						total_filtered: 1,
						summary_metrics: { has_model: true, total_records: 1, flagged_count: 1, reject_count: 1 },
						transactions: [
							{
								row_index: 0,
								event_id: 'EVT-MM-1',
								user_id: 'usr-blk-1',
								timestamp: '2026-12-23T00:00:00Z',
								amount: 2500,
								model_score: 0.78,
								model_scores_breakdown: [
									{ model_version_id: 'ver-xgb-1', model_name: 'XGBoost', raw_score: 0.85, calibrated_score: 0.86, weight: 1, threshold: 0.45, role: 'ACTIVE', triggered: true },
									{ model_version_id: 'ver-lstm-1', model_name: 'LSTM Sequence', raw_score: 0.70, calibrated_score: 0.70, weight: 1, threshold: 0.55, role: 'ACTIVE', triggered: true },
								],
								rule_risk_score: 55,
								unified_risk_score: 68.5,
								watchlist_hit: { entity_type: 'USER_ID', entity_value: 'usr-blk-1', reason: 'Confirmed mule' },
								decision_trace: {
									model_aggregation: 'THRESHOLD_CALIBRATED',
									hybrid_mode: 'MATRIX_2D',
									blacklist_override: true,
									final_action: 'REJECT',
								},
								triggered_rules: ['R_AMT'],
								triggered_rule_details: [
									{
										rule_id: 'r-1',
										rule_version_id: 'rv-1',
										version_number: 1,
										rule_code: 'R_AMT',
										rule_name: 'High Amount',
										action: 'REVIEW',
										risk_weight: 55,
										matched_clauses: ['amount > 500'],
									},
								],
								rule_action: 'REVIEW',
								final_action: 'REJECT',
								is_flagged: true,
								features: { amount: 2500 },
							},
						],
					},
				})
			)
		);

		renderWithProviders(
			<Routes>
				<Route path="/detection/new" element={<DetectionJobWizardView />} />
				<Route path="/detection/jobs/:jobId" element={<DetectionResultExplorerView />} />
			</Routes>,
			{ initialEntries: ['/detection/new'] }
		);

		// Wait for RAW artifact to load on Step 1, proceed to Step 2
		expect(await screen.findByText(/Transactions Raw/i)).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: /Tiếp theo: chọn mô hình & chính sách/i }));

		// Select 1st model -> multi-model aggregation selector stays hidden
		const xgbCheckbox = await screen.findByLabelText(/Chọn mô hình XGBoost/i);
		const lstmCheckbox = await screen.findByLabelText(/Chọn mô hình LSTM Sequence/i);
		if (!(xgbCheckbox as HTMLInputElement).checked) fireEvent.click(xgbCheckbox);
		expect(screen.queryByLabelText(/Chế độ tổng hợp đa mô hình/i)).not.toBeInTheDocument();
		expect(screen.getByText(/Đang dùng 1 mô hình/i)).toBeInTheDocument();

		// Select 2nd model -> multi-model aggregation selector appears
		if (!(lstmCheckbox as HTMLInputElement).checked) fireEvent.click(lstmCheckbox);
		fireEvent.change(screen.getByLabelText(/Chế độ tổng hợp đa mô hình/i), {
			target: { value: 'THRESHOLD_CALIBRATED' },
		});

		// Choose Ma trận quyết định 3×3 via radio card
		fireEvent.click(screen.getByRole('radio', { name: 'Ma trận quyết định 3×3' }));
		fireEvent.change(screen.getByLabelText(/Ma trận LOW \/ MEDIUM/i), {
			target: { value: 'REVIEW' },
		});

		// Live policy simulator updates dynamically when blacklisted is toggled
		expect(screen.getByText('Thử nhanh chính sách quyết định')).toBeInTheDocument();
		fireEvent.click(screen.getByLabelText('Trùng danh sách đen'));
		expect(screen.getByText('TỪ CHỐI')).toBeInTheDocument();

		// Proceed to Step 3 and launch
		fireEvent.click(screen.getByRole('button', { name: /Tiếp theo: xem lại & chạy/i }));
		fireEvent.click(await screen.findByRole('button', { name: /Bắt đầu phiên phát hiện/i }));

		await waitFor(() => expect(capturedPayload).not.toBeNull());
		const pol = (capturedPayload as Record<string, unknown> | null)?.decision_policy as Record<
			string,
			unknown
		>;
		expect(pol.model_aggregation).toBe('THRESHOLD_CALIBRATED');
		expect(pol.hybrid_mode).toBe('MATRIX_2D');
		expect((pol.models as unknown[]).length).toBe(2);
		expect(
			((pol.matrix_2d as Record<string, unknown>).matrix as Record<string, Record<string, string>>).LOW.MEDIUM
		).toBe('REVIEW');

		// Navigated to DetectionResultExplorerView -> inspect breakdown, watchlist hit, trace
		const rowEvent = await screen.findByText('EVT-MM-1');
		fireEvent.click(rowEvent);
		expect(await screen.findByText(/Confirmed mule/i)).toBeInTheDocument();
		expect(screen.getByText(/LSTM Sequence/i)).toBeInTheDocument();
		expect(screen.getByText(/Unified Risk: 68\.5/i)).toBeInTheDocument();

		// WorkbenchPanel Decision Evidence card renders case.decision_evidence
		const workbenchMock: Workbench = {
			case: {
				case_id: 'c-1',
				case_code: 'CASE-2026-1',
				project_id: 'proj-1',
				event_id: 'EVT-MM-1',
				user_id: 'usr-blk-1',
				tx_timestamp: '2026-12-23T00:00:00Z',
				amount: 2500,
				model_score: 0.78,
				final_action: 'REJECT',
				dataset_artifact_id: null,
				detection_job_id: 'job-created-1',
				model_version_id: 'ver-xgb-1',
				triggered_rules: [],
				triggered_rule_codes: ['R_AMT'],
				feature_contributions: [],
				attributes: {},
				decision_evidence: {
					model_scores_breakdown: [
						{ model_version_id: 'ver-xgb-1', model_name: 'XGBoost', raw_score: 0.85, calibrated_score: 0.86, weight: 1, threshold: 0.45, role: 'ACTIVE', triggered: true },
					],
					rule_risk_score: 55,
					unified_risk_score: 68.5,
					watchlist_hit: { entity_type: 'USER_ID', entity_value: 'usr-blk-1', reason: 'Confirmed mule' },
					decision_trace: { hybrid_mode: 'MATRIX_2D', final_action: 'REJECT' },
				},
				status: 'OPEN',
				priority: 'HIGH',
				priority_score: 85,
				resolution_reason: null,
				resolution_summary: null,
				resolved_by: null,
				resolved_at: null,
				verified_label: null,
				version: 1,
				created_at: '2026-12-23T00:00:00Z',
				updated_at: '2026-12-23T00:00:00Z',
			},
			subject_status: 'BLOCKED',
			related_cases: [],
			related_total: 0,
			profile: { available: false, comparison: [], timeline: [] },
			audit_logs: [],
		};
		renderWithProviders(
			<EvidenceTabPanel data={workbenchMock} onOpenBehaviorTab={() => undefined} />
		);
		expect(screen.getByText(/Bằng chứng Quyết định Kết hợp/i)).toBeInTheDocument();
	});
});
