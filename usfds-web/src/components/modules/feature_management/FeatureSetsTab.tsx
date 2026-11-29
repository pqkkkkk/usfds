import { useMemo, useState } from 'react';
import { Archive, ArchiveRestore, Layers, Plus } from 'lucide-react';
import { ArchiveConfirmModal } from '../../common/ArchiveConfirmModal';
import type {
	CreateFeatureSetRequest,
	FeatureResponse,
	FeatureSetResponse,
} from '@/types/feature';

interface FeatureSetsTabProps {
	projectId: string;
	featureSets: FeatureSetResponse[];
	features: FeatureResponse[];
	isLoading: boolean;
	hasNextPage?: boolean;
	isFetchingNextPage?: boolean;
	onLoadMore?: () => void;
	hasMoreFeatures?: boolean;
	isFetchingMoreFeatures?: boolean;
	onLoadMoreFeatures?: () => void;
	includeArchived?: boolean;
	onIncludeArchivedChange?: (val: boolean) => void;
	canCreate: boolean;
	canArchiveSet: (fs: FeatureSetResponse) => boolean;
	onCreateSet: (payload: CreateFeatureSetRequest) => Promise<void>;
	onArchiveSet: (featureSetId: string) => Promise<void>;
	onUnarchiveSet: (featureSetId: string) => Promise<void>;
}

export function FeatureSetsTab({
	projectId,
	featureSets,
	features,
	isLoading,
	hasNextPage = false,
	isFetchingNextPage = false,
	onLoadMore,
	hasMoreFeatures = false,
	isFetchingMoreFeatures = false,
	onLoadMoreFeatures,
	includeArchived = false,
	onIncludeArchivedChange,
	canCreate,
	canArchiveSet,
	onCreateSet,
	onArchiveSet,
	onUnarchiveSet,
}: FeatureSetsTabProps) {
	const [showCreateForm, setShowCreateForm] = useState(false);
	const [setKey, setSetKey] = useState('');
	const [name, setName] = useState('');
	const [domainTag, setDomainTag] = useState('CUSTOM');
	const [description, setDescription] = useState('');
	const [selectedFeatureIds, setSelectedFeatureIds] = useState<string[]>([]);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);
	const [archivingSet, setArchivingSet] = useState<FeatureSetResponse | null>(null);
	const [isArchiving, setIsArchiving] = useState(false);

	const featureById = useMemo(() => {
		const map = new Map<string, FeatureResponse>();
		for (const f of features) {
			map.set(f.feature_id, f);
		}
		return map;
	}, [features]);

	const selectableFeatures = useMemo(
		() => features.filter((f) => f.status !== 'ARCHIVED'),
		[features]
	);

	const toggleFeatureId = (featureId: string) => {
		setSelectedFeatureIds((prev) =>
			prev.includes(featureId) ? prev.filter((id) => id !== featureId) : [...prev, featureId]
		);
	};

	const handleSubmit = async (e: React.FormEvent) => {
		e.preventDefault();
		setErrorMsg(null);
		if (!setKey.trim() || !name.trim()) {
			setErrorMsg('Vui lòng nhập mã gói và tên gói đặc trưng.');
			return;
		}
		try {
			await onCreateSet({
				project_id: projectId,
				set_key: setKey.trim(),
				name: name.trim(),
				domain_tag: domainTag.trim() || 'CUSTOM',
				description: description.trim() || null,
				feature_ids: selectedFeatureIds,
			});
			setSetKey('');
			setName('');
			setDescription('');
			setSelectedFeatureIds([]);
			setShowCreateForm(false);
		} catch (err) {
			setErrorMsg(err instanceof Error ? err.message : 'Không thể tạo gói đặc trưng.');
		}
	};

	return (
		<div className="space-y-4">
			<div className="flex items-center justify-between">
				<div>
					<h3 className="text-sm font-semibold text-slate-100">
						Gói đặc trưng theo miền nghiệp vụ (Feature Sets)
					</h3>
					<p className="text-xs text-slate-400">
						Gồm 5 gói chuẩn hệ thống và các gói tùy chỉnh cho dự án hiện tại.
					</p>
				</div>
				<div className="flex items-center gap-2.5">
					{onIncludeArchivedChange && (
						<label className="inline-flex items-center gap-2 px-2.5 py-1.5 rounded-lg bg-dark-900 border border-dark-800 text-xs text-slate-300 cursor-pointer select-none">
							<input
								type="checkbox"
								checked={includeArchived}
								onChange={(e) => onIncludeArchivedChange(e.target.checked)}
								className="rounded border-dark-700 text-amber-500 focus:ring-amber-500"
							/>
							<span>Hiển thị đã lưu trữ</span>
						</label>
					)}
					{canCreate && (
						<button
							type="button"
							onClick={() => setShowCreateForm((v) => !v)}
							className="px-3 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 text-xs font-medium text-white inline-flex items-center gap-1.5 transition"
						>
							<Plus className="w-3.5 h-3.5" />
							<span>{showCreateForm ? 'Đóng biểu mẫu' : 'Tạo gói đặc trưng'}</span>
						</button>
					)}
				</div>
			</div>

			{errorMsg && (
				<div
					role="alert"
					className="flex items-center justify-between gap-2 text-xs text-rose-300 bg-rose-500/10 border border-rose-500/30 rounded-lg p-2.5"
				>
					<span>{errorMsg}</span>
					<button
						type="button"
						onClick={() => setErrorMsg(null)}
						className="text-[11px] text-rose-300 hover:text-slate-100 underline shrink-0"
					>
						Đóng
					</button>
				</div>
			)}

			{showCreateForm && canCreate && (
				<form
					onSubmit={(e) => void handleSubmit(e)}
					className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-3"
				>
					<div className="grid grid-cols-1 md:grid-cols-3 gap-3">
						<div>
							<label className="block text-xs text-slate-300 mb-1">Mã gói (set_key)</label>
							<input
								type="text"
								value={setKey}
								onChange={(e) => setSetKey(e.target.value)}
								placeholder="vd: pkg_custom_v1"
								className="w-full bg-dark-950 border border-dark-700 rounded-lg px-3 py-1.5 text-xs font-mono text-slate-100"
							/>
						</div>
						<div>
							<label className="block text-xs text-slate-300 mb-1">Tên gói</label>
							<input
								type="text"
								value={name}
								onChange={(e) => setName(e.target.value)}
								placeholder="Gói đặc trưng dự án"
								className="w-full bg-dark-950 border border-dark-700 rounded-lg px-3 py-1.5 text-xs text-slate-100"
							/>
						</div>
						<div>
							<label className="block text-xs text-slate-300 mb-1">Thẻ domain</label>
							<input
								type="text"
								value={domainTag}
								onChange={(e) => setDomainTag(e.target.value)}
								className="w-full bg-dark-950 border border-dark-700 rounded-lg px-3 py-1.5 text-xs font-mono text-slate-100"
							/>
						</div>
						{hasMoreFeatures && onLoadMoreFeatures && (
							<div className="mt-1.5 flex justify-end">
								<button
									type="button"
									disabled={isFetchingMoreFeatures}
									onClick={onLoadMoreFeatures}
									className="px-3 py-1 rounded bg-dark-800 hover:bg-dark-700 border border-dark-700 text-[11px] text-slate-300 disabled:opacity-50"
								>
									{isFetchingMoreFeatures ? 'Đang tải...' : 'Tải thêm đặc trưng'}
								</button>
							</div>
						)}
					</div>

					<div>
						<label className="block text-xs text-slate-300 mb-1">
							Chọn đặc trưng trong gói ({selectedFeatureIds.length} đã chọn)
						</label>
						<div className="max-h-40 overflow-y-auto bg-dark-950 border border-dark-800 rounded-lg p-2 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-1.5">
							{selectableFeatures.map((f) => (
								<label
									key={f.feature_id}
									className="flex items-center gap-2 px-2 py-1 rounded hover:bg-dark-900 text-xs text-slate-300 cursor-pointer"
								>
									<input
										type="checkbox"
										checked={selectedFeatureIds.includes(f.feature_id)}
										onChange={() => toggleFeatureId(f.feature_id)}
									/>
									<span className="font-mono truncate">{f.feature_key}</span>
								</label>
							))}
						</div>
						{hasMoreFeatures && onLoadMoreFeatures && (
							<div className="mt-1.5 flex justify-end">
								<button
									type="button"
									disabled={isFetchingMoreFeatures}
									onClick={onLoadMoreFeatures}
									className="px-3 py-1 rounded bg-dark-800 hover:bg-dark-700 border border-dark-700 text-[11px] text-slate-300 disabled:opacity-50"
								>
									{isFetchingMoreFeatures ? 'Đang tải...' : 'Tải thêm đặc trưng'}
								</button>
							</div>
						)}
					</div>

					<div className="flex justify-end">
						<button
							type="submit"
							className="px-4 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 text-xs font-semibold text-white"
						>
							Lưu gói đặc trưng
						</button>
					</div>
				</form>
			)}

			{isLoading ? (
				<div className="p-8 text-center text-xs text-slate-400 bg-dark-900 border border-dark-800 rounded-xl">
					Đang tải danh sách gói đặc trưng...
				</div>
			) : (
				<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
					{featureSets.map((fs) => (
						<div
							key={fs.feature_set_id}
							className="bg-dark-900 border border-dark-800 rounded-xl p-4 space-y-3"
						>
							<div className="flex items-start justify-between gap-2">
								<div>
									<div className="flex items-center gap-2">
										<Layers className="w-4 h-4 text-brand-400" />
										<span className="font-mono text-xs font-semibold text-slate-100">
											{fs.set_key}
										</span>
										<span className="px-1.5 py-0.5 rounded text-[10px] bg-dark-950 border border-dark-700 text-slate-300 font-mono">
											{fs.domain_tag}
										</span>
										<span
											className={`px-1.5 py-0.5 rounded text-[10px] border ${
												fs.is_builtin
													? 'bg-slate-800 text-slate-300 border-slate-700'
													: 'bg-brand-500/10 text-brand-300 border-brand-500/30'
											}`}
										>
											{fs.is_builtin ? 'Built-in' : 'Custom'}
										</span>
										{fs.status === 'ARCHIVED' && (
											<span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] bg-amber-500/15 text-amber-300 border border-amber-500/30">
												<Archive className="w-3 h-3" />
												<span>Đã lưu trữ</span>
											</span>
										)}
									</div>
									<h4 className="text-sm font-medium text-slate-200 mt-1">{fs.name}</h4>
								</div>
								{!fs.is_builtin && canArchiveSet(fs) && (
									fs.status === 'ARCHIVED' ? (
										<button
											type="button"
											onClick={async () => {
												setErrorMsg(null);
												try {
													await onUnarchiveSet(fs.feature_set_id);
												} catch (err) {
													setErrorMsg(err instanceof Error ? err.message : 'Khôi phục gói đặc trưng thất bại.');
												}
											}}
											className="p-1.5 rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-300 border border-emerald-500/30"
											title="Khôi phục gói đặc trưng"
										>
											<ArchiveRestore className="w-3.5 h-3.5" />
										</button>
									) : (
										<button
											type="button"
											onClick={() => {
												setErrorMsg(null);
												setArchivingSet(fs);
											}}
											className="p-1.5 rounded-lg bg-amber-500/10 hover:bg-amber-500/20 text-amber-300 border border-amber-500/30"
											title="Lưu trữ gói đặc trưng"
										>
											<Archive className="w-3.5 h-3.5" />
										</button>
									)
								)}
							</div>

							{fs.description && (
								<p className="text-xs text-slate-400">{fs.description}</p>
							)}

							<div className="flex flex-wrap gap-1.5 pt-1">
								{fs.feature_ids.map((fid) => {
									const f = featureById.get(fid);
									return (
										<span
											key={fid}
											className="px-2 py-0.5 rounded bg-dark-950 border border-dark-800 font-mono text-[11px] text-slate-300"
										>
											{f ? f.feature_key : fid}
										</span>
									);
								})}
							</div>
						</div>
					))}
				</div>
			)}
			{!isLoading && hasNextPage && onLoadMore && (
				<div className="flex justify-center pt-1">
					<button
						type="button"
						disabled={isFetchingNextPage}
						onClick={onLoadMore}
						className="px-4 py-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-xs text-slate-200 font-medium disabled:opacity-50"
					>
						{isFetchingNextPage ? 'Đang tải...' : 'Tải thêm'}
					</button>
				</div>
			)}

			<ArchiveConfirmModal
				isOpen={Boolean(archivingSet)}
				title="Lưu trữ gói đặc trưng"
				description={
					archivingSet
						? `Bạn có chắc muốn lưu trữ gói đặc trưng "${archivingSet.name}" (${archivingSet.set_key})? Gói sẽ chuyển sang trạng thái Đã lưu trữ và có thể khôi phục sau.`
						: ''
				}
				isSubmitting={isArchiving}
				onConfirm={async () => {
					if (!archivingSet) return;
					setIsArchiving(true);
					setErrorMsg(null);
					try {
						await onArchiveSet(archivingSet.feature_set_id);
						setArchivingSet(null);
					} catch (err) {
						setErrorMsg(err instanceof Error ? err.message : 'Lưu trữ gói đặc trưng thất bại.');
						setArchivingSet(null);
					} finally {
						setIsArchiving(false);
					}
				}}
				onCancel={() => setArchivingSet(null)}
			/>
		</div>
	);
}
