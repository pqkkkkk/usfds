import { useState } from 'react';
import {
	AlertTriangle,
	ArrowRightLeft,
	CheckCircle2,
	Database,
	GitBranch,
	HardDrive,
	KeyRound,
	PlugZap,
	RefreshCw,
	RotateCcw,
	Save,
	ShieldAlert,
	XCircle,
} from 'lucide-react';
import { Badge, Button } from '@/components/common';
import { useStorageEnginesAdmin } from '@/hooks/useStorageEnginesAdmin';
import type {
	StorageEngineDomain,
	StorageEngineOptionData,
	StorageEnginesConfigData,
	StorageEngineTestResult,
	StorageSyncMode,
	SyncOverviewData,
} from '@/types/storageEngines';

function statusBadgeVariant(status: string): 'success' | 'warning' | 'danger' | 'info' | 'neutral' {
	if (status === 'IDLE') return 'success';
	if (status === 'DRAINING') return 'warning';
	if (status === 'MIGRATING') return 'info';
	if (status === 'FAILED') return 'danger';
	return 'neutral';
}

function statusLabel(status: string): string {
	if (status === 'IDLE') return 'Bình thường (IDLE)';
	if (status === 'DRAINING') return 'Đang chờ tác vụ (DRAINING)';
	if (status === 'MIGRATING') return 'Đang chuyển đổi (MIGRATING)';
	if (status === 'FAILED') return 'Thất bại (FAILED)';
	return status;
}

function renderEngineBadges(engines: StorageEngineOptionData[], activeId: string) {
	return (
		<div className="flex flex-wrap items-center gap-2">
			{engines.map((engine) => {
				const isActive = engine.engine_id === activeId;
				return (
					<div
						key={engine.engine_id}
						className={`inline-flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs ${
							isActive
								? 'border-brand-500/40 bg-brand-500/10 text-brand-200'
								: 'border-dark-700 bg-dark-800/70 text-slate-300'
						}`}
					>
						<span className="font-medium">{engine.display_name}</span>
						{isActive && <Badge variant="info">Đang dùng</Badge>}
						{engine.available ? (
							<span className="inline-flex items-center gap-1 text-emerald-300">
								<CheckCircle2 size={12} aria-hidden="true" />
								Sẵn sàng
							</span>
						) : (
							<span
								className="inline-flex items-center gap-1 text-amber-300"
								title={engine.unavailable_reason ?? undefined}
							>
								<AlertTriangle size={12} aria-hidden="true" />
								{engine.unavailable_reason ? engine.unavailable_reason : 'Chưa khả dụng'}
							</span>
						)}
					</div>
				);
			})}
		</div>
	);
}

function renderSyncOverviewTable(title: string, overview: SyncOverviewData) {
	const engineIds = Object.keys(overview.by_engine);
	return (
		<div className="space-y-2">
			<div className="flex flex-wrap items-center justify-between gap-2 text-xs">
				<h4 className="font-semibold text-slate-200">{title}</h4>
				<span className="font-mono tabular-nums text-slate-400">
					{overview.total_projects} dự án • {overview.total_completed_jobs} phiên hoàn tất
				</span>
			</div>

			{engineIds.length > 0 && (
				<div className="flex flex-wrap gap-2 text-xs">
					{engineIds.map((engineId) => {
						const counts = overview.by_engine[engineId];
						return (
							<div
								key={engineId}
								className="rounded-lg border border-dark-700 bg-dark-800/60 px-2.5 py-1.5 font-mono tabular-nums text-slate-300"
							>
								<span className="font-semibold text-slate-100 mr-2">{engineId}</span>
								<span className="text-emerald-300 mr-2">đồng bộ {counts.synced}</span>
								<span className="text-amber-300 mr-2">chờ {counts.pending + counts.syncing}</span>
								<span className="text-rose-300">lỗi {counts.failed}</span>
							</div>
						);
					})}
				</div>
			)}

			{overview.projects.length > 0 && (
				<div className="overflow-x-auto rounded-lg border border-dark-700/80">
					<table className="w-full text-left text-xs">
						<caption className="sr-only">Tình trạng đồng bộ động cơ lưu trữ theo dự án</caption>
						<thead className="bg-dark-800/80 text-slate-400">
							<tr>
								<th scope="col" className="px-3 py-2 font-medium">Dự án</th>
								<th scope="col" className="px-3 py-2 font-medium">Trạng thái</th>
								<th scope="col" className="px-3 py-2 font-medium text-right">Phiên hoàn tất</th>
								{engineIds.map((eid) => (
									<th scope="col" key={eid} className="px-3 py-2 font-medium text-right font-mono">
										{eid}
									</th>
								))}
							</tr>
						</thead>
						<tbody className="divide-y divide-dark-800 text-slate-300">
							{overview.projects.map((proj) => (
								<tr key={proj.project_id} className="hover:bg-dark-800/40">
									<td className="px-3 py-2 font-medium text-slate-100">{proj.project_name}</td>
									<td className="px-3 py-2">
										<Badge variant={proj.status === 'ARCHIVED' ? 'neutral' : 'info'}>{proj.status}</Badge>
									</td>
									<td className="px-3 py-2 text-right font-mono tabular-nums">
										{proj.total_completed_jobs}
									</td>
									{engineIds.map((eid) => {
										const c = proj.by_engine[eid] ?? { synced: 0, pending: 0, syncing: 0, failed: 0 };
										return (
											<td key={eid} className="px-3 py-2 text-right font-mono tabular-nums">
												<span className="text-emerald-300">{c.synced}</span>
												{' / '}
												<span>{proj.total_completed_jobs}</span>
												{c.failed > 0 && <span className="ml-1 text-rose-300">({c.failed} lỗi)</span>}
											</td>
										);
									})}
								</tr>
							))}
						</tbody>
					</table>
				</div>
			)}
		</div>
	);
}

export function StorageEnginesAdminTab() {
	const admin = useStorageEnginesAdmin(true);
	const { config, isLoading, loadError } = admin;

	if (isLoading && !config) {
		return (
			<div className="rounded-xl border border-dark-700 bg-dark-900 p-6 text-xs text-slate-300">
				Đang tải cấu hình động cơ lưu trữ...
			</div>
		);
	}

	if (loadError && !config) {
		return (
			<div role="alert" className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200">
				Không thể tải cấu hình động cơ lưu trữ: {loadError.message}
			</div>
		);
	}

	if (!config) {
		return null;
	}

	return <StorageEnginesAdminLoaded admin={admin} config={config} />;
}

interface StorageEnginesAdminLoadedProps {
	admin: ReturnType<typeof useStorageEnginesAdmin>;
	config: StorageEnginesConfigData;
}

function StorageEnginesAdminLoaded({ admin, config }: StorageEnginesAdminLoadedProps) {
	const {
		isFetching,
		refetchConfig,
		updateConfig,
		isUpdatingConfig,
		testConnection,
		isTestingConnection,
		startMigration,
		isStartingMigration,
		retryMigration,
		isRetryingMigration,
		cancelMigration,
		isCancellingMigration,
	} = admin;

	const [actionError, setActionError] = useState<string | null>(null);
	const [actionSuccess, setActionSuccess] = useState<string | null>(null);

	// OLAP form state (initialized once on mount so 3s maintenance polling never discards edits)
	const [olapSyncAuto, setOlapSyncAuto] = useState(() => config.olap.sync_auto);
	const [olapSyncBatchSize, setOlapSyncBatchSize] = useState(() => String(config.olap.sync_batch_size));
	const [olapStaleTimeout, setOlapStaleTimeout] = useState(() => String(config.olap.stale_sync_timeout_minutes));
	const [chHost, setChHost] = useState(() => config.olap.clickhouse.host);
	const [chPort, setChPort] = useState(() => String(config.olap.clickhouse.port));
	const [chUsername, setChUsername] = useState(() => config.olap.clickhouse.username);
	const [chDatabase, setChDatabase] = useState(() => config.olap.clickhouse.database);
	const [chSecure, setChSecure] = useState(() => config.olap.clickhouse.secure);
	const [chPassword, setChPassword] = useState('');
	const [olapTestResult, setOlapTestResult] = useState<StorageEngineTestResult | null>(null);

	// Graph form state
	const [graphSyncAuto, setGraphSyncAuto] = useState(() => config.graph.sync_auto);
	const [graphSyncBatchSize, setGraphSyncBatchSize] = useState(() => String(config.graph.sync_batch_size));
	const [graphStaleTimeout, setGraphStaleTimeout] = useState(() => String(config.graph.stale_sync_timeout_minutes));
	const [graphCacheMaxEntries, setGraphCacheMaxEntries] = useState(() => String(config.graph.cache_max_entries));
	const [graphCacheTtlSeconds, setGraphCacheTtlSeconds] = useState(() => String(config.graph.cache_ttl_seconds));
	const [graphBufferPoolMb, setGraphBufferPoolMb] = useState(() => String(config.graph.buffer_pool_mb));
	const [graphSuperNodeDegree, setGraphSuperNodeDegree] = useState(() => String(config.graph.super_node_degree));
	const [ageGraphName, setAgeGraphName] = useState(() => config.graph.apache_age.graph_name);
	const [ageUsePrimaryDb, setAgeUsePrimaryDb] = useState(() => config.graph.apache_age.use_primary_db);
	const [ageDbUrl, setAgeDbUrl] = useState('');
	const [graphTestResult, setGraphTestResult] = useState<StorageEngineTestResult | null>(null);

	// Migration drawer state
	const [migrateDomain, setMigrateDomain] = useState<StorageEngineDomain | null>(null);
	const [targetEngineId, setTargetEngineId] = useState('clickhouse');
	const [syncMode, setSyncMode] = useState<StorageSyncMode>('incremental');
	const [includeArchived, setIncludeArchived] = useState(true);
	const [migrateReason, setMigrateReason] = useState('');

	const maintenance = config.maintenance;
	const isMaintenanceActive = maintenance.is_maintenance_active;

	const buildOlapPayload = () => ({
		sync_auto: olapSyncAuto,
		sync_batch_size: Number(olapSyncBatchSize) || 20000,
		stale_sync_timeout_minutes: Number(olapStaleTimeout) || 30,
		clickhouse: {
			host: chHost.trim(),
			port: Number(chPort) || 8123,
			username: chUsername.trim(),
			database: chDatabase.trim(),
			secure: chSecure,
		},
	});

	const buildGraphPayload = () => ({
		sync_auto: graphSyncAuto,
		sync_batch_size: Number(graphSyncBatchSize) || 500,
		stale_sync_timeout_minutes: Number(graphStaleTimeout) || 30,
		cache_max_entries: Number(graphCacheMaxEntries) || 4,
		cache_ttl_seconds: Number(graphCacheTtlSeconds) || 600,
		buffer_pool_mb: Number(graphBufferPoolMb) || 256,
		super_node_degree: Number(graphSuperNodeDegree) || 50,
		apache_age: {
			graph_name: ageGraphName.trim(),
			use_primary_db: ageUsePrimaryDb,
		},
	});

	const handleSaveOlap = async () => {
		setActionError(null);
		setActionSuccess(null);
		try {
			await updateConfig({
				domain: 'olap',
				config: buildOlapPayload(),
				...(chPassword.trim() ? { secret: { password: chPassword } } : {}),
			});
			setChPassword('');
			setActionSuccess('Đã lưu cấu hình OLAP.');
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Lưu cấu hình OLAP thất bại.');
		}
	};

	const handleSaveGraph = async () => {
		setActionError(null);
		setActionSuccess(null);
		try {
			await updateConfig({
				domain: 'graph',
				config: buildGraphPayload(),
				...(ageDbUrl.trim() ? { secret: { db_url: ageDbUrl.trim() } } : {}),
			});
			setAgeDbUrl('');
			setActionSuccess('Đã lưu cấu hình Đồ thị (Graph).');
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Lưu cấu hình Graph thất bại.');
		}
	};

	const handleTestOlap = async () => {
		setActionError(null);
		setActionSuccess(null);
		try {
			const res = await testConnection({
				domain: 'olap',
				engine_id: 'clickhouse',
				config: buildOlapPayload(),
				...(chPassword.trim() ? { secret: { password: chPassword } } : {}),
			});
			setOlapTestResult(res);
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Kiểm tra kết nối OLAP thất bại.');
		}
	};

	const handleTestGraph = async () => {
		setActionError(null);
		setActionSuccess(null);
		try {
			const res = await testConnection({
				domain: 'graph',
				engine_id: 'apache_age',
				config: buildGraphPayload(),
				...(ageDbUrl.trim() ? { secret: { db_url: ageDbUrl.trim() } } : {}),
			});
			setGraphTestResult(res);
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Kiểm tra kết nối Apache AGE thất bại.');
		}
	};

	const openMigrationPanel = (domain: StorageEngineDomain) => {
		setActionError(null);
		setActionSuccess(null);
		setMigrateDomain(domain);
		if (domain === 'olap') {
			setTargetEngineId(config.olap.active_engine_id === 'duckdb' ? 'clickhouse' : 'duckdb');
		} else {
			setTargetEngineId(config.graph.active_engine_id === 'ladybug' ? 'apache_age' : 'ladybug');
		}
		setSyncMode('incremental');
		setIncludeArchived(true);
		setMigrateReason('');
	};

	const handleStartMigration = async () => {
		if (!migrateDomain) return;
		setActionError(null);
		setActionSuccess(null);
		try {
			const isOlap = migrateDomain === 'olap';
			await startMigration({
				domain: migrateDomain,
				target_engine_id: targetEngineId,
				config: isOlap ? buildOlapPayload() : buildGraphPayload(),
				...(isOlap && chPassword.trim() ? { secret: { password: chPassword } } : {}),
				...(!isOlap && ageDbUrl.trim() ? { secret: { db_url: ageDbUrl.trim() } } : {}),
				sync_mode: syncMode,
				include_archived: includeArchived,
				...(migrateReason.trim() ? { reason: migrateReason.trim() } : {}),
			});
			setMigrateDomain(null);
			setActionSuccess('Đã khởi tạo quy trình chuyển đổi động cơ lưu trữ.');
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Khởi tạo chuyển đổi thất bại.');
		}
	};

	const handleRetry = async () => {
		setActionError(null);
		setActionSuccess(null);
		try {
			await retryMigration();
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Thử lại phiên lỗi thất bại.');
		}
	};

	const handleRefresh = async (checkAvailability: boolean) => {
		setActionError(null);
		try {
			const res = await refetchConfig(checkAvailability);
			if (res && typeof res === 'object' && 'isError' in res && res.isError && res.error) {
				setActionError(res.error instanceof Error ? res.error.message : 'Làm mới trạng thái thất bại.');
			}
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Kiểm tra kết nối thất bại.');
		}
	};

	const handleCancel = async () => {
		setActionError(null);
		setActionSuccess(null);
		try {
			await cancelMigration();
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Hủy chuyển đổi thất bại.');
		}
	};

	const totalJobs = maintenance.progress?.total_jobs ?? 0;
	const syncedJobs = maintenance.progress?.synced_jobs ?? 0;
	const progressPct = totalJobs > 0 ? Math.min(100, Math.round((syncedJobs / totalJobs) * 100)) : 0;

	return (
		<div className="space-y-6">
			{/* Top toolbar & deployment safety warnings */}
			<div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dark-700 bg-dark-900 px-4 py-3">
				<div className="flex flex-wrap items-center gap-2.5 text-xs">
					<HardDrive size={16} className="text-brand-300" aria-hidden="true" />
					<span className="font-semibold text-slate-100">Động cơ lưu trữ & Chế độ bảo trì</span>
					<Badge variant={statusBadgeVariant(maintenance.status)}>{statusLabel(maintenance.status)}</Badge>
					<span className="font-mono text-slate-400">
						dispatch={config.deployment.dispatch_backend} • auth={config.deployment.auth_mode}
					</span>
				</div>
				<div className="flex flex-wrap items-center gap-2">
					<Button
						type="button"
						size="sm"
						variant="secondary"
						leftIcon={<RefreshCw size={13} className={isFetching ? 'animate-spin' : ''} aria-hidden="true" />}
						onClick={() => void handleRefresh(false)}
					>
						Làm mới trạng thái
					</Button>
					<Button
						type="button"
						size="sm"
						variant="outline"
						onClick={() => void handleRefresh(true)}
					>
						Kiểm tra lại kết nối
					</Button>
				</div>
			</div>

			{!config.deployment.client_server_recommended && (
				<div className="flex items-start gap-2.5 rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-xs text-amber-200">
					<AlertTriangle size={16} className="mt-0.5 shrink-0 text-amber-300" aria-hidden="true" />
					<span>
						Chuyển đổi động cơ lưu trữ phân tán được khuyến nghị cho chế độ Client–Server (dispatch_backend=queue,
						auth_mode=required).
					</span>
				</div>
			)}

			{!config.deployment.has_encryption_key && (
				<div className="flex items-start gap-2.5 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
					<KeyRound size={16} className="mt-0.5 shrink-0 text-rose-300" aria-hidden="true" />
					<span>
						Chưa cấu hình khóa mã hóa bí mật trên server. Việc lưu mật khẩu ClickHouse hoặc chuỗi kết nối Apache AGE sẽ
						bị từ chối cho tới khi cấu hình khóa mã hóa.
					</span>
				</div>
			)}

			{actionError && (
				<div
					role="alert"
					className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200"
				>
					<AlertTriangle size={15} className="mt-0.5 shrink-0 text-rose-300" aria-hidden="true" />
					<span>{actionError}</span>
				</div>
			)}

			{actionSuccess && (
				<div className="flex items-start gap-2 rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200">
					<CheckCircle2 size={15} className="mt-0.5 shrink-0 text-emerald-300" aria-hidden="true" />
					<span>{actionSuccess}</span>
				</div>
			)}

			{/* Active Maintenance / Migration Monitor */}
			{(isMaintenanceActive || maintenance.status !== 'IDLE') && (
				<section
					aria-label="Giám sát chuyển đổi động cơ"
					className="rounded-xl border border-brand-500/40 bg-dark-900 p-4 space-y-4"
				>
					<div className="flex flex-wrap items-center justify-between gap-3">
						<div className="flex flex-wrap items-center gap-2.5">
							<ArrowRightLeft size={16} className="text-brand-300" aria-hidden="true" />
							<h3 className="text-sm font-semibold text-slate-100">Tiến trình chuyển đổi & Bảo trì hệ thống</h3>
							<Badge variant={statusBadgeVariant(maintenance.status)}>{statusLabel(maintenance.status)}</Badge>
						</div>
						<div className="flex flex-wrap items-center gap-2">
							{maintenance.status === 'FAILED' && (
								<Button
									type="button"
									size="sm"
									variant="primary"
									isLoading={isRetryingMigration}
									leftIcon={<RotateCcw size={13} aria-hidden="true" />}
									onClick={() => void handleRetry()}
								>
									Thử lại các phiên lỗi
								</Button>
							)}
							{(maintenance.status === 'FAILED' ||
								maintenance.status === 'DRAINING' ||
								maintenance.status === 'MIGRATING') && (
								<Button
									type="button"
									size="sm"
									variant="danger"
									isLoading={isCancellingMigration}
									leftIcon={<XCircle size={13} aria-hidden="true" />}
									onClick={() => void handleCancel()}
								>
									Hủy & Khôi phục
								</Button>
							)}
						</div>
					</div>

					<div className="grid grid-cols-1 md:grid-cols-4 gap-3 text-xs">
						<div className="rounded-lg border border-dark-700 bg-dark-800/60 p-3">
							<div className="text-slate-400">Miền & Hướng chuyển</div>
							<div className="mt-1 font-mono font-semibold text-slate-100">
								{maintenance.domain} • {maintenance.source_engine_id || '?'} → {maintenance.target_engine_id || '?'}
							</div>
						</div>
						<div className="rounded-lg border border-dark-700 bg-dark-800/60 p-3">
							<div className="text-slate-400">Chế độ đồng bộ</div>
							<div className="mt-1 font-mono text-slate-100">
								{maintenance.sync_mode} {maintenance.include_archived ? '(+ARCHIVED)' : ''}
							</div>
						</div>
						<div className="rounded-lg border border-dark-700 bg-dark-800/60 p-3">
							<div className="text-slate-400">Tác vụ đang chạy (Drain)</div>
							<div className="mt-1 font-mono tabular-nums text-slate-100">
								Tổng {maintenance.active_workloads.total} (Train {maintenance.active_workloads.training_runs}, Detect{' '}
								{maintenance.active_workloads.detection_jobs}, Ingest {maintenance.active_workloads.ingestion_runs},
								Feedback {maintenance.active_workloads.label_feedback_jobs}, Sync{' '}
								{(maintenance.active_workloads.olap_sync_jobs ?? 0) +
									(maintenance.active_workloads.graph_sync_jobs ?? 0)}
								)
							</div>
						</div>
						<div className="rounded-lg border border-dark-700 bg-dark-800/60 p-3">
							<div className="text-slate-400">Tiến độ phiên phát hiện</div>
							<div className="mt-1 font-mono tabular-nums text-slate-100">
								{syncedJobs}/{totalJobs} đã đồng bộ ({maintenance.progress.failed_jobs} lỗi)
							</div>
						</div>
					</div>

					<div className="space-y-1.5">
						<div className="flex justify-between text-xs text-slate-400 font-mono tabular-nums">
							<span>Tiến độ chuyển đổi ({progressPct}%)</span>
							<span>
								Chờ: {maintenance.progress.pending_jobs} • Đang chạy: {maintenance.progress.syncing_jobs} • Lỗi:{' '}
								{maintenance.progress.failed_jobs}
							</span>
						</div>
						<div className="h-2.5 w-full overflow-hidden rounded-full bg-dark-800 border border-dark-700">
							<div
								role="progressbar"
								aria-label="Tiến độ chuyển đổi động cơ lưu trữ"
								aria-valuemin={0}
								aria-valuemax={Math.max(totalJobs, 1)}
								aria-valuenow={syncedJobs}
								style={{ width: `${progressPct}%` }}
								className={`h-full transition-all ${
									maintenance.status === 'FAILED' ? 'bg-rose-500' : 'bg-brand-500'
								}`}
							/>
						</div>
					</div>

					{maintenance.error_message && (
						<div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
							Chi tiết lỗi: {maintenance.error_message}
						</div>
					)}
				</section>
			)}

			{/* Inline Migration Panel */}
			{migrateDomain && (
				<section
					aria-label="Cấu hình chuyển đổi động cơ"
					className="rounded-xl border border-amber-500/40 bg-dark-900 p-4 space-y-4"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
							<ShieldAlert size={16} className="text-amber-300" aria-hidden="true" />
							<span>
								Chuyển đổi động cơ {migrateDomain === 'olap' ? 'OLAP' : 'Đồ thị (Graph)'} sang động cơ mới
							</span>
						</div>
						<Button type="button" size="sm" variant="ghost" onClick={() => setMigrateDomain(null)}>
							Đóng
						</Button>
					</div>

					<div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
						Cảnh báo 503: Hệ thống sẽ bật Chế độ bảo trì ngay lập tức, chặn các API nghiệp vụ, tạm dừng lịch nạp tự
						động & phản hồi nhãn, chờ mọi tác vụ đang chạy hoàn tất rồi đồng bộ lịch sử trước khi chuyển sang động cơ mới.
					</div>

					<div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
						<label className="space-y-1.5 block">
							<span className="text-slate-300 font-medium">Động cơ đích</span>
							<select
								value={targetEngineId}
								onChange={(e) => setTargetEngineId(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100"
							>
								{(migrateDomain === 'olap' ? config.olap.engines : config.graph.engines)
									.filter(
										(opt) =>
											opt.engine_id !==
											(migrateDomain === 'olap'
												? config.olap.active_engine_id
												: config.graph.active_engine_id)
									)
									.map((opt) => (
										<option key={opt.engine_id} value={opt.engine_id}>
											{opt.display_name} ({opt.engine_id})
										</option>
									))}
							</select>
						</label>

						<label className="space-y-1.5 block">
							<span className="text-slate-300 font-medium">Chế độ đồng bộ dữ liệu lịch sử</span>
							<select
								value={syncMode}
								onChange={(e) => setSyncMode(e.target.value as StorageSyncMode)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100"
							>
								<option value="incremental">Chỉ đồng bộ phần chưa đồng bộ (incremental)</option>
								<option value="full_rebuild">Đồng bộ lại toàn bộ dữ liệu (full_rebuild)</option>
							</select>
						</label>

						<label className="space-y-1.5 block">
							<span className="text-slate-300 font-medium">Lý do bảo trì (tùy chọn)</span>
							<input
								type="text"
								value={migrateReason}
								onChange={(e) => setMigrateReason(e.target.value)}
								placeholder="Nâng cấp hạ tầng OLAP / Graph"
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100"
							/>
						</label>
					</div>

					<label className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
						<input
							type="checkbox"
							checked={includeArchived}
							onChange={(e) => setIncludeArchived(e.target.checked)}
							className="rounded border-dark-600 bg-dark-950"
						/>
						<span>Bao gồm cả các dự án đã lưu trữ (ARCHIVED) trong quá trình đồng bộ</span>
					</label>

					<div className="flex justify-end gap-2">
						<Button type="button" size="sm" variant="secondary" onClick={() => setMigrateDomain(null)}>
							Hủy
						</Button>
						<Button
							type="button"
							size="sm"
							variant="primary"
							disabled={isMaintenanceActive}
							isLoading={isStartingMigration}
							leftIcon={<ArrowRightLeft size={13} aria-hidden="true" />}
							onClick={() => void handleStartMigration()}
						>
							Bắt đầu chuyển đổi
						</Button>
					</div>
				</section>
			)}

			{/* Two-column Engine Sections */}
			<div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
				{/* OLAP Engine Section */}
				<section
					aria-label="Động cơ OLAP (DuckDB / ClickHouse)"
					className="rounded-xl border border-dark-700 bg-dark-900 p-5 space-y-4"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<div className="flex items-center gap-2">
							<Database size={18} className="text-brand-300" aria-hidden="true" />
							<h3 className="text-sm font-semibold text-slate-100">Động cơ OLAP (Báo cáo & Insight)</h3>
						</div>
						<Button
							type="button"
							size="sm"
							variant="outline"
							disabled={isMaintenanceActive}
							leftIcon={<ArrowRightLeft size={13} aria-hidden="true" />}
							onClick={() => openMigrationPanel('olap')}
						>
							Chuyển đổi động cơ
						</Button>
					</div>

					{renderEngineBadges(config.olap.engines, config.olap.active_engine_id)}

					<div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
						<label className="space-y-1 block">
							<span className="text-slate-300">ClickHouse Host</span>
							<input
								type="text"
								value={chHost}
								onChange={(e) => setChHost(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono"
							/>
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">Cổng HTTP</span>
							<input
								type="number"
								value={chPort}
								onChange={(e) => setChPort(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
							/>
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">Tên đăng nhập</span>
							<input
								type="text"
								value={chUsername}
								onChange={(e) => setChUsername(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono"
							/>
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">Cơ sở dữ liệu</span>
							<input
								type="text"
								value={chDatabase}
								onChange={(e) => setChDatabase(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono"
							/>
						</label>
						<label className="space-y-1 block sm:col-span-2">
							<span className="text-slate-300">Mật khẩu ClickHouse</span>
							<input
								type="password"
								value={chPassword}
								onChange={(e) => setChPassword(e.target.value)}
								placeholder={config.olap.clickhouse.has_secret ? '••••••••' : 'Nhập mật khẩu mới'}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono"
							/>
							{config.olap.clickhouse.has_secret && (
								<span className="block text-[11px] text-emerald-300">
									Đã lưu mật khẩu (chỉ ghi) — để trống nếu muốn giữ nguyên.
								</span>
							)}
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">Kích thước lô đồng bộ</span>
							<input
								type="number"
								value={olapSyncBatchSize}
								onChange={(e) => setOlapSyncBatchSize(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
							/>
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">Ngưỡng treo SYNCING (phút)</span>
							<input
								type="number"
								value={olapStaleTimeout}
								onChange={(e) => setOlapStaleTimeout(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
							/>
						</label>
					</div>

					<div className="flex flex-wrap items-center gap-4 text-xs text-slate-300">
						<label className="inline-flex items-center gap-2 cursor-pointer">
							<input
								type="checkbox"
								checked={chSecure}
								onChange={(e) => setChSecure(e.target.checked)}
								className="rounded border-dark-600 bg-dark-950"
							/>
							<span>Dùng HTTPS (TLS)</span>
						</label>
						<label className="inline-flex items-center gap-2 cursor-pointer">
							<input
								type="checkbox"
								checked={olapSyncAuto}
								onChange={(e) => setOlapSyncAuto(e.target.checked)}
								className="rounded border-dark-600 bg-dark-950"
							/>
							<span>Tự động đồng bộ sau khi suy luận</span>
						</label>
					</div>

					{olapTestResult && (
						<div
							className={`rounded-lg border px-3 py-2 text-xs ${
								olapTestResult.ok
									? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
									: 'border-rose-500/40 bg-rose-500/10 text-rose-200'
							}`}
						>
							{olapTestResult.message}
							{olapTestResult.latency_ms !== null ? ` (${olapTestResult.latency_ms} ms)` : ''}
						</div>
					)}

					<div className="flex flex-wrap items-center justify-end gap-2 pt-2 border-t border-dark-800">
						<Button
							type="button"
							size="sm"
							variant="secondary"
							isLoading={isTestingConnection}
							leftIcon={<PlugZap size={13} aria-hidden="true" />}
							onClick={() => void handleTestOlap()}
						>
							Kiểm tra kết nối
						</Button>
						<Button
							type="button"
							size="sm"
							variant="primary"
							isLoading={isUpdatingConfig}
							leftIcon={<Save size={13} aria-hidden="true" />}
							onClick={() => void handleSaveOlap()}
						>
							Lưu cấu hình OLAP
						</Button>
					</div>
				</section>

				{/* Graph Engine Section */}
				<section
					aria-label="Động cơ Đồ thị (LadybugDB / Apache AGE)"
					className="rounded-xl border border-dark-700 bg-dark-900 p-5 space-y-4"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<div className="flex items-center gap-2">
							<GitBranch size={18} className="text-brand-300" aria-hidden="true" />
							<h3 className="text-sm font-semibold text-slate-100">Động cơ Đồ thị (Điều tra & Mạng lưới)</h3>
						</div>
						<Button
							type="button"
							size="sm"
							variant="outline"
							disabled={isMaintenanceActive}
							leftIcon={<ArrowRightLeft size={13} aria-hidden="true" />}
							onClick={() => openMigrationPanel('graph')}
						>
							Chuyển đổi động cơ
						</Button>
					</div>

					{renderEngineBadges(config.graph.engines, config.graph.active_engine_id)}

					<div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
						<label className="space-y-1 block">
							<span className="text-slate-300">Tên đồ thị (Apache AGE)</span>
							<input
								type="text"
								value={ageGraphName}
								onChange={(e) => setAgeGraphName(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono"
							/>
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">Số mục đệm (Ladybug Cache)</span>
							<input
								type="number"
								value={graphCacheMaxEntries}
								onChange={(e) => setGraphCacheMaxEntries(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
							/>
						</label>

						<div className="sm:col-span-2 space-y-1">
							<label className="inline-flex items-center gap-2 text-slate-300 cursor-pointer">
								<input
									type="checkbox"
									checked={ageUsePrimaryDb}
									onChange={(e) => setAgeUsePrimaryDb(e.target.checked)}
									className="rounded border-dark-600 bg-dark-950"
								/>
								<span>Dùng chung PostgreSQL chính của USFDS</span>
							</label>
						</div>

						<label className="space-y-1 block sm:col-span-2">
							<span className="text-slate-300">Chuỗi kết nối PostgreSQL Apache AGE (tách riêng)</span>
							<input
								type="password"
								disabled={ageUsePrimaryDb}
								value={ageDbUrl}
								onChange={(e) => setAgeDbUrl(e.target.value)}
								placeholder={
									config.graph.apache_age.has_secret ? '••••••••' : 'postgresql+psycopg://user:pass@host:5432/db'
								}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono disabled:opacity-50"
							/>
							{config.graph.apache_age.masked_db_url && (
								<span className="block text-[11px] font-mono text-slate-400">
									Hiện tại: {config.graph.apache_age.masked_db_url}
								</span>
							)}
						</label>

						<label className="space-y-1 block">
							<span className="text-slate-300">Kích thước lô đồng bộ</span>
							<input
								type="number"
								value={graphSyncBatchSize}
								onChange={(e) => setGraphSyncBatchSize(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
							/>
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">Ngưỡng treo SYNCING (phút)</span>
							<input
								type="number"
								value={graphStaleTimeout}
								onChange={(e) => setGraphStaleTimeout(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
							/>
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">TTL đệm đồ thị (giây)</span>
							<input
								type="number"
								value={graphCacheTtlSeconds}
								onChange={(e) => setGraphCacheTtlSeconds(e.target.value)}
								className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
							/>
						</label>
						<label className="space-y-1 block">
							<span className="text-slate-300">Buffer pool (MB) / Bậc siêu nút</span>
							<div className="grid grid-cols-2 gap-2">
								<input
									type="number"
									aria-label="Buffer pool MB"
									value={graphBufferPoolMb}
									onChange={(e) => setGraphBufferPoolMb(e.target.value)}
									className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
								/>
								<input
									type="number"
									aria-label="Ngưỡng siêu nút"
									value={graphSuperNodeDegree}
									onChange={(e) => setGraphSuperNodeDegree(e.target.value)}
									className="w-full rounded-lg border border-dark-700 bg-dark-950 px-3 py-2 text-slate-100 font-mono tabular-nums"
								/>
							</div>
						</label>
					</div>

					<label className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
						<input
							type="checkbox"
							checked={graphSyncAuto}
							onChange={(e) => setGraphSyncAuto(e.target.checked)}
							className="rounded border-dark-600 bg-dark-950"
						/>
						<span>Tự động đồng bộ đồ thị sau khi suy luận</span>
					</label>

					{graphTestResult && (
						<div
							className={`rounded-lg border px-3 py-2 text-xs ${
								graphTestResult.ok
									? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
									: 'border-rose-500/40 bg-rose-500/10 text-rose-200'
							}`}
						>
							{graphTestResult.message}
							{graphTestResult.latency_ms !== null ? ` (${graphTestResult.latency_ms} ms)` : ''}
						</div>
					)}

					<div className="flex flex-wrap items-center justify-end gap-2 pt-2 border-t border-dark-800">
						<Button
							type="button"
							size="sm"
							variant="secondary"
							isLoading={isTestingConnection}
							leftIcon={<PlugZap size={13} aria-hidden="true" />}
							onClick={() => void handleTestGraph()}
						>
							Kiểm tra kết nối
						</Button>
						<Button
							type="button"
							size="sm"
							variant="primary"
							isLoading={isUpdatingConfig}
							leftIcon={<Save size={13} aria-hidden="true" />}
							onClick={() => void handleSaveGraph()}
						>
							Lưu cấu hình Graph
						</Button>
					</div>
				</section>
			</div>

			{/* Multi-project Sync Overview */}
			<section
				aria-label="Tổng quan đồng bộ theo dự án"
				className="rounded-xl border border-dark-700 bg-dark-900 p-5 space-y-5"
			>
				{renderSyncOverviewTable('Tổng quan đồng bộ OLAP theo dự án', config.olap.sync_overview)}
				{renderSyncOverviewTable('Tổng quan đồng bộ Đồ thị (Graph) theo dự án', config.graph.sync_overview)}
			</section>
		</div>
	);
}
