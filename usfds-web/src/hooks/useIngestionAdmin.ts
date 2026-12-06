import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ingestionApi } from '@/api/ingestionApi';
import { INGESTION_SOURCES_QUERY_KEY } from './useDatasetIngestionSources';
import type {
	ConnectionTestResult,
	CreateDataSourcePayload,
	DataSourceConnection,
	IngestionPolicy,
	UpdateDataSourcePayload,
	UpdateIngestionPolicyPayload,
} from '@/types/ingestion';

export const INGESTION_POLICY_QUERY_KEY = ['ingestion', 'admin', 'policy'] as const;
export const INGESTION_CONNECTIONS_QUERY_KEY = ['ingestion', 'admin', 'connections'] as const;

export interface UseIngestionAdminOptions {
	enabled?: boolean;
}

/** System admin: ingestion policy + external data source connections (secrets are write-only). */
export function useIngestionAdmin({ enabled = true }: UseIngestionAdminOptions = {}) {
	const queryClient = useQueryClient();

	const policyQuery = useQuery<IngestionPolicy, Error>({
		queryKey: INGESTION_POLICY_QUERY_KEY,
		queryFn: () => ingestionApi.getPolicy(),
		enabled,
	});

	const connectionsQuery = useQuery<DataSourceConnection[], Error>({
		queryKey: INGESTION_CONNECTIONS_QUERY_KEY,
		queryFn: () => ingestionApi.listConnections(),
		enabled,
	});

	const refreshConnections = () => {
		void queryClient.invalidateQueries({ queryKey: INGESTION_CONNECTIONS_QUERY_KEY });
		void queryClient.invalidateQueries({ queryKey: INGESTION_SOURCES_QUERY_KEY });
	};

	const updatePolicyMutation = useMutation<IngestionPolicy, Error, UpdateIngestionPolicyPayload>({
		mutationFn: (payload) => ingestionApi.updatePolicy(payload),
		onSuccess: (policy) => {
			queryClient.setQueryData(INGESTION_POLICY_QUERY_KEY, policy);
		},
	});

	const createMutation = useMutation<DataSourceConnection, Error, CreateDataSourcePayload>({
		mutationFn: (payload) => ingestionApi.createConnection(payload),
		onSuccess: refreshConnections,
	});

	const updateMutation = useMutation<
		DataSourceConnection,
		Error,
		{ connectionId: string; payload: UpdateDataSourcePayload }
	>({
		mutationFn: ({ connectionId, payload }) => ingestionApi.updateConnection(connectionId, payload),
		onSuccess: refreshConnections,
	});

	const deleteMutation = useMutation<void, Error, string>({
		mutationFn: (connectionId) => ingestionApi.deleteConnection(connectionId),
		onSuccess: refreshConnections,
	});

	const testMutation = useMutation<ConnectionTestResult, Error, string>({
		mutationFn: (connectionId) => ingestionApi.testConnection(connectionId),
	});

	return {
		policy: policyQuery.data,
		isPolicyLoading: policyQuery.isLoading,
		policyError: policyQuery.error,
		updatePolicy: updatePolicyMutation.mutateAsync,
		isUpdatingPolicy: updatePolicyMutation.isPending,
		connections: connectionsQuery.data ?? [],
		isConnectionsLoading: connectionsQuery.isLoading,
		connectionsError: connectionsQuery.error,
		createConnection: createMutation.mutateAsync,
		isCreatingConnection: createMutation.isPending,
		updateConnection: updateMutation.mutateAsync,
		isUpdatingConnection: updateMutation.isPending,
		deleteConnection: deleteMutation.mutateAsync,
		isDeletingConnection: deleteMutation.isPending,
		testConnection: testMutation.mutateAsync,
		isTestingConnection: testMutation.isPending,
		testingConnectionId: testMutation.isPending ? testMutation.variables : undefined,
	};
}
