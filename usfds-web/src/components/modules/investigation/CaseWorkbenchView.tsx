import { useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
	Activity,
	ArrowLeft,
	CheckCircle2,
	ExternalLink,
	FileSearch,
	ListTree,
	Network,
	X,
} from 'lucide-react';
import { useCaseWorkbench } from '../../../hooks/useCaseWorkbench';
import {
	BUTTON_SECONDARY_CLASS,
	ErrorNotice,
	ScoreBar,
	StatusBadge,
	formatCurrencyAmount,
	formatDateTime,
} from './investigationShared';
import { NetworkGraphExplorer } from './NetworkGraphExplorer';
import {
	BehaviorBaselineTabPanel,
	DetailsAndRelatedTabPanel,
	EvidenceTabPanel,
} from './WorkbenchPanels';
import { DecisionAndAuditColumn } from './WorkbenchResolutionColumn';

type WorkbenchTab = 'evidence' | 'behavior' | 'network' | 'details';

export function CaseWorkbenchView({
	projectId,
	readOnly,
}: {
	projectId: string;
	readOnly: boolean;
}) {
	const { caseId = '' } = useParams();
	return (
		<CaseWorkbench
			key={`${projectId}:${caseId}`}
			projectId={projectId}
			caseId={caseId}
			readOnly={readOnly}
		/>
	);
}

function CaseWorkbench({
	projectId,
	caseId,
	readOnly,
}: {
	projectId: string;
	caseId: string;
	readOnly: boolean;
}) {
	const [activeTab, setActiveTab] = useState<WorkbenchTab>('evidence');
	const {
		days,
		setDays,
		autoAdvance,
		setAutoAdvance,
		notice,
		dismissNotice,
		workbench,
		isPending,
		isFetching,
		error,
		isMutating,
		isDraftPending,
		mutateCase,
		createRuleDraft,
	} = useCaseWorkbench(projectId, caseId);

	if (isPending) {
		return (
			<div
				role="status"
				className="rounded-xl border border-dark-700/80 bg-dark-900 p-8 text-center text-sm text-slate-300"
			>
				Đang tải không gian làm việc điều tra hồ sơ...
			</div>
		);
	}

	if (!workbench) {
		return (
			<div className="space-y-4">
				<Link to="/investigation" className={BUTTON_SECONDARY_CLASS}>
					<ArrowLeft size={15} aria-hidden="true" />
					<span>Quay lại hàng đợi hồ sơ</span>
				</Link>
				<ErrorNotice error={error} />
			</div>
		);
	}

	const { case: item, profile } = workbench;
	const disabled = isMutating || readOnly || isFetching;

	const anomalyCount = profile.comparison.filter((row) => row.is_anomalous).length;
	const amountRatio =
		profile.avg_amount && profile.avg_amount > 0
			? item.amount / profile.avg_amount
			: null;
	const topRulePreview =
		item.triggered_rules[0]?.rule_code || item.triggered_rule_codes[0] || null;

	return (
		<div className="min-w-0 space-y-4">
			{/* Unified Case Header & Triage KPI Strip */}
			<header className="overflow-hidden rounded-xl border border-dark-700/60 bg-dark-900 shadow-sm divide-y divide-dark-800">
				<div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
					<div className="flex min-w-0 flex-wrap items-center gap-3">
						<Link to="/investigation" className={BUTTON_SECONDARY_CLASS}>
							<ArrowLeft size={14} aria-hidden="true" />
							<span>Hàng đợi</span>
						</Link>
						<div className="flex min-w-0 flex-wrap items-center gap-2">
							<h1 className="break-all font-mono text-base font-bold text-slate-100">
								{item.case_code}
							</h1>
							<StatusBadge value={item.priority} />
							<StatusBadge value={item.status} />
							<StatusBadge value={item.final_action} />
							<span className="rounded border border-dark-700 bg-dark-950 px-2 py-0.5 font-mono text-[11px] tabular-nums text-slate-400">
								v{item.version}
							</span>
						</div>
					</div>

					<label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-dark-700 bg-dark-950 px-3 py-1.5 text-xs text-slate-300">
						<input
							type="checkbox"
							checked={autoAdvance}
							onChange={(event) => setAutoAdvance(event.target.checked)}
						/>
						<span>Tự động chuyển hồ sơ kế tiếp</span>
					</label>
				</div>

				{/* 5-column KPI Strip */}
				<dl className="grid grid-cols-2 divide-y divide-dark-800 text-xs md:grid-cols-5 md:divide-x md:divide-y-0">
					<div className="min-w-0 px-4 py-2.5">
						<dt className="text-[11px] text-slate-400">Số tiền giao dịch</dt>
						<dd className="mt-1 flex flex-wrap items-baseline gap-1.5">
							<span className="font-mono text-sm font-bold tabular-nums text-slate-100">
								{formatCurrencyAmount(item.amount)}
							</span>
							{amountRatio !== null && amountRatio >= 2 && (
								<span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold tabular-nums text-amber-300">
									{amountRatio.toFixed(1)}x TB
								</span>
							)}
						</dd>
					</div>

					<div className="min-w-0 px-4 py-2.5">
						<dt className="text-[11px] text-slate-400">Xác suất AI</dt>
						<dd className="mt-1 space-y-1">
							<ScoreBar score={item.model_score} />
							<p className="truncate font-mono text-[10px] text-slate-400">
								{item.model_version_id
									? `Mô hình ${item.model_version_id.slice(0, 8)}...`
									: 'Chỉ phát hiện bằng luật'}
							</p>
						</dd>
					</div>

					<div className="min-w-0 px-4 py-2.5">
						<dt className="text-[11px] text-slate-400">Luật kích hoạt</dt>
						<dd className="mt-1">
							<p className="font-mono text-sm font-bold tabular-nums text-slate-100">
								{item.triggered_rules.length} luật
							</p>
							<p className="truncate font-mono text-[11px] text-slate-400">
								{topRulePreview
									? item.triggered_rules.length > 1
										? `${topRulePreview} (+${item.triggered_rules.length - 1})`
										: topRulePreview
									: 'Không có luật khớp'}
							</p>
						</dd>
					</div>

					<div className="min-w-0 px-4 py-2.5">
						<dt className="text-[11px] text-slate-400">Người liên quan</dt>
						<dd className="mt-1 space-y-1">
							<div className="flex items-center gap-1.5">
								<span
									className="truncate font-mono text-xs font-semibold text-slate-100"
									title={item.user_id}
								>
									{item.user_id}
								</span>
								<StatusBadge value={workbench.subject_status} />
							</div>
							{workbench.related_total > 0 && (
								<button
									type="button"
									onClick={() => setActiveTab('details')}
									className="text-[11px] font-medium text-brand-400 hover:underline focus-ring rounded"
								>
									+{workbench.related_total} hồ sơ liên quan
								</button>
							)}
						</dd>
					</div>

					<div className="col-span-2 min-w-0 px-4 py-2.5 md:col-span-1">
						<dt className="text-[11px] text-slate-400">Thời điểm &amp; sự kiện</dt>
						<dd className="mt-1 space-y-0.5">
							<p className="font-mono text-xs font-medium tabular-nums text-slate-200">
								{formatDateTime(item.tx_timestamp)}
							</p>
							<p
								className="truncate font-mono text-[11px] text-slate-400"
								title={item.event_id}
							>
								Sự kiện: {item.event_id}
							</p>
						</dd>
					</div>
				</dl>
			</header>

			<ErrorNotice error={error} />

			{notice && (
				<div
					role="status"
					className="flex items-center justify-between gap-2 rounded-xl border border-emerald-500/40 bg-emerald-950/30 px-4 py-2.5 text-xs text-emerald-200"
				>
					<div className="flex items-center gap-2">
						<CheckCircle2 size={15} className="shrink-0 text-emerald-400" aria-hidden="true" />
						<span>{notice}</span>
					</div>
					<button
						type="button"
						aria-label="Đóng thông báo"
						onClick={dismissNotice}
						className="rounded p-1 text-emerald-300 hover:bg-emerald-900/40 hover:text-emerald-100 focus-ring"
					>
						<X size={14} aria-hidden="true" />
					</button>
				</div>
			)}

			{/* 2-Column Asymmetric Workbench */}
			<div className="grid min-w-0 items-start gap-5 xl:grid-cols-[minmax(0,1fr)_390px]">
				{/* Left Primary Investigation Workspace */}
				<div className="min-w-0 space-y-4">
					<div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-dark-700/60 bg-dark-900 px-3 py-2">
						<div
							role="tablist"
							aria-label="Phân tích chi tiết hồ sơ"
							className="flex flex-wrap items-center gap-1 rounded-lg bg-dark-950 p-1 text-xs"
						>
							<button
								type="button"
								role="tab"
								aria-selected={activeTab === 'evidence'}
								onClick={() => setActiveTab('evidence')}
								className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition-colors cursor-pointer focus-ring ${
									activeTab === 'evidence'
										? 'bg-brand-600 text-white shadow-sm'
										: 'text-slate-300 hover:text-slate-100'
								}`}
							>
								<FileSearch size={13} aria-hidden="true" />
								<span>Bằng chứng kích hoạt</span>
							</button>

							<button
								type="button"
								role="tab"
								aria-selected={activeTab === 'behavior'}
								onClick={() => setActiveTab('behavior')}
								className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition-colors cursor-pointer focus-ring ${
									activeTab === 'behavior'
										? 'bg-brand-600 text-white shadow-sm'
										: 'text-slate-300 hover:text-slate-100'
								}`}
							>
								<Activity size={13} aria-hidden="true" />
								<span>Hành vi &amp; đường cơ sở</span>
								{anomalyCount > 0 && (
									<span
										className={`rounded-full px-1.5 py-0.2 font-mono text-[10px] font-semibold tabular-nums ${
											activeTab === 'behavior'
												? 'bg-white/20 text-white'
												: 'bg-rose-500/20 text-rose-300'
										}`}
									>
										{anomalyCount}
									</span>
								)}
							</button>

							<button
								type="button"
								role="tab"
								aria-selected={activeTab === 'network'}
								onClick={() => setActiveTab('network')}
								className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition-colors cursor-pointer focus-ring ${
									activeTab === 'network'
										? 'bg-brand-600 text-white shadow-sm'
										: 'text-slate-300 hover:text-slate-100'
								}`}
							>
								<Network size={13} aria-hidden="true" />
								<span>Đồ thị mạng lưới</span>
							</button>

							<button
								type="button"
								role="tab"
								aria-selected={activeTab === 'details'}
								onClick={() => setActiveTab('details')}
								className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 font-medium transition-colors cursor-pointer focus-ring ${
									activeTab === 'details'
										? 'bg-brand-600 text-white shadow-sm'
										: 'text-slate-300 hover:text-slate-100'
								}`}
							>
								<ListTree size={13} aria-hidden="true" />
								<span>Thuộc tính &amp; liên quan</span>
								{workbench.related_total > 0 && (
									<span
										className={`rounded-full px-1.5 py-0.2 font-mono text-[10px] font-semibold tabular-nums ${
											activeTab === 'details'
												? 'bg-white/20 text-white'
												: 'bg-dark-800 text-slate-300'
										}`}
									>
										{workbench.related_total}
									</span>
								)}
							</button>
						</div>

						{activeTab === 'behavior' && (
							<div
								role="group"
								aria-label="Khoảng thời gian đường cơ sở"
								className="inline-flex items-center rounded-lg border border-dark-700 bg-dark-950 p-0.5 text-xs"
							>
								{([30, 90] as const).map((option) => (
									<button
										key={option}
										type="button"
										onClick={() => setDays(option)}
										className={`rounded-md px-2.5 py-1 font-medium transition-colors cursor-pointer ${
											days === option
												? 'bg-dark-800 text-slate-100'
												: 'text-slate-400 hover:text-slate-200'
										}`}
									>
										{option} ngày
									</button>
								))}
							</div>
						)}

						{activeTab === 'network' && (
							<Link
								to={`/investigation/network?seed_type=USER_ID&seed_value=${encodeURIComponent(item.user_id)}&case_id=${item.case_id}`}
								className={BUTTON_SECONDARY_CLASS}
							>
								<ExternalLink size={13} aria-hidden="true" />
								<span>Mở toàn màn hình</span>
							</Link>
						)}
					</div>

					<div role="tabpanel">
						{activeTab === 'evidence' && (
							<EvidenceTabPanel
								data={workbench}
								onOpenBehaviorTab={() => setActiveTab('behavior')}
							/>
						)}
						{activeTab === 'behavior' && (
							<BehaviorBaselineTabPanel data={workbench} days={days} />
						)}
						{activeTab === 'network' && (
							<NetworkGraphExplorer
								projectId={projectId}
								readOnly={readOnly}
								initialSeedType="USER_ID"
								initialSeedValue={item.user_id}
								caseId={item.case_id}
								compact
							/>
						)}
						{activeTab === 'details' && (
							<DetailsAndRelatedTabPanel data={workbench} />
						)}
					</div>
				</div>

				{/* Right Sticky Action Rail */}
				<div className="min-w-0 xl:sticky xl:top-4">
					<DecisionAndAuditColumn
						projectId={projectId}
						data={workbench}
						disabled={disabled}
						draftPending={isDraftPending}
						onMutate={mutateCase}
						onCreateRuleDraft={createRuleDraft}
					/>
				</div>
			</div>
		</div>
	);
}
