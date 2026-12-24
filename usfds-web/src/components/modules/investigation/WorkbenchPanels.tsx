import { useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, ArrowRight, Clock, Search } from 'lucide-react';
import {
	Bar,
	BarChart,
	CartesianGrid,
	Cell,
	Legend,
	ResponsiveContainer,
	Scatter,
	ScatterChart,
	Tooltip,
	XAxis,
	YAxis,
} from 'recharts';
import type { Workbench } from '../../../types/investigation';
import { useTheme } from '../../../hooks/useTheme';
import {
	INPUT_CLASS,
	ScoreBar,
	StatusBadge,
	formatCurrencyAmount,
	formatDateTime,
	formatLabel,
	formatNumber,
} from './investigationShared';

export function EvidenceTabPanel({
	data,
	onOpenBehaviorTab,
}: {
	data: Workbench;
	onOpenBehaviorTab: () => void;
}) {
	const { case: item, profile } = data;
	const { chartTokens } = useTheme();

	const contributions = item.feature_contributions.map((feature) => ({
		...feature,
		display_name:
			feature.feature_name.length > 26
				? `${feature.feature_name.slice(0, 23)}...`
				: feature.feature_name,
		formatted_label: `${feature.feature_name} = ${String(feature.feature_value ?? 'null')}`,
	}));

	const anomalousFields = profile.comparison.filter((row) => row.is_anomalous);

	return (
		<div className="min-w-0 space-y-4">
			{profile.cold_start && (
				<div className="flex items-start gap-2.5 rounded-xl border border-amber-500/40 bg-amber-950/30 px-4 py-3 text-xs text-amber-200">
					<AlertTriangle size={15} className="mt-0.5 shrink-0 text-amber-400" aria-hidden="true" />
					<div>
						<p className="font-semibold text-amber-200">Tài khoản mới / Chưa có lịch sử giao dịch</p>
						<p className="mt-0.5 text-[11px] text-amber-300/90">
							Chưa có lịch sử người dùng trong khoảng thời gian đã chọn — đang đối chiếu với đường cơ sở toàn quần thể.
						</p>
					</div>
				</div>
			)}

			{anomalousFields.length > 0 && (
				<div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-500/35 bg-rose-950/25 px-4 py-3 text-xs">
					<div className="flex min-w-0 flex-wrap items-center gap-2">
						<AlertTriangle size={15} className="shrink-0 text-rose-400" aria-hidden="true" />
						<span className="font-semibold text-rose-200">
							Phát hiện {anomalousFields.length} điểm bất thường so với hành vi gốc:
						</span>
						<div className="flex flex-wrap gap-1.5">
							{anomalousFields.map((row) => (
								<span
									key={row.field}
									className="rounded border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 font-mono text-[11px] text-rose-300"
								>
									{formatLabel(row.field)}
								</span>
							))}
						</div>
					</div>
					<button
						type="button"
						onClick={onOpenBehaviorTab}
						className="inline-flex shrink-0 items-center gap-1 text-xs font-semibold text-brand-400 hover:underline focus-ring rounded"
					>
						<span>Xem chi tiết hành vi</span>
						<ArrowRight size={13} aria-hidden="true" />
					</button>
				</div>
			)}

			<section className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
				<div className="flex flex-wrap items-center justify-between gap-3 border-b border-dark-800 px-4 py-3">
					<div className="min-w-0">
						<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
							Giải thích mô hình AI (SHAP)
						</h2>
						<p className="mt-0.5 text-[11px] text-slate-400">
							{item.model_version_id
								? `Phiên bản mô hình: ${item.model_version_id.slice(0, 8)}...`
								: 'Chỉ phát hiện bằng động cơ luật'}
						</p>
					</div>
					<div className="flex items-center gap-3">
						<StatusBadge value={item.final_action} />
						<div className="w-40">
							<ScoreBar score={item.model_score} />
						</div>
					</div>
				</div>

				<div className="p-4">
					{contributions.length > 0 ? (
						<div
							className="h-64 min-w-0"
							role="img"
							aria-label="Biểu đồ đóng góp đặc trưng cục bộ SHAP"
						>
							<ResponsiveContainer width="100%" height="100%">
								<BarChart
									data={contributions}
									layout="vertical"
									margin={{ left: 4, right: 20, top: 4, bottom: 4 }}
								>
									<CartesianGrid stroke={chartTokens.gridStroke} horizontal={false} />
									<XAxis
										type="number"
										stroke={chartTokens.axisStroke}
										tick={{ fill: chartTokens.axisTick, fontSize: 11 }}
									/>
									<YAxis
										type="category"
										dataKey="display_name"
										width={165}
										stroke={chartTokens.axisStroke}
										tick={{ fill: chartTokens.axisTick, fontSize: 11 }}
									/>
									<Tooltip
										formatter={(value, _name, itemPayload) => [
											`${Number(value) >= 0 ? '+' : ''}${Number(value).toFixed(4)}`,
											itemPayload?.payload?.formatted_label || 'Đóng góp',
										]}
										contentStyle={{
											background: chartTokens.tooltipBg,
											borderColor: chartTokens.tooltipBorder,
											color: chartTokens.tooltipText,
											fontSize: '12px',
										}}
									/>
									<Bar dataKey="contribution" isAnimationActive={false}>
										{contributions.map((feature, index) => (
											<Cell
												key={index}
												fill={
													feature.contribution > 0
														? 'rgb(var(--tw-red-400))'
														: 'rgb(var(--tw-emerald-400))'
												}
											/>
										))}
									</Bar>
								</BarChart>
							</ResponsiveContainer>
						</div>
					) : (
						<p className="py-4 text-center text-xs text-slate-400">
							Chưa có giải thích mô hình cục bộ (SHAP) cho giao dịch này.
						</p>
					)}
				</div>
			</section>

			<section className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
				<div className="flex items-center justify-between gap-2 border-b border-dark-800 px-4 py-3">
					<div>
						<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
							Luật phát hiện đã kích hoạt ({item.triggered_rules.length})
						</h2>
						<p className="mt-0.5 text-[11px] text-slate-400">
							Ảnh chụp các luật nghiệp vụ đã khớp tại thời điểm phát hiện
						</p>
					</div>
				</div>

				{item.triggered_rules.length > 0 ? (
					<ul className="divide-y divide-dark-800">
						{item.triggered_rules.map((rule) => (
							<li key={rule.rule_version_id} className="space-y-2 px-4 py-3.5 text-xs">
								<div className="flex flex-wrap items-center justify-between gap-2">
									<div className="min-w-0">
										<span className="font-mono font-bold text-brand-300">
											{rule.rule_code}
										</span>
										<span className="ml-2 font-mono text-[11px] text-slate-400">
											v{rule.version_number}
										</span>
										{rule.rule_name && (
											<span className="ml-2 text-slate-200">— {rule.rule_name}</span>
										)}
									</div>
									<StatusBadge value={rule.action} />
								</div>
								<p className="break-words text-slate-300">{rule.trigger_reason}</p>
								{rule.matched_clauses?.length > 0 && (
									<div className="space-y-1 rounded-lg border border-dark-800 bg-dark-950/70 px-3 py-2">
										{rule.matched_clauses.map((clause, index) => (
											<p
												key={index}
												className="break-all font-mono text-[11px] text-amber-200"
											>
												{clause}
											</p>
										))}
									</div>
								)}
							</li>
						))}
					</ul>
				) : (
					<p className="px-4 py-6 text-center text-xs text-slate-400">
						Không có luật nào kích hoạt trong ảnh chụp giao dịch này.
					</p>
				)}
			</section>

			{item.decision_evidence && (
				<section className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
					<div className="border-b border-dark-800 px-4 py-3">
						<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
							Bằng chứng Quyết định Kết hợp (Decision Engine)
						</h2>
					</div>
					<div className="space-y-3 p-4 text-xs">
						{item.decision_evidence.watchlist_hit && (
							<div className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-rose-200">
								<span className="font-semibold">
									Khớp Entity Blacklist ({item.decision_evidence.watchlist_hit.entity_type}):
								</span>{' '}
								<span className="font-mono">{item.decision_evidence.watchlist_hit.entity_value}</span>
								{item.decision_evidence.watchlist_hit.reason && (
									<span className="ml-2 text-rose-300/90">
										— {item.decision_evidence.watchlist_hit.reason}
									</span>
								)}
							</div>
						)}
						<div className="flex flex-wrap gap-4 font-mono text-[11px] text-slate-300">
							{item.decision_evidence.rule_risk_score != null && (
								<span>Điểm Rule Risk: {item.decision_evidence.rule_risk_score.toFixed(1)}</span>
							)}
							{item.decision_evidence.unified_risk_score != null && (
								<span className="font-bold text-brand-300">
									Unified Risk Score: {item.decision_evidence.unified_risk_score.toFixed(1)}
								</span>
							)}
						</div>
						{item.decision_evidence.model_scores_breakdown?.length > 0 && (
							<div className="space-y-1.5">
								{item.decision_evidence.model_scores_breakdown.map((mb) => (
									<div
										key={mb.model_version_id}
										className="flex items-center justify-between gap-2 rounded-lg border border-dark-800 bg-dark-950/70 px-3 py-2 font-mono text-[11px]"
									>
										<span className="text-slate-200">
											{mb.model_name || mb.model_version_id.slice(0, 8)} ({mb.role || 'ACTIVE'})
										</span>
										<span className="text-slate-300">
											raw={mb.raw_score.toFixed(3)} • cal={mb.calibrated_score.toFixed(3)}
										</span>
									</div>
								))}
							</div>
						)}
						{item.decision_evidence.decision_trace && (
							<div className="rounded-lg border border-dark-800 bg-dark-950/70 px-3 py-2 font-mono text-[11px] text-slate-400 break-words">
								{JSON.stringify(item.decision_evidence.decision_trace)}
							</div>
						)}
					</div>
				</section>
			)}
		</div>
	);
}

export function BehaviorBaselineTabPanel({
	data,
	days,
}: {
	data: Workbench;
	days: 30 | 90;
}) {
	const { profile } = data;
	const { chartTokens } = useTheme();

	const points = profile.timeline.map((point) => ({
		...point,
		time: new Date(point.timestamp).getTime(),
	}));

	const formatComparisonValue = (field: string, value: unknown): string => {
		if (value == null) {
			return '--';
		}
		if (field === 'amount' && typeof value === 'number') {
			return formatCurrencyAmount(value);
		}
		if (field === 'hour_utc') {
			if (Array.isArray(value)) {
				return value.map((h) => `${String(h).padStart(2, '0')}:00`).join(', ') || '--';
			}
			return `${String(value).padStart(2, '0')}:00 UTC`;
		}
		if (Array.isArray(value)) {
			return value.join(', ') || '--';
		}
		return String(value);
	};

	return (
		<div className="min-w-0 space-y-4">
			{profile.cold_start && (
				<div className="flex items-start gap-2.5 rounded-xl border border-amber-500/40 bg-amber-950/30 px-4 py-3 text-xs text-amber-200">
					<AlertTriangle size={15} className="mt-0.5 shrink-0 text-amber-400" aria-hidden="true" />
					<div>
						<p className="font-semibold text-amber-200">Tài khoản mới / Chưa có lịch sử giao dịch</p>
						<p className="mt-0.5 text-[11px] text-amber-300/90">
							Chưa có dữ liệu cá nhân trong {days} ngày gần đây. Đang sử dụng đường cơ sở toàn quần thể.
						</p>
					</div>
				</div>
			)}

			<section className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
				<div className="border-b border-dark-800 px-4 py-3">
					<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
						Chỉ số hành vi gốc ({days} ngày trước giao dịch)
					</h2>
				</div>

				{!profile.available ? (
					<p className="px-4 py-5 text-xs text-slate-400">
						{profile.message || 'Chưa có đường cơ sở lịch sử cho nguồn dữ liệu này.'}
					</p>
				) : (
					<dl className="grid grid-cols-2 divide-y divide-dark-800 text-xs sm:grid-cols-5 sm:divide-x sm:divide-y-0">
						<div className="px-4 py-3">
							<dt className="text-[11px] text-slate-400">Số tiền trung bình</dt>
							<dd className="mt-1 font-mono text-sm font-semibold tabular-nums text-slate-100">
								{formatCurrencyAmount(profile.avg_amount)}
							</dd>
						</div>
						<div className="px-4 py-3">
							<dt className="text-[11px] text-slate-400">Số tiền tối đa</dt>
							<dd className="mt-1 font-mono text-sm font-semibold tabular-nums text-slate-100">
								{formatCurrencyAmount(profile.max_amount)}
							</dd>
						</div>
						<div className="px-4 py-3">
							<dt className="text-[11px] text-slate-400">Giao dịch trước đó</dt>
							<dd className="mt-1 font-mono text-sm font-semibold tabular-nums text-slate-100">
								{formatNumber(profile.history_count, 0)}
							</dd>
						</div>
						<div className="px-4 py-3">
							<dt className="text-[11px] text-slate-400">TB giao dịch / ngày</dt>
							<dd className="mt-1 font-mono text-sm font-semibold tabular-nums text-slate-100">
								{formatNumber(profile.transactions_per_day, 2)}
							</dd>
						</div>
						<div className="col-span-2 px-4 py-3 sm:col-span-1">
							<dt className="flex items-center gap-1 text-[11px] text-slate-400">
								<Clock size={12} aria-hidden="true" />
								<span>Khung giờ phổ biến (UTC)</span>
							</dt>
							<dd className="mt-1 flex flex-wrap gap-1">
								{profile.common_hours_utc && profile.common_hours_utc.length > 0 ? (
									profile.common_hours_utc.map((hour) => (
										<span
											key={hour}
											className="rounded border border-dark-700 bg-dark-950 px-1.5 py-0.5 font-mono text-[11px] text-slate-200"
										>
											{String(hour).padStart(2, '0')}:00
										</span>
									))
								) : (
									<span className="font-mono text-slate-500">--</span>
								)}
							</dd>
						</div>
					</dl>
				)}
			</section>

			<section className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
				<div className="border-b border-dark-800 px-4 py-3">
					<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
						Chênh lệch hiện tại so với đường cơ sở
					</h2>
					<p className="mt-0.5 text-[11px] text-slate-400">
						Đối chiếu từng thuộc tính hành vi của giao dịch đang xét với chuẩn lịch sử
					</p>
				</div>
				<div className="overflow-x-auto">
					<table className="w-full text-left text-xs">
						<caption className="sr-only">Bảng so sánh hành vi hiện tại và đường cơ sở lịch sử</caption>
						<thead className="border-b border-dark-700/80 bg-dark-850/40 text-[11px] uppercase text-slate-400">
							<tr>
								<th scope="col" className="px-4 py-2.5">Thuộc tính</th>
								<th scope="col" className="px-4 py-2.5">Giá trị hiện tại</th>
								<th scope="col" className="px-4 py-2.5">Đường cơ sở lịch sử</th>
								<th scope="col" className="px-4 py-2.5 text-right">Trạng thái</th>
							</tr>
						</thead>
						<tbody className="divide-y divide-dark-800">
							{profile.comparison.length > 0 ? (
								profile.comparison.map((row) => {
									const amountRatio =
										row.field === 'amount' &&
										typeof row.current === 'number' &&
										typeof row.baseline === 'number' &&
										row.baseline > 0
											? `${(row.current / row.baseline).toFixed(1)}x TB`
											: null;
									return (
										<tr key={row.field} className={row.is_anomalous ? 'bg-rose-950/20' : ''}>
											<td className="px-4 py-2.5 font-medium text-slate-200">
												{formatLabel(row.field)}
											</td>
											<td
												className={`max-w-44 break-all px-4 py-2.5 font-mono tabular-nums ${
													row.is_anomalous ? 'font-semibold text-rose-300' : 'text-slate-100'
												}`}
											>
												{formatComparisonValue(row.field, row.current)}
												{amountRatio && (
													<span className="ml-1.5 rounded bg-dark-800 px-1.5 py-0.5 text-[10px] text-amber-300">
														{amountRatio}
													</span>
												)}
											</td>
											<td className="max-w-48 break-words px-4 py-2.5 font-mono tabular-nums text-slate-400">
												{formatComparisonValue(row.field, row.baseline)}
											</td>
											<td className="px-4 py-2.5 text-right">
												{row.is_anomalous ? (
													<span className="inline-flex items-center gap-1 rounded border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 text-[10px] font-semibold uppercase text-rose-300">
														<AlertTriangle size={11} aria-hidden="true" />
														<span>Bất thường</span>
													</span>
												) : (
													<span className="text-[11px] text-slate-400">Bình thường</span>
												)}
											</td>
										</tr>
									);
								})
							) : (
								<tr>
									<td colSpan={4} className="px-4 py-6 text-center text-xs text-slate-400">
										Chưa có dữ liệu so sánh hành vi cho giao dịch này.
									</td>
								</tr>
							)}
						</tbody>
					</table>
				</div>
			</section>

			<section className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
				<div className="border-b border-dark-800 px-4 py-3">
					<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
						Dòng thời gian hành vi
					</h2>
					<p className="mt-0.5 text-[11px] text-slate-400">
						Chuỗi giao dịch theo thời gian của người dùng trong {days} ngày (Xám: lịch sử, Đỏ: giao dịch đang điều tra)
					</p>
				</div>
				<div className="space-y-2 p-4">
					<div
						className="h-64 min-w-0"
						role="img"
						aria-label="Biểu đồ phân tán giao dịch lịch sử và giao dịch đang điều tra"
					>
						{points.length > 0 ? (
							<ResponsiveContainer width="100%" height="100%">
								<ScatterChart margin={{ right: 16, left: 0, bottom: 10, top: 8 }}>
									<CartesianGrid stroke={chartTokens.gridStroke} />
									<XAxis
										type="number"
										dataKey="time"
										domain={['dataMin', 'dataMax']}
										stroke={chartTokens.axisStroke}
										tickFormatter={(value) => new Date(value).toLocaleDateString('vi-VN')}
										tick={{ fill: chartTokens.axisTick, fontSize: 10 }}
									/>
									<YAxis
										type="number"
										dataKey="amount"
										width={72}
										stroke={chartTokens.axisStroke}
										tick={{ fill: chartTokens.axisTick, fontSize: 10 }}
									/>
									<Tooltip
										cursor={{ strokeDasharray: '3 3' }}
										labelFormatter={(value) => new Date(Number(value)).toLocaleString('vi-VN')}
										contentStyle={{
											background: chartTokens.tooltipBg,
											borderColor: chartTokens.tooltipBorder,
											color: chartTokens.tooltipText,
											fontSize: '12px',
										}}
									/>
									<Legend wrapperStyle={{ fontSize: '11px', color: chartTokens.axisTick }} />
									<Scatter
										data={points.filter((point) => !point.is_current)}
										fill={chartTokens.axisLabel}
										name="Giao dịch lịch sử"
										isAnimationActive={false}
									/>
									<Scatter
										data={points.filter((point) => point.is_current)}
										fill="rgb(var(--tw-red-400))"
										name="Hồ sơ hiện tại"
										isAnimationActive={false}
									/>
								</ScatterChart>
							</ResponsiveContainer>
						) : (
							<p className="py-10 text-center text-xs text-slate-400">
								Chưa có lịch sử giao dịch để hiển thị dòng thời gian.
							</p>
						)}
					</div>
					{profile.timeline_truncated && (
						<p className="text-xs text-amber-300">
							Đang hiển thị 500 giao dịch gần nhất trong khoảng thời gian đã chọn.
						</p>
					)}
				</div>
			</section>
		</div>
	);
}

export function DetailsAndRelatedTabPanel({ data }: { data: Workbench }) {
	const { case: item, related_cases: related } = data;
	const [attrSearch, setAttrSearch] = useState('');

	const attributeEntries = Object.entries(item.attributes);
	const filteredAttributes = attributeEntries.filter(([key, value]) =>
		`${key} ${String(value)}`.toLowerCase().includes(attrSearch.toLowerCase())
	);

	return (
		<div className="min-w-0 space-y-4">
			<section className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-dark-800 px-4 py-3">
					<div>
						<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
							Hồ sơ liên quan cùng người dùng ({data.related_total})
						</h2>
						<p className="mt-0.5 text-[11px] text-slate-400">
							Các hồ sơ nghi vấn khác thuộc cùng tài khoản {item.user_id}
						</p>
					</div>
					{data.related_total > related.length && (
						<Link
							to={`/investigation?user=${encodeURIComponent(item.user_id)}`}
							className="text-xs font-medium text-brand-400 hover:underline"
						>
							Xem tất cả {data.related_total} hồ sơ trong hàng đợi &rarr;
						</Link>
					)}
				</div>

				{related.length > 0 ? (
					<ul className="divide-y divide-dark-800">
						{related.map((entry) => (
							<li
								key={entry.case_id}
								className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs"
							>
								<div className="min-w-0 space-y-0.5">
									<div className="flex flex-wrap items-center gap-2">
										<Link
											className="break-all font-mono font-semibold text-brand-400 hover:underline"
											to={`/investigation/cases/${entry.case_id}`}
										>
											{entry.case_code}
										</Link>
										<StatusBadge value={entry.status} />
									</div>
									<p className="break-all font-mono text-[11px] text-slate-400">
										Sự kiện: {entry.event_id} &bull; {formatDateTime(entry.tx_timestamp)}
									</p>
								</div>
								<span className="font-mono text-xs font-semibold tabular-nums text-slate-100">
									{formatCurrencyAmount(entry.amount)}
								</span>
							</li>
						))}
					</ul>
				) : (
					<p className="px-4 py-6 text-center text-xs text-slate-400">
						Không có hồ sơ liên quan nào khác của người dùng này.
					</p>
				)}
			</section>

			<section className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-dark-800 px-4 py-3">
					<div>
						<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
							Ảnh chụp thuộc tính giao dịch ({attributeEntries.length})
						</h2>
						<p className="mt-0.5 text-[11px] text-slate-400">
							Toàn bộ trường dữ liệu được ghi nhận tại thời điểm phát hiện
						</p>
					</div>
					<div className="relative w-52">
						<Search
							size={13}
							aria-hidden="true"
							className="pointer-events-none absolute left-2.5 top-2.5 text-slate-500"
						/>
						<input
							aria-label="Lọc thuộc tính giao dịch"
							placeholder="Lọc thuộc tính..."
							className={`${INPUT_CLASS} py-1.5 pl-8 text-xs`}
							value={attrSearch}
							onChange={(event) => setAttrSearch(event.target.value)}
						/>
					</div>
				</div>

				<div className="p-4">
					{filteredAttributes.length > 0 ? (
						<dl className="grid max-h-96 grid-cols-1 gap-x-6 gap-y-2 overflow-y-auto sm:grid-cols-2">
							{filteredAttributes.map(([key, value]) => (
								<div
									key={key}
									className="flex min-w-0 flex-col border-b border-dark-800/80 pb-2 text-xs"
								>
									<dt className="break-all font-mono text-[11px] text-slate-400">{key}</dt>
									<dd className="mt-0.5 break-all font-mono font-medium text-slate-100">
										{value == null ? 'null' : String(value)}
									</dd>
								</div>
							))}
						</dl>
					) : (
						<p className="py-4 text-center text-xs text-slate-400">
							Không tìm thấy thuộc tính phù hợp.
						</p>
					)}
				</div>
			</section>
		</div>
	);
}
