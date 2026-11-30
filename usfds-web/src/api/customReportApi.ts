import { apiClient } from './client';
import type {
	ApiResponse,
	CustomReportCatalog,
	CustomReportResult,
	CustomReportSpec,
	ReportScopeFilter,
	SaveCustomReportInput,
	SavedCustomReport,
} from '@/types';

async function unwrap<Result>(request: Promise<ApiResponse<Result>>): Promise<Result> {
	const response = await request;
	if (!response.success || response.data == null) {
		throw new Error(response.error || 'Yêu cầu báo cáo tùy chỉnh thất bại');
	}
	return response.data;
}

function toScopeBody(scope?: ReportScopeFilter) {
	return {
		job_ids: scope?.detectionJobId ? [scope.detectionJobId] : undefined,
		date_from: scope?.dateFrom ? `${scope.dateFrom}T00:00:00Z` : undefined,
		date_to: scope?.dateTo ? `${scope.dateTo}T23:59:59Z` : undefined,
		label_source:
			scope?.useDatasetFallback ?? true ? 'VERIFIED_WITH_DATASET_FALLBACK' : 'VERIFIED_ONLY',
	};
}

export const customReportApi = {
	getCatalog: (projectId: string) =>
		unwrap(apiClient.get<CustomReportCatalog>('/v1/reports/custom/catalog', { project_id: projectId })),

	runQuery: (projectId: string, spec: CustomReportSpec, scope?: ReportScopeFilter) =>
		unwrap(
			apiClient.post<CustomReportResult>('/v1/reports/custom/query', {
				project_id: projectId,
				spec,
				...toScopeBody(scope),
			})
		),

	list: (projectId: string) =>
		unwrap(apiClient.get<SavedCustomReport[]>('/v1/reports/custom', { project_id: projectId })),

	create: (projectId: string, input: SaveCustomReportInput) =>
		unwrap(apiClient.post<SavedCustomReport>('/v1/reports/custom', { project_id: projectId, ...input })),

	update: (projectId: string, customReportId: string, input: SaveCustomReportInput) =>
		unwrap(
			apiClient.put<SavedCustomReport>(`/v1/reports/custom/${customReportId}`, {
				project_id: projectId,
				...input,
			})
		),

	remove: (projectId: string, customReportId: string) =>
		unwrap(
			apiClient.delete<{ custom_report_id: string }>(`/v1/reports/custom/${customReportId}`, {
				project_id: projectId,
			})
		),
};
