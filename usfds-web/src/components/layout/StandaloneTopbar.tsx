import type { ReactNode } from 'react';
import { ArrowLeft, Moon, ShieldAlert, Sun } from 'lucide-react';
import { useTheme } from '@/hooks/useTheme';
import { UserAccountMenu } from './UserAccountMenu';

export interface StandaloneTopbarProps {
	subtitle: string;
	onBack?: () => void;
	backLabel?: string;
	onBrandClick?: () => void;
	rightActions?: ReactNode;
}

export function StandaloneTopbar({
	subtitle,
	onBack,
	backLabel = 'Quay lại',
	onBrandClick,
	rightActions,
}: StandaloneTopbarProps) {
	const { isLight, toggleTheme } = useTheme();

	return (
		<header className="h-[56px] min-h-[56px] bg-dark-900 border-b border-dark-700/80 px-6 flex items-center justify-between gap-4 select-none shrink-0 z-30">
			<div className="flex items-center gap-3 min-w-0">
				{onBack && (
					<button
						type="button"
						onClick={onBack}
						aria-label={backLabel}
						title={backLabel}
						className="p-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-slate-300 hover:text-slate-100 transition focus-ring shrink-0"
					>
						<ArrowLeft className="w-4 h-4" aria-hidden="true" />
					</button>
				)}
				{onBrandClick ? (
					<button
						type="button"
						onClick={onBrandClick}
						className="flex items-center gap-2.5 hover:opacity-90 transition text-left focus-ring rounded-lg shrink-0"
					>
						<div className="w-8 h-8 rounded-lg bg-brand-500/15 border border-brand-500/30 flex items-center justify-center text-brand-400 shadow-glow-blue">
							<ShieldAlert className="w-5 h-5 text-brand-400" aria-hidden="true" />
						</div>
						<span className="font-bold tracking-wider text-sm text-slate-100 font-mono">
							USFDS
						</span>
					</button>
				) : (
					<div className="flex items-center gap-2.5 shrink-0">
						<div className="w-8 h-8 rounded-lg bg-brand-500/15 border border-brand-500/30 flex items-center justify-center text-brand-400 shadow-glow-blue">
							<ShieldAlert className="w-5 h-5 text-brand-400" aria-hidden="true" />
						</div>
						<span className="font-bold tracking-wider text-sm text-slate-100 font-mono">
							USFDS
						</span>
					</div>
				)}
				<span className="text-dark-600 shrink-0" aria-hidden="true">|</span>
				<span className="text-xs font-medium text-slate-400 truncate">
					{subtitle}
				</span>
			</div>

			<div className="flex items-center gap-2.5 shrink-0">
				<button
					type="button"
					onClick={toggleTheme}
					className="p-1.5 rounded-md text-slate-400 hover:text-slate-100 hover:bg-dark-800 transition focus-ring"
					title={isLight ? 'Chuyển sang chế độ tối' : 'Chuyển sang chế độ sáng'}
					aria-label={isLight ? 'Chuyển sang chế độ tối' : 'Chuyển sang chế độ sáng'}
				>
					{isLight ? (
						<Moon className="w-4 h-4" aria-hidden="true" />
					) : (
						<Sun className="w-4 h-4" aria-hidden="true" />
					)}
				</button>
				{rightActions}
				<UserAccountMenu />
			</div>
		</header>
	);
}
