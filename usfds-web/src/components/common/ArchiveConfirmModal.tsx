import React, { useEffect } from 'react';
import { Archive, Loader2, X } from 'lucide-react';

interface ArchiveConfirmModalProps {
	isOpen: boolean;
	title: string;
	description: string;
	confirmLabel?: string;
	cancelLabel?: string;
	isSubmitting?: boolean;
	onConfirm: () => void | Promise<void>;
	onCancel: () => void;
}

export const ArchiveConfirmModal: React.FC<ArchiveConfirmModalProps> = ({
	isOpen,
	title,
	description,
	confirmLabel = 'Xác nhận lưu trữ',
	cancelLabel = 'Hủy',
	isSubmitting = false,
	onConfirm,
	onCancel,
}) => {
	useEffect(() => {
		if (!isOpen) {
			return;
		}
		const handleKeyDown = (event: KeyboardEvent) => {
			if (event.key === 'Escape' && !isSubmitting) {
				onCancel();
			}
		};
		window.addEventListener('keydown', handleKeyDown);
		return () => window.removeEventListener('keydown', handleKeyDown);
	}, [isOpen, isSubmitting, onCancel]);

	if (!isOpen) {
		return null;
	}

	return (
		<div
			className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-sm"
			role="dialog"
			aria-modal="true"
			aria-labelledby="archive-confirm-modal-title"
		>
			<div className="w-full max-w-md bg-dark-900 border border-dark-700 rounded-2xl shadow-2xl overflow-hidden flex flex-col">
				<div className="flex items-start justify-between p-5 border-b border-dark-800 bg-dark-950/60">
					<div className="flex items-center gap-3">
						<div className="w-9 h-9 rounded-xl bg-amber-500/15 border border-amber-500/30 flex items-center justify-center text-amber-400">
							<Archive className="w-4 h-4" />
						</div>
						<h2 id="archive-confirm-modal-title" className="text-sm font-bold text-slate-100">
							{title}
						</h2>
					</div>
					<button
						type="button"
						onClick={onCancel}
						disabled={isSubmitting}
						aria-label="Đóng hộp thoại"
						className="p-1.5 rounded-lg text-slate-400 hover:text-slate-200 hover:bg-dark-800 transition disabled:opacity-50"
					>
						<X className="w-4 h-4" />
					</button>
				</div>

				<div className="p-5 space-y-4">
					<p className="text-xs text-slate-300 leading-relaxed">{description}</p>
					<div className="flex items-center justify-end gap-2.5 pt-3 border-t border-dark-800">
						<button
							type="button"
							onClick={onCancel}
							disabled={isSubmitting}
							className="px-4 py-2 rounded-xl text-xs font-medium text-slate-400 hover:text-slate-200 hover:bg-dark-800 transition disabled:opacity-50"
						>
							{cancelLabel}
						</button>
						<button
							type="button"
							onClick={() => void onConfirm()}
							disabled={isSubmitting}
							className="px-4 py-2 rounded-xl bg-amber-600 hover:bg-amber-500 disabled:opacity-50 text-white text-xs font-semibold transition inline-flex items-center gap-2"
						>
							{isSubmitting ? (
								<>
									<Loader2 className="w-3.5 h-3.5 animate-spin" />
									<span>Đang xử lý...</span>
								</>
							) : (
								<>
									<Archive className="w-3.5 h-3.5" />
									<span>{confirmLabel}</span>
								</>
							)}
						</button>
					</div>
				</div>
			</div>
		</div>
	);
};
