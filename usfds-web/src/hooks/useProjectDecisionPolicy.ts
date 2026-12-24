import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { projectApi } from '@/api/projectApi';
import { trainingApi } from '@/api/trainingApi';
import { PROJECTS_QUERY_KEY } from './useProjects';
import type { DecisionPolicyConfig } from '@/types/detection';
import type { ModelResponse, ModelVersionResponse } from '@/types/model';

export interface ApprovedModelOptionItem {
	model: ModelResponse;
	version: ModelVersionResponse;
}

export function createDefaultDecisionPolicy(): DecisionPolicyConfig {
	return {
		models: [],
		model_aggregation: 'WEIGHTED_AVERAGE',
		hybrid_mode: 'PRIORITY_WATERFALL',
		use_rules: true,
		use_blacklist: true,
		ml_decision_threshold: null,
		majority_voting: { min_votes: null, quorum_ratio: 0.5 },
		unified_risk: {
			formula: 'weighted_blend',
			alpha: 0.6,
			beta: 0.5,
			review_threshold: 40,
			reject_threshold: 75,
		},
		matrix_2d: {
			ml_low_max: 0.3,
			ml_high_min: 0.7,
			rule_low_max: 20,
			rule_high_min: 60,
			matrix: {
				LOW: { LOW: 'ALLOW', MEDIUM: 'ALLOW', HIGH: 'REVIEW' },
				MEDIUM: { LOW: 'REVIEW', MEDIUM: 'REVIEW', HIGH: 'REJECT' },
				HIGH: { LOW: 'REJECT', MEDIUM: 'REJECT', HIGH: 'REJECT' },
			},
		},
		rule_ast_only: {
			fallback_on_no_rule: 'ALLOW',
			ml_fallback_threshold: 0.5,
		},
		allow_rule_policy: {
			allow_ml_extreme_override: true,
			ml_override_threshold: 0.95,
		},
	};
}

export function normalizeDecisionPolicy(
	raw?: Partial<DecisionPolicyConfig> | null
): DecisionPolicyConfig {
	const defaults = createDefaultDecisionPolicy();
	if (!raw) {
		return defaults;
	}
	return {
		...defaults,
		...raw,
		models: Array.isArray(raw.models) ? raw.models : [],
		majority_voting: { ...defaults.majority_voting!, ...(raw.majority_voting || {}) },
		unified_risk: { ...defaults.unified_risk!, ...(raw.unified_risk || {}) },
		matrix_2d: {
			...defaults.matrix_2d!,
			...(raw.matrix_2d || {}),
			matrix: {
				LOW: { ...defaults.matrix_2d!.matrix.LOW, ...(raw.matrix_2d?.matrix?.LOW || {}) },
				MEDIUM: { ...defaults.matrix_2d!.matrix.MEDIUM, ...(raw.matrix_2d?.matrix?.MEDIUM || {}) },
				HIGH: { ...defaults.matrix_2d!.matrix.HIGH, ...(raw.matrix_2d?.matrix?.HIGH || {}) },
			},
		},
		rule_ast_only: { ...defaults.rule_ast_only!, ...(raw.rule_ast_only || {}) },
		allow_rule_policy: { ...defaults.allow_rule_policy!, ...(raw.allow_rule_policy || {}) },
	};
}

export const DEFAULT_DECISION_POLICY: DecisionPolicyConfig = createDefaultDecisionPolicy();

export function useProjectDecisionPolicy(projectId?: string) {
	const queryClient = useQueryClient();
	const queryKey = ['project-decision-policy', projectId] as const;

	const query = useQuery({
		queryKey,
		queryFn: async () => {
			if (!projectId) {
				return DEFAULT_DECISION_POLICY;
			}
			const res = await projectApi.getDecisionPolicy(projectId);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể tải chính sách quyết định mặc định.');
			}
			return normalizeDecisionPolicy(res.data);
		},
		enabled: Boolean(projectId),
	});

	const mutation = useMutation({
		mutationFn: async (policy: DecisionPolicyConfig) => {
			if (!projectId) {
				throw new Error('Chưa chọn dự án.');
			}
			const res = await projectApi.updateDecisionPolicy(projectId, policy);
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không thể lưu chính sách quyết định mặc định.');
			}
			return normalizeDecisionPolicy(res.data);
		},
		onSuccess: (saved) => {
			queryClient.setQueryData(queryKey, saved);
			queryClient.invalidateQueries({ queryKey: PROJECTS_QUERY_KEY });
		},
	});

	return {
		policy: query.data ?? DEFAULT_DECISION_POLICY,
		isLoading: query.isLoading,
		error: query.error instanceof Error ? query.error.message : null,
		refetch: query.refetch,
		savePolicy: mutation.mutateAsync,
		isSaving: mutation.isPending,
		saveError: mutation.error instanceof Error ? mutation.error.message : null,
	};
}

export function useApprovedProjectModels(projectId?: string) {
	return useQuery({
		queryKey: ['project-approved-model-versions', projectId],
		queryFn: async (): Promise<ApprovedModelOptionItem[]> => {
			if (!projectId) {
				return [];
			}
			const modelsRes = await trainingApi.listModels(projectId);
			const models = modelsRes.data?.items || [];
			const versionLists = await Promise.allSettled(
				models.map(async (m) => {
					const verRes = await trainingApi.listModelVersions(m.model_id, projectId);
					return { model: m, versions: verRes.data?.items || [] };
				})
			);
			const approved: ApprovedModelOptionItem[] = [];
			for (const settled of versionLists) {
				if (settled.status !== 'fulfilled') {
					continue;
				}
				const entry = settled.value;
				for (const v of entry.versions) {
					if (v.status === 'APPROVED' && (!v.project_id || v.project_id === projectId)) {
						approved.push({ model: entry.model, version: v });
					}
				}
			}
			return approved;
		},
		enabled: Boolean(projectId),
	});
}
