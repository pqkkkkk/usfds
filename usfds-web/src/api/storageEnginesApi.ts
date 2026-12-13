import { apiClient } from './client';
import type { ApiResponse } from '@/types';
import type {
	MaintenanceStatusData,
	StartStorageMigrationPayload,
	StorageEngineTestResult,
	StorageEnginesConfigData,
	TestStorageEngineConnectionPayload,
	UpdateStorageEngineConfigPayload,
} from '@/types/storageEngines';

const BASE = '/v1/system-metadata';

function unwrap<T>(res: ApiResponse<T>, fallback: string): T {
	if (!res.success || res.data === undefined || res.data === null) {
		throw new Error(res.error || res.message || fallback);
	}
	return res.data;
}

export const storageEnginesApi = {
	getMaintenanceStatus: async (): Promise<MaintenanceStatusData> =>
		unwrap(
			await apiClient.get<MaintenanceStatusData>(`${BASE}/maintenance-status`),
			'Không thể tải trạng thái bảo trì hệ thống'
		),

	getConfig: async (checkAvailability = false): Promise<StorageEnginesConfigData> =>
		unwrap(
			await apiClient.get<StorageEnginesConfigData>(`${BASE}/storage-engines/config`, {
				check_availability: checkAvailability,
			}),
			'Không thể tải cấu hình động cơ lưu trữ'
		),

	updateConfig: async (payload: UpdateStorageEngineConfigPayload): Promise<StorageEnginesConfigData> =>
		unwrap(
			await apiClient.patch<StorageEnginesConfigData>(`${BASE}/storage-engines/config`, payload),
			'Không thể lưu cấu hình động cơ lưu trữ'
		),

	testConnection: async (payload: TestStorageEngineConnectionPayload): Promise<StorageEngineTestResult> =>
		unwrap(
			await apiClient.post<StorageEngineTestResult>(`${BASE}/storage-engines/test-connection`, payload),
			'Không thể kiểm tra kết nối động cơ lưu trữ'
		),

	startMigration: async (payload: StartStorageMigrationPayload): Promise<MaintenanceStatusData> =>
		unwrap(
			await apiClient.post<MaintenanceStatusData>(`${BASE}/storage-engines/migrate`, payload),
			'Không thể bắt đầu chuyển đổi động cơ lưu trữ'
		),

	retryMigration: async (): Promise<MaintenanceStatusData> =>
		unwrap(
			await apiClient.post<MaintenanceStatusData>(`${BASE}/storage-engines/maintenance/retry`),
			'Không thể thử lại các tác vụ đồng bộ bị lỗi'
		),

	cancelMigration: async (): Promise<MaintenanceStatusData> =>
		unwrap(
			await apiClient.post<MaintenanceStatusData>(`${BASE}/storage-engines/maintenance/cancel`),
			'Không thể hủy chế độ bảo trì'
		),
};
