import { AlertTriangle, Clock, RefreshCw, Wrench } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { Button } from '@/components/common';
import { useActorContext } from '@/hooks/useActorContext';
import { useMaintenanceStatus } from '@/hooks/useMaintenanceStatus';

function formatDomainLabel(domain: string | null): string {
	if (domain === 'olap') {
		return 'OLAP';
	}
	if (domain === 'graph') {
		return 'Đồ thị (Graph)';
	}
	return 'Lưu trữ';
}

export function MaintenanceBanner() {
	const navigate = useNavigate();
	const { features } = useActorContext();
	const { maintenance } = useMaintenanceStatus();

	if (!maintenance || !maintenance.is_maintenance_active || maintenance.status === 'IDLE') {
		return null;
	}

	const canManageStorage = features.manageSystemMetadata.allowed;
	const isFailed = maintenance.status === 'FAILED';
	const isMigrating = maintenance.status === 'MIGRATING';

	const toneClasses = isFailed
		? 'border-rose-500/40 bg-rose-950/70 text-rose-200'
		: isMigrating
			? 'border-brand-500/40 bg-brand-950/70 text-brand-200'
			: 'border-amber-500/40 bg-amber-950/70 text-amber-200';

	const phaseLabel = isFailed
		? 'Chuyển đổi gặp lỗi — Cần quản trị viên xử lý'
		: isMigrating
			? 'Đang đồng bộ dữ liệu lịch sử'
			: 'Đang chờ các tác vụ đang chạy hoàn tất';

	const workloadTotal = maintenance.active_workloads?.total ?? 0;
	const syncedJobs = maintenance.progress?.synced_jobs ?? 0;
	const totalJobs = maintenance.progress?.total_jobs ?? 0;
	const failedJobs = maintenance.progress?.failed_jobs ?? 0;

	return (
		<div
			role="status"
			aria-live="polite"
			className={`shrink-0 w-full border-b px-4 py-2.5 text-xs ${toneClasses}`}
		>
			<div className="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-3">
				<div className="flex flex-wrap items-center gap-2.5">
					{isFailed ? (
						<AlertTriangle size={16} className="shrink-0 text-rose-300" aria-hidden="true" />
					) : isMigrating ? (
						<RefreshCw size={16} className="shrink-0 animate-spin text-brand-300" aria-hidden="true" />
					) : (
						<Clock size={16} className="shrink-0 text-amber-300" aria-hidden="true" />
					)}

					<div className="flex flex-wrap items-center gap-x-2 gap-y-1">
						<span className="font-semibold">Hệ thống đang tạm dừng để bảo trì</span>
						<span className="opacity-70">•</span>
						<span>{phaseLabel}</span>
						{maintenance.target_engine_id && (
							<>
								<span className="opacity-70">•</span>
								<span className="font-mono">
									{formatDomainLabel(maintenance.domain)}: {maintenance.source_engine_id || 'hiện tại'} →{' '}
									{maintenance.target_engine_id}
								</span>
							</>
						)}
					</div>
				</div>

				<div className="flex flex-wrap items-center gap-3">
					{maintenance.status === 'DRAINING' && (
						<span className="font-mono tabular-nums opacity-90">
							Tác vụ đang chạy: {workloadTotal}
						</span>
					)}
					{(isMigrating || isFailed) && totalJobs > 0 && (
						<span className="font-mono tabular-nums opacity-90">
							Tiến độ: {syncedJobs}/{totalJobs} phiên{failedJobs > 0 ? ` (${failedJobs} lỗi)` : ''}
						</span>
					)}
					{isFailed && maintenance.error_message && (
						<span className="max-w-md truncate text-rose-200/90" title={maintenance.error_message}>
							{maintenance.error_message}
						</span>
					)}
					{canManageStorage && (
						<Button
							type="button"
							size="sm"
							variant="secondary"
							leftIcon={<Wrench size={13} aria-hidden="true" />}
							onClick={() => navigate('/admin?tab=storage-engines')}
						>
							Mở bảng bảo trì
						</Button>
					)}
				</div>
			</div>
		</div>
	);
}
