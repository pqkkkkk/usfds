import { useQuery } from '@tanstack/react-query';
import { ingestionApi } from '@/api/ingestionApi';
import type { IngestionRun, IngestionRunStatus } from '@/types/ingestion';

export const INGESTION_RUNS_QUERY_KEY = ['ingestion', 'runs'] as const;

export const INGESTION_RUNS_POLL_INTERVAL_MS = 5000;

const ACTIVE_RUN_STATUSES: readonly IngestionRunStatus[] = ['PENDING', 'RUNNING'];

export function hasActiveIngestionRun(runs: readonly IngestionRun[] | undefined): boolean {
	return Array.isArray(runs) && runs.some((run) => ACTIVE_RUN_STATUSES.includes(run.status));
}

export interface UseIngestionRunsOptions {
	scheduleId?: string;
	enabled?: boolean;
}

/** Ingestion run history of a project; polls while any run is PENDING / RUNNING. */
export function useIngestionRuns(projectId?: string, { scheduleId, enabled = true }: UseIngestionRunsOptions = {}) {
	const query = useQuery<IngestionRun[], Error>({
		queryKey: [...INGESTION_RUNS_QUERY_KEY, projectId, scheduleId ?? null],
		queryFn: () => ingestionApi.listRuns(projectId as string, scheduleId),
		enabled: enabled && Boolean(projectId),
		refetchInterval: (q) => (hasActiveIngestionRun(q.state.data) ? INGESTION_RUNS_POLL_INTERVAL_MS : false),
	});

	return {
		runs: query.data ?? [],
		isLoading: query.isLoading,
		isError: query.isError,
		error: query.error,
		isPolling: hasActiveIngestionRun(query.data),
		refetch: query.refetch,
	};
}
