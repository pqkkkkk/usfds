import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { AdminUsersPage } from '@/pages/AdminUsersPage';
import { DatasetHubView } from './DatasetHubView';
import type {
	DataSourceConnection,
	IngestionApiKey,
	IngestionPolicy,
	IngestionRun,
	IngestionSchedule,
} from '@/types/ingestion';

const PROJECT_ID = '11111111-1111-1111-1111-111111111111';
const USER_ID = '00000000-0000-0000-0000-000000000001';
const CONNECTION_ID = 'c0000000-0000-0000-0000-000000000001';
const NOW = '2026-12-06T10:00:00Z';

const SAMPLE_PROJECT = {
	project_id: PROJECT_ID,
	project_name: 'Dự án nạp dữ liệu',
	description: 'Test',
	user_id: USER_ID,
	status: 'ACTIVE',
	is_schema_locked: false,
	raw_schema: null,
	datasets_count: 0,
	rules_count: 0,
	detection_jobs_count: 0,
	created_at: NOW,
	updated_at: NOW,
};

const SQL_CONNECTION: DataSourceConnection = {
	connection_id: CONNECTION_ID,
	project_id: null,
	name: 'Core Banking',
	connector_type: 'sql_database',
	non_secret_config: {
		dialect: 'postgresql',
		host: 'bank-db.internal',
		port: 5432,
		database: 'corebank',
		username: 'readonly',
		ssl_mode: 'require',
		allowed_tables: ['transactions'],
	},
	has_secret: true,
	is_active: true,
	created_at: NOW,
	updated_at: NOW,
};

const POLICY: IngestionPolicy = {
	max_file_size_mb: 1024,
	pull_batch_size: 50000,
	max_pull_rows: 10000000,
	connect_timeout_seconds: 10,
	query_timeout_seconds: 300,
	scheduler_enabled: false,
	default_watermark_lag_seconds: 60,
	min_interval_minutes: 15,
	default_interval_minutes: 60,
	stale_run_timeout_minutes: 360,
};

function makeRun(overrides: Partial<IngestionRun> = {}): IngestionRun {
	return {
		run_id: 'r0000000-0000-0000-0000-000000000001',
		project_id: PROJECT_ID,
		user_id: USER_ID,
		source_type: 'sql_database',
		status: 'PENDING',
		connection_id: CONNECTION_ID,
		rows_ingested: 0,
		bytes_ingested: 0,
		result_meta: {},
		created_at: NOW,
		...overrides,
	};
}

function useProjectWorkspace() {
	server.use(
		http.get(`${API}/v1/projects`, () =>
			HttpResponse.json({ success: true, data: { items: [SAMPLE_PROJECT], nextCursor: null } })
		),
		http.get(`${API}/v1/datasets`, () =>
			HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
		)
	);
}

describe('Pluggable data source ingestion UI (ISS-070)', () => {
	afterEach(() => {
		vi.restoreAllMocks();
	});

	it('test_admin_ingestion_config_tab_manages_connections_and_policy', async () => {
		let connections: DataSourceConnection[] = [SQL_CONNECTION];
		const captured: {
			policy: Record<string, unknown> | null;
			created: Record<string, unknown> | null;
			patched: Record<string, unknown> | null;
		} = { policy: null, created: null, patched: null };

		server.use(
			http.get(`${API}/v1/users`, () => HttpResponse.json({ success: true, data: [] })),
			http.get(`${API}/v1/rbac/roles`, () => HttpResponse.json({ success: true, data: [] })),
			http.get(`${API}/v1/rbac/permissions`, () => HttpResponse.json({ success: true, data: [] })),
			http.get(`${API}/v1/system-metadata/ingestion-settings`, () =>
				HttpResponse.json({ success: true, data: POLICY })
			),
			http.patch(`${API}/v1/system-metadata/ingestion-settings`, async ({ request }) => {
				captured.policy = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({ success: true, data: { ...POLICY, ...captured.policy } });
			}),
			http.get(`${API}/v1/system-metadata/data-sources`, () =>
				HttpResponse.json({ success: true, data: connections })
			),
			http.post(`${API}/v1/system-metadata/data-sources`, async ({ request }) => {
				captured.created = (await request.json()) as Record<string, unknown>;
				const created: DataSourceConnection = {
					...SQL_CONNECTION,
					connection_id: 'c0000000-0000-0000-0000-000000000002',
					name: String(captured.created.name),
					has_secret: Boolean(captured.created.secret),
				};
				connections = [...connections, created];
				return HttpResponse.json({ success: true, data: created }, { status: 201 });
			}),
			http.patch(`${API}/v1/system-metadata/data-sources/:id`, async ({ request }) => {
				captured.patched = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({ success: true, data: SQL_CONNECTION });
			}),
			http.post(`${API}/v1/system-metadata/data-sources/:id/test`, () =>
				HttpResponse.json({ success: true, data: { ok: true, message: 'OK', latency_ms: 12 } })
			)
		);

		renderWithProviders(<AdminUsersPage />);
		fireEvent.click(await screen.findByRole('button', { name: /Nguồn dữ liệu & Nạp tự động/i }));

		// Connection list: secret is only reported as a flag, never as a value.
		expect(await screen.findByText('Core Banking')).toBeInTheDocument();
		expect(screen.getByText('Đã lưu secret')).toBeInTheDocument();

		// Policy: configurable min interval is sent as a partial update.
		const minInterval = await screen.findByLabelText('Chu kỳ nạp tối thiểu (phút)');
		fireEvent.change(minInterval, { target: { value: '5' } });
		fireEvent.click(screen.getByRole('button', { name: /Lưu chính sách/i }));
		await waitFor(() => expect(captured.policy).not.toBeNull());
		expect(captured.policy).toMatchObject({ min_interval_minutes: 5, default_interval_minutes: 60, scheduler_enabled: false });

		// Test connection
		fireEvent.click(screen.getByRole('button', { name: /Kiểm tra kết nối/i }));
		expect(await screen.findByText(/Kết nối thành công \(12 ms\)/)).toBeInTheDocument();

		// Edit without typing a secret: the PATCH must not carry `secret` (backend keeps the stored one).
		fireEvent.click(screen.getByRole('button', { name: 'Sửa kết nối Core Banking' }));
		expect(screen.getByLabelText(/Mật khẩu/)).toHaveValue('');
		fireEvent.click(screen.getByRole('button', { name: /Lưu thay đổi/i }));
		await waitFor(() => expect(captured.patched).not.toBeNull());
		expect(captured.patched).not.toHaveProperty('secret');
		expect(captured.patched).toMatchObject({ name: 'Core Banking', non_secret_config: { host: 'bank-db.internal', allowed_tables: ['transactions'] } });

		// Create with a typed password: sent exactly once in the POST body, then cleared from the UI.
		fireEvent.click(await screen.findByRole('button', { name: /Thêm kết nối/i }));
		fireEvent.change(screen.getByLabelText('Tên kết nối'), { target: { value: 'Replica' } });
		fireEvent.change(screen.getByLabelText('Host'), { target: { value: 'replica.internal' } });
		fireEvent.change(screen.getByLabelText('Database'), { target: { value: 'corebank' } });
		fireEvent.change(screen.getByLabelText(/Bảng được phép kéo/), { target: { value: 'transactions, accounts' } });
		fireEvent.change(screen.getByLabelText(/Mật khẩu/), { target: { value: 'pw-12345' } });
		fireEvent.click(screen.getByRole('button', { name: /Tạo kết nối/i }));

		await waitFor(() => expect(captured.created).not.toBeNull());
		expect(captured.created).toMatchObject({
			name: 'Replica',
			connector_type: 'sql_database',
			secret: { password: 'pw-12345' },
			non_secret_config: { host: 'replica.internal', allowed_tables: ['transactions', 'accounts'] },
		});
		expect(await screen.findByText('Replica')).toBeInTheDocument();
		expect(document.body.textContent).not.toContain('pw-12345');
	});

	it('test_import_modal_sql_tab_previews_pulls_and_run_appears', async () => {
		useProjectWorkspace();
		let pullBody: Record<string, unknown> | null = null;
		let previewBody: Record<string, unknown> | null = null;
		let runs: IngestionRun[] = [];

		server.use(
			http.get(`${API}/v1/datasets/sources`, () =>
				HttpResponse.json({ success: true, data: [SQL_CONNECTION] })
			),
			http.get(`${API}/v1/datasets/sources/${CONNECTION_ID}/resources`, () =>
				HttpResponse.json({ success: true, data: [{ name: 'transactions', kind: 'table', detail: {} }] })
			),
			http.post(`${API}/v1/datasets/sources/${CONNECTION_ID}/preview`, async ({ request }) => {
				previewBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					success: true,
					data: { columns: ['trans_id', 'amount'], rows: [{ trans_id: 'T-1001', amount: 250.5 }], truncated: false },
				});
			}),
			http.post(`${API}/v1/datasets/ingest/pull`, async ({ request }) => {
				pullBody = (await request.json()) as Record<string, unknown>;
				const run = makeRun();
				runs = [run];
				return HttpResponse.json({ success: true, data: run }, { status: 202 });
			}),
			http.get(`${API}/v1/datasets/ingestion-runs`, () => HttpResponse.json({ success: true, data: runs }))
		);

		renderWithProviders(<DatasetHubView />);
		fireEvent.click(await screen.findByText('Nhập tập dữ liệu'));
		fireEvent.click(screen.getByRole('tab', { name: 'Banking SQL DB' }));

		const connectionSelect = await screen.findByLabelText('Kết nối nguồn');
		await screen.findByRole('option', { name: 'Core Banking' });
		fireEvent.change(connectionSelect, { target: { value: CONNECTION_ID } });

		await screen.findByRole('option', { name: 'transactions' });
		fireEvent.change(screen.getByLabelText('Bảng nguồn'), { target: { value: 'transactions' } });

		fireEvent.change(screen.getByLabelText('Số dòng xem trước'), { target: { value: '50' } });
		fireEvent.click(screen.getByRole('button', { name: /Xem trước/i }));
		expect(await screen.findByText('T-1001')).toBeInTheDocument();
		expect(previewBody).toEqual({ resource_spec: { table: 'transactions' }, limit: 50 });

		fireEvent.click(screen.getByRole('button', { name: /Kéo dữ liệu/i }));
		await waitFor(() => expect(pullBody).not.toBeNull());
		expect(pullBody).toMatchObject({
			project_id: PROJECT_ID,
			connection_id: CONNECTION_ID,
			resource_spec: { table: 'transactions' },
			auto_detect: false,
		});
		expect(pullBody).not.toHaveProperty('watermark_type');

		// Modal closes and the run shows up in the runs panel with a status badge.
		await waitFor(() => expect(screen.queryByRole('tab', { name: 'Banking SQL DB' })).not.toBeInTheDocument());
		const runsPanel = await screen.findByRole('region', { name: 'Lịch sử nạp dữ liệu' });
		expect(await within(runsPanel).findByText('Đang chờ')).toBeInTheDocument();
	});

	it('test_schedules_create_with_interval_and_run_now', async () => {
		useProjectWorkspace();
		let createBody: Record<string, unknown> | null = null;
		let triggered = false;
		let schedules: IngestionSchedule[] = [];

		server.use(
			http.get(`${API}/v1/system-metadata/ingestion-settings`, () =>
				HttpResponse.json({ success: true, data: POLICY })
			),
			http.get(`${API}/v1/datasets/ingestion-runs`, () => HttpResponse.json({ success: true, data: [] })),
			http.get(`${API}/v1/datasets/sources`, () =>
				HttpResponse.json({ success: true, data: [SQL_CONNECTION] })
			),
			http.get(`${API}/v1/datasets/sources/${CONNECTION_ID}/resources`, () =>
				HttpResponse.json({ success: true, data: [{ name: 'transactions', kind: 'table', detail: {} }] })
			),
			http.get(`${API}/v1/datasets/ingestion-schedules`, () =>
				HttpResponse.json({ success: true, data: schedules })
			),
			http.post(`${API}/v1/datasets/ingestion-schedules`, async ({ request }) => {
				createBody = (await request.json()) as Record<string, unknown>;
				const created: IngestionSchedule = {
					schedule_id: 's0000000-0000-0000-0000-000000000001',
					project_id: PROJECT_ID,
					connection_id: CONNECTION_ID,
					name: String(createBody.name),
					resource_spec: { table: 'transactions' },
					watermark_column: 'trans_date_time',
					watermark_type: 'TIMESTAMP',
					interval_minutes: Number(createBody.interval_minutes),
					is_enabled: true,
					next_run_at: NOW,
					options: {},
				};
				schedules = [created];
				return HttpResponse.json({ success: true, data: created }, { status: 201 });
			}),
			http.post(`${API}/v1/datasets/ingestion-schedules/:id/trigger`, () => {
				triggered = true;
				return HttpResponse.json({ success: true, data: makeRun() }, { status: 202 });
			})
		);

		renderWithProviders(<DatasetHubView />);
		fireEvent.click(await screen.findByRole('tab', { name: /Lịch tự động/ }));
		fireEvent.click(await screen.findByRole('button', { name: /Tạo lịch tự động/ }));

		// Interval prefilled from the policy default and bounded by the policy minimum.
		const interval = await screen.findByLabelText(/Chu kỳ \(phút, tối thiểu 15\)/);
		expect(interval).toHaveValue(60);
		fireEvent.change(interval, { target: { value: '30' } });
		fireEvent.change(screen.getByLabelText('Tên lịch'), { target: { value: 'Giao dịch mỗi 30 phút' } });
		await screen.findByRole('option', { name: 'Core Banking' });
		fireEvent.change(screen.getByLabelText('Kết nối nguồn'), { target: { value: CONNECTION_ID } });
		await screen.findByRole('option', { name: 'transactions' });
		fireEvent.change(screen.getByLabelText('Bảng nguồn'), { target: { value: 'transactions' } });
		fireEvent.change(screen.getByLabelText('Cột watermark'), { target: { value: 'trans_date_time' } });
		fireEvent.click(screen.getByRole('button', { name: 'Lưu lịch' }));

		await waitFor(() => expect(createBody).not.toBeNull());
		expect(createBody).toMatchObject({
			project_id: PROJECT_ID,
			connection_id: CONNECTION_ID,
			resource_spec: { table: 'transactions' },
			watermark_type: 'TIMESTAMP',
			watermark_column: 'trans_date_time',
			interval_minutes: 30,
		});

		expect(await screen.findByText('30 phút')).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: /Chạy ngay/ }));
		await waitFor(() => expect(triggered).toBe(true));
	});

	it('test_push_api_key_plaintext_is_shown_only_once', async () => {
		useProjectWorkspace();
		const writeText = vi.fn().mockResolvedValue(undefined);
		Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
		const PLAINTEXT = 'usfds_ing_PLAINTEXT_SECRET_VALUE_123';
		let keys: IngestionApiKey[] = [];

		server.use(
			http.get(`${API}/v1/datasets/ingestion-runs`, () => HttpResponse.json({ success: true, data: [] })),
			http.get(`${API}/v1/datasets/ingestion-api-keys`, () => HttpResponse.json({ success: true, data: keys })),
			http.post(`${API}/v1/datasets/ingestion-api-keys`, async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				const created: IngestionApiKey = {
					key_id: 'k0000000-0000-0000-0000-000000000001',
					project_id: PROJECT_ID,
					user_id: USER_ID,
					name: String(body.name),
					key_prefix: PLAINTEXT.slice(0, 12),
					scopes: body.scopes as string[],
					is_active: true,
					created_at: NOW,
				};
				keys = [created];
				return HttpResponse.json({ success: true, data: { ...created, api_key: PLAINTEXT } }, { status: 201 });
			}),
			http.delete(`${API}/v1/datasets/ingestion-api-keys/:id`, () => {
				keys = keys.map((k) => ({ ...k, is_active: false }));
				return HttpResponse.json({ success: true, data: keys[0] });
			})
		);

		renderWithProviders(<DatasetHubView />);
		fireEvent.click(await screen.findByRole('tab', { name: /Push API Keys/ }));
		fireEvent.change(await screen.findByLabelText('Tên khóa'), { target: { value: 'Core Banking batch' } });
		fireEvent.click(screen.getByRole('button', { name: /Tạo khóa/ }));

		const dialog = await screen.findByRole('dialog');
		expect(within(dialog).getByTestId('created-api-key')).toHaveTextContent(PLAINTEXT);
		expect(within(dialog).getByText(/chỉ hiển thị một lần duy nhất/i)).toBeInTheDocument();
		expect(within(dialog).getByText(/curl -X POST/)).toBeInTheDocument();

		fireEvent.click(within(dialog).getByRole('button', { name: /Sao chép/ }));
		await waitFor(() => expect(writeText).toHaveBeenCalledWith(PLAINTEXT));

		fireEvent.click(within(dialog).getByRole('button', { name: /Tôi đã lưu khóa/ }));
		await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

		// The list only exposes the prefix; the plaintext key is gone from the DOM.
		expect(await screen.findByText(`${PLAINTEXT.slice(0, 12)}...`)).toBeInTheDocument();
		expect(document.body.textContent).not.toContain(PLAINTEXT);

		fireEvent.click(screen.getByRole('button', { name: /Thu hồi khóa Core Banking batch/ }));
		expect(await screen.findByText('Đã thu hồi')).toBeInTheDocument();
	});
});
