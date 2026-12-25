import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { Route, Routes, useLocation } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { ModelComparisonView } from './ModelComparisonView';
import { ModelHubView } from './ModelHubView';
import { TrainingRunDetailView } from './TrainingRunDetailView';

const PROJECT_ID = 'proj-cmp-1';

function registerCompareHandlers() {
	const run1 = {
		run_id: 'run-1',
		run_name: 'XGBoost SMOTE',
		model_id: 'm-xgb',
		model_name: 'xgboost',
		display_name: 'XGBoost Classifier',
		framework: 'xgboost',
		version_semver: '1.0.0',
		dataset_artifact_id: 'art-1',
		dataset_name: 'fraud_fe_v1',
		duration_seconds: 14,
		created_at: '2026-12-18T10:00:00Z',
		status: 'COMPLETED',
		default_threshold: 0.5,
		recommended_threshold: 0.4,
		f1_score: 0.82,
		hyperparameters: { n_estimators: 250, max_depth: 6 },
		preprocessing_config: {
			scaler: 'robust',
			categorical_encoder: 'one_hot',
			resampling: { method: 'smote', sampling_strategy: 'auto', random_state: 42 },
			dim_reduction: { method: 'none', n_components: 10, k_features: 15 },
		},
		selected_features: ['amount', 'tx_count_1h'],
		custom_metrics: {
			pr_auc: 0.86,
			roc_auc: 0.94,
			pr_auc_at_0_2: 0.9,
			f1_score: 0.82,
			f2_score: 0.84,
			best_mcc: 0.78,
			precision_at_100: 0.85,
			cp_at_100: 0.8,
			precision_at_k: {
				'50': { overall: 0.9, daily_avg: 0.88, days_evaluated: 5 },
				'100': { overall: 0.85, daily_avg: 0.82, days_evaluated: 5 },
				'200': { overall: 0.74, daily_avg: 0.7, days_evaluated: 5 },
				'500': { overall: 0.55, daily_avg: 0.52, days_evaluated: 5 },
			},
			roc_curve: { fpr: [0, 0.2, 1], tpr: [0, 0.88, 1] },
			pr_curve: { precision: [1, 0.84, 0.1], recall: [0, 0.76, 1] },
			pr_curve_card: { precision: [1, 0.88, 0.2], recall: [0, 0.78, 1] },
			threshold_tuning_grid: [
				{
					threshold: 0.4,
					precision: 0.84,
					recall: 0.8,
					f1_score: 0.82,
					f2_score: 0.81,
					accuracy: 0.98,
					mcc: 0.78,
					tp: 80,
					fp: 15,
					fn: 20,
					tn: 885,
				},
				{
					threshold: 0.5,
					precision: 0.88,
					recall: 0.65,
					f1_score: 0.7477,
					f2_score: 0.68,
					accuracy: 0.97,
					mcc: 0.71,
					tp: 65,
					fp: 9,
					fn: 35,
					tn: 891,
				},
			],
		},
	};

	const run2 = {
		run_id: 'run-2',
		run_name: 'Random Forest Baseline',
		model_id: 'm-rf',
		model_name: 'random_forest',
		display_name: 'Random Forest Classifier',
		framework: 'sklearn',
		version_semver: 'v1',
		dataset_artifact_id: 'art-2',
		dataset_name: 'fraud_fe_v2',
		duration_seconds: 9,
		created_at: '2026-12-18T11:00:00Z',
		status: 'COMPLETED',
		default_threshold: 0.5,
		recommended_threshold: 0.45,
		f1_score: 0.75,
		hyperparameters: { n_estimators: 100, max_depth: 6 },
		preprocessing_config: {
			scaler: 'none',
			categorical_encoder: 'one_hot',
			resampling: { method: 'none', sampling_strategy: 'auto', random_state: 42 },
			dim_reduction: { method: 'none', n_components: 10, k_features: 15 },
		},
		selected_features: ['amount'],
		custom_metrics: {
			pr_auc: 0.8,
			roc_auc: 0.9,
			pr_auc_at_0_2: 0.82,
			f1_score: 0.75,
			f2_score: 0.74,
			best_mcc: 0.69,
			precision_at_100: 0.78,
			cp_at_100: 0.73,
			roc_curve: { fpr: [0, 0.25, 1], tpr: [0, 0.81, 1] },
			pr_curve: { precision: [1, 0.77, 0.1], recall: [0, 0.7, 1] },
			threshold_tuning_grid: [
				{
					threshold: 0.5,
					precision: 0.76,
					recall: 0.72,
					f1_score: 0.7395,
					f2_score: 0.73,
					accuracy: 0.96,
					mcc: 0.67,
					tp: 72,
					fp: 22,
					fn: 28,
					tn: 878,
				},
			],
		},
	};

	server.use(
		http.get(`${API}/v1/projects`, () =>
			HttpResponse.json({
				success: true,
				data: {
					items: [
						{
							project_id: PROJECT_ID,
							project_name: 'Compare Project',
							status: 'ACTIVE',
							created_at: '2026-12-18T00:00:00Z',
						},
					],
					nextCursor: null,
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
							display_name: 'XGBoost Classifier',
							execution_type: 'BUILTIN',
							created_at: '2026-12-18T00:00:00Z',
						},
						{
							model_id: 'm-rf',
							model_name: 'random_forest',
							display_name: 'Random Forest Classifier',
							execution_type: 'BUILTIN',
							created_at: '2026-12-18T00:00:00Z',
						},
					],
					nextCursor: null,
				},
			})
		),
		http.get(`${API}/v1/training/models/m-xgb`, () =>
			HttpResponse.json({
				success: true,
				data: {
					model_id: 'm-xgb',
					model_name: 'xgboost',
					display_name: 'XGBoost Classifier',
					execution_type: 'BUILTIN',
					created_at: '2026-12-18T00:00:00Z',
				},
			})
		),
		http.get(`${API}/v1/training/models/m-xgb/versions`, () =>
			HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
		),
		http.get(`${API}/v1/training/models/m-rf/versions`, () =>
			HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
		),
		http.get(`${API}/v1/training/runs`, () =>
			HttpResponse.json({
				success: true,
				data: {
					items: [run1, run2],
					nextCursor: null,
				},
			})
		),
		http.get(`${API}/v1/training/runs/run-1`, () =>
			HttpResponse.json({ success: true, data: run1 })
		),
		http.get(`${API}/v1/training/runs/run-1/lineage`, () =>
			HttpResponse.json({ success: true, data: { nodes: [], edges: [] } })
		),
		http.post(`${API}/v1/training/runs/compare`, () =>
			HttpResponse.json({
				success: true,
				data: {
					same_dataset_artifact: false,
					dataset_artifacts_summary: {
						'art-1': {
							artifact_id: 'art-1',
							dataset_id: 'ds-1',
							dataset_name: 'fraud_fe_v1',
							pipeline_stage: 'FEATURE_ENGINEERED',
							row_count: 1000,
							column_count: 12,
						},
						'art-2': {
							artifact_id: 'art-2',
							dataset_id: 'ds-2',
							dataset_name: 'fraud_fe_v2',
							pipeline_stage: 'FEATURE_ENGINEERED',
							row_count: 1200,
							column_count: 12,
						},
					},
					runs: [run1, run2],
				},
			})
		)
	);
}

describe('ModelComparisonView & entry points (ISS-078)', () => {
	it('test_model_comparison_view_delta_threshold_diff_and_entry_points', async () => {
		registerCompareHandlers();

		// 1. ModelComparisonView: cross-artifact warning, Baseline delta switch, Shared threshold, Config diff
		const cmpView = renderWithProviders(
			<Routes>
				<Route path="/models/compare" element={<ModelComparisonView />} />
			</Routes>,
			{ initialEntries: ['/models/compare?runs=run-1,run-2'] }
		);

		expect(
			await screen.findByText(/Các mô hình được đánh giá trên tập dữ liệu khác nhau/i)
		).toBeInTheDocument();
		expect(screen.getAllByText('XGBoost SMOTE').length).toBeGreaterThanOrEqual(1);
		expect(screen.getAllByText('Random Forest Baseline').length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText(/XGBoost Classifier · v1\.0\.0/)).toBeInTheDocument();
		expect(screen.getByText(/Random Forest Classifier · v1$/)).toBeInTheDocument();
		expect(screen.queryByText(/vv1/)).not.toBeInTheDocument();

		// Default Baseline is run-1 (PR-AUC 0.8600 vs run-2 0.8000 -> -0.0600)
		expect(screen.getByText('-0.0600')).toBeInTheDocument();
		expect(screen.getByLabelText('Tóm tắt mô hình dẫn đầu')).toBeInTheDocument();

		// Switch Baseline to run-2 -> run-1 delta becomes +0.0600
		const baselineRadios = screen.getAllByRole('radio', { name: /Baseline/i });
		fireEvent.click(baselineRadios[1]);
		expect(await screen.findByText('+0.0600')).toBeInTheDocument();

		// Column sorting updates aria-sort & live status region
		const prAucSortBtn = screen.getByRole('button', { name: /PR-AUC/i });
		fireEvent.click(prAucSortBtn);
		expect(prAucSortBtn.closest('th')?.getAttribute('aria-sort')).toBe('ascending');
		expect(screen.getByText(/Đã sắp xếp bảng theo PR-AUC tăng dần/i)).toBeInTheDocument();

		// Switch to Shared Threshold via <select> (default 0.50 -> run-1 F1 becomes 0.7477)
		fireEvent.change(screen.getByLabelText('Chế độ ngưỡng'), { target: { value: 'shared' } });
		expect(screen.getByLabelText('Thanh trượt ngưỡng chung')).toBeInTheDocument();
		expect(await screen.findByText('0.7477')).toBeInTheDocument();

		// Chart tabs & export preview modal
		fireEvent.click(screen.getByRole('tab', { name: /Top-K Cảnh báo/i }));
		fireEvent.click(screen.getByRole('tab', { name: /Đánh đổi Hiệu năng/i }));
		fireEvent.click(screen.getByRole('button', { name: 'LaTeX' }));
		expect(await screen.findByText(/\\begin\{tabular\}/)).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: 'Đóng hộp thoại xuất bảng' }));

		// Config Diff defaults to onlyDiff=true: max_depth (identical=6) hidden, n_estimators visible
		expect(screen.queryByText('hyperparameters.max_depth')).not.toBeInTheDocument();
		expect(screen.getByText('hyperparameters.n_estimators')).toBeInTheDocument();
		fireEvent.click(screen.getByLabelText(/Chỉ hiện tham số khác biệt/i));
		expect(screen.getByText('hyperparameters.max_depth')).toBeInTheDocument();

		cmpView.unmount();

		// 2. Entry point 1: ModelHubView checkbox multi-select -> "So sánh (2)"
		const CompareLocationEcho = () => {
			const loc = useLocation();
			return <div data-testid="compare-route-echo">{`${loc.pathname}${loc.search}`}</div>;
		};

		const hubView = renderWithProviders(
			<Routes>
				<Route path="/models" element={<ModelHubView />} />
				<Route path="/models/compare" element={<CompareLocationEcho />} />
			</Routes>,
			{ initialEntries: ['/models'] }
		);

		const cb1 = await screen.findByLabelText(/Chọn lượt chạy XGBoost SMOTE/i);
		const cb2 = screen.getByLabelText(/Chọn lượt chạy Random Forest Baseline/i);
		fireEvent.click(cb1);
		fireEvent.click(cb2);

		const compareHubBtn = screen.getByRole('button', { name: /So sánh \(2\)/i });
		fireEvent.click(compareHubBtn);

		const hubEcho = await screen.findByTestId('compare-route-echo');
		expect(hubEcho.textContent).toBe('/models/compare?runs=run-1,run-2');
		hubView.unmount();

		// 3. Entry point 2: TrainingRunDetailView "So sánh với mô hình khác" modal
		renderWithProviders(
			<Routes>
				<Route path="/models/runs/:runId" element={<TrainingRunDetailView />} />
				<Route path="/models/compare" element={<CompareLocationEcho />} />
			</Routes>,
			{ initialEntries: ['/models/runs/run-1'] }
		);

		const openCompareBtn = await screen.findByRole('button', {
			name: /So sánh với mô hình khác/i,
		});
		fireEvent.click(openCompareBtn);

		const peerRunCheckbox = await screen.findByLabelText(/Random Forest Baseline/i);
		fireEvent.click(peerRunCheckbox);

		fireEvent.click(screen.getByRole('button', { name: /Mở màn hình so sánh/i }));
		await waitFor(() => {
			expect(screen.getByTestId('compare-route-echo').textContent).toBe(
				'/models/compare?runs=run-1,run-2'
			);
		});
	});

	it('renders empty state when fewer than 2 runs are selected and surfaces API errors cleanly', async () => {
		registerCompareHandlers();

		const singleView = renderWithProviders(
			<Routes>
				<Route path="/models/compare" element={<ModelComparisonView />} />
			</Routes>,
			{ initialEntries: ['/models/compare?runs=run-1'] }
		);
		expect(
			await screen.findByText(/Cần chọn ít nhất 2 lượt huấn luyện COMPLETED để so sánh/i)
		).toBeInTheDocument();
		singleView.unmount();

		server.use(
			http.post(`${API}/v1/training/runs/compare`, () =>
				HttpResponse.json({ detail: 'Không thể so sánh các lượt chạy đã chọn' }, { status: 500 })
			)
		);
		renderWithProviders(
			<Routes>
				<Route path="/models/compare" element={<ModelComparisonView />} />
			</Routes>,
			{ initialEntries: ['/models/compare?runs=run-1,run-2'] }
		);
		expect(
			await screen.findByText(/Không thể so sánh các lượt chạy đã chọn/i)
		).toBeInTheDocument();
	});
});
