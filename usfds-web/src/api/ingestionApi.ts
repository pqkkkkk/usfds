import { apiClient } from './client';
import type {
	ConnectionTestResult,
	CreateApiKeyPayload,
	CreatedIngestionApiKey,
	CreateDataSourcePayload,
	CreateSchedulePayload,
	DataSourceConnection,
	IngestionApiKey,
	IngestionPolicy,
	IngestionRun,
	IngestionSchedule,
	PullPayload,
	ResourceSpec,
	SourcePreview,
	SourceResource,
	UpdateDataSourcePayload,
	UpdateIngestionPolicyPayload,
	UpdateSchedulePayload,
} from '@/types/ingestion';
import type { ApiResponse } from '@/types';

const ADMIN = '/v1/system-metadata';
const DATASETS = '/v1/datasets';

function unwrap<T>(res: ApiResponse<T>, fallback: string): T {
	if (!res.success || res.data === undefined || res.data === null) {
		throw new Error(res.error || res.message || fallback);
	}
	return res.data;
}

export const ingestionApi = {
	// --- Admin (system_metadata:manage) ---------------------------------------------------------------------
	getPolicy: async (): Promise<IngestionPolicy> =>
		unwrap(await apiClient.get<IngestionPolicy>(`${ADMIN}/ingestion-settings`), 'Không thể tải chính sách nạp dữ liệu'),

	updatePolicy: async (payload: UpdateIngestionPolicyPayload): Promise<IngestionPolicy> =>
		unwrap(await apiClient.patch<IngestionPolicy>(`${ADMIN}/ingestion-settings`, payload), 'Không thể cập nhật chính sách nạp dữ liệu'),

	listConnections: async (): Promise<DataSourceConnection[]> =>
		unwrap(await apiClient.get<DataSourceConnection[]>(`${ADMIN}/data-sources`), 'Không thể tải danh sách kết nối nguồn dữ liệu'),

	createConnection: async (payload: CreateDataSourcePayload): Promise<DataSourceConnection> =>
		unwrap(await apiClient.post<DataSourceConnection>(`${ADMIN}/data-sources`, payload), 'Không thể tạo kết nối nguồn dữ liệu'),

	updateConnection: async (connectionId: string, payload: UpdateDataSourcePayload): Promise<DataSourceConnection> =>
		unwrap(await apiClient.patch<DataSourceConnection>(`${ADMIN}/data-sources/${connectionId}`, payload), 'Không thể cập nhật kết nối nguồn dữ liệu'),

	deleteConnection: async (connectionId: string): Promise<void> => {
		unwrap(await apiClient.delete<{ deleted: boolean }>(`${ADMIN}/data-sources/${connectionId}`), 'Không thể xóa kết nối nguồn dữ liệu');
	},

	testConnection: async (connectionId: string): Promise<ConnectionTestResult> =>
		unwrap(await apiClient.post<ConnectionTestResult>(`${ADMIN}/data-sources/${connectionId}/test`), 'Không thể kiểm tra kết nối'),

	// --- Project scoped: sources / preview / pull -----------------------------------------------------------
	listSources: async (projectId: string): Promise<DataSourceConnection[]> =>
		unwrap(await apiClient.get<DataSourceConnection[]>(`${DATASETS}/sources`, { project_id: projectId }), 'Không thể tải danh sách nguồn dữ liệu'),

	listResources: async (projectId: string, connectionId: string, nameFilter?: string): Promise<SourceResource[]> =>
		unwrap(
			await apiClient.get<SourceResource[]>(`${DATASETS}/sources/${connectionId}/resources`, {
				project_id: projectId,
				...(nameFilter ? { name_filter: nameFilter } : {}),
			}),
			'Không thể tải danh sách bảng / đối tượng của nguồn dữ liệu'
		),

	previewResource: async (projectId: string, connectionId: string, resourceSpec: ResourceSpec, limit: number): Promise<SourcePreview> =>
		unwrap(
			await apiClient.post<SourcePreview>(
				`${DATASETS}/sources/${connectionId}/preview`,
				{ resource_spec: resourceSpec, limit },
				{ project_id: projectId }
			),
			'Không thể xem trước dữ liệu nguồn'
		),

	pull: async (payload: PullPayload): Promise<IngestionRun> =>
		unwrap(await apiClient.post<IngestionRun>(`${DATASETS}/ingest/pull`, payload), 'Không thể tạo lượt nạp dữ liệu'),

	// --- Schedules ------------------------------------------------------------------------------------------
	listSchedules: async (projectId: string): Promise<IngestionSchedule[]> =>
		unwrap(await apiClient.get<IngestionSchedule[]>(`${DATASETS}/ingestion-schedules`, { project_id: projectId }), 'Không thể tải danh sách lịch nạp tự động'),

	createSchedule: async (payload: CreateSchedulePayload): Promise<IngestionSchedule> =>
		unwrap(await apiClient.post<IngestionSchedule>(`${DATASETS}/ingestion-schedules`, payload), 'Không thể tạo lịch nạp tự động'),

	updateSchedule: async (projectId: string, scheduleId: string, payload: UpdateSchedulePayload): Promise<IngestionSchedule> =>
		unwrap(
			await apiClient.patch<IngestionSchedule>(`${DATASETS}/ingestion-schedules/${scheduleId}`, payload, { project_id: projectId }),
			'Không thể cập nhật lịch nạp tự động'
		),

	deleteSchedule: async (projectId: string, scheduleId: string): Promise<void> => {
		unwrap(
			await apiClient.delete<{ deleted: boolean }>(`${DATASETS}/ingestion-schedules/${scheduleId}`, { project_id: projectId }),
			'Không thể xóa lịch nạp tự động'
		);
	},

	triggerSchedule: async (projectId: string, scheduleId: string): Promise<IngestionRun> =>
		unwrap(
			await apiClient.post<IngestionRun>(`${DATASETS}/ingestion-schedules/${scheduleId}/trigger`, undefined, { project_id: projectId }),
			'Không thể chạy lịch nạp ngay'
		),

	// --- Runs -----------------------------------------------------------------------------------------------
	listRuns: async (projectId: string, scheduleId?: string): Promise<IngestionRun[]> =>
		unwrap(
			await apiClient.get<IngestionRun[]>(`${DATASETS}/ingestion-runs`, {
				project_id: projectId,
				...(scheduleId ? { schedule_id: scheduleId } : {}),
			}),
			'Không thể tải lịch sử nạp dữ liệu'
		),

	// --- Push API keys --------------------------------------------------------------------------------------
	listApiKeys: async (projectId: string): Promise<IngestionApiKey[]> =>
		unwrap(await apiClient.get<IngestionApiKey[]>(`${DATASETS}/ingestion-api-keys`, { project_id: projectId }), 'Không thể tải danh sách Push API key'),

	createApiKey: async (payload: CreateApiKeyPayload): Promise<CreatedIngestionApiKey> =>
		unwrap(await apiClient.post<CreatedIngestionApiKey>(`${DATASETS}/ingestion-api-keys`, payload), 'Không thể tạo Push API key'),

	revokeApiKey: async (projectId: string, keyId: string): Promise<IngestionApiKey> =>
		unwrap(
			await apiClient.delete<IngestionApiKey>(`${DATASETS}/ingestion-api-keys/${keyId}`, { project_id: projectId }),
			'Không thể thu hồi Push API key'
		),
};
