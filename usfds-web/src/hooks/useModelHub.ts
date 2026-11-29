import { useCallback, useEffect, useMemo, useState } from 'react';
import { trainingApi } from '@/api/trainingApi';
import type {
	ModelResponse,
	ModelVersionResponse,
	TrainingRunResponse,
} from '@/types/model';

export function useModelHub(projectId?: string) {
	const [models, setModels] = useState<ModelResponse[]>([]);
	const [runs, setRuns] = useState<TrainingRunResponse[]>([]);
	const [versionsByModel, setVersionsByModel] = useState<Record<string, ModelVersionResponse[]>>({});
	const [isLoading, setIsLoading] = useState<boolean>(true);

	const fetchHubData = useCallback(
		async (silent = false) => {
			if (!projectId) {
				setModels([]);
				setRuns([]);
				setVersionsByModel({});
				if (!silent) {
					setIsLoading(false);
				}
				return;
			}
			if (!silent) {
				setIsLoading(true);
			}
			try {
				const [modelsSettled, runsSettled] = await Promise.allSettled([
					trainingApi.listModels(projectId),
					trainingApi.listTrainingRuns({ projectId }),
				]);
				const loadedModels =
					modelsSettled.status === 'fulfilled' && modelsSettled.value.data
						? modelsSettled.value.data.items
						: [];
				const loadedRuns =
					runsSettled.status === 'fulfilled' && runsSettled.value.data
						? runsSettled.value.data.items
						: [];
				setModels(loadedModels);
				setRuns(loadedRuns);

				const versionEntries = await Promise.allSettled(
					loadedModels.map(async (m) => {
						const vRes = await trainingApi.listModelVersions(m.model_id, projectId);
						return [m.model_id, vRes.data?.items || []] as const;
					})
				);
				const versionMap: Record<string, ModelVersionResponse[]> = {};
				for (const entry of versionEntries) {
					if (entry.status === 'fulfilled') {
						const [mId, vList] = entry.value;
						versionMap[mId] = vList;
					}
				}
				setVersionsByModel(versionMap);
			} catch {
				// Keep existing state if unexpected error occurs
			} finally {
				if (!silent) {
					setIsLoading(false);
				}
			}
		},
		[projectId]
	);

	useEffect(() => {
		void fetchHubData();
	}, [fetchHubData]);

	const hasActiveRuns = useMemo(
		() => runs.some((r) => r.status === 'PENDING' || r.status === 'RUNNING'),
		[runs]
	);

	useEffect(() => {
		if (!hasActiveRuns) {
			return;
		}
		const timer = window.setInterval(() => {
			void fetchHubData(true);
		}, 2500);
		return () => window.clearInterval(timer);
	}, [hasActiveRuns, fetchHubData]);

	const modelMap = useMemo(() => {
		const map: Record<string, ModelResponse> = {};
		for (const m of models) {
			map[m.model_id] = m;
		}
		return map;
	}, [models]);

	const versionByIdMap = useMemo(() => {
		const map: Record<string, ModelVersionResponse> = {};
		for (const list of Object.values(versionsByModel)) {
			for (const v of list) {
				map[v.version_id] = v;
			}
		}
		return map;
	}, [versionsByModel]);

	const kpiStats = useMemo(() => {
		const totalRuns = runs.length;
		const completedRuns = runs.filter((r) => r.status === 'COMPLETED');
		let bestPrAuc: number | null = null;
		let bestRunName = '—';

		for (const r of completedRuns) {
			const prAuc = r.custom_metrics?.pr_auc ?? null;
			if (typeof prAuc === 'number' && (bestPrAuc === null || prAuc > bestPrAuc)) {
				bestPrAuc = prAuc;
				bestRunName = r.run_name;
			}
		}

		let approvedCount = 0;
		for (const list of Object.values(versionsByModel)) {
			for (const v of list) {
				if (v.status === 'APPROVED') {
					approvedCount += 1;
				}
			}
		}

		return {
			totalRuns,
			completedCount: completedRuns.length,
			registeredModelsCount: models.length,
			approvedCount,
			bestPrAuc,
			bestRunName,
		};
	}, [runs, models, versionsByModel]);

	return {
		models,
		runs,
		versionsByModel,
		isLoading,
		fetchHubData,
		modelMap,
		versionByIdMap,
		kpiStats,
	};
}
