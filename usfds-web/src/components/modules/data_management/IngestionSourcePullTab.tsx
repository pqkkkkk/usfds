import { Eye, Loader2, ShieldAlert, DownloadCloud } from 'lucide-react';
import { PREVIEW_MAX_ROWS, useDatasetIngestionSources } from '@/hooks/useDatasetIngestionSources';
import type { ConnectorType, IngestionRun, WatermarkType } from '@/types/ingestion';

interface IngestionSourcePullTabProps {
	projectId?: string;
	connectorType: ConnectorType;
	onClose: () => void;
	onPullAccepted?: (run: IngestionRun) => void;
}

const INPUT_CLASS = 'w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-200 focus:border-brand-500 focus:outline-none transition';
const LABEL_CLASS = 'block text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-1.5';

const PREVIEW_LIMIT_OPTIONS = [5, 20, PREVIEW_MAX_ROWS];

function cellText(value: unknown): string {
	if (value === null || value === undefined) {
		return '';
	}
	return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

/** "Banking SQL DB" / "External S3" tab of the import modal: pick connection -> resource -> preview -> pull. */
export function IngestionSourcePullTab({ projectId, connectorType, onClose, onPullAccepted }: IngestionSourcePullTabProps) {
	const s = useDatasetIngestionSources({ projectId, connectorType, onPullAccepted });
	const isSql = connectorType === 'sql_database';
	const { form } = s;

	const handleSubmit = async (e: React.FormEvent) => {
		e.preventDefault();
		const run = await s.submitPull();
		if (run) {
			onClose();
		}
	};

	return (
		<form onSubmit={handleSubmit} className="flex flex-col flex-1 min-h-0">
			<div className="flex-1 overflow-y-auto p-6 space-y-5">
				{(s.errorMsg || s.sourcesError) && (
					<div role="alert" className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-start gap-2.5">
						<ShieldAlert className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" aria-hidden="true" />
						<span>{s.errorMsg || s.sourcesError?.message}</span>
					</div>
				)}

				<div>
					<label htmlFor={`pull-connection-${connectorType}`} className={LABEL_CLASS}>Kết nối nguồn</label>
					<select
						id={`pull-connection-${connectorType}`}
						value={s.connectionId}
						onChange={(e) => s.setConnectionId(e.target.value)}
						className={INPUT_CLASS}
					>
						<option value="">{s.isSourcesLoading ? 'Đang tải...' : '-- Chọn kết nối --'}</option>
						{s.sources.map((c) => (
							<option key={c.connection_id} value={c.connection_id}>{c.name}</option>
						))}
					</select>
					{!s.isSourcesLoading && s.sources.length === 0 && (
						<p className="text-[11px] text-slate-500 mt-1.5">
							Chưa có kết nối {isSql ? 'Banking SQL DB' : 'External S3'} khả dụng. Quản trị viên hệ thống cấu hình tại Quản trị, tab "Nguồn dữ liệu & Nạp tự động".
						</p>
					)}
				</div>

				{s.connectionId && (
					<div className="space-y-2">
						<div className="grid grid-cols-1 md:grid-cols-3 gap-3">
							<div className="md:col-span-2">
								<label htmlFor={`pull-resource-${connectorType}`} className={LABEL_CLASS}>{isSql ? 'Bảng nguồn' : 'Tệp / thư mục nguồn'}</label>
								<select
									id={`pull-resource-${connectorType}`}
									value={s.resource?.name ?? ''}
									onChange={(e) => s.selectResource(s.resources.find((r) => r.name === e.target.value) ?? null)}
									className={INPUT_CLASS}
								>
									<option value="">{s.isResourcesLoading ? 'Đang tải danh sách...' : '-- Chọn --'}</option>
									{s.resources.map((r) => (
										<option key={r.name} value={r.name}>{r.kind === 'prefix' ? `${r.name} (thư mục)` : r.name}</option>
									))}
								</select>
							</div>
							<div>
								<label htmlFor={`pull-filter-${connectorType}`} className={LABEL_CLASS}>Lọc theo tên</label>
								<input id={`pull-filter-${connectorType}`} type="text" value={s.nameFilter} onChange={(e) => s.setNameFilter(e.target.value)} className={INPUT_CLASS} />
							</div>
						</div>
						{s.resourcesError && <p role="alert" className="text-[11px] text-rose-400">{s.resourcesError.message}</p>}
					</div>
				)}

				{s.resource && (
					<div className="space-y-2">
						<div className="flex items-end gap-3">
							<div>
								<label htmlFor={`pull-limit-${connectorType}`} className={LABEL_CLASS}>Số dòng xem trước</label>
								<select id={`pull-limit-${connectorType}`} value={s.previewLimit} onChange={(e) => s.setPreviewLimit(Number(e.target.value))} className={INPUT_CLASS}>
									{PREVIEW_LIMIT_OPTIONS.map((n) => (
										<option key={n} value={n}>{n} dòng</option>
									))}
								</select>
							</div>
							<button
								type="button"
								onClick={() => void s.loadPreview()}
								disabled={s.isPreviewing}
								className="px-3.5 py-2 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-slate-200 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
							>
								{s.isPreviewing ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : <Eye className="w-3.5 h-3.5" aria-hidden="true" />}
								Xem trước
							</button>
						</div>
						{s.preview && (
							<div className="rounded-lg border border-dark-700 overflow-auto max-h-56">
								<table className="w-full text-left text-[11px] font-mono">
									<caption className="sr-only">Xem trước dữ liệu nguồn</caption>
									<thead className="bg-dark-800/70 text-slate-400 sticky top-0">
										<tr>
											{s.preview.columns.map((col) => (
												<th key={col} scope="col" className="px-3 py-2 whitespace-nowrap">{col}</th>
											))}
										</tr>
									</thead>
									<tbody className="divide-y divide-dark-800">
										{s.preview.rows.map((row, idx) => (
											<tr key={idx}>
												{s.preview?.columns.map((col) => (
													<td key={col} className="px-3 py-1.5 text-slate-300 whitespace-nowrap">{cellText(row[col])}</td>
												))}
											</tr>
										))}
									</tbody>
								</table>
								{s.preview.truncated && <p className="px-3 py-2 text-[11px] text-slate-500">Chỉ hiển thị một phần dữ liệu.</p>}
							</div>
						)}
					</div>
				)}

				{s.resource && (
					<>
						<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
							<div>
								<label htmlFor={`pull-dataset-name-${connectorType}`} className={LABEL_CLASS}>Mã định danh tập dữ liệu (tùy chọn)</label>
								<input id={`pull-dataset-name-${connectorType}`} type="text" value={form.datasetName} onChange={(e) => s.updateForm({ datasetName: e.target.value })} placeholder="Để trống để hệ thống tự đặt tên" className={`${INPUT_CLASS} font-mono`} />
							</div>
							<div>
								<label htmlFor={`pull-display-name-${connectorType}`} className={LABEL_CLASS}>Nhãn hiển thị (tùy chọn)</label>
								<input id={`pull-display-name-${connectorType}`} type="text" value={form.displayName} onChange={(e) => s.updateForm({ displayName: e.target.value })} className={INPUT_CLASS} />
							</div>
						</div>
						<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
							<div>
								<label htmlFor={`pull-classification-${connectorType}`} className={LABEL_CLASS}>Data Classification</label>
								<select id={`pull-classification-${connectorType}`} value={form.dataClassification} onChange={(e) => s.updateForm({ dataClassification: e.target.value })} className={INPUT_CLASS}>
									<option value="CONFIDENTIAL">Bảo mật — Cấp 3: hồ sơ tài chính & giao dịch</option>
									<option value="INTERNAL">Nội bộ — Phân tích nội bộ công ty</option>
									<option value="RESTRICTED">Hạn chế — Rất nhạy cảm, đã kiểm toán tuân thủ</option>
									<option value="PUBLIC">Công khai — Benchmark ẩn danh & tập dữ liệu mở</option>
								</select>
							</div>
							<label htmlFor={`pull-pii-${connectorType}`} className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer self-end pb-2">
								<input id={`pull-pii-${connectorType}`} type="checkbox" checked={form.containsPii} onChange={(e) => s.updateForm({ containsPii: e.target.checked })} className="rounded border-dark-600 bg-dark-950 text-brand-500" />
								Chứa thông tin cá nhân nhận diện được (PII)
							</label>
						</div>
						<div>
							<label htmlFor={`pull-description-${connectorType}`} className={LABEL_CLASS}>Mô tả / Mục đích nhập liệu</label>
							<textarea id={`pull-description-${connectorType}`} rows={2} value={form.description} onChange={(e) => s.updateForm({ description: e.target.value })} className={`${INPUT_CLASS} resize-none`} />
						</div>

						<div className="p-3.5 rounded-xl bg-dark-950/70 border border-dark-800 space-y-3">
							<label htmlFor={`pull-watermark-${connectorType}`} className="inline-flex items-center gap-2 text-xs font-semibold text-slate-200 cursor-pointer">
								<input id={`pull-watermark-${connectorType}`} type="checkbox" checked={form.useWatermark} onChange={(e) => s.updateForm({ useWatermark: e.target.checked })} className="rounded border-dark-600 bg-dark-950 text-brand-500" />
								Chỉ kéo dữ liệu mới theo watermark
							</label>
							{form.useWatermark && (
								<div className="grid grid-cols-1 md:grid-cols-3 gap-3">
									{isSql ? (
										<>
											<div>
												<label htmlFor="pull-wm-column" className={LABEL_CLASS}>Cột watermark</label>
												<input id="pull-wm-column" type="text" value={form.watermarkColumn} onChange={(e) => s.updateForm({ watermarkColumn: e.target.value })} placeholder="vd: trans_date_time" className={`${INPUT_CLASS} font-mono`} />
											</div>
											<div>
												<label htmlFor="pull-wm-type" className={LABEL_CLASS}>Kiểu watermark</label>
												<select id="pull-wm-type" value={form.watermarkType} onChange={(e) => s.updateForm({ watermarkType: e.target.value as WatermarkType })} className={INPUT_CLASS}>
													<option value="TIMESTAMP">TIMESTAMP</option>
													<option value="NUMERIC">NUMERIC</option>
												</select>
											</div>
										</>
									) : (
										<p className="text-xs text-slate-400 self-end">Dùng <code className="font-mono text-slate-300">S3_LAST_MODIFIED</code>: chỉ nạp tệp sửa đổi sau mốc bên cạnh.</p>
									)}
									<div>
										<label htmlFor="pull-wm-from" className={LABEL_CLASS}>Từ mốc (tùy chọn)</label>
										<input id="pull-wm-from" type="text" value={form.watermarkFrom} onChange={(e) => s.updateForm({ watermarkFrom: e.target.value })} placeholder={isSql ? '2026-01-01T00:00:00Z hoặc số' : '2026-01-01T00:00:00Z'} className={`${INPUT_CLASS} font-mono`} />
									</div>
								</div>
							)}
						</div>

						<label htmlFor={`pull-auto-detect-${connectorType}`} className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
							<input id={`pull-auto-detect-${connectorType}`} type="checkbox" checked={form.autoDetect} onChange={(e) => s.updateForm({ autoDetect: e.target.checked })} className="rounded border-dark-600 bg-dark-950 text-brand-500" />
							Tự động phát hiện gian lận sau khi nạp
						</label>
					</>
				)}
			</div>

			<div className="flex items-center justify-end gap-3 p-4 border-t border-dark-800 bg-dark-950/80">
				<button type="button" onClick={onClose} disabled={s.isPulling} className="px-4 py-2 rounded-xl text-xs font-medium text-slate-400 hover:text-slate-200 hover:bg-dark-800 transition">
					Hủy
				</button>
				<button
					type="submit"
					disabled={s.isPulling || !s.resource}
					className="px-5 py-2 rounded-xl bg-brand-500 hover:bg-brand-600 disabled:opacity-50 text-white text-xs font-semibold shadow-glow-blue transition flex items-center gap-2"
				>
					{s.isPulling ? <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" /> : <DownloadCloud className="w-4 h-4" aria-hidden="true" />}
					<span>{s.isPulling ? 'Đang gửi yêu cầu...' : 'Kéo dữ liệu'}</span>
				</button>
			</div>
		</form>
	);
}
