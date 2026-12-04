import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { investigationApi } from '../api/investigationApi';
import type { CaseAction } from '../types/investigation';

export const CASE_WORKBENCH_QUERY_KEY = (
	projectId: string,
	caseId: string,
	days: 30 | 90
) => ['investigation', projectId, 'workbench', caseId, days] as const;

export interface MutateCasePayload {
	action: string;
	payload: CaseAction;
	noteText?: string;
}

export function useCaseWorkbench(projectId: string, caseId: string) {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const [days, setDays] = useState<30 | 90>(30);
	const [autoAdvance, setAutoAdvance] = useState<boolean>(false);
	const [notice, setNotice] = useState<string>('');

	const workbenchQuery = useQuery({
		queryKey: CASE_WORKBENCH_QUERY_KEY(projectId, caseId, days),
		queryFn: () => investigationApi.workbench(projectId, caseId, days),
		enabled: Boolean(projectId && caseId),
	});

	const mutation = useMutation({
		mutationFn: async ({ action, payload, noteText }: MutateCasePayload) => {
			if (action === 'note') {
				return investigationApi.note(projectId, caseId, noteText || '');
			}
			return investigationApi.action(projectId, caseId, action, payload);
		},
		onSuccess: async (_res, variables) => {
			await queryClient.invalidateQueries({
				queryKey: ['investigation', projectId],
			});
			setNotice('Cập nhật hồ sơ thành công.');

			if (variables.action === 'resolve' && autoAdvance) {
				try {
					const nextQueue = await investigationApi.list(projectId, {
						status: 'OPEN',
						sort: 'priority',
						page: 1,
						size: 5,
					});
					const nextCase = nextQueue.items.find((c) => c.case_id !== caseId);
					if (nextCase) {
						navigate(`/investigation/cases/${nextCase.case_id}`);
					}
				} catch {
					// Stay on current case if next lookup fails
				}
			}
		},
		onError: () => {
			void workbenchQuery.refetch();
		},
	});

	const draftMutation = useMutation({
		mutationFn: () => investigationApi.draft(projectId, caseId),
		onSuccess: (data) =>
			navigate('/rules/new', {
				state: { investigationDraft: { ...data, project_id: projectId } },
			}),
	});

	return {
		days,
		setDays,
		autoAdvance,
		setAutoAdvance,
		notice,
		dismissNotice: () => setNotice(''),
		workbench: workbenchQuery.data,
		isPending: workbenchQuery.isPending,
		isFetching: workbenchQuery.isFetching,
		error: workbenchQuery.error || mutation.error || draftMutation.error,
		isMutating: mutation.isPending,
		isDraftPending: draftMutation.isPending,
		mutateCase: (action: string, payload: CaseAction, noteText?: string) =>
			mutation.mutate({ action, payload, noteText }),
		createRuleDraft: () => draftMutation.mutate(),
	};
}
