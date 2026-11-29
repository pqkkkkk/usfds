import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import { Route, Routes } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { RuleWorkspace } from './RuleWorkspace';

describe('RuleWorkspace', () => {
	it('test_archived_rule_renders_readonly_mode_and_hides_save_deploy', async () => {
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
			http.get(`${API}/v1/features`, () =>
				HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
			),
			http.get(`${API}/v1/rules/rule-arch-1`, () =>
				HttpResponse.json({
					success: true,
					data: {
						rule_id: 'rule-arch-1',
						project_id: 'proj-1',
						rule_code: 'R-ARCH',
						name: 'Quy tắc lưu trữ',
						description: 'Đã khóa lưu trữ',
						status: 'ARCHIVED',
						created_at: '2026-11-28T00:00:00Z',
						updated_at: '2026-11-28T00:00:00Z',
						current_version: {
							rule_version_id: 'rv-1',
							rule_id: 'rule-arch-1',
							version_number: 2,
							action: 'REVIEW',
							condition: { '>': [{ var: 'amount' }, 1000] },
							change_summary: 'archived',
							created_at: '2026-11-28T00:00:00Z',
						},
					},
				})
			)
		);

		renderWithProviders(
			<Routes>
				<Route path="/rules/:ruleId/:stepId" element={<RuleWorkspace />} />
			</Routes>,
			{ initialEntries: ['/rules/rule-arch-1/step-builder'] }
		);

		expect(await screen.findByText(/lưu trữ \(ARCHIVED\)/i)).toBeInTheDocument();
		const statusSelect = screen.getByLabelText('Trạng thái') as HTMLSelectElement;
		expect(statusSelect).toBeDisabled();
		expect(statusSelect.value).toBe('ARCHIVED');
		expect(screen.queryByRole('button', { name: /Lưu thay đổi|Lưu luật/i })).not.toBeInTheDocument();
		expect(screen.queryByRole('button', { name: /Kích hoạt|Triển khai/i })).not.toBeInTheDocument();
	});
});
