import { useState } from 'react';
import { CalendarClock, History, KeyRound } from 'lucide-react';
import { useActorContext } from '@/hooks/useActorContext';
import { IngestionRunsPanel } from './IngestionRunsPanel';
import { IngestionSchedulesPanel } from './IngestionSchedulesPanel';
import { PushApiKeysPanel } from './PushApiKeysPanel';

type OperationsTab = 'runs' | 'schedules' | 'keys';

const TABS: Array<{ id: OperationsTab; label: string; icon: typeof History }> = [
	{ id: 'runs', label: 'Lịch sử nạp', icon: History },
	{ id: 'schedules', label: 'Lịch tự động', icon: CalendarClock },
	{ id: 'keys', label: 'Push API Keys', icon: KeyRound },
];

interface IngestionOperationsSectionProps {
	projectId?: string;
}

/** Data Management: ingestion runs, Auto-Pull schedules and Push API keys of the active project. */
export function IngestionOperationsSection({ projectId }: IngestionOperationsSectionProps) {
	const { features } = useActorContext(projectId);
	const [tab, setTab] = useState<OperationsTab>('runs');

	if (!projectId) {
		return null;
	}

	return (
		<section aria-label="Nạp dữ liệu tự động" className="space-y-4">
			<div role="tablist" aria-label="Vận hành nạp dữ liệu" className="flex items-center gap-1.5 p-1 rounded-xl bg-dark-900 border border-dark-800 w-fit">
				{TABS.map(({ id, label, icon: Icon }) => (
					<button
						key={id}
						type="button"
						role="tab"
						id={`ingestion-tab-${id}`}
						aria-selected={tab === id}
						aria-controls={`ingestion-panel-${id}`}
						onClick={() => setTab(id)}
						className={`px-3 py-1.5 rounded-lg text-xs font-medium transition inline-flex items-center gap-1.5 ${tab === id ? 'bg-brand-500 text-white font-bold' : 'text-slate-400 hover:text-slate-200'}`}
					>
						<Icon className="w-3.5 h-3.5" aria-hidden="true" />
						{label}
					</button>
				))}
			</div>
			<div role="tabpanel" id={`ingestion-panel-${tab}`} aria-labelledby={`ingestion-tab-${tab}`}>
				{tab === 'runs' && <IngestionRunsPanel projectId={projectId} />}
				{tab === 'schedules' && (
					<IngestionSchedulesPanel
						projectId={projectId}
						canCreate={features.createDataset.allowed}
						canManage={features.updateDataset.allowed}
						canReadPolicy={features.manageSystemMetadata.allowed}
					/>
				)}
				{tab === 'keys' && (
					<PushApiKeysPanel
						projectId={projectId}
						canManage={features.updateProject.allowed}
						canCreate={features.updateProject.allowed && features.createDataset.allowed}
					/>
				)}
			</div>
		</section>
	);
}
