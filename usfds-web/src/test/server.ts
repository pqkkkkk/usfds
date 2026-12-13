import { http, HttpResponse } from 'msw';
import { setupServer } from 'msw/node';

// Tests run with VITE_API_BASE_URL='' (see vite.config.ts `test.env`), so the client calls `/api/...`.
export const API = '/api';

// Default handlers for requests every render makes (ProjectProvider loads projects on mount).
// Override per test with `server.use(...)`.
export const defaultHandlers = [
	http.get(`${API}/v1/auth/mode`, () =>
		HttpResponse.json({ success: true, data: { auth_mode: 'local_auto' } })
	),
	http.get(`${API}/v1/auth/me`, () =>
		HttpResponse.json({
			success: true,
			data: {
				user_id: '00000000-0000-0000-0000-000000000001',
				username: 'admin',
				email: 'admin@usfds.local',
				full_name: 'System Admin',
				status: 'ACTIVE',
				last_login_at: null,
				is_system_admin: true,
				system_role_keys: ['system_admin'],
				system_permissions: {},
				projects: [],
			},
		})
	),
	http.get(`${API}/v1/projects`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })),
	http.get(`${API}/v1/system-metadata/label-feedback-policy`, () =>
		HttpResponse.json({
			success: true,
			data: {
				config: {
					unflagged_policy: 'assume_legit_after_maturity',
					unflagged_params: { maturity_days: 7, maturity_reference: 'tx_timestamp' },
					readiness_policy: 'threshold_ratio',
					readiness_params: { min_verified_cases: 1, min_resolution_ratio: 0.8 },
					min_labeled_rows: 20,
					min_positive_samples: 1,
					min_negative_samples: 1,
					debounce_seconds: 120,
					allow_manual_promote: true,
				},
				available_unflagged_policies: [
					{
						policy_key: 'assume_legit_after_maturity',
						display_name: 'Mặc định hợp lệ sau thời gian trưởng thành (ALLOW → 0)',
						description: 'Gán nhãn 0 cho giao dịch ALLOW sau maturity_days ngày.',
						params_schema: [
							{
								name: 'maturity_days',
								label: 'Số ngày trưởng thành (maturity_days)',
								param_type: 'integer',
								default: 0,
								min_value: 0,
								max_value: 365,
							},
							{
								name: 'maturity_reference',
								label: 'Mốc thời gian tính trưởng thành',
								param_type: 'select',
								default: 'tx_timestamp',
								options: [
									{ value: 'tx_timestamp', label: 'Thời điểm giao dịch (tx_timestamp)' },
									{ value: 'job_completed_at', label: 'Thời điểm hoàn tất phát hiện (job_completed_at)' },
								],
							},
						],
					},
				],
				available_readiness_policies: [
					{
						policy_key: 'threshold_ratio',
						display_name: 'Ngưỡng số ca xác minh tối thiểu & tỷ lệ giải quyết cảnh báo',
						description: 'Đạt tỷ lệ ca điều tra hoàn tất tối thiểu.',
						params_schema: [
							{
								name: 'min_verified_cases',
								label: 'Số ca đã xác minh tối thiểu',
								param_type: 'integer',
								default: 1,
								min_value: 0,
							},
							{
								name: 'min_resolution_ratio',
								label: 'Tỷ lệ cảnh báo đã giải quyết tối thiểu (0.0 – 1.0)',
								param_type: 'number',
								default: 0.8,
								min_value: 0,
								max_value: 1,
							},
						],
					},
				],
				updated_at: '2026-12-06T00:00:00Z',
				updated_by: 'system',
			},
		})
	),
	http.get(`${API}/v1/datasets/:datasetId/feedback-jobs`, () =>
		HttpResponse.json({ success: true, data: [] })
	),
	http.get(`${API}/v1/datasets/ingestion-runs`, () =>
		HttpResponse.json({ success: true, data: [] })
	),
	http.get(`${API}/v1/datasets/ingestion-schedules`, () =>
		HttpResponse.json({ success: true, data: [] })
	),
	http.get(`${API}/v1/datasets/ingestion-api-keys`, () =>
		HttpResponse.json({ success: true, data: [] })
	),
	http.get(`${API}/v1/system-metadata/ingestion-settings`, () =>
		HttpResponse.json({
			success: true,
			data: {
				max_file_size_mb: 250,
				max_pull_rows: 200000,
				pull_batch_size: 20000,
				query_timeout_seconds: 120,
				min_interval_minutes: 1,
				default_interval_minutes: 60,
				default_watermark_lag_seconds: 10,
				stale_run_timeout_minutes: 30,
				scheduler_enabled: true,
			},
		})
	),
	http.get(`${API}/v1/system-metadata/maintenance-status`, () =>
		HttpResponse.json({
			success: true,
			data: {
				status: 'IDLE',
				is_maintenance_active: false,
				migration_id: null,
				domain: null,
				source_engine_id: null,
				target_engine_id: null,
				sync_mode: 'incremental',
				include_archived: true,
				reason: null,
				error_message: null,
				started_by: null,
				started_at: null,
				drain_completed_at: null,
				completed_at: null,
				updated_at: null,
				active_workloads: {
					training_runs: 0,
					detection_jobs: 0,
					ingestion_runs: 0,
					label_feedback_jobs: 0,
					olap_sync_jobs: 0,
					graph_sync_jobs: 0,
					total: 0,
				},
				progress: {
					total_projects: 0,
					total_jobs: 0,
					synced_jobs: 0,
					pending_jobs: 0,
					syncing_jobs: 0,
					failed_jobs: 0,
				},
				active_olap_engine_id: 'duckdb',
				active_graph_engine_id: 'ladybug',
			},
		})
	),
];

export const server = setupServer(...defaultHandlers);
