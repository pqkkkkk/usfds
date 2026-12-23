import { useDeferredValue, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import {
	AlertTriangle,
	ArrowLeft,
	ArrowRight,
	ArrowUpRight,
	Briefcase,
	CheckCircle2,
	ClipboardCheck,
	RefreshCw,
	RotateCcw,
	Search,
	SlidersHorizontal,
	X,
} from 'lucide-react';
import { investigationApi } from '../../../api/investigationApi';
import { MetricStrip } from '../../common/MetricStrip';
import {
	BUTTON_PRIMARY_CLASS,
	BUTTON_SECONDARY_CLASS,
	CASE_STATUSES,
	ErrorNotice,
	FormField,
	INPUT_CLASS,
	ScoreBar,
	StatusBadge,
	formatCurrencyAmount,
	formatDateTime,
	formatNumber,
	formatPercent,
} from './investigationShared';

const INITIAL_FILTERS: Record<string, string> = {
	status: '',
	priority: '',
	rule_code: '',
	min_score: '',
	max_score: '',
	min_amount: '',
	max_amount: '',
	q: '',
	sort: 'priority',
};

const COMPACT_SELECT_CLASS =
	'min-w-0 rounded-lg border border-dark-700/80 bg-dark-900 px-3 py-1.5 text-xs text-slate-200 focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500 transition-colors';

export function CaseQueueView({
	projectId,
}: {
	projectId: string;
	readOnly: boolean;
}) {
	const queryClient = useQueryClient();
	const [searchParams, setSearchParams] = useSearchParams();
	const [filters, setFilters] = useState<Record<string, string>>(INITIAL_FILTERS);
	const [page, setPage] = useState(1);
	const [showAdvanced, setShowAdvanced] = useState(false);
	const deferredFilters = useDeferredValue(filters);

	const userFilterParam = searchParams.get('user') || '';
	const queryFilters: Record<string, unknown> = { page, size: 50 };
	if (userFilterParam) {
		queryFilters.user_id = userFilterParam;
	}
	for (const [key, value] of Object.entries(deferredFilters)) {
		if (value) {
			queryFilters[key] =
				key.startsWith('min_') || key.startsWith('max_') ? Number(value) : value;
		}
	}

	const casesQuery = useQuery({
		queryKey: ['investigation', projectId, 'queue', queryFilters],
		queryFn: () => investigationApi.list(projectId, queryFilters),
	});
	const kpisQuery = useQuery({
		queryKey: ['investigation', projectId, 'kpis'],
		queryFn: () => investigationApi.kpis(projectId),
	});

	const handleFilterChange = (key: string, value: string) => {
		setFilters((prev) => ({ ...prev, [key]: value }));
		setPage(1);
	};

	const handleResetFilters = () => {
		setFilters(INITIAL_FILTERS);
		setPage(1);
		if (userFilterParam) {
			setSearchParams({});
		}
	};

	const advancedCount = [
		filters.rule_code,
		filters.min_score,
		filters.max_score,
		filters.min_amount,
		filters.max_amount,
	].filter(Boolean).length;

	const hasAnyFilter =
		advancedCount > 0 ||
		Boolean(filters.q || filters.status || filters.priority || userFilterParam) ||
		filters.sort !== 'priority';

	const kpiItems = [
		{
			label: 'Hồ sơ đang mở',
			value: formatNumber(kpisQuery.data?.open, 0),
			subtext: 'Đang chờ chuyên viên phân loại',
			icon: <Briefcase size={18} aria-hidden="true" />,
			iconClassName: 'text-sky-400 bg-sky-500/15',
		},
		{
			label: 'Nghiêm trọng chưa xử lý',
			value: formatNumber(kpisQuery.data?.critical, 0),
			subtext: 'Cần điều tra ngay',
			icon: <AlertTriangle size={18} aria-hidden="true" />,
			iconClassName: 'text-rose-400 bg-rose-500/15',
		},
		{
			label: 'Đang xử lý',
			value: formatNumber(kpisQuery.data?.in_progress, 0),
			subtext: `Chờ khách hàng: ${formatNumber(kpisQuery.data?.pending_customer, 0)}`,
			icon: <ClipboardCheck size={18} aria-hidden="true" />,
			iconClassName: 'text-amber-400 bg-amber-500/15',
		},
		{
			label: 'Tỷ lệ gian lận đã xác nhận',
			value: formatPercent(kpisQuery.data?.confirmed_fraud_ratio),
			subtext: `Tổng đã xử lý: ${formatNumber(kpisQuery.data?.resolved, 0)} hồ sơ`,
			icon: <CheckCircle2 size={18} aria-hidden="true" />,
			iconClassName: 'text-emerald-400 bg-emerald-500/15',
		},
	];

	return (
		<div className="space-y-4">
			<MetricStrip aria-label="Thống kê hồ sơ" items={kpiItems} />

			<ErrorNotice error={casesQuery.error || kpisQuery.error} />

			{/* Inline Primary Filter Toolbar */}
			<div className="space-y-2.5">
				<div className="flex flex-wrap items-center justify-between gap-2.5">
					<div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
						<div className="relative min-w-[220px] flex-1 sm:max-w-xs">
							<Search
								size={14}
								aria-hidden="true"
								className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-500"
							/>
							<input
								aria-label="Tìm kiếm hồ sơ, sự kiện, người dùng"
								className="w-full min-w-0 rounded-lg border border-dark-700/80 bg-dark-900 py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500 transition-colors"
								placeholder="Tìm kiếm hồ sơ, sự kiện, người dùng..."
								value={filters.q}
								onChange={(event) => handleFilterChange('q', event.target.value)}
							/>
						</div>

						<select
							aria-label="Trạng thái"
							className={COMPACT_SELECT_CLASS}
							value={filters.status}
							onChange={(event) => handleFilterChange('status', event.target.value)}
						>
							<option value="">Tất cả trạng thái</option>
							{CASE_STATUSES.map((status) => (
								<option key={status} value={status}>
									{{
										OPEN: 'Mới mở',
										IN_PROGRESS: 'Đang xử lý',
										PENDING_CUSTOMER: 'Chờ khách hàng',
										RESOLVED_FRAUD: 'Xác nhận gian lận',
										RESOLVED_LEGITIMATE: 'Giao dịch hợp lệ',
									}[status] || status}
								</option>
							))}
						</select>

						<select
							aria-label="Mức ưu tiên"
							className={COMPACT_SELECT_CLASS}
							value={filters.priority}
							onChange={(event) => handleFilterChange('priority', event.target.value)}
						>
							<option value="">Tất cả mức ưu tiên</option>
							{(['CRITICAL', 'HIGH', 'MEDIUM', 'LOW'] as const).map((priority) => (
								<option key={priority} value={priority}>
									{{
										CRITICAL: 'Nghiêm trọng',
										HIGH: 'Cao',
										MEDIUM: 'Trung bình',
										LOW: 'Thấp',
									}[priority]}
								</option>
							))}
						</select>

						<select
							aria-label="Thứ tự sắp xếp"
							className={COMPACT_SELECT_CLASS}
							value={filters.sort}
							onChange={(event) => handleFilterChange('sort', event.target.value)}
						>
							<option value="priority">Điểm ưu tiên giảm dần</option>
							<option value="amount">Số tiền giao dịch giảm dần</option>
							<option value="created">Mới tạo nhất trước</option>
						</select>
					</div>

					<div className="flex items-center gap-2">
						<button
							type="button"
							aria-expanded={showAdvanced || Boolean(userFilterParam)}
							onClick={() => setShowAdvanced((prev) => !prev)}
							className={`inline-flex min-h-8 items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer ${
								showAdvanced || advancedCount > 0
									? 'bg-brand-500/15 text-brand-300'
									: 'bg-dark-900 border border-dark-700/70 text-slate-300 hover:bg-dark-800 hover:text-slate-100'
							}`}
						>
							<SlidersHorizontal size={13} aria-hidden="true" />
							<span>Bộ lọc nâng cao</span>
							{advancedCount > 0 && (
								<span className="rounded-full bg-brand-600 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-white">
									{advancedCount}
								</span>
							)}
						</button>

						{hasAnyFilter && (
							<button
								type="button"
								className="inline-flex min-h-8 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium text-slate-400 hover:bg-dark-800 hover:text-slate-100 transition-colors cursor-pointer"
								onClick={handleResetFilters}
							>
								<RotateCcw size={13} aria-hidden="true" />
								<span>Đặt lại</span>
							</button>
						)}

						<button
							type="button"
							className={BUTTON_SECONDARY_CLASS}
							disabled={casesQuery.isFetching}
							onClick={() => {
								void queryClient.invalidateQueries({ queryKey: ['investigation', projectId] });
							}}
						>
							<RefreshCw size={13} className={casesQuery.isFetching ? 'animate-spin' : ''} aria-hidden="true" />
							<span>Làm mới</span>
						</button>
					</div>
				</div>

				{/* Collapsible Advanced Filters */}
				{(showAdvanced || Boolean(userFilterParam)) && (
					<div className="rounded-xl border border-dark-700/60 bg-dark-900 p-3.5 space-y-3">
						{userFilterParam && (
							<div className="flex items-center justify-between gap-2 rounded-lg bg-brand-500/10 px-3 py-1.5 text-xs text-brand-300">
								<span>
									Đang lọc theo người dùng: <strong className="font-mono">{userFilterParam}</strong>
								</span>
								<button
									type="button"
									aria-label="Xóa lọc người dùng"
									onClick={() => setSearchParams({})}
									className="rounded p-0.5 hover:bg-brand-500/20"
								>
									<X size={13} aria-hidden="true" />
								</button>
							</div>
						)}
						<div className="grid grid-cols-1 items-end gap-3 sm:grid-cols-2 lg:grid-cols-5">
							<FormField name="Mã luật đã kích hoạt">
								<input
									className={INPUT_CLASS}
									placeholder="VD: R-001"
									value={filters.rule_code}
									onChange={(event) => handleFilterChange('rule_code', event.target.value)}
								/>
							</FormField>
							<FormField name="Điểm mô hình tối thiểu" hint="0.00 - 1.00">
								<input
									type="number"
									min="0"
									max="1"
									step="0.01"
									placeholder="0.00"
									className={INPUT_CLASS}
									value={filters.min_score}
									onChange={(event) => handleFilterChange('min_score', event.target.value)}
								/>
							</FormField>
							<FormField name="Điểm mô hình tối đa" hint="0.00 - 1.00">
								<input
									type="number"
									min="0"
									max="1"
									step="0.01"
									placeholder="1.00"
									className={INPUT_CLASS}
									value={filters.max_score}
									onChange={(event) => handleFilterChange('max_score', event.target.value)}
								/>
							</FormField>
							<FormField name="Số tiền tối thiểu">
								<input
									type="number"
									min="0"
									step="any"
									placeholder="0.00"
									className={INPUT_CLASS}
									value={filters.min_amount}
									onChange={(event) => handleFilterChange('min_amount', event.target.value)}
								/>
							</FormField>
							<FormField name="Số tiền tối đa">
								<input
									type="number"
									min="0"
									step="any"
									placeholder="Bất kỳ"
									className={INPUT_CLASS}
									value={filters.max_amount}
									onChange={(event) => handleFilterChange('max_amount', event.target.value)}
								/>
							</FormField>
						</div>
					</div>
				)}
			</div>

			{/* Case Queue Table */}
			<div className="overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm">
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-dark-800 px-4 py-2.5 text-xs text-slate-300">
					<span className="font-medium">
						Hiển thị{' '}
						<strong className="font-mono tabular-nums text-slate-100">
							{casesQuery.data?.items.length ?? 0}
						</strong>{' '}
						/{' '}
						<strong className="font-mono tabular-nums text-slate-100">
							{formatNumber(casesQuery.data?.total, 0)}
						</strong>{' '}
						hồ sơ
					</span>
					<span className="text-[11px] text-slate-400">
						Nhấp vào mã hồ sơ hoặc Điều tra để mở không gian điều tra hồ sơ
					</span>
				</div>

				<div className="overflow-x-auto" aria-busy={casesQuery.isFetching}>
					<table className="w-full min-w-[1040px] text-left text-xs">
						<caption className="sr-only">Hàng đợi hồ sơ điều tra</caption>
						<thead className="border-b border-dark-800 bg-dark-950/40 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
							<tr>
								<th scope="col" className="px-4 py-3">Mã hồ sơ / sự kiện</th>
								<th scope="col" className="px-3 py-3">Người dùng liên quan</th>
								<th scope="col" className="px-3 py-3">Số tiền &amp; thời gian giao dịch</th>
								<th scope="col" className="px-3 py-3">Điểm mô hình / ưu tiên</th>
								<th scope="col" className="px-3 py-3">Thao tác &amp; luật đã kích hoạt</th>
								<th scope="col" className="px-3 py-3">Mức ưu tiên</th>
								<th scope="col" className="px-3 py-3">Trạng thái</th>
								<th scope="col" className="px-3 py-3">Thời gian tạo</th>
								<th scope="col" className="px-4 py-3 text-right">Thao tác</th>
							</tr>
						</thead>
						<tbody className="divide-y divide-dark-800">
							{casesQuery.data?.items.map((item) => (
								<tr key={item.case_id} className="hover:bg-dark-850/50 transition-colors">
									<td className="max-w-56 px-4 py-3">
										<Link
											className="block break-all font-mono font-semibold text-brand-400 hover:text-brand-300 hover:underline"
											to={`/investigation/cases/${item.case_id}`}
										>
											{item.case_code}
										</Link>
										<span className="mt-0.5 block break-all font-mono text-[11px] text-slate-400">
											Sự kiện: {item.event_id}
										</span>
									</td>
									<td className="max-w-40 break-all px-3 py-3 font-mono text-slate-200">
										{item.user_id}
									</td>
									<td className="px-3 py-3">
										<div className="font-mono font-semibold tabular-nums text-slate-100">
											{formatCurrencyAmount(item.amount)}
										</div>
										<div className="mt-0.5 text-[11px] text-slate-400">
											{formatDateTime(item.tx_timestamp)}
										</div>
									</td>
									<td className="px-3 py-3">
										<ScoreBar score={item.model_score} />
										<span className="mt-1 block font-mono text-[11px] tabular-nums text-slate-400">
											Điểm ưu tiên: {formatNumber(item.priority_score, 1)}
										</span>
									</td>
									<td className="max-w-56 px-3 py-3">
										<StatusBadge value={item.final_action} />
										<div className="mt-1.5 flex flex-wrap gap-1">
											{item.triggered_rule_codes.length > 0 ? (
												item.triggered_rule_codes.map((code) => (
													<span
														key={code}
														className="rounded bg-dark-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-300"
													>
														{code}
													</span>
												))
											) : (
												<span className="text-[11px] text-slate-500">Chỉ điểm ML</span>
											)}
										</div>
									</td>
									<td className="px-3 py-3">
										<StatusBadge value={item.priority} />
									</td>
									<td className="px-3 py-3">
										<StatusBadge value={item.status} />
									</td>
									<td className="px-3 py-3">
										<span className="font-mono text-[11px] text-slate-300">
											{formatDateTime(item.created_at)}
										</span>
									</td>
									<td className="px-4 py-3 text-right">
										<div className="inline-flex items-center justify-end gap-2">
											<Link
												to={`/investigation/cases/${item.case_id}`}
												className={BUTTON_PRIMARY_CLASS}
											>
												<span>Điều tra</span>
												<ArrowUpRight size={14} aria-hidden="true" />
											</Link>
										</div>
									</td>
								</tr>
							))}
						</tbody>
					</table>

					{casesQuery.isPending ? (
						<p role="status" className="p-8 text-center text-sm text-slate-400">
							Đang tải hồ sơ điều tra...
						</p>
					) : !casesQuery.error && !casesQuery.data?.items.length ? (
						<div className="p-8 text-center text-sm text-slate-400">
							Không có hồ sơ điều tra nào khớp bộ lọc hiện tại.
						</div>
					) : null}
				</div>

				<div className="flex items-center justify-between border-t border-dark-800 px-4 py-2.5 text-xs text-slate-300">
					<span>Trang {page}</span>
					<div className="flex items-center gap-2">
						<button
							type="button"
							className={BUTTON_SECONDARY_CLASS}
							disabled={page === 1 || casesQuery.isFetching}
							onClick={() => setPage(page - 1)}
							aria-label="Trang trước"
						>
							<ArrowLeft size={14} aria-hidden="true" />
							<span>Trước</span>
						</button>
						<button
							type="button"
							className={BUTTON_SECONDARY_CLASS}
							disabled={
								casesQuery.isFetching ||
								!casesQuery.data ||
								page * 50 >= casesQuery.data.total
							}
							onClick={() => setPage(page + 1)}
							aria-label="Trang sau"
						>
							<span>Sau</span>
							<ArrowRight size={14} aria-hidden="true" />
						</button>
					</div>
				</div>
			</div>
		</div>
	);
}
