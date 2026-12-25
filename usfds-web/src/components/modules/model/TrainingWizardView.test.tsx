import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { TrainingWizardView } from './TrainingWizardView';

const PROJECT_ID = '11111111-1111-1111-1111-111111111111';
const DATASET_ID = '22222222-2222-2222-2222-222222222222';
const ARTIFACT_ID = '33333333-3333-3333-3333-333333333333';
const MODEL_ID = '44444444-4444-4444-4444-444444444444';
const GNN_MODEL_ID = '55555555-5555-5555-5555-555555555555';

function registerWizardCatalogHandlers() {
	server.use(
		http.get(`${API}/v1/projects`, () =>
			HttpResponse.json({
				success: true,
				data: {
					items: [
						{
							project_id: PROJECT_ID,
							project_name: 'Fraud Lab',
							description: 'Test project',
							created_at: '2026-11-20T00:00:00Z',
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
					items: [
						{
							dataset_id: DATASET_ID,
							project_id: PROJECT_ID,
							dataset_name: 'fraud_tx',
							display_name: 'Giao dịch gian lận',
							created_at: '2026-11-20T00:00:00Z',
						},
					],
					nextCursor: null,
				},
			})
		),
		http.get(`${API}/v1/datasets/${DATASET_ID}`, () =>
			HttpResponse.json({
				success: true,
				data: {
					dataset: {
						dataset_id: DATASET_ID,
						project_id: PROJECT_ID,
						dataset_name: 'fraud_tx',
						display_name: 'Giao dịch gian lận',
					},
					artifacts: [
						{
							artifact_id: ARTIFACT_ID,
							dataset_id: DATASET_ID,
							pipeline_stage: 'FEATURE_ENGINEERED',
							validation_status: 'PASSED',
							row_count: 150000,
							column_count: 24,
							storage_path: 'datasets/fe',
							created_at: '2026-11-20T00:00:00Z',
						},
					],
				},
			})
		),
		http.get(`${API}/v1/training/artifacts/${ARTIFACT_ID}/columns`, () =>
			HttpResponse.json({
				success: true,
				data: {
					artifact_id: ARTIFACT_ID,
					dataset_id: DATASET_ID,
					pipeline_stage: 'FEATURE_ENGINEERED',
					columns: [
						{ name: 'amount', duckdb_type: 'DOUBLE', logical_type: 'numeric', is_non_ml: false, is_selectable: true },
						{ name: 'tx_count_1h', duckdb_type: 'BIGINT', logical_type: 'numeric', is_non_ml: false, is_selectable: true },
						{ name: 'merchant_cat', duckdb_type: 'VARCHAR', logical_type: 'categorical', is_non_ml: false, is_selectable: true },
						{ name: 'user_id', duckdb_type: 'VARCHAR', logical_type: 'categorical', is_non_ml: true, is_selectable: false },
						{ name: 'timestamp', duckdb_type: 'TIMESTAMP', logical_type: 'datetime', is_non_ml: true, is_selectable: false },
					],
					non_ml_columns: ['user_id', 'timestamp'],
				},
			})
		),
		http.get(`${API}/v1/training/models`, () =>
			HttpResponse.json({
				success: true,
				data: {
					items: [
						{
							model_id: MODEL_ID,
							project_id: null,
							model_name: 'random_forest',
							display_name: 'Random Forest Classifier',
							execution_type: 'BUILTIN',
							default_hyperparameters: { n_estimators: 100 },
							hyperparameter_schema: {
								type: 'object',
								properties: {
									n_estimators: {
										type: 'integer',
										default: 100,
										minimum: 10,
										maximum: 1000,
										ui_group: 'basic',
										description: 'Số cây quyết định',
									},
								},
							},
							training_capabilities: {
								supports_builtin_preprocessing: true,
								supports_resampling: true,
								supports_early_stopping: false,
								resampling_disabled_reason: null,
							},
							default_preprocessing_config: {
								imputation: {
									numeric_strategy: 'median',
									numeric_fill_value: 0,
									categorical_strategy: 'most_frequent',
									categorical_fill_value: 'missing',
								},
								outlier_clipping: { enabled: false, lower_percentile: 0.01, upper_percentile: 0.99 },
								scaler: 'none',
								categorical_encoder: 'one_hot',
								max_categories: 32,
								dim_reduction: { method: 'none', n_components: 10, k_features: 15 },
								resampling: { method: 'none', sampling_strategy: 'auto', random_state: 42 },
								validation: { val_ratio: 0.0, early_stopping_patience: null },
							},
							created_at: '2026-11-20T00:00:00Z',
						},
						{
							model_id: GNN_MODEL_ID,
							project_id: null,
							model_name: 'gnn_temporal',
							display_name: 'Temporal GNN',
							execution_type: 'BUILTIN',
							default_hyperparameters: { hidden_dim: 64, activation: 'relu' },
							hyperparameter_schema: {
								type: 'object',
								properties: {
									hidden_dim: {
										type: 'integer',
										default: 64,
										minimum: 16,
										maximum: 512,
										ui_group: 'basic',
										description: 'Số chiều ẩn',
									},
									activation: {
										type: 'string',
										default: 'relu',
										enum: ['relu', 'gelu', 'silu'],
										ui_group: 'advanced',
										description: 'Hàm kích hoạt',
									},
								},
							},
							training_capabilities: {
								supports_builtin_preprocessing: true,
								supports_resampling: false,
								supports_early_stopping: true,
								resampling_disabled_reason: 'Mô hình đồ thị/chuỗi giữ nguyên cấu trúc thời gian và đồ thị nên không hỗ trợ resampling.',
							},
							default_preprocessing_config: {
								imputation: {
									numeric_strategy: 'median',
									numeric_fill_value: 0,
									categorical_strategy: 'most_frequent',
									categorical_fill_value: 'missing',
								},
								outlier_clipping: { enabled: false, lower_percentile: 0.01, upper_percentile: 0.99 },
								scaler: 'standard',
								categorical_encoder: 'one_hot',
								max_categories: 32,
								dim_reduction: { method: 'none', n_components: 10, k_features: 15 },
								resampling: { method: 'none', sampling_strategy: 'auto', random_state: 42 },
								validation: { val_ratio: 0.15, early_stopping_patience: 5 },
							},
							created_at: '2026-11-20T00:00:00Z',
						},
					],
					nextCursor: null,
				},
			})
		)
	);
}

describe('TrainingWizardView compute target selector (ISS-009)', () => {
	it('test_training_wizard_displays_compute_recommendation_and_submits_target', async () => {
		registerWizardCatalogHandlers();

		const capturedPayloads: Array<Record<string, unknown>> = [];
		server.use(
			http.get(`${API}/v1/training/compute-targets`, () =>
				HttpResponse.json({
					success: true,
					data: {
						targets: [
							{
								target_id: 'auto',
								display_name: 'Tự động chọn (Auto)',
								provider_type: 'auto',
								available: true,
								reason: 'Tự động chọn theo quy mô dữ liệu và loại mô hình.',
								resource_tiers: ['cpu', 'gpu'],
							},
							{
								target_id: 'local',
								display_name: 'Local / Dedicated Worker',
								provider_type: 'local',
								available: true,
								reason: null,
								resource_tiers: ['cpu'],
							},
							{
								target_id: 'modal',
								display_name: 'Modal Serverless',
								provider_type: 'remote',
								available: true,
								reason: null,
								resource_tiers: ['cpu', 'gpu'],
							},
						],
						recommendation: {
							requested_target: 'auto',
							resolved_target: 'modal',
							resource_tier: 'cpu',
							provider: 'modal',
							selection_reason: 'Tập dữ liệu lớn (150,000 dòng >= 100,000); đề xuất chạy CPU từ xa trên Modal Serverless.',
						},
					},
				})
			),
			http.post(`${API}/v1/training/runs`, async ({ request }) => {
				capturedPayloads.push((await request.json()) as Record<string, unknown>);
				return HttpResponse.json({
					success: true,
					data: {
						run_id: '55555555-5555-5555-5555-555555555555',
						project_id: PROJECT_ID,
						model_id: MODEL_ID,
						run_name: 'run-modal-test',
						status: 'RUNNING',
						compute_target: 'modal',
						external_job_id: 'fc-999',
						default_threshold: 0.5,
						created_at: '2026-11-25T00:00:00Z',
					},
				});
			})
		);

		renderWithProviders(<TrainingWizardView />, {
			initialEntries: [`/models/train?modelId=${MODEL_ID}&artifactId=${ARTIFACT_ID}`],
		});

		// Step 1 -> Step 2
		const nextToModelBtn = await screen.findByRole('button', {
			name: /tiếp theo: thuật toán & cấu hình/i,
		});
		await waitFor(() => expect(nextToModelBtn).not.toBeDisabled());
		fireEvent.click(nextToModelBtn);

		// Verify live summary strip & 3 config tabs exist
		expect(screen.getByRole('tab', { name: 'Siêu tham số' })).toBeInTheDocument();
		expect(screen.getByRole('tab', { name: 'Tiền xử lý' })).toBeInTheDocument();
		expect(screen.getByRole('tab', { name: 'Chọn đặc trưng' })).toBeInTheDocument();

		// Step 2 -> Step 3
		const nextToReviewBtn = await screen.findByRole('button', {
			name: /tiếp theo: xem lại & chạy/i,
		});
		await waitFor(() => expect(nextToReviewBtn).not.toBeDisabled());
		fireEvent.click(nextToReviewBtn);

		// Verify recommendation and Vietnamese reason are rendered
		expect(
			await screen.findByText(/Tập dữ liệu lớn \(150,000 dòng >= 100,000\)/i)
		).toBeInTheDocument();
		expect(screen.getByText('Modal Serverless')).toBeInTheDocument();

		// Manually select Modal Serverless and submit
		fireEvent.click(screen.getByRole('button', { name: /Modal Serverless/i }));
		fireEvent.click(screen.getByRole('button', { name: /Bắt đầu huấn luyện/i }));

		await waitFor(() => {
			expect(capturedPayloads).toHaveLength(1);
		});
		expect(capturedPayloads[0]?.compute_target).toBe('modal');
	});

	it('displays Vietnamese error message when compute-targets endpoint fails', async () => {
		registerWizardCatalogHandlers();

		server.use(
			http.get(`${API}/v1/training/compute-targets`, () =>
				HttpResponse.json(
					{ success: false, error: 'Lỗi máy chủ compute-targets' },
					{ status: 500 }
				)
			)
		);

		renderWithProviders(<TrainingWizardView />, {
			initialEntries: [`/models/train?modelId=${MODEL_ID}&artifactId=${ARTIFACT_ID}`],
		});

		const nextToModelBtn = await screen.findByRole('button', {
			name: /tiếp theo: thuật toán & cấu hình/i,
		});
		await waitFor(() => expect(nextToModelBtn).not.toBeDisabled());
		fireEvent.click(nextToModelBtn);

		const nextToReviewBtn = await screen.findByRole('button', {
			name: /tiếp theo: xem lại & chạy/i,
		});
		await waitFor(() => expect(nextToReviewBtn).not.toBeDisabled());
		fireEvent.click(nextToReviewBtn);

		expect(
			await screen.findByText(/Không tải được gợi ý môi trường tính toán/i)
		).toBeInTheDocument();
	});

	it('test_training_wizard_preprocessing_resampling_lock_and_clone', async () => {
		registerWizardCatalogHandlers();
		const capturedPayloads: Array<Record<string, unknown>> = [];

		server.use(
			http.get(`${API}/v1/training/compute-targets`, () =>
				HttpResponse.json({
					success: true,
					data: {
						recommended_target: 'local',
						reason: 'Phù hợp chạy cục bộ.',
						targets: [
							{ target: 'local', label: 'Local CPU', available: true, reason: 'Sẵn sàng' },
						],
					},
				})
			),
			http.get(`${API}/v1/training/runs/run-clone-1`, () =>
				HttpResponse.json({
					success: true,
					data: {
						run_id: 'run-clone-1',
						project_id: PROJECT_ID,
						model_id: MODEL_ID,
						dataset_artifact_id: ARTIFACT_ID,
						run_name: 'Clone Source Run',
						status: 'COMPLETED',
						hyperparameters: { n_estimators: 250 },
						selected_features: ['amount', 'tx_count_1h'],
						preprocessing_config: {
							imputation: {
								numeric_strategy: 'median',
								numeric_fill_value: 0,
								categorical_strategy: 'most_frequent',
								categorical_fill_value: 'missing',
							},
							outlier_clipping: { enabled: true, lower_percentile: 0.01, upper_percentile: 0.99 },
							scaler: 'robust',
							categorical_encoder: 'binary',
							max_categories: 32,
							dim_reduction: { method: 'pca', n_components: 2, k_features: 15 },
							resampling: { method: 'smote', sampling_strategy: 'auto', random_state: 42 },
							validation: { val_ratio: 0.2, early_stopping_patience: null },
						},
						compute_target: 'local',
						created_at: '2026-12-10T00:00:00Z',
					},
				})
			),
			http.post(`${API}/v1/training/runs`, async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				capturedPayloads.push(body);
				return HttpResponse.json({
					success: true,
					data: {
						run_id: 'run-cloned-new',
						project_id: PROJECT_ID,
						model_id: MODEL_ID,
						dataset_artifact_id: ARTIFACT_ID,
						run_name: 'cloned-run',
						status: 'RUNNING',
						created_at: '2026-12-18T00:00:00Z',
					},
				});
			})
		);

		// Part A: Selecting gnn_temporal locks resampling and separates Basic/Advanced hyperparams
		const firstRender = renderWithProviders(<TrainingWizardView />, {
			initialEntries: [`/models/train?modelId=${MODEL_ID}&artifactId=${ARTIFACT_ID}`],
		});

		const nextBtn1 = await screen.findByRole('button', {
			name: /tiếp theo: thuật toán & cấu hình/i,
		});
		await waitFor(() => expect(nextBtn1).not.toBeDisabled());
		fireEvent.click(nextBtn1);

		const gnnCard = await screen.findByRole('button', { name: /Temporal GNN/i });
		fireEvent.click(gnnCard);

		// Advanced hyperparams collapsed by default, shown on toggle
		expect(screen.queryByLabelText(/activation/i)).not.toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: /Tham số nâng cao/i }));
		expect(screen.getByLabelText(/activation/i)).toBeInTheDocument();

		// Switch to Tiền xử lý tab and verify resampling lock
		fireEvent.click(screen.getByRole('tab', { name: 'Tiền xử lý' }));
		expect(
			await screen.findByText(/không hỗ trợ resampling/i)
		).toBeInTheDocument();
		const resamplingSelect = screen.getByLabelText(/Cân bằng lớp/i) as HTMLSelectElement;
		expect(resamplingSelect).toBeDisabled();
		firstRender.unmount();

		// Part B: ?cloneFromRunId= prefills preprocessing_config, selected_features & hyperparameters and submits them
		renderWithProviders(<TrainingWizardView />, {
			initialEntries: [`/models/train?modelId=${MODEL_ID}&artifactId=${ARTIFACT_ID}&cloneFromRunId=run-clone-1`],
		});

		const nextBtn2 = await screen.findByRole('button', {
			name: /tiếp theo: thuật toán & cấu hình/i,
		});
		await waitFor(() => expect(nextBtn2).not.toBeDisabled());
		fireEvent.click(nextBtn2);

		fireEvent.click(screen.getByRole('tab', { name: 'Tiền xử lý' }));
		await waitFor(() => {
			expect((screen.getByLabelText(/Chuẩn hóa số/i) as HTMLSelectElement).value).toBe('robust');
		});
		expect((screen.getByLabelText(/Cân bằng lớp/i) as HTMLSelectElement).value).toBe('smote');

		const reviewBtn = screen.getByRole('button', { name: /tiếp theo: xem lại & chạy/i });
		fireEvent.click(reviewBtn);

		fireEvent.click(await screen.findByRole('button', { name: /Bắt đầu huấn luyện/i }));

		await waitFor(() => expect(capturedPayloads).toHaveLength(1));
		expect(capturedPayloads[0]?.selected_features).toEqual(['amount', 'tx_count_1h']);
		expect((capturedPayloads[0]?.hyperparameters as Record<string, unknown>)?.n_estimators).toBe(250);
		expect((capturedPayloads[0]?.preprocessing_config as Record<string, unknown>)?.scaler).toBe('robust');
		expect(
			((capturedPayloads[0]?.preprocessing_config as Record<string, unknown>)?.resampling as Record<string, unknown>)?.method
		).toBe('smote');
	});
});
