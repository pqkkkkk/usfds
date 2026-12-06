import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ingestionApi } from '@/api/ingestionApi';
import { INGESTION_RUNS_QUERY_KEY } from './useIngestionRuns';
import { INGESTION_POLICY_QUERY_KEY } from './useIngestionAdmin';
import type {
	CreateSchedulePayload,
	IngestionPolicy,
	IngestionRun,
	IngestionSchedule,
	UpdateSchedulePayload,
} from '@/types/ingestion';

export const INGESTION_SCHEDULES_QUERY_KEY = ['ingestion', 'schedules'] as const;

export const DEFAULT_SCHEDULE_INTERVAL_MINUTES = 60;

export interface UseIngestionSchedulesOptions {
	enabled?: boolean;
	/** Policy (min / default interval) is system-admin only; other users rely on backend validation. */
	loadPolicy?: boolean;
}

/** Auto-Pull schedules of a project: create, enable / disable, run now, delete. */
export function useIngestionSchedules(projectId?: string, { enabled = true, loadPolicy = false }: UseIngestionSchedulesOptions = {}) {
	const queryClient = useQueryClient();
	const scheduleKey = [...INGESTION_SCHEDULES_QUERY_KEY, projectId];

	const query = useQuery<IngestionSchedule[], Error>({
		queryKey: scheduleKey,
		queryFn: () => ingestionApi.listSchedules(projectId as string),
		enabled: enabled && Boolean(projectId),
	});

	const policyQuery = useQuery<IngestionPolicy, Error>({
		queryKey: INGESTION_POLICY_QUERY_KEY,
		queryFn: () => ingestionApi.getPolicy(),
		enabled: loadPolicy,
		retry: false,
	});

	const refreshSchedules = () => {
		void queryClient.invalidateQueries({ queryKey: INGESTION_SCHEDULES_QUERY_KEY });
	};

	const createMutation = useMutation<IngestionSchedule, Error, CreateSchedulePayload>({
		mutationFn: (payload) => ingestionApi.createSchedule(payload),
		onSuccess: refreshSchedules,
	});

	const updateMutation = useMutation<
		IngestionSchedule,
		Error,
		{ scheduleId: string; payload: UpdateSchedulePayload }
	>({
		mutationFn: ({ scheduleId, payload }) => ingestionApi.updateSchedule(projectId as string, scheduleId, payload),
		onSuccess: refreshSchedules,
	});

	const deleteMutation = useMutation<void, Error, string>({
		mutationFn: (scheduleId) => ingestionApi.deleteSchedule(projectId as string, scheduleId),
		onSuccess: refreshSchedules,
	});

	const triggerMutation = useMutation<IngestionRun, Error, string>({
		mutationFn: (scheduleId) => ingestionApi.triggerSchedule(projectId as string, scheduleId),
		onSuccess: () => {
			void queryClient.invalidateQueries({ queryKey: INGESTION_RUNS_QUERY_KEY });
			refreshSchedules();
		},
	});

	return {
		schedules: query.data ?? [],
		minIntervalMinutes: policyQuery.data?.min_interval_minutes ?? 1,
		defaultIntervalMinutes: policyQuery.data?.default_interval_minutes ?? DEFAULT_SCHEDULE_INTERVAL_MINUTES,
		isLoading: query.isLoading,
		isError: query.isError,
		error: query.error,
		createSchedule: createMutation.mutateAsync,
		isCreating: createMutation.isPending,
		setScheduleEnabled: (scheduleId: string, isEnabled: boolean) =>
			updateMutation.mutateAsync({ scheduleId, payload: { is_enabled: isEnabled } }),
		isUpdating: updateMutation.isPending,
		deleteSchedule: deleteMutation.mutateAsync,
		isDeleting: deleteMutation.isPending,
		runScheduleNow: triggerMutation.mutateAsync,
		isTriggering: triggerMutation.isPending,
	};
}
