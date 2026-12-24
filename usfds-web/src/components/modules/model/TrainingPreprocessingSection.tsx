import React, { useMemo, useState } from 'react';
import {
	AlertTriangle,
	CheckSquare,
	Filter,
	Info,
	Layers,
	Lock,
	RotateCcw,
	Search,
	ShieldCheck,
	Square,
} from 'lucide-react';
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

interface TrainingPreprocessingSectionProps {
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
}) => {
	const [featureSearch, setFeatureSearch] = useState<string>('');

	const supportsBuiltin = capabilities?.supports_builtin_preprocessing ?? true;
	const supportsResampling = capabilities?.supports_resampling ?? true;
	const supportsEarlyStopping = capabilities?.supports_early_stopping ?? false;
	const resamplingDisabledReason =
		capabilities?.resampling_disabled_reason ||
		'Mô hình chuỗi hoặc đồ thị yêu cầu bảo toàn thứ tự thời gian và cấu trúc cạnh nên không hỗ trợ resampling.';

	const selectableColumns = useMemo(
		() => columns.filter((col) => col.is_selectable && !col.is_non_ml),
		[columns]
	);

	const filteredSelectableColumns = useMemo(() => {
		const q = featureSearch.trim().toLowerCase();
		if (!q) {
			return selectableColumns;
		}
		return selectableColumns.filter(
			(col) =>
				col.name.toLowerCase().includes(q) || col.logical_type.toLowerCase().includes(q)
		);
	}, [selectableColumns, featureSearch]);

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

	const dimMethod = config.dim_reduction.method;
	const showPcaInput = dimMethod === 'pca';
	const showKFeaturesInput =
		dimMethod === 'select_k_best_mi' ||
		dimMethod === 'select_k_best_f2' ||
		dimMethod === 'rfe';

	return (
		<div className="space-y-4 pt-3 border-t border-dark-800">
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="flex items-center gap-2">
					<Layers className="w-4 h-4 text-brand-400" />
					<h3 className="text-xs font-bold uppercase tracking-wider text-slate-200">
						Tiền xử lý tích hợp &amp; Ablation đặc trưng
					</h3>
				</div>
				<button
					type="button"
					onClick={onResetDefault}
					className="px-2.5 py-1 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-[11px] text-slate-300 transition flex items-center gap-1"
				>
					<RotateCcw className="w-3 h-3" />
					<span>Mặc định theo mô hình</span>
				</button>
			</div>

			{!supportsBuiltin && (
				<div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 flex items-start gap-2.5 text-xs text-amber-200">
					<Info className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
					<span>
						Mô hình Custom Plugin tự quản lý pipeline tiền xử lý bên trong entrypoint; 5 nhóm biến đổi tích hợp đang được khóa cho loại mô hình này.
					</span>
				</div>
			)}

			<div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
				{/* Group 1: Imputation & Outlier Clipping */}
				<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-3">
					<div className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
						1. Điền giá trị thiếu &amp; Cắt ngoại lai
					</div>
					<div className="grid grid-cols-2 gap-2.5">
						<div>
							<label
								htmlFor="preproc-num-impute"
								className="block text-[11px] text-slate-400 mb-1"
							>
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
								className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
							>
								<option value="median">Trung vị (median)</option>
								<option value="mean">Trung bình (mean)</option>
								<option value="constant">Hằng số (constant)</option>
							</select>
						</div>

						<div>
							<label
								htmlFor="preproc-cat-impute"
								className="block text-[11px] text-slate-400 mb-1"
							>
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
								className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
							>
								<option value="most_frequent">Phổ biến nhất (mode)</option>
								<option value="constant">Hằng số (missing)</option>
							</select>
						</div>
					</div>

					<div className="pt-1 border-t border-dark-800/80 space-y-2">
						<label className="flex items-center gap-2 text-xs text-slate-200 cursor-pointer">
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
								className="rounded border-dark-700 bg-dark-900 text-brand-500 focus:ring-brand-500"
							/>
							<span>Cắt ngoại lai theo phân vị tập train (Winsorize)</span>
						</label>
						{config.outlier_clipping.enabled && (
							<div className="grid grid-cols-2 gap-2.5">
								<div>
									<label
										htmlFor="preproc-clip-low"
										className="block text-[10px] text-slate-400 mb-1"
									>
										Phân vị dưới (0..0.49)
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
										className="w-full px-2 py-1 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100"
									/>
								</div>
								<div>
									<label
										htmlFor="preproc-clip-high"
										className="block text-[10px] text-slate-400 mb-1"
									>
										Phân vị trên (0.51..1.0)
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
										className="w-full px-2 py-1 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100"
									/>
								</div>
							</div>
						)}
					</div>
				</div>

				{/* Group 2 & 3: Scaler & Categorical Encoding */}
				<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-3">
					<div className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
						2 &amp; 3. Chuẩn hóa số &amp; Mã hóa phân loại
					</div>
					<div>
						<label
							htmlFor="preproc-scaler"
							className="block text-[11px] text-slate-400 mb-1"
						>
							Chuẩn hóa số (Scaler)
						</label>
						<select
							id="preproc-scaler"
							disabled={!supportsBuiltin}
							value={config.scaler}
							onChange={(e) =>
								onChange({
									...config,
									scaler: e.target.value,
								})
							}
							className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
						>
							<option value="none">Không chuẩn hóa (none — phù hợp cây quyết định)</option>
							<option value="standard">StandardScaler (Z-score)</option>
							<option value="minmax">MinMaxScaler ([0, 1])</option>
							<option value="robust">RobustScaler (Chống nhiễu ngoại lai)</option>
							<option value="log1p">Signed Log1p (Giảm lệch phân phối)</option>
						</select>
					</div>

					<div className="grid grid-cols-3 gap-2.5">
						<div className="col-span-2">
							<label
								htmlFor="preproc-encoder"
								className="block text-[11px] text-slate-400 mb-1"
							>
								Mã hóa phân loại (Encoder)
							</label>
							<select
								id="preproc-encoder"
								disabled={!supportsBuiltin}
								value={config.categorical_encoder}
								onChange={(e) =>
									onChange({
										...config,
										categorical_encoder: e.target.value,
									})
								}
								className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
							>
								<option value="one_hot">One-Hot Encoding</option>
								<option value="ordinal">Ordinal Encoding</option>
								<option value="binary">Binary Encoding</option>
							</select>
						</div>
						<div>
							<label
								htmlFor="preproc-max-categories"
								className="block text-[11px] text-slate-400 mb-1"
							>
								Max Categories
							</label>
							<input
								id="preproc-max-categories"
								type="number"
								min={2}
								max={4096}
								disabled={!supportsBuiltin || config.categorical_encoder !== 'one_hot'}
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
								className="w-full px-2 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 disabled:opacity-50"
							/>
						</div>
					</div>
				</div>

				{/* Group 4: Dimensionality Reduction / Feature Selection */}
				<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-3">
					<div className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
						4. Giảm chiều &amp; Chọn lọc tự động
					</div>
					<div>
						<label
							htmlFor="preproc-dim-reduction"
							className="block text-[11px] text-slate-400 mb-1"
						>
							Phương pháp giảm chiều
						</label>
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
							className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 focus:border-brand-500 focus:outline-none"
						>
							<option value="none">Giữ nguyên tất cả đặc trưng (none)</option>
							<option value="pca">PCA (Thành phần chính)</option>
							<option value="select_k_best_mi">SelectKBest (Mutual Information)</option>
							<option value="select_k_best_f2">SelectKBest (ANOVA F-score)</option>
							<option value="rfe">RFE (Loại bỏ đệ quy)</option>
						</select>
					</div>

					{showPcaInput && (
						<div>
							<label
								htmlFor="preproc-pca-components"
								className="block text-[11px] text-slate-400 mb-1"
							>
								Số thành phần PCA (n_components)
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
								className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100"
							/>
						</div>
					)}

					{showKFeaturesInput && (
						<div>
							<label
								htmlFor="preproc-k-features"
								className="block text-[11px] text-slate-400 mb-1"
							>
								Số đặc trưng giữ lại (k_features)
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
								className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100"
							/>
						</div>
					)}
				</div>

				{/* Group 5: Resampling & Validation / Early Stopping */}
				<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-3">
					<div className="flex items-center justify-between">
						<span className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
							5. Cân bằng lớp &amp; Early Stopping
						</span>
						{!supportsResampling && (
							<span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/30 text-[10px] font-semibold text-amber-300">
								<Lock className="w-3 h-3" />
								<span>Khóa Resampling</span>
							</span>
						)}
					</div>

					<div>
						<label
							htmlFor="preproc-resampling"
							className="block text-[11px] text-slate-400 mb-1"
						>
							Cân bằng lớp (Resampling — chỉ trên tập Train)
						</label>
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
							className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs text-slate-100 disabled:opacity-50 disabled:cursor-not-allowed focus:border-brand-500 focus:outline-none"
						>
							<option value="none">Không resampling (none)</option>
							<option value="smote">SMOTE (Over-sampling)</option>
							<option value="adasyn">ADASYN (Over-sampling thích nghi)</option>
							<option value="random_undersampling">Random Under-sampling</option>
							<option value="tomek_links">Tomek Links (Làm sạch biên)</option>
							<option value="smote_tomek">SMOTE + Tomek Links</option>
							<option value="smote_enn">SMOTE + ENN</option>
						</select>
					</div>

					{!supportsResampling && (
						<div className="p-2.5 rounded-lg bg-amber-500/10 border border-amber-500/30 flex items-start gap-2 text-[11px] text-amber-200">
							<AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0 mt-0.5" />
							<span>{resamplingDisabledReason}</span>
						</div>
					)}

					<div className="grid grid-cols-2 gap-2.5 pt-1 border-t border-dark-800/80">
						<div>
							<label
								htmlFor="preproc-val-ratio"
								className="block text-[10px] text-slate-400 mb-1"
							>
								Tỷ lệ Validation theo thời gian (0..0.4)
							</label>
							<input
								id="preproc-val-ratio"
								type="number"
								step="0.05"
								min={0}
								max={0.4}
								disabled={!supportsBuiltin || !supportsEarlyStopping}
								value={supportsEarlyStopping ? config.validation.val_ratio : 0}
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
								className="w-full px-2 py-1 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 disabled:opacity-50"
							/>
						</div>
						<div>
							<label
								htmlFor="preproc-patience"
								className="block text-[10px] text-slate-400 mb-1"
							>
								Early Stopping Patience
							</label>
							<input
								id="preproc-patience"
								type="number"
								min={1}
								max={200}
								disabled={
									!supportsBuiltin ||
									!supportsEarlyStopping ||
									config.validation.val_ratio <= 0
								}
								placeholder={supportsEarlyStopping ? 'VD: 10' : 'Không áp dụng'}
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
								className="w-full px-2 py-1 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 disabled:opacity-50"
							/>
						</div>
					</div>
				</div>
			</div>

			{/* Feature Ablation Selector */}
			<div className="p-3.5 rounded-xl bg-dark-950 border border-dark-800 space-y-2.5">
				<div className="flex flex-wrap items-center justify-between gap-2">
					<div className="flex items-center gap-2">
						<Filter className="w-3.5 h-3.5 text-brand-400" />
						<span className="text-[11px] font-bold uppercase tracking-wider text-slate-300">
							Chọn lọc đặc trưng (Feature Ablation)
						</span>
						<span className="px-2 py-0.5 rounded bg-dark-850 border border-dark-700 text-[10px] font-mono text-slate-300">
							{selectedFeatures === null
								? `Toàn bộ ${selectableColumns.length} đặc trưng ML`
								: `${selectedFeatures.length}/${selectableColumns.length} cột đã chọn`}
						</span>
					</div>
					<div className="flex items-center gap-2">
						<button
							type="button"
							disabled={selectableColumns.length === 0}
							onClick={() => onChangeSelectedFeatures(null)}
							className="px-2 py-1 rounded bg-dark-800 hover:bg-dark-700 border border-dark-700 text-[11px] text-slate-300 disabled:opacity-40 flex items-center gap-1"
						>
							<CheckSquare className="w-3 h-3 text-emerald-400" />
							<span>Chọn tất cả</span>
						</button>
						<button
							type="button"
							disabled={selectableColumns.length === 0}
							onClick={() => onChangeSelectedFeatures([])}
							className="px-2 py-1 rounded bg-dark-800 hover:bg-dark-700 border border-dark-700 text-[11px] text-slate-300 disabled:opacity-40 flex items-center gap-1"
						>
							<Square className="w-3 h-3 text-slate-400" />
							<span>Bỏ chọn hết</span>
						</button>
					</div>
				</div>

				{isLoadingColumns ? (
					<div className="text-xs text-slate-400 py-2">Đang tải danh sách cột đặc trưng từ artifact...</div>
				) : columnsError ? (
					<div className="text-xs text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-lg p-2.5">
						Không tải được lược đồ cột: {columnsError}. Hệ thống sẽ dùng toàn bộ cột ML hợp lệ mặc định.
					</div>
				) : selectableColumns.length === 0 ? (
					<div className="text-xs text-slate-400 py-1">Chưa có thông tin cột từ artifact.</div>
				) : (
					<>
						<div className="relative">
							<Search className="w-3.5 h-3.5 text-slate-500 absolute left-2.5 top-1/2 -translate-y-1/2" />
							<input
								type="text"
								value={featureSearch}
								onChange={(e) => setFeatureSearch(e.target.value)}
								placeholder="Lọc tên cột hoặc kiểu dữ liệu..."
								className="w-full pl-8 pr-3 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
							/>
						</div>
						<div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-1.5 max-h-40 overflow-y-auto pr-1">
							{filteredSelectableColumns.map((col) => {
								const checked = activeFeatureSet.has(col.name);
								return (
									<label
										key={col.name}
										className={`px-2.5 py-1.5 rounded-lg border text-xs flex items-center justify-between gap-2 cursor-pointer transition ${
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
												className="rounded border-dark-700 bg-dark-950 text-brand-500"
											/>
											<span className="font-mono truncate" title={col.name}>
												{col.name}
											</span>
										</div>
										<span className="text-[10px] font-mono text-slate-500 shrink-0">
											{col.logical_type}
										</span>
									</label>
								);
							})}
						</div>
						{nonMlColumns.length > 0 && (
							<div className="flex items-start gap-1.5 text-[11px] text-slate-400 pt-1">
								<ShieldCheck className="w-3.5 h-3.5 text-emerald-400 shrink-0 mt-0.5" />
								<span>
									Cột định danh / nhãn tự động loại khỏi ma trận ML (<span className="font-mono text-slate-300">INV-009</span>):{' '}
									<span className="font-mono text-slate-300">{nonMlColumns.join(', ')}</span>
								</span>
							</div>
						)}
					</>
				)}
			</div>
		</div>
	);
};
