import { useState } from 'react';
import type { FormEvent } from 'react';
import {
	AlertTriangle,
	CheckCircle2,
	Clock,
	Loader2,
	RefreshCw,
	ShieldCheck,
	Unlock,
	XCircle,
} from 'lucide-react';
import { Badge } from '@/components/common/Badge';
import { Button } from '@/components/common/Button';
import { useDatasetFeedbackJobs } from '@/hooks/useLabelFeedbackPolicy';
import { formatDate, formatNumber } from '@/utils/formatters';
import type { DatasetResponse, LabelFeedbackJobResponse } from '@/types/dataset';

export interface FeedbackReadinessBannerProps {
	dataset: DatasetResponse;
	projectId: string;
	canUpdateDataset: boolean;
}

function getJobStatusBadge(jobStatus: string) {
	switch (jobStatus) {
		case 'COMPLETED':
			return { label: 'Hoàn tất đồng bộ', variant: 'success' as const, icon: CheckCircle2 };
		case 'SKIPPED':
			return { label: 'Không đổi nhãn (Bỏ qua)', variant: 'info' as const, icon: ShieldCheck };
		case 'RUNNING':
		case 'PENDING':
			return { label: jobStatus === 'RUNNING' ? 'Đang đồng bộ' : 'Đang chờ xử lý', variant: 'warning' as const, icon: Loader2 };
		case 'FAILED':
			return { label: 'Đồng bộ lỗi', variant: 'danger' as const, icon: XCircle };
		default:
			return { label: jobStatus, variant: 'neutral' as const, icon: Clock };
	}
}

export function FeedbackReadinessBanner({
	dataset,
	projectId,
	canUpdateDataset,
}: FeedbackReadinessBannerProps) {
	const [showPromoteForm, setShowPromoteForm] = useState(false);
	const [promoteReason, setPromoteReason] = useState('');
	const [actionFeedback, setActionFeedback] = useState<string | null>(null);
	const [actionError, setActionError] = useState<string | null>(null);

	const {
		jobs,
		latestJob: polledLatestJob,
		hasActiveJob,
		triggerSync,
		isTriggeringSync,
		promoteReadiness,
		isPromoting,
	} = useDatasetFeedbackJobs({
		datasetId: dataset.dataset_id,
		projectId,
		enabled: (dataset.dataset_purpose || 'TRAINING') === 'INFERENCE',
	});

	if ((dataset.dataset_purpose || 'TRAINING') !== 'INFERENCE') {
		return null;
	}

	const isReady = (dataset.training_readiness || 'READY') === 'READY';
	const latestJob: LabelFeedbackJobResponse | null = polledLatestJob ?? dataset.latest_feedback_job ?? null;
	const summary = latestJob?.summary ?? null;
	const failedReasons = summary?.failed_reasons ?? [];
	const jobBadge = latestJob ? getJobStatusBadge(latestJob.status) : null;

	const handleSyncNow = async () => {
		setActionError(null);
		setActionFeedback(null);
		try {
			const job = await triggerSync();
			setActionFeedback(`Đã kích hoạt tác vụ đồng bộ nhãn (${job.status}).`);
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể kích hoạt đồng bộ nhãn');
		}
	};

	const handlePromoteSubmit = async (e: FormEvent) => {
		e.preventDefault();
		const trimmed = promoteReason.trim();
		if (trimmed.length < 10) {
			setActionError('Lý do mở khóa huấn luyện thủ công phải có ít nhất 10 ký tự.');
			return;
		}
		setActionError(null);
		setActionFeedback(null);
		try {
			await promoteReadiness(trimmed);
			setShowPromoteForm(false);
			setPromoteReason('');
			setActionFeedback('Đã mở khóa tập dữ liệu suy luận sang trạng thái Sẵn sàng huấn luyện.');
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể mở khóa tập dữ liệu');
		}
	};

	return (
		<section
			aria-label="Trạng thái vòng lặp phản hồi nhãn"
			className="mx-6 mt-4 rounded-xl border border-dark-700/80 bg-dark-900/90 p-4 space-y-3 shrink-0"
		>
			<div className="flex flex-wrap items-center justify-between gap-3">
				<div className="flex flex-wrap items-center gap-2.5">
					<Badge variant="info" size="md">
						Dữ liệu Suy luận (Inference)
					</Badge>
					{isReady ? (
						<Badge variant="success" size="md">
							<CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
							<span>Sẵn sàng huấn luyện</span>
						</Badge>
					) : (
						<Badge variant="warning" size="md">
							<Clock className="w-3.5 h-3.5" aria-hidden="true" />
							<span>Chờ nhãn điều tra</span>
						</Badge>
					)}
					{jobBadge && (
						<Badge variant={jobBadge.variant} size="sm">
							<jobBadge.icon
								className={`w-3 h-3 ${latestJob?.status === 'RUNNING' ? 'animate-spin' : ''}`}
								aria-hidden="true"
							/>
							<span>{jobBadge.label}</span>
						</Badge>
					)}
				</div>

				{canUpdateDataset && (
					<div className="flex flex-wrap items-center gap-2">
						<Button
							type="button"
							size="sm"
							variant="secondary"
							disabled={hasActiveJob || isTriggeringSync}
							isLoading={isTriggeringSync}
							onClick={() => void handleSyncNow()}
							leftIcon={<RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />}
						>
							Đồng bộ nhãn ngay
						</Button>
						{!isReady && (
							<Button
								type="button"
								size="sm"
								variant="outline"
								onClick={() => setShowPromoteForm((prev) => !prev)}
								leftIcon={<Unlock className="w-3.5 h-3.5" aria-hidden="true" />}
							>
								Mở khóa huấn luyện thủ công
							</Button>
						)}
					</div>
				)}
			</div>

			{actionError && (
				<div
					role="alert"
					className="p-2.5 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-center gap-2"
				>
					<AlertTriangle className="w-4 h-4 shrink-0 text-rose-400" aria-hidden="true" />
					<span>{actionError}</span>
				</div>
			)}

			{actionFeedback && (
				<div
					role="status"
					className="p-2.5 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-300 flex items-center gap-2"
				>
					<CheckCircle2 className="w-4 h-4 shrink-0 text-emerald-400" aria-hidden="true" />
					<span>{actionFeedback}</span>
				</div>
			)}

			{summary && (
				<div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-6 gap-2.5 text-[11px]">
					<div className="p-2 rounded-lg bg-dark-950 border border-dark-800">
						<span className="text-slate-400 block">Đã xác nhận Fraud</span>
						<span className="font-mono tabular-nums font-semibold text-rose-400">
							{formatNumber(summary.verified_fraud_count ?? 0)}
						</span>
					</div>
					<div className="p-2 rounded-lg bg-dark-950 border border-dark-800">
						<span className="text-slate-400 block">Đã xác nhận Hợp lệ</span>
						<span className="font-mono tabular-nums font-semibold text-emerald-400">
							{formatNumber(summary.verified_legit_count ?? 0)}
						</span>
					</div>
					<div className="p-2 rounded-lg bg-dark-950 border border-dark-800">
						<span className="text-slate-400 block">ALLOW đủ chín</span>
						<span className="font-mono tabular-nums font-semibold text-sky-400">
							{formatNumber(summary.allow_matured_count ?? 0)}
						</span>
					</div>
					<div className="p-2 rounded-lg bg-dark-950 border border-dark-800">
						<span className="text-slate-400 block">Case đang mở</span>
						<span className="font-mono tabular-nums font-semibold text-amber-400">
							{formatNumber(summary.open_case_count ?? 0)}
						</span>
					</div>
					<div className="p-2 rounded-lg bg-dark-950 border border-dark-800">
						<span className="text-slate-400 block">Cờ chưa điều tra</span>
						<span className="font-mono tabular-nums font-semibold text-slate-300">
							{formatNumber(summary.flagged_unsent_count ?? 0)}
						</span>
					</div>
					<div className="p-2 rounded-lg bg-dark-950 border border-dark-800">
						<span className="text-slate-400 block">Tổng dòng có nhãn</span>
						<span className="font-mono tabular-nums font-semibold text-slate-100">
							{formatNumber(summary.total_labeled_rows ?? 0)}
						</span>
					</div>
				</div>
			)}

			{!isReady && failedReasons.length > 0 && (
				<div className="text-xs text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-lg px-3 py-2 space-y-1">
					<div className="font-semibold">Điều kiện chưa đạt để tự động mở khóa huấn luyện:</div>
					<ul className="list-disc list-inside text-[11px] text-amber-200 space-y-0.5">
						{failedReasons.map((reason, idx) => (
							<li key={idx}>{reason}</li>
						))}
					</ul>
				</div>
			)}

			{latestJob?.status === 'FAILED' && latestJob.error_message && (
				<div className="text-[11px] text-rose-300 bg-rose-500/10 border border-rose-500/30 rounded-lg px-3 py-2">
					Lỗi đồng bộ gần nhất: {latestJob.error_message}
				</div>
			)}

			{showPromoteForm && !isReady && canUpdateDataset && (
				<form
					onSubmit={(e) => void handlePromoteSubmit(e)}
					className="p-3 rounded-lg bg-dark-950 border border-dark-700 space-y-2.5"
				>
					<label htmlFor="promote-readiness-reason" className="block text-xs font-medium text-slate-200">
						Lý do mở khóa huấn luyện thủ công (tối thiểu 10 ký tự)
					</label>
					<input
						id="promote-readiness-reason"
						type="text"
						value={promoteReason}
						onChange={(e) => setPromoteReason(e.target.value)}
						placeholder="Ví dụ: Đủ phân bổ nhãn thử nghiệm sau kiểm tra chất lượng dữ liệu"
						className="w-full px-3 py-2 bg-dark-900 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
					/>
					<div className="flex items-center justify-end gap-2">
						<Button type="button" size="sm" variant="ghost" onClick={() => setShowPromoteForm(false)}>
							Hủy
						</Button>
						<Button type="submit" size="sm" isLoading={isPromoting}>
							Xác nhận mở khóa
						</Button>
					</div>
				</form>
			)}

			{jobs.length > 0 && (
				<div className="text-[11px] text-slate-400 flex flex-wrap items-center gap-x-4 gap-y-1 pt-1 border-t border-dark-800/80">
					<span>Lịch sử gần nhất ({jobs.length}):</span>
					{jobs.slice(0, 3).map((j) => (
						<span key={j.job_id} className="font-mono">
							{j.trigger_source} · {j.status} ({formatDate(j.completed_at ?? j.created_at)})
						</span>
					))}
				</div>
			)}
		</section>
	);
}

export default FeedbackReadinessBanner;
