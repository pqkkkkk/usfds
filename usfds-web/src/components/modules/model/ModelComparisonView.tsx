import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AlertTriangle, ArrowLeft, GitCompare, Plus, X } from 'lucide-react';
import { useModelComparison } from '@/hooks/useModelComparison';
import { useProject } from '@/hooks/useProjects';
import { PageHeader } from '../../layout/PageHeader';
import { ComparisonChartsPanel } from './comparison/ComparisonChartsPanel';
import { ComparisonConfigDiff } from './comparison/ComparisonConfigDiff';
import { ComparisonKpiTable } from './comparison/ComparisonKpiTable';

export const ModelComparisonView: React.FC = () => {
	const navigate = useNavigate();
	const { currentProject } = useProject();
	const projectId = currentProject?.project_id;

	const {
		runIds,
		runs,
		sameDatasetArtifact,
		artifactsSummary,
		availableCompletedRuns,
		baselineRunId,
		setBaselineRunId,
		thresholdMode,
		setThresholdMode,
		sharedThreshold,
		setSharedThreshold,
		onlyDiff,
		setOnlyDiff,
		isLoading,
		errorMsg,
		addRunId,
		removeRunId,
	} = useModelComparison(projectId);

	const [runToAdd, setRunToAdd] = useState<string>('');

	const unaddedCompletedRuns = useMemo(
		() => availableCompletedRuns.filter((r) => !runIds.includes(r.run_id)),
		[availableCompletedRuns, runIds]
	);

	return (
		<div className="flex-1 flex flex-col h-full overflow-hidden bg-dark-950">
			<PageHeader
				title="So sánh kết quả huấn luyện mô hình"
				subtitle="Đối chiếu đa lượt chạy COMPLETED: chỉ số phân loại, đường cong ROC/PR/P@K, khác biệt cấu hình & xuất bảng LaTeX/CSV"
				badge="Thực nghiệm & So sánh"
				badgeColor="blue"
				breadcrumbs={[
					{ label: currentProject?.project_name || 'Project' },
					{ label: 'Quản lý mô hình', href: '/models' },
					{ label: 'So sánh mô hình' },
				]}
				actions={
					<button
						type="button"
						onClick={() => navigate('/models')}
						className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-slate-300 text-xs font-medium transition flex items-center gap-1.5 cursor-pointer"
					>
						<ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
						<span>Trung tâm mô hình</span>
					</button>
				}
			/>

			<div className="flex-1 overflow-y-auto p-6 space-y-5">
				{/* Selected runs bar (2..8 runs) */}
				<div className="bg-dark-900 border border-dark-700/60 rounded-xl p-4 flex flex-wrap items-center justify-between gap-3">
					<div className="flex flex-wrap items-center gap-2">
						<span className="inline-flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-slate-400">
							<GitCompare className="w-3.5 h-3.5 text-brand-400" />
							<span>Đang so sánh ({runIds.length}/8):</span>
						</span>
						{runIds.map((rid) => {
							const matched =
								runs.find((r) => r.run_id === rid) ||
								availableCompletedRuns.find((r) => r.run_id === rid);
							const label = matched?.run_name || `${rid.slice(0, 8)}...`;
							return (
								<span
									key={rid}
									className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-dark-950 border border-dark-700 text-xs text-slate-200"
								>
									<span className="font-medium">{label}</span>
									{runIds.length > 2 && (
										<button
											type="button"
											onClick={() => removeRunId(rid)}
											aria-label={`Bỏ ${label}`}
											className="text-slate-400 hover:text-rose-400 transition"
										>
											<X className="w-3 h-3" />
										</button>
									)}
								</span>
							);
						})}
					</div>

					{runIds.length < 8 && unaddedCompletedRuns.length > 0 && (
						<div className="flex items-center gap-2">
							<select
								value={runToAdd}
								onChange={(e) => setRunToAdd(e.target.value)}
								aria-label="Chọn lượt chạy COMPLETED để thêm vào so sánh"
								className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-200 focus:border-brand-500 focus:outline-none"
							>
								<option value="">+ Thêm lượt chạy COMPLETED...</option>
								{unaddedCompletedRuns.map((r) => (
									<option key={r.run_id} value={r.run_id}>
										{r.run_name}
									</option>
								))}
							</select>
							<button
								type="button"
								disabled={!runToAdd}
								onClick={() => {
									if (runToAdd) {
										addRunId(runToAdd);
										setRunToAdd('');
									}
								}}
								className="px-3 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-white text-xs font-semibold transition flex items-center gap-1"
							>
								<Plus className="w-3.5 h-3.5" />
								<span>Thêm</span>
							</button>
						</div>
					)}
				</div>

				{runIds.length < 2 ? (
					<div className="p-8 rounded-xl bg-dark-900 border border-dark-800 text-center space-y-2">
						<p className="text-sm font-semibold text-slate-200">
							Cần chọn ít nhất 2 lượt huấn luyện COMPLETED để so sánh.
						</p>
						<p className="text-xs text-slate-400">
							Hãy thêm lượt chạy từ danh sách phía trên hoặc chọn nhiều lượt chạy từ Trung tâm mô hình.
						</p>
					</div>
				) : errorMsg ? (
					<div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300">
						{errorMsg}
					</div>
				) : isLoading ? (
					<div className="p-8 rounded-xl bg-dark-900 border border-dark-800 text-center text-xs text-slate-400">
						Đang tải dữ liệu so sánh mô hình...
					</div>
				) : (
					<>
						{!sameDatasetArtifact && runs.length >= 2 && (
							<div className="p-3.5 rounded-xl bg-amber-500/10 border border-amber-500/30 flex items-start gap-2.5 text-xs text-amber-200">
								<AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
								<div>
									<div className="font-semibold">
										Cảnh báo: Các mô hình được đánh giá trên tập dữ liệu khác nhau.
									</div>
									<div className="text-[11px] text-amber-300/90 mt-0.5">
										Vui lòng cân nhắc khi đối chiếu trực tiếp vì phiên bản tập dữ liệu đầu vào không đồng nhất giữa các lượt chạy.
									</div>
								</div>
							</div>
						)}

						<ComparisonKpiTable
							runs={runs}
							sameDatasetArtifact={sameDatasetArtifact}
							baselineRunId={baselineRunId}
							onChangeBaseline={setBaselineRunId}
							thresholdMode={thresholdMode}
							onChangeThresholdMode={setThresholdMode}
							sharedThreshold={sharedThreshold}
							onChangeSharedThreshold={setSharedThreshold}
						/>

						<ComparisonChartsPanel runs={runs} />

						<ComparisonConfigDiff
							runs={runs}
							artifactsSummary={artifactsSummary}
							onlyDiff={onlyDiff}
							onChangeOnlyDiff={setOnlyDiff}
						/>
					</>
				)}
			</div>
		</div>
	);
};
