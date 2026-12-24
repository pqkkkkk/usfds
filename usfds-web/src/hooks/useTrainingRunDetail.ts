import { useCallback, useEffect, useRef, useState } from 'react';
import { trainingApi } from '@/api/trainingApi';
import type {
	ModelResponse,
	ModelVersionResponse,
	TrainingRunResponse,
} from '@/types/model';

export interface UseTrainingRunDetailOptions {
	runId?: string;
	projectId?: string;
	onInitialThreshold?: (threshold: number) => void;
}

export function useTrainingRunDetail({
	runId,
	projectId,
	onInitialThreshold,
}: UseTrainingRunDetailOptions) {
	const [run, setRun] = useState<TrainingRunResponse | null>(null);
	const [model, setModel] = useState<ModelResponse | null>(null);
	const [version, setVersion] = useState<ModelVersionResponse | null>(null);
	const [isLoading, setIsLoading] = useState<boolean>(true);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);
	const onInitialThresholdRef = useRef(onInitialThreshold);
	onInitialThresholdRef.current = onInitialThreshold;

	const loadRunDetails = useCallback(
		async (silent = false) => {
			if (!runId || !projectId) {
				if (!silent) {
					setIsLoading(false);
				}
				return;
			}
			if (!silent) {
				setIsLoading(true);
				setErrorMsg(null);
			}
			try {
				const runRes = await trainingApi.getTrainingRun(runId, projectId);
				if (!runRes.success || !runRes.data) {
					setErrorMsg(runRes.error || 'Không tìm thấy bản ghi TrainingRun.');
					return;
				}
				const runData = runRes.data;
				setRun(runData);

				const initThreshold =
					runData.recommended_threshold ??
					runData.custom_metrics?.recommended_thresholds?.best_f1?.threshold ??
					runData.default_threshold ??
					0.5;
				onInitialThresholdRef.current?.(Number(initThreshold.toFixed(4)));

				const effectiveProjectId = runData.project_id || projectId;
				const promises: Promise<void>[] = [];
				if (runData.model_id) {
					promises.push(
						trainingApi.getModel(runData.model_id, effectiveProjectId).then((mRes) => {
							if (mRes.success && mRes.data) {
								setModel(mRes.data);
							}
						})
					);
				}
				if (runData.version_id) {
					promises.push(
						trainingApi.getModelVersion(runData.version_id, effectiveProjectId).then((vRes) => {
							if (vRes.success && vRes.data) {
								setVersion(vRes.data);
							}
						})
					);
				}
				await Promise.allSettled(promises);
			} catch (err: any) {
				if (!silent) {
					setErrorMsg(err?.message || 'Không thể tải kết quả huấn luyện.');
				}
			} finally {
				if (!silent) {
					setIsLoading(false);
				}
			}
		},
		[runId, projectId]
	);

	useEffect(() => {
		void loadRunDetails();
	}, [loadRunDetails]);

	useEffect(() => {
		if (run?.status !== 'PENDING' && run?.status !== 'RUNNING') {
			return;
		}
		let cancelled = false;
		let timerId: number | undefined;

		const scheduleNext = () => {
			if (cancelled) {
				return;
			}
			timerId = window.setTimeout(async () => {
				await loadRunDetails(true);
				scheduleNext();
			}, 2500);
		};

		scheduleNext();
		return () => {
			cancelled = true;
			if (timerId !== undefined) {
				window.clearTimeout(timerId);
			}
		};
	}, [run?.status, loadRunDetails]);

	const loadComparableRuns = useCallback(async (): Promise<TrainingRunResponse[]> => {
		const effectiveProjectId = run?.project_id || projectId;
		if (!effectiveProjectId) {
			return [];
		}
		const res = await trainingApi.listTrainingRuns({ projectId: effectiveProjectId });
		if (!res.success || !res.data?.items) {
			return [];
		}
		return res.data.items.filter(
			(item) => item.status === 'COMPLETED' && item.run_id !== runId
		);
	}, [projectId, run?.project_id, runId]);

	return {
		run,
		model,
		version,
		setVersion,
		isLoading,
		errorMsg,
		loadRunDetails,
		loadComparableRuns,
	};
}
