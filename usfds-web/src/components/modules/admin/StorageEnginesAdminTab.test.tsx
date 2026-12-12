import { describe, expect, it, beforeEach } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { StorageEnginesAdminTab } from './StorageEnginesAdminTab';
import { MaintenanceBanner } from '@/components/layout/MaintenanceBanner';
import { InsightReportModule } from '@/components/modules/InsightReportModule';
import { NetworkGraphExplorer } from '@/components/modules/investigation/NetworkGraphExplorer';
import type { MaintenanceStatusData, StorageEnginesConfigData } from '@/types/storageEngines';

const PROJECT_ID = 'p-mig-1';

const READONLY_USER = {
	user_id: '00000000-0000-0000-0000-000000000099',
	username: 'viewer_ro',
	email: 'viewer@usfds.local',
	full_name: 'Viewer ReadOnly',
	status: 'ACTIVE',
	last_login_at: null,
	is_system_admin: false,
	system_role_keys: [],
	system_permissions: {},
	projects: [
		{
			project_id: PROJECT_ID,
			role_keys: ['viewer'],
			permissions: {
				project: ['read'],
				report: ['read'],
				case: ['read'],
			},
		},
	],
};

function makeMaintenance(overrides: Partial<MaintenanceStatusData> = {}): MaintenanceStatusData {
	return {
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
		...overrides,
	};
}

function makeConfigData(maintenance: MaintenanceStatusData): StorageEnginesConfigData {
	return {
		olap: {
			active_engine_id: maintenance.active_olap_engine_id,
			sync_auto: true,
			sync_batch_size: 20000,
			stale_sync_timeout_minutes: 30,
			clickhouse: {
				host: 'ch.internal',
				port: 8123,
				username: 'ch_admin',
				database: 'usfds',
				secure: false,
				has_secret: true,
			},
			engines: [
				{ engine_id: 'duckdb', display_name: 'DuckDB', requires_sync: false, available: true, unavailable_reason: null },
				{ engine_id: 'clickhouse', display_name: 'ClickHouse', requires_sync: true, available: true, unavailable_reason: null },
			],
			sync_overview: {
				total_projects: 1,
				total_completed_jobs: 4,
				by_engine: {
					duckdb: { synced: 4, pending: 0, syncing: 0, failed: 0 },
					clickhouse: { synced: 2, pending: 1, syncing: 0, failed: 1 },
				},
				projects: [
					{
						project_id: PROJECT_ID,
						project_name: 'Core Fraud Watch',
						status: 'ACTIVE',
						total_completed_jobs: 4,
						by_engine: {
							duckdb: { synced: 4, pending: 0, syncing: 0, failed: 0 },
							clickhouse: { synced: 2, pending: 1, syncing: 0, failed: 1 },
						},
					},
				],
			},
		},
		graph: {
			active_engine_id: maintenance.active_graph_engine_id,
			sync_auto: true,
			sync_batch_size: 500,
			stale_sync_timeout_minutes: 30,
			cache_max_entries: 4,
			cache_ttl_seconds: 600,
			buffer_pool_mb: 256,
			super_node_degree: 50,
			apache_age: {
				graph_name: 'usfds_graph',
				use_primary_db: false,
				masked_db_url: 'postgresql+psycopg://age:***@pg.internal:5432/graphdb',
				has_secret: true,
			},
			engines: [
				{ engine_id: 'ladybug', display_name: 'LadybugDB', requires_sync: false, available: true, unavailable_reason: null },
				{ engine_id: 'apache_age', display_name: 'PostgreSQL Apache AGE', requires_sync: true, available: true, unavailable_reason: null },
			],
			sync_overview: {
				total_projects: 1,
				total_completed_jobs: 4,
				by_engine: {
					ladybug: { synced: 4, pending: 0, syncing: 0, failed: 0 },
					apache_age: { synced: 4, pending: 0, syncing: 0, failed: 0 },
				},
				projects: [],
			},
		},
		maintenance,
		deployment: {
			dispatch_backend: 'queue',
			auth_mode: 'required',
			has_encryption_key: true,
			client_server_recommended: true,
		},
	};
}

describe('ISS-074 Storage Engines Admin UI, Maintenance Banner & Sync-Gap Warnings', () => {
	beforeEach(() => {
		localStorage.clear();
	});

	it('test_storage_engines_admin_tab_renders_config_tests_connection_and_runs_migration', async () => {
		let maintenance = makeMaintenance();
		let lastTestBody: Record<string, unknown> | null = null;
		let lastMigrateBody: Record<string, unknown> | null = null;
		let retryCalls = 0;
		let cancelCalls = 0;
		let failNextPatch = false;

		server.use(
			http.get(`${API}/v1/system-metadata/storage-engines/config`, () =>
				HttpResponse.json({ success: true, data: makeConfigData(maintenance) })
			),
			http.get(`${API}/v1/system-metadata/maintenance-status`, () =>
				HttpResponse.json({ success: true, data: maintenance })
			),
			http.patch(`${API}/v1/system-metadata/storage-engines/config`, async ({ request }) => {
				if (failNextPatch) {
					return HttpResponse.json(
						{ success: false, statusCode: 500, error: 'Database unavailable' },
						{ status: 500 }
					);
				}
				await request.json();
				return HttpResponse.json({ success: true, data: makeConfigData(maintenance) });
			}),
			http.post(`${API}/v1/system-metadata/storage-engines/test-connection`, async ({ request }) => {
				lastTestBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					success: true,
					data: {
						ok: true,
						engine_id: 'clickhouse',
						domain: 'olap',
						message: 'Kết nối thành công.',
						latency_ms: 14,
					},
				});
			}),
			http.post(`${API}/v1/system-metadata/storage-engines/migrate`, async ({ request }) => {
				lastMigrateBody = (await request.json()) as Record<string, unknown>;
				maintenance = makeMaintenance({
					status: 'FAILED',
					is_maintenance_active: true,
					migration_id: 'mig-ui-1',
					domain: 'olap',
					source_engine_id: 'duckdb',
					target_engine_id: 'clickhouse',
					sync_mode: 'full_rebuild',
					include_archived: true,
					error_message: 'ClickHouse insert timeout',
					active_workloads: { training_runs: 1, detection_jobs: 0, ingestion_runs: 0, label_feedback_jobs: 0, total: 1 },
					progress: { total_projects: 1, total_jobs: 2, synced_jobs: 1, pending_jobs: 0, syncing_jobs: 0, failed_jobs: 1 },
				});
				return HttpResponse.json({ success: true, data: maintenance });
			}),
			http.post(`${API}/v1/system-metadata/storage-engines/maintenance/retry`, () => {
				retryCalls += 1;
				maintenance = makeMaintenance({
					status: 'MIGRATING',
					is_maintenance_active: true,
					migration_id: 'mig-ui-1',
					domain: 'olap',
					source_engine_id: 'duckdb',
					target_engine_id: 'clickhouse',
					sync_mode: 'full_rebuild',
					include_archived: true,
					progress: { total_projects: 1, total_jobs: 2, synced_jobs: 1, pending_jobs: 1, syncing_jobs: 0, failed_jobs: 0 },
				});
				return HttpResponse.json({ success: true, data: maintenance });
			}),
			http.post(`${API}/v1/system-metadata/storage-engines/maintenance/cancel`, () => {
				cancelCalls += 1;
				maintenance = makeMaintenance();
				return HttpResponse.json({ success: true, data: maintenance });
			})
		);

		renderWithProviders(<StorageEnginesAdminTab />);

		// Renders loaded OLAP & Graph panels with masked secrets
		await waitFor(() => expect(screen.getByDisplayValue('ch.internal')).toBeInTheDocument());
		expect(screen.getByText(/Đã lưu mật khẩu/i)).toBeInTheDocument();
		expect(screen.getByText(/postgresql\+psycopg:\/\/age:\*\*\*@pg\.internal:5432\/graphdb/i)).toBeInTheDocument();
		expect(screen.getByText('Core Fraud Watch')).toBeInTheDocument();

		// 1. Test ClickHouse connection
		const olapSection = screen.getByRole('region', { name: /Động cơ OLAP/i });
		const testBtn = within(olapSection).getByRole('button', { name: /Kiểm tra kết nối/i });
		fireEvent.click(testBtn);
		await waitFor(() => expect(lastTestBody).not.toBeNull());
		expect(lastTestBody).toMatchObject({ domain: 'olap', engine_id: 'clickhouse' });
		expect(await within(olapSection).findByText(/Kết nối thành công/i)).toBeInTheDocument();

		// 2. HTTP 500 error surface on config save
		failNextPatch = true;
		const saveOlapBtn = within(olapSection).getByRole('button', { name: /Lưu cấu hình OLAP/i });
		fireEvent.click(saveOlapBtn);
		await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/Database unavailable/i));

		// 3. Open migration panel, select full_rebuild + clickhouse, submit -> shows FAILED state with error + retry/cancel
		const openMigrateBtn = within(olapSection).getByRole('button', { name: /Chuyển đổi động cơ/i });
		fireEvent.click(openMigrateBtn);
		const syncModeSelect = screen.getByLabelText(/Chế độ đồng bộ dữ liệu lịch sử/i);
		fireEvent.change(syncModeSelect, { target: { value: 'full_rebuild' } });
		const startMigrateBtn = screen.getByRole('button', { name: /Bắt đầu chuyển đổi/i });
		fireEvent.click(startMigrateBtn);

		await waitFor(() => expect(lastMigrateBody).not.toBeNull());
		expect(lastMigrateBody).toMatchObject({
			domain: 'olap',
			target_engine_id: 'clickhouse',
			sync_mode: 'full_rebuild',
			include_archived: true,
		});
		expect(await screen.findByText(/ClickHouse insert timeout/i)).toBeInTheDocument();

		// 4. Retry button triggers /maintenance/retry and shows MIGRATING progress
		const retryBtn = screen.getByRole('button', { name: /Thử lại các phiên lỗi/i });
		fireEvent.click(retryBtn);
		await waitFor(() => expect(retryCalls).toBe(1));
		expect(await screen.findByRole('progressbar')).toHaveAttribute('aria-valuenow', '1');

		// 5. Simulate transition back to FAILED so cancel button is tested
		maintenance = makeMaintenance({
			status: 'FAILED',
			is_maintenance_active: true,
			domain: 'olap',
			target_engine_id: 'clickhouse',
			error_message: 'Outage',
		});
		fireEvent.click(screen.getByRole('button', { name: /Làm mới trạng thái/i }));
		const cancelBtn = await screen.findByRole('button', { name: /Hủy & Khôi phục/i });
		fireEvent.click(cancelBtn);
		await waitFor(() => expect(cancelCalls).toBe(1));
		await waitFor(() => expect(screen.queryByRole('button', { name: /Hủy & Khôi phục/i })).not.toBeInTheDocument());
	});

	it('test_global_maintenance_banner_and_readonly_sync_warning_visible', async () => {
		localStorage.setItem('usfds_current_project_id', PROJECT_ID);

		const projectPayload = {
			project_id: PROJECT_ID,
			project_name: 'Read-Only Project',
			description: null,
			status: 'ACTIVE',
			created_at: '2026-12-01T00:00:00Z',
			updated_at: '2026-12-01T00:00:00Z',
		};

		let activeMaintenance = makeMaintenance({
			status: 'DRAINING',
			is_maintenance_active: true,
			domain: 'olap',
			source_engine_id: 'duckdb',
			target_engine_id: 'clickhouse',
			active_workloads: { training_runs: 2, detection_jobs: 1, ingestion_runs: 0, label_feedback_jobs: 0, total: 3 },
		});

		server.use(
			http.get(`${API}/v1/auth/me`, () => HttpResponse.json({ success: true, data: READONLY_USER })),
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({ success: true, data: { items: [projectPayload], nextCursor: null } })
			),
			http.get(`${API}/v1/system-metadata/maintenance-status`, () =>
				HttpResponse.json({ success: true, data: activeMaintenance })
			),
			http.get(`${API}/v1/reports/engine-status`, () =>
				HttpResponse.json({
					success: true,
					data: {
						engine_id: 'clickhouse',
						display_name: 'ClickHouse',
						available: true,
						unavailable_reason: null,
						requires_sync: true,
						sync_summary: {
							total_completed_jobs: 3,
							synced_jobs: 1,
							pending_jobs: 2,
							syncing_jobs: 0,
							failed_jobs: 0,
							total_records_synced: 100,
							last_synced_at: '2026-12-12T00:00:00Z',
						},
					},
				})
			),
			http.get(`${API}/v1/reports/overview`, () =>
				HttpResponse.json({
					success: true,
					data: {
						available_jobs: [],
						kpis: {
							gross_volume: 0,
							gross_count: 0,
							flagged_volume: 0,
							flagged_count: 0,
							caught_fraud_volume: 0,
							caught_fraud_count: 0,
							false_positive_volume: 0,
							false_positive_count: 0,
							pending_review_volume: 0,
							pending_review_count: 0,
							unflagged_missed_volume: 0,
							unflagged_missed_count: 0,
							net_savings: 0,
							loss_rate: 0,
							detection_recall: 0,
							precision: 0,
						},
						timeseries: [],
						top_fraud_days: [],
					},
				})
			),
			http.get(`${API}/v1/network/engine-status`, () =>
				HttpResponse.json({
					success: true,
					data: {
						engine_id: 'apache_age',
						display_name: 'PostgreSQL Apache AGE',
						requires_sync: true,
						available: true,
						unavailable_reason: null,
						graph_name: 'usfds_graph',
						sync_summary: {
							total_completed_jobs: 3,
							synced_jobs: 1,
							pending_jobs: 2,
							syncing_jobs: 0,
							failed_jobs: 0,
							last_synced_at: '2026-12-12T00:00:00Z',
							total_nodes_synced: 10,
							total_edges_synced: 12,
						},
					},
				})
			),
			http.get(`${API}/v1/network/hubs`, () =>
				HttpResponse.json({
					success: true,
					data: { available: true, message: null, days: 90, total_nodes: 0, total_edges: 0, hubs: [] },
				})
			)
		);

		// 1. Global MaintenanceBanner visible to non-admin user while active, hidden when IDLE
		const bannerRender = renderWithProviders(<MaintenanceBanner />);
		expect(await screen.findByText(/Hệ thống đang tạm dừng để bảo trì/i)).toBeInTheDocument();
		expect(screen.getByText(/clickhouse/i)).toBeInTheDocument();
		bannerRender.unmount();

		activeMaintenance = makeMaintenance({ status: 'IDLE', is_maintenance_active: false });
		const idleBanner = renderWithProviders(<MaintenanceBanner />);
		await waitFor(() => expect(screen.queryByText(/Hệ thống đang tạm dừng để bảo trì/i)).not.toBeInTheDocument());
		idleBanner.unmount();

		// 2. Read-only user sees sync-gap warning banner in InsightReportModule WITHOUT seeing sync buttons
		const reportRender = renderWithProviders(<InsightReportModule />);
		expect(await screen.findByText(/Dữ liệu báo cáo chưa đồng bộ đầy đủ \(1\/3 phiên\)/i)).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: /Đồng bộ OLAP/i })).not.toBeInTheDocument();
		reportRender.unmount();

		// 3. Read-only user sees sync-gap warning banner in NetworkGraphExplorer WITHOUT seeing sync buttons
		renderWithProviders(<NetworkGraphExplorer projectId={PROJECT_ID} readOnly={true} />);
		expect(await screen.findByText(/Dữ liệu đồ thị chưa đồng bộ đầy đủ \(1\/3 phiên\)/i)).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: /Đồng bộ đồ thị/i })).not.toBeInTheDocument();
	});
});
