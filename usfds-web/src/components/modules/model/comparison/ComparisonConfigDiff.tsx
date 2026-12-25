import React, { useMemo } from 'react';
import { ChevronRight, GitCompare } from 'lucide-react';
import type {
	ComparableArtifactSummary,
	ComparableTrainingRunItem,
} from '@/types/model';
import { buildConfigDiffRows, type ConfigDiffRow } from '@/utils/comparisonExport';

interface ComparisonConfigDiffProps {
	runs: ComparableTrainingRunItem[];
	artifactsSummary: Record<string, ComparableArtifactSummary>;
	onlyDiff: boolean;
	onChangeOnlyDiff: (val: boolean) => void;
}

const GROUP_SECTIONS: Array<{
	id: string;
	title: string;
	groups: Array<ConfigDiffRow['group']>;
}> = [
	{ id: 'data', title: 'Dữ liệu & Đặc trưng', groups: ['dataset', 'features'] },
	{ id: 'preprocessing', title: 'Tiền xử lý', groups: ['preprocessing'] },
	{ id: 'hyperparameters', title: 'Siêu tham số', groups: ['hyperparameters'] },
];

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

	const groupedSections = useMemo(
		() =>
			GROUP_SECTIONS.map((sec) => ({
				...sec,
				rows: visibleRows.filter((row) => sec.groups.includes(row.group)),
			})).filter((sec) => sec.rows.length > 0),
		[visibleRows]
	);

	return (
		<div className="bg-dark-900 border border-dark-800 rounded-xl overflow-hidden">
			<div className="px-4 py-3 border-b border-dark-800 flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<GitCompare className="w-4 h-4 text-brand-400" />
					<h2 className="text-sm font-semibold text-slate-100">So sánh cấu hình</h2>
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

			<div className="p-4 space-y-3">
				{groupedSections.length === 0 ? (
					<div className="p-6 text-center text-xs text-slate-400 bg-dark-950 rounded-xl border border-dark-800">
						Tất cả cấu hình đang giống hệt nhau. Bỏ chọn &ldquo;Chỉ hiện tham số khác biệt&rdquo; để xem toàn bộ.
					</div>
				) : (
					groupedSections.map((section) => (
						<details
							key={section.id}
							open
							className="group rounded-xl border border-dark-800 overflow-hidden"
						>
							<summary className="list-none cursor-pointer px-3.5 py-2.5 bg-dark-850 flex items-center justify-between text-xs font-semibold text-slate-200 select-none">
								<span>
									{section.title} ({section.rows.length})
								</span>
								<ChevronRight className="w-4 h-4 text-slate-400 transition-transform group-open:rotate-90" />
							</summary>
							<div className="overflow-x-auto">
								<table className="w-full text-left border-collapse text-xs">
									<caption className="sr-only">
										Bảng đối chiếu {section.title} giữa các lượt huấn luyện
									</caption>
									<thead>
										<tr className="border-b border-dark-800 text-xs font-semibold text-slate-400 bg-dark-950">
											<th scope="col" className="py-2 px-3 whitespace-nowrap">
												Tham số
											</th>
											{runs.map((run) => (
												<th
													key={run.run_id}
													scope="col"
													className="py-2 px-3 whitespace-nowrap"
												>
													{run.run_name}
												</th>
											))}
										</tr>
									</thead>
									<tbody className="divide-y divide-dark-800">
										{section.rows.map((row) => (
											<tr key={row.key}>
												<td className="py-2 px-3 align-top whitespace-nowrap">
													<div className="font-medium text-slate-200 flex items-center gap-2">
														<span>{row.label}</span>
														{row.differs && (
															<span className="px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/30 text-[11px] font-medium text-amber-300">
																Khác
															</span>
														)}
													</div>
													<div className="text-[11px] font-mono text-slate-500">
														{row.key}
													</div>
												</td>
												{runs.map((run) => {
													const details = row.featureDetails?.[run.run_id];
													const valText = row.values[run.run_id] ?? '—';
													return (
														<td
															key={run.run_id}
															className={`py-2 px-3 align-top font-mono text-xs text-slate-200 ${
																row.differs ? 'bg-amber-500/10' : ''
															}`}
														>
															{details && details.length > 0 ? (
																<details className="group/feat">
																	<summary className="list-none cursor-pointer inline-flex items-center gap-1 underline decoration-dotted hover:text-brand-400">
																		<span>{valText}</span>
																		<ChevronRight className="w-3 h-3 transition-transform group-open/feat:rotate-90" />
																	</summary>
																	<div className="pt-2 mt-1.5 border-t border-dark-800 flex flex-wrap gap-1 max-w-xs">
																		{details.map((col) => (
																			<span
																				key={col}
																				className="px-1.5 py-0.5 rounded bg-dark-950 border border-dark-700 text-[11px] text-slate-300"
																			>
																				{col}
																			</span>
																		))}
																	</div>
																</details>
															) : (
																valText
															)}
														</td>
													);
												})}
											</tr>
										))}
									</tbody>
								</table>
							</div>
						</details>
					))
				)}
			</div>
		</div>
	);
};
