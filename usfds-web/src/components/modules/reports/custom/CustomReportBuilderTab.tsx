import React, { useState } from 'react';
import { Save, SquarePlus } from 'lucide-react';
import { useCustomReports } from '@/hooks';
import type { CustomReportSpec, ReportScopeFilter } from '@/types';
import { CustomReportChart } from './CustomReportChart';
import { CustomReportConfigPanel } from './CustomReportConfigPanel';
import { SavedCustomReportList } from './SavedCustomReportList';

interface CustomReportBuilderTabProps {
	projectId: string;
	scope: ReportScopeFilter;
	canSave: boolean;
}

interface SaveReportFormProps {
	initialName: string;
	spec: CustomReportSpec;
	issue: string | null;
	isSaving: boolean;
	error: string | null;
	isEditing: boolean;
	onSave: (input: { name: string; spec: CustomReportSpec }) => void;
	onNew: () => void;
}

/** Remounted (via `key`) whenever another saved report is opened, so the name always starts from that report. */
const SaveReportForm: React.FC<SaveReportFormProps> = ({ initialName, spec, issue, isSaving, error, isEditing, onSave, onNew }) => {
	const [name, setName] = useState(initialName);
	return (
		<section className="space-y-2 rounded-xl border border-dark-700/80 bg-dark-900 p-3.5" aria-label="Lưu báo cáo">
			<input
				type="text"
				aria-label="Tên báo cáo"
				placeholder="Tên báo cáo"
				maxLength={255}
				value={name}
				onChange={(e) => setName(e.target.value)}
				className="w-full rounded-lg border border-dark-700/80 bg-dark-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-brand-500 focus:outline-none"
			/>
			{error && (
				<p role="alert" className="text-xs text-rose-300">
					{error}
				</p>
			)}
			<div className="flex gap-2">
				<button
					type="button"
					onClick={() => onSave({ name: name.trim(), spec })}
					disabled={!name.trim() || Boolean(issue) || isSaving}
					className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer"
				>
					<Save size={13} aria-hidden="true" />
					Lưu báo cáo
				</button>
				{isEditing && (
					<button
						type="button"
						onClick={onNew}
						className="inline-flex items-center gap-1.5 rounded-lg bg-dark-800 px-3 py-1.5 text-xs text-slate-300 hover:bg-dark-700 cursor-pointer"
					>
						<SquarePlus size={13} aria-hidden="true" />
						Báo cáo mới
					</button>
				)}
			</div>
		</section>
	);
};

export const CustomReportBuilderTab: React.FC<CustomReportBuilderTabProps> = ({ projectId, scope, canSave }) => {
	const builder = useCustomReports(projectId, scope);
	if (builder.isCatalogLoading) {
		return <div className="rounded-xl border border-dark-700/80 bg-dark-900 p-6 text-sm text-slate-300">Đang tải danh mục chỉ số...</div>;
	}
	if (!builder.catalog) {
		return (
			<div role="alert" className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-6 text-sm text-rose-200">
				{builder.catalogError ?? 'Không tải được danh mục chỉ số cho báo cáo tùy chỉnh.'}
			</div>
		);
	}

	return (
		<div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
			<div className="space-y-4 lg:col-span-4">
				<SavedCustomReportList
					reports={builder.savedReports}
					activeReportId={builder.activeReport?.custom_report_id}
					isLoading={builder.isSavedLoading}
					canDelete={canSave}
					isDeleting={builder.isDeleting}
					error={builder.deleteError ?? builder.savedError}
					onOpen={builder.openSavedReport}
					onDelete={(report) => builder.deleteReport(report.custom_report_id)}
				/>
				<CustomReportConfigPanel
					catalog={builder.catalog}
					draft={builder.draft}
					issue={builder.issue}
					isRunning={builder.isRunning}
					onChange={builder.updateDraft}
					onRun={() => builder.runReport()}
				/>
				{canSave && (
					<SaveReportForm
						key={builder.activeReport?.custom_report_id ?? 'new'}
						initialName={builder.activeReport?.name ?? ''}
						spec={builder.draft}
						issue={builder.issue}
						isSaving={builder.isSaving}
						error={builder.saveError}
						isEditing={Boolean(builder.activeReport)}
						onSave={builder.saveReport}
						onNew={builder.startNewReport}
					/>
				)}
			</div>

			<div className="min-w-0 lg:col-span-8">
				<CustomReportChart
					result={builder.result}
					spec={builder.ranSpec}
					isRunning={builder.isRunning}
					error={builder.runError}
				/>
			</div>
		</div>
	);
};
