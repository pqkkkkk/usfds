import { useCallback, useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { investigationApi } from '@/api/investigationApi';
import type {
	EdgeTransaction,
	EntityType,
	NetworkEdge,
	NetworkNode,
	NetworkPattern,
	NetworkSyncMode,
} from '@/types/investigation';

export const NETWORK_GRAPH_QUERY_KEY = ['investigation', 'network'] as const;

const SECONDARY_TYPES: EntityType[] = ['DEVICE_ID', 'IP_ADDRESS', 'CARD_ID', 'MERCHANT_ID'];

export interface UseNetworkGraphOptions {
	projectId: string;
	initialSeedType?: EntityType;
	initialSeedValue?: string;
	initialDays?: number;
	caseId?: string | null;
}

export function useNetworkGraph({
	projectId,
	initialSeedType = 'USER_ID',
	initialSeedValue = '',
	initialDays = 90,
	caseId = null,
}: UseNetworkGraphOptions) {
	const queryClient = useQueryClient();

	const [seedType, setSeedType] = useState<EntityType>(initialSeedType);
	const [seedValue, setSeedValue] = useState<string>(initialSeedValue);
	const [activeSeed, setActiveSeed] = useState<{ type: EntityType; value: string } | null>(
		initialSeedValue.trim()
			? { type: initialSeedType, value: initialSeedValue.trim() }
			: null
	);
	const [hops, setHops] = useState<1 | 2>(2);
	const [days, setDays] = useState<number>(initialDays);
	const [entityTypes, setEntityTypes] = useState<EntityType[]>(SECONDARY_TYPES);
	const [hideSuperNodes, setHideSuperNodes] = useState<boolean>(false);

	const [nodes, setNodes] = useState<NetworkNode[]>([]);
	const [edges, setEdges] = useState<NetworkEdge[]>([]);
	const [patterns, setPatterns] = useState<NetworkPattern[]>([]);
	const [notice, setNotice] = useState<string | null>(null);
	const [actionFeedback, setActionFeedback] = useState<string | null>(null);
	const [selectedNodeIds, setSelectedNodeIds] = useState<string[]>([]);
	const [focusedNodeId, setFocusedNodeId] = useState<string | null>(null);
	const [selectedEdge, setSelectedEdge] = useState<NetworkEdge | null>(null);
	const [selectedEdgeTxKeys, setSelectedEdgeTxKeys] = useState<string[]>([]);
	const [onlyRisky, setOnlyRisky] = useState<boolean>(false);
	const [activePatternKey, setActivePatternKey] = useState<string | null>(null);

	const engineStatusQuery = useQuery({
		queryKey: [...NETWORK_GRAPH_QUERY_KEY, projectId, 'engine-status'],
		queryFn: () => investigationApi.networkEngineStatus(projectId),
		enabled: Boolean(projectId),
		refetchInterval: (query) => {
			const data = query.state.data;
			if (!data?.requires_sync) {
				return false;
			}
			const { pending_jobs, syncing_jobs } = data.sync_summary;
			return pending_jobs > 0 || syncing_jobs > 0 ? 3000 : false;
		},
	});

	const hubsQuery = useQuery({
		queryKey: [...NETWORK_GRAPH_QUERY_KEY, projectId, 'hubs', days, caseId],
		queryFn: ({ signal }) => investigationApi.networkHubs(projectId, days, 20, caseId, signal),
		enabled: Boolean(projectId),
	});

	const subgraphQuery = useQuery({
		queryKey: [
			...NETWORK_GRAPH_QUERY_KEY,
			projectId,
			'subgraph',
			activeSeed?.type ?? null,
			activeSeed?.value ?? null,
			hops,
			days,
			entityTypes,
			hideSuperNodes,
			caseId,
		],
		queryFn: ({ signal }) =>
			investigationApi.networkSubgraph(
				projectId,
				{
					seedType: activeSeed!.type,
					seedValue: activeSeed!.value,
					hops,
					days,
					entityTypes,
					hideSuperNodes,
					caseId,
				},
				signal
			),
		enabled: Boolean(projectId && activeSeed?.value),
	});

	useEffect(() => {
		const data = subgraphQuery.data;
		if (!data) {
			return;
		}
		setNodes(data.nodes);
		setEdges(data.edges);
		setPatterns(data.patterns);
		setNotice(data.notice ?? data.message ?? null);
		setSelectedNodeIds([]);
		setSelectedEdge(null);
		setSelectedEdgeTxKeys([]);
		setActivePatternKey(null);
		setFocusedNodeId(data.nodes[0]?.id ?? null);
	}, [subgraphQuery.data]);

	const edgeTransactionsQuery = useQuery({
		queryKey: [
			...NETWORK_GRAPH_QUERY_KEY,
			projectId,
			'edge-transactions',
			selectedEdge?.user_id ?? null,
			selectedEdge?.entity_type ?? null,
			selectedEdge?.entity_value ?? null,
			days,
			caseId,
		],
		queryFn: ({ signal }) =>
			investigationApi.networkEdgeTransactions(
				projectId,
				{
					userId: selectedEdge!.user_id,
					entityType: selectedEdge!.entity_type,
					entityValue: selectedEdge!.entity_value,
					days,
					limit: 100,
					caseId,
				},
				signal
			),
		enabled: Boolean(projectId && selectedEdge),
	});

	const expandMutation = useMutation({
		mutationFn: (node: { entity_type: EntityType; entity_value: string }) =>
			investigationApi.networkExpand({
				project_id: projectId,
				entity_type: node.entity_type,
				entity_value: node.entity_value,
				existing_node_ids: nodes.map((n) => n.id),
				days,
				entity_types: entityTypes,
				hide_super_nodes: hideSuperNodes,
				case_id: caseId,
			}),
		onSuccess: (data) => {
			if (data.added_nodes.length > 0) {
				setNodes((prev) => {
					const existing = new Set(prev.map((n) => n.id));
					return [...prev, ...data.added_nodes.filter((n) => !existing.has(n.id))];
				});
			}
			if (data.added_edges.length > 0) {
				setEdges((prev) => {
					const existing = new Set(prev.map((e) => e.id));
					return [...prev, ...data.added_edges.filter((e) => !existing.has(e.id))];
				});
			}
			if (data.patterns.length > 0) {
				setPatterns((prev) => {
					const map = new Map(prev.map((p) => [`${p.pattern_type}:${p.node_id}`, p]));
					for (const p of data.patterns) {
						map.set(`${p.pattern_type}:${p.node_id}`, p);
					}
					return Array.from(map.values());
				});
			}
			setNotice(data.notice ?? data.message ?? null);
		},
	});

	const bulkBlacklistMutation = useMutation({
		mutationFn: ({
			entities,
			reason,
		}: {
			entities: { entity_type: EntityType; entity_value: string }[];
			reason: string;
		}) => investigationApi.bulkBlacklist(projectId, entities, reason, caseId),
		onSuccess: async (res) => {
			setActionFeedback(
				`Đã chặn ${res.added_count} thực thể (bỏ qua ${res.skipped_count} thực thể đã có trong danh sách chặn).`
			);
			await queryClient.invalidateQueries({ queryKey: ['investigation', projectId] });
			await queryClient.invalidateQueries({ queryKey: NETWORK_GRAPH_QUERY_KEY });
		},
	});

	const bulkCaseIntakeMutation = useMutation({
		mutationFn: ({
			items,
			analystNotes,
		}: {
			items: { detection_job_id: string; event_id: string }[];
			analystNotes?: string;
		}) => investigationApi.bulkCaseIntake(projectId, items, analystNotes),
		onSuccess: async (res) => {
			setActionFeedback(
				`Đã tạo ${res.accepted_count} hồ sơ điều tra mới (bỏ qua ${res.skipped_event_ids.length} giao dịch đã có hồ sơ).`
			);
			setSelectedEdgeTxKeys([]);
			await queryClient.invalidateQueries({ queryKey: ['investigation', projectId] });
			await queryClient.invalidateQueries({ queryKey: NETWORK_GRAPH_QUERY_KEY });
		},
	});

	const syncGraphMutation = useMutation({
		mutationFn: ({ mode, jobId }: { mode: NetworkSyncMode; jobId?: string | null }) =>
			investigationApi.networkSync({
				project_id: projectId,
				mode,
				...(jobId ? { job_id: jobId } : {}),
			}),
		onSuccess: async (res) => {
			setActionFeedback(res.message);
			await queryClient.invalidateQueries({ queryKey: NETWORK_GRAPH_QUERY_KEY });
		},
	});

	const searchSeed = useCallback(
		(nextType?: EntityType, nextValue?: string) => {
			const finalType = nextType ?? seedType;
			const finalValue = (nextValue ?? seedValue).trim();
			if (!finalValue) {
				return;
			}
			setSeedType(finalType);
			setSeedValue(finalValue);
			setActionFeedback(null);
			setActiveSeed({ type: finalType, value: finalValue });
		},
		[seedType, seedValue]
	);

	const toggleEntityType = useCallback((etype: EntityType) => {
		setEntityTypes((prev) => {
			if (prev.includes(etype)) {
				return prev.length > 1 ? prev.filter((item) => item !== etype) : prev;
			}
			return [...prev, etype];
		});
	}, []);

	const toggleNodeSelection = useCallback((nodeId: string) => {
		setSelectedNodeIds((prev) =>
			prev.includes(nodeId) ? prev.filter((id) => id !== nodeId) : [...prev, nodeId]
		);
	}, []);

	const toggleEdgeTransaction = useCallback((tx: EdgeTransaction) => {
		if (!tx.job_id || tx.case_id || !tx.is_flagged) {
			return;
		}
		const key = `${tx.job_id}::${tx.event_id}`;
		setSelectedEdgeTxKeys((prev) =>
			prev.includes(key) ? prev.filter((item) => item !== key) : [...prev, key]
		);
	}, []);

	const selectEdge = useCallback((edge: NetworkEdge | null) => {
		setSelectedEdge(edge);
		setSelectedEdgeTxKeys([]);
	}, []);

	const selectNodes = useCallback(
		(nodeIds: string[]) => {
			const validSet = new Set(nodes.map((n) => n.id));
			setSelectedNodeIds((prev) => {
				const next = new Set(prev);
				for (const id of nodeIds) {
					if (validSet.has(id)) {
						next.add(id);
					}
				}
				return Array.from(next);
			});
		},
		[nodes]
	);

	const addSelectedNode = useCallback(
		(nodeId: string) => {
			if (!nodes.some((n) => n.id === nodeId)) {
				return;
			}
			setSelectedNodeIds((prev) => (prev.includes(nodeId) ? prev : [...prev, nodeId]));
		},
		[nodes]
	);

	const clearSelectedNodes = useCallback(() => {
		setSelectedNodeIds([]);
	}, []);

	const togglePatternSpotlight = useCallback((pattern: NetworkPattern) => {
		const key = `${pattern.pattern_type}:${pattern.node_id}`;
		setActivePatternKey((prev) => {
			if (prev === key) {
				return null;
			}
			setFocusedNodeId(pattern.node_id);
			return key;
		});
	}, []);

	const clearPatternSpotlight = useCallback(() => {
		setActivePatternKey(null);
	}, []);

	const dismissNotice = useCallback(() => {
		setNotice(null);
	}, []);

	const dismissActionFeedback = useCallback(() => {
		setActionFeedback(null);
	}, []);

	const highlightedNodeIds = useMemo(() => {
		if (!activePatternKey) {
			return [];
		}
		const active = patterns.find((p) => `${p.pattern_type}:${p.node_id}` === activePatternKey);
		return active ? active.involved_node_ids : [];
	}, [activePatternKey, patterns]);

	const { visibleNodes, visibleEdges } = useMemo(() => {
		if (!onlyRisky) {
			return { visibleNodes: nodes, visibleEdges: edges };
		}
		const selectedSet = new Set(selectedNodeIds);
		const keptIds = new Set<string>();
		for (const n of nodes) {
			if (
				n.is_seed ||
				n.risk_status !== 'NORMAL' ||
				n.pattern_tags.length > 0 ||
				n.is_blacklisted ||
				selectedSet.has(n.id)
			) {
				keptIds.add(n.id);
			}
		}
		for (const n of nodes) {
			if (n.entity_type !== 'USER_ID' && !keptIds.has(n.id)) {
				const connectsToKept = edges.some(
					(e) =>
						(e.source === n.id && keptIds.has(e.target)) ||
						(e.target === n.id && keptIds.has(e.source))
				);
				if (connectsToKept) {
					keptIds.add(n.id);
				}
			}
		}
		return {
			visibleNodes: nodes.filter((n) => keptIds.has(n.id)),
			visibleEdges: edges.filter((e) => keptIds.has(e.source) && keptIds.has(e.target)),
		};
	}, [onlyRisky, nodes, edges, selectedNodeIds]);

	return {
		seedType,
		setSeedType,
		seedValue,
		setSeedValue,
		activeSeed,
		searchSeed,
		hops,
		setHops,
		days,
		setDays,
		entityTypes,
		toggleEntityType,
		hideSuperNodes,
		setHideSuperNodes,
		onlyRisky,
		setOnlyRisky,
		engineStatusQuery,
		hubsQuery,
		subgraphQuery,
		edgeTransactionsQuery,
		nodes,
		edges,
		visibleNodes,
		visibleEdges,
		patterns,
		activePatternKey,
		highlightedNodeIds,
		togglePatternSpotlight,
		clearPatternSpotlight,
		notice,
		dismissNotice,
		actionFeedback,
		dismissActionFeedback,
		selectedNodeIds,
		setSelectedNodeIds,
		toggleNodeSelection,
		selectNodes,
		addSelectedNode,
		clearSelectedNodes,
		focusedNodeId,
		setFocusedNodeId,
		selectedEdge,
		selectEdge,
		selectedEdgeTxKeys,
		toggleEdgeTransaction,
		expandNode: expandMutation.mutate,
		isExpanding: expandMutation.isPending,
		expandError: expandMutation.error,
		bulkBlacklist: bulkBlacklistMutation.mutateAsync,
		isBulkBlacklisting: bulkBlacklistMutation.isPending,
		bulkBlacklistError: bulkBlacklistMutation.error,
		bulkCaseIntake: bulkCaseIntakeMutation.mutateAsync,
		isBulkIntaking: bulkCaseIntakeMutation.isPending,
		bulkCaseIntakeError: bulkCaseIntakeMutation.error,
		syncGraph: syncGraphMutation.mutateAsync,
		isSyncingGraph: syncGraphMutation.isPending,
		syncGraphError: syncGraphMutation.error,
	};
}
