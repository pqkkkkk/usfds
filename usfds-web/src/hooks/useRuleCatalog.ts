import { useCallback, useEffect, useState } from 'react';
import { ruleApi } from '@/api/ruleApi';
import type { RuleResponse, RuleStatus } from '@/types/rule';

export interface UseRuleCatalogOptions {
	projectId: string;
	onMutated?: () => void;
}

export function useRuleCatalog({ projectId, onMutated }: UseRuleCatalogOptions) {
	const [rules, setRules] = useState<RuleResponse[]>([]);
	const [nextCursor, setNextCursor] = useState<string | null>(null);
	const [loading, setLoading] = useState(false);
	const [loadingMore, setLoadingMore] = useState(false);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);
	const [statusFilter, setStatusFilter] = useState<'ALL' | RuleStatus>('ALL');
	const [includeArchived, setIncludeArchived] = useState(false);

	const queryStatus: RuleStatus | undefined =
		statusFilter === 'ARCHIVED' ? 'ARCHIVED' : undefined;

	const fetchRules = useCallback(async () => {
		setLoading(true);
		setErrorMsg(null);
		try {
			const res = await ruleApi.listRules(projectId, queryStatus, {
				includeArchived: !queryStatus && includeArchived ? true : undefined,
			});
			setRules(res.data?.items || []);
			setNextCursor(res.data?.nextCursor ?? null);
		} catch (err: any) {
			setErrorMsg(err?.message || 'Không thể tải danh sách quy tắc từ máy chủ.');
		} finally {
			setLoading(false);
		}
	}, [projectId, queryStatus, includeArchived]);

	const handleLoadMore = useCallback(async () => {
		if (!nextCursor || loadingMore) {
			return;
		}
		setLoadingMore(true);
		try {
			const res = await ruleApi.listRules(projectId, queryStatus, {
				cursor: nextCursor,
				includeArchived: !queryStatus && includeArchived ? true : undefined,
			});
			setRules((prev) => [...prev, ...(res.data?.items || [])]);
			setNextCursor(res.data?.nextCursor ?? null);
		} catch (err: any) {
			setErrorMsg(err?.message || 'Không thể tải thêm quy tắc.');
		} finally {
			setLoadingMore(false);
		}
	}, [nextCursor, loadingMore, projectId, queryStatus, includeArchived]);

	useEffect(() => {
		void fetchRules();
	}, [fetchRules]);

	const toggleRuleStatus = useCallback(
		async (ruleId: string, currentStatus: RuleStatus) => {
			if (currentStatus === 'ARCHIVED') {
				return;
			}
			setErrorMsg(null);
			const nextStatus: RuleStatus = currentStatus === 'ACTIVE' ? 'INACTIVE' : 'ACTIVE';
			try {
				const res = await ruleApi.setRuleStatus(ruleId, nextStatus);
				if (res.data) {
					setRules((prev) => prev.map((r) => (r.rule_id === ruleId ? res.data : r)));
					onMutated?.();
				}
			} catch (err: any) {
				setErrorMsg(
					err?.message ||
						`Không thể chuyển trạng thái quy tắc sang ${nextStatus}. Vui lòng kiểm tra lược đồ thô của dự án.`
				);
			}
		},
		[onMutated]
	);

	const archiveRule = useCallback(
		async (ruleId: string) => {
			setErrorMsg(null);
			try {
				const res = await ruleApi.archiveRule(ruleId, projectId);
				if (!res.success) {
					setErrorMsg(res.error || 'Không thể lưu trữ quy tắc.');
					return;
				}
				if (includeArchived && res.data) {
					setRules((prev) => prev.map((r) => (r.rule_id === ruleId ? res.data! : r)));
				} else {
					setRules((prev) => prev.filter((r) => r.rule_id !== ruleId));
				}
				onMutated?.();
			} catch (err: any) {
				setErrorMsg(
					err?.message ||
						'Không thể lưu trữ quy tắc. Hãy tắt kích hoạt hoặc chờ phiên phát hiện hoàn tất.'
				);
			}
		},
		[projectId, includeArchived, onMutated]
	);

	const unarchiveRule = useCallback(
		async (ruleId: string) => {
			setErrorMsg(null);
			try {
				const res = await ruleApi.unarchiveRule(ruleId, projectId);
				if (!res.success) {
					setErrorMsg(res.error || 'Không thể khôi phục quy tắc.');
					return;
				}
				if (statusFilter === 'ARCHIVED') {
					setRules((prev) => prev.filter((r) => r.rule_id !== ruleId));
				} else if (res.data) {
					setRules((prev) => prev.map((r) => (r.rule_id === ruleId ? res.data! : r)));
				}
				onMutated?.();
			} catch (err: any) {
				setErrorMsg(err?.message || 'Không thể khôi phục quy tắc.');
			}
		},
		[projectId, statusFilter, onMutated]
	);

	return {
		rules,
		nextCursor,
		loading,
		loadingMore,
		errorMsg,
		setErrorMsg,
		statusFilter,
		setStatusFilter,
		includeArchived,
		setIncludeArchived,
		fetchRules,
		handleLoadMore,
		toggleRuleStatus,
		archiveRule,
		unarchiveRule,
	};
}
