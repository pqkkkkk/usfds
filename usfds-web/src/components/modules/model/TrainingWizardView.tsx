import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
	ArrowLeft,
	ArrowRight,
	BrainCircuit,
	CheckCircle2,
	ChevronDown,
	ChevronRight,
	ChevronUp,
	Code2,
	Cpu,
	Database,
	Loader2,
	Play,
	RotateCcw,
	ShieldAlert,
	Sparkles,
} from 'lucide-react';
import { datasetApi } from '../../../api/datasetApi';
import { trainingApi } from '../../../api/trainingApi';
import { useProject } from '../../../hooks/useProjects';
import { useComputeTargets } from '../../../hooks/useComputeTargets';
import { WorkspaceStepper } from '../../layout/WorkspaceStepper';
import type { PipelineStep } from '../../layout/WorkspaceStepper';
import { PageHeader } from '../../layout/PageHeader';
import type { DatasetArtifactResponse, DatasetResponse } from '../../../types/dataset';
import type {
	ArtifactColumnInfo,
	HyperparameterPropertySchema,
	ModelResponse,
	TrainingPreprocessingConfig,
} from '../../../types/model';
import { ImportCustomModelModal } from './ImportCustomModelModal';
import {
	DEFAULT_TRAINING_PREPROCESSING_CONFIG,
	mergePreprocessingConfig,
	TrainingPreprocessingSection,
} from './TrainingPreprocessingSection';

type ConfigTabId = 'hyperparams' | 'preprocessing' | 'features';

const DEEP_OR_GRAPH_NAMES = new Set(['ffnn', 'cnn', 'lstm', 'gnn_temporal', 'gnn_bipartite']);

const CONFIG_TABS: Array<{ id: ConfigTabId; label: string }> = [
	{ id: 'hyperparams', label: 'Siêu tham số' },
	{ id: 'preprocessing', label: 'Tiền xử lý' },
	{ id: 'features', label: 'Chọn đặc trưng' },
];

export const TrainingWizardView: React.FC = () => {
	const navigate = useNavigate();
	const [searchParams] = useSearchParams();
	const { currentProject } = useProject();
	const projectId = currentProject?.project_id;

	const initialModelId = searchParams.get('modelId') || '';
	const initialDatasetId = searchParams.get('datasetId') || '';
	const initialArtifactId = searchParams.get('artifactId') || '';
	const cloneFromRunId = searchParams.get('cloneFromRunId') || '';

	const [currentStep, setCurrentStep] = useState<'step-data' | 'step-model' | 'step-review'>('step-data');
	const [activeConfigTab, setActiveConfigTab] = useState<ConfigTabId>('hyperparams');

	// Data state
	const [datasets, setDatasets] = useState<DatasetResponse[]>([]);
	const [artifactsByDataset, setArtifactsByDataset] = useState<Record<string, DatasetArtifactResponse[]>>({});
	const [models, setModels] = useState<ModelResponse[]>([]);
	const [isLoadingInit, setIsLoadingInit] = useState<boolean>(true);

	// Form selection state
	const [selectedDatasetId, setSelectedDatasetId] = useState<string>(initialDatasetId);
	const [selectedArtifactId, setSelectedArtifactId] = useState<string>(initialArtifactId);
	const [selectedModelId, setSelectedModelId] = useState<string>(initialModelId);
	const [hyperparams, setHyperparams] = useState<Record<string, unknown>>({});
	const [preprocessingConfig, setPreprocessingConfig] = useState<TrainingPreprocessingConfig>(
		DEFAULT_TRAINING_PREPROCESSING_CONFIG
	);
	const [selectedFeatures, setSelectedFeatures] = useState<string[] | null>(null);
	const [artifactColumns, setArtifactColumns] = useState<ArtifactColumnInfo[]>([]);
	const [nonMlColumns, setNonMlColumns] = useState<string[]>([]);
	const [isLoadingColumns, setIsLoadingColumns] = useState<boolean>(false);
	const [columnsError, setColumnsError] = useState<string | null>(null);
	const [showAdvancedHyperparams, setShowAdvancedHyperparams] = useState<boolean>(false);
	const [jsonEditMode, setJsonEditMode] = useState<boolean>(false);
	const [rawHyperparamsJson, setRawHyperparamsJson] = useState<string>('{}');
	const [runName, setRunName] = useState<string>('');
	const [computeTarget, setComputeTarget] = useState<string>('auto');

	// Submission state
	const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
	const [errorMsg, setErrorMsg] = useState<string | null>(null);
	const [isImportModalOpen, setIsImportModalOpen] = useState<boolean>(false);

	const {
		targets: computeTargets,
		recommendation: computeRecommendation,
		isLoading: isLoadingComputeTargets,
		error: computeTargetsError,
	} = useComputeTargets({
		projectId,
		modelId: selectedModelId || undefined,
		datasetArtifactId: selectedArtifactId || undefined,
		enabled: currentStep === 'step-review',
	});

	const loadInitialCatalog = useCallback(async () => {
		if (!projectId) {
			setIsLoadingInit(false);
			return;
		}
		setIsLoadingInit(true);
		try {
			const [dsSettled, modelsSettled] = await Promise.allSettled([
				datasetApi.listDatasets(projectId),
				trainingApi.listModels(projectId),
			]);
			const dsList =
				dsSettled.status === 'fulfilled' && dsSettled.value.data ? dsSettled.value.data.items : [];
			const modelList =
				modelsSettled.status === 'fulfilled' && modelsSettled.value.data
					? modelsSettled.value.data.items
					: [];
			setDatasets(dsList);
			setModels(modelList);

			const details = await Promise.allSettled(
				dsList.map(async (ds) => {
					const detailRes = await datasetApi.getDatasetDetail(ds.dataset_id, projectId);
					return [
						ds.dataset_id,
						detailRes.data ? detailRes.data.artifacts : [],
					] as const;
				})
			);
			const artMap: Record<string, DatasetArtifactResponse[]> = {};
			for (const entry of details) {
				if (entry.status === 'fulfilled') {
					const [dId, arts] = entry.value;
					artMap[dId] = arts;
				}
			}
			setArtifactsByDataset(artMap);

			let targetDsId = selectedDatasetId;
			let targetArtId = selectedArtifactId;

			if (targetArtId && !targetDsId) {
				for (const [dId, arts] of Object.entries(artMap)) {
					if (arts.some((a) => a.artifact_id === targetArtId)) {
						targetDsId = dId;
						break;
					}
				}
			}

			const readyDatasets = dsList.filter((d) => d.training_readiness !== 'PENDING_LABELS');
			if (!targetDsId && readyDatasets.length > 0) {
				const dsWithEligible = readyDatasets.find((d) =>
					(artMap[d.dataset_id] || []).some(
						(a) =>
							(a.pipeline_stage === 'FEATURE_ENGINEERED' ||
								a.pipeline_stage === 'PRE_PROCESSED') &&
							a.validation_status !== 'FAILED'
					)
				);
				targetDsId = (dsWithEligible || readyDatasets[0]).dataset_id;
			}

			if (targetDsId && !targetArtId) {
				const eligible = (artMap[targetDsId] || []).filter(
					(a) =>
						(a.pipeline_stage === 'FEATURE_ENGINEERED' ||
							a.pipeline_stage === 'PRE_PROCESSED') &&
						a.validation_status !== 'FAILED'
				);
				if (eligible.length > 0) {
					targetArtId = eligible[eligible.length - 1].artifact_id;
				}
			}

			setSelectedDatasetId(targetDsId);
			setSelectedArtifactId(targetArtId);

			let clonedRun = null;
			if (cloneFromRunId) {
				try {
					const cloneRes = await trainingApi.getTrainingRun(cloneFromRunId, projectId);
					if (cloneRes.success && cloneRes.data) {
						clonedRun = cloneRes.data;
					}
				} catch {
					// Graceful fallback to defaults if source run cannot be fetched
				}
			}

			if (clonedRun) {
				if (clonedRun.dataset_artifact_id) {
					targetArtId = clonedRun.dataset_artifact_id;
					const ownerDsId = Object.keys(artMap).find((dsId) =>
						(artMap[dsId] || []).some((a) => a.artifact_id === targetArtId)
					);
					if (ownerDsId) {
						setSelectedDatasetId(ownerDsId);
					}
					setSelectedArtifactId(targetArtId);
				}
				const cloneModelId = clonedRun.model_id || selectedModelId || modelList[0]?.model_id || '';
				const foundModel = modelList.find((m) => m.model_id === cloneModelId);
				setSelectedModelId(cloneModelId);
				const clonedHyperparams = {
					...(foundModel?.default_hyperparameters || {}),
					...(clonedRun.hyperparameters || {}),
				};
				setHyperparams(clonedHyperparams);
				setRawHyperparamsJson(JSON.stringify(clonedHyperparams, null, 2));
				const mergedPreproc = mergePreprocessingConfig(
					clonedRun.preprocessing_config || foundModel?.default_preprocessing_config
				);
				if (foundModel?.training_capabilities?.supports_resampling === false) {
					mergedPreproc.resampling.method = 'none';
				}
				setPreprocessingConfig(mergedPreproc);
				setSelectedFeatures(clonedRun.selected_features ?? null);
				if (clonedRun.compute_target) {
					setComputeTarget(clonedRun.compute_target);
				}
				setRunName(
					`${clonedRun.run_name || foundModel?.model_name || 'run'}-clone-${new Date()
						.toISOString()
						.slice(11, 16)
						.replace(/:/g, '')}`
				);
				return;
			}

			let targetModId = selectedModelId;
			if (!targetModId && modelList.length > 0) {
				targetModId = modelList[0].model_id;
			}
			if (targetModId) {
				const foundModel = modelList.find((m) => m.model_id === targetModId);
				setSelectedModelId(targetModId);
				if (foundModel) {
					const defaults = { ...(foundModel.default_hyperparameters || {}) };
					setHyperparams(defaults);
					setRawHyperparamsJson(JSON.stringify(defaults, null, 2));
					const mergedPreproc = mergePreprocessingConfig(foundModel.default_preprocessing_config);
					if (foundModel.training_capabilities?.supports_resampling === false) {
						mergedPreproc.resampling.method = 'none';
					}
					setPreprocessingConfig(mergedPreproc);
					setRunName(`run-${foundModel.model_name}-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-')}`);
				}
			}
		} finally {
			setIsLoadingInit(false);
		}
	}, [projectId, cloneFromRunId]);

	useEffect(() => {
		loadInitialCatalog();
	}, [loadInitialCatalog]);

	useEffect(() => {
		let cancelled = false;
		if (!projectId || !selectedArtifactId) {
			setArtifactColumns([]);
			setNonMlColumns([]);
			setColumnsError(null);
			return () => {
				cancelled = true;
			};
		}
		setIsLoadingColumns(true);
		setColumnsError(null);
		trainingApi
			.getArtifactColumns(selectedArtifactId, projectId)
			.then((res) => {
				if (cancelled) {
					return;
				}
				if (res.success && res.data) {
					setArtifactColumns(res.data.columns || []);
					setNonMlColumns(res.data.non_ml_columns || []);
				} else {
					setColumnsError(res.error || 'Không tải được danh sách cột.');
				}
			})
			.catch((err: unknown) => {
				if (cancelled) {
					return;
				}
				const message = err instanceof Error ? err.message : 'Không tải được danh sách cột.';
				setColumnsError(message);
			})
			.finally(() => {
				if (!cancelled) {
					setIsLoadingColumns(false);
				}
			});
		return () => {
			cancelled = true;
		};
	}, [projectId, selectedArtifactId]);

	const selectedDataset = useMemo(
		() => datasets.find((d) => d.dataset_id === selectedDatasetId) || null,
		[datasets, selectedDatasetId]
	);

	const datasetArtifacts = useMemo(
		() => (selectedDatasetId ? artifactsByDataset[selectedDatasetId] || [] : []),
		[artifactsByDataset, selectedDatasetId]
	);

	const eligibleArtifacts = useMemo(
		() =>
			datasetArtifacts.filter(
				(a) =>
					(a.pipeline_stage === 'FEATURE_ENGINEERED' ||
						a.pipeline_stage === 'PRE_PROCESSED') &&
					a.validation_status !== 'FAILED'
			),
		[datasetArtifacts]
	);

	const selectedArtifact = useMemo(
		() => datasetArtifacts.find((a) => a.artifact_id === selectedArtifactId) || null,
		[datasetArtifacts, selectedArtifactId]
	);

	const selectedModel = useMemo(
		() => models.find((m) => m.model_id === selectedModelId) || null,
		[models, selectedModelId]
	);

	const groupedModels = useMemo(() => {
		const classic: ModelResponse[] = [];
		const deepGraph: ModelResponse[] = [];
		const plugins: ModelResponse[] = [];
		for (const m of models) {
			if (m.execution_type !== 'BUILTIN') {
				plugins.push(m);
			} else if (
				DEEP_OR_GRAPH_NAMES.has(m.model_name.toLowerCase()) ||
				m.training_capabilities?.supports_resampling === false
			) {
				deepGraph.push(m);
			} else {
				classic.push(m);
			}
		}
		return [
			{ title: 'Học máy cổ điển', items: classic },
			{ title: 'Học sâu & Đồ thị', items: deepGraph },
			{ title: 'Plugin tùy chỉnh', items: plugins },
		].filter((g) => g.items.length > 0);
	}, [models]);

	const selectableColumnsCount = useMemo(
		() => artifactColumns.filter((c) => c.is_selectable && !c.is_non_ml).length,
		[artifactColumns]
	);

	const normalizedHyperparamFields = useMemo(() => {
		if (!selectedModel) {
			return [] as Array<{ key: string; spec: HyperparameterPropertySchema }>;
		}
		const rawSchema = selectedModel.hyperparameter_schema || {};
		const props: Record<string, HyperparameterPropertySchema> =
			rawSchema.type === 'object' && rawSchema.properties
				? (rawSchema.properties as Record<string, HyperparameterPropertySchema>)
				: (rawSchema as Record<string, HyperparameterPropertySchema>);

		const keys = new Set<string>([
			...Object.keys(props),
			...Object.keys(selectedModel.default_hyperparameters || {}),
		]);

		return Array.from(keys).map((key) => ({
			key,
			spec: props[key] || {},
		}));
	}, [selectedModel]);

	const basicHyperparamFields = useMemo(
		() => normalizedHyperparamFields.filter((item) => item.spec.ui_group !== 'advanced'),
		[normalizedHyperparamFields]
	);

	const advancedHyperparamFields = useMemo(
		() => normalizedHyperparamFields.filter((item) => item.spec.ui_group === 'advanced'),
		[normalizedHyperparamFields]
	);

	const modifiedHyperparamCount = useMemo(() => {
		if (!selectedModel) {
			return 0;
		}
		const defaults = selectedModel.default_hyperparameters || {};
		const keys = new Set([...Object.keys(defaults), ...Object.keys(hyperparams)]);
		let count = 0;
		keys.forEach((k) => {
			if (String(hyperparams[k] ?? '') !== String(defaults[k] ?? '')) {
				count += 1;
			}
		});
		return count;
	}, [selectedModel, hyperparams]);

	const preprocessingSummaryText = useMemo(() => {
		const parts: string[] = [
			preprocessingConfig.imputation.numeric_strategy,
			preprocessingConfig.scaler === 'none' ? 'Không chuẩn hóa' : preprocessingConfig.scaler,
			preprocessingConfig.categorical_encoder,
		];
		if (selectedModel?.training_capabilities?.supports_resampling === false) {
			parts.push('Khóa cân bằng lớp');
		} else if (preprocessingConfig.resampling.method !== 'none') {
			parts.push(preprocessingConfig.resampling.method);
		}
		return parts.join(' · ');
	}, [preprocessingConfig, selectedModel]);

	const featureSummaryText = useMemo(() => {
		const total = selectableColumnsCount;
		if (selectedFeatures === null) {
			return total > 0 ? `${total} / ${total} cột` : 'Toàn bộ đặc trưng';
		}
		return total > 0 ? `${selectedFeatures.length} / ${total} cột` : `${selectedFeatures.length} cột`;
	}, [selectedFeatures, selectableColumnsCount]);

	const handleSelectDataset = (dsId: string) => {
		setSelectedDatasetId(dsId);
		const arts = (artifactsByDataset[dsId] || []).filter(
			(a) =>
				(a.pipeline_stage === 'FEATURE_ENGINEERED' ||
					a.pipeline_stage === 'PRE_PROCESSED') &&
				a.validation_status !== 'FAILED'
		);
		setSelectedArtifactId(arts.length > 0 ? arts[arts.length - 1].artifact_id : '');
		setSelectedFeatures(null);
		setErrorMsg(null);
	};

	const handleSelectModel = (model: ModelResponse) => {
		setSelectedModelId(model.model_id);
		const defaults = { ...(model.default_hyperparameters || {}) };
		setHyperparams(defaults);
		setRawHyperparamsJson(JSON.stringify(defaults, null, 2));
		const nextPreproc = mergePreprocessingConfig(model.default_preprocessing_config);
		if (model.training_capabilities?.supports_resampling === false) {
			nextPreproc.resampling.method = 'none';
		}
		setPreprocessingConfig(nextPreproc);
		setShowAdvancedHyperparams(false);
		setRunName(
			`run-${model.model_name}-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-')}`
		);
		setErrorMsg(null);
	};

	const handleResetPreprocessingDefaults = () => {
		const nextPreproc = mergePreprocessingConfig(selectedModel?.default_preprocessing_config);
		if (selectedModel?.training_capabilities?.supports_resampling === false) {
			nextPreproc.resampling.method = 'none';
		}
		setPreprocessingConfig(nextPreproc);
	};

	const handleResetHyperparams = () => {
		if (!selectedModel) {
			return;
		}
		const defaults = { ...(selectedModel.default_hyperparameters || {}) };
		setHyperparams(defaults);
		setRawHyperparamsJson(JSON.stringify(defaults, null, 2));
		setErrorMsg(null);
	};

	const handleParamValueChange = (key: string, rawVal: string, spec: HyperparameterPropertySchema) => {
		const propType = spec.type || typeof selectedModel?.default_hyperparameters?.[key];
		let parsed: unknown = rawVal;
		if (propType === 'integer' || propType === 'int') {
			const n = parseInt(rawVal, 10);
			parsed = Number.isNaN(n) ? 0 : n;
		} else if (propType === 'number' || propType === 'float') {
			const n = parseFloat(rawVal);
			parsed = Number.isNaN(n) ? 0 : n;
		} else if (propType === 'boolean') {
			parsed = rawVal === 'true';
		}
		const updated = { ...hyperparams, [key]: parsed };
		setHyperparams(updated);
		setRawHyperparamsJson(JSON.stringify(updated, null, 2));
	};

	const renderHyperparamField = (key: string, spec: HyperparameterPropertySchema) => {
		const rawVal =
			hyperparams[key] ??
			spec.default ??
			selectedModel?.default_hyperparameters?.[key] ??
			'';
		const currentVal = typeof rawVal === 'object' ? JSON.stringify(rawVal) : String(rawVal);
		const minVal = spec.minimum ?? spec.min;
		const maxVal = spec.maximum ?? spec.max;
		const isNumeric =
			spec.type === 'integer' ||
			spec.type === 'int' ||
			spec.type === 'number' ||
			spec.type === 'float' ||
			typeof rawVal === 'number';
		const stepVal = spec.type === 'number' || spec.type === 'float' ? 'any' : '1';
		const fieldId = `hyperparam-${key}`;

		return (
			<div key={key} className="space-y-1">
				<div className="flex items-center justify-between gap-2">
					<label htmlFor={fieldId} className="text-xs font-medium text-slate-100">
						{key}
					</label>
					<span className="text-[11px] font-mono text-slate-400">
						{minVal !== undefined || maxVal !== undefined
							? `${minVal ?? '—'}–${maxVal ?? '—'}`
							: spec.type || typeof rawVal}
					</span>
				</div>
				{spec.enum ? (
					<select
						id={fieldId}
						value={currentVal}
						onChange={(e) => handleParamValueChange(key, e.target.value, spec)}
						className="w-full px-2.5 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none"
					>
						{spec.enum.map((opt) => (
							<option key={String(opt)} value={String(opt)}>
								{String(opt)}
							</option>
						))}
					</select>
				) : (
					<input
						id={fieldId}
						type={isNumeric ? 'number' : 'text'}
						step={isNumeric ? stepVal : undefined}
						min={minVal}
						max={maxVal}
						value={currentVal}
						onChange={(e) => handleParamValueChange(key, e.target.value, spec)}
						className="w-full px-2.5 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono tabular-nums text-slate-100 focus:border-brand-500 focus:outline-none"
					/>
				)}
				{spec.description && (
					<p className="text-xs text-slate-400 leading-snug">{spec.description}</p>
				)}
			</div>
		);
	};

	const handleConfigTabKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
		let nextIdx: number | null = null;
		if (event.key === 'ArrowRight') {
			nextIdx = (index + 1) % CONFIG_TABS.length;
		} else if (event.key === 'ArrowLeft') {
			nextIdx = (index - 1 + CONFIG_TABS.length) % CONFIG_TABS.length;
		} else if (event.key === 'Home') {
			nextIdx = 0;
		} else if (event.key === 'End') {
			nextIdx = CONFIG_TABS.length - 1;
		}
		if (nextIdx !== null) {
			event.preventDefault();
			const next = CONFIG_TABS[nextIdx];
			setActiveConfigTab(next.id);
			document.getElementById(`train-tab-${next.id}`)?.focus();
		}
	};

	const steps: PipelineStep[] = [
		{
			id: 'step-data',
			stepNumber: 1,
			label: '1. Dữ liệu huấn luyện',
			description: 'Chọn tập dữ liệu đã xử lý',
			state:
				currentStep === 'step-data'
					? 'active'
					: selectedArtifactId
					? 'completed'
					: 'locked',
		},
		{
			id: 'step-model',
			stepNumber: 2,
			label: '2. Thuật toán & Cấu hình',
			description: 'Siêu tham số, tiền xử lý & đặc trưng',
			state:
				currentStep === 'step-model'
					? 'active'
					: currentStep === 'step-review'
					? 'completed'
					: selectedArtifactId
					? 'completed'
					: 'locked',
		},
		{
			id: 'step-review',
			stepNumber: 3,
			label: '3. Xem lại & Chạy',
			description: 'Chọn tài nguyên & khởi chạy',
			state: currentStep === 'step-review' ? 'active' : 'locked',
		},
	];

	const handleLaunchTraining = async () => {
		if (!selectedArtifactId) {
			setErrorMsg('Vui lòng chọn phiên bản dữ liệu hợp lệ để huấn luyện.');
			return;
		}
		if (!selectedModelId) {
			setErrorMsg('Vui lòng chọn một thuật toán huấn luyện.');
			return;
		}
		if (selectedFeatures !== null && selectedFeatures.length === 0) {
			setErrorMsg('Vui lòng chọn ít nhất 1 đặc trưng hợp lệ để huấn luyện.');
			return;
		}

		let finalHyperparams = hyperparams;
		if (jsonEditMode) {
			try {
				finalHyperparams = JSON.parse(rawHyperparamsJson) as Record<string, unknown>;
			} catch {
				setErrorMsg('Định dạng JSON siêu tham số không hợp lệ.');
				return;
			}
		}

		const supportsBuiltin =
			selectedModel?.training_capabilities?.supports_builtin_preprocessing ?? true;
		const supportsResampling =
			selectedModel?.training_capabilities?.supports_resampling ?? true;
		const sanitizedPreproc: TrainingPreprocessingConfig | undefined = supportsBuiltin
			? {
					...preprocessingConfig,
					resampling: supportsResampling
						? preprocessingConfig.resampling
						: { ...preprocessingConfig.resampling, method: 'none' },
			  }
			: undefined;

		setIsSubmitting(true);
		setErrorMsg(null);
		try {
			const res = await trainingApi.startTrainingRun({
				model_id: selectedModelId,
				dataset_artifact_id: selectedArtifactId,
				project_id: projectId,
				hyperparameters: finalHyperparams,
				preprocessing_config: sanitizedPreproc,
				selected_features: selectedFeatures,
				compute_target: computeTarget,
				run_name: runName.trim() || undefined,
			});
			if (!res.success || !res.data) {
				setErrorMsg(res.error || 'Khởi chạy huấn luyện mô hình thất bại.');
				return;
			}
			navigate(`/models/runs/${res.data.run_id}`);
		} catch (err: unknown) {
			setErrorMsg(err instanceof Error ? err.message : 'Khởi chạy huấn luyện mô hình thất bại.');
		} finally {
			setIsSubmitting(false);
		}
	};

	return (
		<div className="flex-1 flex flex-col h-full overflow-hidden bg-dark-950">
			<PageHeader
				title="Huấn luyện mô hình"
				subtitle="Chọn dữ liệu, cấu hình thuật toán và khởi chạy lượt huấn luyện"
				badge="Huấn luyện"
				badgeColor="blue"
				breadcrumbs={[
					{ label: currentProject?.project_name || 'Dự án' },
					{ label: 'Quản lý mô hình', href: '/models' },
					{ label: 'Lượt huấn luyện mới' },
				]}
				actions={
					<button
						type="button"
						onClick={() => navigate('/models')}
						className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-slate-300 text-xs font-medium transition flex items-center gap-1.5 cursor-pointer"
					>
						<ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
						<span>Trung tâm mô hình</span>
					</button>
				}
			/>

			<WorkspaceStepper
				steps={steps}
				currentStepId={currentStep}
				onSelectStep={(id) => {
					if (id === 'step-data') {
						setCurrentStep('step-data');
					} else if (id === 'step-model' && selectedArtifactId) {
						setCurrentStep('step-model');
					} else if (id === 'step-review' && selectedArtifactId && selectedModelId) {
						setCurrentStep('step-review');
					}
				}}
			/>

			<div className="flex-1 overflow-y-auto p-5">
				<div className="max-w-6xl mx-auto space-y-4">
					{errorMsg && (
						<div
							role="alert"
							className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-start gap-2.5"
						>
							<ShieldAlert className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
							<span>{errorMsg}</span>
						</div>
					)}

					{isLoadingInit ? (
						<div className="p-12 rounded-xl bg-dark-900 border border-dark-800 flex items-center justify-center gap-2.5 text-xs text-slate-400">
							<Loader2 className="w-4 h-4 animate-spin text-brand-400" />
							<span>Đang tải danh sách dữ liệu và mô hình...</span>
						</div>
					) : currentStep === 'step-data' ? (
						/* STEP 1: TRAINING DATA */
						<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-5">
							<div className="flex items-center gap-2 border-b border-dark-800 pb-3">
								<Database className="w-4 h-4 text-brand-400" />
								<h2 className="text-sm font-semibold text-slate-100">
									Chọn dữ liệu huấn luyện
								</h2>
							</div>

							<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
								<div className="space-y-1.5">
									<label htmlFor="train-dataset-select" className="block text-xs font-medium text-slate-300">
										Tập dữ liệu trong dự án
									</label>
									<select
										id="train-dataset-select"
										value={selectedDatasetId}
										onChange={(e) => handleSelectDataset(e.target.value)}
										className="w-full px-3 py-2.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-100 focus:border-brand-500 focus:outline-none"
									>
										<option value="">-- Chọn tập dữ liệu --</option>
										{datasets
											.filter((ds) => ds.training_readiness !== 'PENDING_LABELS')
											.map((ds) => (
												<option key={ds.dataset_id} value={ds.dataset_id}>
													{ds.display_name && ds.display_name !== ds.dataset_name
														? `${ds.display_name} — ${ds.dataset_name}`
														: ds.dataset_name}{' '}
													({ds.artifacts_count} phiên bản)
													{ds.dataset_purpose === 'INFERENCE' ? ' [Inference · Đã phản hồi nhãn]' : ''}
												</option>
											))}
									</select>
								</div>

								<div className="space-y-1.5">
									<label htmlFor="train-artifact-select" className="block text-xs font-medium text-slate-300">
										Phiên bản dữ liệu đã xử lý
									</label>
									<select
										id="train-artifact-select"
										value={selectedArtifactId}
										onChange={(e) => {
											setSelectedArtifactId(e.target.value);
											setSelectedFeatures(null);
										}}
										disabled={!selectedDatasetId}
										className="w-full px-3 py-2.5 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none disabled:opacity-50"
									>
										<option value="">-- Chọn phiên bản dữ liệu --</option>
										{eligibleArtifacts.map((art) => (
											<option key={art.artifact_id} value={art.artifact_id}>
												{art.pipeline_stage} · {art.artifact_id.slice(0, 8)} ({art.row_count?.toLocaleString() ?? '—'} dòng · {art.column_count ?? '—'} cột)
											</option>
										))}
									</select>
								</div>
							</div>

							{selectedDatasetId && eligibleArtifacts.length === 0 && (
								<div className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-300 flex flex-wrap items-center justify-between gap-4">
									<span>
										Tập dữ liệu này chưa có phiên bản sẵn sàng huấn luyện. Hãy hoàn tất ánh xạ lược đồ và tạo đặc trưng trước.
									</span>
									<button
										type="button"
										onClick={() => navigate(`/datasets/${selectedDatasetId}`)}
										className="px-3 py-1.5 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 font-semibold shrink-0 cursor-pointer"
									>
										Mở quy trình dữ liệu →
									</button>
								</div>
							)}

							{selectedArtifact && (
								<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-3">
									<div className="flex items-center justify-between">
										<span className="text-xs font-semibold text-slate-100 flex items-center gap-2">
											<CheckCircle2 className="w-4 h-4 text-emerald-400" />
											Thông tin dữ liệu đã chọn
										</span>
										<span className="px-2 py-0.5 rounded text-xs font-medium bg-purple-500/15 text-purple-300">
											{selectedArtifact.pipeline_stage}
										</span>
									</div>
									<div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
										<div className="p-2.5 rounded-lg bg-dark-900 border border-dark-800">
											<div className="text-xs text-slate-400">Mã phiên bản</div>
											<div className="font-mono text-slate-100 mt-0.5 truncate" title={selectedArtifact.artifact_id}>
												{selectedArtifact.artifact_id.slice(0, 12)}...
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-900 border border-dark-800">
											<div className="text-xs text-slate-400">Số dòng</div>
											<div className="font-mono font-bold tabular-nums text-slate-100 mt-0.5">
												{selectedArtifact.row_count?.toLocaleString() ?? '—'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-900 border border-dark-800">
											<div className="text-xs text-slate-400">Số cột</div>
											<div className="font-mono font-bold tabular-nums text-slate-100 mt-0.5">
												{selectedArtifact.column_count ?? '—'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-900 border border-dark-800">
											<div className="text-xs text-slate-400">Cột nhãn</div>
											<div className="font-mono font-bold text-emerald-400 mt-0.5">
												{selectedArtifact.validation_report?.target_column || 'label'}
											</div>
										</div>
									</div>
								</div>
							)}

							<div className="flex justify-end pt-3 border-t border-dark-800">
								<button
									type="button"
									disabled={!selectedArtifactId}
									onClick={() => setCurrentStep('step-model')}
									className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-white text-xs font-semibold transition flex items-center gap-2 cursor-pointer"
								>
									<span>Tiếp theo: thuật toán &amp; cấu hình</span>
									<ArrowRight className="w-4 h-4" />
								</button>
							</div>
						</div>
					) : currentStep === 'step-model' ? (
						/* STEP 2: ALGORITHM & TABBED CONFIGURATION */
						<div className="flex flex-col lg:flex-row gap-4 items-start">
							{/* Sticky Left Algorithm Catalog */}
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-3.5 w-full lg:w-[290px] shrink-0 lg:sticky lg:top-0 space-y-3">
								<div className="flex items-center justify-between gap-2 pb-2 border-b border-dark-800">
									<div className="flex items-center gap-1.5">
										<BrainCircuit className="w-4 h-4 text-brand-400" />
										<h2 className="text-xs font-semibold text-slate-100">
											Danh mục thuật toán ({models.length})
										</h2>
									</div>
									<button
										type="button"
										onClick={() => setIsImportModalOpen(true)}
										className="text-xs font-medium px-2 py-1 rounded-md border border-dark-700 bg-dark-850 hover:bg-dark-800 text-brand-400 flex items-center gap-1 cursor-pointer"
									>
										<Code2 className="w-3.5 h-3.5" />
										<span>+ Plugin</span>
									</button>
								</div>

								<div className="space-y-3 max-h-[540px] overflow-y-auto pr-0.5">
									{groupedModels.map((group) => (
										<div key={group.title} className="space-y-1.5">
											<div className="text-xs font-semibold text-slate-400 px-1">
												{group.title}
											</div>
											<div className="space-y-1">
												{group.items.map((m) => {
													const isSelected = m.model_id === selectedModelId;
													const isSeqOrGraph =
														m.training_capabilities?.supports_resampling === false;
													return (
														<button
															key={m.model_id}
															type="button"
															onClick={() => handleSelectModel(m)}
															className={`w-full px-3 py-2.5 rounded-lg border text-left transition cursor-pointer ${
																isSelected
																	? 'bg-brand-500/10 border-brand-500'
																	: 'bg-transparent border-transparent hover:bg-dark-850'
															}`}
														>
															<div className="flex items-center justify-between gap-2">
																<span
																	className={`text-xs font-semibold ${
																		isSelected ? 'text-brand-400' : 'text-slate-100'
																	}`}
																>
																	{m.display_name || m.model_name}
																</span>
																{isSeqOrGraph && (
																	<span className="px-1.5 py-0.5 rounded bg-dark-850 text-[11px] text-slate-400 shrink-0">
																		Chuỗi/Đồ thị
																	</span>
																)}
															</div>
															{m.description && (
																<p className="text-xs text-slate-400 mt-0.5 line-clamp-2">
																	{m.description}
																</p>
															)}
														</button>
													);
												})}
											</div>
										</div>
									))}
								</div>
							</div>

							{/* Right Config Workspace */}
							<div className="flex-1 min-w-0 w-full space-y-3.5">
								{/* 1-line Live Config Summary Strip */}
								<div className="bg-dark-900 border border-dark-800 rounded-xl px-4 py-2.5 flex flex-wrap items-center justify-between gap-2">
									<div className="flex flex-wrap items-center gap-2 text-xs min-w-0">
										<span className="font-semibold text-slate-100">
											{selectedModel?.display_name || selectedModel?.model_name || 'Chưa chọn'}
										</span>
										<span className="px-2.5 py-0.5 rounded-full bg-brand-500/15 text-brand-300 font-medium">
											{modifiedHyperparamCount > 0
												? `Siêu tham số: Đã chỉnh ${modifiedHyperparamCount} mục`
												: 'Siêu tham số: Mặc định'}
										</span>
										<span className="px-2.5 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 font-medium">
											Tiền xử lý: {preprocessingSummaryText}
										</span>
										<span className="px-2.5 py-0.5 rounded-full bg-purple-500/15 text-purple-300 font-medium">
											Đặc trưng: {featureSummaryText}
										</span>
									</div>
								</div>

								{/* Tabbed Panel */}
								<div className="bg-dark-900 border border-dark-800 rounded-xl overflow-hidden">
									<div
										className="flex items-center gap-1 px-3 border-b border-dark-800 overflow-x-auto"
										role="tablist"
										aria-label="Nhóm cấu hình huấn luyện"
									>
										{CONFIG_TABS.map((tab, idx) => {
											const selected = activeConfigTab === tab.id;
											return (
												<button
													key={tab.id}
													id={`train-tab-${tab.id}`}
													type="button"
													role="tab"
													aria-selected={selected}
													aria-controls={`train-panel-${tab.id}`}
													tabIndex={selected ? 0 : -1}
													onClick={() => setActiveConfigTab(tab.id)}
													onKeyDown={(e) => handleConfigTabKeyDown(e, idx)}
													className={`px-3.5 py-2.5 text-xs font-medium border-b-2 -mb-px whitespace-nowrap transition cursor-pointer ${
														selected
															? 'border-brand-500 text-brand-400 font-semibold'
															: 'border-transparent text-slate-400 hover:text-slate-100'
													}`}
												>
													{tab.label}
												</button>
											);
										})}
									</div>

									{/* Tab 1: Hyperparameters */}
									<div
										role="tabpanel"
										id="train-panel-hyperparams"
										aria-labelledby="train-tab-hyperparams"
										hidden={activeConfigTab !== 'hyperparams'}
									>
										<div className="p-4 space-y-4">
											<div className="flex flex-wrap items-center justify-between gap-2">
												<span className="text-xs text-slate-400">
													Tham số cơ bản cho{' '}
													<strong className="text-slate-100">
														{selectedModel?.display_name || selectedModel?.model_name}
													</strong>
												</span>
												<div className="flex items-center gap-2">
													<button
														type="button"
														onClick={() => setJsonEditMode(!jsonEditMode)}
														className="px-2.5 py-1 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-mono text-slate-200 transition cursor-pointer"
													>
														{jsonEditMode ? 'Chế độ biểu mẫu' : '{ } Chế độ JSON'}
													</button>
													<button
														type="button"
														onClick={handleResetHyperparams}
														className="px-2.5 py-1 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-200 transition flex items-center gap-1 cursor-pointer"
													>
														<RotateCcw className="w-3.5 h-3.5" />
														<span>Đặt lại mặc định</span>
													</button>
												</div>
											</div>

											{jsonEditMode ? (
												<textarea
													rows={10}
													aria-label="JSON siêu tham số"
													value={rawHyperparamsJson}
													onChange={(e) => setRawHyperparamsJson(e.target.value)}
													className="w-full p-3 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none"
												/>
											) : normalizedHyperparamFields.length === 0 ? (
												<div className="p-6 text-center text-xs text-slate-400 bg-dark-950 rounded-lg border border-dark-800">
													Thuật toán này chưa khai báo danh sách siêu tham số. Bạn có thể chuyển sang{' '}
													<button
														type="button"
														onClick={() => setJsonEditMode(true)}
														className="text-brand-400 underline font-mono cursor-pointer"
													>
														Chế độ JSON
													</button>{' '}
													để nhập tùy chỉnh.
												</div>
											) : (
												<div className="space-y-4">
													<div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
														{basicHyperparamFields.map(({ key, spec }) =>
															renderHyperparamField(key, spec)
														)}
													</div>

													{advancedHyperparamFields.length > 0 && (
														<div className="pt-2 border-t border-dark-800 space-y-3">
															<button
																type="button"
																onClick={() =>
																	setShowAdvancedHyperparams(!showAdvancedHyperparams)
																}
																className="w-full px-3 py-2 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-semibold text-slate-200 flex items-center justify-between transition cursor-pointer"
															>
																<span>
																	Tham số nâng cao ({advancedHyperparamFields.length})
																</span>
																{showAdvancedHyperparams ? (
																	<ChevronUp className="w-4 h-4 text-slate-400" />
																) : (
																	<ChevronDown className="w-4 h-4 text-slate-400" />
																)}
															</button>
															{showAdvancedHyperparams && (
																<div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
																	{advancedHyperparamFields.map(({ key, spec }) =>
																		renderHyperparamField(key, spec)
																	)}
																</div>
															)}
														</div>
													)}
												</div>
											)}
										</div>
									</div>

									{/* Tab 2: Preprocessing */}
									<div
										role="tabpanel"
										id="train-panel-preprocessing"
										aria-labelledby="train-tab-preprocessing"
										hidden={activeConfigTab !== 'preprocessing'}
									>
										<div className="p-4">
											<TrainingPreprocessingSection
												section="preprocessing"
												config={preprocessingConfig}
												onChange={setPreprocessingConfig}
												onResetDefault={handleResetPreprocessingDefaults}
												capabilities={selectedModel?.training_capabilities}
												columns={artifactColumns}
												nonMlColumns={nonMlColumns}
												isLoadingColumns={isLoadingColumns}
												columnsError={columnsError}
												selectedFeatures={selectedFeatures}
												onChangeSelectedFeatures={setSelectedFeatures}
											/>
										</div>
									</div>

									{/* Tab 3: Feature Selection */}
									<div
										role="tabpanel"
										id="train-panel-features"
										aria-labelledby="train-tab-features"
										hidden={activeConfigTab !== 'features'}
									>
										<div className="p-4">
											<TrainingPreprocessingSection
												section="features"
												config={preprocessingConfig}
												onChange={setPreprocessingConfig}
												onResetDefault={handleResetPreprocessingDefaults}
												capabilities={selectedModel?.training_capabilities}
												columns={artifactColumns}
												nonMlColumns={nonMlColumns}
												isLoadingColumns={isLoadingColumns}
												columnsError={columnsError}
												selectedFeatures={selectedFeatures}
												onChangeSelectedFeatures={setSelectedFeatures}
											/>
										</div>
									</div>
								</div>

								<div className="flex items-center justify-between pt-1">
									<button
										type="button"
										onClick={() => setCurrentStep('step-data')}
										className="px-4 py-2 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-200 transition flex items-center gap-2 cursor-pointer"
									>
										<ArrowLeft className="w-4 h-4" />
										<span>Quay lại</span>
									</button>
									<button
										type="button"
										disabled={!selectedModelId}
										onClick={() => setCurrentStep('step-review')}
										className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-white text-xs font-semibold transition flex items-center gap-2 cursor-pointer"
									>
										<span>Tiếp theo: xem lại &amp; chạy</span>
										<ArrowRight className="w-4 h-4" />
									</button>
								</div>
							</div>
						</div>
					) : (
						/* STEP 3: REVIEW & LAUNCH */
						<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-5">
							<div className="flex items-center gap-2 border-b border-dark-800 pb-3">
								<Play className="w-4 h-4 text-emerald-400" />
								<h2 className="text-sm font-semibold text-slate-100">
									Xem lại cấu hình &amp; khởi chạy
								</h2>
							</div>

							<div className="space-y-1.5">
								<label
									htmlFor="training-run-name-input"
									className="block text-xs font-medium text-slate-300"
								>
									Tên lượt chạy huấn luyện
								</label>
								<input
									id="training-run-name-input"
									type="text"
									value={runName}
									onChange={(e) => setRunName(e.target.value)}
									placeholder="VD: xgb-ieee-cis-v1"
									className="w-full max-w-md px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none"
								/>
							</div>

							<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-3">
								<div className="flex items-center justify-between gap-2">
									<div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
										<Cpu className="w-4 h-4 text-brand-400" />
										<span>Môi trường thực thi</span>
									</div>
									{isLoadingComputeTargets && (
										<span className="inline-flex items-center gap-1.5 text-xs text-slate-400">
											<Loader2 className="w-3.5 h-3.5 animate-spin" />
											<span>Đang kiểm tra tài nguyên...</span>
										</span>
									)}
								</div>

								{computeTargetsError && (
									<div className="p-2.5 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300">
										Không tải được gợi ý môi trường tính toán: {computeTargetsError.message}
									</div>
								)}

								<div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
									{(computeTargets.length > 0
										? computeTargets
										: [
												{
													target_id: 'auto',
													display_name: 'Tự động chọn (Auto)',
													provider_type: 'auto',
													available: true,
													reason: null,
													resource_tiers: ['cpu', 'gpu'],
												},
												{
													target_id: 'local',
													display_name: 'Cục bộ (Local Worker)',
													provider_type: 'local',
													available: true,
													reason: null,
													resource_tiers: ['cpu'],
												},
										  ]
									).map((target) => {
										const isSelected = computeTarget === target.target_id;
										return (
											<button
												key={target.target_id}
												type="button"
												disabled={!target.available}
												onClick={() => setComputeTarget(target.target_id)}
												className={`p-3 rounded-lg border text-left transition ${
													isSelected
														? 'border-brand-500 bg-brand-500/10'
														: 'border-dark-700 bg-dark-900 hover:border-dark-600'
												} ${!target.available ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'}`}
											>
												<div className="flex items-center justify-between gap-2">
													<span className="text-xs font-semibold text-slate-100">
														{target.display_name}
													</span>
													<span
														className={`text-[11px] font-medium px-1.5 py-0.5 rounded ${
															target.available
																? 'bg-emerald-500/15 text-emerald-400'
																: 'bg-dark-800 text-slate-400'
														}`}
													>
														{target.available ? 'Khả dụng' : 'Không khả dụng'}
													</span>
												</div>
												{target.reason && (
													<p className="text-xs text-slate-400 mt-1 leading-snug">
														{target.reason}
													</p>
												)}
											</button>
										);
									})}
								</div>

								{computeRecommendation && (
									<div className="p-3 rounded-lg bg-brand-500/10 border border-brand-500/30 flex items-start gap-2.5 text-xs">
										<Sparkles className="w-4 h-4 text-brand-400 shrink-0 mt-0.5" />
										<div className="space-y-0.5">
											<div className="font-semibold text-slate-100">
												Đề xuất tự động:{' '}
												<span className="font-mono text-brand-400">
													{computeRecommendation.resolved_target}
												</span>{' '}
												({computeRecommendation.resource_tier.toUpperCase()})
											</div>
											<div className="text-slate-300">
												{computeRecommendation.selection_reason}
											</div>
										</div>
									</div>
								)}
							</div>

							<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
								<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-2 text-xs">
									<div className="font-semibold text-slate-200 mb-1">
										Tập dữ liệu &amp; Mô hình
									</div>
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Tập dữ liệu</span>
										<span className="font-semibold text-slate-100">
											{selectedDataset?.display_name || selectedDataset?.dataset_name || '—'}
										</span>
									</div>
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Phiên bản dữ liệu</span>
										<span className="font-mono text-slate-200">
											{selectedArtifact
												? `${selectedArtifact.pipeline_stage} (${selectedArtifact.artifact_id.slice(0, 8)})`
												: '—'}
										</span>
									</div>
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Mô hình mục tiêu</span>
										<span className="font-semibold text-brand-400">
											{selectedModel?.display_name || selectedModel?.model_name}
										</span>
									</div>
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Loại thực thi</span>
										<span className="font-mono text-slate-200">
											{selectedModel?.execution_type === 'BUILTIN' ? 'Tích hợp sẵn' : 'Plugin tùy chỉnh'}
										</span>
									</div>
									<div className="flex justify-between gap-2">
										<span className="text-slate-400">Tiền xử lý</span>
										<span className="text-slate-200 text-right">{preprocessingSummaryText}</span>
									</div>
									<div className="pt-1 border-t border-dark-800">
										{selectedFeatures === null ? (
											<div className="flex justify-between gap-2">
												<span className="text-slate-400">Đặc trưng sử dụng</span>
												<span className="text-slate-200">Toàn bộ đặc trưng hợp lệ</span>
											</div>
										) : selectedFeatures.length <= 8 ? (
											<div className="space-y-1">
												<span className="text-slate-400">
													Đặc trưng sử dụng ({selectedFeatures.length} cột)
												</span>
												<div className="flex flex-wrap gap-1 font-mono">
													{selectedFeatures.map((col) => (
														<span
															key={col}
															className="px-1.5 py-0.5 rounded bg-dark-900 border border-dark-700 text-slate-200"
														>
															{col}
														</span>
													))}
												</div>
											</div>
										) : (
											<details className="group">
												<summary className="list-none cursor-pointer flex items-center justify-between text-slate-200">
													<span className="text-slate-400">Đặc trưng sử dụng</span>
													<span className="inline-flex items-center gap-1 font-mono">
														{selectedFeatures.length} cột
														<ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" />
													</span>
												</summary>
												<div className="pt-2 mt-1.5 border-t border-dark-800 flex flex-wrap gap-1 font-mono max-h-32 overflow-y-auto">
													{selectedFeatures.map((col) => (
														<span
															key={col}
															className="px-1.5 py-0.5 rounded bg-dark-900 border border-dark-700 text-slate-300"
														>
															{col}
														</span>
													))}
												</div>
											</details>
										)}
									</div>
								</div>

								<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-2">
									<div className="text-xs font-semibold text-slate-200">
										Siêu tham số
									</div>
									<pre className="text-xs font-mono text-slate-200 overflow-x-auto max-h-48">
										{jsonEditMode
											? rawHyperparamsJson
											: JSON.stringify(hyperparams, null, 2)}
									</pre>
								</div>
							</div>

							<div className="flex items-center justify-between pt-4 border-t border-dark-800">
								<button
									type="button"
									disabled={isSubmitting}
									onClick={() => setCurrentStep('step-model')}
									className="px-4 py-2 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-200 transition flex items-center gap-2 cursor-pointer"
								>
									<ArrowLeft className="w-4 h-4" />
									<span>Quay lại</span>
								</button>

								<button
									type="button"
									disabled={isSubmitting}
									onClick={handleLaunchTraining}
									className="px-5 py-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white text-xs font-bold transition flex items-center gap-2 cursor-pointer"
								>
									{isSubmitting ? (
										<>
											<Loader2 className="w-4 h-4 animate-spin" />
											<span>Đang khởi chạy huấn luyện...</span>
										</>
									) : (
										<>
											<Play className="w-4 h-4" />
											<span>Bắt đầu huấn luyện</span>
										</>
									)}
								</button>
							</div>
						</div>
					)}
				</div>
			</div>

			<ImportCustomModelModal
				isOpen={isImportModalOpen}
				projectId={projectId}
				onClose={() => setIsImportModalOpen(false)}
				onSuccess={(newModel) => {
					setModels((prev) => [newModel, ...prev]);
					handleSelectModel(newModel);
				}}
			/>
		</div>
	);
};
