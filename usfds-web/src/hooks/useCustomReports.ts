import { useCallback, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { customReportApi } from '@/api/customReportApi';
import type {
	CustomReportSpec,
	ReportScopeFilter,
	SaveCustomReportInput,
	SavedCustomReport,
} from '@/types';
import { describeSpecIssue, emptySpec, normalizeSpec } from '@/utils/customReport';

export const customReportKeys = {
	catalog: (projectId: string | null | undefined) => ['custom-report', 'catalog', projectId || ''] as const,
	saved: (projectId: string | null | undefined) => ['custom-report', 'saved', projectId || ''] as const,
};

function errorMessage(error: unknown): string | null {
	if (!error) return null;
	return error instanceof Error ? error.message : 'Đã xảy ra lỗi không xác định.';
}

/** Builder state + server state of the custom report tab: catalog, draft spec, run result, saved reports. */
export function useCustomReports(projectId: string | null | undefined, scope?: ReportScopeFilter) {
	const queryClient = useQueryClient();
	const [draft, setDraft] = useState<CustomReportSpec>(emptySpec);
	const [activeReport, setActiveReport] = useState<SavedCustomReport | null>(null);

	const catalogQuery = useQuery({
		queryKey: customReportKeys.catalog(projectId),
		queryFn: () => customReportApi.getCatalog(projectId!),
		enabled: Boolean(projectId),
		staleTime: Infinity,
	});
	const savedQuery = useQuery({
		queryKey: customReportKeys.saved(projectId),
		queryFn: () => customReportApi.list(projectId!),
		enabled: Boolean(projectId),
	});
	const catalog = catalogQuery.data;

	const runMutation = useMutation({
		mutationFn: (spec: CustomReportSpec) => customReportApi.runQuery(projectId!, spec, scope),
	});
	const saveMutation = useMutation({
		mutationFn: (input: SaveCustomReportInput) =>
			activeReport
				? customReportApi.update(projectId!, activeReport.custom_report_id, input)
				: customReportApi.create(projectId!, input),
		onSuccess: (saved) => {
			setActiveReport(saved);
			void queryClient.invalidateQueries({ queryKey: customReportKeys.saved(projectId) });
		},
	});
	const deleteMutation = useMutation({
		mutationFn: (customReportId: string) => customReportApi.remove(projectId!, customReportId),
		onSuccess: (_, customReportId) => {
			if (activeReport?.custom_report_id === customReportId) {
				setActiveReport(null);
			}
			void queryClient.invalidateQueries({ queryKey: customReportKeys.saved(projectId) });
		},
	});

	const updateDraft = useCallback(
		(patch: Partial<CustomReportSpec>) => {
			setDraft((current) => normalizeSpec({ ...current, ...patch }, catalog));
		},
		[catalog]
	);

	const runReport = useCallback(
		(spec?: CustomReportSpec) => runMutation.mutate(spec ?? draft),
		[runMutation, draft]
	);

	const openSavedReport = useCallback(
		(report: SavedCustomReport) => {
			setActiveReport(report);
			setDraft(report.spec);
			runMutation.mutate(report.spec);
		},
		[runMutation]
	);

	const startNewReport = useCallback(() => {
		setActiveReport(null);
		setDraft(emptySpec());
		runMutation.reset();
	}, [runMutation]);

	const issue = useMemo(() => describeSpecIssue(draft, catalog), [draft, catalog]);

	return {
		catalog,
		isCatalogLoading: catalogQuery.isLoading,
		catalogError: errorMessage(catalogQuery.error),
		savedReports: savedQuery.data ?? [],
		isSavedLoading: savedQuery.isLoading,
		savedError: errorMessage(savedQuery.error),
		draft,
		updateDraft,
		issue,
		result: runMutation.data,
		ranSpec: runMutation.variables,
		isRunning: runMutation.isPending,
		runError: errorMessage(runMutation.error),
		runReport,
		activeReport,
		openSavedReport,
		startNewReport,
		saveReport: (input: SaveCustomReportInput) => saveMutation.mutate(input),
		isSaving: saveMutation.isPending,
		saveError: errorMessage(saveMutation.error),
		deleteReport: (customReportId: string) => deleteMutation.mutate(customReportId),
		isDeleting: deleteMutation.isPending,
		deleteError: errorMessage(deleteMutation.error),
	};
}
