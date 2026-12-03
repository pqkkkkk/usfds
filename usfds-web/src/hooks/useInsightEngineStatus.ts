import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { insightReportApi } from '@/api';
import type { OlapEngineStatus, OlapSyncMode, OlapSyncResult } from '@/types';

export const INSIGHT_ENGINE_STATUS_QUERY_KEY = 'insight-engine-status';

export interface UseInsightEngineStatusResult {
	status: OlapEngineStatus | undefined;
	isLoading: boolean;
	error: Error | null;
	syncEngine: (mode?: OlapSyncMode) => Promise<OlapSyncResult>;
	isSyncing: boolean;
	syncError: Error | null;
	lastSyncResult: OlapSyncResult | undefined;
	refetch: () => void;
}

export function useInsightEngineStatus(projectId: string | null | undefined): UseInsightEngineStatusResult {
	const queryClient = useQueryClient();

	const statusQuery = useQuery<OlapEngineStatus, Error>({
		queryKey: [INSIGHT_ENGINE_STATUS_QUERY_KEY, projectId],
		queryFn: () => insightReportApi.getEngineStatus(projectId!),
		enabled: Boolean(projectId),
		refetchInterval: (query) => {
			const data = query.state.data;
			if (!data || !data.requires_sync || !data.available) {
				return false;
			}
			const inFlight = (data.sync_summary.pending_jobs || 0) + (data.sync_summary.syncing_jobs || 0);
			return inFlight > 0 ? 3000 : false;
		},
	});

	const syncMutation = useMutation<OlapSyncResult, Error, OlapSyncMode>({
		mutationFn: (mode) => insightReportApi.syncEngine(projectId!, mode),
		onSuccess: async () => {
			if (!projectId) {
				return;
			}
			await Promise.all([
				queryClient.invalidateQueries({ queryKey: [INSIGHT_ENGINE_STATUS_QUERY_KEY, projectId] }),
				queryClient.invalidateQueries({ queryKey: ['insight-overview', projectId] }),
				queryClient.invalidateQueries({ queryKey: ['insight-effectiveness', projectId] }),
				queryClient.invalidateQueries({ queryKey: ['insight-patterns', projectId] }),
				queryClient.invalidateQueries({ queryKey: ['custom-report-query', projectId] }),
			]);
		},
	});

	return {
		status: statusQuery.data,
		isLoading: statusQuery.isLoading,
		error: statusQuery.error ?? null,
		syncEngine: (mode: OlapSyncMode = 'incremental') => syncMutation.mutateAsync(mode),
		isSyncing: syncMutation.isPending,
		syncError: syncMutation.error ?? null,
		lastSyncResult: syncMutation.data,
		refetch: () => {
			void statusQuery.refetch();
		},
	};
}
