import { useCallback, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ingestionApi } from '@/api/ingestionApi';
import { INGESTION_RUNS_QUERY_KEY } from './useIngestionRuns';
import type {
	ConnectorType,
	DataSourceConnection,
	IngestionRun,
	PullPayload,
	ResourceSpec,
	SourcePreview,
	SourceResource,
	WatermarkType,
} from '@/types/ingestion';

export const INGESTION_SOURCES_QUERY_KEY = ['ingestion', 'sources'] as const;

export const PREVIEW_MAX_ROWS = 50;
export const PREVIEW_DEFAULT_ROWS = 20;

/** Resource -> `resource_spec` expected by the connector (SQL: table; S3: prefix or object key). */
export function buildResourceSpec(connectorType: ConnectorType, resource: SourceResource): ResourceSpec {
	if (connectorType === 'sql_database') {
		return { table: resource.name };
	}
	return resource.kind === 'prefix' ? { prefix: resource.name } : { key: resource.name };
}

export interface PullFormState {
	datasetName: string;
	displayName: string;
	description: string;
	containsPii: boolean;
	dataClassification: string;
	useWatermark: boolean;
	watermarkColumn: string;
	watermarkType: WatermarkType;
	watermarkFrom: string;
	autoDetect: boolean;
}

const INITIAL_FORM: PullFormState = {
	datasetName: '',
	displayName: '',
	description: '',
	containsPii: false,
	dataClassification: 'CONFIDENTIAL',
	useWatermark: false,
	watermarkColumn: '',
	watermarkType: 'TIMESTAMP',
	watermarkFrom: '',
	autoDetect: false,
};

export interface UseDatasetIngestionSourcesOptions {
	projectId?: string;
	/** Restrict the picker to one connector type; omit to list every connection (type derived from the selection). */
	connectorType?: ConnectorType;
	enabled?: boolean;
	onPullAccepted?: (run: IngestionRun) => void;
}

/** Browse a project's data source connections, preview a resource and trigger an ad-hoc pull. */
export function useDatasetIngestionSources({
	projectId,
	connectorType: connectorTypeFilter,
	enabled = true,
	onPullAccepted,
}: UseDatasetIngestionSourcesOptions) {
	const queryClient = useQueryClient();
	const [connectionId, setConnectionIdState] = useState('');
	const [nameFilter, setNameFilter] = useState('');
	const [resource, setResource] = useState<SourceResource | null>(null);
	const [previewLimit, setPreviewLimit] = useState(PREVIEW_DEFAULT_ROWS);
	const [form, setForm] = useState<PullFormState>(INITIAL_FORM);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	const sourcesQuery = useQuery<DataSourceConnection[], Error>({
		queryKey: [...INGESTION_SOURCES_QUERY_KEY, projectId],
		queryFn: () => ingestionApi.listSources(projectId as string),
		enabled: enabled && Boolean(projectId),
	});

	const sources = useMemo(
		() => (sourcesQuery.data ?? []).filter((c) => !connectorTypeFilter || c.connector_type === connectorTypeFilter),
		[sourcesQuery.data, connectorTypeFilter]
	);
	const selectedConnection = sources.find((c) => c.connection_id === connectionId);
	const connectorType: ConnectorType = (connectorTypeFilter ?? selectedConnection?.connector_type) === 'external_s3'
		? 'external_s3'
		: 'sql_database';

	const resourcesQuery = useQuery<SourceResource[], Error>({
		queryKey: [...INGESTION_SOURCES_QUERY_KEY, projectId, connectionId, 'resources', nameFilter],
		queryFn: () => ingestionApi.listResources(projectId as string, connectionId, nameFilter.trim() || undefined),
		enabled: enabled && Boolean(projectId) && Boolean(connectionId),
		retry: false,
	});

	const previewMutation = useMutation<SourcePreview, Error, void>({
		mutationFn: () => {
			if (!projectId || !connectionId || !resource) {
				throw new Error('Vui lòng chọn kết nối và bảng / đối tượng cần xem trước.');
			}
			return ingestionApi.previewResource(projectId, connectionId, buildResourceSpec(connectorType, resource), previewLimit);
		},
	});

	const pullMutation = useMutation<IngestionRun, Error, PullPayload>({
		mutationFn: (payload) => ingestionApi.pull(payload),
		onSuccess: (run) => {
			void queryClient.invalidateQueries({ queryKey: INGESTION_RUNS_QUERY_KEY });
			onPullAccepted?.(run);
		},
	});

	const setConnectionId = useCallback((id: string) => {
		setConnectionIdState(id);
		setResource(null);
		setNameFilter('');
		previewMutation.reset();
		setErrorMsg(null);
	}, [previewMutation]);

	const selectResource = useCallback((next: SourceResource | null) => {
		setResource(next);
		previewMutation.reset();
		setErrorMsg(null);
	}, [previewMutation]);

	const updateForm = useCallback((patch: Partial<PullFormState>) => {
		setForm((prev) => ({ ...prev, ...patch }));
	}, []);

	const loadPreview = useCallback(async () => {
		setErrorMsg(null);
		try {
			await previewMutation.mutateAsync();
		} catch (err) {
			setErrorMsg(err instanceof Error ? err.message : 'Không thể xem trước dữ liệu nguồn.');
		}
	}, [previewMutation]);

	const submitPull = useCallback(async () => {
		if (!projectId || !connectionId || !resource) {
			setErrorMsg('Vui lòng chọn kết nối và bảng / đối tượng cần kéo dữ liệu.');
			return undefined;
		}
		const isSql = connectorType === 'sql_database';
		if (form.useWatermark && isSql && !form.watermarkColumn.trim()) {
			setErrorMsg('Vui lòng nhập cột watermark.');
			return undefined;
		}
		setErrorMsg(null);
		const payload: PullPayload = {
			project_id: projectId,
			connection_id: connectionId,
			resource_spec: buildResourceSpec(connectorType, resource),
			dataset_name: form.datasetName.trim() || undefined,
			display_name: form.displayName.trim() || undefined,
			description: form.description.trim() || undefined,
			contains_pii: form.containsPii,
			data_classification: form.dataClassification,
			auto_detect: form.autoDetect,
			...(form.useWatermark
				? {
					watermark_type: isSql ? form.watermarkType : ('S3_LAST_MODIFIED' as WatermarkType),
					watermark_column: isSql ? form.watermarkColumn.trim() : undefined,
					watermark_from: form.watermarkFrom.trim() || undefined,
				}
				: {}),
		};
		try {
			return await pullMutation.mutateAsync(payload);
		} catch (err) {
			setErrorMsg(err instanceof Error ? err.message : 'Không thể tạo lượt nạp dữ liệu.');
			return undefined;
		}
	}, [projectId, connectionId, resource, connectorType, form, pullMutation]);

	return {
		sources,
		connectorType,
		isSourcesLoading: sourcesQuery.isLoading,
		sourcesError: sourcesQuery.error,
		connectionId,
		setConnectionId,
		nameFilter,
		setNameFilter,
		resources: resourcesQuery.data ?? [],
		isResourcesLoading: resourcesQuery.isFetching,
		resourcesError: resourcesQuery.error,
		resource,
		selectResource,
		previewLimit,
		setPreviewLimit,
		preview: previewMutation.data,
		isPreviewing: previewMutation.isPending,
		loadPreview,
		form,
		updateForm,
		isPulling: pullMutation.isPending,
		errorMsg,
		submitPull,
	};
}
