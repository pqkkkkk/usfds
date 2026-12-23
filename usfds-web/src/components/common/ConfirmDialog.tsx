import { useEffect, useId } from 'react';
import { AlertTriangle, X } from 'lucide-react';
import { Button } from './Button';

export interface ConfirmDialogProps {
	isOpen: boolean;
	title: string;
	description: string;
	confirmLabel: string;
	cancelLabel?: string;
	variant?: 'danger' | 'warning' | 'primary';
	isSubmitting?: boolean;
	onConfirm: () => void | Promise<void>;
	onCancel: () => void;
}

export function ConfirmDialog({
	isOpen,
	title,
	description,
	confirmLabel,
	cancelLabel = 'Hủy',
	variant = 'danger',
	isSubmitting = false,
	onConfirm,
	onCancel,
}: ConfirmDialogProps) {
	const titleId = useId();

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

	const iconTone =
		variant === 'warning'
			? 'bg-amber-500/15 border-amber-500/30 text-amber-400'
			: variant === 'primary'
				? 'bg-brand-500/15 border-brand-500/30 text-brand-400'
				: 'bg-rose-500/15 border-rose-500/30 text-rose-400';

	const confirmButtonVariant = variant === 'danger' ? 'danger' : 'primary';

	return (
		<div
			className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/75 backdrop-blur-sm animate-fade-in"
			role="dialog"
			aria-modal="true"
			aria-labelledby={titleId}
			onClick={() => {
				if (!isSubmitting) {
					onCancel();
				}
			}}
		>
			<div
				className="w-full max-w-md bg-dark-900 border border-dark-700 rounded-2xl shadow-2xl overflow-hidden flex flex-col animate-zoom-in"
				onClick={(e) => e.stopPropagation()}
			>
				<div className="flex items-start justify-between gap-3 p-5 border-b border-dark-800 bg-dark-950/60">
					<div className="flex items-center gap-3 min-w-0">
						<div className={`w-9 h-9 rounded-xl border flex items-center justify-center shrink-0 ${iconTone}`}>
							<AlertTriangle className="w-4 h-4" aria-hidden="true" />
						</div>
						<h2 id={titleId} className="text-sm font-bold text-slate-100 truncate">
							{title}
						</h2>
					</div>
					<button
						type="button"
						onClick={onCancel}
						disabled={isSubmitting}
						aria-label="Đóng hộp thoại"
						className="p-1.5 rounded-lg text-slate-400 hover:text-slate-200 hover:bg-dark-800 transition disabled:opacity-50 focus-ring shrink-0"
					>
						<X className="w-4 h-4" aria-hidden="true" />
					</button>
				</div>

				<div className="p-5 space-y-4">
					<p className="text-xs text-slate-300 leading-relaxed">{description}</p>
					<div className="flex items-center justify-end gap-2.5 pt-3 border-t border-dark-800">
						<Button
							variant="ghost"
							size="md"
							onClick={onCancel}
							disabled={isSubmitting}
						>
							{cancelLabel}
						</Button>
						<Button
							variant={confirmButtonVariant}
							size="md"
							isLoading={isSubmitting}
							onClick={() => void onConfirm()}
							className={
								variant === 'warning'
									? 'bg-amber-600 hover:bg-amber-500 text-white border border-amber-500/40'
									: undefined
							}
						>
							{confirmLabel}
						</Button>
					</div>
				</div>
			</div>
		</div>
	);
}
