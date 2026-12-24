import React from 'react';
import {
	Bar,
	BarChart,
	CartesianGrid,
	Cell,
	Legend,
	Line,
	LineChart,
	Pie,
	PieChart,
	ResponsiveContainer,
	Tooltip,
	XAxis,
	YAxis,
} from 'recharts';
import { useTheme } from '@/hooks';
import type { CustomReportColumn, CustomReportResult, CustomReportSpec } from '@/types';
import { buildChartDataset, formatCustomValue } from '@/utils/customReport';

interface CustomReportChartProps {
	result?: CustomReportResult;
	spec?: CustomReportSpec;
	isRunning: boolean;
	error?: string | null;
}

const SmallSampleBadge: React.FC = () => (
	<span
		className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-300"
		title="Số mẫu có nhãn nhỏ hơn ngưỡng tin cậy; không nên kết luận từ dòng này."
	>
		Mẫu nhỏ
	</span>
);

const MeasureChart: React.FC<{
	result: CustomReportResult;
	spec: CustomReportSpec;
	measure: CustomReportColumn;
	dimensions: CustomReportColumn[];
}> = ({ result, spec, measure, dimensions }) => {
	const { chartTokens } = useTheme();
	const dimensionKeys = dimensions.map((d) => d.key);
	const { data, series } = buildChartDataset(result.rows, dimensionKeys, measure.key);
	const seriesLabel = (name: string) => (name === measure.key ? measure.label : name);
	const title = `${measure.label} theo ${dimensions.map((d) => d.label).join(' × ')}`;
	const chartName = spec.chart_type === 'LINE' ? 'Biểu đồ đường' : spec.chart_type === 'PIE' ? 'Biểu đồ tròn' : 'Biểu đồ cột';
	const tickFormatter = (v: number) => formatCustomValue(v, measure.format);
	const tooltipStyle = {
		backgroundColor: chartTokens.tooltipBg,
		borderColor: chartTokens.tooltipBorder,
		color: chartTokens.tooltipText,
		borderRadius: '0.5rem',
		fontSize: '12px',
	};
	const tooltipFormatter = (value: unknown) => formatCustomValue(typeof value === 'number' ? value : null, measure.format);

	return (
		<figure className="space-y-2">
			<figcaption className="text-xs font-semibold text-slate-200">{title}</figcaption>
			<div
				role="img"
				aria-label={`${chartName}: ${title} (${data.length} nhóm)`}
				className="h-64 w-full rounded-lg border border-dark-800 bg-dark-950 p-2"
			>
				<ResponsiveContainer width="100%" height="100%">
					{spec.chart_type === 'PIE' ? (
						<PieChart>
							<Pie data={data} dataKey={measure.key} nameKey="x" outerRadius="80%" label>
								{data.map((_, i) => (
									<Cell key={i} fill={chartTokens.series[i % chartTokens.series.length]} />
								))}
							</Pie>
							<Tooltip contentStyle={tooltipStyle} formatter={tooltipFormatter} />
							<Legend wrapperStyle={{ fontSize: '12px' }} />
						</PieChart>
					) : spec.chart_type === 'LINE' ? (
						<LineChart data={data} margin={{ top: 10, right: 16, left: 8, bottom: 5 }}>
							<CartesianGrid strokeDasharray="3 3" stroke={chartTokens.gridSubtleStroke} />
							<XAxis dataKey="x" stroke={chartTokens.axisStroke} tick={{ fontSize: 11 }} />
							<YAxis stroke={chartTokens.axisStroke} tick={{ fontSize: 11 }} tickFormatter={tickFormatter} />
							<Tooltip contentStyle={tooltipStyle} formatter={tooltipFormatter} />
							{series.length > 1 && <Legend wrapperStyle={{ fontSize: '12px' }} />}
							{series.map((name, i) => (
								<Line
									key={name}
									type="monotone"
									dataKey={name}
									name={seriesLabel(name)}
									stroke={chartTokens.series[i % chartTokens.series.length]}
									strokeWidth={2}
									dot={{ r: 3 }}
									connectNulls
								/>
							))}
						</LineChart>
					) : (
						<BarChart data={data} margin={{ top: 10, right: 16, left: 8, bottom: 5 }}>
							<CartesianGrid strokeDasharray="3 3" stroke={chartTokens.gridSubtleStroke} />
							<XAxis dataKey="x" stroke={chartTokens.axisStroke} tick={{ fontSize: 11 }} />
							<YAxis stroke={chartTokens.axisStroke} tick={{ fontSize: 11 }} tickFormatter={tickFormatter} />
							<Tooltip contentStyle={tooltipStyle} formatter={tooltipFormatter} />
							{series.length > 1 && <Legend wrapperStyle={{ fontSize: '12px' }} />}
							{series.map((name, i) => (
								<Bar
									key={name}
									dataKey={name}
									name={seriesLabel(name)}
									fill={chartTokens.series[i % chartTokens.series.length]}
									radius={[4, 4, 0, 0]}
								/>
							))}
						</BarChart>
					)}
				</ResponsiveContainer>
			</div>
		</figure>
	);
};

export const CustomReportChart: React.FC<CustomReportChartProps> = ({ result, spec, isRunning, error }) => {
	if (error) {
		return (
			<div role="alert" className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-200">
				{error}
			</div>
		);
	}
	if (!result || !spec) {
		return (
			<div className="flex h-64 items-center justify-center rounded-xl border border-dark-700/80 bg-dark-900 text-xs text-slate-400">
				{isRunning ? 'Đang tính toán báo cáo...' : 'Chọn chỉ số, chiều phân tích rồi bấm “Chạy báo cáo” để xem kết quả.'}
			</div>
		);
	}

	const dimensions = result.columns.filter((c) => c.kind === 'dimension');
	const measures = result.columns.filter((c) => c.kind === 'measure');
	const hasSmallSample = result.rows.some((row) => row.is_small_sample);

	return (
		<div className="space-y-4 rounded-xl border border-dark-700/80 bg-dark-900 p-4" aria-busy={isRunning}>
			{result.truncated && (
				<p role="status" className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
					Kết quả bị cắt: chỉ hiển thị {result.row_limit} dòng đầu. Thu hẹp bộ lọc hoặc tăng giới hạn số dòng để xem thêm.
				</p>
			)}

			{result.rows.length === 0 ? (
				<div className="flex h-40 items-center justify-center text-xs text-slate-400">
					Không có dữ liệu phù hợp với cấu hình và phạm vi phân tích hiện tại.
				</div>
			) : (
				<>
					{spec.chart_type === 'KPI' && (
						<dl className="grid grid-cols-1 gap-3 sm:grid-cols-3">
							{measures.map((measure) => (
								<div key={measure.key} className="rounded-lg border border-dark-800 bg-dark-950 p-3">
									<dt className="text-[11px] font-medium uppercase tracking-wide text-slate-400">{measure.label}</dt>
									<dd className="mt-1 font-mono text-xl font-semibold tabular-nums text-slate-100">
										{formatCustomValue(result.rows[0][measure.key], measure.format)}
									</dd>
									{result.rows[0].is_small_sample && (
										<div className="mt-1">
											<SmallSampleBadge />
										</div>
									)}
								</div>
							))}
						</dl>
					)}

					{(spec.chart_type === 'BAR' || spec.chart_type === 'LINE' || spec.chart_type === 'PIE') && (
						<div className="space-y-4">
							{measures.map((measure) => (
								<MeasureChart key={measure.key} result={result} spec={spec} measure={measure} dimensions={dimensions} />
							))}
							{dimensions.length > 1 && (
								<p className="text-[11px] text-slate-500">
									Với 2 chiều, mỗi giá trị của chiều thứ hai là một chuỗi riêng trong biểu đồ.
								</p>
							)}
						</div>
					)}

					<details open={spec.chart_type === 'TABLE'} className="group">
						<summary className="cursor-pointer text-xs font-medium text-slate-300 hover:text-slate-100">
							{spec.chart_type === 'TABLE' ? 'Dữ liệu báo cáo' : 'Xem dữ liệu dạng bảng'}
						</summary>
						<div className="mt-2 overflow-x-auto">
							<table aria-label="Dữ liệu báo cáo" className="w-full text-left text-xs">
								<caption className="sr-only">Bảng dữ liệu chi tiết báo cáo tùy chỉnh</caption>
								<thead>
									<tr className="border-b border-dark-700 text-[10px] font-medium uppercase tracking-wide text-slate-400">
										{result.columns.map((col) => (
											<th key={col.key} scope="col" className={`px-2 py-1.5 ${col.kind === 'measure' ? 'text-right' : ''}`}>
												{col.label}
											</th>
										))}
										{hasSmallSample && <th scope="col" className="px-2 py-1.5">Ghi chú</th>}
									</tr>
								</thead>
								<tbody>
									{result.rows.map((row, index) => (
										<tr key={index} className="border-b border-dark-800 text-slate-200">
											{result.columns.map((col) => (
												<td
													key={col.key}
													className={`px-2 py-1.5 ${col.kind === 'measure' ? 'text-right font-mono tabular-nums' : ''}`}
												>
													{formatCustomValue(row[col.key], col.format)}
												</td>
											))}
											{hasSmallSample && <td className="px-2 py-1.5">{row.is_small_sample && <SmallSampleBadge />}</td>}
										</tr>
									))}
								</tbody>
							</table>
						</div>
					</details>
				</>
			)}
			<p className="text-[11px] text-slate-500">
				Nguồn nhãn:{' '}
				{result.label_source === 'VERIFIED_ONLY' ? 'chỉ hồ sơ đã xác minh' : 'hồ sơ đã xác minh + nhãn tập dữ liệu'}.
			</p>
		</div>
	);
};
