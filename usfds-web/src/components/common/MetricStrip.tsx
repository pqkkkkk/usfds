import type { ReactNode } from 'react';
import { cn } from '../../utils/cn';

export interface MetricStripItem {
	label: string;
	value: ReactNode;
	subtext?: ReactNode;
	valueClassName?: string;
	subtextClassName?: string;
	icon?: ReactNode;
	iconClassName?: string;
	onClick?: () => void;
}

export interface MetricStripProps {
	items: MetricStripItem[];
	'aria-label'?: string;
	className?: string;
}

export function MetricStrip({
	items,
	'aria-label': ariaLabel,
	className,
}: MetricStripProps) {
	const lgColsClass =
		items.length === 2
			? 'lg:grid-cols-2'
			: items.length === 3
				? 'lg:grid-cols-3'
				: 'lg:grid-cols-4';

	return (
		<div
			role="region"
			aria-label={ariaLabel}
			className={cn(
				'grid grid-cols-1 sm:grid-cols-2 rounded-xl bg-dark-900 border border-dark-700/60 divide-y sm:divide-y-0 sm:divide-x divide-dark-800 overflow-hidden',
				lgColsClass,
				className
			)}
		>
			{items.map((item) => {
				const content = (
					<>
						<div className="min-w-0 space-y-1">
							<p className="text-[11px] font-medium uppercase tracking-wider text-slate-400 truncate">
								{item.label}
							</p>
							<p
								className={cn(
									'font-mono text-2xl font-bold tabular-nums text-slate-100',
									item.valueClassName
								)}
							>
								{item.value}
							</p>
							{item.subtext && (
								<p
									className={cn(
										'text-[11px] text-slate-400 truncate',
										item.subtextClassName
									)}
								>
									{item.subtext}
								</p>
							)}
						</div>
						{item.icon && (
							<span
								className={cn(
									'rounded-lg p-2 shrink-0 flex items-center justify-center',
									item.iconClassName || 'bg-dark-800 text-slate-400'
								)}
							>
								{item.icon}
							</span>
						)}
					</>
				);

				if (item.onClick) {
					return (
						<button
							key={item.label}
							type="button"
							onClick={item.onClick}
							className="group flex items-start justify-between gap-3 px-4 py-3.5 text-left hover:bg-dark-850/50 transition-colors cursor-pointer focus-ring"
						>
							{content}
						</button>
					);
				}

				return (
					<div
						key={item.label}
						className="flex items-start justify-between gap-3 px-4 py-3.5"
					>
						{content}
					</div>
				);
			})}
		</div>
	);
}
