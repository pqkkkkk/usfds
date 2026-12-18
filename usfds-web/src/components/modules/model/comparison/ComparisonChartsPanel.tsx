import React, { useMemo } from 'react';
import { Activity, BarChart3 } from 'lucide-react';
import {
	Bar,
	BarChart,
	CartesianGrid,
	Legend,
	ResponsiveContainer,
	Tooltip,
	XAxis,
	YAxis,
} from 'recharts';
import { useTheme } from '@/hooks/useTheme';
import type { ComparableTrainingRunItem } from '@/types/model';

interface ComparisonChartsPanelProps {
	runs: ComparableTrainingRunItem[];
}

const DARK_SERIES_COLORS = [
	'#38bdf8',
	'#34d399',
	'#fbbf24',
	'#f472b6',
	'#a78bfa',
	'#fb7185',
	'#2dd4bf',
	'#fb923c',
];

const LIGHT_SERIES_COLORS = [
	'#0284c7',
	'#059669',
	'#d97706',
	'#db2777',
	'#7c3aed',
	'#e11d48',
	'#0d9488',
	'#ea580c',
];

function buildPolylinePoints(
	xs?: number[],
	ys?: number[],
	invertY = true
): string {
	if (!Array.isArray(xs) || !Array.isArray(ys) || xs.length === 0 || xs.length !== ys.length) {
		return '';
	}
	const pad = 16;
	const width = 280 - pad * 2;
	const height = 180 - pad * 2;
	return xs
		.map((rawX, idx) => {
			const xNorm = Math.max(0, Math.min(1, Number(rawX) || 0));
			const yNorm = Math.max(0, Math.min(1, Number(ys[idx]) || 0));
			const px = pad + xNorm * width;
			const py = invertY ? pad + (1 - yNorm) * height : pad + yNorm * height;
			return `${px.toFixed(1)},${py.toFixed(1)}`;
		})
		.join(' ');
}

export const ComparisonChartsPanel: React.FC<ComparisonChartsPanelProps> = ({ runs }) => {
	const { isLight, chartTokens } = useTheme();
	const seriesColors = isLight ? LIGHT_SERIES_COLORS : DARK_SERIES_COLORS;

	const pAtKChartData = useMemo(() => {
		const ks = ['50', '100', '200', '500'];
		return ks.map((k) => {
			const row: Record<string, string | number> = { k: `P@${k}` };
			runs.forEach((run) => {
				const entry = run.custom_metrics?.precision_at_k?.[k];
				if (entry && typeof entry.overall === 'number' && Number.isFinite(entry.overall)) {
					row[run.run_id] = Number(entry.overall.toFixed(4));
				}
			});
			return row;
		});
	}, [runs]);

	const hasAnyPAtK = useMemo(
		() => pAtKChartData.some((row) => Object.keys(row).length > 1),
		[pAtKChartData]
	);

	return (
		<div className="bg-dark-900 border border-dark-700/60 rounded-xl p-5 space-y-4">
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-dark-800 pb-3">
				<div className="flex items-center gap-2">
					<Activity className="w-4 h-4 text-brand-400" />
					<h2 className="text-xs font-bold uppercase tracking-wider text-slate-200">
						Biểu đồ chồng đường cong ROC / PR &amp; Precision@K
					</h2>
				</div>

				<div className="flex flex-wrap items-center gap-3">
					{runs.map((run, idx) => (
						<div key={run.run_id} className="inline-flex items-center gap-1.5 text-[11px] text-slate-300">
							<span
								className="w-2.5 h-2.5 rounded-full shrink-0"
								style={{ backgroundColor: seriesColors[idx % seriesColors.length] }}
							/>
							<span className="truncate max-w-[160px]" title={run.run_name}>
								{run.run_name}
							</span>
						</div>
					))}
				</div>
			</div>

			<div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
				{/* 1. ROC Curve */}
				<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-2">
					<div className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
						Đường cong ROC (TPR vs FPR)
					</div>
					<svg viewBox="0 0 280 180" className="w-full h-44">
						<line
							x1="16"
							y1="164"
							x2="264"
							y2="16"
							stroke={chartTokens.gridStroke}
							strokeDasharray="3 3"
							strokeWidth="1"
						/>
						<rect
							x="16"
							y="16"
							width="248"
							height="148"
							fill="none"
							stroke={chartTokens.axisStroke}
							strokeWidth="1"
						/>
						{runs.map((run, idx) => {
							const roc = run.custom_metrics?.roc_curve;
							const pts = buildPolylinePoints(roc?.fpr, roc?.tpr);
							if (!pts) {
								return null;
							}
							return (
								<polyline
									key={run.run_id}
									fill="none"
									stroke={seriesColors[idx % seriesColors.length]}
									strokeWidth="2"
									points={pts}
								/>
							);
						})}
					</svg>
				</div>

				{/* 2. PR Curve (Transaction) */}
				<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-2">
					<div className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
						Đường cong PR Giao dịch (Precision vs Recall)
					</div>
					<svg viewBox="0 0 280 180" className="w-full h-44">
						<rect
							x="16"
							y="16"
							width="248"
							height="148"
							fill="none"
							stroke={chartTokens.axisStroke}
							strokeWidth="1"
						/>
						{runs.map((run, idx) => {
							const pr = run.custom_metrics?.pr_curve;
							const pts = buildPolylinePoints(pr?.recall, pr?.precision);
							if (!pts) {
								return null;
							}
							return (
								<polyline
									key={run.run_id}
									fill="none"
									stroke={seriesColors[idx % seriesColors.length]}
									strokeWidth="2"
									points={pts}
								/>
							);
						})}
					</svg>
				</div>

				{/* 3. PR Curve (Card) */}
				<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-2">
					<div className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
						Đường cong PR theo Thẻ (AUC-PR Card)
					</div>
					{runs.some((r) => {
						const prc = r.custom_metrics?.pr_curve_card;
						return Array.isArray(prc?.recall) && prc.recall.length > 0 && prc.recall.length === prc.precision?.length;
					}) ? (
						<svg viewBox="0 0 280 180" className="w-full h-44">
							<rect
								x="16"
								y="16"
								width="248"
								height="148"
								fill="none"
								stroke={chartTokens.axisStroke}
								strokeWidth="1"
							/>
							{runs.map((run, idx) => {
								const prc = run.custom_metrics?.pr_curve_card;
								const pts = buildPolylinePoints(prc?.recall, prc?.precision);
								if (!pts) {
									return null;
								}
								return (
									<polyline
										key={run.run_id}
										fill="none"
										stroke={seriesColors[idx % seriesColors.length]}
										strokeWidth="2"
										points={pts}
									/>
								);
							})}
						</svg>
					) : (
						<div className="h-44 flex items-center justify-center text-xs text-slate-400">
							Chưa có dữ liệu đường cong PR theo thẻ ở các lượt chạy đã chọn.
						</div>
					)}
				</div>

				{/* 4. Precision@K grouped bar chart */}
				<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-2">
					<div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-slate-300">
						<BarChart3 className="w-3.5 h-3.5 text-brand-400" />
						<span>Precision@K (50 / 100 / 200 / 500)</span>
					</div>
					{hasAnyPAtK ? (
						<div className="w-full h-44 min-w-[200px]">
							<ResponsiveContainer width="100%" height={176}>
								<BarChart data={pAtKChartData} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
									<CartesianGrid stroke={chartTokens.gridStroke} strokeDasharray="3 3" />
									<XAxis
										dataKey="k"
										stroke={chartTokens.axisStroke}
										tick={{ fill: chartTokens.axisTick, fontSize: 10 }}
									/>
									<YAxis
										domain={[0, 1]}
										stroke={chartTokens.axisStroke}
										tick={{ fill: chartTokens.axisTick, fontSize: 10 }}
									/>
									<Tooltip
										contentStyle={{
											background: chartTokens.tooltipBg,
											borderColor: chartTokens.tooltipBorder,
											color: chartTokens.tooltipText,
											fontSize: 11,
										}}
									/>
									<Legend wrapperStyle={{ fontSize: 10 }} />
									{runs.map((run, idx) => (
										<Bar
											key={run.run_id}
											dataKey={run.run_id}
											name={run.run_name}
											fill={seriesColors[idx % seriesColors.length]}
											radius={[3, 3, 0, 0]}
										/>
									))}
								</BarChart>
							</ResponsiveContainer>
						</div>
					) : (
						<div className="h-44 flex items-center justify-center text-xs text-slate-400">
							Chưa có dữ liệu Precision@K cho các lượt chạy đã chọn.
						</div>
					)}
				</div>
			</div>
		</div>
	);
};
