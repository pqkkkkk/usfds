import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { Route, Routes, useLocation } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { TrainingRunDetailView } from './TrainingRunDetailView';

describe('TrainingRunDetailView', () => {
	const renderRunDetail = (runId: string) =>
		renderWithProviders(
			<Routes>
				<Route path="/models/runs/:runId" element={<TrainingRunDetailView />} />
			</Routes>,
			{ initialEntries: [`/models/runs/${runId}`] }
		);

	it('test_training_run_detail_renders_task105_metrics_and_card_pr_curve', async () => {
		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [{ project_id: 'proj-1', project_name: 'Project One', status: 'ACTIVE', created_at: '2026-11-28T00:00:00Z' }],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs/run-105`, () =>
				HttpResponse.json({
					success: true,
					data: {
						run_id: 'run-105',
						project_id: 'proj-1',
						model_id: 'm1',
						version_id: 'v1',
						run_name: 'XGBoost TASK-105',
						status: 'COMPLETED',
						accuracy: 0.99,
						precision_score: 0.78,
						recall_score: 0.74,
						f1_score: 0.76,
						default_threshold: 0.5,
						recommended_threshold: 0.42,
						created_at: '2026-11-28T00:00:00Z',
						custom_metrics: {
							pr_auc: 0.8421,
							roc_auc: 0.9512,
							f2_score: 0.75,
							mcc: 0.7123,
							best_mcc: 0.7456,
							precision_at_100: 0.82,
							precision_at_0_2_recall: 0.9012,
							auc_pr_card: 0.8765,
							cp_at_100: 0.79,
							precision_at_k: {
								'50': { overall: 0.88, daily_avg: 0.84, days_evaluated: 5 },
								'100': { overall: 0.82, daily_avg: 0.78, days_evaluated: 5 },
								'200': { overall: 0.71, daily_avg: 0.69, days_evaluated: 5 },
								'500': { overall: 0.52, daily_avg: 0.5, days_evaluated: 5 },
							},
							card_precision_at_k: {
								'50': { overall: 0.86, daily_avg: 0.81, days_evaluated: 5 },
								'100': { overall: 0.79, daily_avg: 0.75, days_evaluated: 5 },
								'200': { overall: 0.66, daily_avg: 0.62, days_evaluated: 5 },
								'500': { overall: 0.48, daily_avg: 0.45, days_evaluated: 5 },
							},
							card_metrics_meta: {
								available: true,
								card_column: 'card_id',
								unique_cards: 1200,
								fraud_cards: 90,
							},
							confusion_matrix: { tn: 900, fp: 10, fn: 12, tp: 78 },
							threshold_tuning_grid: [
								{ threshold: 0.42, precision: 0.8, recall: 0.78, f1_score: 0.79, f2_score: 0.78, accuracy: 0.99, mcc: 0.7456, tp: 80, fp: 8, fn: 10, tn: 902 },
							],
							recommended_thresholds: {
								best_f1: { threshold: 0.42, precision: 0.8, recall: 0.78, f1_score: 0.79, f2_score: 0.78, accuracy: 0.99, mcc: 0.7456, tp: 80, fp: 8, fn: 10, tn: 902 },
								best_f2: { threshold: 0.35, precision: 0.72, recall: 0.85, f1_score: 0.78, f2_score: 0.82, accuracy: 0.98, mcc: 0.72, tp: 85, fp: 15, fn: 5, tn: 895 },
								best_mcc: { threshold: 0.42, precision: 0.8, recall: 0.78, f1_score: 0.79, f2_score: 0.78, accuracy: 0.99, mcc: 0.7456, tp: 80, fp: 8, fn: 10, tn: 902 },
							},
							roc_curve: { fpr: [0, 0.1, 1], tpr: [0, 0.8, 1] },
							pr_curve: { precision: [1, 0.85, 0.1], recall: [0, 0.7, 1] },
							pr_curve_card: { precision: [1, 0.89, 0.2], recall: [0, 0.75, 1] },
						},
					},
				})
			),
			http.get(`${API}/v1/training/models/m1`, () =>
				HttpResponse.json({ success: true, data: { model_id: 'm1', model_name: 'xgboost', display_name: 'XGBoost', execution_type: 'BUILTIN', created_at: '2026-11-28T00:00:00Z' } })
			),
			http.get(`${API}/v1/training/versions/v1`, () =>
				HttpResponse.json({
					success: true,
					data: { version_id: 'v1', model_id: 'm1', semver: '1.0.0', artifact_uri: 'models/v1/model.joblib', decision_threshold: 0.42, status: 'DRAFT', registered_at: '2026-11-28T00:00:00Z' },
				})
			),
			http.get(`${API}/v1/training/runs/run-105/lineage`, () =>
				HttpResponse.json({ success: true, data: { nodes: [], edges: [] } })
			)
		);

		renderRunDetail('run-105');

		expect((await screen.findAllByText('XGBoost TASK-105')).length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText('Best MCC')).toBeInTheDocument();
		expect(screen.getAllByText('0.7456').length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText('0.9012')).toBeInTheDocument();
		expect(screen.getAllByText(/0\.8765/).length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText(/Best MCC \(0\.42\)/)).toBeInTheDocument();
		expect(screen.getByText(/Đường cong PR theo Thẻ/)).toBeInTheDocument();
		expect(screen.getByText(/card_id/)).toBeInTheDocument();
		expect(screen.getByText('1,200')).toBeInTheDocument();
		expect(screen.getByText('5')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Tỷ lệ %' })).toBeInTheDocument();
		expect(screen.getAllByTestId('operating-point-marker').length).toBeGreaterThanOrEqual(2);
		expect(screen.queryByText(/Row %/)).not.toBeInTheDocument();
		expect(screen.queryByText(/Youden J/)).not.toBeInTheDocument();
		expect(screen.queryByText(/Recall ≥ 90%/)).not.toBeInTheDocument();
		expect(screen.queryByText(/Phân bố điểm/)).not.toBeInTheDocument();
	});

	it('test_training_run_detail_legacy_run_shows_fallback_dashes', async () => {
		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [{ project_id: 'proj-1', project_name: 'Project One', status: 'ACTIVE', created_at: '2026-11-28T00:00:00Z' }],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs/run-legacy`, () =>
				HttpResponse.json({
					success: true,
					data: {
						run_id: 'run-legacy',
						project_id: 'proj-1',
						model_id: 'm1',
						run_name: 'Legacy Run',
						status: 'COMPLETED',
						f1_score: 0.65,
						created_at: '2026-11-20T00:00:00Z',
						custom_metrics: {
							pr_auc: 0.71,
							roc_auc: 0.85,
						},
					},
				})
			),
			http.get(`${API}/v1/training/models/m1`, () =>
				HttpResponse.json({ success: true, data: { model_id: 'm1', model_name: 'random_forest', display_name: 'Random Forest', execution_type: 'BUILTIN', created_at: '2026-11-20T00:00:00Z' } })
			),
			http.get(`${API}/v1/training/runs/run-legacy/lineage`, () =>
				HttpResponse.json({ success: true, data: { nodes: [], edges: [] } })
			)
		);

		renderRunDetail('run-legacy');

		expect((await screen.findAllByText('Legacy Run')).length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText('Không có dữ liệu đường cong PR theo thẻ')).toBeInTheDocument();
		expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(4);
	});

	it('test_training_run_detail_surfaces_api_error_cleanly', async () => {
		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [{ project_id: 'proj-1', project_name: 'Project One', status: 'ACTIVE', created_at: '2026-11-28T00:00:00Z' }],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs/run-missing`, () =>
				HttpResponse.json({ detail: 'Training run không tồn tại' }, { status: 404 })
			)
		);

		renderRunDetail('run-missing');

		expect(await screen.findByText('Training run không tồn tại')).toBeInTheDocument();
		expect(screen.getByText('Không thể tải kết quả huấn luyện')).toBeInTheDocument();
	});

	afterEach(() => {
		vi.useRealTimers();
	});

	it('test_training_run_detail_polling_does_not_overlap_inflight_requests', async () => {
		let callCount = 0;
		let releaseSecondPoll: (() => void) | null = null;

		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [{ project_id: 'proj-1', project_name: 'Project One', status: 'ACTIVE', created_at: '2026-12-01T00:00:00Z' }],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs/run-poll`, async () => {
				callCount += 1;
				if (callCount === 1) {
					return HttpResponse.json({
						success: true,
						data: {
							run_id: 'run-poll',
							project_id: 'proj-1',
							model_id: 'm1',
							run_name: 'Polling Run',
							status: 'RUNNING',
							created_at: '2026-12-01T00:00:00Z',
						},
					});
				}
				if (callCount === 2) {
					await new Promise<void>((resolve) => {
						releaseSecondPoll = resolve;
					});
					return HttpResponse.json({
						success: true,
						data: {
							run_id: 'run-poll',
							project_id: 'proj-1',
							model_id: 'm1',
							run_name: 'Polling Run',
							status: 'COMPLETED',
							f1_score: 0.91,
							created_at: '2026-12-01T00:00:00Z',
						},
					});
				}
				return HttpResponse.json({
					success: true,
					data: {
						run_id: 'run-poll',
						project_id: 'proj-1',
						model_id: 'm1',
						run_name: 'Polling Run',
						status: 'COMPLETED',
						f1_score: 0.91,
						created_at: '2026-12-01T00:00:00Z',
					},
				});
			}),
			http.get(`${API}/v1/training/models/m1`, () =>
				HttpResponse.json({
					success: true,
					data: {
						model_id: 'm1',
						model_name: 'random_forest',
						display_name: 'Random Forest',
						execution_type: 'BUILTIN',
						created_at: '2026-12-01T00:00:00Z',
					},
				})
			),
			http.get(`${API}/v1/training/runs/run-poll/lineage`, () =>
				HttpResponse.json({ success: true, data: { nodes: [], edges: [] } })
			)
		);

		vi.useFakeTimers({ shouldAdvanceTime: true });
		renderRunDetail('run-poll');

		await vi.waitFor(() => {
			expect(callCount).toBe(1);
		});

		// Advance past 2500ms to trigger the 2nd poll (held in-flight)
		await vi.advanceTimersByTimeAsync(2600);
		expect(callCount).toBe(2);
		expect(releaseSecondPoll).not.toBeNull();

		// While 2nd poll is still in-flight, advancing another 6000ms must NOT start overlapping polls
		await vi.advanceTimersByTimeAsync(6000);
		expect(callCount).toBe(2);

		// Resolve 2nd poll with COMPLETED and verify polling stops cleanly
		releaseSecondPoll!();
		await vi.waitFor(() => {
			expect(screen.getByText('COMPLETED')).toBeInTheDocument();
		});
		await vi.advanceTimersByTimeAsync(5000);
		expect(callCount).toBe(2);
	});

	it('test_training_run_detail_renders_preprocessing_summary_and_clone_link', async () => {
		const TrainLocationEcho = () => {
			const loc = useLocation();
			return <div data-testid="train-target-url">{`${loc.pathname}${loc.search}`}</div>;
		};

		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [{ project_id: 'proj-1', project_name: 'Project One', status: 'ACTIVE', created_at: '2026-12-10T00:00:00Z' }],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs/run-preproc-1`, () =>
				HttpResponse.json({
					success: true,
					data: {
						run_id: 'run-preproc-1',
						project_id: 'proj-1',
						model_id: 'm1',
						dataset_artifact_id: 'art-1',
						run_name: 'Preproc Run',
						status: 'COMPLETED',
						f1_score: 0.88,
						selected_features: ['amount', 'merchant_cat'],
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
						created_at: '2026-12-10T00:00:00Z',
					},
				})
			),
			http.get(`${API}/v1/training/models/m1`, () =>
				HttpResponse.json({
					success: true,
					data: {
						model_id: 'm1',
						model_name: 'random_forest',
						display_name: 'Random Forest',
						execution_type: 'BUILTIN',
						created_at: '2026-12-10T00:00:00Z',
					},
				})
			),
			http.get(`${API}/v1/training/runs/run-preproc-1/lineage`, () =>
				HttpResponse.json({ success: true, data: { nodes: [], edges: [] } })
			)
		);

		renderWithProviders(
			<Routes>
				<Route path="/models/runs/:runId" element={<TrainingRunDetailView />} />
				<Route path="/models/train" element={<TrainLocationEcho />} />
			</Routes>,
			{ initialEntries: ['/models/runs/run-preproc-1'] }
		);

		expect((await screen.findAllByText('Preproc Run')).length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText(/Tiền xử lý & Đặc trưng/i)).toBeInTheDocument();
		expect(screen.getByText(/robust/i)).toBeInTheDocument();
		expect(screen.getByText(/smote/i)).toBeInTheDocument();
		expect(screen.getByText(/amount/)).toBeInTheDocument();
		expect(screen.getByText(/merchant_cat/)).toBeInTheDocument();

		const cloneBtn = screen.getByRole('button', { name: /Huấn luyện lại \/ Clone/i });
		fireEvent.click(cloneBtn);

		const targetUrl = await screen.findByTestId('train-target-url');
		expect(targetUrl.textContent).toContain('cloneFromRunId=run-preproc-1');
	});
});
