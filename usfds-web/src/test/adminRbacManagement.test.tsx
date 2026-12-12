import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { server, API } from './server';
import { renderWithProviders } from './renderWithProviders';
import { AdminUsersPage } from '@/pages/AdminUsersPage';
import { ProjectMembersSection } from '@/components/modules/project_management/ProjectMembersSection';
import type { AdminUserResponse, PermissionDto, ProjectMemberCandidateDto, ProjectMemberDto, RoleDto } from '@/types/auth';

const PROJECT_1_ID = '11111111-1111-1111-1111-111111111111';

const ADMIN_ME = {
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
};

const PERMISSIONS_CATALOG: PermissionDto[] = [
	{ permission_id: 'p-user-read', code: 'user:read', resource: 'user', action: 'read', scope: 'SYSTEM', description: 'View users' },
	{ permission_id: 'p-role-read', code: 'role:read', resource: 'role', action: 'read', scope: 'SYSTEM', description: 'View roles' },
	{ permission_id: 'p-sys-meta', code: 'system_metadata:manage', resource: 'system_metadata', action: 'manage', scope: 'SYSTEM', description: 'Manage system metadata' },
	{ permission_id: 'p-proj-read', code: 'project:read', resource: 'project', action: 'read', scope: 'PROJECT', description: 'View project' },
	{ permission_id: 'p-case-read', code: 'case:read', resource: 'case', action: 'read', scope: 'PROJECT', description: 'View cases' },
	{ permission_id: 'p-case-review', code: 'case:manual_review', resource: 'case', action: 'manual_review', scope: 'PROJECT', description: 'Review cases' },
	{ permission_id: 'p-report-read', code: 'report:read', resource: 'report', action: 'read', scope: 'PROJECT', description: 'View reports' },
];

describe('ISS-073 Custom RBAC Management UI', () => {
	beforeEach(() => {
		localStorage.clear();
	});

	it('test_admin_custom_role_crud_clone_and_permission_matrix_ui', async () => {
		let roles: RoleDto[] = [
			{
				role_id: 'r-sys-admin',
				name: 'system_admin',
				display_name: 'System Administrator',
				scope: 'SYSTEM',
				is_system: true,
				description: 'Full admin',
				grants: [{ permission_code: 'user:read', grant_scope: 'SYSTEM' }],
				assignment_counts: { system: 1, project: 0 },
			},
			{
				role_id: 'r-fraud-analyst',
				name: 'fraud_analyst',
				display_name: 'Fraud Analyst',
				scope: 'PROJECT',
				is_system: true,
				description: 'Built-in analyst',
				grants: [
					{ permission_code: 'project:read', grant_scope: 'PROJECT' },
					{ permission_code: 'case:read', grant_scope: 'PROJECT' },
				],
				assignment_counts: { system: 0, project: 2 },
			},
			{
				role_id: 'r-in-use-custom',
				name: 'in_use_custom',
				display_name: 'Vai trò đang gán',
				scope: 'PROJECT',
				is_system: false,
				description: 'Đang có người giữ',
				grants: [{ permission_code: 'case:read', grant_scope: 'OWN' }],
				assignment_counts: { system: 0, project: 1 },
			},
		];

		server.use(
			http.get(`${API}/v1/auth/me`, () => HttpResponse.json({ success: true, data: ADMIN_ME })),
			http.get(`${API}/v1/users`, () => HttpResponse.json({ success: true, data: [] })),
			http.get(`${API}/v1/rbac/roles`, () => HttpResponse.json({ success: true, data: roles })),
			http.get(`${API}/v1/rbac/permissions`, () => HttpResponse.json({ success: true, data: PERMISSIONS_CATALOG })),
			http.post(`${API}/v1/rbac/roles`, async ({ request }) => {
				const body = (await request.json()) as {
					name: string;
					display_name: string;
					scope: string;
					description?: string | null;
					grants?: Array<{ permission_code: string; grant_scope: string }>;
				};
				const created: RoleDto = {
					role_id: 'r-created-1',
					name: body.name,
					display_name: body.display_name,
					scope: body.scope,
					is_system: false,
					description: body.description ?? null,
					grants: body.grants ?? [],
					assignment_counts: { system: 0, project: 0 },
				};
				roles = [...roles, created];
				return HttpResponse.json({ success: true, data: created }, { status: 201 });
			}),
			http.patch(`${API}/v1/rbac/roles/:roleId`, async ({ params, request }) => {
				const body = (await request.json()) as { display_name: string; description?: string | null };
				roles = roles.map((r) =>
					r.role_id === params.roleId
						? { ...r, display_name: body.display_name, description: body.description ?? null }
						: r
				);
				const updated = roles.find((r) => r.role_id === params.roleId)!;
				return HttpResponse.json({ success: true, data: updated });
			}),
			http.put(`${API}/v1/rbac/roles/:roleId/permissions`, async ({ params, request }) => {
				const body = (await request.json()) as { grants: Array<{ permission_code: string; grant_scope: string }> };
				roles = roles.map((r) => (r.role_id === params.roleId ? { ...r, grants: body.grants } : r));
				const updated = roles.find((r) => r.role_id === params.roleId)!;
				return HttpResponse.json({ success: true, data: updated });
			}),
			http.delete(`${API}/v1/rbac/roles/:roleId`, ({ params }) => {
				const target = roles.find((r) => r.role_id === params.roleId);
				if (target && (target.assignment_counts?.project || 0) + (target.assignment_counts?.system || 0) > 0) {
					return HttpResponse.json({ success: false, error: 'Vai trò đang được gán, không thể xóa' }, { status: 409 });
				}
				roles = roles.filter((r) => r.role_id !== params.roleId);
				return HttpResponse.json({ success: true, data: true });
			})
		);

		const user = userEvent.setup();
		const firstRender = renderWithProviders(<AdminUsersPage />);

		await waitFor(() => expect(screen.getByRole('button', { name: /Vai trò & Quyền/i })).toBeInTheDocument());
		await user.click(screen.getByRole('button', { name: /Vai trò & Quyền/i }));

		// Select built-in Fraud Analyst -> read-only notice, no Save/Delete, has Nhân bản
		await user.click(await screen.findByText('Fraud Analyst'));
		expect(screen.getByText(/vai trò mặc định/i)).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: /Lưu thay đổi/i })).not.toBeInTheDocument();
		expect(screen.queryByRole('button', { name: /Xóa vai trò/i })).not.toBeInTheDocument();

		// Clone Fraud Analyst into a new custom PROJECT role
		await user.click(screen.getByRole('button', { name: /Nhân bản/i }));
		// SYSTEM_ONLY permission must not be shown in PROJECT role matrix
		expect(screen.queryByText('system_metadata:manage')).not.toBeInTheDocument();

		const displayInput = screen.getByLabelText(/Tên hiển thị vai trò/i);
		await user.clear(displayInput);
		await user.type(displayInput, 'Kiểm duyệt vụ việc');
		const keyInput = screen.getByLabelText(/Mã định danh \(key\)/i);
		await user.clear(keyInput);
		await user.type(keyInput, 'case_reviewer');

		// Grant report:read at OWN scope
		const reportRow = screen.getByText('report:read').closest('[data-permission-code="report:read"]') as HTMLElement;
		await user.click(within(reportRow).getByRole('button', { name: 'OWN' }));

		await user.click(screen.getByRole('button', { name: /^Tạo vai trò$/i }));
		const roleList = screen.getByRole('complementary');
		await waitFor(() => expect(within(roleList).getByText('Kiểm duyệt vụ việc')).toBeInTheDocument());

		// Edit metadata + permission on created custom role
		await user.click(within(roleList).getByText('Kiểm duyệt vụ việc'));
		const editDisplay = screen.getByLabelText(/Tên hiển thị vai trò/i);
		await user.clear(editDisplay);
		await user.type(editDisplay, 'Kiểm duyệt vụ việc v2');
		await user.click(screen.getByRole('button', { name: /Lưu thay đổi/i }));
		await waitFor(() => expect(within(roleList).getByText('Kiểm duyệt vụ việc v2')).toBeInTheDocument());

		// In-use custom role has Delete button disabled
		await user.click(within(roleList).getByText('Vai trò đang gán'));
		expect(screen.getByRole('button', { name: /Xóa vai trò/i })).toBeDisabled();

		// Unused custom role can be deleted with confirmation
		await user.click(within(roleList).getByText('Kiểm duyệt vụ việc v2'));
		await user.click(screen.getByRole('button', { name: /Xóa vai trò/i }));
		await user.click(screen.getByRole('button', { name: /Xác nhận xóa vai trò/i }));
		await waitFor(() => expect(within(roleList).queryByText('Kiểm duyệt vụ việc v2')).not.toBeInTheDocument());
		firstRender.unmount();

		// Read-only viewer (role:read only) sees no mutation buttons
		server.use(
			http.get(`${API}/v1/auth/me`, () =>
				HttpResponse.json({
					success: true,
					data: {
						...ADMIN_ME,
						is_system_admin: false,
						system_role_keys: ['role_viewer'],
						system_permissions: { 'role:read': ['SYSTEM'] },
					},
				})
			)
		);
		const roRender = renderWithProviders(<AdminUsersPage />);
		await waitFor(() => expect(roRender.getAllByText('Fraud Analyst').length).toBeGreaterThan(0));
		expect(screen.queryByRole('button', { name: /Tạo vai trò mới/i })).toBeNull();
		roRender.unmount();
	}, 15000);

	it('test_admin_assign_custom_system_roles_and_project_existing_member_ui', async () => {
		const roles: RoleDto[] = [
			{
				role_id: 'r-sys-admin',
				name: 'system_admin',
				display_name: 'Quản trị hệ thống',
				scope: 'SYSTEM',
				is_system: true,
				description: null,
				grants: [],
				assignment_counts: { system: 1, project: 0 },
			},
			{
				role_id: 'r-sys-member',
				name: 'system_member',
				display_name: 'Thành viên hệ thống',
				scope: 'SYSTEM',
				is_system: true,
				description: null,
				grants: [],
				assignment_counts: { system: 1, project: 0 },
			},
			{
				role_id: 'r-sys-auditor',
				name: 'system_auditor',
				display_name: 'Kiểm toán hệ thống',
				scope: 'SYSTEM',
				is_system: false,
				description: 'Custom system role',
				grants: [{ permission_code: 'user:read', grant_scope: 'SYSTEM' }],
				assignment_counts: { system: 0, project: 0 },
			},
			{
				role_id: 'r-proj-reviewer',
				name: 'case_reviewer',
				display_name: 'Kiểm duyệt vụ việc',
				scope: 'PROJECT',
				is_system: false,
				description: null,
				grants: [{ permission_code: 'case:read', grant_scope: 'PROJECT' }],
				assignment_counts: { system: 0, project: 0 },
			},
			{
				role_id: 'r-proj-admin',
				name: 'project_admin',
				display_name: 'Quản trị dự án',
				scope: 'PROJECT',
				is_system: true,
				description: null,
				grants: [{ permission_code: 'project_member:manage', grant_scope: 'PROJECT' }],
				assignment_counts: { system: 0, project: 1 },
			},
		];

		let users: AdminUserResponse[] = [
			{
				user_id: ADMIN_ME.user_id,
				username: 'admin',
				email: 'admin@usfds.local',
				full_name: 'System Admin',
				status: 'ACTIVE',
				last_login_at: null,
				created_at: new Date().toISOString(),
				system_role_ids: ['r-sys-admin'],
			},
		];

		let members: ProjectMemberDto[] = [
			{
				project_id: PROJECT_1_ID,
				user_id: ADMIN_ME.user_id,
				username: 'admin',
				full_name: 'System Admin',
				email: 'admin@usfds.local',
				status: 'ACTIVE',
				roles: [{ role_id: 'r-proj-admin', name: 'project_admin', display_name: 'Project Admin' }],
				role_keys: ['project_admin'],
				permissions: {},
				added_by: null,
				created_at: null,
			},
		];

		const candidates: ProjectMemberCandidateDto[] = [
			{
				user_id: 'u-cand-bob',
				username: 'cand_bob',
				full_name: 'Bob Candidate',
				email: 'bob@usfds.local',
			},
		];

		server.use(
			http.get(`${API}/v1/auth/me`, () => HttpResponse.json({ success: true, data: ADMIN_ME })),
			http.get(`${API}/v1/users`, () => HttpResponse.json({ success: true, data: users })),
			http.get(`${API}/v1/rbac/roles`, ({ request }) => {
				const url = new URL(request.url);
				const scope = url.searchParams.get('scope');
				return HttpResponse.json({
					success: true,
					data: scope ? roles.filter((r) => r.scope === scope) : roles,
				});
			}),
			http.get(`${API}/v1/rbac/permissions`, () => HttpResponse.json({ success: true, data: PERMISSIONS_CATALOG })),
			http.post(`${API}/v1/users`, async ({ request }) => {
				const body = (await request.json()) as {
					username: string;
					full_name?: string | null;
					email?: string | null;
					system_roles?: string[];
				};
				const roleIds = (body.system_roles ?? ['system_member']).map(
					(key) => roles.find((r) => r.name === key)!.role_id
				);
				const created: AdminUserResponse = {
					user_id: 'u-alice-audit',
					username: body.username,
					email: body.email ?? null,
					full_name: body.full_name ?? null,
					status: 'ACTIVE',
					last_login_at: null,
					created_at: new Date().toISOString(),
					system_role_ids: roleIds,
				};
				users = [...users, created];
				return HttpResponse.json({ success: true, data: created }, { status: 201 });
			}),
			http.put(`${API}/v1/users/:userId/system-roles`, async ({ params, request }) => {
				const body = (await request.json()) as { role_ids: string[] };
				if (params.userId === ADMIN_ME.user_id && !body.role_ids.includes('r-sys-admin')) {
					return HttpResponse.json(
						{ success: false, error: 'Cannot remove system_admin from the last active system administrator' },
						{ status: 409 }
					);
				}
				users = users.map((u) => (u.user_id === params.userId ? { ...u, system_role_ids: body.role_ids } : u));
				const names = body.role_ids.map((id) => roles.find((r) => r.role_id === id)!.name);
				return HttpResponse.json({ success: true, data: names });
			}),
			http.get(`${API}/v1/projects/${PROJECT_1_ID}/members`, () =>
				HttpResponse.json({ success: true, data: members })
			),
			http.get(`${API}/v1/projects/${PROJECT_1_ID}/member-candidates`, ({ request }) => {
				const url = new URL(request.url);
				const q = (url.searchParams.get('q') || '').toLowerCase();
				const filtered = candidates.filter(
					(c) =>
						!members.some((m) => m.user_id === c.user_id) &&
						(!q || c.username.toLowerCase().includes(q) || (c.full_name || '').toLowerCase().includes(q))
				);
				return HttpResponse.json({ success: true, data: filtered });
			}),
			http.post(`${API}/v1/projects/${PROJECT_1_ID}/members`, async ({ request }) => {
				const body = (await request.json()) as { user_id?: string; role_id: string };
				const cand = candidates.find((c) => c.user_id === body.user_id)!;
				const role = roles.find((r) => r.role_id === body.role_id)!;
				const added: ProjectMemberDto = {
					project_id: PROJECT_1_ID,
					user_id: cand.user_id,
					username: cand.username,
					full_name: cand.full_name,
					email: cand.email,
					status: 'ACTIVE',
					roles: [{ role_id: role.role_id, name: role.name, display_name: role.display_name }],
					role_keys: [role.name],
					permissions: {},
					added_by: ADMIN_ME.user_id,
					created_at: new Date().toISOString(),
				};
				members = [...members, added];
				return HttpResponse.json({ success: true, data: added }, { status: 201 });
			})
		);

		const user = userEvent.setup();
		const adminView = renderWithProviders(<AdminUsersPage />);

		await waitFor(() => expect(screen.getByText('admin')).toBeInTheDocument());

		// Dynamic custom SYSTEM role appears in Create User form
		await user.type(screen.getByLabelText(/Tên đăng nhập/i), 'alice_audit');
		await user.type(screen.getByLabelText(/Mật khẩu/i), 'Secret123!');
		await user.click(screen.getByLabelText(/Kiểm toán hệ thống/i));
		await user.click(screen.getByRole('button', { name: /Tạo người dùng/i }));

		await waitFor(() => expect(screen.getByText('alice_audit')).toBeInTheDocument());

		// Open Phân quyền modal for admin -> test 409 last admin guard error
		const adminRow = screen.getByText('admin').closest('tr') as HTMLElement;
		await user.click(within(adminRow).getByRole('button', { name: /Phân quyền/i }));
		const modal = screen.getByRole('dialog');
		await user.click(within(modal).getByLabelText(/Quản trị hệ thống/i));
		await user.click(within(modal).getByLabelText(/Thành viên hệ thống/i));
		await user.click(within(modal).getByRole('button', { name: /Lưu phân quyền/i }));
		await waitFor(() => expect(within(modal).getByText(/last active system administrator/i)).toBeInTheDocument());
		await user.click(within(modal).getByRole('button', { name: /Hủy/i }));

		// Open Phân quyền on alice_audit and assign multi-role [system_member, system_auditor]
		const aliceRow = screen.getByText('alice_audit').closest('tr') as HTMLElement;
		await user.click(within(aliceRow).getByRole('button', { name: /Phân quyền/i }));
		const aliceModal = screen.getByRole('dialog');
		await user.click(within(aliceModal).getByLabelText(/Kiểm toán hệ thống/i));
		await user.click(within(aliceModal).getByRole('button', { name: /Lưu phân quyền/i }));
		await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
		adminView.unmount();

		// ProjectMembersSection: switch to "Thêm người dùng có sẵn", search cand_bob, assign custom PROJECT role
		renderWithProviders(<ProjectMembersSection projectId={PROJECT_1_ID} />);
		await waitFor(() => expect(screen.getByText('@admin')).toBeInTheDocument());

		await user.click(screen.getByRole('button', { name: /Thêm người dùng có sẵn/i }));
		await user.type(screen.getByPlaceholderText(/Tìm theo tên đăng nhập/i), 'bob');
		await waitFor(() => expect(screen.getByText(/Bob Candidate/i)).toBeInTheDocument());
		await user.click(screen.getByText(/Bob Candidate/i));

		await user.selectOptions(screen.getByLabelText(/Vai trò dự án/i), 'r-proj-reviewer');
		await user.click(screen.getByRole('button', { name: /Thêm vào dự án/i }));

		await waitFor(() => expect(screen.getByText('@cand_bob')).toBeInTheDocument());

		// 403 delegation error on ProjectMembersSection surfaces cleanly without unhandled rejection
		server.use(
			http.post(`${API}/v1/projects/${PROJECT_1_ID}/members/:userId/roles`, () =>
				HttpResponse.json({ success: false, error: 'Không thể gán vai trò vượt quá quyền hiện tại' }, { status: 403 })
			)
		);
		await user.selectOptions(screen.getByLabelText('Thêm vai trò cho cand_bob'), 'r-proj-admin');
		await waitFor(() =>
			expect(screen.getByText(/Không thể gán vai trò vượt quá quyền hiện tại/i)).toBeInTheDocument()
		);
	}, 15000);
});
