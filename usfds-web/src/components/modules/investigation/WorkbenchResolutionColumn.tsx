import { useState } from 'react';
import { Link } from 'react-router-dom';
import {
	ArrowUpRight,
	CheckCircle2,
	ClipboardCheck,
	FilePlus2,
	History,
	MessageSquarePlus,
	Save,
	ShieldAlert,
	Unlock,
} from 'lucide-react';
import type { CaseAction, EntityType, Workbench } from '../../../types/investigation';
import { useActorContext } from '@/hooks/useActorContext';
import {
	BUTTON_DANGER_CLASS,
	BUTTON_PRIMARY_CLASS,
	BUTTON_SECONDARY_CLASS,
	ENTITY_TYPES,
	FRAUD_REASONS,
	FormField,
	INPUT_CLASS,
	LEGITIMATE_REASONS,
	StatusBadge,
	formatDateTime,
	formatLabel,
} from './investigationShared';

type RailTab = 'decision' | 'workflow' | 'audit';

export function DecisionAndAuditColumn({
	projectId,
	data,
	disabled,
	draftPending,
	onMutate,
	onCreateRuleDraft,
}: {
	projectId: string;
	data: Workbench;
	disabled: boolean;
	draftPending: boolean;
	onMutate: (action: string, payload: CaseAction, noteText?: string) => void;
	onCreateRuleDraft: () => void;
}) {
	const { features } = useActorContext(projectId);
	const canReview = features.reviewCase.allowed;
	const canEscalate = features.escalateCase.allowed;
	const canReopen = features.reopenCase.allowed;
	const canCreateRule = features.createRule.allowed;
	const canCreateReport = features.createReport.allowed;

	const { case: item, audit_logs: logs } = data;
	const isResolved = item.status.startsWith('RESOLVED');

	const [railTab, setRailTab] = useState<RailTab>('decision');
	const [verdict, setVerdict] = useState<'FRAUD' | 'LEGITIMATE'>('FRAUD');
	const [reason, setReason] = useState('');
	const [resolutionSummary, setResolutionSummary] = useState('');
	const [blocked, setBlocked] = useState<EntityType[]>(['USER_ID']);

	const [workflowNote, setWorkflowNote] = useState('');
	const [investigationNote, setInvestigationNote] = useState('');

	const entities = ENTITY_TYPES.map((entityType) => ({
		entity_type: entityType,
		entity_value:
			entityType === 'USER_ID'
				? item.user_id
				: String(item.attributes[entityType.toLowerCase()] ?? ''),
	})).filter((entity) => Boolean(entity.entity_value));

	const handleResolveSubmit = (event: React.FormEvent) => {
		event.preventDefault();
		onMutate('resolve', {
			expected_version: item.version,
			verdict,
			reason,
			summary: resolutionSummary,
			block_entities:
				verdict === 'FRAUD'
					? entities.filter((entity) => blocked.includes(entity.entity_type))
					: [],
		});
		setResolutionSummary('');
	};

	const handleReopen = () => {
		onMutate('reopen', {
			expected_version: item.version,
			summary: resolutionSummary,
		});
		setResolutionSummary('');
	};

	const handlePendingCustomer = () => {
		onMutate('pending-customer', {
			expected_version: item.version,
			summary: workflowNote,
		});
		setWorkflowNote('');
	};

	const handleEscalate = () => {
		onMutate('escalate', {
			expected_version: item.version,
			summary: workflowNote,
		});
		setWorkflowNote('');
	};

	const handleAddNote = (event: React.FormEvent) => {
		event.preventDefault();
		onMutate('note', { expected_version: item.version }, investigationNote);
		setInvestigationNote('');
	};

	const summaryLength = resolutionSummary.trim().length;
	const workflowLength = workflowNote.trim().length;
	const hasWorkflowSection = !isResolved && (canReview || canEscalate);

	return (
		<aside
			aria-label="Xử lý hồ sơ và nhật ký kiểm toán"
			className="min-w-0 overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm"
		>
			{/* Unified Rail Header & Tab Switcher */}
			<div className="border-b border-dark-800 p-3 space-y-2.5">
				<div className="flex items-center justify-between gap-2">
					<h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
						Xử lý &amp; kiểm toán
					</h2>
					<StatusBadge value={item.status} />
				</div>

				<div
					role="tablist"
					aria-label="Khu vực thao tác hồ sơ"
					className="grid grid-cols-3 gap-1 rounded-lg bg-dark-950 p-1 text-[11px]"
				>
					<button
						type="button"
						role="tab"
						aria-selected={railTab === 'decision'}
						onClick={() => setRailTab('decision')}
						className={`flex items-center justify-center gap-1 rounded-md px-2 py-1.5 font-medium transition-colors cursor-pointer focus-ring ${
							railTab === 'decision'
								? 'bg-brand-600 text-white shadow-sm'
								: 'text-slate-300 hover:text-slate-100'
						}`}
					>
						<CheckCircle2 size={12} aria-hidden="true" />
						<span>Kết luận</span>
					</button>
					<button
						type="button"
						role="tab"
						aria-selected={railTab === 'workflow'}
						onClick={() => setRailTab('workflow')}
						className={`flex items-center justify-center gap-1 rounded-md px-2 py-1.5 font-medium transition-colors cursor-pointer focus-ring ${
							railTab === 'workflow'
								? 'bg-brand-600 text-white shadow-sm'
								: 'text-slate-300 hover:text-slate-100'
						}`}
					>
						<MessageSquarePlus size={12} aria-hidden="true" />
						<span>Thao tác &amp; ghi chú</span>
					</button>
					<button
						type="button"
						role="tab"
						aria-selected={railTab === 'audit'}
						onClick={() => setRailTab('audit')}
						className={`flex items-center justify-center gap-1 rounded-md px-2 py-1.5 font-medium transition-colors cursor-pointer focus-ring ${
							railTab === 'audit'
								? 'bg-brand-600 text-white shadow-sm'
								: 'text-slate-300 hover:text-slate-100'
						}`}
					>
						<History size={12} aria-hidden="true" />
						<span>Nhật ký ({logs.length})</span>
					</button>
				</div>
			</div>

			{/* Tab Body */}
			<div className="p-4" role="tabpanel">
				{railTab === 'decision' && (
					<div className="space-y-3.5 text-xs">
						{isResolved ? (
							<>
								<dl className="divide-y divide-dark-800 rounded-lg border border-dark-800 bg-dark-950/50">
									<div className="flex items-center justify-between gap-2 px-3 py-2">
										<dt className="text-[11px] text-slate-400">Trạng thái kết luận</dt>
										<dd><StatusBadge value={item.status} /></dd>
									</div>
									<div className="flex items-center justify-between gap-2 px-3 py-2">
										<dt className="text-[11px] text-slate-400">Mã lý do</dt>
										<dd className="font-mono font-semibold text-slate-100">
											{formatLabel(item.resolution_reason || '--')}
										</dd>
									</div>
									<div className="flex items-center justify-between gap-2 px-3 py-2">
										<dt className="text-[11px] text-slate-400">Nhãn xác thực</dt>
										<dd className="rounded border border-dark-700 bg-dark-900 px-2 py-0.5 font-mono font-bold text-slate-100">
											verified_label = {item.verified_label}
										</dd>
									</div>
									<div className="px-3 py-2.5">
										<dt className="text-[11px] text-slate-400">Tóm tắt bằng chứng</dt>
										<dd className="mt-1 break-words text-slate-200">
											{item.resolution_summary}
										</dd>
									</div>
									<div className="px-3 py-2 text-[11px] text-slate-400">
										Xử lý bởi <strong className="text-slate-200">{item.resolved_by}</strong> lúc{' '}
										{formatDateTime(item.resolved_at)}
									</div>
								</dl>

								<div className="flex flex-wrap gap-2">
									{item.status === 'RESOLVED_FRAUD' && canCreateRule && (
										<button
											type="button"
											className={BUTTON_PRIMARY_CLASS}
											disabled={draftPending || disabled}
											onClick={onCreateRuleDraft}
										>
											<FilePlus2 size={14} aria-hidden="true" />
											<span>Tạo luật từ hồ sơ</span>
										</button>
									)}
									{canCreateReport && (
										<Link
											to={`/reports?tab=compliance&caseId=${item.case_id}`}
											className={BUTTON_SECONDARY_CLASS}
										>
											<span>Xuất hồ sơ SAR</span>
											<ArrowUpRight size={14} aria-hidden="true" />
										</Link>
									)}
									{item.status === 'RESOLVED_LEGITIMATE' && item.triggered_rules.length > 0 && (
										<Link
											to="/investigation/policies?tab=feedback"
											className={BUTTON_SECONDARY_CLASS}
										>
											<span>Xem lại luật nhiễu</span>
											<ArrowUpRight size={14} aria-hidden="true" />
										</Link>
									)}
								</div>

								{canReopen && (
									<div className="space-y-2.5 border-t border-dark-800 pt-3">
										<FormField
											name="Lý do mở lại"
											hint={`${summaryLength}/10 ký tự`}
										>
											<textarea
												className={INPUT_CLASS}
												rows={2}
												placeholder="Giải thích vì sao hồ sơ đã xử lý này cần mở lại..."
												value={resolutionSummary}
												onChange={(event) => setResolutionSummary(event.target.value)}
											/>
										</FormField>
										<button
											type="button"
											className={`${BUTTON_SECONDARY_CLASS} w-full`}
											disabled={disabled || summaryLength < 10}
											onClick={handleReopen}
										>
											<Unlock size={14} aria-hidden="true" />
											<span>Mở lại hồ sơ</span>
										</button>
									</div>
								)}
							</>
						) : canReview ? (
							<form className="space-y-3" onSubmit={handleResolveSubmit}>
								<div
									role="group"
									aria-label="Chọn kết luận xử lý"
									className="grid grid-cols-2 gap-1.5 rounded-lg border border-dark-700 bg-dark-950 p-1"
								>
									<button
										type="button"
										onClick={() => {
											setVerdict('FRAUD');
											setReason('');
										}}
										className={`flex items-center justify-center gap-1.5 rounded-md px-2.5 py-2 text-xs font-semibold transition-colors cursor-pointer ${
											verdict === 'FRAUD'
												? 'bg-rose-600 text-white shadow-sm'
												: 'text-slate-300 hover:text-slate-100'
										}`}
									>
										<ShieldAlert size={14} aria-hidden="true" />
										<span>Xác nhận gian lận</span>
									</button>
									<button
										type="button"
										onClick={() => {
											setVerdict('LEGITIMATE');
											setReason('');
										}}
										className={`flex items-center justify-center gap-1.5 rounded-md px-2.5 py-2 text-xs font-semibold transition-colors cursor-pointer ${
											verdict === 'LEGITIMATE'
												? 'bg-emerald-600 text-white shadow-sm'
												: 'text-slate-300 hover:text-slate-100'
										}`}
									>
										<CheckCircle2 size={14} aria-hidden="true" />
										<span>Đánh dấu hợp lệ</span>
									</button>
								</div>

								<FormField
									name={
										verdict === 'FRAUD'
											? 'Mã loại hình gian lận'
											: 'Lý do cảnh báo sai'
									}
								>
									<select
										aria-label="Lý do xử lý"
										className={INPUT_CLASS}
										value={reason}
										required
										onChange={(event) => setReason(event.target.value)}
									>
										<option value="">Chọn lý do</option>
										{(verdict === 'FRAUD' ? FRAUD_REASONS : LEGITIMATE_REASONS).map(
											(value) => (
												<option key={value} value={value}>
													{formatLabel(value)}
												</option>
											)
										)}
									</select>
								</FormField>

								<FormField
									name="Tóm tắt bằng chứng"
									hint={`${summaryLength}/10 ký tự tối thiểu`}
								>
									<textarea
										aria-label="Tóm tắt bằng chứng"
										className={INPUT_CLASS}
										rows={3}
										value={resolutionSummary}
										required
										minLength={10}
										maxLength={10000}
										placeholder="Tóm tắt kết quả điều tra phục vụ kiểm toán & tuân thủ SAR..."
										onChange={(event) => setResolutionSummary(event.target.value)}
									/>
								</FormField>

								{verdict === 'FRAUD' ? (
									<fieldset className="space-y-2 rounded-lg border border-dark-800 bg-dark-950/60 p-3 text-xs">
										<legend className="px-1 text-[11px] font-semibold uppercase tracking-wide text-slate-300">
											Giảm thiểu khẩn cấp (chặn thực thể)
										</legend>
										{entities.map((entity) => (
											<label
												key={entity.entity_type}
												className="flex cursor-pointer items-start gap-2 break-all text-slate-200"
											>
												<input
													type="checkbox"
													className="mt-0.5 rounded border-dark-600"
													checked={blocked.includes(entity.entity_type)}
													onChange={(event) =>
														setBlocked(
															event.target.checked
																? [...blocked, entity.entity_type]
																: blocked.filter((value) => value !== entity.entity_type)
														)
													}
												/>
												<span>
													<strong className="font-mono text-[11px] text-slate-300">
														{formatLabel(entity.entity_type)}:
													</strong>{' '}
													<span className="font-mono">{entity.entity_value}</span>
												</span>
											</label>
										))}
									</fieldset>
								) : (
									item.triggered_rules.length > 0 && (
										<div className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-950/20 p-2.5 text-xs text-amber-200">
											<span>Luật đã kích hoạt gây cảnh báo sai?</span>
											<Link
												to="/investigation/policies?tab=feedback"
												className="inline-flex items-center gap-1 font-semibold text-amber-300 hover:underline"
											>
												<span>Gắn cờ luật nhiễu</span>
												<ArrowUpRight size={13} aria-hidden="true" />
											</Link>
										</div>
									)
								)}

								<button
									className={
										verdict === 'FRAUD'
											? `${BUTTON_DANGER_CLASS} w-full`
											: `${BUTTON_PRIMARY_CLASS} w-full`
									}
									type="submit"
									disabled={disabled || !reason || summaryLength < 10}
								>
									<CheckCircle2 size={14} aria-hidden="true" />
									<span>
										{verdict === 'FRAUD'
											? 'Gửi xác nhận gian lận'
											: 'Gửi xác nhận hợp lệ (cảnh báo sai)'}
									</span>
								</button>
							</form>
						) : (
							<p className="py-4 text-center text-xs text-slate-400">
								Bạn chỉ có quyền xem hồ sơ này.
							</p>
						)}
					</div>
				)}

				{railTab === 'workflow' && (
					<div className="space-y-4 text-xs">
						{hasWorkflowSection && (
							<div className="space-y-3">
								<div>
									<h3 className="text-xs font-semibold text-slate-100">
										Xác minh khách hàng &amp; leo thang
									</h3>
									<p className="mt-0.5 text-[11px] text-slate-400">
										Ghi trạng thái liên hệ khách hàng hoặc nâng mức ưu tiên nghiêm trọng
									</p>
								</div>
								<FormField
									name="Ghi chú xác minh / leo thang"
									hint={`${workflowLength}/10 ký tự tối thiểu`}
								>
									<textarea
										className={INPUT_CLASS}
										rows={2}
										placeholder="Nhập kết quả liên hệ khách hàng hoặc lý do leo thang..."
										value={workflowNote}
										onChange={(event) => setWorkflowNote(event.target.value)}
									/>
								</FormField>
								<div className="space-y-2">
									{canReview && (
										<button
											type="button"
											className={`${BUTTON_SECONDARY_CLASS} w-full`}
											disabled={disabled || workflowLength < 10}
											onClick={handlePendingCustomer}
										>
											<ClipboardCheck size={14} aria-hidden="true" />
											<span>Đánh dấu chờ phản hồi khách hàng</span>
										</button>
									)}
									{canEscalate && (
										<button
											type="button"
											className={`${BUTTON_SECONDARY_CLASS} w-full`}
											disabled={disabled || workflowLength < 10}
											onClick={handleEscalate}
										>
											<ShieldAlert size={14} aria-hidden="true" />
											<span>Leo thang lên mức ưu tiên nghiêm trọng</span>
										</button>
									)}
								</div>
							</div>
						)}

						{canReview && (
							<div
								className={
									hasWorkflowSection ? 'border-t border-dark-800 pt-4' : ''
								}
							>
								<form className="space-y-2.5" onSubmit={handleAddNote}>
									<div>
										<h3 className="text-xs font-semibold text-slate-100">
											Ghi chú điều tra nội bộ
										</h3>
										<p className="mt-0.5 text-[11px] text-slate-400">
											Lưu quan sát có dấu thời gian vào nhật ký kiểm toán
										</p>
									</div>
									<FormField name="Nội dung ghi chú">
										<textarea
											className={INPUT_CLASS}
											rows={3}
											maxLength={10000}
											required
											placeholder="Thêm ghi chú điều tra nội bộ..."
											value={investigationNote}
											onChange={(event) => setInvestigationNote(event.target.value)}
										/>
									</FormField>
									<button
										type="submit"
										className={`${BUTTON_SECONDARY_CLASS} w-full`}
										disabled={disabled || !investigationNote.trim()}
									>
										<Save size={14} aria-hidden="true" />
										<span>Thêm ghi chú</span>
									</button>
								</form>
							</div>
						)}

						{!hasWorkflowSection && !canReview && (
							<p className="py-4 text-center text-xs text-slate-400">
								Không có thao tác điều tra khả dụng ở trạng thái hiện tại.
							</p>
						)}
					</div>
				)}

				{railTab === 'audit' && (
					<div className="text-xs">
						{logs.length > 0 ? (
							<ol className="max-h-[540px] space-y-2.5 overflow-y-auto pr-1">
								{logs.map((log) => (
									<li
										key={log.log_id}
										className="space-y-1 border-b border-dark-800 pb-2.5 last:border-b-0 last:pb-0"
									>
										<div className="flex items-center justify-between gap-2">
											<span className="font-mono font-semibold text-brand-300">
												{formatLabel(log.action)}
											</span>
											<span className="font-mono text-[11px] tabular-nums text-slate-400">
												{formatDateTime(log.created_at)}
											</span>
										</div>
										<p className="font-mono text-[11px] text-slate-400">
											Người thực hiện: {log.actor}
										</p>
										{log.note && (
											<p className="break-words text-slate-200">{log.note}</p>
										)}
										{Object.keys(log.details || {}).length > 0 && (
											<details className="pt-1">
												<summary className="cursor-pointer text-[11px] font-medium text-brand-400 hover:underline">
													Kiểm tra khác biệt siêu dữ liệu
												</summary>
												<pre className="mt-1.5 max-h-36 overflow-auto rounded border border-dark-800 bg-dark-950 p-2 font-mono text-[11px] text-slate-300">
													{JSON.stringify(log.details, null, 2)}
												</pre>
											</details>
										)}
									</li>
								))}
							</ol>
						) : (
							<p className="py-6 text-center text-xs text-slate-400">
								Chưa có bản ghi kiểm toán nào cho hồ sơ này.
							</p>
						)}
					</div>
				)}
			</div>
		</aside>
	);
}
