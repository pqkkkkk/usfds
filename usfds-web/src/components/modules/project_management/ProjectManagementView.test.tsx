import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { ProjectManagementView } from './ProjectManagementView';

// Covers ISS-005 (R1): primary action is Vietnamese only, and ISS-065 archive/unarchive lifecycle.
describe('ProjectManagementView', () => {
	it('test_project_management_actions_are_vietnamese', async () => {
		renderWithProviders(<ProjectManagementView />);

		expect(await screen.findByText('Dự án mới')).toBeInTheDocument();
	});

	it('test_project_archive_unarchive_and_filter_toggle', async () => {
		const archivedCalls: string[] = [];
		const unarchivedCalls: string[] = [];
		const includeArchivedQueries: Array<string | null> = [];

		let proj1Status: 'ACTIVE' | 'ARCHIVED' = 'ACTIVE';
		let proj2Status: 'ACTIVE' | 'ARCHIVED' = 'ARCHIVED';

		const buildProjects = (includeArchived: boolean) => {
			const all = [
				{
					project_id: 'proj-1',
					project_name: 'Dự án Hoạt động',
					description: 'Active',
					user_id: '00000000-0000-0000-0000-000000000001',
					status: proj1Status,
					archived_at: proj1Status === 'ARCHIVED' ? '2026-11-29T00:00:00Z' : null,
					is_schema_locked: false,
					datasets_count: 0,
					rules_count: 0,
					detection_jobs_count: 0,
					created_at: '2026-11-29T00:00:00Z',
					updated_at: '2026-11-29T00:00:00Z',
				},
				{
					project_id: 'proj-2',
					project_name: 'Dự án Cũ Đã Lưu Trữ',
					description: 'Archived',
					user_id: '00000000-0000-0000-0000-000000000001',
					status: proj2Status,
					archived_at: proj2Status === 'ARCHIVED' ? '2026-11-29T00:00:00Z' : null,
					is_schema_locked: false,
					datasets_count: 0,
					rules_count: 0,
					detection_jobs_count: 0,
					created_at: '2026-11-28T00:00:00Z',
					updated_at: '2026-11-28T00:00:00Z',
				},
			];
			return includeArchived ? all : all.filter((p) => p.status !== 'ARCHIVED');
		};

		server.use(
			http.get(`${API}/v1/projects`, ({ request }) => {
				const url = new URL(request.url);
				const inc = url.searchParams.get('include_archived');
				includeArchivedQueries.push(inc);
				return HttpResponse.json({
					success: true,
					data: { items: buildProjects(inc === 'true'), nextCursor: null },
				});
			}),
			http.post(`${API}/v1/projects/:projectId/archive`, ({ params }) => {
				const id = String(params.projectId);
				archivedCalls.push(id);
				if (id === 'proj-1') proj1Status = 'ARCHIVED';
				return HttpResponse.json({
					success: true,
					data: buildProjects(true).find((p) => p.project_id === id),
				});
			}),
			http.post(`${API}/v1/projects/:projectId/unarchive`, ({ params }) => {
				const id = String(params.projectId);
				unarchivedCalls.push(id);
				if (id === 'proj-2') proj2Status = 'ACTIVE';
				return HttpResponse.json({
					success: true,
					data: buildProjects(true).find((p) => p.project_id === id),
				});
			})
		);

		renderWithProviders(<ProjectManagementView />);

		expect((await screen.findAllByText('Dự án Hoạt động')).length).toBeGreaterThan(0);
		expect(screen.queryByText('Dự án Cũ Đã Lưu Trữ')).not.toBeInTheDocument();

		// Click Lưu trữ -> confirmation modal -> Confirm
		fireEvent.click(screen.getByLabelText('Lưu trữ Dự án Hoạt động'));
		expect(await screen.findByRole('dialog')).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: 'Xác nhận lưu trữ' }));

		await waitFor(() => {
			expect(archivedCalls).toEqual(['proj-1']);
		});

		// Enable "Hiển thị đã lưu trữ" toggle
		const toggle = screen.getByLabelText('Hiển thị đã lưu trữ');
		fireEvent.click(toggle);

		expect(await screen.findByText('Dự án Cũ Đã Lưu Trữ')).toBeInTheDocument();
		expect(includeArchivedQueries).toContain('true');

		// Click Khôi phục on archived project
		fireEvent.click(screen.getByLabelText('Khôi phục Dự án Cũ Đã Lưu Trữ'));
		await waitFor(() => {
			expect(unarchivedCalls).toEqual(['proj-2']);
		});
	});
});
