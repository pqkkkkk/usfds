import { useCallback, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ingestionApi } from '@/api/ingestionApi';
import type {
	CreateApiKeyPayload,
	CreatedIngestionApiKey,
	IngestionApiKey,
} from '@/types/ingestion';

export const INGESTION_API_KEYS_QUERY_KEY = ['ingestion', 'api-keys'] as const;

/**
 * Push API keys of a project. The plaintext key only exists in `createdKey` (hook state, never cached
 * by react-query) until `dismissCreatedKey` is called.
 */
export function useIngestionApiKeys(projectId?: string, { enabled = true }: { enabled?: boolean } = {}) {
	const queryClient = useQueryClient();
	const [createdKey, setCreatedKey] = useState<CreatedIngestionApiKey | null>(null);

	const query = useQuery<IngestionApiKey[], Error>({
		queryKey: [...INGESTION_API_KEYS_QUERY_KEY, projectId],
		queryFn: () => ingestionApi.listApiKeys(projectId as string),
		enabled: enabled && Boolean(projectId),
	});

	const refreshKeys = () => {
		void queryClient.invalidateQueries({ queryKey: INGESTION_API_KEYS_QUERY_KEY });
	};

	const createMutation = useMutation<CreatedIngestionApiKey, Error, CreateApiKeyPayload>({
		mutationFn: (payload) => ingestionApi.createApiKey(payload),
		onSuccess: (created) => {
			setCreatedKey(created);
			refreshKeys();
		},
	});

	const revokeMutation = useMutation<IngestionApiKey, Error, string>({
		mutationFn: (keyId) => ingestionApi.revokeApiKey(projectId as string, keyId),
		onSuccess: refreshKeys,
	});

	const dismissCreatedKey = useCallback(() => setCreatedKey(null), []);

	return {
		apiKeys: query.data ?? [],
		isLoading: query.isLoading,
		isError: query.isError,
		error: query.error,
		createdKey,
		dismissCreatedKey,
		createApiKey: createMutation.mutateAsync,
		isCreating: createMutation.isPending,
		revokeApiKey: revokeMutation.mutateAsync,
		isRevoking: revokeMutation.isPending,
	};
}
