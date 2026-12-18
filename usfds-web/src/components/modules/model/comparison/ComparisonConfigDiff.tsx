import React, { useMemo } from 'react';
import { GitCompare } from 'lucide-react';
import type {
	ComparableArtifactSummary,
	ComparableTrainingRunItem,
} from '@/types/model';
import { buildConfigDiffRows } from '@/utils/comparisonExport';

interface ComparisonConfigDiffProps {
	runs: ComparableTrainingRunItem[];
	artifactsSummary: Record<string, ComparableArtifactSummary>;
	onlyDiff: boolean;
	onChangeOnlyDiff: (val: boolean) => void;
}

export const ComparisonConfigDiff: React.FC<ComparisonConfigDiffProps> = ({
	runs,
	artifactsSummary,
	onlyDiff,
	onChangeOnlyDiff,
}) => {
	const allRows = useMemo(
		() => buildConfigDiffRows(runs, artifactsSummary),
		[runs, artifactsSummary]
	);

	const visibleRows = useMemo(
		() => (onlyDiff ? allRows.filter((row) => row.differs) : allRows),
		[allRows, onlyDiff]
	);

	return (
		<div className="bg-dark-900 border border-dark-700/60 rounded-xl p-5 space-y-4">
			<div className="flex flex-wrap items-center justify-between gap-2 border-b border-dark-800 pb-3">
				<div className="flex items-center gap-2">
					<GitCompare className="w-4 h-4 text-brand-400" />
					<h2 className="text-xs font-bold uppercase tracking-wider text-slate-200">
						Đối chiếu cấu hình (Config Diff: Dữ liệu, Đặc trưng, Tiền xử lý &amp; Siêu tham số)
					</h2>
				</div>

				<label className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer select-none">
					<input
						type="checkbox"
						checked={onlyDiff}
						onChange={(e) => onChangeOnlyDiff(e.target.checked)}
						className="rounded border-dark-700 bg-dark-950 text-brand-500 focus:ring-brand-500"
					/>
					<span>Chỉ hiện tham số khác biệt</span>
				</label>
			</div>

			{visibleRows.length === 0 ? (
				<div className="p-6 text-center text-xs text-slate-400 bg-dark-950 rounded-xl border border-dark-800">
					Tất cả các cấu hình đang hiển thị đều giống hệt nhau giữa các lượt chạy.
				</div>
			) : (
				<div className="overflow-x-auto">
					<table className="w-full text-left border-collapse text-xs">
						<caption className="sr-only">Bảng đối chiếu cấu hình giữa các lượt huấn luyện</caption>
						<thead>
							<tr className="border-b border-dark-800 text-[11px] font-bold uppercase tracking-wider text-slate-400 bg-dark-950/50">
								<th scope="col" className="py-2.5 px-3">Tham số</th>
								{runs.map((run) => (
									<th key={run.run_id} scope="col" className="py-2.5 px-3">
										{run.run_name}
									</th>
								))}
							</tr>
						</thead>
						<tbody className="divide-y divide-dark-800/70">
							{visibleRows.map((row) => (
								<tr
									key={row.key}
									className={
										row.differs
											? 'bg-amber-500/10'
											: 'hover:bg-dark-800/30 transition'
									}
								>
									<td className="py-2 px-3 font-mono text-[11px] text-slate-200 whitespace-nowrap">
										<span>{row.key}</span>
										{row.differs && (
											<span className="ml-2 px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/30 text-[9px] text-amber-300">
												Khác
											</span>
										)}
									</td>
									{runs.map((run) => (
										<td
											key={run.run_id}
											className="py-2 px-3 font-mono text-[11px] text-slate-300"
										>
											{row.values[run.run_id] ?? '—'}
										</td>
									))}
								</tr>
							))}
						</tbody>
					</table>
				</div>
			)}
		</div>
	);
};
