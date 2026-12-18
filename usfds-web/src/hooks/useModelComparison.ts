import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { trainingApi } from '@/api/trainingApi';
import type {
	ComparableArtifactSummary,
	ComparableTrainingRunItem,
	TrainingRunResponse,
} from '@/types/model';
import type { ThresholdComparisonMode } from '@/utils/comparisonExport';

export function useModelComparison(projectId?: string) {
	const [searchParams, setSearchParams] = useSearchParams();
	const runsParam = searchParams.get('runs') || '';

	const runIds = useMemo(() => {
		const raw = runsParam
			.split(',')
			.map((id) => id.trim())
			.filter(Boolean);
		return Array.from(new Set(raw)).slice(0, 8);
	}, [runsParam]);

	const [runs, setRuns] = useState<ComparableTrainingRunItem[]>([]);
	const [sameDatasetArtifact, setSameDatasetArtifact] = useState<boolean>(true);
	const [artifactsSummary, setArtifactsSummary] = useState<
		Record<string, ComparableArtifactSummary>
	>({});
	const [availableCompletedRuns, setAvailableCompletedRuns] = useState<
		TrainingRunResponse[]
	>([]);
	const [baselineRunId, setBaselineRunId] = useState<string>('');
	const [thresholdMode, setThresholdMode] = useState<ThresholdComparisonMode>('optimal');
	const [sharedThreshold, setSharedThreshold] = useState<number>(0.5);
	const [onlyDiff, setOnlyDiff] = useState<boolean>(false);
	const [isLoading, setIsLoading] = useState<boolean>(false);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);
	const compareRequestIdRef = useRef<number>(0);

	const updateRunIds = useCallback(
		(nextIds: string[]) => {
			const deduped = Array.from(new Set(nextIds)).slice(0, 8);
			const nextParams = new URLSearchParams(searchParams);
			if (deduped.length > 0) {
				nextParams.set('runs', deduped.join(','));
			} else {
				nextParams.delete('runs');
			}
			setSearchParams(nextParams, { replace: true });
		},
		[searchParams, setSearchParams]
	);

	const addRunId = useCallback(
		(id: string) => {
			if (!id || runIds.includes(id) || runIds.length >= 8) {
				return;
			}
			updateRunIds([...runIds, id]);
		},
		[runIds, updateRunIds]
	);

	const removeRunId = useCallback(
		(id: string) => {
			updateRunIds(runIds.filter((item) => item !== id));
		},
		[runIds, updateRunIds]
	);

	useEffect(() => {
		let cancelled = false;
		if (!projectId) {
			setAvailableCompletedRuns([]);
			return () => {
				cancelled = true;
			};
		}
		trainingApi
			.listTrainingRuns({ projectId })
			.then((res) => {
				if (cancelled) {
					return;
				}
				if (res.success && res.data?.items) {
					setAvailableCompletedRuns(
						res.data.items.filter((r) => r.status === 'COMPLETED')
					);
				}
			})
			.catch(() => {
				// Non-fatal: comparison works with URL runIds even if list fails
			});
		return () => {
			cancelled = true;
		};
	}, [projectId]);

	const fetchComparison = useCallback(async () => {
		const requestId = ++compareRequestIdRef.current;
		if (!projectId || runIds.length < 2) {
			setRuns([]);
			setArtifactsSummary({});
			setSameDatasetArtifact(true);
			setErrorMsg(null);
			setIsLoading(false);
			return;
		}
		setIsLoading(true);
		setErrorMsg(null);
		try {
			const res = await trainingApi.compareTrainingRuns({
				project_id: projectId,
				run_ids: runIds,
			});
			if (requestId !== compareRequestIdRef.current) {
				return;
			}
			if (!res.success || !res.data) {
				setErrorMsg(res.error || 'Không thể tải dữ liệu so sánh mô hình.');
				setRuns([]);
				return;
			}
			setRuns(res.data.runs || []);
			setSameDatasetArtifact(res.data.same_dataset_artifact);
			setArtifactsSummary(res.data.dataset_artifacts_summary || {});
			setBaselineRunId((prev) => {
				if (prev && res.data?.runs.some((r) => r.run_id === prev)) {
					return prev;
				}
				return res.data?.runs[0]?.run_id || '';
			});
		} catch (err: unknown) {
			if (requestId !== compareRequestIdRef.current) {
				return;
			}
			const message =
				err instanceof Error ? err.message : 'Không thể tải dữ liệu so sánh mô hình.';
			setErrorMsg(message);
			setRuns([]);
		} finally {
			if (requestId === compareRequestIdRef.current) {
				setIsLoading(false);
			}
		}
	}, [projectId, runIds]);

	useEffect(() => {
		void fetchComparison();
	}, [fetchComparison]);

	return {
		runIds,
		runs,
		sameDatasetArtifact,
		artifactsSummary,
		availableCompletedRuns,
		baselineRunId,
		setBaselineRunId,
		thresholdMode,
		setThresholdMode,
		sharedThreshold,
		setSharedThreshold,
		onlyDiff,
		setOnlyDiff,
		isLoading,
		errorMsg,
		addRunId,
		removeRunId,
		updateRunIds,
		refresh: fetchComparison,
	};
}
