import { useMemo, useState } from 'react';
import { Code2, Database, Layers } from 'lucide-react';
import { PageHeader } from '../../layout/PageHeader';
import {
	useActorContext,
	useDatasetDetail,
	useDatasetList,
	useDebounce,
	useFeatureCatalog,
	useFeatureCompatibility,
	useFeatureMutations,
	useFeatureSets,
	useProject,
} from '@/hooks';
import type { FeatureMegafamily, FeatureResponse } from '@/types/feature';
import { FeatureBuilderTab } from './FeatureBuilderTab';
import { FeatureCatalogTab } from './FeatureCatalogTab';
import { FeatureSetsTab } from './FeatureSetsTab';

type ActiveTab = 'catalog' | 'builder' | 'sets';

export function FeatureManagementModule() {
	const { currentProjectId } = useProject();
	const { features: actorFeatures, canAccessRecord } = useActorContext(currentProjectId);

	const canCreate = actorFeatures.createFeature?.allowed ?? false;
	const [activeTab, setActiveTab] = useState<ActiveTab>('catalog');
	const [editingFeature, setEditingFeature] = useState<FeatureResponse | null>(null);
	const [selectedDatasetId, setSelectedDatasetId] = useState<string>('');
	const [selectedArtifactId, setSelectedArtifactId] = useState<string>('');
	const [catalogSearch, setCatalogSearch] = useState<string>('');
	const [catalogMegafamily, setCatalogMegafamily] = useState<'ALL' | FeatureMegafamily>('ALL');
	const [catalogOrigin, setCatalogOrigin] = useState<'ALL' | 'BUILTIN' | 'CUSTOM'>('ALL');
	const [includeArchivedFeatures, setIncludeArchivedFeatures] = useState<boolean>(false);
	const [includeArchivedSets, setIncludeArchivedSets] = useState<boolean>(false);
	const debouncedCatalogSearch = useDebounce(catalogSearch, 200);

	const { datasets } = useDatasetList(currentProjectId || undefined);
	const { datasetDetail } = useDatasetDetail(
		selectedDatasetId || undefined,
		currentProjectId || undefined
	);

	const mappedArtifacts = useMemo(() => {
		const list = datasetDetail?.artifacts || [];
		return list.filter(
			(a) =>
				a.pipeline_stage === 'MAPPED' ||
				a.pipeline_stage === 'FEATURE_ENGINEERED' ||
				a.pipeline_stage === 'PRE_PROCESSED'
		);
	}, [datasetDetail]);

	const effectiveArtifactId =
		selectedArtifactId || (mappedArtifacts.length > 0 ? mappedArtifacts[0].artifact_id : undefined);

	const {
		data: featureCatalog = [],
		isLoading: isLoadingFeatures,
		hasNextPage: hasMoreFeatures,
		isFetchingNextPage: isFetchingMoreFeatures,
		fetchNextPage: fetchNextFeaturesPage,
	} = useFeatureCatalog(currentProjectId, {
		include_builtin: true,
		include_archived: includeArchivedFeatures || undefined,
		megafamily: catalogMegafamily === 'ALL' ? undefined : catalogMegafamily,
		origin: catalogOrigin === 'ALL' ? undefined : catalogOrigin,
		search: debouncedCatalogSearch.trim() || undefined,
		limit: 20,
	});
	const { data: compatibilityReport } = useFeatureCompatibility(
		currentProjectId,
		selectedDatasetId || undefined,
		effectiveArtifactId
	);
	const {
		data: featureSets = [],
		isLoading: isLoadingSets,
		hasNextPage: hasMoreSets,
		isFetchingNextPage: isFetchingMoreSets,
		fetchNextPage: fetchNextSetsPage,
	} = useFeatureSets(currentProjectId, {
		include_builtin: true,
		include_archived: includeArchivedSets || undefined,
		limit: 20,
	});

	const {
		createFeature,
		updateFeature,
		archiveFeature,
		unarchiveFeature,
		cloneFeature,
		previewFeature,
		createFeatureSet,
		archiveFeatureSet,
		unarchiveFeatureSet,
	} = useFeatureMutations(currentProjectId);

	const handleClone = async (feature: FeatureResponse) => {
		const cloned = await cloneFeature.mutateAsync({
			featureId: feature.feature_id,
			payload: {
				new_feature_key: `${feature.feature_key}_copy`,
				new_display_name: `${feature.display_name} (Bản sao)`,
			},
		});
		setEditingFeature(cloned);
		setActiveTab('builder');
	};

	const handleEdit = (feature: FeatureResponse) => {
		setEditingFeature(feature);
		setActiveTab('builder');
	};

	return (
		<div className="flex-1 min-h-0 flex flex-col overflow-hidden bg-dark-950 text-slate-100">
			<PageHeader
				title="Quản lý đặc trưng"
				subtitle="Kho đặc trưng 2-Tier (DuckDB SQL + Python AST động), kiểm tra độ tương thích theo lược đồ và gói đặc trưng theo domain."
				breadcrumbs={[{ label: 'Quản lý đặc trưng' }]}
				actions={
					<div className="flex flex-wrap items-center gap-2">
						<select
							value={selectedDatasetId}
							onChange={(e) => {
								setSelectedDatasetId(e.target.value);
								setSelectedArtifactId('');
							}}
							aria-label="Chọn tập dữ liệu kiểm tra tương thích"
							className="bg-dark-900 border border-dark-700 rounded-lg px-3 py-1.5 text-xs text-slate-200 focus:border-brand-500 focus-ring"
						>
							<option value="">Schema chuẩn dự án</option>
							{datasets.map((ds) => (
								<option key={ds.dataset_id} value={ds.dataset_id}>
									{ds.display_name || ds.dataset_name}
								</option>
							))}
						</select>

						{mappedArtifacts.length > 0 && (
							<select
								value={effectiveArtifactId || ''}
								onChange={(e) => setSelectedArtifactId(e.target.value)}
								aria-label="Chọn artifact chạy Preview"
								className="bg-dark-900 border border-dark-700 rounded-lg px-3 py-1.5 text-xs font-mono text-slate-200 focus:border-brand-500 focus-ring"
							>
								{mappedArtifacts.map((art) => (
									<option key={art.artifact_id} value={art.artifact_id}>
										{art.pipeline_stage} • {art.artifact_id.slice(0, 8)} ({art.row_count ?? 0} dòng)
									</option>
								))}
							</select>
						)}
					</div>
				}
			/>

			<div className="flex-1 min-h-0 overflow-y-auto p-6 space-y-5">
			<div className="flex flex-wrap items-center justify-between gap-3">
				<nav aria-label="Thẻ quản lý đặc trưng" className="inline-flex items-center gap-1 bg-dark-900 border border-dark-800 rounded-xl p-1">
					<button
						type="button"
						aria-pressed={activeTab === 'catalog'}
						onClick={() => setActiveTab('catalog')}
						className={`px-3 py-1.5 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 transition focus-ring ${
							activeTab === 'catalog'
								? 'bg-brand-600 text-white'
								: 'text-slate-400 hover:text-slate-200'
						}`}
					>
						<Database className="w-3.5 h-3.5" aria-hidden="true" />
						<span>Danh mục đặc trưng</span>
					</button>

					{canCreate && (
						<button
							type="button"
							aria-pressed={activeTab === 'builder'}
							onClick={() => setActiveTab('builder')}
							className={`px-3 py-1.5 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 transition focus-ring ${
								activeTab === 'builder'
									? 'bg-brand-600 text-white'
									: 'text-slate-400 hover:text-slate-200'
							}`}
						>
							<Code2 className="w-3.5 h-3.5" aria-hidden="true" />
							<span>Trình tạo đặc trưng</span>
						</button>
					)}

					<button
						type="button"
						aria-pressed={activeTab === 'sets'}
						onClick={() => setActiveTab('sets')}
						className={`px-3 py-1.5 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 transition focus-ring ${
							activeTab === 'sets'
								? 'bg-brand-600 text-white'
								: 'text-slate-400 hover:text-slate-200'
						}`}
					>
						<Layers className="w-3.5 h-3.5" aria-hidden="true" />
						<span>Gói đặc trưng</span>
					</button>
				</nav>

				{compatibilityReport && (
					<div className="text-xs text-slate-400 font-mono">
						Khả dụng: <span className="text-emerald-400">{compatibilityReport.available_count}</span> •{' '}
						Thiếu điều kiện:{' '}
						<span className="text-amber-300">{compatibilityReport.unavailable_count}</span>
					</div>
				)}
			</div>

			{activeTab === 'catalog' && (
				<FeatureCatalogTab
					features={featureCatalog}
					compatibilityItems={compatibilityReport?.items || []}
					isLoading={isLoadingFeatures}
					search={catalogSearch}
					onSearchChange={setCatalogSearch}
					megafamily={catalogMegafamily}
					onMegafamilyChange={setCatalogMegafamily}
					originFilter={catalogOrigin}
					onOriginFilterChange={setCatalogOrigin}
					includeArchived={includeArchivedFeatures}
					onIncludeArchivedChange={setIncludeArchivedFeatures}
					hasNextPage={hasMoreFeatures}
					isFetchingNextPage={isFetchingMoreFeatures}
					onLoadMore={() => void fetchNextFeaturesPage()}
					canCreate={canCreate}
					canUpdateFeature={(f) => canAccessRecord('updateFeature', f.user_id)}
					canArchiveFeature={(f) => canAccessRecord('archiveFeature', f.user_id)}
					previewArtifactId={effectiveArtifactId}
					onClone={handleClone}
					onEdit={handleEdit}
					onArchive={async (f) => {
						await archiveFeature.mutateAsync(f.feature_id);
					}}
					onUnarchive={async (f) => {
						await unarchiveFeature.mutateAsync(f.feature_id);
					}}
					onPreview={async (f) => {
						if (!currentProjectId || !effectiveArtifactId) return null;
						return await previewFeature.mutateAsync({
							project_id: currentProjectId,
							artifact_id: effectiveArtifactId,
							feature_id: f.feature_id,
						});
					}}
				/>
			)}

			{activeTab === 'builder' && canCreate && currentProjectId && (
				<FeatureBuilderTab
					projectId={currentProjectId}
					editingFeature={editingFeature}
					previewArtifactId={effectiveArtifactId}
					isSaving={createFeature.isPending || updateFeature.isPending}
					isPreviewing={previewFeature.isPending}
					onCancelEdit={() => setEditingFeature(null)}
					onCreate={async (payload) => {
						await createFeature.mutateAsync(payload);
					}}
					onUpdate={async (featureId, payload) => {
						await updateFeature.mutateAsync({ featureId, payload });
						setEditingFeature(null);
					}}
					onPreviewSpec={async (spec) => {
						if (!currentProjectId || !effectiveArtifactId) return null;
						return await previewFeature.mutateAsync({
							project_id: currentProjectId,
							artifact_id: effectiveArtifactId,
							feature_spec: spec,
						});
					}}
				/>
			)}

			{activeTab === 'sets' && currentProjectId && (
				<FeatureSetsTab
					projectId={currentProjectId}
					featureSets={featureSets}
					features={featureCatalog}
					isLoading={isLoadingSets}
					hasNextPage={hasMoreSets}
					isFetchingNextPage={isFetchingMoreSets}
					onLoadMore={() => void fetchNextSetsPage()}
					hasMoreFeatures={hasMoreFeatures}
					isFetchingMoreFeatures={isFetchingMoreFeatures}
					onLoadMoreFeatures={() => void fetchNextFeaturesPage()}
					includeArchived={includeArchivedSets}
					onIncludeArchivedChange={setIncludeArchivedSets}
					canCreate={canCreate}
					canArchiveSet={(fs) => canAccessRecord('archiveFeature', fs.user_id)}
					onCreateSet={async (payload) => {
						await createFeatureSet.mutateAsync(payload);
					}}
					onArchiveSet={async (featureSetId) => {
						await archiveFeatureSet.mutateAsync(featureSetId);
					}}
					onUnarchiveSet={async (featureSetId) => {
						await unarchiveFeatureSet.mutateAsync(featureSetId);
					}}
				/>
			)}
			</div>
		</div>
	);
}
