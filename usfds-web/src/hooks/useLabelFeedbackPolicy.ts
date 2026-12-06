import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { datasetApi } from '@/api/datasetApi';
import { systemMetadataApi } from '@/api/systemMetadataApi';
import { DATASET_DETAIL_QUERY_KEY } from './useDatasetDetail';
import { DATASETS_QUERY_KEY } from './useDatasetList';
import type { LabelFeedbackJobResponse, PromoteReadinessResponse } from '@/types/dataset';
import type {
	LabelFeedbackPolicyResponse,
	UpdateLabelFeedbackPolicyPayload,
} from '@/types/systemMetadata';

export const LABEL_FEEDBACK_POLICY_QUERY_KEY = ['system-metadata', 'label-feedback-policy'] as const;
export const DATASET_FEEDBACK_JOBS_QUERY_KEY = ['dataset-feedback-jobs'] as const;

export function useLabelFeedbackPolicy(enabled = true) {
	const queryClient = useQueryClient();

	const query = useQuery<LabelFeedbackPolicyResponse, Error>({
		queryKey: LABEL_FEEDBACK_POLICY_QUERY_KEY,
		queryFn: () => systemMetadataApi.getLabelFeedbackPolicy(),
		enabled,
	});

	const updateMutation = useMutation<LabelFeedbackPolicyResponse, Error, UpdateLabelFeedbackPolicyPayload>({
		mutationFn: (payload) => systemMetadataApi.updateLabelFeedbackPolicy(payload),
		onSuccess: (updated) => {
			queryClient.setQueryData(LABEL_FEEDBACK_POLICY_QUERY_KEY, updated);
			void queryClient.invalidateQueries({ queryKey: LABEL_FEEDBACK_POLICY_QUERY_KEY });
		},
	});

	return {
		policyData: query.data ?? null,
		isLoading: query.isLoading,
		isError: query.isError,
		error: query.error,
		refetch: query.refetch,
		updatePolicy: updateMutation.mutateAsync,
		isUpdating: updateMutation.isPending,
		updateError: updateMutation.error ? updateMutation.error.message : null,
	};
}

export interface UseDatasetFeedbackJobsOptions {
	datasetId?: string;
	projectId?: string;
	enabled?: boolean;
	limit?: number;
}

export function useDatasetFeedbackJobs({
	datasetId,
	projectId,
	enabled = true,
	limit = 20,
}: UseDatasetFeedbackJobsOptions) {
	const queryClient = useQueryClient();
	const hadActiveJobRef = useRef(false);

	const jobsQueryKey = [...DATASET_FEEDBACK_JOBS_QUERY_KEY, projectId, datasetId, limit] as const;

	const query = useQuery<LabelFeedbackJobResponse[], Error>({
		queryKey: jobsQueryKey,
		enabled: Boolean(enabled && datasetId && projectId),
		queryFn: async () => {
			if (!datasetId || !projectId) {
				return [];
			}
			const res = await datasetApi.listFeedbackJobs(datasetId, projectId, limit);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể tải lịch sử phản hồi nhãn');
			}
			return res.data;
		},
		refetchInterval: (q) => {
			const list = q.state.data ?? [];
			const hasActive = list.some((j) => j.status === 'PENDING' || j.status === 'RUNNING');
			return hasActive ? 3000 : false;
		},
	});

	const jobs = query.data ?? [];
	const hasActiveJob = jobs.some((j) => j.status === 'PENDING' || j.status === 'RUNNING');

	useEffect(() => {
		if (hasActiveJob) {
			hadActiveJobRef.current = true;
		} else if (hadActiveJobRef.current && datasetId && projectId) {
			hadActiveJobRef.current = false;
			void queryClient.invalidateQueries({ queryKey: [...DATASET_DETAIL_QUERY_KEY, projectId, datasetId] });
			void queryClient.invalidateQueries({ queryKey: DATASETS_QUERY_KEY });
		}
	}, [hasActiveJob, datasetId, projectId, queryClient]);

	const triggerSyncMutation = useMutation<LabelFeedbackJobResponse, Error, void>({
		mutationFn: async () => {
			if (!datasetId || !projectId) {
				throw new Error('Thiếu mã dự án hoặc mã tập dữ liệu');
			}
			const res = await datasetApi.triggerFeedbackSync(datasetId, projectId);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể kích hoạt đồng bộ nhãn');
			}
			return res.data;
		},
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: [...DATASET_FEEDBACK_JOBS_QUERY_KEY, projectId, datasetId] });
			void queryClient.invalidateQueries({ queryKey: [...DATASET_DETAIL_QUERY_KEY, projectId, datasetId] });
			void queryClient.invalidateQueries({ queryKey: DATASETS_QUERY_KEY });
		},
	});

	const promoteMutation = useMutation<PromoteReadinessResponse, Error, string>({
		mutationFn: async (reason) => {
			if (!datasetId || !projectId) {
				throw new Error('Thiếu mã dự án hoặc mã tập dữ liệu');
			}
			const res = await datasetApi.promoteReadiness(datasetId, projectId, reason);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể mở khóa sẵn sàng huấn luyện');
			}
			return res.data;
		},
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: [...DATASET_FEEDBACK_JOBS_QUERY_KEY, projectId, datasetId] });
			void queryClient.invalidateQueries({ queryKey: [...DATASET_DETAIL_QUERY_KEY, projectId, datasetId] });
			void queryClient.invalidateQueries({ queryKey: DATASETS_QUERY_KEY });
		},
	});

	return {
		jobs,
		latestJob: jobs[0] ?? null,
		hasActiveJob,
		isLoading: query.isLoading,
		isError: query.isError,
		error: query.error ? query.error.message : null,
		refetch: query.refetch,
		triggerSync: triggerSyncMutation.mutateAsync,
		isTriggeringSync: triggerSyncMutation.isPending,
		triggerSyncError: triggerSyncMutation.error ? triggerSyncMutation.error.message : null,
		promoteReadiness: promoteMutation.mutateAsync,
		isPromoting: promoteMutation.isPending,
		promoteError: promoteMutation.error ? promoteMutation.error.message : null,
	};
}
