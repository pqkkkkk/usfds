import { useState } from 'react';
import type { FormEvent } from 'react';
import {
	AlertTriangle,
	CheckCircle2,
	Database,
	Edit3,
	KeyRound,
	Loader2,
	Plug,
	Plus,
	Save,
	Trash2,
	X,
	XCircle,
} from 'lucide-react';
import { useIngestionAdmin } from '@/hooks/useIngestionAdmin';
import {
	EMPTY_CONNECTION_DRAFT,
	buildNonSecretConfig,
	buildSecret,
	draftFromConnection,
} from '@/utils/ingestionConnection';
import type { ConnectionDraft } from '@/utils/ingestionConnection';
import type {
	ConnectionTestResult,
	ConnectorType,
	DataSourceConnection,
	IngestionPolicy,
} from '@/types/ingestion';

type PolicyDraft = Record<keyof Omit<IngestionPolicy, 'scheduler_enabled'>, string> & { scheduler_enabled: boolean };

const POLICY_NUMBER_FIELDS: Array<{ key: keyof Omit<IngestionPolicy, 'scheduler_enabled'>; label: string }> = [
	{ key: 'max_file_size_mb', label: 'Dung lượng tệp tối đa (MB)' },
	{ key: 'pull_batch_size', label: 'Số dòng mỗi batch kéo' },
	{ key: 'max_pull_rows', label: 'Số dòng tối đa mỗi lượt kéo' },
	{ key: 'connect_timeout_seconds', label: 'Timeout kết nối (giây)' },
	{ key: 'query_timeout_seconds', label: 'Timeout truy vấn (giây)' },
	{ key: 'default_watermark_lag_seconds', label: 'Độ trễ watermark mặc định (giây)' },
	{ key: 'min_interval_minutes', label: 'Chu kỳ nạp tối thiểu (phút)' },
	{ key: 'default_interval_minutes', label: 'Chu kỳ nạp mặc định (phút)' },
	{ key: 'stale_run_timeout_minutes', label: 'Timeout lượt nạp treo (phút)' },
];

const CONNECTOR_LABEL: Record<string, string> = {
	sql_database: 'Banking SQL DB',
	external_s3: 'External S3',
};

const INPUT_CLASS = 'w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100';
const LABEL_CLASS = 'block text-xs text-slate-400 mb-1';

function toPolicyDraft(policy: IngestionPolicy): PolicyDraft {
	return {
		max_file_size_mb: String(policy.max_file_size_mb),
		pull_batch_size: String(policy.pull_batch_size),
		max_pull_rows: String(policy.max_pull_rows),
		connect_timeout_seconds: String(policy.connect_timeout_seconds),
		query_timeout_seconds: String(policy.query_timeout_seconds),
		default_watermark_lag_seconds: String(policy.default_watermark_lag_seconds),
		min_interval_minutes: String(policy.min_interval_minutes),
		default_interval_minutes: String(policy.default_interval_minutes),
		stale_run_timeout_minutes: String(policy.stale_run_timeout_minutes),
		scheduler_enabled: policy.scheduler_enabled,
	};
}

export function IngestionConfigAdminTab() {
	const admin = useIngestionAdmin();
	const { policy } = admin;

	const [policyEdits, setPolicyDraft] = useState<PolicyDraft | null>(null);
	const policyDraft = policyEdits ?? (policy ? toPolicyDraft(policy) : null);
	const [policySaved, setPolicySaved] = useState(false);
	const [actionError, setActionError] = useState<string | null>(null);

	const [draft, setDraft] = useState<ConnectionDraft>(EMPTY_CONNECTION_DRAFT);
	const [editing, setEditing] = useState<DataSourceConnection | null>(null);
	const [showForm, setShowForm] = useState(false);
	const [testResults, setTestResults] = useState<Record<string, ConnectionTestResult>>({});

	const patchDraft = (patch: Partial<ConnectionDraft>) => setDraft((prev) => ({ ...prev, ...patch }));

	const handleSavePolicy = async (e: FormEvent) => {
		e.preventDefault();
		if (!policyDraft) {
			return;
		}
		setActionError(null);
		setPolicySaved(false);
		try {
			const { scheduler_enabled, ...numbers } = policyDraft;
			const payload: Partial<IngestionPolicy> = { scheduler_enabled };
			for (const field of POLICY_NUMBER_FIELDS) {
				payload[field.key] = Number(numbers[field.key]);
			}
			await admin.updatePolicy(payload);
			setPolicySaved(true);
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể cập nhật chính sách nạp dữ liệu');
		}
	};

	const openCreate = () => {
		setActionError(null);
		setEditing(null);
		setDraft(EMPTY_CONNECTION_DRAFT);
		setShowForm(true);
	};

	const openEdit = (conn: DataSourceConnection) => {
		setActionError(null);
		setEditing(conn);
		setDraft(draftFromConnection(conn));
		setShowForm(true);
	};

	const closeForm = () => {
		setShowForm(false);
		setEditing(null);
		setDraft(EMPTY_CONNECTION_DRAFT);
	};

	const handleSubmitConnection = async (e: FormEvent) => {
		e.preventDefault();
		setActionError(null);
		const secret = buildSecret(draft);
		try {
			if (editing) {
				await admin.updateConnection({
					connectionId: editing.connection_id,
					payload: {
						name: draft.name.trim(),
						non_secret_config: buildNonSecretConfig(draft),
						...(secret ? { secret } : {}),
					},
				});
			} else {
				await admin.createConnection({
					name: draft.name.trim(),
					connector_type: draft.connectorType,
					non_secret_config: buildNonSecretConfig(draft),
					...(secret ? { secret } : {}),
				});
			}
			closeForm();
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể lưu kết nối nguồn dữ liệu');
		}
	};

	const handleToggleActive = async (conn: DataSourceConnection) => {
		setActionError(null);
		try {
			await admin.updateConnection({ connectionId: conn.connection_id, payload: { is_active: !conn.is_active } });
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể đổi trạng thái kết nối');
		}
	};

	const handleDelete = async (conn: DataSourceConnection) => {
		setActionError(null);
		try {
			await admin.deleteConnection(conn.connection_id);
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể xóa kết nối nguồn dữ liệu');
		}
	};

	const handleTest = async (conn: DataSourceConnection) => {
		setActionError(null);
		try {
			const result = await admin.testConnection(conn.connection_id);
			setTestResults((prev) => ({ ...prev, [conn.connection_id]: result }));
		} catch (err) {
			setTestResults((prev) => ({
				...prev,
				[conn.connection_id]: { ok: false, message: err instanceof Error ? err.message : 'Không thể kiểm tra kết nối' },
			}));
		}
	};

	const loadError = admin.policyError?.message || admin.connectionsError?.message || null;
	const displayError = actionError || loadError;
	const isSql = draft.connectorType === 'sql_database';
	const isSqlite = isSql && draft.dialect === 'sqlite';

	return (
		<div className="space-y-5">
			{displayError && (
				<div role="alert" className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400 flex items-center gap-2">
					<AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
					<span>{displayError}</span>
				</div>
			)}

			{/* Ingestion policy */}
			<form onSubmit={handleSavePolicy} className="bg-dark-900 border border-dark-700/80 rounded-xl p-4 space-y-4">
				<div>
					<h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
						<Database className="w-4 h-4 text-brand-400" aria-hidden="true" />
						Chính sách nạp dữ liệu
					</h2>
					<p className="text-xs text-slate-400 mt-0.5">
						Ngưỡng áp dụng cho nạp từ nguồn ngoài (kéo SQL / S3, Push API) và lịch nạp tự động trên toàn hệ thống.
					</p>
				</div>
				{admin.isPolicyLoading || !policyDraft ? (
					<div className="text-xs text-slate-400">Đang tải chính sách nạp dữ liệu...</div>
				) : (
					<>
						<div className="grid grid-cols-1 md:grid-cols-3 gap-3">
							{POLICY_NUMBER_FIELDS.map((field) => (
								<div key={field.key}>
									<label htmlFor={`ingestion-policy-${field.key}`} className={LABEL_CLASS}>
										{field.label}
									</label>
									<input
										id={`ingestion-policy-${field.key}`}
										type="number"
										min={field.key === 'default_watermark_lag_seconds' ? 0 : 1}
										required
										value={policyDraft[field.key]}
										onChange={(e) => {
											setPolicySaved(false);
											setPolicyDraft({ ...policyDraft, [field.key]: e.target.value });
										}}
										className={`${INPUT_CLASS} font-mono`}
									/>
								</div>
							))}
						</div>
						<div className="flex items-center justify-between gap-3">
							<label htmlFor="ingestion-policy-scheduler" className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
								<input
									id="ingestion-policy-scheduler"
									type="checkbox"
									checked={policyDraft.scheduler_enabled}
									onChange={(e) => {
										setPolicySaved(false);
										setPolicyDraft({ ...policyDraft, scheduler_enabled: e.target.checked });
									}}
									className="rounded border-dark-600 bg-dark-950 text-brand-500"
								/>
								Bật scheduler nạp tự động
							</label>
							<div className="flex items-center gap-3">
								{policySaved && (
									<span role="status" className="text-xs text-emerald-400 inline-flex items-center gap-1">
										<CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
										Đã lưu chính sách
									</span>
								)}
								<button
									type="submit"
									disabled={admin.isUpdatingPolicy}
									className="px-3.5 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-white text-xs font-medium inline-flex items-center gap-1.5"
								>
									<Save className="w-3.5 h-3.5" aria-hidden="true" />
									Lưu chính sách
								</button>
							</div>
						</div>
					</>
				)}
			</form>

			{/* Connections */}
			<div className="bg-dark-900 border border-dark-700/80 rounded-xl p-4 space-y-4">
				<div className="flex items-center justify-between gap-3">
					<div>
						<h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
							<Plug className="w-4 h-4 text-brand-400" aria-hidden="true" />
							Kết nối nguồn dữ liệu
						</h2>
						<p className="text-xs text-slate-400 mt-0.5">
							Secret được mã hóa khi lưu và không bao giờ hiển thị lại. Để trống ô secret khi sửa để giữ nguyên secret hiện tại.
						</p>
					</div>
					{!showForm && (
						<button
							type="button"
							onClick={openCreate}
							className="px-3.5 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-medium inline-flex items-center gap-1.5"
						>
							<Plus className="w-3.5 h-3.5" aria-hidden="true" />
							Thêm kết nối
						</button>
					)}
				</div>

				{showForm && (
					<form onSubmit={handleSubmitConnection} className="rounded-lg border border-dark-700 bg-dark-950/50 p-4 space-y-3" aria-label="Biểu mẫu kết nối nguồn dữ liệu">
						<div className="grid grid-cols-1 md:grid-cols-2 gap-3">
							<div>
								<label htmlFor="conn-name" className={LABEL_CLASS}>Tên kết nối</label>
								<input id="conn-name" type="text" required value={draft.name} onChange={(e) => patchDraft({ name: e.target.value })} placeholder="vd: Core Banking (read replica)" className={INPUT_CLASS} />
							</div>
							<div>
								<label htmlFor="conn-type" className={LABEL_CLASS}>Loại nguồn</label>
								<select
									id="conn-type"
									value={draft.connectorType}
									disabled={Boolean(editing)}
									onChange={(e) => patchDraft({ connectorType: e.target.value as ConnectorType })}
									className={INPUT_CLASS}
								>
									<option value="sql_database">Banking SQL DB</option>
									<option value="external_s3">External S3</option>
								</select>
							</div>
						</div>

						{isSql ? (
							<div className="grid grid-cols-1 md:grid-cols-4 gap-3">
								<div>
									<label htmlFor="conn-dialect" className={LABEL_CLASS}>Dialect</label>
									<select id="conn-dialect" value={draft.dialect} onChange={(e) => patchDraft({ dialect: e.target.value })} className={INPUT_CLASS}>
										<option value="postgresql">postgresql</option>
										<option value="sqlite">sqlite</option>
									</select>
								</div>
								{!isSqlite && (
									<>
										<div>
											<label htmlFor="conn-host" className={LABEL_CLASS}>Host</label>
											<input id="conn-host" type="text" required value={draft.host} onChange={(e) => patchDraft({ host: e.target.value })} className={`${INPUT_CLASS} font-mono`} />
										</div>
										<div>
											<label htmlFor="conn-port" className={LABEL_CLASS}>Port</label>
											<input id="conn-port" type="number" min={1} value={draft.port} onChange={(e) => patchDraft({ port: e.target.value })} className={`${INPUT_CLASS} font-mono`} />
										</div>
										<div>
											<label htmlFor="conn-ssl" className={LABEL_CLASS}>SSL mode</label>
											<select id="conn-ssl" value={draft.sslMode} onChange={(e) => patchDraft({ sslMode: e.target.value })} className={INPUT_CLASS}>
												<option value="require">require</option>
												<option value="verify-full">verify-full</option>
												<option value="disable">disable</option>
											</select>
										</div>
									</>
								)}
								<div>
									<label htmlFor="conn-database" className={LABEL_CLASS}>{isSqlite ? 'Đường dẫn tệp SQLite' : 'Database'}</label>
									<input id="conn-database" type="text" required value={draft.database} onChange={(e) => patchDraft({ database: e.target.value })} className={`${INPUT_CLASS} font-mono`} />
								</div>
								{!isSqlite && (
									<div>
										<label htmlFor="conn-username" className={LABEL_CLASS}>Tên đăng nhập</label>
										<input id="conn-username" type="text" value={draft.username} onChange={(e) => patchDraft({ username: e.target.value })} autoComplete="off" className={`${INPUT_CLASS} font-mono`} />
									</div>
								)}
								<div>
									<label htmlFor="conn-schema" className={LABEL_CLASS}>Schema (tùy chọn)</label>
									<input id="conn-schema" type="text" value={draft.schemaName} onChange={(e) => patchDraft({ schemaName: e.target.value })} className={`${INPUT_CLASS} font-mono`} />
								</div>
								<div className="md:col-span-2">
									<label htmlFor="conn-tables" className={LABEL_CLASS}>Bảng được phép kéo (phân tách bằng dấu phẩy)</label>
									<input id="conn-tables" type="text" required value={draft.allowedTables} onChange={(e) => patchDraft({ allowedTables: e.target.value })} placeholder="vd: transactions, accounts" className={`${INPUT_CLASS} font-mono`} />
								</div>
							</div>
						) : (
							<div className="grid grid-cols-1 md:grid-cols-3 gap-3">
								<div>
									<label htmlFor="conn-bucket" className={LABEL_CLASS}>Bucket</label>
									<input id="conn-bucket" type="text" required value={draft.bucket} onChange={(e) => patchDraft({ bucket: e.target.value })} className={`${INPUT_CLASS} font-mono`} />
								</div>
								<div>
									<label htmlFor="conn-prefix" className={LABEL_CLASS}>Tiền tố được phép (allowed_prefix)</label>
									<input id="conn-prefix" type="text" required value={draft.allowedPrefix} onChange={(e) => patchDraft({ allowedPrefix: e.target.value })} placeholder="vd: exports/transactions/" className={`${INPUT_CLASS} font-mono`} />
								</div>
								<div>
									<label htmlFor="conn-region" className={LABEL_CLASS}>Region (tùy chọn)</label>
									<input id="conn-region" type="text" value={draft.region} onChange={(e) => patchDraft({ region: e.target.value })} className={`${INPUT_CLASS} font-mono`} />
								</div>
								<div className="md:col-span-2">
									<label htmlFor="conn-endpoint" className={LABEL_CLASS}>Endpoint URL (tùy chọn, cho S3-compatible)</label>
									<input id="conn-endpoint" type="text" value={draft.endpointUrl} onChange={(e) => patchDraft({ endpointUrl: e.target.value })} placeholder="https://s3.example.com" className={`${INPUT_CLASS} font-mono`} />
								</div>
								<div>
									<label htmlFor="conn-access-key" className={LABEL_CLASS}>Access key</label>
									<input id="conn-access-key" type="text" value={draft.accessKey} onChange={(e) => patchDraft({ accessKey: e.target.value })} autoComplete="off" className={`${INPUT_CLASS} font-mono`} />
								</div>
								<label htmlFor="conn-path-style" className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
									<input id="conn-path-style" type="checkbox" checked={draft.pathStyle} onChange={(e) => patchDraft({ pathStyle: e.target.checked })} className="rounded border-dark-600 bg-dark-950 text-brand-500" />
									Path-style addressing
								</label>
							</div>
						)}

						{!isSqlite && (
							<div className="max-w-sm">
								<label htmlFor="conn-secret" className={`${LABEL_CLASS} flex items-center gap-1.5`}>
									<KeyRound className="w-3 h-3" aria-hidden="true" />
									{isSql ? 'Mật khẩu' : 'Secret key'} (chỉ ghi, không hiển thị lại)
								</label>
								<input
									id="conn-secret"
									type="password"
									autoComplete="new-password"
									value={draft.secret}
									onChange={(e) => patchDraft({ secret: e.target.value })}
									placeholder={editing?.has_secret ? 'Để trống để giữ nguyên secret hiện tại' : 'Nhập secret'}
									className={`${INPUT_CLASS} font-mono`}
								/>
							</div>
						)}

						<div className="flex items-center justify-end gap-2">
							<button type="button" onClick={closeForm} className="px-3 py-2 rounded-lg text-xs text-slate-400 hover:text-slate-200 hover:bg-dark-800 inline-flex items-center gap-1.5">
								<X className="w-3.5 h-3.5" aria-hidden="true" />
								Hủy
							</button>
							<button
								type="submit"
								disabled={admin.isCreatingConnection || admin.isUpdatingConnection}
								className="px-3.5 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-white text-xs font-medium inline-flex items-center gap-1.5"
							>
								<Save className="w-3.5 h-3.5" aria-hidden="true" />
								{editing ? 'Lưu thay đổi' : 'Tạo kết nối'}
							</button>
						</div>
					</form>
				)}

				<div className="rounded-lg border border-dark-700/80 overflow-x-auto">
					{admin.isConnectionsLoading ? (
						<div className="p-4 text-xs text-slate-400">Đang tải danh sách kết nối...</div>
					) : admin.connections.length === 0 ? (
						<div className="p-4 text-xs text-slate-400">Chưa có kết nối nguồn dữ liệu nào.</div>
					) : (
						<table className="w-full text-left text-xs">
							<caption className="sr-only">Danh sách kết nối nguồn dữ liệu</caption>
							<thead className="bg-dark-800/70 text-slate-400 border-b border-dark-700">
								<tr>
									<th scope="col" className="px-4 py-3">Tên kết nối</th>
									<th scope="col" className="px-4 py-3">Loại</th>
									<th scope="col" className="px-4 py-3">Secret</th>
									<th scope="col" className="px-4 py-3">Trạng thái</th>
									<th scope="col" className="px-4 py-3 text-right">Thao tác</th>
								</tr>
							</thead>
							<tbody className="divide-y divide-dark-800">
								{admin.connections.map((conn) => {
									const result = testResults[conn.connection_id];
									const isTesting = admin.isTestingConnection && admin.testingConnectionId === conn.connection_id;
									return (
										<tr key={conn.connection_id} className="hover:bg-dark-800/40 align-top">
											<td className="px-4 py-3">
												<div className="font-semibold text-slate-100">{conn.name}</div>
												{result && (
													<div
														role="status"
														className={`mt-1 inline-flex items-center gap-1 text-[11px] ${result.ok ? 'text-emerald-400' : 'text-rose-400'}`}
													>
														{result.ok ? <CheckCircle2 className="w-3 h-3" aria-hidden="true" /> : <XCircle className="w-3 h-3" aria-hidden="true" />}
														<span>
															{result.ok ? 'Kết nối thành công' : 'Kết nối thất bại'}
															{result.latency_ms != null ? ` (${result.latency_ms} ms)` : ''}
															{!result.ok && result.message ? `: ${result.message}` : ''}
														</span>
													</div>
												)}
											</td>
											<td className="px-4 py-3 text-slate-300">{CONNECTOR_LABEL[conn.connector_type] ?? conn.connector_type}</td>
											<td className="px-4 py-3">
												<span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] ${conn.has_secret ? 'bg-emerald-500/15 text-emerald-300' : 'bg-dark-800 text-slate-400'}`}>
													<KeyRound className="w-3 h-3" aria-hidden="true" />
													{conn.has_secret ? 'Đã lưu secret' : 'Chưa có secret'}
												</span>
											</td>
											<td className="px-4 py-3">
												<span className={`inline-flex items-center px-2 py-0.5 rounded-full text-[11px] ${conn.is_active ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-300'}`}>
													{conn.is_active ? 'Đang hoạt động' : 'Đã vô hiệu hóa'}
												</span>
											</td>
											<td className="px-4 py-3">
												<div className="flex items-center justify-end gap-1.5 flex-wrap">
													<button
														type="button"
														onClick={() => void handleTest(conn)}
														disabled={isTesting}
														className="px-2.5 py-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-slate-200 disabled:opacity-50 inline-flex items-center gap-1.5"
													>
														{isTesting ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : <Plug className="w-3.5 h-3.5" aria-hidden="true" />}
														Kiểm tra kết nối
													</button>
													<button type="button" onClick={() => openEdit(conn)} aria-label={`Sửa kết nối ${conn.name}`} className="p-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-slate-300">
														<Edit3 className="w-3.5 h-3.5" aria-hidden="true" />
													</button>
													<button type="button" onClick={() => void handleToggleActive(conn)} className="px-2.5 py-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-slate-300">
														{conn.is_active ? 'Vô hiệu hóa' : 'Kích hoạt'}
													</button>
													<button type="button" onClick={() => void handleDelete(conn)} disabled={admin.isDeletingConnection} aria-label={`Xóa kết nối ${conn.name}`} className="p-1.5 rounded-lg bg-rose-500/15 hover:bg-rose-500/25 text-rose-300 disabled:opacity-50">
														<Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
													</button>
												</div>
											</td>
										</tr>
									);
								})}
							</tbody>
						</table>
					)}
				</div>
			</div>
		</div>
	);
}
