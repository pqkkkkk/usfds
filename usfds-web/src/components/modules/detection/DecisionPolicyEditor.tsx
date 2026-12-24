import type { ReactElement } from 'react';
import { Loader2, Cpu, ShieldCheck, Sliders, Ban } from 'lucide-react';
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
		label: 'M1 · Trung bình có trọng số (Weighted Average)',
		hint: 'Tính trung bình trọng số xác suất thô giữa các mô hình ACTIVE/CHAMPION.',
	},
	{
		value: 'THRESHOLD_CALIBRATED',
		label: 'M2 · Hiệu chỉnh theo ngưỡng (Threshold-Calibrated)',
		hint: 'Chuẩn hóa từng mô hình sao cho ngưỡng θ_i luôn tương ứng mức 0.50 trước khi lấy trung bình.',
	},
	{
		value: 'MAX_RISK',
		label: 'M3 · Rủi ro cực đại (Max-Risk)',
		hint: 'Lấy điểm rủi ro đã hiệu chỉnh cao nhất trong các mô hình đang hoạt động (nhạy cao).',
	},
	{
		value: 'MAJORITY_VOTING',
		label: 'M4 · Bỏ phiếu đa số (Majority Voting)',
		hint: 'Đếm số mô hình có p_i >= θ_i đạt ngưỡng đồng thuận.',
	},
	{
		value: 'CHAMPION_CHALLENGER',
		label: 'M5 · Chính thức / Đối chứng (Champion-Challenger)',
		hint: 'Chỉ dùng điểm của đúng 1 mô hình CHAMPION để quyết định; các CHALLENGER vẫn chạy và ghi log breakdown.',
	},
];

const HYBRID_OPTIONS: Array<{ value: HybridDecisionMode; label: string; hint: string }> = [
	{
		value: 'PRIORITY_WATERFALL',
		label: 'H1 · Thác ưu tiên (Priority Waterfall)',
		hint: 'Luật REJECT -> Luật REVIEW hoặc ML vượt ngưỡng -> ALLOW.',
	},
	{
		value: 'UNIFIED_RISK_SCORE',
		label: 'H2 · Điểm rủi ro hợp nhất (Unified Risk Score 0-100)',
		hint: 'Quy đổi điểm ML và tổng risk_weight của luật về thang 0-100.',
	},
	{
		value: 'MATRIX_2D',
		label: 'H3 · Ma trận quyết định 2D (3×3 Policy Matrix)',
		hint: 'Ánh xạ tầng rủi ro Rule (LOW/MEDIUM/HIGH) × ML (LOW/MEDIUM/HIGH) -> hành động.',
	},
	{
		value: 'RULE_AST_ONLY',
		label: 'H4 · Điều phối bằng luật AST (Rule-Centric Hybrid)',
		hint: 'Luật JsonLogic có thể đọc trực tiếp model.ensemble_score và model.<tên>.score.',
	},
];

const TIERS: RiskTier[] = ['LOW', 'MEDIUM', 'HIGH'];
const MATRIX_ACTIONS: DetectionDecisionAction[] = ['ALLOW', 'REVIEW', 'REJECT'];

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
		if (readOnly) return;
		onChange({ ...policy, ...patch });
	};

	const toggleModelSelection = (item: ApprovedModelOption) => {
		if (readOnly) return;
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
		if (readOnly) return;
		updatePolicy({
			models: policy.models.map((entry) =>
				entry.model_version_id === versionId ? { ...entry, ...patch } : entry
			),
		});
	};

	const handleAggregationChange = (nextMode: ModelAggregationMode) => {
		if (readOnly) return;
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

	return (
		<div className="space-y-5">
			{/* Tầng 1: Multi-model selection & Aggregation */}
			<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-4">
				<div className="flex items-center justify-between gap-2">
					<div className="flex items-center gap-2">
						<Cpu className="w-4 h-4 text-brand-400" />
						<div>
							<h4 className="text-xs font-bold uppercase tracking-wider text-slate-200">
								Tầng 1 · Đa mô hình AI &amp; Tổng hợp điểm
							</h4>
							<p className="text-[11px] text-slate-400">
								Chọn 0..N phiên bản mô hình đã duyệt (bỏ trống toàn bộ để chạy chế độ chỉ dùng luật).
							</p>
						</div>
					</div>
					<span className="text-[11px] font-mono text-brand-300">
						Đã chọn: {policy.models.length} mô hình
					</span>
				</div>

				{isLoadingModels ? (
					<div className="py-4 text-xs text-slate-400 flex items-center justify-center gap-2">
						<Loader2 className="w-4 h-4 animate-spin text-brand-400" />
						<span>Đang tải danh sách mô hình APPROVED...</span>
					</div>
				) : approvedModels.length === 0 ? (
					<div className="p-3 rounded-lg bg-dark-900 border border-dark-800 text-xs text-slate-400">
						Chưa có phiên bản mô hình APPROVED trong dự án. Hệ thống sẽ chỉ chạy theo luật &amp; danh sách đen.
					</div>
				) : (
					<div className="space-y-2">
						{approvedModels.map((item) => {
							const entry = selectedMap.get(item.version.version_id);
							const displayName = item.model.display_name || item.model.model_name;
							return (
								<div
									key={item.version.version_id}
									className={`p-3 rounded-xl border transition ${
										entry
											? 'bg-brand-500/10 border-brand-500/40'
											: 'bg-dark-900/70 border-dark-800'
									}`}
								>
									<div className="flex flex-wrap items-center justify-between gap-3">
										<label className="flex items-center gap-2.5 cursor-pointer">
											<input
												type="checkbox"
												aria-label={`Chọn mô hình ${displayName}`}
												checked={Boolean(entry)}
												disabled={readOnly}
												onChange={() => toggleModelSelection(item)}
												className="rounded border-dark-700 bg-dark-950 text-brand-500"
											/>
											<div>
												<div className="flex items-center gap-2">
													<span className="text-xs font-semibold text-slate-100">
														{displayName}
													</span>
													<span className="px-1.5 py-0.5 rounded text-[10px] font-mono bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
														{formatModelVersion(item.version.semver)}
													</span>
												</div>
												<div className="text-[10px] font-mono text-slate-400">
													Ngưỡng mặc định θ = {(item.version.decision_threshold ?? 0.5).toFixed(2)}
												</div>
											</div>
										</label>

										{entry && (
											<div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
												<label className="flex items-center gap-1 text-slate-300">
													<span>Trọng số</span>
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
														className="w-16 px-2 py-1 rounded bg-dark-950 border border-dark-700 text-right text-slate-100"
													/>
												</label>
												<label className="flex items-center gap-1 text-slate-300">
													<span>Ngưỡng θ</span>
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
														className="w-16 px-2 py-1 rounded bg-dark-950 border border-dark-700 text-right text-slate-100"
													/>
												</label>
												<select
													aria-label={`Vai trò ${displayName}`}
													disabled={readOnly}
													value={entry.role}
													onChange={(e) =>
														updateModelEntry(entry.model_version_id, {
															role: e.target.value as ModelRole,
														})
													}
													className="px-2 py-1 rounded bg-dark-950 border border-dark-700 text-slate-100"
												>
													<option value="ACTIVE">ACTIVE</option>
													<option value="CHAMPION">CHAMPION</option>
													<option value="CHALLENGER">CHALLENGER</option>
												</select>
											</div>
										)}
									</div>
								</div>
							);
						})}
					</div>
				)}

				{!isLoadingModels && staleSelectedModels.length > 0 && (
					<div className="p-3 rounded-lg bg-amber-950/30 border border-amber-500/40 space-y-2 text-xs">
						<div className="text-[11px] font-semibold text-amber-300">
							Phiên bản mô hình không còn trạng thái APPROVED ({staleSelectedModels.length}):
						</div>
						<div className="space-y-1.5">
							{staleSelectedModels.map((stale) => (
								<div
									key={stale.model_version_id}
									className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded bg-dark-900 border border-amber-500/30 font-mono text-[11px]"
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
											className="px-2 py-0.5 rounded bg-rose-500/20 hover:bg-rose-500/30 text-rose-200 border border-rose-500/40 shrink-0"
										>
											Gỡ bỏ
										</button>
									)}
								</div>
							))}
						</div>
					</div>
				)}

				{policy.models.length > 0 && (
					<div className="pt-2 border-t border-dark-800 space-y-3">
						<div>
							<label
								htmlFor="decision-model-aggregation"
								className="block text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-1"
							>
								Chế độ tổng hợp đa mô hình (M1–M5)
							</label>
							<select
								id="decision-model-aggregation"
								aria-label="Chế độ tổng hợp đa mô hình"
								disabled={readOnly}
								value={policy.model_aggregation}
								onChange={(e) => handleAggregationChange(e.target.value as ModelAggregationMode)}
								className="w-full px-3 py-2 rounded-lg bg-dark-900 border border-dark-700 text-xs text-slate-100"
							>
								{AGGREGATION_OPTIONS.map((opt) => (
									<option key={opt.value} value={opt.value}>
										{opt.label}
									</option>
								))}
							</select>
							<p className="mt-1 text-[11px] text-slate-400">
								{AGGREGATION_OPTIONS.find((o) => o.value === policy.model_aggregation)?.hint}
							</p>
						</div>

						{policy.model_aggregation === 'MAJORITY_VOTING' && (
							<div className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-3 rounded-lg bg-dark-900 border border-dark-800 text-xs">
								<label className="space-y-1">
									<span className="text-[11px] text-slate-400 block">
										Số phiếu tối thiểu (min_votes, tùy chọn)
									</span>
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
										className="w-full px-2.5 py-1.5 rounded bg-dark-950 border border-dark-700 text-slate-100 font-mono"
									/>
								</label>
								<label className="space-y-1">
									<span className="text-[11px] text-slate-400 block">
										Tỷ lệ quorum mặc định (0–1)
									</span>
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
										className="w-full px-2.5 py-1.5 rounded bg-dark-950 border border-dark-700 text-slate-100 font-mono"
									/>
								</label>
							</div>
						)}
					</div>
				)}
			</div>

			{/* Tầng 2 & 3: Hybrid Fusion Policy + Watchlist + ALLOW override */}
			<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-4">
				<div className="flex items-center gap-2">
					<Sliders className="w-4 h-4 text-amber-400" />
					<div>
						<h4 className="text-xs font-bold uppercase tracking-wider text-slate-200">
							Tầng 2 &amp; 3 · Chiến lược Kết hợp Luật &amp; Mô hình
						</h4>
						<p className="text-[11px] text-slate-400">
							Cấu hình cách phối hợp điểm ML ensemble với hệ thống luật JsonLogic và danh sách đen.
						</p>
					</div>
				</div>

				<div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
					{!hideRuleToggle && (
						<label className="flex items-center gap-2.5 p-3 rounded-lg bg-dark-900 border border-dark-800 cursor-pointer">
							<input
								type="checkbox"
								disabled={readOnly}
								checked={policy.use_rules}
								onChange={(e) => updatePolicy({ use_rules: e.target.checked })}
								className="rounded border-dark-700 bg-dark-950 text-brand-500"
							/>
							<div>
								<div className="font-semibold text-slate-200 flex items-center gap-1.5">
									<ShieldCheck className="w-3.5 h-3.5 text-amber-400" />
									Áp dụng luật nghiệp vụ ACTIVE
								</div>
								<div className="text-[11px] text-slate-400">
									Đánh giá luật JsonLogic và cộng điểm risk_weight.
								</div>
							</div>
						</label>
					)}

					<label className="flex items-center gap-2.5 p-3 rounded-lg bg-dark-900 border border-dark-800 cursor-pointer">
						<input
							type="checkbox"
							disabled={readOnly}
							checked={policy.use_blacklist}
							onChange={(e) => updatePolicy({ use_blacklist: e.target.checked })}
							className="rounded border-dark-700 bg-dark-950 text-brand-500"
						/>
						<div>
							<div className="font-semibold text-slate-200 flex items-center gap-1.5">
								<Ban className="w-3.5 h-3.5 text-rose-400" />
								Tiền sàng lọc Entity Blacklist
							</div>
							<div className="text-[11px] text-slate-400">
								Chặn REJECT ngay nếu khớp USER_ID, CARD_ID, DEVICE_ID, IP_ADDRESS, MERCHANT_ID.
							</div>
						</div>
					</label>
				</div>

				<div>
					<label
						htmlFor="decision-hybrid-mode"
						className="block text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-1"
					>
						Chế độ kết hợp Luật &amp; Mô hình (H1–H4)
					</label>
					<select
						id="decision-hybrid-mode"
						aria-label="Chế độ kết hợp Luật & Mô hình"
						disabled={readOnly}
						value={policy.hybrid_mode}
						onChange={(e) =>
							updatePolicy({ hybrid_mode: e.target.value as HybridDecisionMode })
						}
						className="w-full px-3 py-2 rounded-lg bg-dark-900 border border-dark-700 text-xs text-slate-100"
					>
						{HYBRID_OPTIONS.map((opt) => (
							<option key={opt.value} value={opt.value}>
								{opt.label}
							</option>
						))}
					</select>
					<p className="mt-1 text-[11px] text-slate-400">
						{HYBRID_OPTIONS.find((o) => o.value === policy.hybrid_mode)?.hint}
					</p>
				</div>

				{policy.hybrid_mode === 'UNIFIED_RISK_SCORE' && (
					<div className="p-3 rounded-xl bg-dark-900 border border-dark-800 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
						<label className="space-y-1">
							<span className="text-[11px] text-slate-400 block">Công thức tổng hợp</span>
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
								className="w-full px-2.5 py-1.5 rounded bg-dark-950 border border-dark-700 text-slate-100"
							>
								<option value="weighted_blend">Pha trộn α·ML + (1-α)·Rule</option>
								<option value="additive_boost">Cộng hưởng ML + β·Rule</option>
							</select>
						</label>
						<label className="space-y-1">
							<span className="text-[11px] text-slate-400 block">
								{unifiedConfig.formula === 'weighted_blend' ? 'Trọng số α (ML)' : 'Hệ số cộng β (Rule)'}
							</span>
							<input
								type="number"
								step={0.05}
								min={0}
								max={unifiedConfig.formula === 'weighted_blend' ? 1 : 2}
								disabled={readOnly}
								value={
									unifiedConfig.formula === 'weighted_blend'
										? unifiedConfig.alpha
										: unifiedConfig.beta
								}
								onChange={(e) => {
									const val = parseFloat(e.target.value);
									if (!Number.isNaN(val)) {
										updatePolicy({
											unified_risk:
												unifiedConfig.formula === 'weighted_blend'
													? { ...unifiedConfig, alpha: val }
													: { ...unifiedConfig, beta: val },
										});
									}
								}}
								className="w-full px-2.5 py-1.5 rounded bg-dark-950 border border-dark-700 text-slate-100 font-mono"
							/>
						</label>
						<label className="space-y-1">
							<span className="text-[11px] text-slate-400 block">Ngưỡng REVIEW (0–100)</span>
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
								className="w-full px-2.5 py-1.5 rounded bg-dark-950 border border-dark-700 text-slate-100 font-mono"
							/>
						</label>
						<label className="space-y-1">
							<span className="text-[11px] text-slate-400 block">Ngưỡng REJECT (0–100)</span>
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
								className="w-full px-2.5 py-1.5 rounded bg-dark-950 border border-dark-700 text-slate-100 font-mono"
							/>
						</label>
					</div>
				)}

				{policy.hybrid_mode === 'MATRIX_2D' && (
					<div className="p-3 rounded-xl bg-dark-900 border border-dark-800 space-y-3 text-xs">
						<div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
							<label className="space-y-1">
								<span className="text-[10px] text-slate-400 block">ML Low max</span>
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
									className="w-full px-2 py-1 rounded bg-dark-950 border border-dark-700 font-mono text-slate-100"
								/>
							</label>
							<label className="space-y-1">
								<span className="text-[10px] text-slate-400 block">ML High min</span>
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
									className="w-full px-2 py-1 rounded bg-dark-950 border border-dark-700 font-mono text-slate-100"
								/>
							</label>
							<label className="space-y-1">
								<span className="text-[10px] text-slate-400 block">Rule Low max</span>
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
									className="w-full px-2 py-1 rounded bg-dark-950 border border-dark-700 font-mono text-slate-100"
								/>
							</label>
							<label className="space-y-1">
								<span className="text-[10px] text-slate-400 block">Rule High min</span>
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
									className="w-full px-2 py-1 rounded bg-dark-950 border border-dark-700 font-mono text-slate-100"
								/>
							</label>
						</div>

						<div className="overflow-x-auto">
							<table className="w-full text-left border-collapse text-[11px] font-mono">
								<thead>
									<tr className="border-b border-dark-800 text-slate-400">
										<th className="py-1.5 pr-2">Rule \ ML Tier</th>
										{TIERS.map((mlTier) => (
											<th key={mlTier} className="py-1.5 px-2 text-center">
												ML: {mlTier}
											</th>
										))}
									</tr>
								</thead>
								<tbody className="divide-y divide-dark-800">
									{TIERS.map((rTier) => (
										<tr key={rTier}>
											<td className="py-1.5 pr-2 font-bold text-slate-300">
												Rule: {rTier}
											</td>
											{TIERS.map((mlTier) => {
												const cellVal = matrixConfig.matrix[rTier][mlTier];
												return (
													<td key={mlTier} className="py-1.5 px-2">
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
															className="w-full px-2 py-1 rounded bg-dark-950 border border-dark-700 text-slate-100 text-center"
														>
															{MATRIX_ACTIONS.map((act) => (
																<option key={act} value={act}>
																	{act}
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
					</div>
				)}

				{policy.hybrid_mode === 'RULE_AST_ONLY' && (
					<div className="p-3 rounded-xl bg-dark-900 border border-dark-800 grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
						<label className="space-y-1">
							<span className="text-[11px] text-slate-400 block">Khi không có luật nào khớp</span>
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
								className="w-full px-2.5 py-1.5 rounded bg-dark-950 border border-dark-700 text-slate-100"
							>
								<option value="ALLOW">Trả về ALLOW mặc định</option>
								<option value="ML_THRESHOLD">Kiểm tra ngưỡng ML fallback</option>
							</select>
						</label>
						<label className="space-y-1">
							<span className="text-[11px] text-slate-400 block">Ngưỡng ML fallback (0–1)</span>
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
								className="w-full px-2.5 py-1.5 rounded bg-dark-950 border border-dark-700 font-mono text-slate-100 disabled:opacity-50"
							/>
						</label>
					</div>
				)}

				{/* ALLOW Rule Exemption Gate */}
				<div className="p-3 rounded-xl bg-dark-900 border border-dark-800 flex flex-wrap items-center justify-between gap-3 text-xs">
					<label className="flex items-center gap-2 cursor-pointer">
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
							className="rounded border-dark-700 bg-dark-950 text-brand-500"
						/>
						<span className="text-slate-200">
							Cho phép ML vượt ngưỡng cực đoan ghi đè luật miễn trừ <code className="font-mono text-emerald-300">ALLOW</code> (đưa về <code className="font-mono text-amber-300">REVIEW</code>)
						</span>
					</label>

					<label className="flex items-center gap-2 font-mono text-[11px] text-slate-300">
						<span>Ngưỡng cực đoan</span>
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
							className="w-20 px-2 py-1 rounded bg-dark-950 border border-dark-700 text-right text-slate-100 disabled:opacity-50"
						/>
					</label>
				</div>
			</div>
		</div>
	);
}
