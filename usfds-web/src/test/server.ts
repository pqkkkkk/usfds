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
					unflagged_params: { maturity_days: 7 },
					readiness_policy: 'threshold_ratio',
					readiness_params: { threshold_ratio: 0.8, min_verified_cases: 1, max_wait_days: 30 },
					min_labeled_rows: 20,
					min_positive_samples: 1,
					min_negative_samples: 1,
					debounce_seconds: 120,
					allow_manual_promote: true,
				},
				available_unflagged_policies: [
					{
						policy_key: 'assume_legit_after_maturity',
						display_name: 'Giả định hợp lệ sau thời gian chờ chín nhãn',
						description: 'Gán nhãn 0 cho giao dịch ALLOW sau maturity_days ngày.',
						params_schema: [
							{
								name: 'maturity_days',
								label: 'Số ngày chờ chín (maturity_days)',
								param_type: 'int',
								default: 7,
								min_value: 0,
							},
						],
					},
				],
				available_readiness_policies: [
					{
						policy_key: 'threshold_ratio',
						display_name: 'Đạt tỷ lệ xác minh & thời gian chờ',
						description: 'Đạt tỷ lệ ca điều tra hoàn tất tối thiểu.',
						params_schema: [
							{ name: 'threshold_ratio', label: 'Tỷ lệ xác minh tối thiểu', param_type: 'float', default: 0.8 },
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
];

export const server = setupServer(...defaultHandlers);
