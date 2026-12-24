import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
	ArrowLeft,
	ArrowRight,
	BrainCircuit,
	CheckCircle2,
	ChevronDown,
	ChevronUp,
	Code2,
	Cpu,
	Database,
	Loader2,
	Play,
	RotateCcw,
	ShieldAlert,
	Sliders,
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

	// Data state
	const [datasets, setDatasets] = useState<DatasetResponse[]>([]);
	const [artifactsByDataset, setArtifactsByDataset] = useState<Record<string, DatasetArtifactResponse[]>>({});
	const [models, setModels] = useState<ModelResponse[]>([]);
	const [isLoadingInit, setIsLoadingInit] = useState<boolean>(true);

	// Form selection state
	const [selectedDatasetId, setSelectedDatasetId] = useState<string>(initialDatasetId);
	const [selectedArtifactId, setSelectedArtifactId] = useState<string>(initialArtifactId);
	const [selectedModelId, setSelectedModelId] = useState<string>(initialModelId);
	const [hyperparams, setHyperparams] = useState<Record<string, any>>({});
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

			// Fetch artifacts for each dataset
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

			// Auto-select dataset & eligible artifact if not pre-filled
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
				// Prefer a dataset that has at least one FEATURE_ENGINEERED or PRE_PROCESSED artifact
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

			// Auto-select model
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

	// Normalize hyperparameter schema (supports both JSON Schema `{ properties: {...} }` and flat dict `{ param: { type, min, max } }`)
	const normalizedHyperparamFields = useMemo(() => {
		if (!selectedModel) {
			return [] as Array<{ key: string; spec: HyperparameterPropertySchema }>;
		}
		const rawSchema = selectedModel.hyperparameter_schema || {};
		const props: Record<string, any> =
			rawSchema.type === 'object' && rawSchema.properties
				? rawSchema.properties
				: rawSchema;

		const keys = new Set<string>([
			...Object.keys(props),
			...Object.keys(selectedModel.default_hyperparameters || {}),
		]);

		return Array.from(keys).map((key) => ({
			key,
			spec: (props[key] || {}) as HyperparameterPropertySchema,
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
		let parsed: any = rawVal;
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
		const currentVal =
			hyperparams[key] ??
			spec.default ??
			selectedModel?.default_hyperparameters?.[key] ??
			'';
		const minVal = spec.minimum ?? spec.min;
		const maxVal = spec.maximum ?? spec.max;
		const isNumeric =
			spec.type === 'integer' ||
			spec.type === 'int' ||
			spec.type === 'number' ||
			spec.type === 'float' ||
			typeof currentVal === 'number';
		const stepVal =
			spec.type === 'number' || spec.type === 'float' ? 'any' : '1';
		const fieldId = `hyperparam-${key}`;

		return (
			<div
				key={key}
				className="p-3 rounded-xl bg-dark-950 border border-dark-800 space-y-1.5"
			>
				<div className="flex items-center justify-between gap-2">
					<label htmlFor={fieldId} className="text-xs font-mono font-semibold text-slate-200">
						{key}
					</label>
					<span className="text-[10px] font-mono text-slate-500">
						{spec.type || typeof currentVal}
						{minVal !== undefined || maxVal !== undefined
							? ` [${minVal ?? '—'}..${maxVal ?? '—'}]`
							: ''}
					</span>
				</div>
				{spec.enum ? (
					<select
						id={fieldId}
						value={String(currentVal)}
						onChange={(e) => handleParamValueChange(key, e.target.value, spec)}
						className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none"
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
						className="w-full px-2.5 py-1.5 bg-dark-900 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none"
					/>
				)}
				{spec.description && (
					<p className="text-[10px] text-slate-400 leading-snug">{spec.description}</p>
				)}
			</div>
		);
	};

	const steps: PipelineStep[] = [
		{
			id: 'step-data',
			stepNumber: 1,
			label: '1. Dữ liệu huấn luyện',
			description: 'Chọn artifact FEATURE_ENGINEERED',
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
			label: '2. Algorithm & Hyperparameters',
			description: 'Cấu hình mô hình & siêu tham số',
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
			label: '3. Review & Launch',
			description: 'Xác nhận & khởi chạy lượt huấn luyện',
			state: currentStep === 'step-review' ? 'active' : 'locked',
		},
	];

	const handleLaunchTraining = async () => {
		if (!selectedArtifactId) {
			setErrorMsg('Vui lòng chọn một DatasetArtifact hợp lệ ở trạng thái FEATURE_ENGINEERED hoặc PRE_PROCESSED.');
			return;
		}
		if (!selectedModelId) {
			setErrorMsg('Vui lòng chọn một mô hình học máy từ Model Registry.');
			return;
		}
		if (selectedFeatures !== null && selectedFeatures.length === 0) {
			setErrorMsg('Vui lòng chọn ít nhất 1 đặc trưng hợp lệ để huấn luyện.');
			return;
		}

		let finalHyperparams = hyperparams;
		if (jsonEditMode) {
			try {
				finalHyperparams = JSON.parse(rawHyperparamsJson);
			} catch {
				setErrorMsg('Cấu hình JSON Hyperparameters không hợp lệ.');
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
		} catch (err: any) {
			setErrorMsg(err?.message || 'Khởi chạy huấn luyện mô hình thất bại.');
		} finally {
			setIsSubmitting(false);
		}
	};

	return (
		<div className="flex-1 flex flex-col h-full overflow-hidden bg-dark-950">
			<PageHeader
				title="Trình huấn luyện mô hình"
				subtitle="Chọn tập dữ liệu FEATURE_ENGINEERED, cấu hình siêu tham số và thực thi huấn luyện mô hình"
				badge="Huấn luyện mô hình"
				badgeColor="blue"
				breadcrumbs={[
					{ label: currentProject?.project_name || 'Project' },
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
						<span>Quay lại trung tâm mô hình</span>
					</button>
				}
			/>

			{/* Stepper */}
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

			{/* Main Wizard Body */}
			<div className="flex-1 overflow-y-auto p-6">
				<div className="max-w-5xl mx-auto space-y-5">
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
							<span>Đang tải danh mục artifact tập dữ liệu và sổ đăng ký mô hình...</span>
						</div>
					) : currentStep === 'step-data' ? (
						/* STEP 1: TRAINING DATA */
						<div className="bg-dark-900 border border-dark-800 rounded-xl p-6 space-y-5">
							<div className="flex items-center gap-2.5 border-b border-dark-800 pb-3">
								<Database className="w-4 h-4 text-brand-400" />
								<h2 className="text-sm font-bold text-slate-100">
									Bước 1: Chọn Tập dữ liệu Huấn luyện (FEATURE_ENGINEERED / PRE_PROCESSED)
								</h2>
							</div>

							<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
								<div>
									<label className="block text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-1.5">
										Chọn tập dữ liệu trong dự án
									</label>
									<select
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
													({ds.artifacts_count} artifacts)
													{ds.dataset_purpose === 'INFERENCE' ? ' [Inference · Đã phản hồi nhãn]' : ''}
												</option>
											))}
									</select>
								</div>

								<div>
									<label className="block text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-1.5">
										Chọn phiên bản artifact (dataset_artifact_id)
									</label>
									<select
										value={selectedArtifactId}
										onChange={(e) => {
											setSelectedArtifactId(e.target.value);
											setSelectedFeatures(null);
										}}
										disabled={!selectedDatasetId}
										className="w-full px-3 py-2.5 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none disabled:opacity-50"
									>
										<option value="">-- Chọn artifact FEATURE_ENGINEERED --</option>
										{eligibleArtifacts.map((art) => (
											<option key={art.artifact_id} value={art.artifact_id}>
												[{art.pipeline_stage}] {art.artifact_id.slice(0, 8)}... ({art.row_count ?? '—'} rows · {art.column_count ?? '—'} cols)
											</option>
										))}
									</select>
								</div>
							</div>

							{selectedDatasetId && eligibleArtifacts.length === 0 && (
								<div className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-300 flex items-center justify-between gap-4">
									<span>
										Tập dữ liệu này chưa có artifact nào đạt trạng thái <strong className="font-mono">FEATURE_ENGINEERED</strong>. Vui lòng thực hiện Schema Mapping & Feature Engineering trước.
									</span>
									<button
										type="button"
										onClick={() => navigate(`/datasets/${selectedDatasetId}`)}
										className="px-3 py-1.5 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 font-semibold shrink-0"
									>
										Mở pipeline dữ liệu →
									</button>
								</div>
							)}

							{selectedArtifact && (
								<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-3">
									<div className="flex items-center justify-between">
										<span className="text-xs font-bold text-slate-200 flex items-center gap-2">
											<CheckCircle2 className="w-4 h-4 text-emerald-400" />
											Thông tin artifact đã chọn
										</span>
										<span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-purple-500/15 text-purple-400 border border-purple-500/30">
											{selectedArtifact.pipeline_stage}
										</span>
									</div>
									<div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
										<div className="p-2.5 rounded-lg bg-dark-900 border border-dark-800">
											<div className="text-[10px] text-slate-400">Artifact ID</div>
											<div className="font-mono text-slate-100 mt-0.5 truncate" title={selectedArtifact.artifact_id}>
												{selectedArtifact.artifact_id}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-900 border border-dark-800">
											<div className="text-[10px] text-slate-400">Row Count</div>
											<div className="font-mono font-bold text-slate-100 mt-0.5">
												{selectedArtifact.row_count?.toLocaleString() ?? '—'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-900 border border-dark-800">
											<div className="text-[10px] text-slate-400">Column Count</div>
											<div className="font-mono font-bold text-slate-100 mt-0.5">
												{selectedArtifact.column_count ?? '—'}
											</div>
										</div>
										<div className="p-2.5 rounded-lg bg-dark-900 border border-dark-800">
											<div className="text-[10px] text-slate-400">Target Column</div>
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
									className="px-4 py-2 rounded-xl bg-brand-500 hover:bg-brand-600 disabled:opacity-40 text-white text-xs font-semibold transition flex items-center gap-2"
								>
									<span>Tiếp theo: thuật toán & siêu tham số</span>
									<ArrowRight className="w-4 h-4" />
								</button>
							</div>
						</div>
					) : currentStep === 'step-model' ? (
						/* STEP 2: ALGORITHM & HYPERPARAMETERS */
						<div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
							{/* Left Column: Algorithm Catalog (5 cols) */}
							<div className="lg:col-span-5 bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-4">
								<div className="flex items-center justify-between border-b border-dark-800 pb-3">
									<div className="flex items-center gap-2">
										<BrainCircuit className="w-4 h-4 text-brand-400" />
										<h2 className="text-xs font-bold uppercase tracking-wider text-slate-200">
											Algorithm Catalog ({models.length})
										</h2>
									</div>
									<button
										type="button"
										onClick={() => setIsImportModalOpen(true)}
										className="text-[11px] font-semibold text-brand-400 hover:text-brand-300 flex items-center gap-1"
									>
										<Code2 className="w-3.5 h-3.5" />
										<span>+ Nhập plugin</span>
									</button>
								</div>

								<div className="space-y-2.5 max-h-[420px] overflow-y-auto pr-1">
									{models.map((m) => {
										const isSelected = m.model_id === selectedModelId;
										return (
											<button
												key={m.model_id}
												type="button"
												onClick={() => handleSelectModel(m)}
												className={`w-full p-3.5 rounded-xl border text-left transition ${
													isSelected
														? 'bg-brand-500/15 border-brand-500/50 shadow-glow-blue'
														: 'bg-dark-950 border-dark-800 hover:border-dark-700'
												}`}
											>
												<div className="flex items-center justify-between gap-2">
													<span className="text-xs font-bold text-slate-100">
														{m.display_name || m.model_name}
													</span>
													<span
														className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold ${
															m.execution_type === 'BUILTIN'
																? 'bg-brand-500/15 text-brand-400 border border-brand-500/30'
																: 'bg-purple-500/15 text-purple-400 border border-purple-500/30'
														}`}
													>
														{m.execution_type}
													</span>
												</div>
												<div className="text-[11px] font-mono text-slate-400 mt-0.5">
													{m.model_name}
												</div>
												{m.description && (
													<p className="text-[11px] text-slate-400 mt-1.5 line-clamp-2">
														{m.description}
													</p>
												)}
											</button>
										);
									})}
								</div>
							</div>

							{/* Right Column: Hyperparameters Form (7 cols) */}
							<div className="lg:col-span-7 bg-dark-900 border border-dark-800 rounded-xl p-5 flex flex-col justify-between space-y-5">
								<div className="space-y-4">
									<div className="flex items-center justify-between border-b border-dark-800 pb-3">
										<div className="flex items-center gap-2">
											<Sliders className="w-4 h-4 text-brand-400" />
											<h2 className="text-xs font-bold uppercase tracking-wider text-slate-200">
												Cấu hình siêu tham số
											</h2>
										</div>
										<div className="flex items-center gap-2">
											<button
												type="button"
												onClick={() => setJsonEditMode(!jsonEditMode)}
												className="px-2.5 py-1 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-[11px] font-mono text-slate-300 transition"
											>
												{jsonEditMode ? 'Chế độ biểu mẫu' : '{ } Chỉnh sửa JSON'}
											</button>
											<button
												type="button"
												onClick={handleResetHyperparams}
												className="px-2.5 py-1 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-[11px] text-slate-300 transition flex items-center gap-1"
											>
												<RotateCcw className="w-3 h-3" />
												<span>Đặt lại mặc định</span>
											</button>
										</div>
									</div>

									{selectedModel && (
										<div className="p-3 rounded-xl bg-dark-950 border border-dark-800 text-[11px] text-slate-400">
											<strong className="text-slate-200">Model-Owned Normalization:</strong> Mô hình{' '}
											<span className="font-mono text-brand-400">{selectedModel.model_name}</span> tự động đóng gói bước chuẩn hóa đặc trưng (<span className="font-mono text-slate-300">preprocessor.joblib</span>) cùng tệp trọng số để đảm bảo đồng bộ tuyệt đối khi suy diễn.
										</div>
									)}

									{jsonEditMode ? (
										<div>
											<label className="block text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-1.5">
												JSON siêu tham số
											</label>
											<textarea
												rows={10}
												value={rawHyperparamsJson}
												onChange={(e) => setRawHyperparamsJson(e.target.value)}
												className="w-full p-3 bg-dark-950 border border-dark-700 rounded-xl text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none"
											/>
										</div>
									) : normalizedHyperparamFields.length === 0 ? (
										<div className="p-6 text-center text-xs text-slate-400 bg-dark-950 rounded-xl border border-dark-800">
											Mô hình này không khai báo schema siêu tham số cố định. Bạn có thể chuyển sang chế độ{' '}
											<button
												type="button"
												onClick={() => setJsonEditMode(true)}
												className="text-brand-400 underline font-mono"
											>
												{'{ } Edit JSON'}
											</button>{' '}
											để truyền tham số tùy chỉnh.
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
														onClick={() => setShowAdvancedHyperparams(!showAdvancedHyperparams)}
														className="w-full px-3 py-2 rounded-xl bg-dark-950 hover:bg-dark-850 border border-dark-800 text-xs font-semibold text-slate-200 flex items-center justify-between transition"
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

									<TrainingPreprocessingSection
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

								<div className="flex items-center justify-between pt-4 border-t border-dark-800">
									<button
										type="button"
										onClick={() => setCurrentStep('step-data')}
										className="px-4 py-2 rounded-xl bg-dark-800 hover:bg-dark-700 text-xs font-medium text-slate-300 transition flex items-center gap-2"
									>
										<ArrowLeft className="w-4 h-4" />
										<span>Quay lại</span>
									</button>
									<button
										type="button"
										disabled={!selectedModelId}
										onClick={() => setCurrentStep('step-review')}
										className="px-4 py-2 rounded-xl bg-brand-500 hover:bg-brand-600 disabled:opacity-40 text-white text-xs font-semibold transition flex items-center gap-2"
									>
										<span>Tiếp theo: xem lại & khởi chạy</span>
										<ArrowRight className="w-4 h-4" />
									</button>
								</div>
							</div>
						</div>
					) : (
						/* STEP 3: REVIEW & LAUNCH */
						<div className="bg-dark-900 border border-dark-800 rounded-xl p-6 space-y-5">
							<div className="flex items-center gap-2.5 border-b border-dark-800 pb-3">
								<Play className="w-4 h-4 text-emerald-400" />
								<h2 className="text-sm font-bold text-slate-100">
									Bước 3: Kiểm tra cấu hình & khởi chạy huấn luyện
								</h2>
							</div>

							<div>
								<label
									htmlFor="training-run-name-input"
									className="block text-[11px] font-bold uppercase tracking-wider text-slate-400 mb-1.5"
								>
									Tên lần chạy huấn luyện (run_name)
								</label>
								<input
									id="training-run-name-input"
									type="text"
									value={runName}
									onChange={(e) => setRunName(e.target.value)}
									placeholder="Ví dụ: rf-fraud-baseline-v1"
									className="w-full max-w-md px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-xs font-mono text-slate-100 focus:border-brand-500 focus:outline-none"
								/>
							</div>

							<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-3">
								<div className="flex items-center justify-between gap-2">
									<div className="flex items-center gap-2 text-[11px] font-bold uppercase tracking-wider text-slate-400">
										<Cpu className="w-3.5 h-3.5 text-brand-400" />
										<span>Môi trường tính toán (compute_target)</span>
									</div>
									{isLoadingComputeTargets && (
										<span className="inline-flex items-center gap-1.5 text-[11px] text-slate-400">
											<Loader2 className="w-3 h-3 animate-spin" />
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
													display_name: 'Local / Dedicated Worker',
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
												className={`p-3 rounded-xl border text-left transition ${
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
														className={`text-[10px] font-semibold px-1.5 py-0.5 rounded ${
															target.available
																? 'bg-emerald-500/15 text-emerald-300'
																: 'bg-slate-700/50 text-slate-400'
														}`}
													>
														{target.available ? 'Khả dụng' : 'Không khả dụng'}
													</span>
												</div>
												{target.reason && (
													<p className="text-[11px] text-slate-400 mt-1 leading-snug">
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
												Đề xuất tự động: <span className="font-mono text-brand-300">{computeRecommendation.resolved_target}</span>
												{' '}({computeRecommendation.resource_tier.toUpperCase()})
											</div>
											<div className="text-slate-300">
												{computeRecommendation.selection_reason}
											</div>
										</div>
									</div>
								)}
							</div>

							<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
								<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-2.5 text-xs">
									<div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
										Tập dữ liệu & Mô hình
									</div>
									<div className="flex justify-between">
										<span className="text-slate-400">Dataset:</span>
										<span className="font-semibold text-slate-100">
											{selectedDataset?.display_name || selectedDataset?.dataset_name || '—'}
										</span>
									</div>
									<div className="flex justify-between">
										<span className="text-slate-400">Artifact ID:</span>
										<span className="font-mono text-slate-200">
											{selectedArtifact?.artifact_id.slice(0, 12)}... ({selectedArtifact?.pipeline_stage})
										</span>
									</div>
									<div className="flex justify-between">
										<span className="text-slate-400">Target Model:</span>
										<span className="font-semibold text-brand-400">
											{selectedModel?.display_name || selectedModel?.model_name}
										</span>
									</div>
									<div className="flex justify-between">
										<span className="text-slate-400">Execution Type:</span>
										<span className="font-mono text-slate-200">
											{selectedModel?.execution_type}
										</span>
									</div>
								</div>

								<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-2">
									<div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
										Hyperparameters (hyperparameters)
									</div>
									<pre className="text-[11px] font-mono text-slate-200 overflow-x-auto max-h-36">
										{jsonEditMode
											? rawHyperparamsJson
											: JSON.stringify(hyperparams, null, 2)}
									</pre>
								</div>
							</div>

							<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 space-y-2 text-xs">
								<div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">
									Tiền xử lý &amp; Ablation đặc trưng
								</div>
								<div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
									<div>
										<span className="text-slate-400">Scaler:</span>{' '}
										<span className="font-mono text-slate-100">{preprocessingConfig.scaler}</span>
									</div>
									<div>
										<span className="text-slate-400">Encoder:</span>{' '}
										<span className="font-mono text-slate-100">
											{preprocessingConfig.categorical_encoder}
										</span>
									</div>
									<div>
										<span className="text-slate-400">Giảm chiều:</span>{' '}
										<span className="font-mono text-slate-100">
											{preprocessingConfig.dim_reduction.method}
										</span>
									</div>
									<div>
										<span className="text-slate-400">Resampling:</span>{' '}
										<span className="font-mono text-slate-100">
											{selectedModel?.training_capabilities?.supports_resampling === false
												? 'none (khóa)'
												: preprocessingConfig.resampling.method}
										</span>
									</div>
								</div>
								<div className="text-[11px] text-slate-300">
									<span className="text-slate-400">Đặc trưng sử dụng:</span>{' '}
									<span className="font-mono">
										{selectedFeatures === null
											? 'Toàn bộ đặc trưng ML hợp lệ'
											: `${selectedFeatures.length} cột (${selectedFeatures.join(', ')})`}
									</span>
								</div>
							</div>

							<div className="flex items-center justify-between pt-4 border-t border-dark-800">
								<button
									type="button"
									disabled={isSubmitting}
									onClick={() => setCurrentStep('step-model')}
									className="px-4 py-2 rounded-xl bg-dark-800 hover:bg-dark-700 text-xs font-medium text-slate-300 transition flex items-center gap-2"
								>
									<ArrowLeft className="w-4 h-4" />
									<span>Quay lại</span>
								</button>

								<button
									type="button"
									disabled={isSubmitting}
									onClick={handleLaunchTraining}
									className="px-5 py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white text-xs font-bold shadow-glow-green transition flex items-center gap-2"
								>
									{isSubmitting ? (
										<>
											<Loader2 className="w-4 h-4 animate-spin" />
											<span>Đang thực thi huấn luyện mô hình...</span>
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
