import { useState, useMemo, useCallback } from 'react';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { datasetApi } from '../api/datasetApi';
import { PROJECTS_QUERY_KEY } from './useProjects';
import type { CombineDatasetsRequest, DatasetDetailResponse } from '../types/dataset';

export type StageFilterTab = 'all' | 'raw' | 'mapped' | 'ready';
export type PurposeFilterTab = 'all' | 'TRAINING' | 'INFERENCE';
export type ReadinessFilterTab = 'all' | 'READY' | 'PENDING_LABELS';
export const DATASETS_QUERY_KEY = ['datasets'] as const;

export function useDatasetList(projectId?: string) {
  const queryClient = useQueryClient();
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedStageTab, setSelectedStageTab] = useState<StageFilterTab>('all');
  const [purposeFilter, setPurposeFilter] = useState<PurposeFilterTab>('all');
  const [readinessFilter, setReadinessFilter] = useState<ReadinessFilterTab>('all');
  const [includeArchived, setIncludeArchived] = useState(false);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  const {
    data: datasetPages,
    isLoading,
    isFetching,
    error,
    refetch,
    hasNextPage = false,
    isFetchingNextPage,
    fetchNextPage,
  } = useInfiniteQuery({
    queryKey: [...DATASETS_QUERY_KEY, projectId, includeArchived, purposeFilter, readinessFilter],
    enabled: Boolean(projectId),
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) => {
      if (!projectId) return { items: [], nextCursor: null };
      const res = await datasetApi.listDatasets(projectId, undefined, {
        cursor: pageParam,
        includeArchived: includeArchived || undefined,
        purpose: purposeFilter !== 'all' ? purposeFilter : undefined,
        readiness: readinessFilter !== 'all' ? readinessFilter : undefined,
      });
      if (!res.success) {
        throw new Error(res.error || 'Không tải được danh sách tập dữ liệu');
      }
      return res.data ?? { items: [], nextCursor: null };
    },
    getNextPageParam: (lastPage) => lastPage.nextCursor ?? undefined,
  });

  const datasets = useMemo(
    () => datasetPages?.pages.flatMap((page) => page.items) ?? [],
    [datasetPages]
  );

  // 2. TanStack Mutations for archiving / unarchiving / combining dataset
  const archiveMutation = useMutation({
    mutationFn: async (id: string) => {
      if (!projectId) {
        throw new Error('Thiếu mã dự án');
      }
      const res = await datasetApi.archiveDataset(id, projectId);
      if (!res.success || !res.data) {
        throw new Error(res.error || 'Lưu trữ tập dữ liệu thất bại');
      }
      return res.data;
    },
    onSuccess: (archived) => {
      setSelectedIds(prev => prev.filter(x => x !== archived.dataset_id));
      queryClient.invalidateQueries({ queryKey: DATASETS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: PROJECTS_QUERY_KEY });
    },
  });

  const unarchiveMutation = useMutation({
    mutationFn: async (id: string) => {
      if (!projectId) {
        throw new Error('Thiếu mã dự án');
      }
      const res = await datasetApi.unarchiveDataset(id, projectId);
      if (!res.success || !res.data) {
        throw new Error(res.error || 'Khôi phục tập dữ liệu thất bại');
      }
      return res.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: DATASETS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: PROJECTS_QUERY_KEY });
    },
  });

  const combineMutation = useMutation<DatasetDetailResponse, Error, CombineDatasetsRequest>({
    mutationFn: async (payload) => {
      const res = await datasetApi.combineDatasets(payload);
      if (!res.success || !res.data) {
        throw new Error(res.error || 'Gộp tập dữ liệu thất bại');
      }
      return res.data;
    },
    onSuccess: () => {
      setSelectedIds([]);
      queryClient.invalidateQueries({ queryKey: DATASETS_QUERY_KEY });
      queryClient.invalidateQueries({ queryKey: PROJECTS_QUERY_KEY });
    },
  });

  // Aggregate KPI metrics
  const metrics = useMemo(() => {
    const totalDatasetsCount = datasets.length;
    const readyDatasetsCount = datasets.filter(
      d => d.latest_stage === 'PRE_PROCESSED' || d.latest_stage === 'FEATURE_ENGINEERED'
    ).length;
    const mappedCount = datasets.filter(d => d.latest_stage === 'MAPPED').length;
    const rawCount = datasets.filter(d => (d.latest_stage || 'RAW') === 'RAW').length;
    const inferenceCount = datasets.filter(d => (d.dataset_purpose || 'TRAINING') === 'INFERENCE').length;
    const pendingLabelsCount = datasets.filter(d => d.training_readiness === 'PENDING_LABELS').length;
    const totalArtifactsCount = datasets.reduce((sum, d) => sum + (d.artifacts_count || 1), 0);
    const scoredDatasets = datasets.filter(
      (d): d is typeof d & { quality_score: number } =>
        typeof d.quality_score === 'number' && !Number.isNaN(d.quality_score)
    );
    const scoredDatasetsCount = scoredDatasets.length;
    const avgQualityScore =
      scoredDatasetsCount > 0
        ? scoredDatasets.reduce((sum, d) => sum + d.quality_score, 0) / scoredDatasetsCount
        : null;

    return {
      totalDatasetsCount,
      readyDatasetsCount,
      mappedCount,
      rawCount,
      inferenceCount,
      pendingLabelsCount,
      totalArtifactsCount,
      scoredDatasetsCount,
      avgQualityScore,
    };
  }, [datasets]);

  // Filter datasets by search query, stage tab, purpose, and readiness
  const filteredDatasets = useMemo(() => {
    return datasets.filter((d) => {
      // 1. Search filter
      const matchSearch =
        d.dataset_name.toLowerCase().includes(searchQuery.toLowerCase()) ||
        (d.display_name && d.display_name.toLowerCase().includes(searchQuery.toLowerCase())) ||
        (d.description && d.description.toLowerCase().includes(searchQuery.toLowerCase())) ||
        d.dataset_id.toLowerCase().includes(searchQuery.toLowerCase());
      if (!matchSearch) return false;

      // 2. Purpose filter
      const purpose = d.dataset_purpose || 'TRAINING';
      if (purposeFilter !== 'all' && purpose !== purposeFilter) return false;

      // 3. Readiness filter
      const readiness = d.training_readiness || 'READY';
      if (readinessFilter !== 'all' && readiness !== readinessFilter) return false;

      // 4. Stage filter tab
      const stage = d.latest_stage || 'RAW';
      if (selectedStageTab === 'raw') return stage === 'RAW';
      if (selectedStageTab === 'mapped') return stage === 'MAPPED';
      if (selectedStageTab === 'ready') {
        return stage === 'PRE_PROCESSED' || stage === 'FEATURE_ENGINEERED';
      }
      return true;
    });
  }, [datasets, searchQuery, purposeFilter, readinessFilter, selectedStageTab]);

  // Checkbox selection
  const toggleSelectRow = useCallback((id: string) => {
    setSelectedIds(prev =>
      prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]
    );
  }, []);

  const toggleSelectAll = useCallback(() => {
    if (selectedIds.length === filteredDatasets.length && filteredDatasets.length > 0) {
      setSelectedIds([]);
    } else {
      setSelectedIds(filteredDatasets.map(d => d.dataset_id));
    }
  }, [selectedIds.length, filteredDatasets]);

  const clearSelection = useCallback(() => {
    setSelectedIds([]);
  }, []);

  const isAllSelected = filteredDatasets.length > 0 && selectedIds.length === filteredDatasets.length;

  // Archive / unarchive single dataset
  const archiveDataset = useCallback(async (id: string) => {
    return archiveMutation.mutateAsync(id);
  }, [archiveMutation]);

  const unarchiveDataset = useCallback(async (id: string) => {
    return unarchiveMutation.mutateAsync(id);
  }, [unarchiveMutation]);

  const combineDatasets = useCallback(async (payload: CombineDatasetsRequest) => {
    return combineMutation.mutateAsync(payload);
  }, [combineMutation]);

  return {
    datasets: filteredDatasets,
    rawDatasets: datasets,
    isLoading: isLoading || isFetching,
    isArchiving: archiveMutation.isPending || unarchiveMutation.isPending,
    isCombining: combineMutation.isPending,
    error: error ? (error as Error).message : null,
    searchQuery,
    setSearchQuery,
    selectedStageTab,
    setSelectedStageTab,
    purposeFilter,
    setPurposeFilter,
    readinessFilter,
    setReadinessFilter,
    includeArchived,
    setIncludeArchived,
    selectedIds,
    isAllSelected,
    metrics,
    toggleSelectRow,
    toggleSelectAll,
    clearSelection,
    archiveDataset,
    unarchiveDataset,
    combineDatasets,
    refetch,
    hasNextPage,
    isFetchingNextPage,
    fetchNextPage,
  };
}

export default useDatasetList;
