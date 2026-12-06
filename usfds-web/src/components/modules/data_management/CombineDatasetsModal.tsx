import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { AlertTriangle, Layers, Loader2, X } from 'lucide-react';
import { Button } from '@/components/common/Button';
import type { CombineDatasetsRequest, DatasetResponse } from '@/types/dataset';

export interface CombineDatasetsModalProps {
	isOpen: boolean;
	projectId: string;
	selectedDatasets: DatasetResponse[];
	isSubmitting?: boolean;
	onClose: () => void;
	onSubmit: (payload: CombineDatasetsRequest) => Promise<void>;
}

export function CombineDatasetsModal({
	isOpen,
	projectId,
	selectedDatasets,
	isSubmitting = false,
	onClose,
	onSubmit,
}: CombineDatasetsModalProps) {
	const [datasetName, setDatasetName] = useState('');
	const [displayName, setDisplayName] = useState('');
	const [description, setDescription] = useState('');
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	useEffect(() => {
		if (!isOpen) {
			return;
		}
		setDatasetName(`combined_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}`);
		setDisplayName('Tập dữ liệu huấn luyện tổng hợp');
		setDescription('');
		setErrorMsg(null);
	}, [isOpen]);

	useEffect(() => {
		if (!isOpen) {
			return;
		}
		const handleKeyDown = (event: KeyboardEvent) => {
			if (event.key === 'Escape' && !isSubmitting) {
				onClose();
			}
		};
		window.addEventListener('keydown', handleKeyDown);
		return () => window.removeEventListener('keydown', handleKeyDown);
	}, [isOpen, isSubmitting, onClose]);

	if (!isOpen) {
		return null;
	}

	const ineligible = selectedDatasets.filter(
		(d) => (d.training_readiness || 'READY') !== 'READY' || d.status === 'ARCHIVED'
	);

	const handleFormSubmit = async (e: FormEvent) => {
		e.preventDefault();
		setErrorMsg(null);
		if (selectedDatasets.length < 2) {
			setErrorMsg('Vui lòng chọn ít nhất 2 tập dữ liệu để gộp.');
			return;
		}
		if (ineligible.length > 0) {
			setErrorMsg('Chỉ có thể gộp các tập dữ liệu đang hoạt động và đã ở trạng thái Sẵn sàng huấn luyện.');
			return;
		}
		if (!datasetName.trim()) {
			setErrorMsg('Vui lòng nhập mã tên tập dữ liệu mới.');
			return;
		}
		try {
			await onSubmit({
				project_id: projectId,
				dataset_ids: selectedDatasets.map((d) => d.dataset_id),
				dataset_name: datasetName.trim(),
				display_name: displayName.trim() || undefined,
				description: description.trim() || undefined,
			});
		} catch (err) {
			setErrorMsg(err instanceof Error ? err.message : 'Không thể gộp tập dữ liệu');
		}
	};

	return (
		<div
			className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-sm"
			role="dialog"
			aria-modal="true"
			aria-labelledby="combine-datasets-modal-title"
		>
			<div className="w-full max-w-lg bg-dark-900 border border-dark-700 rounded-2xl shadow-2xl overflow-hidden flex flex-col">
				<div className="flex items-start justify-between p-5 border-b border-dark-800 bg-dark-950/60">
					<div className="flex items-center gap-3">
						<div className="w-9 h-9 rounded-xl bg-brand-500/15 border border-brand-500/30 flex items-center justify-center text-brand-400">
							<Layers className="w-4 h-4" aria-hidden="true" />
						</div>
						<div>
							<h2 id="combine-datasets-modal-title" className="text-sm font-bold text-slate-100">
								Gộp tập dữ liệu để tái huấn luyện
							</h2>
							<p className="text-[11px] text-slate-400 mt-0.5">
								Khử trùng theo mã giao dịch (ưu tiên nhãn đã điều tra) và tạo tập TRAINING READY mới.
							</p>
						</div>
					</div>
					<button
						type="button"
						onClick={onClose}
						disabled={isSubmitting}
						aria-label="Đóng hộp thoại gộp dữ liệu"
						className="p-1.5 rounded-lg text-slate-400 hover:text-slate-200 hover:bg-dark-800 transition disabled:opacity-50"
					>
						<X className="w-4 h-4" aria-hidden="true" />
					</button>
				</div>

				<form onSubmit={(e) => void handleFormSubmit(e)} className="p-5 space-y-4">
					{errorMsg && (
						<div
							role="alert"
							className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-center gap-2"
						>
							<AlertTriangle className="w-4 h-4 shrink-0 text-rose-400" aria-hidden="true" />
							<span>{errorMsg}</span>
						</div>
					)}

					<div className="space-y-1.5">
						<div className="text-xs font-medium text-slate-300">
							Tập dữ liệu đầu vào đã chọn ({selectedDatasets.length})
						</div>
						<ul className="max-h-32 overflow-y-auto rounded-lg bg-dark-950 border border-dark-800 p-2.5 space-y-1 text-xs">
							{selectedDatasets.map((ds) => (
								<li key={ds.dataset_id} className="flex items-center justify-between gap-2 text-slate-200">
									<span className="font-mono truncate">{ds.dataset_name}</span>
									<span className="text-[10px] font-mono text-slate-400 shrink-0">
										{(ds.dataset_purpose || 'TRAINING') === 'INFERENCE' ? 'Inference' : 'Huấn luyện'} · {(ds.training_readiness || 'READY') === 'READY' ? 'Sẵn sàng' : 'Chờ nhãn'}
									</span>
								</li>
							))}
						</ul>
					</div>

					<div>
						<label htmlFor="combine-dataset-name" className="block text-xs text-slate-300 mb-1">
							Tên mã tập dữ liệu mới
						</label>
						<input
							id="combine-dataset-name"
							type="text"
							required
							value={datasetName}
							onChange={(e) => setDatasetName(e.target.value)}
							className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none"
						/>
					</div>

					<div>
						<label htmlFor="combine-display-name" className="block text-xs text-slate-300 mb-1">
							Tên hiển thị
						</label>
						<input
							id="combine-display-name"
							type="text"
							value={displayName}
							onChange={(e) => setDisplayName(e.target.value)}
							className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
						/>
					</div>

					<div>
						<label htmlFor="combine-description" className="block text-xs text-slate-300 mb-1">
							Mô tả (tùy chọn)
						</label>
						<input
							id="combine-description"
							type="text"
							value={description}
							onChange={(e) => setDescription(e.target.value)}
							placeholder="Ghi chú phạm vi dữ liệu kết hợp"
							className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
						/>
					</div>

					<div className="flex items-center justify-end gap-2.5 pt-3 border-t border-dark-800">
						<Button type="button" variant="ghost" onClick={onClose} disabled={isSubmitting}>
							Hủy
						</Button>
						<Button
							type="submit"
							isLoading={isSubmitting}
							disabled={selectedDatasets.length < 2 || ineligible.length > 0}
							leftIcon={isSubmitting ? <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> : undefined}
						>
							Gộp thành tập huấn luyện mới
						</Button>
					</div>
				</form>
			</div>
		</div>
	);
}

export default CombineDatasetsModal;
