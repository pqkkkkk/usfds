import React from 'react';
import { Play, Plus, X } from 'lucide-react';
import type {
	CustomChartType,
	CustomFilterOp,
	CustomReportCatalog,
	CustomReportFilter,
	CustomReportSpec,
	CustomTimeGrain,
} from '@/types';
import { MetricInfoTooltip } from '../MetricInfoTooltip';

const CHART_LABELS: Record<CustomChartType, string> = {
	KPI: 'Thẻ KPI',
	BAR: 'Biểu đồ cột',
	LINE: 'Biểu đồ đường',
	PIE: 'Biểu đồ tròn',
	TABLE: 'Bảng',
};
const FORMAT_LABELS: Record<string, string> = {
	count: 'Đếm',
	currency: 'Tổng tiền ($)',
	rate: 'Tỷ lệ (0–100%)',
	score: 'Điểm (0–1)',
};
const OP_LABELS: Record<CustomFilterOp, string> = { eq: 'bằng', in: 'thuộc', not_in: 'không thuộc' };
const GRAIN_LABELS: Record<CustomTimeGrain, string> = { day: 'Theo ngày', week: 'Theo tuần', month: 'Theo tháng' };

const CONTROL_CLASS =
	'w-full bg-dark-950 border border-dark-700/80 rounded-lg px-2.5 py-1.5 text-xs text-slate-200 focus:outline-none focus:border-brand-500';
const SECTION_TITLE_CLASS = 'text-[11px] font-semibold uppercase tracking-wider text-slate-400';

interface CustomReportConfigPanelProps {
	catalog: CustomReportCatalog;
	draft: CustomReportSpec;
	issue: string | null;
	isRunning: boolean;
	onChange: (patch: Partial<CustomReportSpec>) => void;
	onRun: () => void;
}

export const CustomReportConfigPanel: React.FC<CustomReportConfigPanelProps> = ({
	catalog,
	draft,
	issue,
	isRunning,
	onChange,
	onRun,
}) => {
	const { limits } = catalog;
	const selectedColumns = [
		...draft.measures.map((key) => ({ key, label: catalog.measures.find((m) => m.key === key)?.label ?? key })),
		...draft.dimensions.map((key) => ({ key, label: catalog.dimensions.find((d) => d.key === key)?.label ?? key })),
	];

	const toggleMeasure = (key: string) => {
		const next = draft.measures.includes(key) ? draft.measures.filter((m) => m !== key) : [...draft.measures, key];
		onChange({ measures: next });
	};

	const setDimension = (slot: number, key: string) => {
		const next = [...draft.dimensions];
		if (key) {
			next[slot] = key;
		} else {
			next.splice(slot, 1);
		}
		onChange({ dimensions: next.filter(Boolean) });
	};

	const updateFilter = (index: number, patch: Partial<CustomReportFilter>) => {
		onChange({ filters: draft.filters.map((f, i) => (i === index ? { ...f, ...patch } : f)) });
	};
	const addFilter = () => {
		const first = catalog.dimensions[0];
		onChange({ filters: [...draft.filters, { dimension: first.key, op: 'in', values: [] }] });
	};

	return (
		<section className="space-y-4 rounded-xl border border-dark-700/80 bg-dark-900 p-3.5" aria-label="Cấu hình báo cáo">
			<div>
				<h3 className={SECTION_TITLE_CLASS}>Loại biểu đồ</h3>
				<div className="mt-2 flex flex-wrap gap-1.5">
					{catalog.chart_types.map((type) => (
						<button
							key={type}
							type="button"
							aria-pressed={draft.chart_type === type}
							onClick={() => onChange({ chart_type: type })}
							className={`rounded-md border px-2.5 py-1 text-xs font-medium cursor-pointer transition-colors ${
								draft.chart_type === type
									? 'border-brand-500 bg-brand-600 text-white'
									: 'border-dark-700 bg-dark-950 text-slate-300 hover:text-slate-100'
							}`}
						>
							{CHART_LABELS[type]}
						</button>
					))}
				</div>
			</div>

			<div>
				<h3 className={SECTION_TITLE_CLASS}>
					Chỉ số ({draft.measures.length}/{limits.max_measures})
				</h3>
				<ul className="mt-2 space-y-1">
					{catalog.measures.map((measure) => {
						const checked = draft.measures.includes(measure.key);
						return (
							<li key={measure.key} className="flex items-center gap-1.5">
								<label className="flex min-w-0 flex-1 items-center gap-2 text-xs text-slate-200 cursor-pointer">
									<input
										type="checkbox"
										checked={checked}
										disabled={!checked && draft.measures.length >= limits.max_measures}
										onChange={() => toggleMeasure(measure.key)}
										className="accent-brand-500"
									/>
									<span>{measure.label}</span>
								</label>
								{measure.requires_label && (
									<span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">Cần nhãn</span>
								)}
								<MetricInfoTooltip
									title={measure.label}
									formula={FORMAT_LABELS[measure.format] ?? measure.format}
									meaning={measure.description}
									benchmark={
										measure.has_sample_size
											? `Gắn cờ "Mẫu nhỏ" khi số mẫu có nhãn < ${limits.small_sample_threshold}.`
											: undefined
									}
								/>
							</li>
						);
					})}
				</ul>
			</div>

			<div className="space-y-2">
				<h3 className={SECTION_TITLE_CLASS}>Chiều phân tích</h3>
				{Array.from({ length: limits.max_dimensions }, (_, slot) => (
					<select
						key={slot}
						aria-label={`Chiều phân tích ${slot + 1}`}
						value={draft.dimensions[slot] ?? ''}
						disabled={slot > draft.dimensions.length}
						onChange={(e) => setDimension(slot, e.target.value)}
						className={CONTROL_CLASS}
					>
						<option value="">(Không dùng)</option>
						{catalog.dimensions.map((dim) => (
							<option
								key={dim.key}
								value={dim.key}
								disabled={draft.dimensions.includes(dim.key) && draft.dimensions[slot] !== dim.key}
							>
								{dim.label}
								{dim.high_cardinality ? ' (nhiều giá trị)' : ''}
							</option>
						))}
					</select>
				))}
				{draft.dimensions.includes('tx_date') && (
					<select
						aria-label="Độ chi tiết thời gian"
						value={draft.time_grain}
						onChange={(e) => onChange({ time_grain: e.target.value as CustomTimeGrain })}
						className={CONTROL_CLASS}
					>
						{catalog.time_grains.map((grain) => (
							<option key={grain} value={grain}>
								{GRAIN_LABELS[grain]}
							</option>
						))}
					</select>
				)}
			</div>

			<div className="space-y-2">
				<div className="flex items-center justify-between">
					<h3 className={SECTION_TITLE_CLASS}>
						Bộ lọc ({draft.filters.length}/{limits.max_filters})
					</h3>
					<button
						type="button"
						onClick={addFilter}
						disabled={draft.filters.length >= limits.max_filters}
						className="inline-flex items-center gap-1 rounded-md bg-dark-800 px-2 py-1 text-[11px] text-slate-300 hover:bg-dark-700 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer"
					>
						<Plus size={12} aria-hidden="true" />
						Thêm bộ lọc
					</button>
				</div>
				{draft.filters.map((filter, index) => {
					const dim = catalog.dimensions.find((d) => d.key === filter.dimension);
					return (
						<div key={index} className="space-y-1.5 rounded-lg border border-dark-700/80 bg-dark-950 p-2">
							<div className="flex items-center gap-1.5">
								<select
									aria-label={`Chiều lọc ${index + 1}`}
									value={filter.dimension}
									onChange={(e) => updateFilter(index, { dimension: e.target.value, values: [] })}
									className={CONTROL_CLASS}
								>
									{catalog.dimensions.map((d) => (
										<option key={d.key} value={d.key}>
											{d.label}
										</option>
									))}
								</select>
								<select
									aria-label={`Toán tử lọc ${index + 1}`}
									value={filter.op}
									onChange={(e) => updateFilter(index, { op: e.target.value as CustomFilterOp })}
									className={CONTROL_CLASS}
								>
									{catalog.filter_ops.map((op) => (
										<option key={op} value={op}>
											{OP_LABELS[op]}
										</option>
									))}
								</select>
								<button
									type="button"
									aria-label={`Xóa bộ lọc ${index + 1}`}
									onClick={() => onChange({ filters: draft.filters.filter((_, i) => i !== index) })}
									className="shrink-0 rounded p-1 text-slate-400 hover:text-rose-300 cursor-pointer"
								>
									<X size={13} aria-hidden="true" />
								</button>
							</div>
							<input
								key={filter.values.join('|')}
								type="text"
								aria-label={`Giá trị lọc ${index + 1}`}
								placeholder="Các giá trị, ngăn cách bằng dấu phẩy"
								defaultValue={filter.values.join(', ')}
								onBlur={(e) =>
									updateFilter(index, {
										values: e.target.value
											.split(',')
											.map((v) => v.trim())
											.filter(Boolean)
											.slice(0, limits.max_filter_values),
									})
								}
								className={`${CONTROL_CLASS} font-mono`}
							/>
							{dim?.options && (
								<div className="flex flex-wrap gap-1">
									{dim.options.map((option) => {
										const active = filter.values.includes(option.value);
										return (
											<button
												key={option.value}
												type="button"
												aria-pressed={active}
												onClick={() =>
													updateFilter(index, {
														values: active
															? filter.values.filter((v) => v !== option.value)
															: [...filter.values, option.value],
													})
												}
												className={`rounded border px-1.5 py-0.5 text-[10px] cursor-pointer ${
													active
														? 'border-brand-500 bg-brand-500/20 text-brand-200'
														: 'border-dark-700 text-slate-400 hover:text-slate-200'
												}`}
											>
												{option.label}
											</button>
										);
									})}
								</div>
							)}
						</div>
					);
				})}
			</div>

			<div className="grid grid-cols-2 gap-2">
				<label className="space-y-1">
					<span className={SECTION_TITLE_CLASS}>Sắp xếp</span>
					<select
						aria-label="Sắp xếp theo"
						value={draft.sort ? `${draft.sort.key}|${draft.sort.direction}` : ''}
						onChange={(e) => {
							const [key, direction] = e.target.value.split('|');
							onChange({ sort: key ? { key, direction: direction as 'asc' | 'desc' } : undefined });
						}}
						className={CONTROL_CLASS}
					>
						<option value="">Mặc định</option>
						{selectedColumns.flatMap((col) => [
							<option key={`${col.key}|desc`} value={`${col.key}|desc`}>
								{col.label} ↓
							</option>,
							<option key={`${col.key}|asc`} value={`${col.key}|asc`}>
								{col.label} ↑
							</option>,
						])}
					</select>
				</label>
				<label className="space-y-1">
					<span className={SECTION_TITLE_CLASS}>Số dòng tối đa</span>
					<input
						type="number"
						aria-label="Số dòng tối đa"
						min={1}
						max={limits.max_row_limit}
						value={draft.limit}
						onChange={(e) => {
							const value = Number(e.target.value);
							if (Number.isInteger(value)) {
								onChange({ limit: Math.min(Math.max(value, 1), limits.max_row_limit) });
							}
						}}
						className={`${CONTROL_CLASS} font-mono`}
					/>
				</label>
			</div>

			{issue && (
				<p role="status" className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-xs text-amber-200">
					{issue}
				</p>
			)}
			<button
				type="button"
				onClick={onRun}
				disabled={Boolean(issue) || isRunning}
				className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-brand-600 px-3 py-2 text-xs font-semibold text-white hover:bg-brand-500 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer"
			>
				<Play size={13} aria-hidden="true" />
				Chạy báo cáo
			</button>
		</section>
	);
};
