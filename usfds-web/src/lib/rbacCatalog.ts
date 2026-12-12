import type { PermissionDto } from '@/types/auth';

export const SYSTEM_ONLY_PERMISSION_CODES = new Set<string>([
	'user:read',
	'user:create',
	'user:update',
	'user:reset_password',
	'role:read',
	'role:manage',
	'model_builtin:manage',
	'system_metadata:manage',
	'audit:system_read',
	'project:create',
	'project:list_all',
	'project:list_own',
	'own:profile_read',
	'own:profile_update',
	'own:password_change',
	'own:session_manage',
]);

export interface PermissionGroupDefinition {
	id: string;
	label: string;
	resources: string[];
	codes?: string[];
}

export const PERMISSION_GROUPS: PermissionGroupDefinition[] = [
	{
		id: 'project',
		label: 'Dự án & Thành viên',
		resources: ['project', 'project_member'],
	},
	{
		id: 'data',
		label: 'Quản lý Dữ liệu',
		resources: ['dataset'],
	},
	{
		id: 'feature',
		label: 'Quản lý Đặc trưng',
		resources: ['feature'],
	},
	{
		id: 'model',
		label: 'Mô hình & Huấn luyện',
		resources: ['model', 'training', 'deployment', 'model_builtin'],
	},
	{
		id: 'rule',
		label: 'Tập luật (Rule Engine)',
		resources: ['rule'],
	},
	{
		id: 'detection',
		label: 'Phát hiện (Detection)',
		resources: ['detection'],
	},
	{
		id: 'investigation',
		label: 'Điều tra & Danh sách đen',
		resources: ['case', 'blacklist'],
	},
	{
		id: 'report',
		label: 'Báo cáo & Kiểm toán',
		resources: ['report', 'audit'],
	},
	{
		id: 'system',
		label: 'Quản trị Hệ thống',
		resources: ['user', 'role', 'system_metadata'],
	},
	{
		id: 'own',
		label: 'Tài khoản Cá nhân',
		resources: ['own'],
	},
];

export const PERMISSION_LABELS_VI: Record<string, string> = {
	'user:read': 'Xem danh sách người dùng',
	'user:create': 'Tạo người dùng mới',
	'user:update': 'Cập nhật trạng thái & vai trò người dùng',
	'user:reset_password': 'Đặt lại mật khẩu người dùng',
	'role:read': 'Xem vai trò & danh mục quyền',
	'role:manage': 'Tạo, sửa & xóa vai trò tùy chỉnh',
	'model_builtin:manage': 'Quản lý mô hình dựng sẵn',
	'system_metadata:manage': 'Quản lý siêu dữ liệu & cấu hình nạp',
	'audit:system_read': 'Xem nhật ký kiểm toán toàn hệ thống',
	'own:profile_read': 'Xem hồ sơ cá nhân',
	'own:profile_update': 'Cập nhật hồ sơ cá nhân',
	'own:password_change': 'Đổi mật khẩu cá nhân',
	'own:session_manage': 'Quản lý phiên đăng nhập cá nhân',
	'project:create': 'Tạo dự án mới',
	'project:list_all': 'Xem tất cả dự án toàn hệ thống',
	'project:list_own': 'Xem các dự án đang tham gia',
	'project:read': 'Xem chi tiết dự án',
	'project:update': 'Cập nhật thiết lập dự án',
	'project:archive': 'Lưu trữ / khôi phục dự án',
	'project:reset_schema': 'Đặt lại lược đồ RAW của dự án',
	'project_member:read': 'Xem danh sách thành viên dự án',
	'project_member:manage': 'Thêm, phân quyền & gỡ thành viên dự án',
	'dataset:create': 'Nạp & tạo tập dữ liệu',
	'dataset:read': 'Xem tập dữ liệu & hồ sơ chất lượng',
	'dataset:update': 'Ánh xạ & tiền xử lý dữ liệu',
	'dataset:archive': 'Lưu trữ / khôi phục tập dữ liệu',
	'dataset:export': 'Xuất & tải xuống tập dữ liệu',
	'model:create': 'Đăng ký mô hình tùy chỉnh',
	'model:read': 'Xem mô hình & phiên bản',
	'model:update': 'Cập nhật thông tin mô hình',
	'model:archive': 'Lưu trữ / khôi phục mô hình',
	'training:create': 'Khởi chạy huấn luyện mô hình',
	'training:read': 'Xem tiến trình & kết quả huấn luyện',
	'deployment:deploy': 'Triển khai phiên bản mô hình',
	'deployment:undeploy': 'Ngừng triển khai phiên bản mô hình',
	'rule:create': 'Tạo luật mới',
	'rule:read': 'Xem danh sách & chi tiết luật',
	'rule:update': 'Chỉnh sửa luật',
	'rule:archive': 'Lưu trữ / khôi phục luật',
	'rule:dry_run': 'Chạy thử (Dry-run) luật',
	'rule:deploy': 'Kích hoạt luật',
	'rule:undeploy': 'Tạm ngừng luật',
	'detection:create': 'Chạy tác vụ phát hiện gian lận',
	'detection:read': 'Xem tác vụ & kết quả phát hiện',
	'detection:export': 'Xuất kết quả phát hiện',
	'case:create': 'Tạo vụ việc điều tra từ kết quả phát hiện',
	'case:read': 'Xem danh sách & chi tiết vụ việc',
	'case:manual_review': 'Thẩm định thủ công vụ việc',
	'case:escalate': 'Chuyển cấp xử lý vụ việc',
	'case:reopen': 'Mở lại vụ việc đã đóng',
	'blacklist:manage': 'Quản lý danh sách đen thực thể',
	'report:read': 'Xem báo cáo phân tích & tuân thủ',
	'report:create': 'Tạo báo cáo phân tích',
	'report:export': 'Xuất báo cáo',
	'audit:read': 'Xem nhật ký kiểm toán dự án',
	'feature:read': 'Xem đặc trưng & bộ đặc trưng',
	'feature:create': 'Tạo đặc trưng & bộ đặc trưng',
	'feature:update': 'Cập nhật đặc trưng tùy chỉnh',
	'feature:archive': 'Lưu trữ / khôi phục đặc trưng',
};

export interface GroupedPermissions {
	id: string;
	label: string;
	items: PermissionDto[];
}

export function isPermissionAllowedForScope(permissionCode: string, roleScope: 'SYSTEM' | 'PROJECT'): boolean {
	if (roleScope === 'PROJECT') {
		return !SYSTEM_ONLY_PERMISSION_CODES.has(permissionCode);
	}
	return true;
}

export function groupPermissions(
	permissions: PermissionDto[],
	roleScope: 'SYSTEM' | 'PROJECT',
	searchQuery: string = ''
): GroupedPermissions[] {
	const q = searchQuery.trim().toLowerCase();
	const filtered = permissions.filter((p) => {
		if (!isPermissionAllowedForScope(p.code, roleScope)) {
			return false;
		}
		if (!q) {
			return true;
		}
		const viLabel = (PERMISSION_LABELS_VI[p.code] || '').toLowerCase();
		const desc = (p.description || '').toLowerCase();
		return p.code.toLowerCase().includes(q) || viLabel.includes(q) || desc.includes(q);
	});

	const usedIds = new Set<string>();
	const groups: GroupedPermissions[] = [];

	for (const group of PERMISSION_GROUPS) {
		const items = filtered.filter((p) => {
			if (usedIds.has(p.permission_id)) {
				return false;
			}
			const matched = group.resources.includes(p.resource) || Boolean(group.codes?.includes(p.code));
			if (matched) {
				usedIds.add(p.permission_id);
			}
			return matched;
		});
		if (items.length > 0) {
			groups.push({ id: group.id, label: group.label, items });
		}
	}

	const leftover = filtered.filter((p) => !usedIds.has(p.permission_id));
	if (leftover.length > 0) {
		groups.push({ id: 'other', label: 'Quyền khác', items: leftover });
	}

	return groups;
}

export function slugifyRoleKey(displayName: string): string {
	const normalized = displayName
		.replace(/đ/g, 'd')
		.replace(/Đ/g, 'd')
		.normalize('NFD')
		.replace(/[\u0300-\u036f]/g, '')
		.toLowerCase()
		.replace(/[^a-z0-9_-]+/g, '_')
		.replace(/^[_-]+|[_-]+$/g, '')
		.slice(0, 64);
	return normalized;
}

export const ROLE_KEY_PATTERN = /^[a-z0-9][a-z0-9_-]{1,63}$/;
