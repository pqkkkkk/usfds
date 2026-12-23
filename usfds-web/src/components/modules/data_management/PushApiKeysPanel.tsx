import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { AlertTriangle, Check, Copy, KeyRound, Plus, ShieldOff } from 'lucide-react';
import { Badge } from '@/components/common/Badge';
import { useIngestionApiKeys } from '@/hooks/useIngestionApiKeys';
import { formatDate } from '@/utils/formatters';
import type { IngestionApiKeyScope } from '@/types/ingestion';

interface PushApiKeysPanelProps {
	projectId?: string;
	/** `project:update` — the backend requires it to list and revoke Push API keys. */
	canManage: boolean;
	/** Creating a Push API key additionally requires `dataset:create`. */
	canCreate?: boolean;
}

const INPUT_CLASS = 'w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-200';

function buildCurlSample(apiKey: string, projectId: string): string {
	const origin = typeof window !== 'undefined' ? window.location.origin : '';
	return [
		`curl -X POST "${origin}/api/v1/datasets/ingest/push" \\`,
		`  -H "X-API-Key: ${apiKey}" \\`,
		`  -F "project_id=${projectId}" \\`,
		'  -F "file=@transactions.csv"',
	].join('\n');
}

export function PushApiKeysPanel({ projectId, canManage, canCreate = canManage }: PushApiKeysPanelProps) {
	const keys = useIngestionApiKeys(projectId, { enabled: canManage });
	const [name, setName] = useState('');
	const [allowDetection, setAllowDetection] = useState(false);
	const [actionError, setActionError] = useState<string | null>(null);
	const [copied, setCopied] = useState(false);

	useEffect(() => {
		if (!keys.createdKey) return;
		const handleKeyDown = (event: KeyboardEvent) => {
			if (event.key === 'Escape') {
				keys.dismissCreatedKey();
				setCopied(false);
			}
		};
		window.addEventListener('keydown', handleKeyDown);
		return () => window.removeEventListener('keydown', handleKeyDown);
	}, [keys.createdKey, keys.dismissCreatedKey]);

	if (!canManage) {
		return (
			<section aria-label="Push API keys" className="p-6 text-center text-xs text-slate-500 rounded-xl border border-dark-800 bg-dark-900/60">
				Bạn cần quyền cập nhật dự án để quản lý Push API key.
			</section>
		);
	}

	const handleCreate = async (e: FormEvent) => {
		e.preventDefault();
		if (!projectId) {
			return;
		}
		setActionError(null);
		setCopied(false);
		const scopes: IngestionApiKeyScope[] = allowDetection ? ['ingest:push', 'detection:trigger'] : ['ingest:push'];
		try {
			await keys.createApiKey({ project_id: projectId, name: name.trim(), scopes });
			setName('');
			setAllowDetection(false);
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể tạo Push API key');
		}
	};

	const handleRevoke = async (keyId: string) => {
		setActionError(null);
		try {
			await keys.revokeApiKey(keyId);
		} catch (err) {
			setActionError(err instanceof Error ? err.message : 'Không thể thu hồi Push API key');
		}
	};

	const handleCopy = async (value: string) => {
		try {
			await navigator.clipboard.writeText(value);
			setCopied(true);
		} catch {
			setCopied(false);
		}
	};

	const handleDismiss = () => {
		keys.dismissCreatedKey();
		setCopied(false);
	};

	return (
		<section aria-label="Push API keys" className="space-y-3">
			<div>
				<h3 className="text-sm font-semibold text-slate-100">Push API Keys</h3>
				<p className="text-xs text-slate-400 mt-0.5">
					Khóa cho hệ thống ngân hàng chủ động đẩy tệp lô lên dự án này. Khóa chạy dưới quyền của người tạo.
				</p>
			</div>

			{(actionError || keys.isError) && (
				<div role="alert" className="p-3 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
					{actionError || keys.error?.message || 'Không thể tải danh sách Push API key'}
				</div>
			)}

			{canCreate ? (
				<form onSubmit={handleCreate} aria-label="Tạo Push API key" className="rounded-xl border border-dark-700 bg-dark-900 p-4 flex flex-col md:flex-row md:items-end gap-3">
					<div className="flex-1">
						<label htmlFor="api-key-name" className="block text-xs text-slate-400 mb-1">Tên khóa</label>
						<input id="api-key-name" type="text" required value={name} onChange={(e) => setName(e.target.value)} placeholder="vd: Core Banking batch export" className={INPUT_CLASS} />
					</div>
					<label htmlFor="api-key-detection" className="inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer">
						<input id="api-key-detection" type="checkbox" checked={allowDetection} onChange={(e) => setAllowDetection(e.target.checked)} className="rounded border-dark-600 bg-dark-950 text-brand-500" />
						Cho phép kích hoạt phát hiện gian lận
					</label>
					<button type="submit" disabled={keys.isCreating} className="px-3.5 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-white text-xs font-medium inline-flex items-center justify-center gap-1.5">
						<Plus className="w-3.5 h-3.5" aria-hidden="true" />
						Tạo khóa
					</button>
				</form>
			) : (
				<div className="p-3 rounded-lg bg-dark-900 border border-dark-800 text-xs text-slate-400">
					Cần thêm quyền tạo tập dữ liệu (dataset:create) để phát hành Push API key mới.
				</div>
			)}

			<div className="rounded-xl border border-dark-800 overflow-x-auto bg-dark-900/60">
				{keys.isLoading ? (
					<div className="p-4 text-xs text-slate-400">Đang tải danh sách khóa...</div>
				) : keys.apiKeys.length === 0 ? (
					<div className="p-6 text-center text-xs text-slate-500">Chưa có Push API key nào.</div>
				) : (
					<table className="w-full text-left text-xs">
						<caption className="sr-only">Danh sách Push API key</caption>
						<thead className="bg-dark-950 text-[10px] uppercase tracking-wider text-slate-400 font-mono border-b border-dark-800">
							<tr>
								<th scope="col" className="px-4 py-3">Tên khóa</th>
								<th scope="col" className="px-4 py-3">Tiền tố</th>
								<th scope="col" className="px-4 py-3">Quyền</th>
								<th scope="col" className="px-4 py-3">Dùng lần cuối</th>
								<th scope="col" className="px-4 py-3">Trạng thái</th>
								<th scope="col" className="px-4 py-3 text-right">Thao tác</th>
							</tr>
						</thead>
						<tbody className="divide-y divide-dark-850">
							{keys.apiKeys.map((k) => (
								<tr key={k.key_id} className="hover:bg-dark-850/60">
									<td className="px-4 py-3 font-semibold text-slate-100">{k.name}</td>
									<td className="px-4 py-3 font-mono text-slate-300">{k.key_prefix}...</td>
									<td className="px-4 py-3 font-mono text-[11px] text-slate-400">{k.scopes.join(', ')}</td>
									<td className="px-4 py-3 text-slate-400 font-mono whitespace-nowrap">{k.last_used_at ? formatDate(k.last_used_at) : 'Chưa dùng'}</td>
									<td className="px-4 py-3">
										<Badge variant={k.is_active ? 'success' : 'danger'} size="sm">
											{k.is_active ? 'Đang hoạt động' : 'Đã thu hồi'}
										</Badge>
									</td>
									<td className="px-4 py-3 text-right">
										{k.is_active && (
											<button
												type="button"
												onClick={() => void handleRevoke(k.key_id)}
												disabled={keys.isRevoking}
												aria-label={`Thu hồi khóa ${k.name}`}
												className="px-2.5 py-1.5 rounded-lg bg-rose-500/15 hover:bg-rose-500/25 text-rose-300 disabled:opacity-50 inline-flex items-center gap-1.5"
											>
												<ShieldOff className="w-3.5 h-3.5" aria-hidden="true" />
												Thu hồi
											</button>
										)}
									</td>
								</tr>
							))}
						</tbody>
					</table>
				)}
			</div>

			{keys.createdKey && projectId && (
				<div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-sm">
					<div role="dialog" aria-modal="true" aria-labelledby="api-key-created-title" className="w-full max-w-xl bg-dark-900 border border-dark-700 rounded-2xl shadow-2xl p-6 space-y-4">
						<h2 id="api-key-created-title" className="text-base font-bold text-slate-100 flex items-center gap-2">
							<KeyRound className="w-4 h-4 text-brand-400" aria-hidden="true" />
							Push API key đã được tạo
						</h2>
						<div role="alert" className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/30 text-xs text-amber-300 flex items-start gap-2">
							<AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
							<span>Khóa chỉ hiển thị một lần duy nhất. Hãy sao chép và lưu ở nơi an toàn ngay bây giờ; hệ thống không thể hiển thị lại.</span>
						</div>
						<div className="flex items-center gap-2">
							<code data-testid="created-api-key" className="flex-1 px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-emerald-300 break-all">
								{keys.createdKey.api_key}
							</code>
							<button
								type="button"
								onClick={() => void handleCopy(keys.createdKey?.api_key ?? '')}
								className="px-3 py-2 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-slate-200 text-xs inline-flex items-center gap-1.5"
							>
								{copied ? <Check className="w-3.5 h-3.5 text-emerald-400" aria-hidden="true" /> : <Copy className="w-3.5 h-3.5" aria-hidden="true" />}
								{copied ? 'Đã sao chép' : 'Sao chép'}
							</button>
						</div>
						<div>
							<div className="text-xs text-slate-400 mb-1">Lệnh gọi mẫu</div>
							<pre className="p-3 bg-dark-950 border border-dark-700 rounded-lg text-[11px] font-mono text-slate-300 overflow-x-auto whitespace-pre">
								{buildCurlSample(keys.createdKey.api_key, projectId)}
							</pre>
						</div>
						<div className="flex justify-end">
							<button type="button" onClick={handleDismiss} className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-medium">
								Tôi đã lưu khóa
							</button>
						</div>
					</div>
				</div>
			)}
		</section>
	);
}
