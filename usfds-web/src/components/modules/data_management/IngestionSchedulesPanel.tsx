import { useState } from 'react';
import type { FormEvent } from 'react';
import { CalendarClock, Pause, Play, Plus, Trash2, Zap } from 'lucide-react';
import { Badge } from '@/components/common/Badge';
import { useDatasetIngestionSources, buildResourceSpec } from '@/hooks/useDatasetIngestionSources';
import { useIngestionSchedules } from '@/hooks/useIngestionSchedules';
import { formatDate } from '@/utils/formatters';
import type { IngestionSchedule, WatermarkType } from '@/types/ingestion';

interface IngestionSchedulesPanelProps {
	projectId?: string;
	/** `dataset:create` — may create schedules. */
	canCreate: boolean;
	/** `dataset:update` — may enable / disable, run now and delete schedules. */
	canManage: boolean;
	/** System admins can read the policy to prefill min / default interval. */
	canReadPolicy: boolean;
}

interface ScheduleDraft {
	name: string;
	interval: string;
	watermarkColumn: string;
	watermarkType: WatermarkType;
	autoDetect: boolean;
}

const INPUT_CLASS = 'w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-200';
const LABEL_CLASS = 'block text-xs text-slate-400 mb-1';

function resourceLabel(schedule: IngestionSchedule): string {
	const spec = schedule.resource_spec;
	return String(spec.table ?? spec.prefix ?? spec.key ?? '');
}

export function IngestionSchedulesPanel({ projectId, canCreate, canManage, canReadPolicy }: IngestionSchedulesPanelProps) {
	const schedulesApi = useIngestionSchedules(projectId, { loadPolicy: canReadPolicy });
	const sources = useDatasetIngestionSources({ projectId, enabled: canCreate });
	const [draft, setDraft] = useState<ScheduleDraft>({
		name: '',
		interval: '',
		watermarkColumn: '',
		watermarkType: 'TIMESTAMP',
		autoDetect: false,
	});
	const [showForm, setShowForm] = useState(false);
	const [actionError, setActionError] = useState<string | null>(null);

	const isSql = sources.connectorType === 'sql_database';
	const intervalValue = draft.interval || String(schedulesApi.defaultIntervalMinutes);
	const connectionName = (id: string) => sources.sources.find((c) => c.connection_id === id)?.name ?? id;

	const patchDraft = (patch: Partial<ScheduleDraft>) => setDraft((prev) => ({ ...prev, ...patch }));

	const handleCreate = async (e: FormEvent) => {
		e.preventDefault();
		if (!projectId || !sources.resource) {
			setActionError('Vui lòng chọn kết nối và bảng / đối tượng cần nạp tự động.');
			return;
		}
		setActionError(null);
		try {
			await schedulesApi.createSchedule({
				project_id: projectId,
				connection_id: sources.connectionId,
				name: draft.name.trim(),
				resource_spec: buildResourceSpec(sources.connectorType, sources.resource),
				watermark_type: isSql ? draft.watermarkType : 'S3_LAST_MODIFIED',
				watermark_column: isSql ? draft.watermarkColumn.trim() : undefined,
				interval_minutes: Number(intervalValue),
				auto_detect: draft.autoDetect,
			});
			setShowForm(false);
			sources.setConnectionId('');
			setDraft({ name: '', interval: '', watermarkColumn: '', watermarkType: 'TIMESTAMP', autoDetect: false });
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể tạo lịch nạp tự động');
		}
	};

	const runAction = async (action: () => Promise<unknown>, fallback: string) => {
		setActionError(null);
		try {
			await action();
		} catch (err) {
			setActionError(err instanceof Error ? err.message : fallback);
		}
	};

	return (
		<section aria-label="Lịch nạp tự động" className="space-y-3">
			<div className="flex items-center justify-between gap-3">
				<div>
					<h3 className="text-sm font-semibold text-slate-100">Lịch tự động (Auto-Pull)</h3>
					<p className="text-xs text-slate-400 mt-0.5">Hệ thống tự kéo dữ liệu mới theo chu kỳ, mỗi lượt tạo một tập dữ liệu mới.</p>
				</div>
				{canCreate && !showForm && (
					<button
						type="button"
						onClick={() => setShowForm(true)}
						className="px-3.5 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-medium inline-flex items-center gap-1.5"
					>
						<Plus className="w-3.5 h-3.5" aria-hidden="true" />
						Tạo lịch tự động
					</button>
				)}
			</div>

			{(actionError || schedulesApi.isError) && (
				<div role="alert" className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
					{actionError || schedulesApi.error?.message || 'Không thể tải danh sách lịch nạp tự động'}
				</div>
			)}

			{showForm && canCreate && (
				<form onSubmit={handleCreate} aria-label="Tạo lịch nạp tự động" className="rounded-xl border border-dark-700 bg-dark-900 p-4 space-y-3">
					<div className="grid grid-cols-1 md:grid-cols-3 gap-3">
						<div>
							<label htmlFor="sched-name" className={LABEL_CLASS}>Tên lịch</label>
							<input id="sched-name" type="text" required value={draft.name} onChange={(e) => patchDraft({ name: e.target.value })} placeholder="vd: Giao dịch hằng giờ" className={INPUT_CLASS} />
						</div>
						<div>
							<label htmlFor="sched-connection" className={LABEL_CLASS}>Kết nối nguồn</label>
							<select id="sched-connection" required value={sources.connectionId} onChange={(e) => sources.setConnectionId(e.target.value)} className={INPUT_CLASS}>
								<option value="">-- Chọn kết nối --</option>
								{sources.sources.map((c) => (
									<option key={c.connection_id} value={c.connection_id}>{c.name}</option>
								))}
							</select>
						</div>
						<div>
							<label htmlFor="sched-resource" className={LABEL_CLASS}>{isSql ? 'Bảng nguồn' : 'Tệp / thư mục nguồn'}</label>
							<select
								id="sched-resource"
								required
								disabled={!sources.connectionId}
								value={sources.resource?.name ?? ''}
								onChange={(e) => sources.selectResource(sources.resources.find((r) => r.name === e.target.value) ?? null)}
								className={INPUT_CLASS}
							>
								<option value="">{sources.isResourcesLoading ? 'Đang tải...' : '-- Chọn --'}</option>
								{sources.resources.map((r) => (
									<option key={r.name} value={r.name}>{r.name}</option>
								))}
							</select>
							{sources.resourcesError && <p role="alert" className="text-[11px] text-rose-400 mt-1">{sources.resourcesError.message}</p>}
						</div>
					</div>
					<div className="grid grid-cols-1 md:grid-cols-4 gap-3 items-end">
						<div>
							<label htmlFor="sched-interval" className={LABEL_CLASS}>Chu kỳ (phút, tối thiểu {schedulesApi.minIntervalMinutes})</label>
							<input
								id="sched-interval"
								type="number"
								required
								min={schedulesApi.minIntervalMinutes}
								value={intervalValue}
								onChange={(e) => patchDraft({ interval: e.target.value })}
								className={`${INPUT_CLASS} font-mono`}
							/>
						</div>
						{isSql ? (
							<>
								<div>
									<label htmlFor="sched-wm-column" className={LABEL_CLASS}>Cột watermark</label>
									<input id="sched-wm-column" type="text" required value={draft.watermarkColumn} onChange={(e) => patchDraft({ watermarkColumn: e.target.value })} placeholder="vd: trans_date_time" className={`${INPUT_CLASS} font-mono`} />
								</div>
								<div>
									<label htmlFor="sched-wm-type" className={LABEL_CLASS}>Kiểu watermark</label>
									<select id="sched-wm-type" value={draft.watermarkType} onChange={(e) => patchDraft({ watermarkType: e.target.value as WatermarkType })} className={INPUT_CLASS}>
										<option value="TIMESTAMP">TIMESTAMP</option>
										<option value="NUMERIC">NUMERIC</option>
									</select>
								</div>
							</>
						) : (
							<div className="md:col-span-2 text-xs text-slate-400">
								Nguồn External S3 dùng watermark <code className="font-mono text-slate-300">S3_LAST_MODIFIED</code> (chỉ nạp tệp mới).
							</div>
						)}
						<label htmlFor="sched-auto-detect" className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
							<input id="sched-auto-detect" type="checkbox" checked={draft.autoDetect} onChange={(e) => patchDraft({ autoDetect: e.target.checked })} className="rounded border-dark-600 bg-dark-950 text-brand-500" />
							Tự động phát hiện gian lận sau khi nạp
						</label>
					</div>
					<div className="flex justify-end gap-2">
						<button type="button" onClick={() => setShowForm(false)} className="px-3 py-2 rounded-lg text-xs text-slate-400 hover:text-slate-200 hover:bg-dark-800">Hủy</button>
						<button type="submit" disabled={schedulesApi.isCreating} className="px-3.5 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-white text-xs font-medium">
							Lưu lịch
						</button>
					</div>
				</form>
			)}

			<div className="rounded-xl border border-dark-800 overflow-x-auto bg-dark-900/60">
				{schedulesApi.isLoading ? (
					<div className="p-4 text-xs text-slate-400">Đang tải lịch nạp tự động...</div>
				) : schedulesApi.schedules.length === 0 ? (
					<div className="p-6 text-center text-xs text-slate-500">Chưa có lịch nạp tự động nào.</div>
				) : (
					<table className="w-full text-left text-xs">
						<caption className="sr-only">Danh sách lịch nạp tự động</caption>
						<thead className="bg-dark-950 text-[10px] uppercase tracking-wider text-slate-400 font-mono border-b border-dark-800">
							<tr>
								<th scope="col" className="px-4 py-3">Tên lịch</th>
								<th scope="col" className="px-4 py-3">Nguồn</th>
								<th scope="col" className="px-4 py-3">Chu kỳ</th>
								<th scope="col" className="px-4 py-3">Lần chạy kế tiếp</th>
								<th scope="col" className="px-4 py-3">Trạng thái</th>
								{canManage && <th scope="col" className="px-4 py-3 text-right">Thao tác</th>}
							</tr>
						</thead>
						<tbody className="divide-y divide-dark-850">
							{schedulesApi.schedules.map((s) => (
								<tr key={s.schedule_id} className="hover:bg-dark-850/60 align-top">
									<td className="px-4 py-3 font-semibold text-slate-100">{s.name}</td>
									<td className="px-4 py-3 text-slate-300">
										<div>{connectionName(s.connection_id)}</div>
										<div className="font-mono text-[11px] text-slate-500">{resourceLabel(s)}</div>
									</td>
									<td className="px-4 py-3 font-mono text-slate-300">{s.interval_minutes} phút</td>
									<td className="px-4 py-3 font-mono text-slate-300 whitespace-nowrap">{formatDate(s.next_run_at)}</td>
									<td className="px-4 py-3">
										<Badge variant={s.is_enabled ? 'success' : 'neutral'} size="sm">
											<CalendarClock className="w-3 h-3" aria-hidden="true" />
											{s.is_enabled ? 'Đang bật' : 'Đã tắt'}
										</Badge>
									</td>
									{canManage && (
										<td className="px-4 py-3">
											<div className="flex items-center justify-end gap-1.5">
												<button
													type="button"
													onClick={() => void runAction(() => schedulesApi.runScheduleNow(s.schedule_id), 'Không thể chạy lịch nạp ngay')}
													disabled={schedulesApi.isTriggering}
													className="px-2.5 py-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-slate-200 disabled:opacity-50 inline-flex items-center gap-1.5"
												>
													<Zap className="w-3.5 h-3.5" aria-hidden="true" />
													Chạy ngay
												</button>
												<button
													type="button"
													onClick={() => void runAction(() => schedulesApi.setScheduleEnabled(s.schedule_id, !s.is_enabled), 'Không thể đổi trạng thái lịch')}
													disabled={schedulesApi.isUpdating}
													className="px-2.5 py-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-slate-300 disabled:opacity-50 inline-flex items-center gap-1.5"
												>
													{s.is_enabled ? <Pause className="w-3.5 h-3.5" aria-hidden="true" /> : <Play className="w-3.5 h-3.5" aria-hidden="true" />}
													{s.is_enabled ? 'Tắt' : 'Bật'}
												</button>
												<button
													type="button"
													onClick={() => void runAction(() => schedulesApi.deleteSchedule(s.schedule_id), 'Không thể xóa lịch nạp tự động')}
													disabled={schedulesApi.isDeleting}
													aria-label={`Xóa lịch ${s.name}`}
													className="p-1.5 rounded-lg bg-rose-500/15 hover:bg-rose-500/25 text-rose-300 disabled:opacity-50"
												>
													<Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
												</button>
											</div>
										</td>
									)}
								</tr>
							))}
						</tbody>
					</table>
				)}
			</div>
		</section>
	);
}
