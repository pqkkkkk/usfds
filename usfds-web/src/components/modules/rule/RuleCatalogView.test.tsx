import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { RuleCatalogView } from './RuleCatalogView';

// Covers ISS-005 (R2) & ISS-002 (Rule Archive UI).
describe('RuleCatalogView', () => {
	it('test_rule_catalog_headings_are_vietnamese', async () => {
		server.use(http.get(`${API}/v1/rules`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })));

		renderWithProviders(<RuleCatalogView />);

		expect((await screen.findAllByText('Quản lý luật')).length).toBeGreaterThan(0);
	});

	it('test_rule_catalog_archive_flow_and_archived_filter', async () => {
		let archivedId: string | null = null;
		let unarchivedId: string | null = null;
		const seenIncludeArchived: Array<string | null> = [];
		const seenStatuses: Array<string | null> = [];

		const activeRule = {
			rule_id: 'rule-1',
			project_id: 'proj-1',
			rule_code: 'R-001',
			name: 'Quy tắc đang hoạt động',
			description: 'Active rule',
			status: 'ACTIVE',
			created_at: '2026-11-28T00:00:00Z',
			updated_at: '2026-11-28T00:00:00Z',
			current_version: { version_number: 1, action: 'REVIEW', condition: {}, change_summary: 'init' },
		};
		const inactiveRule = {
			rule_id: 'rule-2',
			project_id: 'proj-1',
			rule_code: 'R-002',
			name: 'Quy tắc tạm tắt',
			description: 'Inactive rule',
			status: 'INACTIVE',
			created_at: '2026-11-28T00:00:00Z',
			updated_at: '2026-11-28T00:00:00Z',
			current_version: { version_number: 1, action: 'REJECT', condition: {}, change_summary: 'init' },
		};
		const archivedRule = {
			rule_id: 'rule-3',
			project_id: 'proj-1',
			rule_code: 'R-003',
			name: 'Quy tắc đã lưu trữ',
			description: 'Archived rule',
			status: 'ARCHIVED',
			archived_from_status: 'INACTIVE',
			created_at: '2026-11-28T00:00:00Z',
			updated_at: '2026-11-28T00:00:00Z',
			current_version: { version_number: 2, action: 'REVIEW', condition: {}, change_summary: 'archived' },
		};

		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								project_id: 'proj-1',
								project_name: 'Project One',
								status: 'ACTIVE',
								is_schema_locked: true,
								raw_schema: { columns: { amount: 'float' } },
								created_at: '2026-11-28T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/rules`, ({ request }) => {
				const url = new URL(request.url);
				const status = url.searchParams.get('status');
				const inc = url.searchParams.get('include_archived');
				seenStatuses.push(status);
				seenIncludeArchived.push(inc);
				if (status === 'ARCHIVED') {
					return HttpResponse.json({ success: true, data: { items: [archivedRule], nextCursor: null } });
				}
				const base = archivedId ? [activeRule] : [activeRule, inactiveRule];
				if (inc === 'true') {
					return HttpResponse.json({
						success: true,
						data: { items: [...base, archivedRule], nextCursor: null },
					});
				}
				return HttpResponse.json({
					success: true,
					data: { items: base, nextCursor: null },
				});
			}),
			http.post(`${API}/v1/rules/:ruleId/archive`, ({ params }) => {
				archivedId = String(params.ruleId);
				return HttpResponse.json({
					success: true,
					data: { ...inactiveRule, status: 'ARCHIVED', archived_from_status: 'INACTIVE' },
				});
			}),
			http.post(`${API}/v1/rules/:ruleId/unarchive`, ({ params }) => {
				unarchivedId = String(params.ruleId);
				return HttpResponse.json({
					success: true,
					data: { ...archivedRule, status: 'INACTIVE', archived_from_status: null },
				});
			})
		);

		renderWithProviders(<RuleCatalogView />);

		expect(await screen.findByText('Lược đồ thô: 1 cột')).toBeInTheDocument();
		expect(await screen.findByText('Quy tắc tạm tắt')).toBeInTheDocument();

		// Archive button on INACTIVE rule opens confirmation modal
		const archiveButtons = screen.getAllByTitle(/Lưu trữ quy tắc/i);
		const enabledArchiveBtn = archiveButtons.find((btn) => !(btn as HTMLButtonElement).disabled);
		expect(enabledArchiveBtn).toBeDefined();
		fireEvent.click(enabledArchiveBtn!);

		expect(await screen.findByRole('dialog')).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: 'Xác nhận lưu trữ' }));

		await waitFor(() => {
			expect(archivedId).toBe('rule-2');
		});
		await waitFor(() => {
			expect(screen.queryByText('Quy tắc tạm tắt')).not.toBeInTheDocument();
		});

		// Enable "Hiển thị đã lưu trữ" toggle and verify archived rule appears + unarchive works
		fireEvent.click(screen.getByLabelText('Hiển thị đã lưu trữ'));
		expect(await screen.findByText('Quy tắc đã lưu trữ')).toBeInTheDocument();
		expect(seenIncludeArchived).toContain('true');

		fireEvent.click(screen.getByTitle('Khôi phục quy tắc'));
		await waitFor(() => {
			expect(unarchivedId).toBe('rule-3');
		});

		// Switch to ARCHIVED filter tab
		const archivedTab = screen.getByRole('button', { name: /^Đã lưu trữ/i });
		fireEvent.click(archivedTab);

		expect(await screen.findByText('Quy tắc đã lưu trữ')).toBeInTheDocument();
		expect(seenStatuses).toContain('ARCHIVED');
		// Archived rows are read-only: no Edit button rendered inside the archived view
		expect(screen.queryByTitle('Chỉnh sửa trong trình thiết kế luật')).not.toBeInTheDocument();
	});

	it('test_rule_catalog_surfaces_409_error_when_archive_blocked', async () => {
		const inactiveRule = {
			rule_id: 'rule-busy',
			project_id: 'proj-1',
			rule_code: 'R-BUSY',
			name: 'Quy tắc đang chạy job',
			description: 'In use by job',
			status: 'INACTIVE',
			created_at: '2026-11-28T00:00:00Z',
			updated_at: '2026-11-28T00:00:00Z',
			current_version: { version_number: 1, action: 'REVIEW', condition: {}, change_summary: 'init' },
		};

		server.use(
			http.get(`${API}/v1/rules`, () =>
				HttpResponse.json({ success: true, data: { items: [inactiveRule], nextCursor: null } })
			),
			http.post(`${API}/v1/rules/rule-busy/archive`, () =>
				HttpResponse.json(
					{ detail: 'Không thể lưu trữ Rule khi đang có tác vụ dò tìm RUNNING.' },
					{ status: 409 }
				)
			)
		);

		renderWithProviders(<RuleCatalogView />);

		const archiveBtn = await screen.findByTitle('Lưu trữ quy tắc');
		fireEvent.click(archiveBtn);
		expect(await screen.findByRole('dialog')).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: 'Xác nhận lưu trữ' }));

		expect(
			await screen.findByText(/Không thể lưu trữ Rule khi đang có tác vụ dò tìm RUNNING\./)
		).toBeInTheDocument();
		expect(screen.getByText('Quy tắc đang chạy job')).toBeInTheDocument();
	});
});
