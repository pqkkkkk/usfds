import { useEffect, useMemo, useRef, useState } from 'react';
import cytoscape, { type Core, type ElementDefinition, type LayoutOptions, type StylesheetStyle } from 'cytoscape';
import {
	ChevronDown,
	ChevronUp,
	Expand,
	Filter,
	LocateFixed,
	Maximize2,
	Minimize2,
	Search,
	Tag,
	ZoomIn,
	ZoomOut,
} from 'lucide-react';
import { useTheme, type ChartThemeTokens } from '@/hooks/useTheme';
import type { EntityType, NetworkEdge, NetworkNode } from '@/types/investigation';
import { BUTTON_SECONDARY_CLASS, formatCurrencyAmount, formatNumber } from './investigationShared';

export type GraphLayoutMode = 'concentric' | 'cose' | 'breadthfirst';
export type GraphLabelMode = 'smart' | 'all' | 'none';

interface CytoscapeCanvasProps {
	nodes: NetworkNode[];
	edges: NetworkEdge[];
	selectedNodeIds: string[];
	focusedNodeId: string | null;
	selectedEdgeId: string | null;
	highlightedNodeIds?: string[];
	onlyRisky: boolean;
	onToggleOnlyRisky: (next: boolean) => void;
	totalNodeCount: number;
	onToggleNodeSelect: (nodeId: string) => void;
	onSelectNodes?: (nodeIds: string[]) => void;
	onAddSelectedNode?: (nodeId: string) => void;
	onClearSelection?: () => void;
	onClearSpotlight?: () => void;
	onFocusNode: (nodeId: string) => void;
	onExpandNode: (node: NetworkNode) => void;
	onSelectEdge: (edge: NetworkEdge) => void;
	compact?: boolean;
}

type HoverTooltipState =
	| { kind: 'node'; id: string; x: number; y: number }
	| { kind: 'edge'; id: string; x: number; y: number };

const ENTITY_SHAPES: Record<EntityType, string> = {
	USER_ID: 'ellipse',
	DEVICE_ID: 'round-rectangle',
	IP_ADDRESS: 'diamond',
	CARD_ID: 'tag',
	MERCHANT_ID: 'hexagon',
};

const ENTITY_TYPE_LABELS: Record<EntityType, string> = {
	USER_ID: 'Người dùng',
	DEVICE_ID: 'Thiết bị',
	IP_ADDRESS: 'IP',
	CARD_ID: 'Thẻ',
	MERCHANT_ID: 'ĐV chấp nhận',
};

const RISK_STATUS_LABELS: Record<NetworkNode['risk_status'], string> = {
	CRITICAL: 'Nguy hiểm',
	WARNING: 'Cảnh báo',
	NORMAL: 'Bình thường',
};

const LAYOUT_OPTIONS: { id: GraphLayoutMode; label: string }[] = [
	{ id: 'concentric', label: 'Đồng tâm' },
	{ id: 'cose', label: 'Lực đẩy' },
	{ id: 'breadthfirst', label: 'Phân cấp' },
];

const LABEL_MODE_LABELS: Record<GraphLabelMode, string> = {
	smart: 'Nhãn: Thông minh',
	all: 'Nhãn: Tất cả',
	none: 'Ẩn nhãn',
};

function computeHopLevels(nodes: NetworkNode[], edges: NetworkEdge[]): Map<string, number> {
	const levels = new Map<string, number>();
	if (nodes.length === 0) {
		return levels;
	}

	const adj = new Map<string, string[]>();
	for (const node of nodes) {
		adj.set(node.id, []);
	}
	for (const edge of edges) {
		adj.get(edge.source)?.push(edge.target);
		adj.get(edge.target)?.push(edge.source);
	}

	const queue: string[] = [];
	const seeds = nodes.filter((n) => n.is_seed);
	const roots = seeds.length > 0 ? seeds : [nodes[0]];
	for (const root of roots) {
		levels.set(root.id, 0);
		queue.push(root.id);
	}

	let head = 0;
	while (head < queue.length) {
		const curr = queue[head++];
		const currLevel = levels.get(curr) ?? 0;
		for (const neighbor of adj.get(curr) ?? []) {
			if (!levels.has(neighbor)) {
				levels.set(neighbor, currLevel + 1);
				queue.push(neighbor);
			}
		}
	}

	for (const node of nodes) {
		if (!levels.has(node.id)) {
			levels.set(node.id, 3);
		}
	}
	return levels;
}

function riskColors(status: NetworkNode['risk_status'], tokens: ChartThemeTokens): { bg: string; border: string } {
	if (status === 'CRITICAL') {
		return { bg: tokens.graphNodeCriticalBg, border: tokens.graphNodeCriticalBorder };
	}
	if (status === 'WARNING') {
		return { bg: tokens.graphNodeWarningBg, border: tokens.graphNodeWarningBorder };
	}
	return { bg: tokens.graphNodeNormalBg, border: tokens.graphNodeNormalBorder };
}

function buildStylesheet(
	tokens: ChartThemeTokens,
	labelMode: GraphLabelMode,
	isDenseGraph: boolean
): StylesheetStyle[] {
	const showAllNodes = labelMode === 'all' || (labelMode === 'smart' && !isDenseGraph);
	const showSmartNodes = labelMode === 'smart' && isDenseGraph;

	const nodeBaseStyle: StylesheetStyle['style'] = {
		label: showAllNodes ? 'data(label)' : '',
		shape: 'data(shape)' as never,
		'background-color': 'data(bgColor)',
		'border-color': 'data(borderColor)',
		'border-width': 1.5,
		width: 'data(size)',
		height: 'data(size)',
		color: tokens.graphLabelText,
		'font-size': '10px',
		'font-family': 'JetBrains Mono, ui-monospace, monospace',
		'text-valign': 'bottom',
		'text-margin-y': 5,
		'text-max-width': '96px',
		'text-wrap': 'ellipsis',
		'text-background-color': tokens.graphLabelBg,
		'text-background-opacity': 0.88,
		'text-background-padding': '2px',
		'text-background-shape': 'roundrectangle',
	};

	const edgeBaseStyle: StylesheetStyle['style'] = {
		label: labelMode === 'all' ? 'data(label)' : '',
		width: 'data(width)',
		'line-color': tokens.graphEdgeNormal,
		'target-arrow-color': tokens.graphEdgeNormal,
		'target-arrow-shape': 'triangle',
		'arrow-scale': 0.8,
		'curve-style': 'bezier',
		'font-size': '9px',
		'font-family': 'JetBrains Mono, ui-monospace, monospace',
		color: tokens.axisTick,
		'text-background-color': tokens.graphLabelBg,
		'text-background-opacity': 0.88,
		'text-background-padding': '2px',
		'text-background-shape': 'roundrectangle',
	};

	const styles: StylesheetStyle[] = [
		{ selector: 'node', style: nodeBaseStyle },
		{
			selector: 'node.is-pattern',
			style: {
				'border-color': tokens.graphPatternBorder,
				'border-width': 2.5,
				'border-style': 'double',
			},
		},
		{
			selector: 'node.is-seed',
			style: {
				'border-color': tokens.graphSeedRing,
				'border-width': 3.5,
			},
		},
		{
			selector: 'node.is-focused',
			style: {
				'border-color': tokens.graphFocusBorder,
				'border-width': 3,
			},
		},
		{
			selector: 'node.is-selected',
			style: {
				'border-color': tokens.graphSelectedBorder,
				'border-width': 3.5,
			},
		},
		{
			selector: 'node.is-hovered',
			style: {
				'border-width': 3.5,
				'z-index': 20,
			},
		},
		{
			selector: 'node.is-dimmed',
			style: {
				opacity: 0.2,
			},
		},
		{ selector: 'edge', style: edgeBaseStyle },
		{
			selector: 'edge.edge-flagged',
			style: {
				'line-color': tokens.graphEdgeFlagged,
				'target-arrow-color': tokens.graphEdgeFlagged,
				...(labelMode !== 'none' ? { label: 'data(label)' } : {}),
			},
		},
		{
			selector: 'edge.edge-selected',
			style: {
				'line-color': tokens.graphSelectedBorder,
				'target-arrow-color': tokens.graphSelectedBorder,
				width: 4,
				'z-index': 15,
				...(labelMode !== 'none' ? { label: 'data(label)' } : {}),
			},
		},
		{
			selector: 'edge.is-hovered',
			style: {
				'line-color': tokens.graphFocusBorder,
				'target-arrow-color': tokens.graphFocusBorder,
				'z-index': 18,
				...(labelMode !== 'none' ? { label: 'data(label)' } : {}),
			},
		},
		{
			selector: 'edge.is-dimmed',
			style: {
				opacity: 0.16,
			},
		},
	];

	if (showSmartNodes) {
		styles.push({
			selector:
				'node.is-seed, node.is-risky, node.is-pattern, node.is-selected, node.is-focused, node.is-hovered, node.is-spotlight, node.zoom-detailed',
			style: {
				label: 'data(label)',
			},
		});
	}

	return styles;
}

function buildLayoutOptions(mode: GraphLayoutMode, seedIds: string[]): LayoutOptions {
	if (mode === 'cose') {
		return {
			name: 'cose',
			animate: false,
			fit: true,
			padding: 40,
			randomize: false,
			nodeRepulsion: () => 24000,
			idealEdgeLength: () => 115,
			edgeElasticity: () => 100,
			nodeOverlap: 24,
			componentSpacing: 80,
			gravity: 0.35,
			numIter: 600,
		};
	}
	if (mode === 'breadthfirst') {
		return {
			name: 'breadthfirst',
			directed: false,
			roots: seedIds.length > 0 ? seedIds : undefined,
			animate: false,
			fit: true,
			padding: 40,
			avoidOverlap: true,
			spacingFactor: 1.35,
		};
	}
	return {
		name: 'concentric',
		animate: false,
		fit: true,
		padding: 40,
		avoidOverlap: true,
		minNodeSpacing: 34,
		spacingFactor: 1.2,
		equidistant: false,
		startAngle: Math.PI * 1.5,
		concentric: (node) => {
			const hop = Number(node.data('hopLevel') ?? 3);
			const riskyBoost = node.data('isRisky') ? 1 : 0;
			return Math.max(1, (4 - Math.min(3, hop)) * 20 + riskyBoost);
		},
		levelWidth: () => 10,
	};
}

function EntityShapeLegendIcon({ type }: { type: EntityType }) {
	return (
		<svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true" className="shrink-0 text-slate-300">
			{type === 'USER_ID' && <circle cx="6" cy="6" r="4.5" fill="currentColor" />}
			{type === 'DEVICE_ID' && <rect x="1.5" y="2" width="9" height="8" rx="2" fill="currentColor" />}
			{type === 'IP_ADDRESS' && <polygon points="6,1 11,6 6,11 1,6" fill="currentColor" />}
			{type === 'CARD_ID' && <polygon points="1,3 8,3 11,6 8,9 1,9" fill="currentColor" />}
			{type === 'MERCHANT_ID' && <polygon points="6,1 10.5,3.5 10.5,8.5 6,11 1.5,8.5 1.5,3.5" fill="currentColor" />}
		</svg>
	);
}

export function CytoscapeCanvas({
	nodes,
	edges,
	selectedNodeIds,
	focusedNodeId,
	selectedEdgeId,
	highlightedNodeIds = [],
	onlyRisky,
	onToggleOnlyRisky,
	totalNodeCount,
	onToggleNodeSelect,
	onSelectNodes,
	onAddSelectedNode,
	onClearSelection,
	onClearSpotlight,
	onFocusNode,
	onExpandNode,
	onSelectEdge,
	compact = false,
}: CytoscapeCanvasProps) {
	const containerRef = useRef<HTMLDivElement | null>(null);
	const cyRef = useRef<Core | null>(null);
	const { chartTokens } = useTheme();

	const [layoutMode, setLayoutMode] = useState<GraphLayoutMode>('concentric');
	const [labelMode, setLabelMode] = useState<GraphLabelMode>('smart');
	const [isFullscreen, setIsFullscreen] = useState(false);
	const [showLegend, setShowLegend] = useState(true);
	const [showDirectory, setShowDirectory] = useState(true);
	const [directoryFilter, setDirectoryFilter] = useState('');
	const [interactiveFocusState, setInteractiveFocusState] = useState<{ key: string; id: string | null }>({
		key: '',
		id: null,
	});
	const [hoverTooltipState, setHoverTooltipState] = useState<{ key: string; value: HoverTooltipState | null }>({
		key: '',
		value: null,
	});

	const nodesById = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);
	const edgesById = useMemo(() => new Map(edges.map((e) => [e.id, e])), [edges]);

	const topologyKey = useMemo(() => {
		const nKey = nodes
			.map((n) => `${n.id}:${n.risk_status}:${n.is_seed ? 1 : 0}:${n.pattern_tags.length}:${n.tx_count}`)
			.sort()
			.join('|');
		const eKey = edges
			.map((e) => `${e.id}:${e.tx_count}:${e.flagged_tx_count}`)
			.sort()
			.join('|');
		return `${nKey}__${eKey}`;
	}, [nodes, edges]);

	const interactiveFocusId = interactiveFocusState.key === topologyKey ? interactiveFocusState.id : null;
	const hoverTooltip = hoverTooltipState.key === topologyKey ? hoverTooltipState.value : null;

	const callbacksRef = useRef({
		onFocusNode,
		onExpandNode,
		onSelectEdge,
		onToggleNodeSelect,
		onAddSelectedNode,
		onClearSpotlight,
	});

	const dataRef = useRef({
		nodes,
		edges,
		nodesById,
		edgesById,
		chartTokens,
		labelMode,
		topologyKey,
	});

	useEffect(() => {
		callbacksRef.current = {
			onFocusNode,
			onExpandNode,
			onSelectEdge,
			onToggleNodeSelect,
			onAddSelectedNode,
			onClearSpotlight,
		};
		dataRef.current = {
			nodes,
			edges,
			nodesById,
			edgesById,
			chartTokens,
			labelMode,
			topologyKey,
		};
	});

	// Effect 1: Create/destroy Cytoscape ONLY when graph topology or layout mode changes
	useEffect(() => {
		const container = containerRef.current;
		const {
			nodes: currentNodes,
			edges: currentEdges,
			chartTokens: tokens,
			labelMode: currentLabelMode,
		} = dataRef.current;

		if (!container || currentNodes.length === 0) {
			if (cyRef.current) {
				cyRef.current.destroy();
				cyRef.current = null;
			}
			return;
		}
		// Skip WebGL/Canvas mounting inside headless jsdom environments with zero layout box
		if (container.clientWidth === 0 || container.clientHeight === 0) {
			return;
		}

		const hopLevels = computeHopLevels(currentNodes, currentEdges);
		const seedIds = currentNodes.filter((n) => n.is_seed).map((n) => n.id);
		const elements: ElementDefinition[] = [
			...currentNodes.map((node) => {
				const palette = riskColors(node.risk_status, tokens);
				const isRisky = node.risk_status !== 'NORMAL' || node.pattern_tags.length > 0 || node.is_blacklisted;
				return {
					data: {
						id: node.id,
						label: node.label,
						entityType: node.entity_type,
						shape: ENTITY_SHAPES[node.entity_type],
						bgColor: palette.bg,
						borderColor: palette.border,
						size: node.is_seed ? 44 : node.pattern_tags.length > 0 ? 40 : isRisky ? 36 : 30,
						hopLevel: hopLevels.get(node.id) ?? 3,
						isRisky,
					},
				};
			}),
			...currentEdges.map((edge) => ({
				data: {
					id: edge.id,
					source: edge.source,
					target: edge.target,
					label: `${edge.tx_count} GD`,
					width: Math.min(6, 1.5 + Math.log2(edge.tx_count + 1)),
				},
			})),
		];

		const cy = cytoscape({
			container,
			elements,
			boxSelectionEnabled: true,
			minZoom: 0.2,
			maxZoom: 3.5,
			wheelSensitivity: 0.25,
			style: buildStylesheet(tokens, currentLabelMode, currentNodes.length > 20),
			layout: buildLayoutOptions(layoutMode, seedIds),
		});

		cy.on('tap', 'node', (evt) => {
			const id = String(evt.target.id());
			setInteractiveFocusState({ key: dataRef.current.topologyKey, id });
			callbacksRef.current.onFocusNode(id);
		});
		cy.on('dbltap', 'node', (evt) => {
			const id = String(evt.target.id());
			const found = dataRef.current.nodesById.get(id);
			if (found) {
				callbacksRef.current.onExpandNode(found);
			}
		});
		cy.on('tap', 'edge', (evt) => {
			const id = String(evt.target.id());
			const found = dataRef.current.edgesById.get(id);
			if (found) {
				callbacksRef.current.onSelectEdge(found);
			}
		});
		cy.on('tap', (evt) => {
			if (evt.target === cy) {
				setInteractiveFocusState({ key: dataRef.current.topologyKey, id: null });
				callbacksRef.current.onClearSpotlight?.();
			}
		});
		cy.on('boxselect', 'node', (evt) => {
			const id = String(evt.target.id());
			if (callbacksRef.current.onAddSelectedNode) {
				callbacksRef.current.onAddSelectedNode(id);
			} else {
				callbacksRef.current.onToggleNodeSelect(id);
			}
		});
		cy.on('mouseover', 'node', (evt) => {
			evt.target.addClass('is-hovered');
			const pos = evt.renderedPosition;
			setHoverTooltipState({
				key: dataRef.current.topologyKey,
				value: { kind: 'node', id: String(evt.target.id()), x: pos.x, y: pos.y },
			});
		});
		cy.on('mouseout', 'node', (evt) => {
			evt.target.removeClass('is-hovered');
			setHoverTooltipState({ key: dataRef.current.topologyKey, value: null });
		});
		cy.on('mouseover', 'edge', (evt) => {
			evt.target.addClass('is-hovered');
			const pos = evt.renderedPosition;
			setHoverTooltipState({
				key: dataRef.current.topologyKey,
				value: { kind: 'edge', id: String(evt.target.id()), x: pos.x, y: pos.y },
			});
		});
		cy.on('mouseout', 'edge', (evt) => {
			evt.target.removeClass('is-hovered');
			setHoverTooltipState({ key: dataRef.current.topologyKey, value: null });
		});
		cy.on('pan drag', () => {
			setHoverTooltipState({ key: dataRef.current.topologyKey, value: null });
		});
		cy.on('zoom', () => {
			setHoverTooltipState({ key: dataRef.current.topologyKey, value: null });
			const isDetailed = cy.zoom() >= 1.15;
			cy.batch(() => {
				cy.nodes().toggleClass('zoom-detailed', isDetailed);
			});
		});

		cyRef.current = cy;
		return () => {
			cy.destroy();
			cyRef.current = null;
		};
	}, [topologyKey, layoutMode]);

	// Effect 2: Sync selection, focus, theme, label mode & spotlight classes WITHOUT destroying cy
	useEffect(() => {
		const cy = cyRef.current;
		if (!cy) {
			return;
		}

		const selectedSet = new Set(selectedNodeIds);
		const highlightSet = new Set(highlightedNodeIds);
		const hasPatternSpotlight = highlightSet.size > 0;
		const useFocusSpotlight = !hasPatternSpotlight && interactiveFocusId !== null && nodes.length > 6;
		const focusNeighborhoodIds = new Set<string>();
		if (useFocusSpotlight && interactiveFocusId) {
			const focusEle = cy.getElementById(interactiveFocusId);
			if (focusEle.nonempty()) {
				focusEle.closedNeighborhood().nodes().forEach((n) => {
					focusNeighborhoodIds.add(String(n.id()));
				});
			}
		}

		const isDetailedZoom = cy.zoom() >= 1.15;
		cy.style(buildStylesheet(chartTokens, labelMode, nodes.length > 20));
		cy.batch(() => {
			cy.nodes().forEach((cyNode) => {
				const id = String(cyNode.id());
				const nodeData = nodesById.get(id);
				if (!nodeData) {
					return;
				}
				const palette = riskColors(nodeData.risk_status, chartTokens);
				const isRisky =
					nodeData.risk_status !== 'NORMAL' ||
					nodeData.pattern_tags.length > 0 ||
					nodeData.is_blacklisted;
				cyNode.data('bgColor', palette.bg);
				cyNode.data('borderColor', palette.border);

				const isInSpotlight = hasPatternSpotlight
					? highlightSet.has(id)
					: useFocusSpotlight
						? focusNeighborhoodIds.has(id)
						: false;
				const isDimmed = (hasPatternSpotlight || useFocusSpotlight) && !isInSpotlight;

				cyNode.toggleClass('is-seed', nodeData.is_seed);
				cyNode.toggleClass('is-pattern', nodeData.pattern_tags.length > 0);
				cyNode.toggleClass('is-risky', isRisky);
				cyNode.toggleClass('is-super', nodeData.is_super_node);
				cyNode.toggleClass('is-selected', selectedSet.has(id));
				cyNode.toggleClass('is-focused', focusedNodeId === id);
				cyNode.toggleClass('is-spotlight', isInSpotlight);
				cyNode.toggleClass('is-dimmed', isDimmed);
				cyNode.toggleClass('zoom-detailed', isDetailedZoom);
			});

			cy.edges().forEach((cyEdge) => {
				const id = String(cyEdge.id());
				const edgeData = edgesById.get(id);
				if (!edgeData) {
					return;
				}
				const isInSpotlight = hasPatternSpotlight
					? highlightSet.has(edgeData.source) && highlightSet.has(edgeData.target)
					: useFocusSpotlight
						? interactiveFocusId === edgeData.source || interactiveFocusId === edgeData.target
						: false;
				const isDimmed = (hasPatternSpotlight || useFocusSpotlight) && !isInSpotlight;

				cyEdge.toggleClass('edge-flagged', edgeData.flagged_tx_count > 0);
				cyEdge.toggleClass('edge-selected', selectedEdgeId === id);
				cyEdge.toggleClass('is-spotlight', isInSpotlight);
				cyEdge.toggleClass('is-dimmed', isDimmed);
			});
		});
	}, [
		nodes,
		edges,
		nodesById,
		edgesById,
		selectedNodeIds,
		focusedNodeId,
		selectedEdgeId,
		highlightedNodeIds,
		interactiveFocusId,
		labelMode,
		chartTokens,
	]);

	// Effect 3: Fit viewport to pattern spotlight when activated
	useEffect(() => {
		const cy = cyRef.current;
		if (!cy || highlightedNodeIds.length === 0) {
			return;
		}
		const targetNodes = cy.nodes().filter((n) => highlightedNodeIds.includes(String(n.id())));
		if (targetNodes.nonempty()) {
			cy.fit(targetNodes.closedNeighborhood(), 48);
		}
	}, [highlightedNodeIds]);

	// Effect 4: Resize/fit on fullscreen toggle and Escape key handler
	useEffect(() => {
		if (!isFullscreen) {
			return;
		}
		const handleKeyDown = (event: KeyboardEvent) => {
			if (event.key === 'Escape') {
				setIsFullscreen(false);
			}
		};
		window.addEventListener('keydown', handleKeyDown);
		return () => window.removeEventListener('keydown', handleKeyDown);
	}, [isFullscreen]);

	useEffect(() => {
		const cy = cyRef.current;
		if (!cy) {
			return;
		}
		const raf = window.requestAnimationFrame(() => {
			cy.resize();
			cy.fit(undefined, 36);
		});
		return () => window.cancelAnimationFrame(raf);
	}, [isFullscreen]);

	const handleZoom = (factor: number) => {
		const cy = cyRef.current;
		if (!cy) {
			return;
		}
		cy.zoom({ level: cy.zoom() * factor, renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 } });
	};

	const handleFit = () => {
		cyRef.current?.fit(undefined, 32);
	};

	const cycleLabelMode = () => {
		setLabelMode((prev) => (prev === 'smart' ? 'all' : prev === 'all' ? 'none' : 'smart'));
	};

	const focusAndCenterNode = (nodeId: string) => {
		setInteractiveFocusState({ key: topologyKey, id: nodeId });
		onFocusNode(nodeId);
		const cy = cyRef.current;
		if (cy) {
			const ele = cy.getElementById(nodeId);
			if (ele.nonempty()) {
				cy.center(ele);
			}
		}
	};

	const normalizedQuery = directoryFilter.trim().toLowerCase();
	const filteredDirectoryNodes = useMemo(() => {
		if (!normalizedQuery) {
			return nodes;
		}
		return nodes.filter(
			(n) =>
				n.label.toLowerCase().includes(normalizedQuery) ||
				n.entity_value.toLowerCase().includes(normalizedQuery) ||
				ENTITY_TYPE_LABELS[n.entity_type].toLowerCase().includes(normalizedQuery)
		);
	}, [nodes, normalizedQuery]);

	const filteredDirectoryEdges = useMemo(() => {
		if (!normalizedQuery) {
			return edges;
		}
		return edges.filter(
			(e) =>
				e.user_id.toLowerCase().includes(normalizedQuery) ||
				e.entity_value.toLowerCase().includes(normalizedQuery)
		);
	}, [edges, normalizedQuery]);

	const riskyVisibleIds = useMemo(
		() => nodes.filter((n) => n.risk_status !== 'NORMAL' || n.pattern_tags.length > 0).map((n) => n.id),
		[nodes]
	);

	const hoveredNode = hoverTooltip?.kind === 'node' ? nodesById.get(hoverTooltip.id) ?? null : null;
	const hoveredEdge = hoverTooltip?.kind === 'edge' ? edgesById.get(hoverTooltip.id) ?? null : null;
	const isFiltered = onlyRisky && nodes.length < totalNodeCount;

	return (
		<div className="space-y-3">
			{isFullscreen && (
				<div
					className="fixed inset-0 z-40 bg-black/75 backdrop-blur-sm"
					aria-hidden="true"
					onClick={() => setIsFullscreen(false)}
				/>
			)}

			<div
				className={
					isFullscreen
						? 'fixed inset-4 z-50 flex flex-col overflow-hidden rounded-xl border border-dark-700 bg-dark-950 shadow-2xl'
						: 'relative overflow-hidden rounded-xl border border-dark-700/80 bg-dark-950'
				}
			>
				{/* Top Canvas Toolbar */}
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-dark-800 bg-dark-900/90 px-3 py-2 text-[11px] text-slate-300">
					<div className="flex flex-wrap items-center gap-2">
						{/* Layout Mode Switcher */}
						<div
							role="group"
							aria-label="Kiểu bố cục đồ thị"
							className="inline-flex items-center rounded-lg border border-dark-700/80 bg-dark-950 p-0.5"
						>
							{LAYOUT_OPTIONS.map((option) => (
								<button
									key={option.id}
									type="button"
									aria-pressed={layoutMode === option.id}
									onClick={() => setLayoutMode(option.id)}
									className={`rounded-md px-2 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-ring ${
										layoutMode === option.id
											? 'bg-brand-600 text-white'
											: 'text-slate-300 hover:text-slate-100'
									}`}
								>
									{option.label}
								</button>
							))}
						</div>

						{/* Label Mode Cycle */}
						<button
							type="button"
							onClick={cycleLabelMode}
							className={`${BUTTON_SECONDARY_CLASS} min-h-7 px-2.5 py-1 text-[11px] focus-ring`}
							title="Chuyển chế độ hiển thị nhãn trên đồ thị"
						>
							<Tag size={12} aria-hidden="true" />
							<span>{LABEL_MODE_LABELS[labelMode]}</span>
						</button>

						{/* Risk-Only Client Filter */}
						<button
							type="button"
							aria-pressed={onlyRisky}
							onClick={() => onToggleOnlyRisky(!onlyRisky)}
							className={`inline-flex min-h-7 items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer focus-ring ${
								onlyRisky
									? 'border-amber-500/50 bg-amber-950/40 text-amber-200'
									: 'border-dark-700/70 bg-dark-850 text-slate-300 hover:bg-dark-800 hover:text-slate-100'
							}`}
						>
							<Filter size={12} aria-hidden="true" />
							<span>Chỉ hiện rủi ro</span>
							{isFiltered && (
								<span className="rounded bg-amber-500/20 px-1 font-mono text-[10px] tabular-nums text-amber-200">
									{nodes.length}/{totalNodeCount}
								</span>
							)}
						</button>
					</div>

					{/* Viewport Controls */}
					<div className="flex items-center gap-1.5">
						<button
							type="button"
							onClick={() => handleZoom(1.25)}
							className={`${BUTTON_SECONDARY_CLASS} min-h-7 px-2 py-1 focus-ring`}
							aria-label="Phóng to đồ thị"
						>
							<ZoomIn size={13} aria-hidden="true" />
						</button>
						<button
							type="button"
							onClick={() => handleZoom(0.8)}
							className={`${BUTTON_SECONDARY_CLASS} min-h-7 px-2 py-1 focus-ring`}
							aria-label="Thu nhỏ đồ thị"
						>
							<ZoomOut size={13} aria-hidden="true" />
						</button>
						<button
							type="button"
							onClick={handleFit}
							className={`${BUTTON_SECONDARY_CLASS} min-h-7 px-2 py-1 focus-ring`}
							aria-label="Căn giữa đồ thị"
						>
							<LocateFixed size={13} aria-hidden="true" />
						</button>
						<button
							type="button"
							onClick={() => setIsFullscreen((prev) => !prev)}
							className={`${BUTTON_SECONDARY_CLASS} min-h-7 px-2 py-1 focus-ring`}
							aria-label={isFullscreen ? 'Thu nhỏ khung đồ thị' : 'Xem đồ thị toàn màn hình'}
						>
							{isFullscreen ? <Minimize2 size={13} aria-hidden="true" /> : <Maximize2 size={13} aria-hidden="true" />}
						</button>
					</div>
				</div>

				{/* Graph Canvas Viewport */}
				<div className={isFullscreen ? 'relative min-h-0 flex-1' : 'relative'}>
					<div
						ref={containerRef}
						aria-label="Khung vẽ đồ thị mạng lưới liên kết"
						className={isFullscreen ? 'h-full w-full' : compact ? 'h-[360px] w-full' : 'h-[540px] w-full'}
					/>

					{/* Hover Tooltip Overlay */}
					{hoverTooltip && (hoveredNode || hoveredEdge) && (
						<div
							role="tooltip"
							className="pointer-events-none absolute z-20 w-60 rounded-lg border border-dark-700 bg-dark-900/95 p-2.5 text-[11px] text-slate-200 shadow-lg backdrop-blur-sm"
							style={{
								left: `${Math.max(12, Math.min(hoverTooltip.x + 14, 520))}px`,
								top: `${Math.max(12, hoverTooltip.y - 12)}px`,
							}}
						>
							{hoveredNode ? (
								<div className="space-y-1">
									<div className="flex items-center justify-between gap-2">
										<span className="rounded bg-dark-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-300">
											{ENTITY_TYPE_LABELS[hoveredNode.entity_type]}
										</span>
										<span className="font-semibold text-slate-100">
											{RISK_STATUS_LABELS[hoveredNode.risk_status]}
										</span>
									</div>
									<p className="truncate font-mono text-xs font-semibold text-slate-100">
										{hoveredNode.entity_value}
									</p>
									<div className="grid grid-cols-2 gap-1 pt-0.5 font-mono text-[10px] tabular-nums text-slate-300">
										<span>
											GD gắn cờ: {hoveredNode.flagged_tx_count}/{hoveredNode.tx_count}
										</span>
										<span>AI max: {formatNumber(hoveredNode.max_model_score, 3)}</span>
										{hoveredNode.entity_type !== 'USER_ID' && (
											<span>Tài khoản: {hoveredNode.distinct_users}</span>
										)}
										{hoveredNode.is_seed && <span className="text-brand-300">Hạt giống</span>}
										{hoveredNode.is_blacklisted && <span className="text-rose-300">Đã chặn</span>}
									</div>
									<p className="pt-0.5 text-[10px] text-slate-400">
										Nhấp để xem chi tiết • Nhấp đúp để mở rộng
									</p>
								</div>
							) : hoveredEdge ? (
								<div className="space-y-1">
									<p className="truncate font-mono font-semibold text-slate-100">
										{hoveredEdge.user_id} → {hoveredEdge.entity_value}
									</p>
									<div className="grid grid-cols-2 gap-1 font-mono text-[10px] tabular-nums text-slate-300">
										<span>Giao dịch: {hoveredEdge.tx_count}</span>
										<span>Gắn cờ: {hoveredEdge.flagged_tx_count}</span>
										<span>Tổng tiền: {formatCurrencyAmount(hoveredEdge.total_amount)}</span>
										<span>AI max: {formatNumber(hoveredEdge.max_model_score, 3)}</span>
									</div>
									<p className="pt-0.5 text-[10px] text-slate-400">Nhấp để soi giao dịch trên cạnh</p>
								</div>
							) : null}
						</div>
					)}

					{/* Bottom Floating Legend Overlay */}
					<div className="absolute bottom-3 left-3 z-10 max-w-[calc(100%-24px)] rounded-lg border border-dark-700/80 bg-dark-900/90 px-2.5 py-1.5 text-[10px] text-slate-300 backdrop-blur-sm">
						<div className="flex items-center justify-between gap-3">
							<div className="flex flex-wrap items-center gap-x-3 gap-y-1">
								<span className="inline-flex items-center gap-1">
									<span className="h-2 w-2 rounded-full bg-rose-500" aria-hidden="true" />
									<span>Nguy hiểm</span>
								</span>
								<span className="inline-flex items-center gap-1">
									<span className="h-2 w-2 rounded-full bg-amber-500" aria-hidden="true" />
									<span>Cảnh báo</span>
								</span>
								<span className="inline-flex items-center gap-1">
									<span className="h-2 w-2 rounded-full bg-slate-500" aria-hidden="true" />
									<span>Bình thường</span>
								</span>
								<span className="inline-flex items-center gap-1">
									<span className="h-2 w-2 rounded-full border border-brand-400 bg-transparent" aria-hidden="true" />
									<span>Hạt giống / Chọn</span>
								</span>
							</div>
							<button
								type="button"
								onClick={() => setShowLegend((prev) => !prev)}
								className="shrink-0 text-[10px] font-medium text-slate-400 hover:text-slate-200 cursor-pointer focus-ring rounded"
								aria-expanded={showLegend}
							>
								{showLegend ? 'Thu gọn' : 'Hình dạng'}
							</button>
						</div>

						{showLegend && (
							<div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-dark-800 pt-1.5 text-slate-400">
								{(['USER_ID', 'DEVICE_ID', 'IP_ADDRESS', 'CARD_ID', 'MERCHANT_ID'] as EntityType[]).map(
									(etype) => (
										<span key={etype} className="inline-flex items-center gap-1">
											<EntityShapeLegendIcon type={etype} />
											<span>{ENTITY_TYPE_LABELS[etype]}</span>
										</span>
									)
								)}
							</div>
						)}
					</div>
				</div>
			</div>

			{/* Accessible, searchable keyboard & inspection directory synced with the Cytoscape graph */}
			<div className="rounded-xl border border-dark-700/80 bg-dark-950/60">
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-dark-800 px-3 py-2">
					<div className="flex min-w-[200px] flex-1 items-center gap-2">
						<Search size={13} className="shrink-0 text-slate-400" aria-hidden="true" />
						<input
							type="text"
							value={directoryFilter}
							onChange={(e) => setDirectoryFilter(e.target.value)}
							placeholder="Lọc nhanh nút hoặc cạnh trong đồ thị..."
							aria-label="Lọc nhanh nút hoặc cạnh trong đồ thị"
							className="w-full min-w-0 bg-transparent text-xs text-slate-100 placeholder:text-slate-500 focus:outline-none"
						/>
					</div>

					<div className="flex flex-wrap items-center gap-1.5">
						{onSelectNodes && riskyVisibleIds.length > 0 && (
							<button
								type="button"
								onClick={() => onSelectNodes(riskyVisibleIds)}
								className="rounded border border-amber-500/40 bg-amber-950/30 px-2 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-900/40 cursor-pointer focus-ring"
							>
								Chọn nút rủi ro ({riskyVisibleIds.length})
							</button>
						)}
						{onClearSelection && selectedNodeIds.length > 0 && (
							<button
								type="button"
								onClick={onClearSelection}
								className="rounded border border-dark-700 bg-dark-850 px-2 py-1 text-[11px] text-slate-300 hover:bg-dark-800 cursor-pointer focus-ring"
							>
								Bỏ chọn ({selectedNodeIds.length})
							</button>
						)}
						<button
							type="button"
							onClick={() => setShowDirectory((prev) => !prev)}
							aria-expanded={showDirectory}
							className="inline-flex items-center gap-1 rounded border border-dark-700 bg-dark-850 px-2 py-1 text-[11px] text-slate-300 hover:bg-dark-800 cursor-pointer focus-ring"
						>
							<span>{showDirectory ? 'Thu gọn danh sách' : 'Hiện danh sách'}</span>
							{showDirectory ? <ChevronUp size={12} aria-hidden="true" /> : <ChevronDown size={12} aria-hidden="true" />}
						</button>
					</div>
				</div>

				{showDirectory && (
					<div className="grid gap-3 p-3 md:grid-cols-2">
						<div className="min-w-0">
							<p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
								Nút trên đồ thị ({filteredDirectoryNodes.length})
							</p>
							<ul className="max-h-56 space-y-1.5 overflow-y-auto pr-1 text-xs">
								{filteredDirectoryNodes.map((node) => {
									const isSelected = selectedNodeIds.includes(node.id);
									const isFocused = focusedNodeId === node.id;
									const dotColor =
										node.risk_status === 'CRITICAL'
											? 'bg-rose-500'
											: node.risk_status === 'WARNING'
												? 'bg-amber-500'
												: 'bg-slate-500';
									return (
										<li
											key={node.id}
											className={`flex items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 ${
												isFocused
													? 'border-brand-500/60 bg-brand-950/20'
													: 'border-dark-800 bg-dark-900/70'
											}`}
										>
											<div className="flex min-w-0 flex-1 items-center gap-2">
												<input
													type="checkbox"
													checked={isSelected}
													onChange={() => onToggleNodeSelect(node.id)}
													aria-label={`Chọn nút ${node.id}`}
													className="shrink-0 cursor-pointer"
												/>
												<span className={`h-2 w-2 shrink-0 rounded-full ${dotColor}`} aria-hidden="true" />
												<button
													type="button"
													onClick={() => focusAndCenterNode(node.id)}
													className="min-w-0 flex-1 truncate text-left font-mono text-slate-100 hover:text-brand-300 cursor-pointer focus-ring rounded"
												>
													<span className="mr-1.5 rounded bg-dark-800 px-1.5 py-0.5 text-[10px] text-slate-300">
														{ENTITY_TYPE_LABELS[node.entity_type]}
													</span>
													<span>{node.label}</span>
												</button>
											</div>
											<div className="flex shrink-0 items-center gap-1.5">
												<span className="font-mono text-[10px] tabular-nums text-slate-400">
													{node.flagged_tx_count}/{node.tx_count}
												</span>
												<button
													type="button"
													onClick={() => onExpandNode(node)}
													aria-label={`Mở rộng ${node.id}`}
													className="inline-flex items-center gap-1 rounded border border-dark-700 bg-dark-850 px-2 py-0.5 text-[11px] text-slate-200 hover:bg-dark-800 cursor-pointer focus-ring"
												>
													<Expand size={11} aria-hidden="true" />
													<span>+1 hop</span>
												</button>
											</div>
										</li>
									);
								})}
							</ul>
						</div>

						<div className="min-w-0">
							<p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
								Cạnh liên kết ({filteredDirectoryEdges.length})
							</p>
							<ul className="max-h-56 space-y-1.5 overflow-y-auto pr-1 text-xs">
								{filteredDirectoryEdges.map((edge) => (
									<li key={edge.id}>
										<button
											type="button"
											onClick={() => onSelectEdge(edge)}
											aria-label={`Xem cạnh ${edge.user_id} -> ${edge.entity_value}`}
											className={`flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-left transition-colors cursor-pointer focus-ring ${
												selectedEdgeId === edge.id
													? 'border-brand-500/60 bg-brand-950/20 text-brand-200'
													: 'border-dark-800 bg-dark-900/70 text-slate-200 hover:bg-dark-800'
											}`}
										>
											<span className="truncate font-mono">
												{edge.user_id} → {edge.entity_value}
											</span>
											<span className="shrink-0 font-mono text-[11px] tabular-nums text-slate-400">
												{formatNumber(edge.tx_count, 0)} GD &bull; {formatCurrencyAmount(edge.total_amount)}
											</span>
										</button>
									</li>
								))}
							</ul>
						</div>
					</div>
				)}
			</div>
		</div>
	);
}
