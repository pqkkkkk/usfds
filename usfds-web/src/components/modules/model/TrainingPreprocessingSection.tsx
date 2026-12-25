import React, { useMemo, useState } from 'react';
import { CheckSquare, ChevronRight, Lock, RotateCcw, Search, Square } from 'lucide-react';
import type {
	ArtifactColumnInfo,
	TrainingCapabilities,
	TrainingPreprocessingConfig,
} from '../../../types/model';

export const DEFAULT_TRAINING_PREPROCESSING_CONFIG: TrainingPreprocessingConfig = {
	imputation: {
		numeric_strategy: 'median',
		numeric_fill_value: 0,
		categorical_strategy: 'most_frequent',
		categorical_fill_value: 'missing',
	},
	outlier_clipping: {
		enabled: false,
		lower_percentile: 0.01,
		upper_percentile: 0.99,
	},
	scaler: 'standard',
	categorical_encoder: 'one_hot',
	max_categories: 32,
	dim_reduction: {
		method: 'none',
		n_components: 10,
		k_features: 15,
	},
	resampling: {
		method: 'none',
		sampling_strategy: 'auto',
		random_state: 42,
	},
	validation: {
		val_ratio: 0.0,
		early_stopping_patience: null,
	},
};

export function mergePreprocessingConfig(
	base?: Partial<TrainingPreprocessingConfig> | null
): TrainingPreprocessingConfig {
	const d = DEFAULT_TRAINING_PREPROCESSING_CONFIG;
	return {
		imputation: {
			...d.imputation,
			...(base?.imputation || {}),
		},
		outlier_clipping: {
			...d.outlier_clipping,
			...(base?.outlier_clipping || {}),
		},
		scaler: base?.scaler ?? d.scaler,
		categorical_encoder: base?.categorical_encoder ?? d.categorical_encoder,
		max_categories: base?.max_categories ?? d.max_categories,
		dim_reduction: {
			...d.dim_reduction,
			...(base?.dim_reduction || {}),
		},
		resampling: {
			...d.resampling,
			...(base?.resampling || {}),
		},
		validation: {
			...d.validation,
			...(base?.validation || {}),
		},
	};
}

export interface TrainingPreprocessingSectionProps {
	config: TrainingPreprocessingConfig;
	onChange: (next: TrainingPreprocessingConfig) => void;
	onResetDefault: () => void;
	capabilities?: TrainingCapabilities | null;
	columns: ArtifactColumnInfo[];
	nonMlColumns: string[];
	isLoadingColumns: boolean;
	columnsError: string | null;
	selectedFeatures: string[] | null;
	onChangeSelectedFeatures: (next: string[] | null) => void;
	section?: 'all' | 'preprocessing' | 'features';
}

const V_COLUMN_RE = /^V\d+$/i;

function getColumnGroup(col: ArtifactColumnInfo): 'numeric' | 'categorical' | 'datetime' | 'v_cols' | 'other' {
	if (V_COLUMN_RE.test(col.name)) {
		return 'v_cols';
	}
	const lt = col.logical_type.toLowerCase();
	if (lt.includes('num') || lt.includes('int') || lt.includes('float') || lt.includes('double')) {
		return 'numeric';
	}
	if (lt.includes('cat') || lt.includes('str') || lt.includes('bool') || lt.includes('char')) {
		return 'categorical';
	}
	if (lt.includes('date') || lt.includes('time')) {
		return 'datetime';
	}
	return 'other';
}

export const TrainingPreprocessingSection: React.FC<TrainingPreprocessingSectionProps> = ({
	config,
	onChange,
	onResetDefault,
	capabilities,
	columns,
	nonMlColumns,
	isLoadingColumns,
	columnsError,
	selectedFeatures,
	onChangeSelectedFeatures,
	section = 'all',
}) => {
	const [featureSearch, setFeatureSearch] = useState<string>('');
	const [groupFilter, setGroupFilter] = useState<'all' | 'numeric' | 'categorical' | 'datetime' | 'v_cols'>('all');

	const supportsBuiltin = capabilities?.supports_builtin_preprocessing ?? true;
	const supportsResampling = capabilities?.supports_resampling ?? true;
	const supportsEarlyStopping = capabilities?.supports_early_stopping ?? false;
	const resamplingDisabledReason =
		capabilities?.resampling_disabled_reason ||
		'Không hỗ trợ resampling cho mô hình chuỗi hoặc đồ thị.';

	const selectableColumns = useMemo(
		() => columns.filter((col) => col.is_selectable && !col.is_non_ml),
		[columns]
	);

	const vColumns = useMemo(
		() => selectableColumns.filter((col) => V_COLUMN_RE.test(col.name)),
		[selectableColumns]
	);
	const hasManyVCols = vColumns.length >= 10;

	const groupChips = useMemo(() => {
		const counts = { numeric: 0, categorical: 0, datetime: 0, v_cols: 0 };
		selectableColumns.forEach((col) => {
			const g = getColumnGroup(col);
			if (g === 'numeric' || g === 'categorical' || g === 'datetime' || g === 'v_cols') {
				counts[g] += 1;
			}
		});
		const items: Array<{ id: 'all' | 'numeric' | 'categorical' | 'datetime' | 'v_cols'; label: string; count: number }> = [
			{ id: 'all', label: 'Tất cả', count: selectableColumns.length },
		];
		if (counts.numeric > 0) {
			items.push({ id: 'numeric', label: 'Số', count: counts.numeric });
		}
		if (counts.categorical > 0) {
			items.push({ id: 'categorical', label: 'Phân loại', count: counts.categorical });
		}
		if (counts.datetime > 0) {
			items.push({ id: 'datetime', label: 'Thời gian', count: counts.datetime });
		}
		if (hasManyVCols) {
			items.push({ id: 'v_cols', label: 'Nhóm cột V', count: counts.v_cols });
		}
		return items;
	}, [selectableColumns, hasManyVCols]);

	const filteredSelectableColumns = useMemo(() => {
		const q = featureSearch.trim().toLowerCase();
		return selectableColumns.filter((col) => {
			if (groupFilter !== 'all' && getColumnGroup(col) !== groupFilter) {
				return false;
			}
			if (!q) {
				return true;
			}
			return (
				col.name.toLowerCase().includes(q) || col.logical_type.toLowerCase().includes(q)
			);
		});
	}, [selectableColumns, featureSearch, groupFilter]);

	const activeFeatureSet = useMemo(() => {
		if (selectedFeatures === null) {
			return new Set(selectableColumns.map((c) => c.name));
		}
		return new Set(selectedFeatures);
	}, [selectedFeatures, selectableColumns]);

	const handleToggleFeature = (featureName: string) => {
		const next = new Set(activeFeatureSet);
		if (next.has(featureName)) {
			next.delete(featureName);
		} else {
			next.add(featureName);
		}
		if (selectableColumns.length > 0 && next.size === selectableColumns.length) {
			onChangeSelectedFeatures(null);
			return;
		}
		onChangeSelectedFeatures(Array.from(next));
	};

	const handleDropVColumns = () => {
		const vSet = new Set(vColumns.map((c) => c.name));
		const next = selectableColumns
			.map((c) => c.name)
			.filter((name) => activeFeatureSet.has(name) && !vSet.has(name));
		onChangeSelectedFeatures(next);
	};

	const dimMethod = config.dim_reduction.method;
	const showPcaInput = dimMethod === 'pca';
	const showKFeaturesInput =
		dimMethod === 'select_k_best_mi' ||
		dimMethod === 'select_k_best_f2' ||
		dimMethod === 'rfe';

	const showPreproc = section === 'all' || section === 'preprocessing';
	const showFeatures = section === 'all' || section === 'features';

	return (
		<div className="space-y-4">
			{showPreproc && (
				<div className="space-y-3">
					<div className="flex flex-wrap items-center justify-between gap-2">
						<span className="text-xs font-medium text-slate-400">
							Thiết lập chuẩn hóa, mã hóa và cân bằng lớp cho lượt chạy này.
						</span>
						<button
							type="button"
							onClick={onResetDefault}
							className="px-2.5 py-1 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-200 transition flex items-center gap-1 cursor-pointer"
						>
							<RotateCcw className="w-3.5 h-3.5" />
							<span>Mặc định theo mô hình</span>
						</button>
					</div>

					{!supportsBuiltin && (
						<p className="text-xs text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-lg px-3 py-2">
							Plugin tùy chỉnh tự quản lý tiền xử lý bên trong mã nguồn; các bước dưới đây đang tạm khóa.
						</p>
					)}

					<div className="divide-y divide-dark-800">
						{/* Row 1: Imputation & Outlier Clipping */}
						<div className="py-3.5 first:pt-0 space-y-2.5">
							<div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
								<div className="min-w-0">
									<div className="text-sm font-medium text-slate-100">
										Xử lý giá trị thiếu &amp; ngoại lai
									</div>
									<div className="text-xs text-slate-400">
										Điền thiếu cho cột số, cột phân loại và cắt ngoại lai tùy chọn.
									</div>
								</div>
								<div className="flex flex-wrap items-center gap-2.5 shrink-0">
									<div className="flex items-center gap-1.5">
										<label htmlFor="preproc-num-impute" className="text-xs text-slate-400 sr-only">
											Điền thiếu (Số)
										</label>
										<select
											id="preproc-num-impute"
											disabled={!supportsBuiltin}
											value={config.imputation.numeric_strategy}
											onChange={(e) =>
												onChange({
													...config,
													imputation: {
														...config.imputation,
														numeric_strategy: e.target.value as 'median' | 'mean' | 'constant',
													},
												})
											}
											className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
										>
											<option value="median">Số: Trung vị (Median)</option>
											<option value="mean">Số: Trung bình (Mean)</option>
											<option value="constant">Số: Hằng số</option>
										</select>
									</div>
									<div className="flex items-center gap-1.5">
										<label htmlFor="preproc-cat-impute" className="text-xs text-slate-400 sr-only">
											Điền thiếu (Phân loại)
										</label>
										<select
											id="preproc-cat-impute"
											disabled={!supportsBuiltin}
											value={config.imputation.categorical_strategy}
											onChange={(e) =>
												onChange({
													...config,
													imputation: {
														...config.imputation,
														categorical_strategy: e.target.value as 'most_frequent' | 'constant',
													},
												})
											}
											className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
										>
											<option value="most_frequent">Phân loại: Phổ biến nhất</option>
											<option value="constant">Phân loại: Hằng số</option>
										</select>
									</div>
								</div>
							</div>

							<div className="flex flex-wrap items-center gap-4 pl-0 sm:pl-1">
								<label className="inline-flex items-center gap-2 text-xs text-slate-200 cursor-pointer">
									<input
										type="checkbox"
										disabled={!supportsBuiltin}
										checked={config.outlier_clipping.enabled}
										onChange={(e) =>
											onChange({
												...config,
												outlier_clipping: {
													...config.outlier_clipping,
													enabled: e.target.checked,
												},
											})
										}
										className="rounded border-dark-700 bg-dark-950 text-brand-500 focus:ring-brand-500"
									/>
									<span>Cắt ngoại lai theo phân vị</span>
								</label>
								{config.outlier_clipping.enabled && (
									<div className="flex items-center gap-2 text-xs">
										<label htmlFor="preproc-clip-low" className="text-slate-400">
											Dưới
										</label>
										<input
											id="preproc-clip-low"
											type="number"
											step="0.01"
											min={0}
											max={0.49}
											disabled={!supportsBuiltin}
											value={config.outlier_clipping.lower_percentile}
											onChange={(e) =>
												onChange({
													...config,
													outlier_clipping: {
														...config.outlier_clipping,
														lower_percentile: Number.isNaN(parseFloat(e.target.value))
															? 0.01
															: parseFloat(e.target.value),
													},
												})
											}
											className="w-20 px-2 py-1 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100"
										/>
										<label htmlFor="preproc-clip-high" className="text-slate-400">
											Trên
										</label>
										<input
											id="preproc-clip-high"
											type="number"
											step="0.01"
											min={0.51}
											max={1}
											disabled={!supportsBuiltin}
											value={config.outlier_clipping.upper_percentile}
											onChange={(e) =>
												onChange({
													...config,
													outlier_clipping: {
														...config.outlier_clipping,
														upper_percentile: Number.isNaN(parseFloat(e.target.value))
															? 0.99
															: parseFloat(e.target.value),
													},
												})
											}
											className="w-20 px-2 py-1 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100"
										/>
									</div>
								)}
							</div>
						</div>

						{/* Row 2: Scaler */}
						<div className="py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
							<div className="min-w-0">
								<label htmlFor="preproc-scaler" className="text-sm font-medium text-slate-100 block">
									Chuẩn hóa số
								</label>
								<div className="text-xs text-slate-400">
									Đồng nhất biên độ các đặc trưng số trước khi huấn luyện.
								</div>
							</div>
							<select
								id="preproc-scaler"
								disabled={!supportsBuiltin}
								value={config.scaler}
								onChange={(e) => onChange({ ...config, scaler: e.target.value })}
								className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none shrink-0"
							>
								<option value="none">Không áp dụng</option>
								<option value="standard">StandardScaler</option>
								<option value="minmax">MinMaxScaler</option>
								<option value="robust">RobustScaler</option>
								<option value="log1p">Signed Log1p</option>
							</select>
						</div>

						{/* Row 3: Encoder */}
						<div className="py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
							<div className="min-w-0">
								<label htmlFor="preproc-encoder" className="text-sm font-medium text-slate-100 block">
									Mã hóa phân loại
								</label>
								<div className="text-xs text-slate-400">
									Giới hạn số nhãn giúp tránh phình số chiều khi gặp cột đa giá trị.
								</div>
							</div>
							<div className="flex flex-wrap items-center gap-2 shrink-0">
								<select
									id="preproc-encoder"
									disabled={!supportsBuiltin}
									value={config.categorical_encoder}
									onChange={(e) =>
										onChange({ ...config, categorical_encoder: e.target.value })
									}
									className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
								>
									<option value="one_hot">One-Hot Encoding</option>
									<option value="ordinal">Ordinal Encoding</option>
									<option value="binary">Binary Encoding</option>
								</select>
								{config.categorical_encoder === 'one_hot' && (
									<div className="flex items-center gap-1.5 text-xs">
										<label htmlFor="preproc-max-categories" className="text-slate-400">
											Tối đa
										</label>
										<input
											id="preproc-max-categories"
											type="number"
											min={2}
											max={4096}
											disabled={!supportsBuiltin}
											value={config.max_categories}
											onChange={(e) =>
												onChange({
													...config,
													max_categories: Math.max(
														2,
														parseInt(e.target.value || '32', 10) || 32
													),
												})
											}
											className="w-20 px-2 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100 disabled:opacity-50"
										/>
									</div>
								)}
							</div>
						</div>

						{/* Row 4: Dim Reduction */}
						<div className="py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
							<div className="min-w-0">
								<label htmlFor="preproc-dim-reduction" className="text-sm font-medium text-slate-100 block">
									Giảm chiều dữ liệu
								</label>
								<div className="text-xs text-slate-400">
									Nén hoặc chọn lọc đặc trưng tự động khi bảng có nhiều cột.
								</div>
							</div>
							<div className="flex items-center gap-2 shrink-0">
								<select
									id="preproc-dim-reduction"
									disabled={!supportsBuiltin}
									value={config.dim_reduction.method}
									onChange={(e) =>
										onChange({
											...config,
											dim_reduction: {
												...config.dim_reduction,
												method: e.target.value,
											},
										})
									}
									className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
								>
									<option value="none">Không áp dụng</option>
									<option value="pca">PCA</option>
									<option value="select_k_best_mi">SelectKBest (MI)</option>
									<option value="select_k_best_f2">SelectKBest (ANOVA F)</option>
									<option value="rfe">RFE</option>
								</select>
								{showPcaInput && (
									<div className="flex items-center gap-1.5 text-xs">
										<label htmlFor="preproc-pca-components" className="sr-only">
											Số thành phần PCA
										</label>
										<input
											id="preproc-pca-components"
											type="number"
											min={1}
											disabled={!supportsBuiltin}
											value={config.dim_reduction.n_components}
											onChange={(e) =>
												onChange({
													...config,
													dim_reduction: {
														...config.dim_reduction,
														n_components: Math.max(
															1,
															parseInt(e.target.value || '10', 10) || 10
														),
													},
												})
											}
											className="w-20 px-2 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100"
										/>
									</div>
								)}
								{showKFeaturesInput && (
									<div className="flex items-center gap-1.5 text-xs">
										<label htmlFor="preproc-k-features" className="sr-only">
											Số đặc trưng giữ lại
										</label>
										<input
											id="preproc-k-features"
											type="number"
											min={1}
											disabled={!supportsBuiltin}
											value={config.dim_reduction.k_features}
											onChange={(e) =>
												onChange({
													...config,
													dim_reduction: {
														...config.dim_reduction,
														k_features: Math.max(
															1,
															parseInt(e.target.value || '15', 10) || 15
														),
													},
												})
											}
											className="w-20 px-2 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100"
										/>
									</div>
								)}
							</div>
						</div>

						{/* Row 5: Resampling */}
						<div className="py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
							<div className="min-w-0">
								<div className="flex items-center gap-2">
									<label htmlFor="preproc-resampling" className="text-sm font-medium text-slate-100">
										Cân bằng lớp dữ liệu
									</label>
									{!supportsResampling && (
										<span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 text-[11px] font-medium">
											<Lock className="w-3 h-3" />
											<span>Khóa</span>
										</span>
									)}
								</div>
								<div className="text-xs text-slate-400">
									{supportsResampling
										? 'Chỉ áp dụng trên tập huấn luyện sau khi tách thời gian.'
										: resamplingDisabledReason}
								</div>
							</div>
							<select
								id="preproc-resampling"
								disabled={!supportsBuiltin || !supportsResampling}
								value={supportsResampling ? config.resampling.method : 'none'}
								onChange={(e) =>
									onChange({
										...config,
										resampling: {
											...config.resampling,
											method: e.target.value,
										},
									})
								}
								className="px-2.5 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 disabled:cursor-not-allowed focus:border-brand-500 focus:outline-none shrink-0"
							>
								<option value="none">Không áp dụng</option>
								<option value="smote">SMOTE</option>
								<option value="adasyn">ADASYN</option>
								<option value="random_undersampling">Under-sampling</option>
								<option value="tomek_links">Tomek Links</option>
								<option value="smote_tomek">SMOTE + Tomek Links</option>
								<option value="smote_enn">SMOTE + ENN</option>
							</select>
						</div>

						{/* Row 6: Temporal Validation & Early Stopping */}
						{supportsEarlyStopping && (
							<div className="py-3.5 last:pb-0 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
								<div className="min-w-0">
									<div className="text-sm font-medium text-slate-100">
										Tập kiểm định &amp; Dừng sớm
									</div>
									<div className="text-xs text-slate-400">
										Tách phần đuôi thời gian của tập huấn luyện để tránh học quá mức.
									</div>
								</div>
								<div className="flex flex-wrap items-center gap-3 shrink-0 text-xs">
									<label className="flex items-center gap-1.5">
										<span className="text-slate-400">Tỷ lệ</span>
										<input
											id="preproc-val-ratio"
											type="number"
											step="0.05"
											min={0}
											max={0.4}
											disabled={!supportsBuiltin}
											value={config.validation.val_ratio}
											onChange={(e) => {
												const v = parseFloat(e.target.value);
												const safeVal = Number.isNaN(v) ? 0 : Math.max(0, Math.min(0.4, v));
												onChange({
													...config,
													validation: {
														...config.validation,
														val_ratio: safeVal,
													},
												});
											}}
											className="w-20 px-2 py-1.5 bg-dark-950 border border-dark-700 rounded-lg font-mono tabular-nums text-slate-100 disabled:opacity-50"
										/>
									</label>
									<label className="flex items-center gap-1.5">
										<span className="text-slate-400">Patience</span>
										<input
											id="preproc-patience"
											type="number"
											min={1}
											max={200}
											disabled={!supportsBuiltin || config.validation.val_ratio <= 0}
											placeholder="VD: 10"
											value={config.validation.early_stopping_patience ?? ''}
											onChange={(e) => {
												const raw = e.target.value.trim();
												onChange({
													...config,
													validation: {
														...config.validation,
														early_stopping_patience: raw
															? Math.max(1, parseInt(raw, 10) || 1)
															: null,
													},
												});
											}}
											className="w-20 px-2 py-1.5 bg-dark-950 border border-dark-700 rounded-lg font-mono tabular-nums text-slate-100 disabled:opacity-50"
										/>
									</label>
								</div>
							</div>
						)}
					</div>
				</div>
			)}

			{showFeatures && (
				<div className="space-y-3">
					<div className="flex flex-wrap items-center justify-between gap-2">
						<div className="relative flex-1 min-w-[200px] max-w-sm">
							<Search className="w-3.5 h-3.5 text-slate-500 absolute left-2.5 top-1/2 -translate-y-1/2" />
							<input
								type="search"
								value={featureSearch}
								onChange={(e) => setFeatureSearch(e.target.value)}
								placeholder="Tìm theo tên cột hoặc kiểu dữ liệu..."
								aria-label="Tìm đặc trưng"
								className="w-full pl-8 pr-3 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
							/>
						</div>
						<div className="flex flex-wrap items-center gap-1.5">
							<button
								type="button"
								disabled={selectableColumns.length === 0}
								onClick={() => onChangeSelectedFeatures(null)}
								className="px-2.5 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-200 disabled:opacity-40 flex items-center gap-1 cursor-pointer"
							>
								<CheckSquare className="w-3.5 h-3.5 text-emerald-400" />
								<span>Chọn tất cả</span>
							</button>
							{hasManyVCols && (
								<button
									type="button"
									onClick={handleDropVColumns}
									className="px-2.5 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-200 cursor-pointer"
								>
									Bỏ nhóm cột V
								</button>
							)}
							<button
								type="button"
								disabled={selectableColumns.length === 0}
								onClick={() => onChangeSelectedFeatures([])}
								className="px-2.5 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-200 disabled:opacity-40 flex items-center gap-1 cursor-pointer"
							>
								<Square className="w-3.5 h-3.5 text-slate-400" />
								<span>Bỏ chọn hết</span>
							</button>
						</div>
					</div>

					{groupChips.length > 1 && (
						<div className="flex flex-wrap gap-1.5">
							{groupChips.map((chip) => {
								const active = groupFilter === chip.id;
								return (
									<button
										key={chip.id}
										type="button"
										onClick={() => setGroupFilter(chip.id)}
										className={`px-2.5 py-1 rounded-md border text-xs font-medium transition cursor-pointer ${
											active
												? 'bg-brand-600 border-brand-600 text-white'
												: 'bg-dark-850 border-dark-700 text-slate-300 hover:border-brand-500/40'
										}`}
									>
										{chip.label} ({chip.count})
									</button>
								);
							})}
						</div>
					)}

					{isLoadingColumns ? (
						<div className="text-xs text-slate-400 py-4 text-center">
							Đang tải danh sách đặc trưng...
						</div>
					) : columnsError ? (
						<div className="text-xs text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-lg p-3">
							Không tải được danh sách cột: {columnsError}. Hệ thống sẽ dùng toàn bộ đặc trưng hợp lệ mặc định.
						</div>
					) : selectableColumns.length === 0 ? (
						<div className="text-xs text-slate-400 py-4 text-center">
							Chưa có thông tin cột đặc trưng.
						</div>
					) : filteredSelectableColumns.length === 0 ? (
						<div className="text-xs text-slate-400 py-4 text-center bg-dark-950 rounded-lg border border-dark-800">
							Không tìm thấy đặc trưng phù hợp.
						</div>
					) : (
						<div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2 max-h-72 overflow-y-auto p-2.5 rounded-lg bg-dark-950 border border-dark-800">
							{filteredSelectableColumns.map((col) => {
								const checked = activeFeatureSet.has(col.name);
								return (
									<label
										key={col.name}
										className={`px-2.5 py-2 rounded-lg border text-xs flex items-center justify-between gap-2 cursor-pointer transition ${
											checked
												? 'bg-brand-500/10 border-brand-500/40 text-slate-100'
												: 'bg-dark-900 border-dark-800 text-slate-400 hover:border-dark-700'
										}`}
									>
										<div className="flex items-center gap-2 min-w-0">
											<input
												type="checkbox"
												checked={checked}
												onChange={() => handleToggleFeature(col.name)}
												className="rounded border-dark-700 bg-dark-950 text-brand-500 shrink-0"
											/>
											<span className="font-mono truncate" title={col.name}>
												{col.name}
											</span>
										</div>
										<span className="text-[11px] font-mono text-slate-500 shrink-0">
											{col.logical_type}
										</span>
									</label>
								);
							})}
						</div>
					)}

					{nonMlColumns.length > 0 && (
						<details className="group rounded-lg border border-dark-800 bg-dark-950 px-3 py-2 text-xs">
							<summary className="list-none cursor-pointer flex items-center justify-between text-slate-300 font-medium select-none">
								<span>{nonMlColumns.length} cột định danh / nhãn tự động loại trừ</span>
								<ChevronRight className="w-4 h-4 text-slate-400 transition-transform group-open:rotate-90" />
							</summary>
							<div className="pt-2 mt-2 border-t border-dark-800 flex flex-wrap gap-1.5 font-mono">
								{nonMlColumns.map((col) => (
									<span
										key={col}
										className="px-2 py-0.5 rounded bg-dark-850 border border-dark-700 text-slate-300"
									>
										{col}
									</span>
								))}
							</div>
						</details>
					)}
				</div>
			)}
		</div>
	);
};
