import React, { useMemo, useState } from 'react';
import { useTheme } from '@/hooks/useTheme';

const DARK_COMPARISON_COLORS = [
	'#38bdf8',
	'#a78bfa',
	'#34d399',
	'#fbbf24',
	'#fb7185',
	'#2dd4bf',
	'#fb923c',
	'#f472b6',
];

const LIGHT_COMPARISON_COLORS = [
	'#2563eb',
	'#7c3aed',
	'#059669',
	'#d97706',
	'#e11d48',
	'#0891b2',
	'#ea580c',
	'#db2777',
];

export function getComparisonSeriesColor(index: number, isLight: boolean): string {
	const palette = isLight ? LIGHT_COMPARISON_COLORS : DARK_COMPARISON_COLORS;
	return palette[index % palette.length];
}

export interface CurveSeriesPoint {
	x: number;
	y: number;
}

export interface CurveSeriesItem {
	id: string;
	label: string;
	color: string;
	points: CurveSeriesPoint[];
}

export interface CurveMarker {
	x: number;
	y: number;
	color: string;
	label: string;
}

interface InteractiveLineChartProps {
	series: CurveSeriesItem[];
	xLabel: string;
	yLabel: string;
	xShortLabel?: string;
	xMax?: number;
	yMax?: number;
	width?: number;
	height?: number;
	diagRef?: boolean;
	hRef?: number | null;
	marker?: CurveMarker | null;
	emptyText?: string;
}

function interpolateSeriesY(points: CurveSeriesPoint[], targetX: number): number {
	if (points.length === 0) {
		return 0;
	}
	const sorted = [...points].sort((a, b) => a.x - b.x || a.y - b.y);
	if (targetX <= sorted[0].x) {
		return sorted[0].y;
	}
	const last = sorted[sorted.length - 1];
	if (targetX >= last.x) {
		return last.y;
	}
	for (let i = 1; i < sorted.length; i++) {
		if (sorted[i].x >= targetX) {
			const a = sorted[i - 1];
			const b = sorted[i];
			const span = b.x - a.x;
			const ratio = span > 0 ? (targetX - a.x) / span : 0;
			return a.y + (b.y - a.y) * ratio;
		}
	}
	return last.y;
}

export const InteractiveLineChart: React.FC<InteractiveLineChartProps> = ({
	series,
	xLabel,
	yLabel,
	xShortLabel,
	xMax = 1,
	yMax = 1,
	width = 560,
	height = 290,
	diagRef = false,
	hRef = null,
	marker = null,
	emptyText = 'Không có dữ liệu đường cong.',
}) => {
	const { chartTokens } = useTheme();
	const [hoverX, setHoverX] = useState<number | null>(null);
	const [tooltipPos, setTooltipPos] = useState<{ left: number; top: number }>({ left: 0, top: 0 });

	const validSeries = useMemo(
		() =>
			series
				.filter((s) => s.points.length > 0)
				.map((s) => ({
					...s,
					sortedPoints: [...s.points].sort((a, b) => a.x - b.x || a.y - b.y),
				})),
		[series]
	);

	if (validSeries.length === 0) {
		return (
			<div className="h-56 flex items-center justify-center rounded-lg border border-dark-800 bg-dark-950 text-xs text-slate-400">
				{emptyText}
			</div>
		);
	}

	const margin = { top: 18, right: 18, bottom: 44, left: 52 };
	const plotW = width - margin.left - margin.right;
	const plotH = height - margin.top - margin.bottom;
	const sx = (val: number) =>
		margin.left + (Math.max(0, Math.min(xMax, val)) / xMax) * plotW;
	const sy = (val: number) =>
		margin.top + plotH - (Math.max(0, Math.min(yMax, val)) / yMax) * plotH;

	const ticks = [0, 0.2, 0.4, 0.6, 0.8, 1];
	const diagMax = Math.min(xMax, yMax);

	const handleMouseMove = (event: React.MouseEvent<SVGRectElement>) => {
		const svg = event.currentTarget.ownerSVGElement;
		if (!svg) {
			return;
		}
		const rect = svg.getBoundingClientRect();
		if (rect.width <= 0) {
			return;
		}
		const mx = ((event.clientX - rect.left) / rect.width) * width;
		const valX = Math.max(0, Math.min(xMax, ((mx - margin.left) / plotW) * xMax));
		setHoverX(valX);
		setTooltipPos({
			left: Math.min(rect.width - 190, Math.max(8, event.clientX - rect.left + 12)),
			top: Math.max(8, event.clientY - rect.top - 12),
		});
	};

	const handleMouseLeave = () => {
		setHoverX(null);
	};

	return (
		<div className="relative w-full">
			<svg
				viewBox={`0 0 ${width} ${height}`}
				className="w-full h-auto block"
				style={{ maxHeight: `${height}px` }}
			>
				{ticks.map((t) => {
					const xv = t * xMax;
					const yv = t * yMax;
					const xPos = sx(xv);
					const yPos = sy(yv);
					return (
						<g key={t}>
							<line
								x1={margin.left}
								y1={yPos}
								x2={width - margin.right}
								y2={yPos}
								stroke={chartTokens.gridSubtleStroke}
								strokeDasharray="3 3"
							/>
							<text
								x={margin.left - 8}
								y={yPos + 4}
								textAnchor="end"
								fill={chartTokens.axisLabel}
								fontSize="12"
								className="font-mono tabular-nums"
							>
								{yv.toFixed(1)}
							</text>
							<line
								x1={xPos}
								y1={margin.top}
								x2={xPos}
								y2={height - margin.bottom}
								stroke={chartTokens.gridSubtleStroke}
								strokeDasharray="3 3"
							/>
							<text
								x={xPos}
								y={height - margin.bottom + 18}
								textAnchor="middle"
								fill={chartTokens.axisLabel}
								fontSize="12"
								className="font-mono tabular-nums"
							>
								{xMax < 1 ? `${(xv * 100).toFixed(0)}%` : xv.toFixed(1)}
							</text>
						</g>
					);
				})}

				<line
					x1={margin.left}
					y1={height - margin.bottom}
					x2={width - margin.right}
					y2={height - margin.bottom}
					stroke={chartTokens.axisStroke}
					strokeWidth="1.2"
				/>
				<line
					x1={margin.left}
					y1={margin.top}
					x2={margin.left}
					y2={height - margin.bottom}
					stroke={chartTokens.axisStroke}
					strokeWidth="1.2"
				/>

				{diagRef && (
					<line
						x1={sx(0)}
						y1={sy(0)}
						x2={sx(diagMax)}
						y2={sy(diagMax)}
						stroke={chartTokens.muted}
						strokeWidth="1.2"
						strokeDasharray="5 4"
					/>
				)}

				{!diagRef && hRef !== null && hRef >= 0 && hRef <= yMax && (
					<line
						x1={margin.left}
						y1={sy(hRef)}
						x2={width - margin.right}
						y2={sy(hRef)}
						stroke={chartTokens.muted}
						strokeWidth="1.2"
						strokeDasharray="5 4"
					/>
				)}

				{validSeries.map((item) => {
					const pathData = item.sortedPoints
						.map((p, idx) => `${idx === 0 ? 'M' : 'L'}${sx(p.x).toFixed(1)},${sy(p.y).toFixed(1)}`)
						.join(' ');
					return (
						<path
							key={item.id}
							d={pathData}
							fill="none"
							stroke={item.color}
							strokeWidth="2.2"
							strokeLinejoin="round"
							strokeLinecap="round"
						/>
					);
				})}

				{marker && (
					<g data-testid="operating-point-marker">
						<circle
							cx={sx(marker.x)}
							cy={sy(marker.y)}
							r="6"
							fill={chartTokens.tooltipBg}
							stroke={marker.color}
							strokeWidth="3"
						/>
						<text
							x={Math.min(width - margin.right - 36, sx(marker.x) + 10)}
							y={Math.max(margin.top + 14, sy(marker.y) - 10)}
							fill={chartTokens.tooltipText}
							stroke={chartTokens.tooltipBg}
							strokeWidth="4"
							strokeLinejoin="round"
							style={{ paintOrder: 'stroke fill' }}
							fontSize="12"
							fontWeight="600"
							className="font-mono tabular-nums"
						>
							{marker.label}
						</text>
					</g>
				)}

				{hoverX !== null && (
					<line
						x1={sx(hoverX)}
						y1={margin.top}
						x2={sx(hoverX)}
						y2={height - margin.bottom}
						stroke={chartTokens.muted}
						strokeWidth="1"
						strokeDasharray="3 2"
					/>
				)}

				<text
					x={margin.left + plotW / 2}
					y={height - 8}
					textAnchor="middle"
					fill={chartTokens.axisLabel}
					fontSize="12"
					fontWeight="500"
				>
					{xLabel}
				</text>
				<text
					x="15"
					y={margin.top + plotH / 2}
					textAnchor="middle"
					fill={chartTokens.axisLabel}
					fontSize="12"
					fontWeight="500"
					transform={`rotate(-90 15 ${margin.top + plotH / 2})`}
				>
					{yLabel}
				</text>

				<rect
					x={margin.left}
					y={margin.top}
					width={plotW}
					height={plotH}
					fill="transparent"
					style={{ cursor: 'crosshair' }}
					onMouseMove={handleMouseMove}
					onMouseLeave={handleMouseLeave}
				/>
			</svg>

			{hoverX !== null && (
				<div
					className="pointer-events-none absolute z-20 rounded-lg border px-2.5 py-2 text-xs shadow-lg min-w-[170px]"
					style={{
						left: `${Math.max(8, tooltipPos.left)}px`,
						top: `${tooltipPos.top}px`,
						backgroundColor: chartTokens.tooltipBg,
						borderColor: chartTokens.tooltipBorder,
						color: chartTokens.tooltipText,
					}}
				>
					<div
						className="font-semibold pb-1 mb-1 border-b font-mono tabular-nums"
						style={{ borderColor: chartTokens.gridSubtleStroke }}
					>
						{xShortLabel || xLabel}: {xMax < 1 ? `${(hoverX * 100).toFixed(1)}%` : hoverX.toFixed(2)}
					</div>
					<div className="space-y-0.5">
						{validSeries.map((item) => {
							const vy = interpolateSeriesY(item.sortedPoints, hoverX);
							return (
								<div key={item.id} className="flex items-center justify-between gap-3">
									<span className="flex items-center gap-1.5 truncate max-w-[120px]">
										<span
											className="w-2 h-2 rounded-full shrink-0"
											style={{ backgroundColor: item.color }}
										/>
										<span className="truncate">{item.label}</span>
									</span>
									<strong className="font-mono tabular-nums">{vy.toFixed(3)}</strong>
								</div>
							);
						})}
					</div>
				</div>
			)}
		</div>
	);
};

export interface GroupedBarSeries {
	id: string;
	label: string;
	color: string;
	values: Record<string, number | null>;
}

interface InteractiveGroupedBarChartProps {
	series: GroupedBarSeries[];
	buckets: string[];
	yLabel: string;
	emptyText?: string;
}

export const InteractiveGroupedBarChart: React.FC<InteractiveGroupedBarChartProps> = ({
	series,
	buckets,
	yLabel,
	emptyText = 'Chưa có dữ liệu Top-K cho các lượt chạy đã chọn.',
}) => {
	const { chartTokens } = useTheme();
	const [hovered, setHovered] = useState<{
		label: string;
		bucket: string;
		value: number;
		left: number;
		top: number;
	} | null>(null);

	const hasAnyData = useMemo(
		() =>
			series.some((s) =>
				buckets.some((k) => {
					const val = s.values[k];
					return typeof val === 'number' && Number.isFinite(val);
				})
			),
		[series, buckets]
	);

	if (!hasAnyData) {
		return (
			<div className="h-56 flex items-center justify-center rounded-lg border border-dark-800 bg-dark-950 text-xs text-slate-400">
				{emptyText}
			</div>
		);
	}

	const width = 560;
	const height = 285;
	const margin = { top: 18, right: 16, bottom: 42, left: 50 };
	const plotW = width - margin.left - margin.right;
	const plotH = height - margin.top - margin.bottom;
	const sy = (val: number) => margin.top + plotH - Math.max(0, Math.min(1, val)) * plotH;
	const groupW = plotW / Math.max(1, buckets.length);
	const innerW = groupW * 0.76;
	const barW = Math.max(8, innerW / Math.max(1, series.length) - 2);

	return (
		<div className="relative w-full">
			<svg
				viewBox={`0 0 ${width} ${height}`}
				className="w-full h-auto block"
				style={{ maxHeight: `${height}px` }}
				onMouseLeave={() => setHovered(null)}
			>
				{[0, 0.25, 0.5, 0.75, 1].map((t) => (
					<g key={t}>
						<line
							x1={margin.left}
							y1={sy(t)}
							x2={width - margin.right}
							y2={sy(t)}
							stroke={chartTokens.gridSubtleStroke}
							strokeDasharray="3 3"
						/>
						<text
							x={margin.left - 8}
							y={sy(t) + 4}
							textAnchor="end"
							fill={chartTokens.axisLabel}
							fontSize="12"
							className="font-mono tabular-nums"
						>
							{(t * 100).toFixed(0)}%
						</text>
					</g>
				))}
				<line
					x1={margin.left}
					y1={height - margin.bottom}
					x2={width - margin.right}
					y2={height - margin.bottom}
					stroke={chartTokens.axisStroke}
					strokeWidth="1.2"
				/>

				{buckets.map((bucket, bi) => {
					const gx = margin.left + bi * groupW + (groupW - innerW) / 2;
					return (
						<g key={bucket}>
							<text
								x={margin.left + bi * groupW + groupW / 2}
								y={height - margin.bottom + 19}
								textAnchor="middle"
								fill={chartTokens.axisLabel}
								fontSize="12"
								fontWeight="500"
							>
								Top {bucket}
							</text>
							{series.map((s, si) => {
								const raw = s.values[bucket];
								if (typeof raw !== 'number' || !Number.isFinite(raw)) {
									return null;
								}
								const x = gx + si * (barW + 2);
								const y = sy(raw);
								const h = Math.max(2, margin.top + plotH - y);
								return (
									<rect
										key={`${bucket}-${s.id}`}
										x={x}
										y={y}
										width={barW}
										height={h}
										rx="3"
										fill={s.color}
										style={{ cursor: 'pointer' }}
										onMouseMove={(event) => {
											const svg = event.currentTarget.ownerSVGElement;
											if (!svg) {
												return;
											}
											const rect = svg.getBoundingClientRect();
											setHovered({
												label: s.label,
												bucket,
												value: raw,
												left: Math.min(rect.width - 170, Math.max(8, event.clientX - rect.left + 10)),
												top: Math.max(8, event.clientY - rect.top - 48),
											});
										}}
									/>
								);
							})}
						</g>
					);
				})}

				<text
					x="15"
					y={margin.top + plotH / 2}
					textAnchor="middle"
					fill={chartTokens.axisLabel}
					fontSize="12"
					fontWeight="500"
					transform={`rotate(-90 15 ${margin.top + plotH / 2})`}
				>
					{yLabel}
				</text>
			</svg>

			{hovered && (
				<div
					className="pointer-events-none absolute z-20 rounded-lg border px-2.5 py-1.5 text-xs shadow-lg"
					style={{
						left: `${hovered.left}px`,
						top: `${hovered.top}px`,
						backgroundColor: chartTokens.tooltipBg,
						borderColor: chartTokens.tooltipBorder,
						color: chartTokens.tooltipText,
					}}
				>
					<div className="font-semibold">{hovered.label}</div>
					<div className="font-mono tabular-nums">
						Top {hovered.bucket}: {(hovered.value * 100).toFixed(1)}%
					</div>
				</div>
			)}
		</div>
	);
};

export interface TradeoffPoint {
	id: string;
	label: string;
	color: string;
	durationSeconds: number;
	prAuc: number;
	recallAtFpr1: number | null;
}

interface InteractiveTradeoffScatterProps {
	points: TradeoffPoint[];
	emptyText?: string;
}

export const InteractiveTradeoffScatter: React.FC<InteractiveTradeoffScatterProps> = ({
	points,
	emptyText = 'Cần dữ liệu PR-AUC và thời gian huấn luyện để hiển thị biểu đồ đánh đổi.',
}) => {
	const { chartTokens } = useTheme();
	const [hovered, setHovered] = useState<{
		point: TradeoffPoint;
		left: number;
		top: number;
	} | null>(null);

	if (points.length === 0) {
		return (
			<div className="h-56 flex items-center justify-center rounded-lg border border-dark-800 bg-dark-950 text-xs text-slate-400">
				{emptyText}
			</div>
		);
	}

	const width = 720;
	const height = 310;
	const margin = { top: 24, right: 32, bottom: 44, left: 56 };
	const plotW = width - margin.left - margin.right;
	const plotH = height - margin.top - margin.bottom;

	const rawMaxDur = Math.max(...points.map((p) => p.durationSeconds), 10);
	const maxDur = Math.max(20, Math.ceil((rawMaxDur * 1.18) / 10) * 10);
	const rawMinPr = Math.min(...points.map((p) => p.prAuc));
	const rawMaxPr = Math.max(...points.map((p) => p.prAuc));
	const minPr = Math.max(0, Math.floor((rawMinPr - 0.08) * 10) / 10);
	const maxPr = Math.min(1, Math.max(minPr + 0.2, Math.ceil((rawMaxPr + 0.06) * 10) / 10));

	const sx = (v: number) => margin.left + (v / maxDur) * plotW;
	const sy = (v: number) => margin.top + plotH - ((v - minPr) / Math.max(0.1, maxPr - minPr)) * plotH;

	const byDuration = [...points].sort((a, b) => a.durationSeconds - b.durationSeconds || b.prAuc - a.prAuc);
	const pareto: TradeoffPoint[] = [];
	let bestSoFar = -Infinity;
	for (const pt of byDuration) {
		if (pt.prAuc > bestSoFar + 1e-9) {
			pareto.push(pt);
			bestSoFar = pt.prAuc;
		}
	}
	const paretoPath = pareto
		.map((pt, idx) => `${idx === 0 ? 'M' : 'L'}${sx(pt.durationSeconds).toFixed(1)},${sy(pt.prAuc).toFixed(1)}`)
		.join(' ');

	return (
		<div className="relative w-full">
			<svg
				viewBox={`0 0 ${width} ${height}`}
				className="w-full h-auto block"
				style={{ maxHeight: `${height}px` }}
				onMouseLeave={() => setHovered(null)}
			>
				{[0, 0.25, 0.5, 0.75, 1].map((t) => {
					const yv = minPr + t * (maxPr - minPr);
					const xv = t * maxDur;
					return (
						<g key={t}>
							<line
								x1={margin.left}
								y1={sy(yv)}
								x2={width - margin.right}
								y2={sy(yv)}
								stroke={chartTokens.gridSubtleStroke}
								strokeDasharray="3 3"
							/>
							<text
								x={margin.left - 8}
								y={sy(yv) + 4}
								textAnchor="end"
								fill={chartTokens.axisLabel}
								fontSize="12"
								className="font-mono tabular-nums"
							>
								{yv.toFixed(2)}
							</text>
							<line
								x1={sx(xv)}
								y1={margin.top}
								x2={sx(xv)}
								y2={height - margin.bottom}
								stroke={chartTokens.gridSubtleStroke}
								strokeDasharray="3 3"
							/>
							<text
								x={sx(xv)}
								y={height - margin.bottom + 18}
								textAnchor="middle"
								fill={chartTokens.axisLabel}
								fontSize="12"
								className="font-mono tabular-nums"
							>
								{Math.round(xv)}s
							</text>
						</g>
					);
				})}

				<line
					x1={margin.left}
					y1={height - margin.bottom}
					x2={width - margin.right}
					y2={height - margin.bottom}
					stroke={chartTokens.axisStroke}
					strokeWidth="1.2"
				/>
				<line
					x1={margin.left}
					y1={margin.top}
					x2={margin.left}
					y2={height - margin.bottom}
					stroke={chartTokens.axisStroke}
					strokeWidth="1.2"
				/>

				{pareto.length >= 2 && (
					<path
						d={paretoPath}
						fill="none"
						stroke={chartTokens.success}
						strokeWidth="2"
						strokeDasharray="6 4"
					/>
				)}

				{points.map((pt) => {
					const radius = pt.recallAtFpr1 !== null ? 7 + pt.recallAtFpr1 * 11 : 10;
					const cx = sx(pt.durationSeconds);
					const cy = sy(pt.prAuc);
					return (
						<g
							key={pt.id}
							style={{ cursor: 'pointer' }}
							onMouseMove={(event) => {
								const svg = event.currentTarget.ownerSVGElement;
								if (!svg) {
									return;
								}
								const rect = svg.getBoundingClientRect();
								setHovered({
									point: pt,
									left: Math.min(rect.width - 190, Math.max(8, event.clientX - rect.left + 12)),
									top: Math.max(8, event.clientY - rect.top - 58),
								});
							}}
						>
							<circle
								cx={cx}
								cy={cy}
								r={radius}
								fill={pt.color}
								fillOpacity="0.84"
								stroke={chartTokens.tooltipBg}
								strokeWidth="2"
							/>
							<text
								x={cx}
								y={cy - radius - 5}
								textAnchor="middle"
								fill={chartTokens.tooltipText}
								stroke={chartTokens.tooltipBg}
								strokeWidth="3.5"
								strokeLinejoin="round"
								style={{ paintOrder: 'stroke fill' }}
								fontSize="12"
								fontWeight="600"
							>
								{pt.label}
							</text>
						</g>
					);
				})}

				<text
					x={margin.left + plotW / 2}
					y={height - 8}
					textAnchor="middle"
					fill={chartTokens.axisLabel}
					fontSize="12"
					fontWeight="500"
				>
					Thời gian huấn luyện (giây)
				</text>
				<text
					x="15"
					y={margin.top + plotH / 2}
					textAnchor="middle"
					fill={chartTokens.axisLabel}
					fontSize="12"
					fontWeight="500"
					transform={`rotate(-90 15 ${margin.top + plotH / 2})`}
				>
					PR-AUC
				</text>
			</svg>

			{hovered && (
				<div
					className="pointer-events-none absolute z-20 rounded-lg border px-2.5 py-2 text-xs shadow-lg min-w-[180px]"
					style={{
						left: `${hovered.left}px`,
						top: `${hovered.top}px`,
						backgroundColor: chartTokens.tooltipBg,
						borderColor: chartTokens.tooltipBorder,
						color: chartTokens.tooltipText,
					}}
				>
					<div className="font-semibold mb-1">{hovered.point.label}</div>
					<div className="font-mono tabular-nums space-y-0.5">
						<div>PR-AUC: {hovered.point.prAuc.toFixed(4)}</div>
						<div>Thời gian: {Math.round(hovered.point.durationSeconds)}s</div>
						<div>
							Recall @ FPR ≤ 1%:{' '}
							{hovered.point.recallAtFpr1 !== null
								? `${(hovered.point.recallAtFpr1 * 100).toFixed(1)}%`
								: '—'}
						</div>
					</div>
				</div>
			)}
		</div>
	);
};
