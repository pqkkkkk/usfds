import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { storageEnginesApi } from '@/api/storageEnginesApi';
import { MAINTENANCE_STATUS_QUERY_KEY } from './useMaintenanceStatus';
import type {
	MaintenanceStatusData,
	StartStorageMigrationPayload,
	StorageEngineTestResult,
	StorageEnginesConfigData,
	TestStorageEngineConnectionPayload,
	UpdateStorageEngineConfigPayload,
} from '@/types/storageEngines';

export const STORAGE_ENGINES_CONFIG_QUERY_KEY = ['system-metadata', 'storage-engines', 'config'] as const;

export function useStorageEnginesAdmin(enabled = true) {
	const queryClient = useQueryClient();

	const configQuery = useQuery<StorageEnginesConfigData, Error>({
		queryKey: STORAGE_ENGINES_CONFIG_QUERY_KEY,
		queryFn: () => storageEnginesApi.getConfig(false),
		enabled,
		refetchInterval: (q) => (q.state.data?.maintenance?.is_maintenance_active ? 3000 : false),
	});

	const invalidateAll = async () => {
		await Promise.all([
			queryClient.invalidateQueries({ queryKey: STORAGE_ENGINES_CONFIG_QUERY_KEY }),
			queryClient.invalidateQueries({ queryKey: MAINTENANCE_STATUS_QUERY_KEY }),
		]);
	};

	const updateConfigMutation = useMutation<StorageEnginesConfigData, Error, UpdateStorageEngineConfigPayload>({
		mutationFn: (payload) => storageEnginesApi.updateConfig(payload),
		onSuccess: async (updated) => {
			queryClient.setQueryData(STORAGE_ENGINES_CONFIG_QUERY_KEY, updated);
			await queryClient.invalidateQueries({ queryKey: MAINTENANCE_STATUS_QUERY_KEY });
		},
	});

	const testConnectionMutation = useMutation<StorageEngineTestResult, Error, TestStorageEngineConnectionPayload>({
		mutationFn: (payload) => storageEnginesApi.testConnection(payload),
	});

	const startMigrationMutation = useMutation<MaintenanceStatusData, Error, StartStorageMigrationPayload>({
		mutationFn: (payload) => storageEnginesApi.startMigration(payload),
		onSuccess: async (mState) => {
			queryClient.setQueryData(MAINTENANCE_STATUS_QUERY_KEY, mState);
			await invalidateAll();
		},
	});

	const retryMutation = useMutation<MaintenanceStatusData, Error, void>({
		mutationFn: () => storageEnginesApi.retryMigration(),
		onSuccess: async (mState) => {
			queryClient.setQueryData(MAINTENANCE_STATUS_QUERY_KEY, mState);
			await invalidateAll();
		},
	});

	const cancelMutation = useMutation<MaintenanceStatusData, Error, void>({
		mutationFn: () => storageEnginesApi.cancelMigration(),
		onSuccess: async (mState) => {
			queryClient.setQueryData(MAINTENANCE_STATUS_QUERY_KEY, mState);
			await invalidateAll();
		},
	});

	return {
		config: configQuery.data,
		isLoading: configQuery.isLoading,
		isFetching: configQuery.isFetching,
		loadError: configQuery.error ?? null,
		refetchConfig: (checkAvailability = false) =>
			checkAvailability
				? storageEnginesApi.getConfig(true).then((fresh) => {
						queryClient.setQueryData(STORAGE_ENGINES_CONFIG_QUERY_KEY, fresh);
						return fresh;
					})
				: configQuery.refetch(),
		updateConfig: updateConfigMutation.mutateAsync,
		isUpdatingConfig: updateConfigMutation.isPending,
		testConnection: testConnectionMutation.mutateAsync,
		isTestingConnection: testConnectionMutation.isPending,
		startMigration: startMigrationMutation.mutateAsync,
		isStartingMigration: startMigrationMutation.isPending,
		retryMigration: retryMutation.mutateAsync,
		isRetryingMigration: retryMutation.isPending,
		cancelMigration: cancelMutation.mutateAsync,
		isCancellingMigration: cancelMutation.isPending,
	};
}
