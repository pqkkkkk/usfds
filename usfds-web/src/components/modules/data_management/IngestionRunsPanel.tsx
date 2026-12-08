import { Link } from 'react-router-dom';
import { CheckCircle2, Clock, Loader2, MinusCircle, RefreshCw, XCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import { Badge } from '@/components/common/Badge';
import type { BadgeVariant } from '@/components/common/Badge';
import { useIngestionRuns } from '@/hooks/useIngestionRuns';
import { formatBytes, formatDate, formatNumber } from '@/utils/formatters';
import type { IngestionRunStatus } from '@/types/ingestion';

const RUN_STATUS_META: Record<IngestionRunStatus, { label: string; variant: BadgeVariant; icon: ReactNode }> = {
	PENDING: { label: 'Đang chờ', variant: 'neutral', icon: <Clock className="w-3 h-3" aria-hidden="true" /> },
	RUNNING: { label: 'Đang chạy', variant: 'info', icon: <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" /> },
	COMPLETED: { label: 'Hoàn tất', variant: 'success', icon: <CheckCircle2 className="w-3 h-3" aria-hidden="true" /> },
	NO_NEW_DATA: { label: 'Không có dữ liệu mới', variant: 'warning', icon: <MinusCircle className="w-3 h-3" aria-hidden="true" /> },
	FAILED: { label: 'Thất bại', variant: 'danger', icon: <XCircle className="w-3 h-3" aria-hidden="true" /> },
};

const SOURCE_TYPE_LABEL: Record<string, string> = {
	sql_database: 'Banking SQL DB',
	external_s3: 'External S3',
	push_api: 'Push API',
	file_upload: 'Tải tệp',
};

interface IngestionRunsPanelProps {
	projectId?: string;
	scheduleId?: string;
}

export function IngestionRunsPanel({ projectId, scheduleId }: IngestionRunsPanelProps) {
	const { runs, isLoading, isError, error, isPolling, refetch } = useIngestionRuns(projectId, { scheduleId });

	return (
		<section aria-label="Lịch sử nạp dữ liệu" className="space-y-3">
			<div className="flex items-center justify-between gap-3">
				<div>
					<h3 className="text-sm font-semibold text-slate-100">Lịch sử nạp (Runs)</h3>
					<p className="text-xs text-slate-400 mt-0.5">
						{isPolling ? 'Đang tự động cập nhật trạng thái các lượt nạp đang chạy...' : 'Các lượt nạp từ nguồn ngoài, lịch tự động và Push API.'}
					</p>
				</div>
				<button
					type="button"
					onClick={() => void refetch()}
					aria-label="Làm mới lịch sử nạp"
					className="p-2 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-slate-400 hover:text-slate-200"
				>
					<RefreshCw className={`w-3.5 h-3.5 ${isPolling ? 'animate-spin text-brand-400' : ''}`} aria-hidden="true" />
				</button>
			</div>

			{isError && (
				<div role="alert" className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
					{error?.message || 'Không thể tải lịch sử nạp dữ liệu'}
				</div>
			)}

			<div className="rounded-xl border border-dark-800 overflow-x-auto bg-dark-900/60">
				{isLoading ? (
					<div className="p-4 text-xs text-slate-400">Đang tải lịch sử nạp...</div>
				) : runs.length === 0 ? (
					<div className="p-6 text-center text-xs text-slate-500">Chưa có lượt nạp dữ liệu nào.</div>
				) : (
					<table className="w-full text-left text-xs">
						<caption className="sr-only">Lịch sử các lượt nạp dữ liệu</caption>
						<thead className="bg-dark-950 text-[10px] uppercase tracking-wider text-slate-400 font-mono border-b border-dark-800">
							<tr>
								<th scope="col" className="px-4 py-3">Thời gian</th>
								<th scope="col" className="px-4 py-3">Nguồn</th>
								<th scope="col" className="px-4 py-3">Trạng thái</th>
								<th scope="col" className="px-4 py-3 text-right">Số dòng</th>
								<th scope="col" className="px-4 py-3 text-right">Dung lượng</th>
								<th scope="col" className="px-4 py-3">Tập dữ liệu</th>
								<th scope="col" className="px-4 py-3">Lỗi</th>
							</tr>
						</thead>
						<tbody className="divide-y divide-dark-850">
							{runs.map((run) => {
								const meta = RUN_STATUS_META[run.status] ?? RUN_STATUS_META.PENDING;
								return (
									<tr key={run.run_id} className="hover:bg-dark-850/60 align-top">
										<td className="px-4 py-3 text-slate-300 font-mono whitespace-nowrap">{formatDate(run.created_at)}</td>
										<td className="px-4 py-3 text-slate-300">
											{SOURCE_TYPE_LABEL[run.source_type] ?? run.source_type}
											{run.schedule_id && <span className="ml-1 text-[10px] text-slate-500">(lịch tự động)</span>}
										</td>
										<td className="px-4 py-3">
											<Badge variant={meta.variant} size="sm">
												{meta.icon}
												{meta.label}
											</Badge>
										</td>
										<td className="px-4 py-3 text-right font-mono text-slate-300">{formatNumber(run.rows_ingested)}</td>
										<td className="px-4 py-3 text-right font-mono text-slate-300">{formatBytes(run.bytes_ingested)}</td>
										<td className="px-4 py-3">
											{run.dataset_id ? (
												<Link to={`/datasets/${run.dataset_id}`} className="text-brand-400 hover:text-brand-300 underline">
													Mở tập dữ liệu
												</Link>
											) : (
												<span className="text-slate-500">Không có</span>
											)}
										</td>
										<td className="px-4 py-3 max-w-xs text-rose-300 break-words">{run.error_message || ''}</td>
									</tr>
								);
							})}
						</tbody>
					</table>
				)}
			</div>
		</section>
	);
}
