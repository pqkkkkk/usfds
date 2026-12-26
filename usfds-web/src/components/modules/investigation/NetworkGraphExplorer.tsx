import { useState } from 'react';
import { Link } from 'react-router-dom';
import {
	AlertTriangle,
	Ban,
	CheckCircle2,
	Crosshair,
	Database,
	FolderPlus,
	GitFork,
	Network,
	RefreshCw,
	RotateCcw,
	Search,
	ShieldAlert,
	Sparkles,
	X,
} from 'lucide-react';
import { useActorContext } from '@/hooks/useActorContext';
import { useNetworkGraph } from '@/hooks/useNetworkGraph';
import type { EntityType } from '@/types/investigation';
import { CytoscapeCanvas } from './CytoscapeCanvas';
import {
	BUTTON_DANGER_CLASS,
	BUTTON_PRIMARY_CLASS,
	BUTTON_SECONDARY_CLASS,
	ENTITY_TYPES,
	ErrorNotice,
	INPUT_CLASS,
	SectionCard,
	StatusBadge,
	formatCurrencyAmount,
	formatDateTime,
	formatNumber,
} from './investigationShared';

const ENTITY_TYPE_OPTION_LABELS: Record<EntityType, string> = {
	USER_ID: 'Người dùng (User)',
	CARD_ID: 'Thẻ (Card)',
	DEVICE_ID: 'Thiết bị (Device)',
	IP_ADDRESS: 'Địa chỉ IP',
	MERCHANT_ID: 'Đơn vị chấp nhận',
};

const SECONDARY_ENTITY_FILTERS: { type: EntityType; label: string }[] = [
	{ type: 'DEVICE_ID', label: 'Thiết bị' },
	{ type: 'IP_ADDRESS', label: 'Địa chỉ IP' },
	{ type: 'CARD_ID', label: 'Thẻ' },
	{ type: 'MERCHANT_ID', label: 'Đơn vị chấp nhận' },
];

export function NetworkGraphExplorer({
	projectId,
	readOnly,
	initialSeedType = 'USER_ID',
	initialSeedValue = '',
	initialDays = 90,
	caseId = null,
	compact = false,
}: {
	projectId: string;
	readOnly: boolean;
	initialSeedType?: EntityType;
	initialSeedValue?: string;
	initialDays?: number;
	caseId?: string | null;
	compact?: boolean;
}) {
	const { features } = useActorContext(projectId);
	const canManageBlacklist = features.manageBlacklist.allowed && !readOnly;
	const canCreateCase = features.sendToInvestigation.allowed && !readOnly;

	const [bulkReason, setBulkReason] = useState('');

	const {
		seedType,
		setSeedType,
		seedValue,
		setSeedValue,
		activeSeed,
		searchSeed,
		hops,
		setHops,
		days,
		setDays,
		entityTypes,
		toggleEntityType,
		hideSuperNodes,
		setHideSuperNodes,
		onlyRisky,
		setOnlyRisky,
		engineStatusQuery,
		hubsQuery,
		subgraphQuery,
		edgeTransactionsQuery,
		nodes,
		edges,
		visibleNodes,
		visibleEdges,
		patterns,
		activePatternKey,
		highlightedNodeIds,
		togglePatternSpotlight,
		clearPatternSpotlight,
		notice,
		dismissNotice,
		actionFeedback,
		dismissActionFeedback,
		selectedNodeIds,
		toggleNodeSelection,
		selectNodes,
		addSelectedNode,
		clearSelectedNodes,
		focusedNodeId,
		setFocusedNodeId,
		selectedEdge,
		selectEdge,
		selectedEdgeTxKeys,
		toggleEdgeTransaction,
		expandNode,
		isExpanding,
		expandError,
		bulkBlacklist,
		isBulkBlacklisting,
		bulkBlacklistError,
		bulkCaseIntake,
		isBulkIntaking,
		bulkCaseIntakeError,
		syncGraph,
		isSyncingGraph,
		syncGraphError,
	} = useNetworkGraph({
		projectId,
		initialSeedType,
		initialSeedValue,
		initialDays,
		caseId,
	});

	const focusedNode = nodes.find((n) => n.id === focusedNodeId) ?? null;

	const handleBulkBlacklist = async () => {
		if (selectedNodeIds.length === 0 || bulkReason.trim().length < 10) {
			return;
		}
		const entities = nodes
			.filter((n) => selectedNodeIds.includes(n.id))
			.map((n) => ({ entity_type: n.entity_type, entity_value: n.entity_value }));
		if (entities.length === 0) {
			return;
		}
		await bulkBlacklist({ entities, reason: bulkReason.trim() });
		setBulkReason('');
	};

	const handleBulkCreateCases = async () => {
		const items = selectedEdgeTxKeys
			.map((key) => {
				const sep = key.indexOf('::');
				return sep > 0
					? { detection_job_id: key.slice(0, sep), event_id: key.slice(sep + 2) }
					: null;
			})
			.filter((item): item is { detection_job_id: string; event_id: string } => item !== null);
		if (items.length === 0) {
			return;
		}
		await bulkCaseIntake({ items });
	};

	const handleSelectAllFlaggedEdgeTx = () => {
		const txs = edgeTransactionsQuery.data?.transactions ?? [];
		for (const tx of txs) {
			const txKey = `${tx.job_id}::${tx.event_id}`;
			if (tx.job_id && tx.is_flagged && !tx.case_id && !selectedEdgeTxKeys.includes(txKey)) {
				toggleEdgeTransaction(tx);
			}
		}
	};

	const combinedError =
		(subgraphQuery.error as Error | null) ||
		(hubsQuery.error as Error | null) ||
		(expandError as Error | null) ||
		(bulkBlacklistError as Error | null) ||
		(bulkCaseIntakeError as Error | null) ||
		(syncGraphError as Error | null);

	const engineStatus = engineStatusQuery.data;
	const syncStatusLabel = (() => {
		if (!engineStatus || !engineStatus.requires_sync) {
			return null;
		}
		const { synced_jobs, total_completed_jobs, pending_jobs, syncing_jobs, failed_jobs } =
			engineStatus.sync_summary;
		if (syncing_jobs > 0) {
			return `Đang đồng bộ (${syncing_jobs} tác vụ)...`;
		}
		if (pending_jobs > 0) {
			return `Chờ đồng bộ (${pending_jobs}/${total_completed_jobs} tác vụ)`;
		}
		if (failed_jobs > 0) {
			return `Lỗi đồng bộ (${failed_jobs} tác vụ)`;
		}
		return `Đã đồng bộ (${synced_jobs}/${total_completed_jobs})`;
	})();

	const hubsCard = !compact && (
		<SectionCard
			title="Cụm rủi ro nổi bật"
			subtitle="Thực thể chia sẻ nhiều tài khoản hoặc có giao dịch bị gắn cờ"
		>
			{hubsQuery.isPending ? (
				<p className="text-xs text-slate-400">Đang quét cụm rủi ro...</p>
			) : (hubsQuery.data?.hubs.length ?? 0) === 0 ? (
				<p className="text-xs text-slate-400">
					{hubsQuery.data?.message || 'Chưa phát hiện cụm chia sẻ bất thường.'}
				</p>
			) : (
				<ul className="max-h-56 space-y-1.5 overflow-y-auto pr-1 text-xs">
					{hubsQuery.data?.hubs.map((hub) => {
						const isCurrentSeed =
							activeSeed?.type === hub.entity_type && activeSeed?.value === hub.entity_value;
						return (
							<li key={hub.id}>
								<button
									type="button"
									onClick={() => searchSeed(hub.entity_type, hub.entity_value)}
									className={`flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors cursor-pointer focus-ring ${
										isCurrentSeed
											? 'border-brand-500/60 bg-brand-950/25'
											: 'border-dark-800 bg-dark-950/70 hover:border-brand-500/50 hover:bg-dark-900'
									}`}
								>
									<div className="min-w-0">
										<p className="truncate font-mono font-semibold text-slate-100">
											{hub.entity_value}
										</p>
										<p className="text-[11px] tabular-nums text-slate-400">
											{ENTITY_TYPE_OPTION_LABELS[hub.entity_type]} &bull; {hub.distinct_users} tài khoản &bull;{' '}
											{hub.flagged_tx_count} gắn cờ
										</p>
									</div>
									<StatusBadge value={hub.pattern_type ?? hub.risk_status} />
								</button>
							</li>
						);
					})}
				</ul>
			)}
		</SectionCard>
	);

	const entityInspectorCard = (
		<SectionCard
			title="Chi tiết thực thể & hành động cụm"
			subtitle={focusedNode ? `${ENTITY_TYPE_OPTION_LABELS[focusedNode.entity_type]} • ${focusedNode.entity_value}` : 'Chọn một nút hoặc cạnh trên đồ thị'}
		>
			{focusedNode ? (
				<div className="space-y-2.5 text-xs">
					<div className="flex flex-wrap items-center justify-between gap-2">
						<div className="flex flex-wrap items-center gap-1.5">
							<StatusBadge value={focusedNode.risk_status} />
							{focusedNode.is_seed && (
								<span className="rounded border border-brand-500/40 bg-brand-950/40 px-1.5 py-0.5 text-[10px] font-medium text-brand-200">
									Hạt giống
								</span>
							)}
							{focusedNode.is_blacklisted && (
								<span className="rounded border border-rose-500/40 bg-rose-950/40 px-1.5 py-0.5 text-[10px] font-medium text-rose-200">
									Đã chặn
								</span>
							)}
							{focusedNode.is_super_node && (
								<span className="rounded border border-amber-500/40 bg-amber-950/40 px-1.5 py-0.5 text-[10px] font-medium text-amber-200">
									Super-node
								</span>
							)}
						</div>
					</div>

					<dl className="grid grid-cols-2 gap-2 rounded-lg border border-dark-800 bg-dark-950 p-2.5">
						<div>
							<dt className="text-[11px] text-slate-400">Tổng giao dịch</dt>
							<dd className="font-mono font-semibold tabular-nums text-slate-100">
								{formatNumber(focusedNode.tx_count, 0)}
							</dd>
						</div>
						<div>
							<dt className="text-[11px] text-slate-400">Giao dịch gắn cờ</dt>
							<dd className="font-mono font-semibold tabular-nums text-amber-300">
								{formatNumber(focusedNode.flagged_tx_count, 0)}
							</dd>
						</div>
						<div>
							<dt className="text-[11px] text-slate-400">Điểm AI cao nhất</dt>
							<dd className="font-mono tabular-nums text-slate-100">
								{formatNumber(focusedNode.max_model_score, 3)}
							</dd>
						</div>
						<div>
							<dt className="text-[11px] text-slate-400">Tài khoản liên kết</dt>
							<dd className="font-mono tabular-nums text-slate-100">
								{focusedNode.distinct_users || '--'}
							</dd>
						</div>
						{focusedNode.merchant_category && (
							<div className="col-span-2 border-t border-dark-800 pt-1.5">
								<dt className="text-[11px] text-slate-400">Ngành hàng (MCC)</dt>
								<dd className="font-mono text-slate-200">{focusedNode.merchant_category}</dd>
							</div>
						)}
					</dl>

					<div className="flex flex-wrap items-center gap-1.5">
						<button
							type="button"
							disabled={isExpanding}
							onClick={() =>
								expandNode({
									entity_type: focusedNode.entity_type,
									entity_value: focusedNode.entity_value,
								})
							}
							className={`${BUTTON_SECONDARY_CLASS} focus-ring`}
						>
							<GitFork size={13} aria-hidden="true" />
							<span>Mở rộng nhánh (+1 hop)</span>
						</button>
						{!focusedNode.is_seed && (
							<button
								type="button"
								onClick={() => searchSeed(focusedNode.entity_type, focusedNode.entity_value)}
								className={`${BUTTON_SECONDARY_CLASS} focus-ring`}
							>
								<Crosshair size={13} aria-hidden="true" />
								<span>Đặt làm hạt giống</span>
							</button>
						)}
						{canManageBlacklist && (
							<button
								type="button"
								onClick={() => toggleNodeSelection(focusedNode.id)}
								className={`${BUTTON_SECONDARY_CLASS} focus-ring`}
							>
								<span>{selectedNodeIds.includes(focusedNode.id) ? 'Bỏ chọn' : 'Chọn nút'}</span>
							</button>
						)}
					</div>

					{focusedNode.case_ids.length > 0 && (
						<div className="flex flex-wrap items-center gap-1.5">
							<span className="text-[11px] text-slate-400">Hồ sơ liên quan:</span>
							{focusedNode.case_ids.slice(0, 3).map((cid) => (
								<Link
									key={cid}
									to={`/investigation/cases/${cid}`}
									className="font-mono text-[11px] text-brand-400 underline hover:text-brand-300"
								>
									{cid.slice(0, 8)}
								</Link>
							))}
						</div>
					)}
				</div>
			) : (
				<p className="text-xs text-slate-400">Chưa có nút nào được chọn.</p>
			)}

			{canManageBlacklist && (
				<div className="space-y-2 border-t border-dark-800 pt-3">
					<div className="flex items-center justify-between gap-2">
						<p className="text-[11px] font-medium text-slate-300">
							Đã chọn <span className="font-mono font-semibold tabular-nums text-slate-100">{selectedNodeIds.length}</span> nút để đưa vào danh sách chặn
						</p>
						{selectedNodeIds.length > 0 && (
							<button
								type="button"
								onClick={clearSelectedNodes}
								className="text-[11px] text-slate-400 underline hover:text-slate-200 cursor-pointer"
							>
								Xóa chọn
							</button>
						)}
					</div>
					<input
						type="text"
						value={bulkReason}
						onChange={(e) => setBulkReason(e.target.value)}
						placeholder="Lý do chặn hàng loạt (tối thiểu 10 ký tự)..."
						className={INPUT_CLASS}
					/>
					<button
						type="button"
						data-action="bulk-blacklist"
						disabled={selectedNodeIds.length === 0 || bulkReason.trim().length < 10 || isBulkBlacklisting}
						onClick={() => void handleBulkBlacklist()}
						className={`${BUTTON_DANGER_CLASS} w-full focus-ring`}
					>
						<Ban size={13} aria-hidden="true" />
						<span>Chặn hàng loạt thực thể</span>
					</button>
				</div>
			)}
		</SectionCard>
	);

	const edgeInspectorCard = (
		<SectionCard
			title="Soi giao dịch trên cạnh"
			subtitle={
				selectedEdge
					? `${selectedEdge.user_id} → ${selectedEdge.entity_value}`
					: 'Nhấp vào một cạnh để xem giao dịch chi tiết'
			}
		>
			{!selectedEdge ? (
				<p className="text-xs text-slate-400">Chưa chọn cạnh liên kết nào.</p>
			) : edgeTransactionsQuery.isPending ? (
				<p className="text-xs text-slate-400">Đang tải danh sách giao dịch...</p>
			) : (edgeTransactionsQuery.data?.transactions.length ?? 0) === 0 ? (
				<p className="text-xs text-slate-400">Không có giao dịch trong khung thời gian này.</p>
			) : (
				<div className="space-y-3">
					<div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dark-800 bg-dark-950 px-2.5 py-2 text-[11px] tabular-nums text-slate-300">
						<span>
							<strong className="font-mono text-slate-100">{selectedEdge.tx_count}</strong> GD ({selectedEdge.flagged_tx_count} gắn cờ)
						</span>
						<span className="font-mono text-slate-200">
							{formatCurrencyAmount(selectedEdge.total_amount)} &bull; AI {formatNumber(selectedEdge.max_model_score, 2)}
						</span>
					</div>

					{canCreateCase &&
						(edgeTransactionsQuery.data?.transactions.some((tx) => tx.job_id && tx.is_flagged && !tx.case_id) ??
							false) && (
							<div className="flex items-center justify-end">
								<button
									type="button"
									onClick={handleSelectAllFlaggedEdgeTx}
									className="text-[11px] font-medium text-brand-400 hover:text-brand-300 cursor-pointer"
								>
									Chọn tất cả GD gắn cờ chưa có hồ sơ
								</button>
							</div>
						)}

					<ul className="max-h-56 space-y-1.5 overflow-y-auto pr-1 text-xs">
						{edgeTransactionsQuery.data?.transactions.map((tx) => {
							const txKey = `${tx.job_id}::${tx.event_id}`;
							const canSelect = Boolean(tx.job_id && tx.is_flagged && !tx.case_id);
							return (
								<li
									key={tx.event_id}
									className="flex items-start justify-between gap-2 rounded-lg border border-dark-800 bg-dark-950/70 p-2"
								>
									<div className="flex min-w-0 items-start gap-2">
										{canSelect && (
											<input
												type="checkbox"
												checked={selectedEdgeTxKeys.includes(txKey)}
												onChange={() => toggleEdgeTransaction(tx)}
												aria-label={`Chọn giao dịch ${tx.event_id}`}
											/>
										)}
										<div className="min-w-0">
											<p className="truncate font-mono font-semibold text-slate-100">{tx.event_id}</p>
											<p className="text-[11px] tabular-nums text-slate-400">
												{formatCurrencyAmount(tx.amount)} &bull; {formatDateTime(tx.tx_timestamp)}
											</p>
										</div>
									</div>
									<div className="flex shrink-0 flex-col items-end gap-1">
										<StatusBadge value={tx.final_action} />
										{tx.case_id && (
											<Link
												to={`/investigation/cases/${tx.case_id}`}
												className="font-mono text-[10px] text-brand-400 underline"
											>
												Mở hồ sơ
											</Link>
										)}
									</div>
								</li>
							);
						})}
					</ul>

					{canCreateCase && (
						<button
							type="button"
							data-action="bulk-case-intake"
							disabled={selectedEdgeTxKeys.length === 0 || isBulkIntaking}
							onClick={() => void handleBulkCreateCases()}
							className={`${BUTTON_PRIMARY_CLASS} w-full focus-ring`}
						>
							<FolderPlus size={13} aria-hidden="true" />
							<span>Tạo hồ sơ điều tra ({selectedEdgeTxKeys.length})</span>
						</button>
					)}
				</div>
			)}
		</SectionCard>
	);

	return (
		<div className="space-y-4">
			<SectionCard
				title="Khám phá mạng lưới liên kết"
				subtitle="Truy vết cụm chia sẻ thiết bị, IP, thẻ và vòng thông đồng đơn vị chấp nhận"
				actions={
					<div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-300">
						{engineStatus && (
							<span
								className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 ${
									engineStatus.available
										? 'border-brand-500/40 bg-brand-950/30 text-brand-200'
										: 'border-rose-500/40 bg-rose-950/30 text-rose-200'
								}`}
							>
								<Database size={12} aria-hidden="true" />
								<span>{engineStatus.display_name}</span>
							</span>
						)}
						{syncStatusLabel && (
							<span className="rounded border border-dark-700 bg-dark-950 px-2 py-0.5 text-slate-300">
								{syncStatusLabel}
							</span>
						)}
						{engineStatus?.requires_sync && engineStatus.available && canCreateCase && (
							<>
								<button
									type="button"
									disabled={isSyncingGraph}
									onClick={() => void syncGraph({ mode: 'incremental' })}
									className={`${BUTTON_SECONDARY_CLASS} focus-ring`}
								>
									<RefreshCw size={12} className={isSyncingGraph ? 'animate-spin' : ''} aria-hidden="true" />
									<span>Đồng bộ đồ thị</span>
								</button>
								<button
									type="button"
									disabled={isSyncingGraph}
									onClick={() => void syncGraph({ mode: 'full_rebuild' })}
									className={`${BUTTON_SECONDARY_CLASS} focus-ring`}
								>
									<RotateCcw size={12} aria-hidden="true" />
									<span>Tái tạo toàn bộ</span>
								</button>
							</>
						)}
						{subgraphQuery.data?.available && (
							<>
								<span className="rounded border border-dark-700 bg-dark-950 px-2 py-0.5 tabular-nums">
									{nodes.length} nút
								</span>
								<span className="rounded border border-dark-700 bg-dark-950 px-2 py-0.5 tabular-nums">
									{edges.length} cạnh
								</span>
								<span className="rounded border border-amber-500/40 bg-amber-950/30 px-2 py-0.5 tabular-nums text-amber-200">
									{patterns.length} mẫu hình
								</span>
							</>
						)}
					</div>
				}
			>
				{engineStatus && !engineStatus.available && (
					<div
						role="alert"
						className="flex items-start gap-2.5 rounded-lg border border-rose-500/40 bg-rose-950/30 px-3 py-2 text-xs text-rose-200"
					>
						<AlertTriangle size={14} className="mt-0.5 shrink-0 text-rose-400" aria-hidden="true" />
						<span>
							{engineStatus.unavailable_reason ||
								`Động cơ đồ thị ${engineStatus.display_name} hiện không khả dụng.`}
						</span>
					</div>
				)}
				{engineStatus &&
					engineStatus.requires_sync &&
					engineStatus.available &&
					engineStatus.sync_summary.total_completed_jobs > 0 &&
					engineStatus.sync_summary.synced_jobs < engineStatus.sync_summary.total_completed_jobs && (
						<div
							role="status"
							className="flex items-start gap-2.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
						>
							<AlertTriangle size={14} className="mt-0.5 shrink-0 text-amber-300" aria-hidden="true" />
							<span>
								Dữ liệu đồ thị chưa đồng bộ đầy đủ (
								{engineStatus.sync_summary.synced_jobs}/{engineStatus.sync_summary.total_completed_jobs} phiên). Một số
								liên kết mới nhất có thể chưa hiển thị trên {engineStatus.display_name}.
							</span>
						</div>
					)}
				<form
					onSubmit={(event) => {
						event.preventDefault();
						searchSeed();
					}}
					className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-[180px_minmax(180px,1fr)_auto_auto_auto]"
				>
					<select
						aria-label="Loại thực thể hạt giống"
						value={seedType}
						onChange={(e) => setSeedType(e.target.value as EntityType)}
						className={INPUT_CLASS}
					>
						{ENTITY_TYPES.map((etype) => (
							<option key={etype} value={etype}>
								{ENTITY_TYPE_OPTION_LABELS[etype]}
							</option>
						))}
					</select>

					<input
						type="text"
						value={seedValue}
						onChange={(e) => setSeedValue(e.target.value)}
						placeholder="Nhập mã thực thể hạt giống (VD: user_123, dev_1)..."
						className={INPUT_CLASS}
					/>

					<select
						aria-label="Độ sâu duyệt đồ thị"
						value={hops}
						onChange={(e) => setHops(Number(e.target.value) as 1 | 2)}
						className={INPUT_CLASS}
					>
						<option value={1}>1-hop</option>
						<option value={2}>2-hop</option>
					</select>

					<select
						aria-label="Khung thời gian dữ liệu"
						value={days}
						onChange={(e) => setDays(Number(e.target.value))}
						className={INPUT_CLASS}
					>
						<option value={30}>30 ngày</option>
						<option value={90}>90 ngày</option>
						<option value={365}>365 ngày</option>
						<option value={3650}>10 năm (toàn bộ)</option>
					</select>

					<button type="submit" className={`${BUTTON_PRIMARY_CLASS} focus-ring`}>
						<Search size={14} aria-hidden="true" />
						<span>Phân tích đồ thị</span>
					</button>
				</form>

				<div className="flex flex-wrap items-center justify-between gap-3 border-t border-dark-800 pt-2.5 text-xs">
					<div className="flex flex-wrap items-center gap-2">
						<span className="text-[11px] font-medium text-slate-400">Loại nút liên kết:</span>
						{SECONDARY_ENTITY_FILTERS.map((item) => {
							const checked = entityTypes.includes(item.type);
							return (
								<label
									key={item.type}
									className={`inline-flex cursor-pointer items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] transition-colors ${
										checked
											? 'border-brand-500/40 bg-brand-950/30 text-slate-200'
											: 'border-dark-800 bg-dark-950/60 text-slate-400'
									}`}
								>
									<input
										type="checkbox"
										checked={checked}
										onChange={() => toggleEntityType(item.type)}
									/>
									<span>{item.label}</span>
								</label>
							);
						})}
					</div>
					<label className="inline-flex cursor-pointer items-center gap-2 text-slate-300">
						<input
							type="checkbox"
							checked={hideSuperNodes}
							onChange={(e) => setHideSuperNodes(e.target.checked)}
						/>
						<span>Ẩn nút siêu lớn (Super-nodes)</span>
					</label>
				</div>
			</SectionCard>

			<ErrorNotice error={combinedError} />

			{actionFeedback && (
				<div
					role="status"
					className="flex items-center justify-between gap-2 rounded-xl border border-emerald-500/40 bg-emerald-950/30 px-4 py-2.5 text-xs text-emerald-200"
				>
					<div className="flex items-center gap-2">
						<CheckCircle2 size={15} className="shrink-0 text-emerald-400" aria-hidden="true" />
						<span>{actionFeedback}</span>
					</div>
					<button
						type="button"
						onClick={dismissActionFeedback}
						aria-label="Đóng thông báo"
						className="rounded p-1 text-emerald-300 hover:bg-emerald-900/40 hover:text-emerald-200 cursor-pointer focus-ring"
					>
						<X size={14} aria-hidden="true" />
					</button>
				</div>
			)}

			{notice && (
				<div
					role="status"
					className="flex items-start justify-between gap-2.5 rounded-xl border border-amber-500/40 bg-amber-950/30 px-4 py-2.5 text-xs text-amber-200"
				>
					<div className="flex items-start gap-2.5">
						<AlertTriangle size={15} className="mt-0.5 shrink-0 text-amber-400" aria-hidden="true" />
						<span>{notice}</span>
					</div>
					<button
						type="button"
						onClick={dismissNotice}
						aria-label="Đóng thông báo"
						className="rounded p-1 text-amber-300 hover:bg-amber-900/40 hover:text-amber-200 cursor-pointer focus-ring"
					>
						<X size={14} aria-hidden="true" />
					</button>
				</div>
			)}

			{patterns.length > 0 && (
				<div className="max-h-28 overflow-y-auto pr-1 flex flex-wrap gap-2">
					{patterns.map((pattern) => {
						const key = `${pattern.pattern_type}:${pattern.node_id}`;
						const isActive = activePatternKey === key;
						const patternTitle =
							pattern.pattern_type === 'MERCHANT_RING'
								? 'Vòng thông đồng Merchant'
								: 'Cụm chia sẻ thực thể';
						return (
							<div
								key={key}
								className={`flex flex-wrap items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs transition-colors ${
									isActive
										? 'border-rose-400 bg-rose-950/45 text-rose-200 shadow-sm'
										: 'border-rose-500/40 bg-rose-950/25 text-rose-200'
								}`}
							>
								<button
									type="button"
									aria-pressed={isActive}
									onClick={() => togglePatternSpotlight(pattern)}
									className="inline-flex items-center gap-2 text-left cursor-pointer focus-ring rounded"
								>
									<ShieldAlert size={14} className="shrink-0 text-rose-400" aria-hidden="true" />
									<span className="font-semibold">
										{patternTitle} ({pattern.pattern_type})
									</span>
									<span>{pattern.summary}</span>
									{isActive && (
										<span className="inline-flex items-center gap-1 rounded bg-rose-500/25 px-1.5 py-0.5 text-[10px] font-medium text-rose-200">
											<Sparkles size={10} aria-hidden="true" />
											<span>Đang tô sáng</span>
										</span>
									)}
								</button>
								{canManageBlacklist && pattern.involved_node_ids.length > 0 && (
									<button
										type="button"
										onClick={() => selectNodes(pattern.involved_node_ids)}
										className="rounded border border-rose-400/40 bg-rose-900/40 px-2 py-0.5 text-[11px] font-medium text-rose-200 hover:bg-rose-900/70 cursor-pointer focus-ring"
									>
										Chọn cụm ({pattern.involved_node_ids.length})
									</button>
								)}
							</div>
						);
					})}
				</div>
			)}

			<div className={compact ? 'space-y-4' : 'grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_380px]'}>
				<div className="min-w-0 space-y-4">
					{!activeSeed ? (
						<div className="rounded-xl border border-dark-700/80 bg-dark-900 p-8 text-center text-xs text-slate-400">
							<Network size={28} className="mx-auto mb-2 text-slate-500" aria-hidden="true" />
							<p className="text-sm font-medium text-slate-200">Bắt đầu khám phá mạng lưới gian lận</p>
							<p className="mt-1 text-xs text-slate-400">
								Nhập mã thực thể hạt giống phía trên hoặc chọn nhanh một cụm rủi ro bên dưới để dựng đồ thị liên kết.
							</p>
							{(hubsQuery.data?.hubs.length ?? 0) > 0 && (
								<div className="mt-4 flex flex-wrap justify-center gap-2">
									{hubsQuery.data?.hubs.slice(0, 3).map((hub) => (
										<button
											key={hub.id}
											type="button"
											onClick={() => searchSeed(hub.entity_type, hub.entity_value)}
											className={`${BUTTON_SECONDARY_CLASS} font-mono text-[11px] focus-ring`}
										>
											<span>{hub.entity_value}</span>
											<span className="text-slate-400">({hub.distinct_users} TK)</span>
										</button>
									))}
								</div>
							)}
						</div>
					) : subgraphQuery.isPending ? (
						<div
							role="status"
							className="rounded-xl border border-dark-700/80 bg-dark-900 p-8 text-center text-xs text-slate-300"
						>
							Đang dựng đồ thị liên kết từ kho dữ liệu dự án...
						</div>
					) : subgraphQuery.data?.available === false ? (
						<div className="rounded-xl border border-dark-700/80 bg-dark-900 p-6 text-xs text-slate-300">
							{subgraphQuery.data.message || 'Chưa có dữ liệu đồ thị khả dụng.'}
						</div>
					) : (
						<CytoscapeCanvas
							nodes={visibleNodes}
							edges={visibleEdges}
							selectedNodeIds={selectedNodeIds}
							focusedNodeId={focusedNodeId}
							selectedEdgeId={selectedEdge?.id ?? null}
							highlightedNodeIds={highlightedNodeIds}
							onlyRisky={onlyRisky}
							onToggleOnlyRisky={setOnlyRisky}
							totalNodeCount={nodes.length}
							onToggleNodeSelect={toggleNodeSelection}
							onSelectNodes={selectNodes}
							onAddSelectedNode={addSelectedNode}
							onClearSelection={clearSelectedNodes}
							onClearSpotlight={clearPatternSpotlight}
							onFocusNode={setFocusedNodeId}
							onExpandNode={(node) =>
								expandNode({ entity_type: node.entity_type, entity_value: node.entity_value })
							}
							onSelectEdge={selectEdge}
							compact={compact}
						/>
					)}
				</div>

				<div className="min-w-0 space-y-4">
					{!activeSeed ? (
						<>
							{hubsCard}
							{entityInspectorCard}
							{edgeInspectorCard}
						</>
					) : (
						<>
							{entityInspectorCard}
							{edgeInspectorCard}
							{hubsCard}
						</>
					)}
				</div>
			</div>
		</div>
	);
}
