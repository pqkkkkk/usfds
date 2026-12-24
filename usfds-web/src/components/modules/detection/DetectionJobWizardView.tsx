import { useState, useEffect, useMemo, useRef, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
	ArrowLeft,
	ArrowRight,
	Play,
	Database,
	FileSpreadsheet,
	UploadCloud,
	Cpu,
	ShieldCheck,
	Sliders,
	CheckCircle2,
	AlertTriangle,
	Loader2,
	Trash2,
	Lock,
} from 'lucide-react';
import { PageHeader } from '../../layout/PageHeader';
import { WorkspaceStepper } from '../../layout/WorkspaceStepper';
import type { PipelineStep } from '../../layout/WorkspaceStepper';
import { datasetApi, ruleApi, detectionApi, storageApi } from '@/api';
import {
	useActorContext,
	useApprovedProjectModels,
	useProject,
	useProjectDecisionPolicy,
} from '@/hooks';
import { useFeatureCatalog } from '@/hooks/useFeatures';
import { DecisionPolicyEditor } from './DecisionPolicyEditor';
import type {
	DatasetArtifactResponse,
	DatasetResponse,
	DecisionPolicyConfig,
	RuleResponse,
} from '@/types';

type InputSourceOption = 'RAW_ARTIFACT' | 'FILE_PATH';

interface RawArtifactOptionItem {
	dataset: DatasetResponse;
	artifact: DatasetArtifactResponse;
}

export function DetectionJobWizardView() {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const { currentProject } = useProject();
	const projectId = currentProject?.project_id || '';
	const { canAccessRecord } = useActorContext(projectId);
	const canUpdateProject = canAccessRecord(
		'updateProject',
		currentProject?.user_id,
		currentProject?.project_id
	);

	const [activeStep, setActiveStep] = useState<'source' | 'engine' | 'policy'>('source');
	const [sourceOption, setSourceOption] = useState<InputSourceOption>('RAW_ARTIFACT');
	const [selectedRawArtifactId, setSelectedRawArtifactId] = useState<string>('');

	// Option 2: Direct file path state
	const [inputFilePath, setInputFilePath] = useState<string>('');
	const [selectedRawFile, setSelectedRawFile] = useState<File | null>(null);
	const [selectedFileInfo, setSelectedFileInfo] = useState<{
		name: string;
		size: string;
		path: string;
	} | null>(null);
	const fileInputRef = useRef<HTMLInputElement>(null);

	// Step 2 & 3: Pluggable 3-layer DecisionPolicy state
	const { policy: projectDefaultPolicy } = useProjectDecisionPolicy(projectId);
	const [editedPolicyState, setEditedPolicyState] = useState<{
		projectId: string;
		policy: DecisionPolicyConfig;
	} | null>(null);
	const decisionPolicy =
		editedPolicyState && editedPolicyState.projectId === projectId
			? editedPolicyState.policy
			: projectDefaultPolicy;
	const setDecisionPolicy = useCallback(
		(next: DecisionPolicyConfig) => {
			setEditedPolicyState({ projectId, policy: next });
		},
		[projectId]
	);
	const [saveAsProjectDefault, setSaveAsProjectDefault] = useState<boolean>(false);
	const [jobName, setJobName] = useState<string>('');
	const [errorMsg, setErrorMsg] = useState<string | null>(null);

	// 1. Fetch Project Datasets & their RAW Artifacts
	const { data: rawArtifactsList = [], isLoading: isLoadingArtifacts } = useQuery({
		queryKey: ['project-raw-artifacts', projectId],
		queryFn: async (): Promise<RawArtifactOptionItem[]> => {
			if (!projectId) {
				return [];
			}
			const dsRes = await datasetApi.listDatasets(projectId);
			const datasets = dsRes.data?.items || [];
			const details = await Promise.allSettled(
				datasets.map((d) => datasetApi.getDatasetDetail(d.dataset_id, projectId))
			);
			const items: RawArtifactOptionItem[] = [];
			for (const settled of details) {
				if (settled.status !== 'fulfilled' || !settled.value.data) {
					continue;
				}
				const { dataset, artifacts } = settled.value.data;
				const rawArts = (artifacts || []).filter(
					(a) => a.pipeline_stage === 'RAW'
				);
				for (const rawArt of rawArts) {
					items.push({ dataset, artifact: rawArt });
				}
			}
			return items;
		},
		enabled: Boolean(projectId),
	});

	// Auto-select first RAW artifact when loaded
	useEffect(() => {
		if (!selectedRawArtifactId && rawArtifactsList.length > 0) {
			setSelectedRawArtifactId(rawArtifactsList[0].artifact.artifact_id);
		}
	}, [rawArtifactsList, selectedRawArtifactId]);

	// 2. Fetch Approved ModelVersions in Project
	const { data: approvedModelsList = [], isLoading: isLoadingModels } =
		useApprovedProjectModels(projectId);

	// 3. Fetch Active Project Rules
	const { data: activeRulesRes, isLoading: isLoadingRules } = useQuery({
		queryKey: ['project-active-rules', projectId],
		queryFn: () => ruleApi.listRules(projectId, 'ACTIVE'),
		enabled: Boolean(projectId),
	});

	const activeRules: RuleResponse[] = useMemo(() => {
		return activeRulesRes?.data?.items || [];
	}, [activeRulesRes]);

	const { data: projectFeatures = [] } = useFeatureCatalog(projectId, {
		include_builtin: true,
		limit: 200,
	});

	const ruleOnlyLabelWarnings = useMemo(() => {
		if (decisionPolicy.models.length > 0 || !decisionPolicy.use_rules) {
			return [] as string[];
		}
		const labelFeatureKeys = projectFeatures
			.filter((f) => f.requires_label)
			.map((f) => f.feature_key);
		if (labelFeatureKeys.length === 0) return [] as string[];

		const warnings: string[] = [];
		for (const rule of activeRules) {
			const serialized = JSON.stringify(rule.current_version?.condition || {});
			for (const fk of labelFeatureKeys) {
				if (serialized.includes(`enriched.${fk}`)) {
					warnings.push(`${rule.rule_code} → enriched.${fk}`);
				}
			}
		}
		return warnings;
	}, [decisionPolicy.models.length, decisionPolicy.use_rules, activeRules, projectFeatures]);

	const selectedRawArtifactItem = useMemo(() => {
		return (
			rawArtifactsList.find(
				(item) => item.artifact.artifact_id === selectedRawArtifactId
			) || null
		);
	}, [rawArtifactsList, selectedRawArtifactId]);

	// Auto-generate suggested job name
	useEffect(() => {
		if (!jobName) {
			const dateTag = new Date().toISOString().slice(0, 10);
			setJobName(`batch-scan-${dateTag}`);
		}
	}, [jobName]);

	// File selection handlers for Option 2
	const handleFileSelected = useCallback(
		(selected: File) => {
			const sizeMb = (selected.size / (1024 * 1024)).toFixed(2);
			let desktopNativePath = '';
			if (window.electronAPI?.getPathForFile) {
				try {
					desktopNativePath = window.electronAPI.getPathForFile(selected) || '';
				} catch {
					// Ignore fallback
				}
			}
			if (!desktopNativePath) {
				desktopNativePath = (selected as unknown as { path?: string }).path || '';
			}
			const resolvedPath =
				desktopNativePath && desktopNativePath.length > 0
					? desktopNativePath
					: '';

			setSelectedRawFile(selected);
			setSelectedFileInfo({
				name: selected.name,
				size: `${sizeMb} MB`,
				path: resolvedPath || selected.name,
			});
			setInputFilePath(resolvedPath);
			setErrorMsg(null);
		},
		[]
	);

	const handleBrowseNativeFile = useCallback(async () => {
		if (window.electronAPI?.openFileDialog) {
			try {
				const selectedPath = await window.electronAPI.openFileDialog({
					title: 'Chọn tệp lô giao dịch để phát hiện',
					filters: [
						{
							name: 'Tệp giao dịch (*.csv, *.parquet, *.pq, *.json)',
							extensions: ['csv', 'parquet', 'pq', 'json'],
						},
						{ name: 'All Files (*.*)', extensions: ['*'] },
					],
				});
				if (selectedPath) {
					const fileName = selectedPath.split(/[/\\]/).pop() || 'batch.csv';
					setSelectedRawFile(null);
					setSelectedFileInfo({
						name: fileName,
						size: 'Tệp trên máy cục bộ',
						path: selectedPath,
					});
					setInputFilePath(selectedPath);
					setErrorMsg(null);
					return;
				}
			} catch {
				// Fallback to fileInputRef
			}
		}
		fileInputRef.current?.click();
	}, []);

	const startJobMutation = useMutation({
		mutationFn: async () => {
			const isArtifact = sourceOption === 'RAW_ARTIFACT';
			const resolvedInputFilePath = !isArtifact
				? await storageApi.resolveStoragePath({
						file: selectedRawFile,
						filePath: inputFilePath.trim(),
						purpose: 'detection_input',
						projectId,
					})
				: null;
			const primaryModel = decisionPolicy.models[0];
			const res = await detectionApi.startJob({
				project_id: projectId,
				target_artifact_id: isArtifact ? selectedRawArtifactId : null,
				input_file_path: resolvedInputFilePath,
				model_version_id: primaryModel ? primaryModel.model_version_id : null,
				use_rules: decisionPolicy.use_rules,
				score_threshold: primaryModel?.threshold ?? null,
				decision_policy: decisionPolicy,
				save_as_project_default: Boolean(canUpdateProject && saveAsProjectDefault),
				job_name: jobName.trim() || undefined,
				created_by: 'analyst',
			});
			if (!res.success || !res.data) {
				throw new Error(res.error || 'Không khởi chạy được phiên phát hiện.');
			}
			return res.data;
		},
		onSuccess: (createdJob) => {
			queryClient.invalidateQueries({ queryKey: ['detection-jobs', projectId] });
			queryClient.invalidateQueries({ queryKey: ['project-decision-policy', projectId] });
			navigate(`/detection/jobs/${createdJob.job_id}`);
		},
		onError: (err: Error) => {
			setErrorMsg(err.message || 'Lỗi khi khởi chạy phiên phát hiện.');
		},
	});

	const canProceedFromSource =
		sourceOption === 'RAW_ARTIFACT'
			? Boolean(selectedRawArtifactId)
			: Boolean(selectedRawFile || inputFilePath.trim());

	const canProceedFromEngine =
		decisionPolicy.models.length > 0 ||
		(decisionPolicy.use_rules && activeRules.length > 0) ||
		decisionPolicy.use_blacklist;

	const wizardSteps: PipelineStep[] = [
		{
			id: 'source',
			stepNumber: 1,
			label: 'Nguồn dữ liệu đầu vào',
			description: 'Artifact RAW hoặc tải tệp lên',
			state:
				activeStep === 'source'
					? 'active'
					: canProceedFromSource
						? 'completed'
						: 'locked',
		},
		{
			id: 'engine',
			stepNumber: 2,
			label: 'Động cơ phát hiện kết hợp',
			description: 'Mô hình AI & luật đang hoạt động',
			state:
				activeStep === 'engine'
					? 'active'
					: activeStep === 'policy'
						? 'completed'
						: canProceedFromSource
							? 'completed'
							: 'locked',
		},
		{
			id: 'policy',
			stepNumber: 3,
			label: 'Chính sách quyết định & khởi chạy',
			description: 'Ngưỡng điểm & thực thi',
			state:
				activeStep === 'policy'
					? 'active'
					: canProceedFromSource && canProceedFromEngine
						? 'completed'
						: 'locked',
		},
	];

	return (
		<div className="flex-1 flex flex-col overflow-hidden bg-dark-950">
			<WorkspaceStepper
				steps={wizardSteps}
				currentStepId={activeStep}
				onSelectStep={(stepId) => {
					if (stepId === 'source') {
						setActiveStep('source');
					} else if (stepId === 'engine' && canProceedFromSource) {
						setActiveStep('engine');
					} else if (
						stepId === 'policy' &&
						canProceedFromSource &&
						canProceedFromEngine
					) {
						setActiveStep('policy');
					}
				}}
			/>

			<PageHeader
				title="Bắt đầu phiên phát hiện gian lận"
				badgeColor="blue"
				breadcrumbs={[
					{ label: 'Các phiên phát hiện', onClick: () => navigate('/detection') },
					{ label: 'Phiên phát hiện mới' },
				]}
				actions={
					<button
						type="button"
						onClick={() => navigate('/detection')}
						className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-300 flex items-center gap-1.5 transition"
					>
						<ArrowLeft className="w-3.5 h-3.5" />
						Quay lại trung tâm phiên
					</button>
				}
			/>

			<div className="flex-1 overflow-y-auto p-6">
				<div className="max-w-4xl mx-auto space-y-6">
					{errorMsg && (
						<div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-start gap-2.5">
							<AlertTriangle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
							<span>{errorMsg}</span>
						</div>
					)}

					{/* STEP 1: INPUT DATA SOURCE */}
					{activeStep === 'source' && (
						<div className="space-y-5">
							{/* Dual-Option Selector Cards */}
							<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
								<button
									type="button"
									onClick={() => {
										setSourceOption('RAW_ARTIFACT');
										setErrorMsg(null);
									}}
									className={`p-4 rounded-xl border text-left transition flex items-start gap-3.5 ${sourceOption === 'RAW_ARTIFACT'
										? 'bg-brand-500/10 border-brand-500/60 shadow-lg shadow-brand-500/5'
										: 'bg-dark-900 border-dark-800 hover:border-dark-700'
										}`}
								>
									<div
										className={`w-10 h-10 rounded-xl flex items-center justify-center shrink-0 ${sourceOption === 'RAW_ARTIFACT'
											? 'bg-brand-500/20 text-brand-400 border border-brand-500/40'
											: 'bg-dark-850 text-slate-400 border border-dark-700'
											}`}
									>
										<Database className="w-5 h-5" />
									</div>
									<div>
										<div className="flex items-center gap-2">
											<span className="text-xs font-bold text-slate-100">
												Lựa chọn 1: Tập dữ liệu có sẵn
											</span>
										</div>
									</div>
								</button>

								<button
									type="button"
									onClick={() => {
										setSourceOption('FILE_PATH');
										setErrorMsg(null);
									}}
									className={`p-4 rounded-xl border text-left transition flex items-start gap-3.5 ${sourceOption === 'FILE_PATH'
										? 'bg-brand-500/10 border-brand-500/60 shadow-lg shadow-brand-500/5'
										: 'bg-dark-900 border-dark-800 hover:border-dark-700'
										}`}
								>
									<div
										className={`w-10 h-10 rounded-xl flex items-center justify-center shrink-0 ${sourceOption === 'FILE_PATH'
											? 'bg-brand-500/20 text-brand-400 border border-brand-500/40'
											: 'bg-dark-850 text-slate-400 border border-dark-700'
											}`}
									>
										<UploadCloud className="w-5 h-5" />
									</div>
									<div>
										<div className="flex items-center gap-2">
											<span className="text-xs font-bold text-slate-100">
												Lựa chọn 2: Tải tập dữ liệu lên
											</span>
										</div>
									</div>
								</button>
							</div>

							{/* Option 1 Content: RAW DatasetArtifact Picker */}
							{sourceOption === 'RAW_ARTIFACT' && (
								<div className="p-5 rounded-xl bg-dark-900 border border-dark-800 space-y-4">
									<div className="flex items-center justify-between">
										<div>
											<h3 className="text-xs font-bold uppercase tracking-wider text-slate-300">
												Chọn artifact tập dữ liệu RAW của dự án
											</h3>
											<p className="text-[11px] text-slate-400 mt-0.5">
												Chỉ artifact tập dữ liệu ở giai đoạn{' '}
												<code className="text-sky-400 font-mono">RAW</code> mới đủ điều kiện chạy phát hiện theo lô đầu cuối.
											</p>
										</div>
										<span className="text-[11px] font-mono text-slate-400 whitespace-nowrap">
											{rawArtifactsList.length} artifact RAW khả dụng
										</span>
									</div>

									{isLoadingArtifacts ? (
										<div className="p-8 text-center text-xs text-slate-400 flex items-center justify-center gap-2">
											<Loader2 className="w-4 h-4 animate-spin text-brand-400" />
											<span>Đang tải artifact tập dữ liệu RAW...</span>
										</div>
									) : rawArtifactsList.length === 0 ? (
										<div className="p-6 rounded-xl bg-dark-950 border border-dark-800 text-center space-y-2">
											<p className="text-xs font-medium text-slate-300">
												Dự án hiện chưa có DatasetArtifact nào ở bước RAW.
											</p>
											<p className="text-[11px] text-slate-500">
												Bạn có thể chuyển sang{' '}
												<button
													type="button"
													onClick={() => setSourceOption('FILE_PATH')}
													className="text-brand-400 underline font-medium"
												>
													Lựa chọn 2: Tải tệp trực tiếp / đường dẫn tệp
												</button>{' '}
												để chọn tệp trực tiếp ngay tại đây.
											</p>
										</div>
									) : (
										<div className="grid grid-cols-1 gap-2.5 max-h-72 overflow-y-auto pr-1">
											{rawArtifactsList.map(({ dataset, artifact }) => {
												const isSelected =
													selectedRawArtifactId === artifact.artifact_id;
												return (
													<div
														key={artifact.artifact_id}
														onClick={() =>
															setSelectedRawArtifactId(artifact.artifact_id)
														}
														className={`p-3.5 rounded-xl border cursor-pointer transition flex items-center justify-between ${isSelected
															? 'bg-brand-500/10 border-brand-500/50'
															: 'bg-dark-950/70 border-dark-800 hover:border-dark-700'
															}`}
													>
														<div className="flex items-center gap-3">
															<div
																className={`w-8 h-8 rounded-lg flex items-center justify-center ${isSelected
																	? 'bg-brand-500/20 text-brand-400'
																	: 'bg-dark-850 text-slate-400'
																	}`}
															>
																<Database className="w-4 h-4" />
															</div>
															<div>
																<div className="flex items-center gap-2">
																	<span className="text-xs font-semibold text-slate-100">
																		{dataset.display_name || dataset.dataset_name}
																	</span>
																	<span className="px-1.5 py-0.5 rounded text-[10px] font-mono bg-sky-500/15 text-sky-300 border border-sky-500/30">
																		RAW
																	</span>
																</div>
																<div className="text-[11px] text-slate-500 font-mono mt-0.5">
																	Artifact ID: {artifact.artifact_id.slice(0, 12)}... •Path:{' '}
																	{artifact.storage_path.split(/[/\\]/).pop()}
																</div>
															</div>
														</div>

														<div className="text-right font-mono text-xs">
															<div className="text-slate-200 font-semibold">
																{(artifact.row_count || 0).toLocaleString()} rows
															</div>
															<div className="text-[10px] text-slate-500">
																{artifact.column_count || 0} cols
															</div>
														</div>
													</div>
												);
											})}
										</div>
									)}
								</div>
							)}

							{/* Option 2 Content: File Upload / File Path */}
							{sourceOption === 'FILE_PATH' && (
								<div className="p-5 rounded-xl bg-dark-900 border border-dark-800 space-y-4">
									<div className="flex items-center justify-between">
										<div>
											<h3 className="text-xs font-bold uppercase tracking-wider text-slate-300">
												Tải tệp giao dịch trực tiếp
											</h3>
											<p className="text-[11px] text-slate-400 mt-0.5">
												Chọn tệp từ máy tính hoặc nhập đường dẫn tệp (`.csv`, `.parquet`, `.pq`, `.json`).
											</p>
										</div>
										{currentProject?.is_schema_locked && (
											<span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-emerald-500/10 border border-emerald-500/30 text-[10px] font-mono text-emerald-300">
												<Lock className="w-3 h-3" />
												Đã kiểm tra theo lược đồ RAW của dự án
											</span>
										)}
									</div>

									{/* Drag & Drop Picker */}
									<div
										onClick={() => handleBrowseNativeFile()}
										onDragOver={(e) => {
											e.preventDefault();
											e.stopPropagation();
										}}
										onDrop={(e) => {
											e.preventDefault();
											e.stopPropagation();
											if (e.dataTransfer.files && e.dataTransfer.files[0]) {
												handleFileSelected(e.dataTransfer.files[0]);
											}
										}}
										className="border-2 border-dashed border-dark-700 hover:border-brand-500/60 bg-dark-950/60 hover:bg-brand-500/5 rounded-xl p-6 text-center cursor-pointer transition group"
									>
										<input
											type="file"
											ref={fileInputRef}
											onChange={(e) => {
												if (e.target.files && e.target.files[0]) {
													handleFileSelected(e.target.files[0]);
												}
											}}
											accept=".csv,.parquet,.pq,.json"
											className="hidden"
										/>
										<div className="w-10 h-10 rounded-xl bg-dark-850 group-hover:bg-brand-500/20 text-slate-400 group-hover:text-brand-400 mx-auto flex items-center justify-center transition mb-2">
											<FileSpreadsheet className="w-5 h-5" />
										</div>
										<p className="text-xs font-semibold text-slate-200 group-hover:text-brand-300 transition">
											Nhấp để duyệt hoặc kéo thả tệp lô giao dịch
										</p>
										<p className="text-[11px] text-slate-500 mt-1">
											Định dạng hỗ trợ: <code className="font-mono text-slate-300">.csv</code>,{' '}
											<code className="font-mono text-slate-300">.parquet</code>,{' '}
											<code className="font-mono text-slate-300">.json</code>
										</p>
									</div>

									{selectedFileInfo && (
										<div className="p-3 rounded-xl bg-dark-950 border border-emerald-500/30 flex items-center justify-between">
											<div className="flex items-center gap-2.5">
												<CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
												<div>
													<div className="text-xs font-semibold text-slate-200">
														{selectedFileInfo.name}
													</div>
													<div className="text-[10px] font-mono text-slate-400">
														{selectedFileInfo.size} • {selectedFileInfo.path}
													</div>
												</div>
											</div>
											<button
												type="button"
												onClick={() => {
													setSelectedRawFile(null);
													setSelectedFileInfo(null);
													setInputFilePath('');
												}}
												className="p-1.5 rounded-lg text-slate-400 hover:text-rose-400 hover:bg-dark-850 transition"
											>
												<Trash2 className="w-4 h-4" />
											</button>
										</div>
									)}
								</div>
							)}

							<div className="flex justify-end">
								<button
									type="button"
									disabled={!canProceedFromSource}
									onClick={() => setActiveStep('engine')}
									className="px-5 py-2.5 rounded-xl bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-xs font-semibold text-white flex items-center gap-2 transition"
								>
									Tiếp theo: chọn động cơ phát hiện
									<ArrowRight className="w-4 h-4" />
								</button>
							</div>
						</div>
					)}

					{/* STEP 2: HYBRID DECISION ENGINE */}
					{activeStep === 'engine' && (
						<div className="space-y-5">
							{/* Part A: Pluggable 3-layer Decision Policy (M1..M5 + H1..H4 + Blacklist) */}
							<div className="p-5 rounded-xl bg-dark-900 border border-dark-800 space-y-4">
								<div className="flex items-center justify-between">
									<div className="flex items-center gap-2.5">
										<Cpu className="w-4 h-4 text-brand-400" />
										<div>
											<h3 className="text-xs font-bold uppercase tracking-wider text-slate-200">
												Động cơ Phán quyết Đa mô hình &amp; Luật (Decision Engine)
											</h3>
											<p className="text-[11px] text-slate-400">
												Khởi tạo từ chính sách mặc định của dự án; có thể tùy chỉnh riêng cho phiên phát hiện này.
											</p>
										</div>
									</div>
									<span className="text-[11px] font-mono text-slate-400">
										{approvedModelsList.length} APPROVED version(s)
									</span>
								</div>

								<DecisionPolicyEditor
									value={decisionPolicy}
									onChange={setDecisionPolicy}
									approvedModels={approvedModelsList}
									isLoadingModels={isLoadingModels}
								/>
							</div>

							{/* Part B: Active Business Ruleset Preview */}
							<div className="p-5 rounded-xl bg-dark-900 border border-dark-800 space-y-4">
								<div className="flex items-center justify-between">
									<div className="flex items-center gap-2.5">
										<ShieldCheck className="w-4 h-4 text-amber-400" />
										<div>
											<h3 className="text-xs font-bold uppercase tracking-wider text-slate-200">
												Danh sách luật nghiệp vụ ACTIVE ({activeRules.length})
											</h3>
											<p className="text-[11px] text-slate-400">
												{decisionPolicy.use_rules
													? 'Các luật ACTIVE sẽ được đánh giá và cộng điểm risk_weight.'
													: 'Đánh giá luật đang tắt trong chính sách phiên này.'}
											</p>
										</div>
									</div>
								</div>

								{decisionPolicy.use_rules && (
									<div className="space-y-2">
										{isLoadingRules ? (
											<div className="text-xs text-slate-400 py-3">
												Đang tải luật đang hoạt động...
											</div>
										) : activeRules.length === 0 ? (
											<div className="p-3.5 rounded-lg bg-dark-950 border border-dark-800 text-xs text-slate-400">
												Không có luật đang hoạt động trong dự án này.
											</div>
										) : (
											<div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-48 overflow-y-auto pr-1">
												{activeRules.map((rule) => {
													const action =
														rule.current_version?.action || 'REVIEW';
													const badgeClass =
														action === 'REJECT'
															? 'bg-rose-500/15 text-rose-300 border-rose-500/30'
															: action === 'REVIEW'
																? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
																: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30';
													return (
														<div
															key={rule.rule_id}
															className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 flex items-center justify-between gap-2"
														>
															<div className="min-w-0">
																<div className="text-xs font-mono font-semibold text-slate-200 truncate">
																	{rule.rule_code}
																</div>
																<div className="text-[11px] text-slate-400 truncate">
																	{rule.name}
																</div>
															</div>
															<div className="flex items-center gap-1 shrink-0">
																{action !== 'ALLOW' && (
																	<span className="px-1.5 py-0.5 rounded bg-dark-900 border border-dark-700 text-[10px] font-mono text-slate-300">
																		w={rule.current_version?.risk_weight ?? 25}
																	</span>
																)}
																<span
																	className={`px-2 py-0.5 rounded text-[10px] font-mono font-semibold border ${badgeClass}`}
																>
																	{action}
																</span>
															</div>
														</div>
													);
												})}
											</div>
										)}
									</div>
								)}
							</div>

							{ruleOnlyLabelWarnings.length > 0 && (
								<div className="p-3.5 rounded-xl bg-amber-950/30 border border-amber-500/40 text-xs text-amber-200 space-y-1">
									<div className="flex items-center gap-2 font-semibold text-amber-300">
										<AlertTriangle className="w-4 h-4 shrink-0" />
										<span>
											Chế độ chỉ dùng luật có đặc trưng phụ thuộc nhãn (requires_label)
										</span>
									</div>
									<p className="text-[11px] text-amber-200/90">
										Các quy tắc sau tham chiếu đặc trưng cần cột nhãn nên sẽ nhận giá trị null khi phát hiện không có model:{' '}
										<span className="font-mono">{ruleOnlyLabelWarnings.join(', ')}</span>.
									</p>
								</div>
							)}

							{!canProceedFromEngine && (
								<div className="p-3.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-300">
									Cần chọn ít nhất 1 mô hình AI, hoặc bật luật khi có tối thiểu 1 luật ACTIVE, hoặc bật tiền sàng lọc Blacklist.
								</div>
							)}

							<div className="flex items-center justify-between">
								<button
									type="button"
									onClick={() => setActiveStep('source')}
									className="px-4 py-2 rounded-xl bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-300 flex items-center gap-1.5 transition"
								>
									<ArrowLeft className="w-4 h-4" />
									Quay lại
								</button>
								<button
									type="button"
									disabled={!canProceedFromEngine}
									onClick={() => setActiveStep('policy')}
									className="px-5 py-2.5 rounded-xl bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-xs font-semibold text-white flex items-center gap-2 transition"
								>
									Tiếp theo: chính sách quyết định &amp; khởi chạy
									<ArrowRight className="w-4 h-4" />
								</button>
							</div>
						</div>
					)}

					{/* STEP 3: DECISION POLICY SUMMARY & LAUNCH */}
					{activeStep === 'policy' && (
						<div className="space-y-5">
							<div className="p-5 rounded-xl bg-dark-900 border border-dark-800 space-y-5">
								<div className="flex items-center gap-2.5">
									<Sliders className="w-4 h-4 text-brand-400" />
									<div>
										<h3 className="text-xs font-bold uppercase tracking-wider text-slate-200">
											Xác nhận chính sách &amp; Khởi chạy phiên phát hiện
										</h3>
										<p className="text-[11px] text-slate-400">
											Kiểm tra lại tên phiên, tổ hợp mô hình và chế độ Decision Engine trước khi chạy.
										</p>
									</div>
								</div>

								{/* Job Name */}
								<div className="space-y-1.5">
									<label className="block text-[11px] font-semibold uppercase tracking-wider text-slate-400">
										Tên phiên phát hiện
									</label>
									<input
										type="text"
										value={jobName}
										onChange={(e) => setJobName(e.target.value)}
										placeholder="e.g. q4-checkout-fraud-scan"
										className="w-full px-3.5 py-2 rounded-lg bg-dark-950 border border-dark-700 text-xs font-mono text-slate-100 focus:outline-none focus:border-brand-500"
									/>
								</div>

								{/* Save as project default */}
								{canUpdateProject && (
									<label className="flex items-center gap-2.5 p-3.5 rounded-xl bg-dark-950 border border-dark-800 text-xs cursor-pointer">
										<input
											type="checkbox"
											checked={saveAsProjectDefault}
											onChange={(e) => setSaveAsProjectDefault(e.target.checked)}
											className="rounded border-dark-700 bg-dark-950 text-brand-500"
										/>
										<div>
											<span className="font-semibold text-slate-200">
												Lưu cấu hình này làm chính sách mặc định của dự án
											</span>
											<p className="text-[11px] text-slate-400">
												Cập nhật Project Default Decision Policy cho cả phiên thủ công tiếp theo và Auto-Detect.
											</p>
										</div>
									</label>
								)}

								{/* Pre-Flight Summary */}
								<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 grid grid-cols-1 sm:grid-cols-3 gap-4 text-xs">
									<div>
										<span className="text-[10px] uppercase tracking-wider text-slate-500 block">
											Nguồn dữ liệu đầu vào
										</span>
										<span className="font-semibold text-slate-200 mt-0.5 block truncate">
											{sourceOption === 'RAW_ARTIFACT'
												? `${selectedRawArtifactItem?.dataset.display_name || selectedRawArtifactItem?.dataset.dataset_name || 'Artifact RAW'}`
												: selectedFileInfo?.name ||
													inputFilePath.split(/[/\\]/).pop() ||
													inputFilePath}
										</span>
									</div>
									<div>
										<span className="text-[10px] uppercase tracking-wider text-slate-500 block">
											Đa mô hình AI ({decisionPolicy.model_aggregation})
										</span>
										<span className="font-semibold text-slate-200 mt-0.5 block">
											{decisionPolicy.models.length > 0
												? `${decisionPolicy.models.length} mô hình (${decisionPolicy.models.map((m) => m.model_name || m.model_version_id.slice(0, 8)).join(', ')})`
												: 'Chỉ dùng luật / Blacklist'}
										</span>
									</div>
									<div>
										<span className="text-[10px] uppercase tracking-wider text-slate-500 block">
											Chiến lược kết hợp ({decisionPolicy.hybrid_mode})
										</span>
										<span className="font-semibold text-slate-200 mt-0.5 block">
											{decisionPolicy.use_rules
												? `${activeRules.length} luật ACTIVE`
												: 'Tắt luật'}{' '}
											• {decisionPolicy.use_blacklist ? 'Blacklist ON' : 'Blacklist OFF'}
										</span>
									</div>
								</div>
							</div>

							<div className="flex items-center justify-between">
								<button
									type="button"
									onClick={() => setActiveStep('engine')}
									className="px-4 py-2 rounded-xl bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-300 flex items-center gap-1.5 transition"
								>
									<ArrowLeft className="w-4 h-4" />
									Quay lại
								</button>

								<button
									type="button"
									disabled={startJobMutation.isPending}
									onClick={() => startJobMutation.mutate()}
									className="px-6 py-2.5 rounded-xl bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-xs font-semibold text-white flex items-center gap-2 shadow-lg shadow-brand-600/25 transition"
								>
									{startJobMutation.isPending ? (
										<>
											<Loader2 className="w-4 h-4 animate-spin" />
											Đang chạy quét phát hiện kết hợp...
										</>
									) : (
										<>
											<Play className="w-4 h-4 fill-current" />
											Bắt đầu phiên phát hiện
										</>
									)}
								</button>
							</div>
						</div>
					)}
				</div>
			</div>
		</div>
	);
}
