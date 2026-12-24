import React, { useState } from 'react';
import { Trash2 } from 'lucide-react';
import { ConfirmDialog } from '@/components/common/ConfirmDialog';
import type { SavedCustomReport } from '@/types';

interface SavedCustomReportListProps {
	reports: SavedCustomReport[];
	activeReportId?: string;
	isLoading: boolean;
	canDelete: boolean;
	isDeleting: boolean;
	error?: string | null;
	onOpen: (report: SavedCustomReport) => void;
	onDelete: (report: SavedCustomReport) => void;
}

export const SavedCustomReportList: React.FC<SavedCustomReportListProps> = ({
	reports,
	activeReportId,
	isLoading,
	canDelete,
	isDeleting,
	error,
	onOpen,
	onDelete,
}) => {
	const [pendingDelete, setPendingDelete] = useState<SavedCustomReport | null>(null);

	return (
		<section className="rounded-xl border border-dark-700/80 bg-dark-900 p-3.5" aria-label="Báo cáo đã lưu">
			<h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Báo cáo đã lưu</h3>
			{error && (
				<p role="alert" className="mt-2 text-xs text-rose-300">
					{error}
				</p>
			)}
			{isLoading ? (
				<p className="mt-2 text-xs text-slate-400">Đang tải danh sách...</p>
			) : reports.length === 0 ? (
				<p className="mt-2 text-xs text-slate-500">Chưa có báo cáo nào được lưu trong dự án này.</p>
			) : (
				<ul className="mt-2 space-y-1">
					{reports.map((report) => {
						const isActive = report.custom_report_id === activeReportId;
						return (
							<li
								key={report.custom_report_id}
								className={`flex items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-xs ${
									isActive ? 'border-brand-500/50 bg-brand-500/10' : 'border-dark-700/80 bg-dark-950'
								}`}
							>
								<button
									type="button"
									onClick={() => onOpen(report)}
									aria-current={isActive ? 'true' : undefined}
									className="min-w-0 flex-1 truncate text-left font-medium text-slate-200 hover:text-brand-300 cursor-pointer focus-ring rounded"
								>
									{report.name}
								</button>
								<span className="shrink-0 font-mono text-[10px] text-slate-500">{report.spec.chart_type}</span>
								{canDelete && (
									<button
										type="button"
										aria-label={`Xóa báo cáo ${report.name}`}
										title="Xóa báo cáo"
										disabled={isDeleting}
										onClick={() => setPendingDelete(report)}
										className="shrink-0 rounded p-1 text-slate-400 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer focus-ring"
									>
										<Trash2 size={13} aria-hidden="true" />
									</button>
								)}
							</li>
						);
					})}
				</ul>
			)}
			<ConfirmDialog
				isOpen={Boolean(pendingDelete)}
				title="Xóa báo cáo tùy chỉnh"
				description={
					pendingDelete
						? `Xóa báo cáo "${pendingDelete.name}"? Cấu hình đã lưu sẽ không thể khôi phục.`
						: ''
				}
				confirmLabel="Xóa báo cáo"
				variant="danger"
				isSubmitting={isDeleting}
				onConfirm={() => {
					if (pendingDelete) {
						onDelete(pendingDelete);
						setPendingDelete(null);
					}
				}}
				onCancel={() => setPendingDelete(null)}
			/>
		</section>
	);
};
