import type { ReactElement } from 'react';
import { Ban, ChevronRight, Cpu, Loader2, ShieldCheck, Sliders } from 'lucide-react';
import { normalizeDecisionPolicy } from '@/hooks/useProjectDecisionPolicy';
import { formatModelVersion } from '@/utils/formatters';
import type {
	DecisionModelEntry,
	DecisionPolicyConfig,
	DetectionDecisionAction,
	HybridDecisionMode,
	ModelAggregationMode,
	ModelRole,
	RiskTier,
} from '@/types/detection';
import type { ModelResponse, ModelVersionResponse } from '@/types/model';

export interface ApprovedModelOption {
	model: ModelResponse;
	version: ModelVersionResponse;
}

interface DecisionPolicyEditorProps {
	value: DecisionPolicyConfig;
	onChange: (next: DecisionPolicyConfig) => void;
	approvedModels: ApprovedModelOption[];
	isLoadingModels?: boolean;
	readOnly?: boolean;
	hideRuleToggle?: boolean;
}

const AGGREGATION_OPTIONS: Array<{ value: ModelAggregationMode; label: string; hint: string }> = [
	{
		value: 'WEIGHTED_AVERAGE',
		label: 'Trung bình có trọng số',
		hint: 'Tính trung bình theo trọng số xác suất giữa các mô hình đã chọn.',
	},
	{
		value: 'THRESHOLD_CALIBRATED',
		label: 'Hiệu chỉnh theo ngưỡng',
		hint: 'Chuẩn hóa điểm từng mô hình theo ngưỡng riêng trước khi lấy trung bình.',
	},
	{
		value: 'MAX_RISK',
		label: 'Điểm rủi ro cao nhất',
		hint: 'Lấy điểm rủi ro cao nhất trong các mô hình đang chọn (độ nhạy cao).',
	},
	{
		value: 'MAJORITY_VOTING',
		label: 'Bỏ phiếu đa số',
		hint: 'Đếm số mô hình có điểm vượt ngưỡng đạt mức đồng thuận.',
	},
	{
		value: 'CHAMPION_CHALLENGER',
		label: 'Mô hình chính / đối chứng',
		hint: 'Dùng điểm của mô hình chính để ra quyết định; mô hình đối chứng chỉ ghi nhận log.',
	},
];

const HYBRID_OPTIONS: Array<{ value: HybridDecisionMode; label: string; hint: string }> = [
	{
		value: 'PRIORITY_WATERFALL',
		label: 'Ưu tiên mức rủi ro cao nhất',
		hint: 'Lấy quyết định nghiêm ngặt nhất giữa mô hình và luật.',
	},
	{
		value: 'MATRIX_2D',
		label: 'Ma trận quyết định 3×3',
		hint: 'Ánh xạ trực quan từng cặp mức điểm mô hình và mức rủi ro luật.',
	},
	{
		value: 'UNIFIED_RISK_SCORE',
		label: 'Điểm tổng hợp có trọng số',
		hint: 'Trộn điểm mô hình và điểm luật về thang 0–100.',
	},
	{
		value: 'RULE_AST_ONLY',
		label: 'Quy tắc quyết định động',
		hint: 'Luật có thể tham chiếu trực tiếp điểm tổng hợp của mô hình.',
	},
];

const TIERS: RiskTier[] = ['LOW', 'MEDIUM', 'HIGH'];
const TIER_LABELS: Record<RiskTier, string> = {
	LOW: 'Thấp',
	MEDIUM: 'Trung bình',
	HIGH: 'Cao',
};
const MATRIX_ACTIONS: Array<{ value: DetectionDecisionAction; label: string }> = [
	{ value: 'ALLOW', label: 'Chấp nhận' },
	{ value: 'REVIEW', label: 'Xem xét' },
	{ value: 'REJECT', label: 'Từ chối' },
];

function getMatrixCellClasses(action: DetectionDecisionAction): string {
	if (action === 'ALLOW') {
		return 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
	}
	if (action === 'REVIEW') {
		return 'bg-amber-500/15 text-amber-300 border-amber-500/40';
	}
	return 'bg-rose-500/15 text-rose-300 border-rose-500/40';
}

export function DecisionPolicyEditor({
	value,
	onChange,
	approvedModels,
	isLoadingModels = false,
	readOnly = false,
	hideRuleToggle = false,
}: DecisionPolicyEditorProps): ReactElement {
	const policy = normalizeDecisionPolicy(value);
	const selectedMap = new Map(policy.models.map((entry) => [entry.model_version_id, entry]));
	const approvedIdSet = new Set(approvedModels.map((item) => item.version.version_id));
	const staleSelectedModels = policy.models.filter(
		(entry) => !approvedIdSet.has(entry.model_version_id)
	);

	const updatePolicy = (patch: Partial<DecisionPolicyConfig>) => {
		if (readOnly) {
			return;
		}
		onChange({ ...policy, ...patch });
	};

	const toggleModelSelection = (item: ApprovedModelOption) => {
		if (readOnly) {
			return;
		}
		const exists = selectedMap.has(item.version.version_id);
		if (exists) {
			updatePolicy({
				models: policy.models.filter((m) => m.model_version_id !== item.version.version_id),
			});
			return;
		}
		const hasChampion = policy.models.some((m) => m.role === 'CHAMPION');
		const nextRole: ModelRole =
			policy.model_aggregation === 'CHAMPION_CHALLENGER'
				? hasChampion
					? 'CHALLENGER'
					: 'CHAMPION'
				: 'ACTIVE';
		const added: DecisionModelEntry = {
			model_version_id: item.version.version_id,
			model_name: item.model.display_name || item.model.model_name,
			weight: 1.0,
			threshold: item.version.decision_threshold ?? 0.5,
			role: nextRole,
		};
		updatePolicy({ models: [...policy.models, added] });
	};

	const updateModelEntry = (versionId: string, patch: Partial<DecisionModelEntry>) => {
		if (readOnly) {
			return;
		}
		updatePolicy({
			models: policy.models.map((entry) =>
				entry.model_version_id === versionId ? { ...entry, ...patch } : entry
			),
		});
	};

	const handleAggregationChange = (nextMode: ModelAggregationMode) => {
		if (readOnly) {
			return;
		}
		let nextModels = policy.models;
		if (nextMode === 'CHAMPION_CHALLENGER' && nextModels.length > 0) {
			const hasChampion = nextModels.filter((m) => m.role === 'CHAMPION').length === 1;
			if (!hasChampion) {
				nextModels = nextModels.map((m, idx) => ({
					...m,
					role: idx === 0 ? 'CHAMPION' : 'CHALLENGER',
				}));
			}
		}
		updatePolicy({ model_aggregation: nextMode, models: nextModels });
	};

	const mvConfig = policy.majority_voting!;
	const unifiedConfig = policy.unified_risk!;
	const matrixConfig = policy.matrix_2d!;
	const ruleAstConfig = policy.rule_ast_only!;
	const allowConfig = policy.allow_rule_policy!;
	const isMultiModel = policy.models.length >= 2;
	const mlWeightPct = Math.round(unifiedConfig.alpha * 100);

	return (
		<div className="space-y-4">
			{/* Card 1: Model Selection & Adaptive Aggregation */}
			<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-3.5">
				<div className="flex flex-wrap items-center justify-between gap-2">
					<div className="flex items-center gap-2">
						<Cpu className="w-4 h-4 text-brand-400" />
						<h3 className="text-sm font-semibold text-slate-100">
							Chọn mô hình chấm điểm
						</h3>
					</div>
					<span className="text-xs text-slate-400">
						{approvedModels.length} phiên bản đã duyệt · Đã chọn {policy.models.length}
					</span>
				</div>

				{isLoadingModels ? (
					<div className="py-4 text-xs text-slate-400 flex items-center justify-center gap-2">
						<Loader2 className="w-4 h-4 animate-spin text-brand-400" />
						<span>Đang tải danh sách mô hình đã duyệt...</span>
					</div>
				) : approvedModels.length === 0 ? (
					<div className="p-3 rounded-lg bg-dark-950 border border-dark-800 text-xs text-slate-400">
						Chưa có phiên bản mô hình đã duyệt trong dự án. Hệ thống sẽ chỉ chạy theo luật và danh sách đen.
					</div>
				) : (
					<div className="space-y-2">
						{approvedModels.map((item) => {
							const entry = selectedMap.get(item.version.version_id);
							const displayName = item.model.display_name || item.model.model_name;
							return (
								<div
									key={item.version.version_id}
									className={`p-3 rounded-lg border transition ${
										entry
											? 'bg-brand-500/10 border-brand-500/50'
											: 'bg-dark-950 border-dark-800 hover:border-dark-700'
									}`}
								>
									<div className="flex flex-wrap items-center justify-between gap-3">
										<label className="flex items-center gap-2.5 cursor-pointer min-w-0">
											<input
												type="checkbox"
												aria-label={`Chọn mô hình ${displayName}`}
												checked={Boolean(entry)}
												disabled={readOnly}
												onChange={() => toggleModelSelection(item)}
												className="rounded border-dark-700 bg-dark-950 text-brand-500 shrink-0"
											/>
											<div className="min-w-0">
												<div className="flex items-center gap-2 flex-wrap">
													<span className="text-xs font-semibold text-slate-100">
														{displayName}
													</span>
													<span className="px-1.5 py-0.5 rounded text-[11px] font-mono bg-emerald-500/15 text-emerald-400">
														{formatModelVersion(item.version.semver)}
													</span>
												</div>
												<div className="text-xs font-mono text-slate-400 tabular-nums">
													Ngưỡng mặc định θ = {(item.version.decision_threshold ?? 0.5).toFixed(2)}
												</div>
											</div>
										</label>

										{entry && (
											<div className="flex flex-wrap items-center gap-2.5 text-xs font-mono">
												{isMultiModel && (
													<label className="flex items-center gap-1.5 text-slate-300">
														<span className="font-sans">Trọng số</span>
														<input
															type="number"
															aria-label={`Trọng số ${displayName}`}
															min={0.1}
															max={10}
															step={0.1}
															disabled={readOnly}
															value={entry.weight}
															onChange={(e) => {
																const val = parseFloat(e.target.value);
																if (!Number.isNaN(val) && val > 0) {
																	updateModelEntry(entry.model_version_id, { weight: val });
																}
															}}
															className="w-16 px-2 py-1 rounded-md bg-dark-950 border border-dark-700 text-right tabular-nums text-slate-100"
														/>
													</label>
												)}
												<label className="flex items-center gap-1.5 text-slate-300">
													<span className="font-sans">Ngưỡng θ</span>
													<input
														type="number"
														aria-label={`Ngưỡng ${displayName}`}
														min={0.01}
														max={0.99}
														step={0.01}
														disabled={readOnly}
														value={entry.threshold ?? item.version.decision_threshold ?? 0.5}
														onChange={(e) => {
															const val = parseFloat(e.target.value);
															if (!Number.isNaN(val) && val > 0 && val < 1) {
																updateModelEntry(entry.model_version_id, { threshold: val });
															}
														}}
														className="w-16 px-2 py-1 rounded-md bg-dark-950 border border-dark-700 text-right tabular-nums text-slate-100"
													/>
												</label>
												{isMultiModel && policy.model_aggregation === 'CHAMPION_CHALLENGER' && (
													<select
														aria-label={`Vai trò ${displayName}`}
														disabled={readOnly}
														value={entry.role}
														onChange={(e) =>
															updateModelEntry(entry.model_version_id, {
																role: e.target.value as ModelRole,
															})
														}
														className="px-2 py-1 rounded-md bg-dark-950 border border-dark-700 text-slate-100 font-sans"
													>
														<option value="CHAMPION">Chính</option>
														<option value="CHALLENGER">Đối chứng</option>
													</select>
												)}
											</div>
										)}
									</div>
								</div>
							);
						})}
					</div>
				)}

				{!isLoadingModels && staleSelectedModels.length > 0 && (
					<div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/30 space-y-2 text-xs">
						<div className="font-semibold text-amber-300">
							Phiên bản mô hình không còn được phê duyệt ({staleSelectedModels.length}):
						</div>
						<div className="space-y-1.5">
							{staleSelectedModels.map((stale) => (
								<div
									key={stale.model_version_id}
									className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded bg-dark-950 border border-amber-500/30 font-mono"
								>
									<span className="text-amber-200 truncate">
										{stale.model_name || stale.model_version_id}
									</span>
									{!readOnly && (
										<button
											type="button"
											onClick={() =>
												updatePolicy({
													models: policy.models.filter(
														(m) => m.model_version_id !== stale.model_version_id
													),
												})
											}
											className="px-2 py-0.5 rounded bg-rose-500/15 hover:bg-rose-500/25 text-rose-300 border border-rose-500/30 font-sans shrink-0 cursor-pointer"
										>
											Gỡ bỏ
										</button>
									)}
								</div>
							))}
						</div>
					</div>
				)}

				{policy.models.length === 1 && (
					<div className="text-xs px-3 py-2 rounded-lg bg-dark-950 border border-dark-800 text-slate-300">
						Đang dùng 1 mô hình — sử dụng trực tiếp điểm rủi ro của mô hình này.
					</div>
				)}

				{isMultiModel && (
					<div className="pt-3 border-t border-dark-800 space-y-3">
						<div>
							<label
								htmlFor="decision-model-aggregation"
								className="block text-xs font-medium text-slate-200 mb-1"
							>
								Phương pháp kết hợp điểm
							</label>
							<select
								id="decision-model-aggregation"
								aria-label="Chế độ tổng hợp đa mô hình"
								disabled={readOnly}
								value={policy.model_aggregation}
								onChange={(e) => handleAggregationChange(e.target.value as ModelAggregationMode)}
								className="w-full px-3 py-2 rounded-lg bg-dark-950 border border-dark-700 text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
							>
								{AGGREGATION_OPTIONS.map((opt) => (
									<option key={opt.value} value={opt.value}>
										{opt.label}
									</option>
								))}
							</select>
							<p className="mt-1 text-xs text-slate-400">
								{AGGREGATION_OPTIONS.find((o) => o.value === policy.model_aggregation)?.hint}
							</p>
						</div>

						{policy.model_aggregation === 'MAJORITY_VOTING' && (
							<div className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-3 rounded-lg bg-dark-950 border border-dark-800 text-xs">
								<label className="space-y-1">
									<span className="text-slate-400 block">Số phiếu tối thiểu (tùy chọn)</span>
									<input
										type="number"
										min={1}
										max={Math.max(1, policy.models.length)}
										disabled={readOnly}
										value={mvConfig.min_votes ?? ''}
										placeholder="Tự động theo tỷ lệ"
										onChange={(e) => {
											const raw = e.target.value.trim();
											const parsed = raw ? parseInt(raw, 10) : null;
											updatePolicy({
												majority_voting: {
													...mvConfig,
													min_votes: parsed && parsed >= 1 ? parsed : null,
												},
											});
										}}
										className="w-full px-2.5 py-1.5 rounded-md bg-dark-900 border border-dark-700 text-slate-100 font-mono tabular-nums"
									/>
								</label>
								<label className="space-y-1">
									<span className="text-slate-400 block">Tỷ lệ đồng thuận (0–1)</span>
									<input
										type="number"
										min={0.1}
										max={1}
										step={0.05}
										disabled={readOnly}
										value={mvConfig.quorum_ratio}
										onChange={(e) => {
											const val = parseFloat(e.target.value);
											if (!Number.isNaN(val) && val > 0 && val <= 1) {
												updatePolicy({
													majority_voting: { ...mvConfig, quorum_ratio: val },
												});
											}
										}}
										className="w-full px-2.5 py-1.5 rounded-md bg-dark-900 border border-dark-700 text-slate-100 font-mono tabular-nums"
									/>
								</label>
							</div>
						)}
					</div>
				)}
			</div>

			{/* Card 2: Hybrid Decision Policy */}
			<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-4">
				<div className="flex items-center gap-2">
					<Sliders className="w-4 h-4 text-amber-400" />
					<h3 className="text-sm font-semibold text-slate-100">
						Chính sách kết hợp Mô hình &amp; Luật nghiệp vụ
					</h3>
				</div>

				{/* 4 Radio Cards */}
				<div
					className="grid grid-cols-1 sm:grid-cols-2 gap-2.5"
					role="radiogroup"
					aria-label="Chính sách kết hợp mô hình và luật"
				>
					{HYBRID_OPTIONS.map((opt) => {
						const checked = policy.hybrid_mode === opt.value;
						return (
							<label
								key={opt.value}
								className={`flex items-start gap-2.5 p-3 rounded-lg border transition cursor-pointer ${
									checked
										? 'bg-brand-500/10 border-brand-500'
										: 'bg-dark-950 border-dark-800 hover:border-dark-700'
								} ${readOnly ? 'opacity-70 cursor-not-allowed' : ''}`}
							>
								<input
									type="radio"
									name="decision-hybrid-mode"
									aria-label={opt.label}
									value={opt.value}
									disabled={readOnly}
									checked={checked}
									onChange={() => updatePolicy({ hybrid_mode: opt.value })}
									className="mt-0.5 accent-brand-500 shrink-0"
								/>
								<div className="min-w-0">
									<div className="text-xs font-semibold text-slate-100">{opt.label}</div>
									<div className="text-xs text-slate-400 mt-0.5">{opt.hint}</div>
								</div>
							</label>
						);
					})}
				</div>

				{/* Unified Risk Score */}
				{policy.hybrid_mode === 'UNIFIED_RISK_SCORE' && (
					<div className="p-3.5 rounded-lg bg-dark-950 border border-dark-800 space-y-3 text-xs">
						<div className="flex flex-wrap items-center justify-between gap-2">
							<label className="flex items-center gap-2">
								<span className="text-slate-400">Công thức</span>
								<select
									disabled={readOnly}
									value={unifiedConfig.formula}
									onChange={(e) =>
										updatePolicy({
											unified_risk: {
												...unifiedConfig,
												formula: e.target.value as 'weighted_blend' | 'additive_boost',
											},
										})
									}
									className="px-2.5 py-1.5 rounded-md bg-dark-900 border border-dark-700 text-slate-100"
								>
									<option value="weighted_blend">Pha trộn theo tỷ trọng</option>
									<option value="additive_boost">Cộng hưởng điểm luật</option>
								</select>
							</label>
						</div>

						{unifiedConfig.formula === 'weighted_blend' ? (
							<div className="space-y-1.5">
								<div className="flex items-center justify-between text-xs font-medium text-slate-200">
									<span>
										Tỷ trọng mô hình:{' '}
										<strong className="font-mono tabular-nums">{mlWeightPct}%</strong>
									</span>
									<span>
										Tỷ trọng luật:{' '}
										<strong className="font-mono tabular-nums">{100 - mlWeightPct}%</strong>
									</span>
								</div>
								<input
									type="range"
									min={10}
									max={90}
									step={5}
									disabled={readOnly}
									aria-label="Tỷ trọng mô hình so với luật"
									value={mlWeightPct}
									onChange={(e) => {
										const pct = parseInt(e.target.value, 10);
										updatePolicy({
											unified_risk: { ...unifiedConfig, alpha: pct / 100 },
										});
									}}
									className="w-full accent-brand-500 cursor-pointer"
								/>
							</div>
						) : (
							<label className="block space-y-1 max-w-[200px]">
								<span className="text-slate-400 block">Hệ số cộng điểm luật</span>
								<input
									type="number"
									step={0.05}
									min={0}
									max={2}
									disabled={readOnly}
									value={unifiedConfig.beta}
									onChange={(e) => {
										const val = parseFloat(e.target.value);
										if (!Number.isNaN(val)) {
											updatePolicy({ unified_risk: { ...unifiedConfig, beta: val } });
										}
									}}
									className="w-full px-2.5 py-1.5 rounded-md bg-dark-900 border border-dark-700 text-slate-100 font-mono tabular-nums"
								/>
							</label>
						)}

						<div className="grid grid-cols-2 gap-3 pt-1">
							<label className="space-y-1">
								<span className="text-slate-400 block">Ngưỡng xem xét (0–100)</span>
								<input
									type="number"
									step={1}
									min={1}
									max={100}
									disabled={readOnly}
									value={unifiedConfig.review_threshold}
									onChange={(e) => {
										const val = parseFloat(e.target.value);
										if (!Number.isNaN(val)) {
											updatePolicy({
												unified_risk: { ...unifiedConfig, review_threshold: val },
											});
										}
									}}
									className="w-full px-2.5 py-1.5 rounded-md bg-dark-900 border border-dark-700 text-slate-100 font-mono tabular-nums"
								/>
							</label>
							<label className="space-y-1">
								<span className="text-slate-400 block">Ngưỡng từ chối (0–100)</span>
								<input
									type="number"
									step={1}
									min={1}
									max={100}
									disabled={readOnly}
									value={unifiedConfig.reject_threshold}
									onChange={(e) => {
										const val = parseFloat(e.target.value);
										if (!Number.isNaN(val)) {
											updatePolicy({
												unified_risk: { ...unifiedConfig, reject_threshold: val },
											});
										}
									}}
									className="w-full px-2.5 py-1.5 rounded-md bg-dark-900 border border-dark-700 text-slate-100 font-mono tabular-nums"
								/>
							</label>
						</div>
					</div>
				)}

				{/* Color-coded 3x3 Decision Matrix */}
				{policy.hybrid_mode === 'MATRIX_2D' && (
					<div className="space-y-2.5">
						<div className="overflow-x-auto rounded-lg border border-dark-800">
							<table className="w-full text-left border-collapse text-xs">
								<caption className="sr-only">Ma trận quyết định 3×3 giữa mức rủi ro luật và điểm mô hình</caption>
								<thead>
									<tr className="border-b border-dark-800 bg-dark-850 text-slate-300">
										<th scope="col" className="py-2 px-3 whitespace-nowrap">
											Luật \ Mô hình
										</th>
										{TIERS.map((mlTier) => (
											<th key={mlTier} scope="col" className="py-2 px-3 text-center whitespace-nowrap">
												ML: {TIER_LABELS[mlTier]}
											</th>
										))}
									</tr>
								</thead>
								<tbody className="divide-y divide-dark-800 bg-dark-950">
									{TIERS.map((rTier) => (
										<tr key={rTier}>
											<td className="py-2 px-3 font-medium text-slate-200 whitespace-nowrap">
												Luật: {TIER_LABELS[rTier]}
											</td>
											{TIERS.map((mlTier) => {
												const cellVal = matrixConfig.matrix[rTier][mlTier];
												return (
													<td key={mlTier} className="py-2 px-2">
														<select
															aria-label={`Ma trận ${rTier} / ${mlTier}`}
															disabled={readOnly}
															value={cellVal}
															onChange={(e) => {
																const act = e.target.value as DetectionDecisionAction;
																updatePolicy({
																	matrix_2d: {
																		...matrixConfig,
																		matrix: {
																			...matrixConfig.matrix,
																			[rTier]: {
																				...matrixConfig.matrix[rTier],
																				[mlTier]: act,
																			},
																		},
																	},
																});
															}}
															className={`w-full px-2 py-1.5 rounded-md border text-xs font-semibold text-center focus:outline-none ${getMatrixCellClasses(cellVal)}`}
														>
															{MATRIX_ACTIONS.map((act) => (
																<option key={act.value} value={act.value}>
																	{act.label}
																</option>
															))}
														</select>
													</td>
												);
											})}
										</tr>
									))}
								</tbody>
							</table>
						</div>

						<details className="group rounded-lg border border-dark-800 bg-dark-950 px-3 py-2 text-xs">
							<summary className="list-none cursor-pointer flex items-center justify-between text-slate-300 font-medium select-none">
								<span>Tùy chỉnh ngưỡng phân tầng (Thấp / Trung bình / Cao)</span>
								<ChevronRight className="w-4 h-4 text-slate-400 transition-transform group-open:rotate-90" />
							</summary>
							<div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 pt-2.5 mt-2 border-t border-dark-800">
								<label className="space-y-1">
									<span className="text-slate-400 block">ML Thấp tối đa</span>
									<input
										type="number"
										step={0.05}
										min={0.05}
										max={0.9}
										disabled={readOnly}
										value={matrixConfig.ml_low_max}
										onChange={(e) => {
											const val = parseFloat(e.target.value);
											if (!Number.isNaN(val)) {
												updatePolicy({ matrix_2d: { ...matrixConfig, ml_low_max: val } });
											}
										}}
										className="w-full px-2 py-1 rounded bg-dark-900 border border-dark-700 font-mono tabular-nums text-slate-100"
									/>
								</label>
								<label className="space-y-1">
									<span className="text-slate-400 block">ML Cao từ</span>
									<input
										type="number"
										step={0.05}
										min={0.1}
										max={0.99}
										disabled={readOnly}
										value={matrixConfig.ml_high_min}
										onChange={(e) => {
											const val = parseFloat(e.target.value);
											if (!Number.isNaN(val)) {
												updatePolicy({ matrix_2d: { ...matrixConfig, ml_high_min: val } });
											}
										}}
										className="w-full px-2 py-1 rounded bg-dark-900 border border-dark-700 font-mono tabular-nums text-slate-100"
									/>
								</label>
								<label className="space-y-1">
									<span className="text-slate-400 block">Luật Thấp tối đa</span>
									<input
										type="number"
										step={5}
										min={0}
										max={95}
										disabled={readOnly}
										value={matrixConfig.rule_low_max}
										onChange={(e) => {
											const val = parseFloat(e.target.value);
											if (!Number.isNaN(val)) {
												updatePolicy({ matrix_2d: { ...matrixConfig, rule_low_max: val } });
											}
										}}
										className="w-full px-2 py-1 rounded bg-dark-900 border border-dark-700 font-mono tabular-nums text-slate-100"
									/>
								</label>
								<label className="space-y-1">
									<span className="text-slate-400 block">Luật Cao từ</span>
									<input
										type="number"
										step={5}
										min={5}
										max={100}
										disabled={readOnly}
										value={matrixConfig.rule_high_min}
										onChange={(e) => {
											const val = parseFloat(e.target.value);
											if (!Number.isNaN(val)) {
												updatePolicy({ matrix_2d: { ...matrixConfig, rule_high_min: val } });
											}
										}}
										className="w-full px-2 py-1 rounded bg-dark-900 border border-dark-700 font-mono tabular-nums text-slate-100"
									/>
								</label>
							</div>
						</details>
					</div>
				)}

				{/* Rule AST Only */}
				{policy.hybrid_mode === 'RULE_AST_ONLY' && (
					<div className="p-3.5 rounded-lg bg-dark-950 border border-dark-800 grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
						<label className="space-y-1">
							<span className="text-slate-400 block">Khi không có luật nào khớp</span>
							<select
								disabled={readOnly}
								value={ruleAstConfig.fallback_on_no_rule}
								onChange={(e) =>
									updatePolicy({
										rule_ast_only: {
											...ruleAstConfig,
											fallback_on_no_rule: e.target.value as 'ALLOW' | 'ML_THRESHOLD',
										},
									})
								}
								className="w-full px-2.5 py-1.5 rounded-md bg-dark-900 border border-dark-700 text-slate-100"
							>
								<option value="ALLOW">Chấp nhận mặc định</option>
								<option value="ML_THRESHOLD">Kiểm tra theo ngưỡng mô hình</option>
							</select>
						</label>
						<label className="space-y-1">
							<span className="text-slate-400 block">Ngưỡng dự phòng (0–1)</span>
							<input
								type="number"
								step={0.05}
								min={0.05}
								max={0.95}
								disabled={readOnly || ruleAstConfig.fallback_on_no_rule !== 'ML_THRESHOLD'}
								value={ruleAstConfig.ml_fallback_threshold}
								onChange={(e) => {
									const val = parseFloat(e.target.value);
									if (!Number.isNaN(val) && val > 0 && val < 1) {
										updatePolicy({
											rule_ast_only: { ...ruleAstConfig, ml_fallback_threshold: val },
										});
									}
								}}
								className="w-full px-2.5 py-1.5 rounded-md bg-dark-900 border border-dark-700 font-mono tabular-nums text-slate-100 disabled:opacity-50"
							/>
						</label>
					</div>
				)}

				{/* Rule & Blacklist Switches + Collapsible Override */}
				<div className="pt-3 border-t border-dark-800 space-y-2.5">
					{!hideRuleToggle && (
						<label className="flex items-center justify-between gap-3 text-xs cursor-pointer">
							<div className="flex items-start gap-2 min-w-0">
								<ShieldCheck className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
								<div>
									<div className="font-medium text-slate-100">
										Áp dụng luật nghiệp vụ đang hoạt động
									</div>
									<div className="text-slate-400">
										Đánh giá bộ luật và kết hợp cùng điểm rủi ro của mô hình.
									</div>
								</div>
							</div>
							<input
								type="checkbox"
								disabled={readOnly}
								checked={policy.use_rules}
								onChange={(e) => updatePolicy({ use_rules: e.target.checked })}
								className="rounded border-dark-700 bg-dark-950 text-brand-500 w-4 h-4 shrink-0"
							/>
						</label>
					)}

					<label className="flex items-center justify-between gap-3 text-xs cursor-pointer">
						<div className="flex items-start gap-2 min-w-0">
							<Ban className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
							<div>
								<div className="font-medium text-slate-100">
									Chặn trước theo danh sách đen
								</div>
								<div className="text-slate-400">
									Từ chối ngay nếu thẻ, thiết bị, IP hoặc tài khoản nằm trong danh sách đen.
								</div>
							</div>
						</div>
						<input
							type="checkbox"
							disabled={readOnly}
							checked={policy.use_blacklist}
							onChange={(e) => updatePolicy({ use_blacklist: e.target.checked })}
							className="rounded border-dark-700 bg-dark-950 text-brand-500 w-4 h-4 shrink-0"
						/>
					</label>

					{policy.use_rules && (
						<details className="group rounded-lg border border-dark-800 bg-dark-950 px-3 py-2 text-xs">
							<summary className="list-none cursor-pointer flex items-center justify-between font-medium text-slate-200 select-none">
								<span>Tùy chọn bảo vệ nâng cao</span>
								<ChevronRight className="w-4 h-4 text-slate-400 transition-transform group-open:rotate-90" />
							</summary>
							<div className="pt-2.5 mt-2 border-t border-dark-800 flex flex-wrap items-center justify-between gap-3">
								<label className="flex items-center gap-2 cursor-pointer text-slate-200">
									<input
										type="checkbox"
										disabled={readOnly}
										checked={allowConfig.allow_ml_extreme_override}
										onChange={(e) =>
											updatePolicy({
												allow_rule_policy: {
													...allowConfig,
													allow_ml_extreme_override: e.target.checked,
												},
											})
										}
										className="rounded border-dark-700 bg-dark-900 text-brand-500"
									/>
									<span>Ghi đè miễn trừ khi điểm mô hình cực cao (chuyển sang Xem xét)</span>
								</label>
								<label className="flex items-center gap-1.5 font-mono text-slate-300">
									<span className="font-sans">Ngưỡng:</span>
									<input
										type="number"
										step={0.01}
										min={0.5}
										max={0.99}
										disabled={readOnly || !allowConfig.allow_ml_extreme_override}
										value={allowConfig.ml_override_threshold}
										onChange={(e) => {
											const val = parseFloat(e.target.value);
											if (!Number.isNaN(val) && val > 0 && val < 1) {
												updatePolicy({
													allow_rule_policy: { ...allowConfig, ml_override_threshold: val },
												});
											}
										}}
										className="w-20 px-2 py-1 rounded bg-dark-900 border border-dark-700 text-right tabular-nums text-slate-100 disabled:opacity-50"
									/>
								</label>
							</div>
						</details>
					)}
				</div>
			</div>
		</div>
	);
}
