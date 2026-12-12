import { useQuery } from '@tanstack/react-query';
import { storageEnginesApi } from '@/api/storageEnginesApi';
import { useAuth } from '@/hooks/useAuth';
import type { MaintenanceStatusData } from '@/types/storageEngines';

export const MAINTENANCE_STATUS_QUERY_KEY = ['system-metadata', 'maintenance-status'] as const;

export function useMaintenanceStatus() {
	const { user, isLoading: authLoading } = useAuth();
	const enabled = !authLoading && Boolean(user);

	const query = useQuery<MaintenanceStatusData, Error>({
		queryKey: MAINTENANCE_STATUS_QUERY_KEY,
		queryFn: () => storageEnginesApi.getMaintenanceStatus(),
		enabled,
		refetchInterval: (q) => (q.state.data?.is_maintenance_active ? 3000 : 30000),
	});

	return {
		maintenance: query.data,
		isLoading: query.isLoading,
		error: query.error ?? null,
		refetch: () => {
			void query.refetch();
		},
	};
}
