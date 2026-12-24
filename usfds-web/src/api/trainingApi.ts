import { apiClient } from './client';
import type { ApiResponse, CursorPage } from '@/types';
import type {
	ActivateModelVersionRequest,
	ArtifactColumnsResponse,
	CompareTrainingRunsRequest,
	CompareTrainingRunsResponse,
	ComputeTargetsResponse,
	ModelLineageGraph,
	ModelPluginManifest,
	ModelResponse,
	ModelStatus,
	ModelVersionResponse,
	ModelVersionStatus,
	RegisterPluggedModelRequest,
	StartTrainingRunRequest,
	TrainingRunResponse,
} from '../types/model';

export const trainingApi = {
	listModels: async (
		projectId: string,
		pagination?: { limit?: number; cursor?: string; includeArchived?: boolean; status?: ModelStatus }
	): Promise<ApiResponse<CursorPage<ModelResponse>>> => {
		return apiClient.get<CursorPage<ModelResponse>>('/v1/training/models', {
			project_id: projectId,
			...(pagination?.status ? { status: pagination.status } : {}),
			...(pagination?.includeArchived ? { include_archived: true } : {}),
			limit: pagination?.limit,
			cursor: pagination?.cursor,
		});
	},

	archiveModel: async (modelId: string, projectId: string): Promise<ApiResponse<ModelResponse>> => {
		return apiClient.post<ModelResponse>(`/v1/training/models/${modelId}/archive`, undefined, {
			project_id: projectId,
		});
	},

	unarchiveModel: async (modelId: string, projectId: string): Promise<ApiResponse<ModelResponse>> => {
		return apiClient.post<ModelResponse>(`/v1/training/models/${modelId}/unarchive`, undefined, {
			project_id: projectId,
		});
	},

	getModel: async (modelId: string, projectId: string): Promise<ApiResponse<ModelResponse>> => {
		return apiClient.get<ModelResponse>(`/v1/training/models/${modelId}`, {
			project_id: projectId,
		});
	},

	registerPluggedModel: async (
		payload: RegisterPluggedModelRequest
	): Promise<ApiResponse<ModelResponse>> => {
		return apiClient.post<ModelResponse>(
			'/v1/training/models/plugins',
			payload,
			undefined,
			{ timeout: 120000 }
		);
	},

	uploadPluggedModelZip: async (params: {
		file: File;
		projectId?: string;
		userId?: string;
		manifestOverride?: ModelPluginManifest;
	}): Promise<ApiResponse<ModelResponse>> => {
		const formData = new FormData();
		formData.append('file', params.file);
		if (params.projectId) {
			formData.append('project_id', params.projectId);
		}
		if (params.userId) {
			formData.append('user_id', params.userId);
		}
		if (params.manifestOverride) {
			formData.append('manifest_override_json', JSON.stringify(params.manifestOverride));
		}

		return apiClient.post<ModelResponse>(
			'/v1/training/models/plugins/upload',
			formData,
			undefined,
			{
				timeout: 120000,
				headers: {
					'Content-Type': 'multipart/form-data',
				},
			}
		);
	},

	listModelVersions: async (
		modelId: string,
		projectId: string,
		pagination?: { limit?: number; cursor?: string; includeArchived?: boolean; status?: ModelVersionStatus }
	): Promise<ApiResponse<CursorPage<ModelVersionResponse>>> => {
		return apiClient.get<CursorPage<ModelVersionResponse>>(
			`/v1/training/models/${modelId}/versions`,
			{
				project_id: projectId,
				...(pagination?.status ? { status: pagination.status } : {}),
				...(pagination?.includeArchived ? { include_archived: true } : {}),
				limit: pagination?.limit,
				cursor: pagination?.cursor,
			}
		);
	},

	archiveModelVersion: async (
		modelId: string,
		versionId: string,
		projectId: string
	): Promise<ApiResponse<ModelVersionResponse>> => {
		return apiClient.post<ModelVersionResponse>(
			`/v1/training/models/${modelId}/versions/${versionId}/archive`,
			undefined,
			{ project_id: projectId }
		);
	},

	unarchiveModelVersion: async (
		modelId: string,
		versionId: string,
		projectId: string
	): Promise<ApiResponse<ModelVersionResponse>> => {
		return apiClient.post<ModelVersionResponse>(
			`/v1/training/models/${modelId}/versions/${versionId}/unarchive`,
			undefined,
			{ project_id: projectId }
		);
	},

	getModelVersion: async (
		versionId: string,
		projectId: string
	): Promise<ApiResponse<ModelVersionResponse>> => {
		return apiClient.get<ModelVersionResponse>(`/v1/training/versions/${versionId}`, {
			project_id: projectId,
		});
	},

	activateModelVersion: async (
		versionId: string,
		payload?: ActivateModelVersionRequest
	): Promise<ApiResponse<ModelVersionResponse>> => {
		return apiClient.post<ModelVersionResponse>(
			`/v1/training/versions/${versionId}/activate`,
			payload || {}
		);
	},

	startTrainingRun: async (
		payload: StartTrainingRunRequest
	): Promise<ApiResponse<TrainingRunResponse>> => {
		return apiClient.post<TrainingRunResponse>(
			'/v1/training/runs',
			payload,
			undefined,
			{ timeout: 180000 }
		);
	},

	listTrainingRuns: async (params: {
		projectId: string;
		modelId?: string;
		limit?: number;
		cursor?: string;
	}): Promise<ApiResponse<CursorPage<TrainingRunResponse>>> => {
		return apiClient.get<CursorPage<TrainingRunResponse>>('/v1/training/runs', {
			model_id: params.modelId,
			project_id: params.projectId,
			limit: params.limit,
			cursor: params.cursor,
		});
	},

	getTrainingRun: async (
		runId: string,
		projectId: string
	): Promise<ApiResponse<TrainingRunResponse>> => {
		return apiClient.get<TrainingRunResponse>(`/v1/training/runs/${runId}`, {
			project_id: projectId,
		});
	},

	getModelVersionLineage: async (
		versionId: string,
		projectId: string
	): Promise<ApiResponse<ModelLineageGraph>> => {
		return apiClient.get<ModelLineageGraph>(`/v1/training/versions/${versionId}/lineage`, {
			project_id: projectId,
		});
	},

	getTrainingRunLineage: async (
		runId: string,
		projectId: string
	): Promise<ApiResponse<ModelLineageGraph>> => {
		return apiClient.get<ModelLineageGraph>(`/v1/training/runs/${runId}/lineage`, {
			project_id: projectId,
		});
	},

	getComputeTargets: async (params: {
		projectId: string;
		modelId?: string;
		datasetArtifactId?: string;
	}): Promise<ApiResponse<ComputeTargetsResponse>> => {
		return apiClient.get<ComputeTargetsResponse>('/v1/training/compute-targets', {
			project_id: params.projectId,
			model_id: params.modelId,
			dataset_artifact_id: params.datasetArtifactId,
		});
	},

	getArtifactColumns: async (
		artifactId: string,
		projectId: string
	): Promise<ApiResponse<ArtifactColumnsResponse>> => {
		return apiClient.get<ArtifactColumnsResponse>(
			`/v1/training/artifacts/${artifactId}/columns`,
			{ project_id: projectId }
		);
	},

	compareTrainingRuns: async (
		payload: CompareTrainingRunsRequest
	): Promise<ApiResponse<CompareTrainingRunsResponse>> => {
		return apiClient.post<CompareTrainingRunsResponse>(
			'/v1/training/runs/compare',
			payload
		);
	},
};
