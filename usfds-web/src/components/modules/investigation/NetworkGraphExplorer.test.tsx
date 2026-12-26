import { describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { apiClient } from '@/api/client';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import type { Case, Workbench } from '@/types/investigation';
import { CaseWorkbenchView } from './CaseWorkbenchView';
import { InvestigationModule } from '../InvestigationModule';
import { NetworkGraphExplorer } from './NetworkGraphExplorer';
import { Route, Routes } from 'react-router-dom';

const PROJECT_ID = 'p-1';

const HUBS_PAYLOAD = {
	available: true,
	message: null,
	days: 90,
	total_nodes: 4,
	total_edges: 3,
	hubs: [
		{
			id: 'DEVICE_ID:DEV-HUB',
			entity_type: 'DEVICE_ID',
			entity_value: 'DEV-HUB',
			label: 'DEV-HUB',
			distinct_users: 3,
			tx_count: 5,
			flagged_tx_count: 3,
			flagged_users: 2,
			max_model_score: 0.93,
			risk_status: 'WARNING',
			is_blacklisted: false,
			is_super_node: false,
			pattern_type: 'DEVICE_IP_CARD_HUB',
			merchant_category: null,
		},
	],
};

const SUBGRAPH_PAYLOAD = {
	available: true,
	message: null,
	seed_node_id: 'USER_ID:U-1',
	hops: 2,
	days: 90,
	nodes: [
		{
			id: 'USER_ID:U-1',
			entity_type: 'USER_ID',
			entity_value: 'U-1',
			label: 'U-1',
			tx_count: 2,
			flagged_tx_count: 1,
			total_amount: 500,
			max_model_score: 0.91,
			distinct_users: 0,
			merchant_category: null,
			risk_status: 'WARNING',
			is_blacklisted: false,
			open_case_count: 1,
			resolved_fraud_count: 0,
			case_ids: ['c-1'],
			is_super_node: false,
			is_seed: true,
			pattern_tags: [],
		},
		{
			id: 'DEVICE_ID:DEV-HUB',
			entity_type: 'DEVICE_ID',
			entity_value: 'DEV-HUB',
			label: 'DEV-HUB',
			tx_count: 5,
			flagged_tx_count: 3,
			total_amount: 0,
			max_model_score: 0.93,
			distinct_users: 3,
			merchant_category: null,
			risk_status: 'WARNING',
			is_blacklisted: false,
			open_case_count: 0,
			resolved_fraud_count: 0,
			case_ids: [],
			is_super_node: false,
			is_seed: false,
			pattern_tags: ['DEVICE_IP_CARD_HUB'],
		},
	],
	edges: [
		{
			id: 'USER_ID:U-1->DEVICE_ID:DEV-HUB',
			source: 'USER_ID:U-1',
			target: 'DEVICE_ID:DEV-HUB',
			rel_type: 'USED_DEVICE',
			entity_type: 'DEVICE_ID',
			entity_value: 'DEV-HUB',
			user_id: 'U-1',
			tx_count: 2,
			flagged_tx_count: 1,
			total_amount: 500,
			max_model_score: 0.91,
			first_tx_at: '2026-11-10T01:00:00Z',
			last_tx_at: '2026-11-10T02:00:00Z',
		},
	],
	patterns: [
		{
			pattern_type: 'DEVICE_IP_CARD_HUB',
			node_id: 'DEVICE_ID:DEV-HUB',
			entity_type: 'DEVICE_ID',
			entity_value: 'DEV-HUB',
			distinct_users: 3,
			flagged_users: 2,
			tx_count: 5,
			flagged_tx_count: 3,
			flagged_rate: 0.6,
			summary: 'Cụm chia sẻ DEVICE_ID: 3 tài khoản liên kết (2 tài khoản rủi ro)',
			involved_node_ids: ['DEVICE_ID:DEV-HUB', 'USER_ID:U-1'],
		},
	],
	stats: { node_count: 2, edge_count: 1, pattern_count: 1, flagged_node_count: 2 },
	truncated_neighbors: false,
	total_neighbors: 1,
	canvas_limit_reached: false,
	notice: null,
};

const CASE_SAMPLE: Case = {
	case_id: 'c-1',
	case_code: 'CASE-2026-0001',
	project_id: PROJECT_ID,
	event_id: 'EV-1',
	user_id: 'U-1',
	tx_timestamp: '2026-11-10T02:00:00Z',
	amount: 500,
	model_score: 0.91,
	final_action: 'REJECT',
	dataset_artifact_id: null,
	detection_job_id: 'j-1',
	model_version_id: null,
	triggered_rules: [],
	triggered_rule_codes: ['R1'],
	feature_contributions: [],
	attributes: {},
	status: 'OPEN',
	priority: 'HIGH',
	priority_score: 80,
	resolution_reason: null,
	resolution_summary: null,
	resolved_by: null,
	resolved_at: null,
	verified_label: null,
	version: 1,
	created_at: '2026-11-10T03:00:00Z',
	updated_at: '2026-11-10T03:00:00Z',
};

const WORKBENCH_SAMPLE: Workbench = {
	case: CASE_SAMPLE,
	subject_status: 'ACTIVE',
	related_cases: [],
	related_total: 0,
	profile: { available: true, comparison: [], timeline: [] },
	audit_logs: [],
};

const LADYBUG_ENGINE_STATUS = {
	engine_id: 'ladybug',
	display_name: 'LadybugDB (In-Memory)',
	requires_sync: false,
	available: true,
	unavailable_reason: null,
	graph_name: ':memory:',
	sync_summary: {
		total_completed_jobs: 1,
		synced_jobs: 1,
		pending_jobs: 0,
		syncing_jobs: 0,
		failed_jobs: 0,
		last_synced_at: null,
		total_nodes_synced: 0,
		total_edges_synced: 0,
	},
};

const AGE_ENGINE_STATUS = {
	engine_id: 'apache_age',
	display_name: 'PostgreSQL Apache AGE',
	requires_sync: true,
	available: true,
	unavailable_reason: null,
	graph_name: 'usfds_graph',
	sync_summary: {
		total_completed_jobs: 2,
		synced_jobs: 1,
		pending_jobs: 1,
		syncing_jobs: 0,
		failed_jobs: 0,
		last_synced_at: '2026-11-30T10:00:00+00:00',
		total_nodes_synced: 12,
		total_edges_synced: 8,
	},
};

describe('NetworkGraphExplorer & Investigation network integration (ISS-041 / SUC-19)', () => {
	it('NetworkGraphExplorer: renders subgraph, expands node, inspects edge transactions, and runs bulk actions', async () => {
		let capturedBlacklistBody: unknown = null;
		let capturedIntakeBody: unknown = null;

		server.use(
			http.get(`${API}/v1/network/engine-status`, () => HttpResponse.json({ success: true, data: LADYBUG_ENGINE_STATUS })),
			http.get(`${API}/v1/network/hubs`, () => HttpResponse.json({ success: true, data: HUBS_PAYLOAD })),
			http.get(`${API}/v1/network/subgraph`, () => HttpResponse.json({ success: true, data: SUBGRAPH_PAYLOAD })),
			http.post(`${API}/v1/network/expand`, () =>
				HttpResponse.json({
					success: true,
					data: {
						available: true,
						message: null,
						center_node_id: 'DEVICE_ID:DEV-HUB',
						added_nodes: [
							{
								id: 'USER_ID:U-2',
								entity_type: 'USER_ID',
								entity_value: 'U-2',
								label: 'U-2',
								tx_count: 3,
								flagged_tx_count: 2,
								total_amount: 900,
								max_model_score: 0.89,
								distinct_users: 0,
								merchant_category: null,
								risk_status: 'WARNING',
								is_blacklisted: false,
								open_case_count: 0,
								resolved_fraud_count: 0,
								case_ids: [],
								is_super_node: false,
								is_seed: false,
								pattern_tags: [],
							},
						],
						added_edges: [
							{
								id: 'USER_ID:U-2->DEVICE_ID:DEV-HUB',
								source: 'USER_ID:U-2',
								target: 'DEVICE_ID:DEV-HUB',
								rel_type: 'USED_DEVICE',
								entity_type: 'DEVICE_ID',
								entity_value: 'DEV-HUB',
								user_id: 'U-2',
								tx_count: 3,
								flagged_tx_count: 2,
								total_amount: 900,
								max_model_score: 0.89,
								first_tx_at: '2026-11-10T01:00:00Z',
								last_tx_at: '2026-11-10T03:00:00Z',
							},
						],
						patterns: [],
						truncated_neighbors: true,
						total_neighbors: 75,
						canvas_limit_reached: false,
						notice: 'Thực thể này có 75 liên kết. Hệ thống đang hiển thị 50 liên kết có điểm rủi ro cao nhất để đảm bảo hiệu năng trực quan.',
					},
				})
			),
			http.get(`${API}/v1/network/edge-transactions`, () =>
				HttpResponse.json({
					success: true,
					data: {
						available: true,
						message: null,
						user_id: 'U-1',
						entity_type: 'DEVICE_ID',
						entity_value: 'DEV-HUB',
						total: 1,
						transactions: [
							{
								event_id: 'EV-NEW-99',
								job_id: 'job-99',
								user_id: 'U-1',
								tx_timestamp: '2026-11-10T02:00:00Z',
								amount: 450,
								model_score: 0.91,
								final_action: 'REJECT',
								is_flagged: true,
								rule_codes: ['R_DEV'],
								case_id: null,
							},
						],
					},
				})
			),
			http.post(`${API}/v1/blacklist/bulk`, async ({ request }) => {
				capturedBlacklistBody = await request.json();
				return HttpResponse.json(
					{ success: true, data: { added: [], skipped: [], added_count: 2, skipped_count: 0 } },
					{ status: 201 }
				);
			}),
			http.post(`${API}/v1/cases/bulk-intake`, async ({ request }) => {
				capturedIntakeBody = await request.json();
				return HttpResponse.json(
					{ success: true, data: { created_case_ids: ['c-99'], accepted_count: 1, skipped_event_ids: [] } },
					{ status: 201 }
				);
			})
		);

		renderWithProviders(
			<NetworkGraphExplorer
				projectId={PROJECT_ID}
				readOnly={false}
				initialSeedType="USER_ID"
				initialSeedValue="U-1"
			/>
		);

		expect(await screen.findByText(/Cụm chia sẻ DEVICE_ID/i)).toBeInTheDocument();
		expect(screen.getAllByText('DEV-HUB').length).toBeGreaterThanOrEqual(1);

		// Expand DEV-HUB node
		fireEvent.click(screen.getByRole('button', { name: /Mở rộng DEVICE_ID:DEV-HUB/i }));
		expect(await screen.findByText(/hiển thị 50 liên kết có điểm rủi ro cao nhất/i)).toBeInTheDocument();
		expect(screen.getByText('U-2')).toBeInTheDocument();

		// Inspect edge transactions
		fireEvent.click(screen.getByRole('button', { name: /Xem cạnh U-1 -> DEV-HUB/i }));
		expect(await screen.findByText('EV-NEW-99')).toBeInTheDocument();

		// Select flagged transaction without case and run bulk-intake
		fireEvent.click(screen.getByLabelText(/Chọn giao dịch EV-NEW-99/i));
		fireEvent.click(screen.getByRole('button', { name: /Tạo hồ sơ điều tra/i }));
		await waitFor(() => {
			expect(capturedIntakeBody).toEqual({
				project_id: PROJECT_ID,
				items: [{ detection_job_id: 'job-99', event_id: 'EV-NEW-99' }],
				analyst_notes: null,
			});
		});

		// Select 2 nodes and run bulk-blacklist (requires >= 10 char reason)
		fireEvent.click(screen.getByLabelText(/Chọn nút USER_ID:U-1/i));
		fireEvent.click(screen.getByLabelText(/Chọn nút DEVICE_ID:DEV-HUB/i));
		const reasonInput = screen.getByPlaceholderText(/Lý do chặn hàng loạt/i);
		fireEvent.change(reasonInput, { target: { value: 'Too short' } });
		expect(screen.getByRole('button', { name: /Chặn hàng loạt thực thể/i })).toBeDisabled();

		fireEvent.change(reasonInput, { target: { value: 'Confirmed device sharing fraud ring from graph' } });
		fireEvent.click(screen.getByRole('button', { name: /Chặn hàng loạt thực thể/i }));
		await waitFor(() => {
			expect(capturedBlacklistBody).toEqual({
				project_id: PROJECT_ID,
				entities: [
					{ entity_type: 'USER_ID', entity_value: 'U-1' },
					{ entity_type: 'DEVICE_ID', entity_value: 'DEV-HUB' },
				],
				reason: 'Confirmed device sharing fraud ring from graph',
				source_case_id: null,
			});
		});

		// RBAC: viewer without blacklist:manage or case:create sees no bulk write buttons
		server.use(
			http.get(`${API}/v1/auth/me`, () =>
				HttpResponse.json({
					success: true,
					data: {
						user_id: 'u-viewer',
						username: 'viewer',
						is_system_admin: false,
						system_role_keys: [],
						system_permissions: {},
						projects: [{ project_id: PROJECT_ID, role_keys: ['viewer'], permissions: { 'case:read': ['PROJECT'] } }],
					},
				})
			)
		);
		const restricted = renderWithProviders(
			<NetworkGraphExplorer
				projectId={PROJECT_ID}
				readOnly={false}
				initialSeedType="USER_ID"
				initialSeedValue="U-1"
			/>
		);
		await restricted.findAllByText(/Cụm chia sẻ DEVICE_ID/i);
		expect(restricted.container.querySelector('button[data-action="bulk-blacklist"]')).toBeNull();
	});

	it('CaseWorkbenchView & InvestigationModule: integrates Network Graph tab and standalone /investigation/network route', async () => {
		server.use(
			http.get(`${API}/v1/cases/c-1/workbench`, () => HttpResponse.json({ success: true, data: WORKBENCH_SAMPLE })),
			http.get(`${API}/v1/network/engine-status`, () => HttpResponse.json({ success: true, data: LADYBUG_ENGINE_STATUS })),
			http.get(`${API}/v1/network/hubs`, () => HttpResponse.json({ success: true, data: HUBS_PAYLOAD })),
			http.get(`${API}/v1/network/subgraph`, ({ request }) => {
				const url = new URL(request.url);
				expect(url.searchParams.get('seed_value')).toBe('U-1');
				return HttpResponse.json({ success: true, data: SUBGRAPH_PAYLOAD });
			})
		);

		const wb = renderWithProviders(
			<Routes>
				<Route path="/investigation/cases/:caseId" element={<CaseWorkbenchView projectId={PROJECT_ID} readOnly={false} />} />
			</Routes>,
			{ initialEntries: ['/investigation/cases/c-1'] }
		);

		expect(await wb.findByText('CASE-2026-0001')).toBeInTheDocument();
		fireEvent.click(wb.getByRole('tab', { name: /Đồ thị mạng lưới/i }));
		expect(await wb.findByRole('link', { name: /Mở toàn màn hình/i })).toHaveAttribute(
			'href',
			'/investigation/network?seed_type=USER_ID&seed_value=U-1&case_id=c-1'
		);
		wb.unmount();

		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [{ project_id: PROJECT_ID, project_name: 'Demo', status: 'ACTIVE' }],
						nextCursor: null,
					},
				})
			)
		);
		renderWithProviders(
			<Routes>
				<Route path="/investigation/*" element={<InvestigationModule />} />
			</Routes>,
			{ initialEntries: ['/investigation/network'] }
		);

		expect(await screen.findByRole('heading', { name: /Cụm rủi ro nổi bật/i })).toBeInTheDocument();
		expect(screen.getByPlaceholderText(/Nhập mã thực thể hạt giống/i)).toBeInTheDocument();
	});

	it('NetworkGraphExplorer: shows Vietnamese error notice when subgraph request fails with HTTP 500', async () => {
		server.use(
			http.get(`${API}/v1/network/engine-status`, () => HttpResponse.json({ success: true, data: LADYBUG_ENGINE_STATUS })),
			http.get(`${API}/v1/network/hubs`, () => HttpResponse.json({ success: true, data: HUBS_PAYLOAD })),
			http.get(`${API}/v1/network/subgraph`, () =>
				HttpResponse.json({ detail: 'Graph engine temporarily unavailable' }, { status: 500 })
			)
		);

		renderWithProviders(
			<NetworkGraphExplorer
				projectId={PROJECT_ID}
				readOnly={false}
				initialSeedType="USER_ID"
				initialSeedValue="U-1"
			/>
		);

		expect(await screen.findByRole('alert')).toHaveTextContent('Graph engine temporarily unavailable');
	});

	it('test_network_graph_explorer_renders_engine_status_and_triggers_sync', async () => {
		let capturedSyncBody: unknown = null;
		let hubsFetchCount = 0;

		// 1. LadybugDB (requires_sync=false) -> shows engine badge, hides sync buttons
		server.use(
			http.get(`${API}/v1/network/engine-status`, () => HttpResponse.json({ success: true, data: LADYBUG_ENGINE_STATUS })),
			http.get(`${API}/v1/network/hubs`, () => HttpResponse.json({ success: true, data: HUBS_PAYLOAD }))
		);
		const ladybugView = renderWithProviders(
			<NetworkGraphExplorer projectId={PROJECT_ID} readOnly={false} />
		);
		expect(await ladybugView.findByText('LadybugDB (In-Memory)')).toBeInTheDocument();
		expect(ladybugView.queryByRole('button', { name: /Đồng bộ đồ thị/i })).toBeNull();
		expect(ladybugView.queryByRole('button', { name: /Tái tạo toàn bộ/i })).toBeNull();
		ladybugView.unmount();

		// 2. Apache AGE (requires_sync=true, pending_jobs=1) -> shows engine badge, sync status & triggers POST /v1/network/sync
		server.use(
			http.get(`${API}/v1/network/engine-status`, () => HttpResponse.json({ success: true, data: AGE_ENGINE_STATUS })),
			http.get(`${API}/v1/network/hubs`, () => {
				hubsFetchCount += 1;
				return HttpResponse.json({ success: true, data: HUBS_PAYLOAD });
			}),
			http.post(`${API}/v1/network/sync`, async ({ request }) => {
				capturedSyncBody = await request.json();
				return HttpResponse.json({
					success: true,
					data: {
						engine_id: 'apache_age',
						mode: 'incremental',
						queued: false,
						skipped: false,
						synced_jobs: 1,
						nodes_synced: 12,
						edges_synced: 8,
						message: 'Đã đồng bộ 1 tác vụ vào PostgreSQL Apache AGE.',
					},
				});
			})
		);

		renderWithProviders(<NetworkGraphExplorer projectId={PROJECT_ID} readOnly={false} />);
		expect(await screen.findByText('PostgreSQL Apache AGE')).toBeInTheDocument();
		expect(await screen.findByText(/Chờ đồng bộ/i)).toBeInTheDocument();
		expect(screen.getByRole('button', { name: /Tái tạo toàn bộ/i })).toBeInTheDocument();

		const beforeSyncHubsCalls = hubsFetchCount;
		fireEvent.click(screen.getByRole('button', { name: /Đồng bộ đồ thị/i }));
		await waitFor(() => {
			expect(capturedSyncBody).toEqual({
				project_id: PROJECT_ID,
				mode: 'incremental',
			});
		});
		expect(await screen.findByText(/Đã đồng bộ 1 tác vụ vào PostgreSQL Apache AGE/i)).toBeInTheDocument();
		await waitFor(() => {
			expect(hubsFetchCount).toBeGreaterThan(beforeSyncHubsCalls);
		});
	});

	it('supports layout/label controls, client-side risk filter, pattern spotlight, seed pivot, directory search, and fullscreen Escape', async () => {
		const mixedSubgraph = {
			...SUBGRAPH_PAYLOAD,
			nodes: [
				...SUBGRAPH_PAYLOAD.nodes,
				{
					id: 'USER_ID:U-NORMAL',
					entity_type: 'USER_ID',
					entity_value: 'U-NORMAL',
					label: 'U-NORMAL',
					tx_count: 1,
					flagged_tx_count: 0,
					total_amount: 45,
					max_model_score: 0.05,
					distinct_users: 0,
					merchant_category: null,
					risk_status: 'NORMAL',
					is_blacklisted: false,
					open_case_count: 0,
					resolved_fraud_count: 0,
					case_ids: [],
					is_super_node: false,
					is_seed: false,
					pattern_tags: [],
				},
			],
			edges: [
				...SUBGRAPH_PAYLOAD.edges,
				{
					id: 'USER_ID:U-NORMAL->DEVICE_ID:DEV-HUB',
					source: 'USER_ID:U-NORMAL',
					target: 'DEVICE_ID:DEV-HUB',
					rel_type: 'USED_DEVICE',
					entity_type: 'DEVICE_ID',
					entity_value: 'DEV-HUB',
					user_id: 'U-NORMAL',
					tx_count: 1,
					flagged_tx_count: 0,
					total_amount: 45,
					max_model_score: 0.05,
					first_tx_at: '2026-11-10T01:00:00Z',
					last_tx_at: '2026-11-10T01:00:00Z',
				},
			],
		};

		const requestedSeeds: { type: string | null; value: string | null }[] = [];

		server.use(
			http.get(`${API}/v1/network/engine-status`, () => HttpResponse.json({ success: true, data: LADYBUG_ENGINE_STATUS })),
			http.get(`${API}/v1/network/hubs`, () => HttpResponse.json({ success: true, data: HUBS_PAYLOAD })),
			http.get(`${API}/v1/network/subgraph`, ({ request }) => {
				const url = new URL(request.url);
				requestedSeeds.push({
					type: url.searchParams.get('seed_type'),
					value: url.searchParams.get('seed_value'),
				});
				return HttpResponse.json({ success: true, data: mixedSubgraph });
			})
		);

		renderWithProviders(
			<NetworkGraphExplorer
				projectId={PROJECT_ID}
				readOnly={false}
				initialSeedType="USER_ID"
				initialSeedValue="U-1"
			/>
		);

		// Wait for subgraph load
		expect(await screen.findByText('U-NORMAL')).toBeInTheDocument();

		// 1. Layout & label mode controls
		const concentricBtn = screen.getByRole('button', { name: 'Đồng tâm' });
		const coseBtn = screen.getByRole('button', { name: 'Lực đẩy' });
		const breadthBtn = screen.getByRole('button', { name: 'Phân cấp' });
		expect(concentricBtn).toHaveAttribute('aria-pressed', 'true');
		fireEvent.click(coseBtn);
		expect(coseBtn).toHaveAttribute('aria-pressed', 'true');
		fireEvent.click(breadthBtn);
		expect(breadthBtn).toHaveAttribute('aria-pressed', 'true');

		const labelBtn = screen.getByRole('button', { name: /Nhãn: Thông minh/i });
		fireEvent.click(labelBtn);
		expect(screen.getByRole('button', { name: /Nhãn: Tất cả/i })).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: /Nhãn: Tất cả/i }));
		expect(screen.getByRole('button', { name: /Ẩn nhãn/i })).toBeInTheDocument();

		// 2. Client-side risk filter hides NORMAL nodes while keeping seed/risky nodes
		const riskyFilterBtn = screen.getByRole('button', { name: /Chỉ hiện rủi ro/i });
		fireEvent.click(riskyFilterBtn);
		expect(riskyFilterBtn).toHaveAttribute('aria-pressed', 'true');
		expect(screen.queryByText('U-NORMAL')).toBeNull();
		expect(screen.getByText('U-1')).toBeInTheDocument();
		fireEvent.click(riskyFilterBtn);
		expect(screen.getByText('U-NORMAL')).toBeInTheDocument();

		// 3. Interactive pattern spotlight + 1-click Chọn cụm
		const patternBtn = screen.getByRole('button', { name: /Cụm chia sẻ DEVICE_ID/i });
		expect(patternBtn).toHaveAttribute('aria-pressed', 'false');
		fireEvent.click(patternBtn);
		expect(patternBtn).toHaveAttribute('aria-pressed', 'true');

		fireEvent.click(screen.getByRole('button', { name: /Chọn cụm \(2\)/i }));
		expect(screen.getByText(/Bỏ chọn \(2\)/i)).toBeInTheDocument();

		// 4. Directory quick-search filters nodes & edges
		const searchInput = screen.getByLabelText(/Lọc nhanh nút hoặc cạnh trong đồ thị/i);
		fireEvent.change(searchInput, { target: { value: 'U-NORMAL' } });
		expect(screen.getByText(/Nút trên đồ thị \(1\)/i)).toBeInTheDocument();
		expect(screen.getByText(/Cạnh liên kết \(1\)/i)).toBeInTheDocument();
		fireEvent.change(searchInput, { target: { value: '' } });

		// 5. Fullscreen toggle & Escape closes fullscreen
		const fsBtn = screen.getByRole('button', { name: /Xem đồ thị toàn màn hình/i });
		fireEvent.click(fsBtn);
		expect(screen.getByRole('button', { name: /Thu nhỏ khung đồ thị/i })).toBeInTheDocument();
		fireEvent.keyDown(window, { key: 'Escape' });
		expect(screen.getByRole('button', { name: /Xem đồ thị toàn màn hình/i })).toBeInTheDocument();

		// 6. Focusing a non-seed node and clicking "Đặt làm hạt giống" triggers a new subgraph fetch
		fireEvent.click(screen.getByRole('button', { name: /Thiết bị\s*DEV-HUB/i }));
		fireEvent.click(await screen.findByRole('button', { name: /Đặt làm hạt giống/i }));
		await waitFor(() => {
			expect(requestedSeeds).toContainEqual({ type: 'DEVICE_ID', value: 'DEV-HUB' });
		});
	});

	it('respects ?days=3650 URL param without duplicate days=90 fetch and passes AbortSignal', async () => {
		const requestedDays: string[] = [];
		const getSpy = vi.spyOn(apiClient, 'get');

		server.use(
			http.get(`${API}/v1/network/engine-status`, () => HttpResponse.json({ success: true, data: LADYBUG_ENGINE_STATUS })),
			http.get(`${API}/v1/network/hubs`, ({ request }) => {
				const url = new URL(request.url);
				requestedDays.push(`hubs:${url.searchParams.get('days')}`);
				return HttpResponse.json({ success: true, data: { ...HUBS_PAYLOAD, days: Number(url.searchParams.get('days')) } });
			}),
			http.get(`${API}/v1/network/subgraph`, ({ request }) => {
				const url = new URL(request.url);
				requestedDays.push(`subgraph:${url.searchParams.get('days')}`);
				return HttpResponse.json({ success: true, data: { ...SUBGRAPH_PAYLOAD, days: Number(url.searchParams.get('days')) } });
			}),
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [{ project_id: PROJECT_ID, project_name: 'Net Test', status: 'ACTIVE', created_at: '2026-11-01T00:00:00Z' }],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/projects/${PROJECT_ID}`, () =>
				HttpResponse.json({
					success: true,
					data: { project_id: PROJECT_ID, project_name: 'Net Test', status: 'ACTIVE', created_at: '2026-11-01T00:00:00Z' },
				})
			)
		);

		try {
			renderWithProviders(
				<Routes>
					<Route path="/investigation/*" element={<InvestigationModule />} />
				</Routes>,
				{
					initialEntries: [`/investigation/network?seed_type=USER_ID&seed_value=U-1&days=3650`],
				}
			);

			await waitFor(() => {
				expect(requestedDays).toContain('hubs:3650');
				expect(requestedDays).toContain('subgraph:3650');
			});
			expect(requestedDays).not.toContain('hubs:90');
			expect(requestedDays).not.toContain('subgraph:90');
			const hubsCall = getSpy.mock.calls.find(([url]) => url === '/v1/network/hubs');
			const subgraphCall = getSpy.mock.calls.find(([url]) => url === '/v1/network/subgraph');
			expect(hubsCall?.[2]).toEqual(expect.objectContaining({ timeout: 60000, signal: expect.any(AbortSignal) }));
			expect(subgraphCall?.[2]).toEqual(expect.objectContaining({ timeout: 60000, signal: expect.any(AbortSignal) }));
		} finally {
			getSpy.mockRestore();
		}
	});
});
