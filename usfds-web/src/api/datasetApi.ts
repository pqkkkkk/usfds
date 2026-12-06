import { apiClient } from './client';
import { storageApi, type PresignedDownloadUrlResponse } from './storageApi';
import type {
  CombineDatasetsRequest,
  DatasetResponse,
  DatasetStatus,
  DatasetPurpose,
  DatasetDetailResponse,
  DatasetArtifactResponse,
  ImportDatasetRequest,
  DataMappingConfig,
  FeatureEngineeringConfig,
  ExportDatasetRequest,
  LabelFeedbackJobResponse,
  PromoteReadinessResponse,
  TrainingReadiness,
} from '../types/dataset';
import type { ApiResponse, CursorPage } from '@/types';

export const datasetApi = {
  /**
   * Lấy danh sách dataset (tùy chọn lọc theo projectId, search, includeArchived, status, limit, cursor)
   */
  listDatasets: async (
    projectId: string,
    search?: string,
    pagination?: {
      limit?: number;
      cursor?: string;
      includeArchived?: boolean;
      status?: DatasetStatus;
      purpose?: DatasetPurpose | string;
      readiness?: TrainingReadiness | string;
    }
  ): Promise<ApiResponse<CursorPage<DatasetResponse>>> => {
    return apiClient.get<CursorPage<DatasetResponse>>('/v1/datasets', {
      project_id: projectId,
      search: search,
      ...(pagination?.status ? { status: pagination.status } : {}),
      ...(pagination?.includeArchived ? { include_archived: true } : {}),
      ...(pagination?.purpose ? { purpose: pagination.purpose } : {}),
      ...(pagination?.readiness ? { readiness: pagination.readiness } : {}),
      limit: pagination?.limit,
      cursor: pagination?.cursor,
    });
  },

  /**
   * Lấy chi tiết thông tin dataset bao gồm toàn bộ artifacts và lineage graph
   */
  getDatasetDetail: async (
    datasetId: string,
    projectId: string
  ): Promise<ApiResponse<DatasetDetailResponse>> => {
    return apiClient.get<DatasetDetailResponse>(`/v1/datasets/${datasetId}`, {
      project_id: projectId,
    });
  },

  /**
   * Import tập dữ liệu thô vào hệ thống
   */
  importDataset: async (payload: ImportDatasetRequest): Promise<ApiResponse<DatasetDetailResponse>> => {
    return apiClient.post<DatasetDetailResponse>('/v1/datasets/import', payload);
  },

  /**
   * Lưu trữ dataset (chuyển sang trạng thái ARCHIVED, giữ nguyên artifacts trên storage)
   */
  archiveDataset: async (datasetId: string, projectId: string): Promise<ApiResponse<DatasetResponse>> => {
    return apiClient.post<DatasetResponse>(`/v1/datasets/${datasetId}/archive`, undefined, {
      project_id: projectId,
    });
  },

  /**
   * Khôi phục dataset đã lưu trữ về trạng thái ACTIVE
   */
  unarchiveDataset: async (datasetId: string, projectId: string): Promise<ApiResponse<DatasetResponse>> => {
    return apiClient.post<DatasetResponse>(`/v1/datasets/${datasetId}/unarchive`, undefined, {
      project_id: projectId,
    });
  },

  /**
   * Ánh xạ schema và kiểm tra chất lượng dữ liệu
   */
  mapSchema: async (
    datasetId: string,
    mappingConfig: DataMappingConfig
  ): Promise<ApiResponse<DatasetArtifactResponse>> => {
    return apiClient.post<DatasetArtifactResponse>(`/v1/datasets/${datasetId}/schema-mapping`, mappingConfig);
  },

  /**
   * Thực thi Feature Engineering & Cleansing từ artifact MAPPED
   * POST /api/v1/datasets/{dataset_id}/feature-engineering
   * Request Body: FeatureEngineeringConfig
   * Response: ApiResponse<DatasetArtifactResponse>
   */
  executeFeatureEngineering: async (
    datasetId: string,
    config: FeatureEngineeringConfig
  ): Promise<ApiResponse<DatasetArtifactResponse>> => {
    return apiClient.post<DatasetArtifactResponse>(`/v1/datasets/${datasetId}/feature-engineering`, config);
  },

  /**
   * Lấy metadata và validation report của một artifact cụ thể
   */
  getArtifact: async (
    datasetId: string,
    artifactId: string,
    projectId: string
  ): Promise<ApiResponse<DatasetArtifactResponse>> => {
    return apiClient.get<DatasetArtifactResponse>(`/v1/datasets/${datasetId}/artifacts/${artifactId}`, {
      project_id: projectId,
    });
  },

  /**
   * Xuất dataset đã chuẩn hóa ra file ZIP néns
   */
  exportDataset: async (
    datasetId: string,
    artifactId: string,
    req: ExportDatasetRequest,
    fallbackFilename: string = 'usfds_dataset_export.zip'
  ): Promise<{ success: boolean; error?: string }> => {
    try {
      const useS3Presigned = await storageApi.isS3StorageBackend();
      if (useS3Presigned) {
        const presignedRes = await apiClient.post<PresignedDownloadUrlResponse>(
          `/v1/datasets/${datasetId}/artifacts/${artifactId}/export`,
          req,
          { presigned: true }
        );
        if (!presignedRes.success || !presignedRes.data?.download_url) {
          return {
            success: false,
            error: presignedRes.error || 'Xuất dữ liệu qua URL ký trước thất bại',
          };
        }
        storageApi.triggerBrowserDownload(
          presignedRes.data.download_url,
          presignedRes.data.filename || fallbackFilename
        );
        return { success: true };
      }

      const response = await apiClient.getRawAxios().post(
        `/v1/datasets/${datasetId}/artifacts/${artifactId}/export`,
        req,
        {
          responseType: 'blob',
          headers: {
            'Content-Type': 'application/json',
          },
        }
      );

      const filename = storageApi.extractFilenameFromDisposition(
        response.headers['content-disposition'],
        fallbackFilename
      );
      const blob = new Blob([response.data], { type: 'application/zip' });
      storageApi.triggerBlobDownload(blob, filename);

      return { success: true };
    } catch (err: any) {
      return { success: false, error: err.message || 'Export failed' };
    }
  },

  listFeedbackJobs: async (
    datasetId: string,
    projectId: string,
    limit: number = 20
  ): Promise<ApiResponse<LabelFeedbackJobResponse[]>> => {
    return apiClient.get<LabelFeedbackJobResponse[]>(
      `/v1/datasets/${datasetId}/feedback-jobs`,
      { project_id: projectId, limit }
    );
  },

  triggerFeedbackSync: async (
    datasetId: string,
    projectId: string
  ): Promise<ApiResponse<LabelFeedbackJobResponse>> => {
    return apiClient.post<LabelFeedbackJobResponse>(
      `/v1/datasets/${datasetId}/feedback-sync`,
      {},
      { project_id: projectId }
    );
  },

  promoteReadiness: async (
    datasetId: string,
    projectId: string,
    reason: string
  ): Promise<ApiResponse<PromoteReadinessResponse>> => {
    return apiClient.post<PromoteReadinessResponse>(
      `/v1/datasets/${datasetId}/promote-readiness`,
      { reason },
      { project_id: projectId }
    );
  },

  combineDatasets: async (
    payload: CombineDatasetsRequest
  ): Promise<ApiResponse<DatasetDetailResponse>> => {
    return apiClient.post<DatasetDetailResponse>('/v1/datasets/combine', payload);
  },
};
