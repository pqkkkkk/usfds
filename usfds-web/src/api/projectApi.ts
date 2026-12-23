import { apiClient } from './client';
import type { ApiResponse, CursorPage } from '@/types';
import type { DecisionPolicyConfig } from '../types/detection';
import type {
	CreateProjectRequest,
	ProjectResponse,
	ProjectStatus,
	UpdateProjectRequest,
} from '../types/project';

export const projectApi = {
	listProjects: async (params?: {
		userId?: string;
		status?: ProjectStatus;
		search?: string;
		includeArchived?: boolean;
		limit?: number;
		cursor?: string;
	}): Promise<ApiResponse<CursorPage<ProjectResponse>>> => {
		return apiClient.get<CursorPage<ProjectResponse>>('/v1/projects', {
			user_id: params?.userId,
			status: params?.status,
			search: params?.search,
			...(params?.includeArchived ? { include_archived: true } : {}),
			limit: params?.limit,
			cursor: params?.cursor,
		});
	},

	getProject: async (projectId: string): Promise<ApiResponse<ProjectResponse>> => {
		return apiClient.get<ProjectResponse>(`/v1/projects/${projectId}`);
	},

	createProject: async (payload: CreateProjectRequest): Promise<ApiResponse<ProjectResponse>> => {
		return apiClient.post<ProjectResponse>('/v1/projects', payload);
	},

	updateProject: async (
		projectId: string,
		payload: UpdateProjectRequest
	): Promise<ApiResponse<ProjectResponse>> => {
		return apiClient.patch<ProjectResponse>(`/v1/projects/${projectId}`, payload);
	},

	resetProjectSchema: async (projectId: string): Promise<ApiResponse<ProjectResponse>> => {
		return apiClient.post<ProjectResponse>(`/v1/projects/${projectId}/schema/reset`);
	},

	archiveProject: async (projectId: string): Promise<ApiResponse<ProjectResponse>> => {
		return apiClient.post<ProjectResponse>(`/v1/projects/${projectId}/archive`);
	},

	unarchiveProject: async (projectId: string): Promise<ApiResponse<ProjectResponse>> => {
		return apiClient.post<ProjectResponse>(`/v1/projects/${projectId}/unarchive`);
	},

	getDecisionPolicy: async (projectId: string): Promise<ApiResponse<DecisionPolicyConfig>> => {
		return apiClient.get<DecisionPolicyConfig>(`/v1/projects/${projectId}/decision-policy`);
	},

	updateDecisionPolicy: async (
		projectId: string,
		policy: DecisionPolicyConfig
	): Promise<ApiResponse<DecisionPolicyConfig>> => {
		return apiClient.put<DecisionPolicyConfig>(
			`/v1/projects/${projectId}/decision-policy`,
			policy
		);
	},
};
