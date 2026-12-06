import { useEffect, useMemo, useState } from 'react';
import type { FormEvent } from 'react';
import { AlertTriangle, CheckCircle2, RefreshCw, Save, SlidersHorizontal } from 'lucide-react';
import { Button } from '@/components/common/Button';
import { useLabelFeedbackPolicy } from '@/hooks/useLabelFeedbackPolicy';
import { formatDate } from '@/utils/formatters';
import type {
	FeedbackPolicyDescriptor,
	FeedbackPolicyParamSpec,
	LabelFeedbackPolicyConfig,
} from '@/types/systemMetadata';

type PolicyParamMap = Record<string, string | number | boolean | null>;

function buildDefaultParams(
	descriptor: FeedbackPolicyDescriptor | undefined,
	existing: PolicyParamMap
): PolicyParamMap {
	if (!descriptor) {
		return existing;
	}
	const next: PolicyParamMap = { ...existing };
	for (const spec of descriptor.params_schema) {
		if (next[spec.name] === undefined && spec.default !== undefined) {
			next[spec.name] = spec.default ?? null;
		}
	}
	return next;
}

export function LabelFeedbackPolicySection() {
	const {
		policyData,
		isLoading,
		isError,
		error,
		updatePolicy,
		isUpdating,
		updateError,
	} = useLabelFeedbackPolicy();

	const [draft, setDraft] = useState<LabelFeedbackPolicyConfig | null>(null);
	const [savedBanner, setSavedBanner] = useState<string | null>(null);
	const [localError, setLocalError] = useState<string | null>(null);

	useEffect(() => {
		if (policyData?.config) {
			setDraft(policyData.config);
		}
	}, [policyData]);

	const unflaggedPolicies = policyData?.available_unflagged_policies ?? [];
	const readinessPolicies = policyData?.available_readiness_policies ?? [];

	const selectedUnflaggedDesc = useMemo(
		() => unflaggedPolicies.find((p) => p.policy_key === draft?.unflagged_policy),
		[unflaggedPolicies, draft?.unflagged_policy]
	);

	const selectedReadinessDesc = useMemo(
		() => readinessPolicies.find((p) => p.policy_key === draft?.readiness_policy),
		[readinessPolicies, draft?.readiness_policy]
	);

	const handleUnflaggedPolicyChange = (policyKey: string) => {
		if (!draft) {
			return;
		}
		const desc = unflaggedPolicies.find((p) => p.policy_key === policyKey);
		const defaults: PolicyParamMap = {};
		for (const spec of desc?.params_schema ?? []) {
			if (spec.default !== undefined) {
				defaults[spec.name] = spec.default ?? null;
			}
		}
		setDraft({
			...draft,
			unflagged_policy: policyKey,
			unflagged_params: buildDefaultParams(desc, defaults),
		});
		setSavedBanner(null);
	};

	const handleReadinessPolicyChange = (policyKey: string) => {
		if (!draft) {
			return;
		}
		const desc = readinessPolicies.find((p) => p.policy_key === policyKey);
		const defaults: PolicyParamMap = {};
		for (const spec of desc?.params_schema ?? []) {
			if (spec.default !== undefined) {
				defaults[spec.name] = spec.default ?? null;
			}
		}
		setDraft({
			...draft,
			readiness_policy: policyKey,
			readiness_params: buildDefaultParams(desc, defaults),
		});
		setSavedBanner(null);
	};

	const renderParamInput = (
		prefix: 'unflagged' | 'readiness',
		spec: FeedbackPolicyParamSpec,
		params: PolicyParamMap,
		onChange: (nextParams: PolicyParamMap) => void
	) => {
		const rawVal = params[spec.name] ?? spec.default ?? '';
		const inputId = `feedback-${prefix}-param-${spec.name}`;

		if (spec.param_type === 'boolean') {
			return (
				<div key={spec.name} className="space-y-1">
					<label htmlFor={inputId} className="inline-flex items-center gap-2 text-xs text-slate-200 cursor-pointer">
						<input
							id={inputId}
							type="checkbox"
							checked={Boolean(rawVal)}
							onChange={(e) => onChange({ ...params, [spec.name]: e.target.checked })}
							className="rounded border-dark-600 bg-dark-950 text-brand-500"
						/>
						<span>{spec.label}</span>
					</label>
					{spec.description && <p className="text-[11px] text-slate-400">{spec.description}</p>}
				</div>
			);
		}

		if (spec.param_type === 'select' && spec.options && spec.options.length > 0) {
			return (
				<div key={spec.name} className="space-y-1">
					<label htmlFor={inputId} className="block text-xs text-slate-300 font-medium">
						{spec.label}
					</label>
					<select
						id={inputId}
						value={String(rawVal)}
						onChange={(e) => onChange({ ...params, [spec.name]: e.target.value })}
						className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
					>
						{spec.options.map((opt) => (
							<option key={opt.value} value={opt.value}>
								{opt.label}
							</option>
						))}
					</select>
					{spec.description && <p className="text-[11px] text-slate-400">{spec.description}</p>}
				</div>
			);
		}

		const isInt = spec.param_type === 'integer' || spec.param_type === 'int';
		const isFloat = spec.param_type === 'number' || spec.param_type === 'float';
		const isNumeric = isInt || isFloat;
		return (
			<div key={spec.name} className="space-y-1">
				<label htmlFor={inputId} className="block text-xs text-slate-300 font-medium">
					{spec.label}
				</label>
				<input
					id={inputId}
					type={isNumeric ? 'number' : 'text'}
					min={spec.min_value ?? undefined}
					max={spec.max_value ?? undefined}
					step={isFloat ? '0.01' : isInt ? '1' : undefined}
					value={rawVal === null || rawVal === undefined ? '' : String(rawVal)}
					onChange={(e) => {
						const v = e.target.value;
						if (isInt) {
							if (v === '') {
								onChange({ ...params, [spec.name]: '' });
							} else {
								const parsed = parseInt(v, 10);
								onChange({ ...params, [spec.name]: Number.isNaN(parsed) ? '' : parsed });
							}
						} else if (isFloat) {
							if (v === '') {
								onChange({ ...params, [spec.name]: '' });
							} else {
								const parsed = parseFloat(v);
								onChange({ ...params, [spec.name]: Number.isNaN(parsed) ? '' : parsed });
							}
						} else {
							onChange({ ...params, [spec.name]: v });
						}
					}}
					className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100 focus:border-brand-500 focus:outline-none"
				/>
				{spec.description && <p className="text-[11px] text-slate-400">{spec.description}</p>}
			</div>
		);
	};

	const validateNumericParams = (
		desc: FeedbackPolicyDescriptor | undefined,
		params: PolicyParamMap
	): { ok: true; clean: PolicyParamMap } | { ok: false; message: string } => {
		const clean: PolicyParamMap = { ...params };
		for (const spec of desc?.params_schema ?? []) {
			const isInt = spec.param_type === 'integer' || spec.param_type === 'int';
			const isFloat = spec.param_type === 'number' || spec.param_type === 'float';
			if (!isInt && !isFloat) {
				continue;
			}
			const raw = clean[spec.name] ?? spec.default;
			const num = typeof raw === 'number' ? raw : raw === '' || raw === null || raw === undefined ? NaN : Number(raw);
			if (Number.isNaN(num)) {
				return { ok: false, message: `Tham số "${spec.label}" yêu cầu giá trị số hợp lệ.` };
			}
			clean[spec.name] = isInt ? Math.trunc(num) : num;
		}
		return { ok: true, clean };
	};

	const handleSubmit = async (e: FormEvent) => {
		e.preventDefault();
		if (!draft) {
			return;
		}
		setLocalError(null);
		setSavedBanner(null);
		const uCheck = validateNumericParams(selectedUnflaggedDesc, draft.unflagged_params);
		if (!uCheck.ok) {
			setLocalError(uCheck.message);
			return;
		}
		const rCheck = validateNumericParams(selectedReadinessDesc, draft.readiness_params);
		if (!rCheck.ok) {
			setLocalError(rCheck.message);
			return;
		}
		try {
			await updatePolicy({
				...draft,
				unflagged_params: uCheck.clean,
				readiness_params: rCheck.clean,
			});
			setSavedBanner('Đã lưu cấu hình chính sách phản hồi nhãn. Các lần đồng bộ tiếp theo sẽ tự áp dụng.');
		} catch (err) {
			setLocalError(err instanceof Error ? err.message : 'Không thể lưu chính sách phản hồi nhãn');
		}
	};

	const visibleError =
		localError || updateError || (isError ? error?.message || 'Không thể tải chính sách phản hồi nhãn' : null);

	return (
		<section
			aria-label="Cấu hình phản hồi nhãn tự động"
			className="bg-dark-900 border border-dark-700/80 rounded-xl p-5 space-y-4"
		>
			<div className="flex flex-wrap items-start justify-between gap-3 border-b border-dark-800 pb-3">
				<div>
					<h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
						<RefreshCw className="w-4 h-4 text-brand-400" aria-hidden="true" />
						<span>Cấu hình vòng lặp phản hồi nhãn tự động (Label Feedback)</span>
					</h2>
					<p className="text-xs text-slate-400 mt-0.5">
						Thiết lập chính sách gán nhãn cho giao dịch chưa gắn cờ, tiêu chí mở khóa huấn luyện và ngưỡng Hard ML Gates.
					</p>
				</div>
				{policyData?.updated_at && (
					<div className="text-[11px] text-slate-400 font-mono">
						Cập nhật: {formatDate(policyData.updated_at)}
						{policyData.updated_by ? ` · ${policyData.updated_by}` : ''}
					</div>
				)}
			</div>

			{visibleError && (
				<div
					role="alert"
					className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-center gap-2"
				>
					<AlertTriangle className="w-4 h-4 shrink-0 text-rose-400" aria-hidden="true" />
					<span>{visibleError}</span>
				</div>
			)}

			{savedBanner && (
				<div
					role="status"
					className="p-3 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-300 flex items-center gap-2"
				>
					<CheckCircle2 className="w-4 h-4 shrink-0 text-emerald-400" aria-hidden="true" />
					<span>{savedBanner}</span>
				</div>
			)}

			{isLoading || !draft ? (
				<div className="py-4 text-xs text-slate-400">Đang tải cấu hình chính sách phản hồi nhãn...</div>
			) : (
				<form onSubmit={handleSubmit} className="space-y-5">
					<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
						{/* Unflagged Policy Selector + Dynamic Params */}
						<div className="p-4 rounded-xl bg-dark-950/60 border border-dark-800 space-y-3">
							<label htmlFor="feedback-unflagged-policy" className="block text-xs font-semibold text-slate-200">
								Chính sách xử lý giao dịch chưa bị gắn cờ
							</label>
							<select
								id="feedback-unflagged-policy"
								value={draft.unflagged_policy}
								onChange={(e) => handleUnflaggedPolicyChange(e.target.value)}
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
							>
								{unflaggedPolicies.map((p) => (
									<option key={p.policy_key} value={p.policy_key}>
										{p.display_name}
									</option>
								))}
							</select>
							{selectedUnflaggedDesc?.description && (
								<p className="text-[11px] text-slate-400 leading-relaxed">
									{selectedUnflaggedDesc.description}
								</p>
							)}
							{(selectedUnflaggedDesc?.params_schema ?? []).length > 0 && (
								<div className="pt-2 border-t border-dark-800 space-y-3">
									{selectedUnflaggedDesc!.params_schema.map((spec) =>
										renderParamInput('unflagged', spec, draft.unflagged_params, (nextParams) =>
											setDraft({ ...draft, unflagged_params: nextParams })
										)
									)}
								</div>
							)}
						</div>

						{/* Readiness Policy Selector + Dynamic Params */}
						<div className="p-4 rounded-xl bg-dark-950/60 border border-dark-800 space-y-3">
							<label htmlFor="feedback-readiness-policy" className="block text-xs font-semibold text-slate-200">
								Chính sách điều kiện sẵn sàng huấn luyện
							</label>
							<select
								id="feedback-readiness-policy"
								value={draft.readiness_policy}
								onChange={(e) => handleReadinessPolicyChange(e.target.value)}
								className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
							>
								{readinessPolicies.map((p) => (
									<option key={p.policy_key} value={p.policy_key}>
										{p.display_name}
									</option>
								))}
							</select>
							{selectedReadinessDesc?.description && (
								<p className="text-[11px] text-slate-400 leading-relaxed">
									{selectedReadinessDesc.description}
								</p>
							)}
							{(selectedReadinessDesc?.params_schema ?? []).length > 0 && (
								<div className="pt-2 border-t border-dark-800 space-y-3">
									{selectedReadinessDesc!.params_schema.map((spec) =>
										renderParamInput('readiness', spec, draft.readiness_params, (nextParams) =>
											setDraft({ ...draft, readiness_params: nextParams })
										)
									)}
								</div>
							)}
						</div>
					</div>

					{/* Hard ML Gates & Poller Controls */}
					<div className="p-4 rounded-xl bg-dark-950/60 border border-dark-800 space-y-3">
						<div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
							<SlidersHorizontal className="w-3.5 h-3.5 text-brand-400" aria-hidden="true" />
							<span>Ngưỡng tối thiểu bắt buộc (Hard ML Gates) & Điều phối</span>
						</div>
						<div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-3">
							<div>
								<label htmlFor="feedback-min-labeled-rows" className="block text-[11px] text-slate-400 mb-1">
									Tổng số dòng có nhãn tối thiểu
								</label>
								<input
									id="feedback-min-labeled-rows"
									type="number"
									min={1}
									value={draft.min_labeled_rows}
									onChange={(e) =>
										setDraft({ ...draft, min_labeled_rows: Math.max(1, parseInt(e.target.value || '1', 10)) })
									}
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100"
								/>
							</div>
							<div>
								<label htmlFor="feedback-min-pos" className="block text-[11px] text-slate-400 mb-1">
									Số mẫu gian lận tối thiểu (Fraud = 1)
								</label>
								<input
									id="feedback-min-pos"
									type="number"
									min={1}
									value={draft.min_positive_samples}
									onChange={(e) =>
										setDraft({
											...draft,
											min_positive_samples: Math.max(1, parseInt(e.target.value || '1', 10)),
										})
									}
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100"
								/>
							</div>
							<div>
								<label htmlFor="feedback-min-neg" className="block text-[11px] text-slate-400 mb-1">
									Số mẫu hợp lệ tối thiểu (Legit = 0)
								</label>
								<input
									id="feedback-min-neg"
									type="number"
									min={1}
									value={draft.min_negative_samples}
									onChange={(e) =>
										setDraft({
											...draft,
											min_negative_samples: Math.max(1, parseInt(e.target.value || '1', 10)),
										})
									}
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100"
								/>
							</div>
							<div>
								<label htmlFor="feedback-debounce-sec" className="block text-[11px] text-slate-400 mb-1">
									Thời gian gom thay đổi (giây)
								</label>
								<input
									id="feedback-debounce-sec"
									type="number"
									min={0}
									value={draft.debounce_seconds}
									onChange={(e) =>
										setDraft({ ...draft, debounce_seconds: Math.max(0, parseInt(e.target.value || '0', 10)) })
									}
									className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100"
								/>
							</div>
						</div>

						<div className="flex flex-wrap items-center justify-between gap-3 pt-2">
							<label htmlFor="feedback-allow-manual-promote" className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
								<input
									id="feedback-allow-manual-promote"
									type="checkbox"
									checked={draft.allow_manual_promote}
									onChange={(e) => setDraft({ ...draft, allow_manual_promote: e.target.checked })}
									className="rounded border-dark-600 bg-dark-950 text-brand-500"
								/>
								<span>Cho phép mở khóa huấn luyện thủ công khi Hard ML Gates đạt ngưỡng</span>
							</label>

							<Button
								type="submit"
								isLoading={isUpdating}
								leftIcon={<Save className="w-3.5 h-3.5" aria-hidden="true" />}
							>
								Lưu chính sách phản hồi nhãn
							</Button>
						</div>
					</div>
				</form>
			)}
		</section>
	);
}

export default LabelFeedbackPolicySection;
