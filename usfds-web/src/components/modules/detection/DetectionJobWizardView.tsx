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
	ShieldCheck,
	Sliders,
	CheckCircle2,
	AlertTriangle,
	Loader2,
	Trash2,
	Lock,
	ChevronRight,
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
import { normalizeDecisionPolicy } from '@/hooks/useProjectDecisionPolicy';
import { useFeatureCatalog } from '@/hooks/useFeatures';
import { DecisionPolicyEditor } from './DecisionPolicyEditor';
import type {
	DatasetArtifactResponse,
	DatasetResponse,
	DecisionPolicyConfig,
	DetectionDecisionAction,
	RiskTier,
	RuleResponse,
} from '@/types';

type InputSourceOption = 'RAW_ARTIFACT' | 'FILE_PATH';

interface RawArtifactOptionItem {
	dataset: DatasetResponse;
	artifact: DatasetArtifactResponse;
}

const HYBRID_LABELS: Record<string, string> = {
	PRIORITY_WATERFALL: 'Ưu tiên mức rủi ro cao nhất',
	MATRIX_2D: 'Ma trận quyết định 3×3',
	UNIFIED_RISK_SCORE: 'Điểm tổng hợp có trọng số',
	RULE_AST_ONLY: 'Quy tắc quyết định động',
};

const AGG_LABELS: Record<string, string> = {
	WEIGHTED_AVERAGE: 'Trung bình có trọng số',
	THRESHOLD_CALIBRATED: 'Hiệu chỉnh theo ngưỡng',
	MAX_RISK: 'Điểm rủi ro cao nhất',
	MAJORITY_VOTING: 'Bỏ phiếu đa số',
	CHAMPION_CHALLENGER: 'Mô hình chính / đối chứng',
};

function evaluatePolicyPreview(
	policy: DecisionPolicyConfig,
	mlScore: number,
	ruleOutcome: 'none' | 'review' | 'reject' | 'allow',
	isBlacklisted: boolean
): { action: DetectionDecisionAction; reason: string } {
	const norm = normalizeDecisionPolicy(policy);
	if (isBlacklisted && norm.use_blacklist) {
		return {
			action: 'REJECT',
			reason: 'Trùng danh sách đen nên bị từ chối trước khi chấm điểm.',
		};
	}
	if (ruleOutcome === 'allow' && norm.use_rules) {
		const allowPol = norm.allow_rule_policy!;
		if (allowPol.allow_ml_extreme_override && mlScore >= allowPol.ml_override_threshold) {
			return {
				action: 'REVIEW',
				reason: `Điểm mô hình (${mlScore.toFixed(2)}) vượt ngưỡng ghi đè (${allowPol.ml_override_threshold.toFixed(2)}) nên chuyển xem xét.`,
			};
		}
		return {
			action: 'ALLOW',
			reason: 'Khớp luật miễn trừ tin cậy.',
		};
	}
	const activeRuleOutcome = norm.use_rules ? ruleOutcome : 'none';
	if (norm.hybrid_mode === 'MATRIX_2D') {
		const mx = norm.matrix_2d!;
		const mlTier: RiskTier =
			mlScore < mx.ml_low_max ? 'LOW' : mlScore >= mx.ml_high_min ? 'HIGH' : 'MEDIUM';
		const ruleScore = activeRuleOutcome === 'reject' ? 90 : activeRuleOutcome === 'review' ? 50 : 0;
		const rTier: RiskTier =
			ruleScore < mx.rule_low_max ? 'LOW' : ruleScore >= mx.rule_high_min ? 'HIGH' : 'MEDIUM';
		const tierName = (t: RiskTier) => (t === 'LOW' ? 'Thấp' : t === 'MEDIUM' ? 'Trung bình' : 'Cao');
		return {
			action: mx.matrix[rTier][mlTier],
			reason: `Theo ma trận 3×3 (Luật: ${tierName(rTier)} · ML: ${tierName(mlTier)}).`,
		};
	}
	if (norm.hybrid_mode === 'UNIFIED_RISK_SCORE') {
		const u = norm.unified_risk!;
		const rulePts = activeRuleOutcome === 'reject' ? 100 : activeRuleOutcome === 'review' ? 55 : 0;
		const mlPts = mlScore * 100;
		const total =
			u.formula === 'weighted_blend'
				? u.alpha * mlPts + (1 - u.alpha) * rulePts
				: Math.min(100, mlPts + u.beta * rulePts);
		if (total >= u.reject_threshold) {
			return { action: 'REJECT', reason: `Điểm tổng hợp ${total.toFixed(1)} ≥ ${u.reject_threshold}.` };
		}
		if (total >= u.review_threshold) {
			return { action: 'REVIEW', reason: `Điểm tổng hợp ${total.toFixed(1)} ≥ ${u.review_threshold}.` };
		}
		return { action: 'ALLOW', reason: `Điểm tổng hợp ${total.toFixed(1)} dưới ngưỡng xem xét.` };
	}
	if (norm.hybrid_mode === 'RULE_AST_ONLY') {
		if (activeRuleOutcome === 'reject') {
			return { action: 'REJECT', reason: 'Khớp luật từ chối.' };
		}
		if (activeRuleOutcome === 'review') {
			return { action: 'REVIEW', reason: 'Khớp luật xem xét.' };
		}
		const ast = norm.rule_ast_only!;
		if (ast.fallback_on_no_rule === 'ML_THRESHOLD' && mlScore >= ast.ml_fallback_threshold) {
			return {
				action: 'REVIEW',
				reason: `Không khớp luật, điểm mô hình vượt ngưỡng dự phòng (${ast.ml_fallback_threshold.toFixed(2)}).`,
			};
		}
		return { action: 'ALLOW', reason: 'Không vi phạm luật đang hoạt động.' };
	}
	// PRIORITY_WATERFALL
	const primaryThreshold = norm.models[0]?.threshold ?? norm.ml_decision_threshold ?? 0.5;
	if (activeRuleOutcome === 'reject') {
		return { action: 'REJECT', reason: 'Khớp luật từ chối.' };
	}
	if (activeRuleOutcome === 'review' || mlScore >= primaryThreshold) {
		return {
			action: 'REVIEW',
			reason:
				activeRuleOutcome === 'review'
					? 'Khớp luật xem xét.'
					: `Điểm mô hình (${mlScore.toFixed(2)}) vượt ngưỡng (${primaryThreshold.toFixed(2)}).`,
		};
	}
	return { action: 'ALLOW', reason: 'Điểm rủi ro thấp và không vi phạm luật.' };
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

	// File path state
	const [inputFilePath, setInputFilePath] = useState<string>('');
	const [selectedRawFile, setSelectedRawFile] = useState<File | null>(null);
	const [selectedFileInfo, setSelectedFileInfo] = useState<{
		name: string;
		size: string;
		path: string;
	} | null>(null);
	const fileInputRef = useRef<HTMLInputElement>(null);

	// Live preview simulator state
	const [simScore, setSimScore] = useState<number>(0.62);
	const [simRule, setSimRule] = useState<'none' | 'review' | 'reject' | 'allow'>('review');
	const [simBlacklisted, setSimBlacklisted] = useState<boolean>(false);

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
				const rawArts = (artifacts || []).filter((a) => a.pipeline_stage === 'RAW');
				for (const rawArt of rawArts) {
					items.push({ dataset, artifact: rawArt });
				}
			}
			return items;
		},
		enabled: Boolean(projectId),
	});

	useEffect(() => {
		if (!selectedRawArtifactId && rawArtifactsList.length > 0) {
			setSelectedRawArtifactId(rawArtifactsList[0].artifact.artifact_id);
		}
	}, [rawArtifactsList, selectedRawArtifactId]);

	const { data: approvedModelsList = [], isLoading: isLoadingModels } =
		useApprovedProjectModels(projectId);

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
		if (labelFeatureKeys.length === 0) {
			return [] as string[];
		}

		const warnings: string[] = [];
		for (const rule of activeRules) {
			const serialized = JSON.stringify(rule.current_version?.condition || {});
			for (const fk of labelFeatureKeys) {
				if (serialized.includes(`enriched.${fk}`)) {
					warnings.push(`${rule.rule_code} → ${fk}`);
				}
			}
		}
		return warnings;
	}, [decisionPolicy.models.length, decisionPolicy.use_rules, activeRules, projectFeatures]);

	const selectedRawArtifactItem = useMemo(() => {
		return (
			rawArtifactsList.find((item) => item.artifact.artifact_id === selectedRawArtifactId) ||
			null
		);
	}, [rawArtifactsList, selectedRawArtifactId]);

	useEffect(() => {
		if (!jobName) {
			const dateTag = new Date().toISOString().slice(0, 10);
			setJobName(`quet-gian-lan-${dateTag}`);
		}
	}, [jobName]);

	const handleFileSelected = useCallback((selected: File) => {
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
			desktopNativePath && desktopNativePath.length > 0 ? desktopNativePath : '';

		setSelectedRawFile(selected);
		setSelectedFileInfo({
			name: selected.name,
			size: `${sizeMb} MB`,
			path: resolvedPath || selected.name,
		});
		setInputFilePath(resolvedPath);
		setErrorMsg(null);
	}, []);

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

	const simResult = useMemo(
		() => evaluatePolicyPreview(decisionPolicy, simScore, simRule, simBlacklisted),
		[decisionPolicy, simScore, simRule, simBlacklisted]
	);

	const wizardSteps: PipelineStep[] = [
		{
			id: 'source',
			stepNumber: 1,
			label: '1. Nguồn dữ liệu',
			description: 'Chọn lô giao dịch cần quét',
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
			label: '2. Mô hình & Chính sách quyết định',
			description: 'Cấu hình mô hình, luật & danh sách đen',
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
			label: '3. Xem lại & Chạy',
			description: 'Xác nhận & khởi chạy phiên quét',
			state:
				activeStep === 'policy'
					? 'active'
					: canProceedFromSource && canProceedFromEngine
						? 'completed'
						: 'locked',
		},
	];

	const simBadgeStyle =
		simResult.action === 'ALLOW'
			? 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30'
			: simResult.action === 'REVIEW'
				? 'bg-amber-500/15 text-amber-400 border-amber-500/30'
				: 'bg-rose-500/15 text-rose-400 border-rose-500/30';
	const simBadgeText =
		simResult.action === 'ALLOW'
			? 'CHẤP NHẬN'
			: simResult.action === 'REVIEW'
				? 'XEM XÉT'
				: 'TỪ CHỐI';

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
				title="Phát hiện gian lận"
				subtitle="Chọn lô giao dịch và thiết lập chính sách phối hợp mô hình với luật nghiệp vụ"
				badge="Phiên quét mới"
				badgeColor="blue"
				breadcrumbs={[
					{ label: 'Các phiên phát hiện', onClick: () => navigate('/detection') },
					{ label: 'Tạo phiên mới' },
				]}
				actions={
					<button
						type="button"
						onClick={() => navigate('/detection')}
						className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-300 flex items-center gap-1.5 transition cursor-pointer"
					>
						<ArrowLeft className="w-3.5 h-3.5" />
						<span>Trung tâm phiên</span>
					</button>
				}
			/>

			<div className="flex-1 overflow-y-auto p-5">
				<div className="max-w-6xl mx-auto space-y-4">
					{errorMsg && (
						<div
							role="alert"
							className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-start gap-2.5"
						>
							<AlertTriangle className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
							<span>{errorMsg}</span>
						</div>
					)}

					{/* STEP 1: INPUT DATA SOURCE */}
					{activeStep === 'source' && (
						<div className="space-y-4">
							<div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
								<button
									type="button"
									onClick={() => {
										setSourceOption('RAW_ARTIFACT');
										setErrorMsg(null);
									}}
									className={`p-4 rounded-xl border text-left transition flex items-start gap-3 cursor-pointer ${
										sourceOption === 'RAW_ARTIFACT'
											? 'bg-brand-500/10 border-brand-500'
											: 'bg-dark-900 border-dark-800 hover:border-dark-700'
									}`}
								>
									<div
										className={`w-9 h-9 rounded-lg flex items-center justify-center shrink-0 ${
											sourceOption === 'RAW_ARTIFACT'
												? 'bg-brand-500/20 text-brand-400'
												: 'bg-dark-850 text-slate-400'
										}`}
									>
										<Database className="w-4 h-4" />
									</div>
									<div>
										<div className="text-sm font-semibold text-slate-100">
											Tập dữ liệu có sẵn trong dự án
										</div>
										<div className="text-xs text-slate-400 mt-0.5">
											Chọn một lô dữ liệu thô đã tải lên trước đó.
										</div>
									</div>
								</button>

								<button
									type="button"
									onClick={() => {
										setSourceOption('FILE_PATH');
										setErrorMsg(null);
									}}
									className={`p-4 rounded-xl border text-left transition flex items-start gap-3 cursor-pointer ${
										sourceOption === 'FILE_PATH'
											? 'bg-brand-500/10 border-brand-500'
											: 'bg-dark-900 border-dark-800 hover:border-dark-700'
									}`}
								>
									<div
										className={`w-9 h-9 rounded-lg flex items-center justify-center shrink-0 ${
											sourceOption === 'FILE_PATH'
												? 'bg-brand-500/20 text-brand-400'
												: 'bg-dark-850 text-slate-400'
										}`}
									>
										<UploadCloud className="w-4 h-4" />
									</div>
									<div>
										<div className="text-sm font-semibold text-slate-100">
											Tải tệp giao dịch trực tiếp
										</div>
										<div className="text-xs text-slate-400 mt-0.5">
											Hỗ trợ định dạng CSV, Parquet và JSON.
										</div>
									</div>
								</button>
							</div>

							{sourceOption === 'RAW_ARTIFACT' && (
								<div className="p-4 rounded-xl bg-dark-900 border border-dark-800 space-y-3">
									<div className="flex items-center justify-between gap-2">
										<h3 className="text-sm font-semibold text-slate-100">
											Danh sách dữ liệu thô khả dụng
										</h3>
										<span className="text-xs text-slate-400 font-mono tabular-nums">
											{rawArtifactsList.length} lô khả dụng
										</span>
									</div>

									{isLoadingArtifacts ? (
										<div className="p-8 text-center text-xs text-slate-400 flex items-center justify-center gap-2">
											<Loader2 className="w-4 h-4 animate-spin text-brand-400" />
											<span>Đang tải danh sách dữ liệu...</span>
										</div>
									) : rawArtifactsList.length === 0 ? (
										<div className="p-6 rounded-lg bg-dark-950 border border-dark-800 text-center space-y-2">
											<p className="text-xs font-medium text-slate-300">
												Dự án chưa có dữ liệu thô nào.
											</p>
											<button
												type="button"
												onClick={() => setSourceOption('FILE_PATH')}
												className="text-xs text-brand-400 underline font-medium cursor-pointer"
											>
												Chuyển sang tải tệp trực tiếp
											</button>
										</div>
									) : (
										<div className="grid grid-cols-1 gap-2 max-h-72 overflow-y-auto pr-1">
											{rawArtifactsList.map(({ dataset, artifact }) => {
												const isSelected = selectedRawArtifactId === artifact.artifact_id;
												return (
													<button
														key={artifact.artifact_id}
														type="button"
														onClick={() => setSelectedRawArtifactId(artifact.artifact_id)}
														className={`w-full p-3.5 rounded-lg border text-left transition flex items-center justify-between gap-3 cursor-pointer ${
															isSelected
																? 'bg-brand-500/10 border-brand-500'
																: 'bg-dark-950 border-dark-800 hover:border-dark-700'
														}`}
													>
														<div className="flex items-center gap-3 min-w-0">
															<Database
																className={`w-4 h-4 shrink-0 ${
																	isSelected ? 'text-brand-400' : 'text-slate-400'
																}`}
															/>
															<div className="min-w-0">
																<div className="text-xs font-semibold text-slate-100 truncate">
																	{dataset.display_name || dataset.dataset_name}
																</div>
																<div className="text-xs text-slate-400 font-mono truncate mt-0.5">
																	{artifact.storage_path.split(/[/\\]/).pop()}
																</div>
															</div>
														</div>

														<div className="text-right font-mono tabular-nums text-xs shrink-0">
															<div className="text-slate-100 font-semibold">
																{(artifact.row_count || 0).toLocaleString()} dòng
															</div>
															<div className="text-slate-400">
																{artifact.column_count || 0} cột
															</div>
														</div>
													</button>
												);
											})}
										</div>
									)}
								</div>
							)}

							{sourceOption === 'FILE_PATH' && (
								<div className="p-4 rounded-xl bg-dark-900 border border-dark-800 space-y-3.5">
									<div className="flex flex-wrap items-center justify-between gap-2">
										<h3 className="text-sm font-semibold text-slate-100">
											Chọn tệp lô giao dịch
										</h3>
										{currentProject?.is_schema_locked && (
											<span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-emerald-500/10 border border-emerald-500/30 text-xs text-emerald-400">
												<Lock className="w-3 h-3" />
												Tự động kiểm tra theo lược đồ dự án
											</span>
										)}
									</div>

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
										className="border-2 border-dashed border-dark-700 hover:border-brand-500/60 bg-dark-950 hover:bg-brand-500/5 rounded-xl p-6 text-center cursor-pointer transition"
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
										<FileSpreadsheet className="w-6 h-6 text-slate-400 mx-auto mb-2" />
										<p className="text-xs font-semibold text-slate-100">
											Nhấp để chọn hoặc kéo thả tệp giao dịch
										</p>
										<p className="text-xs text-slate-400 mt-1">
											Định dạng: .csv, .parquet, .json
										</p>
									</div>

									{selectedFileInfo && (
										<div className="p-3 rounded-lg bg-dark-950 border border-emerald-500/30 flex items-center justify-between gap-2">
											<div className="flex items-center gap-2.5 min-w-0">
												<CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
												<div className="min-w-0">
													<div className="text-xs font-semibold text-slate-100 truncate">
														{selectedFileInfo.name}
													</div>
													<div className="text-xs font-mono text-slate-400 truncate">
														{selectedFileInfo.size} · {selectedFileInfo.path}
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
												aria-label="Xóa tệp đã chọn"
												className="p-1.5 rounded-md text-slate-400 hover:text-rose-400 hover:bg-dark-850 cursor-pointer"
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
									className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-xs font-semibold text-white flex items-center gap-2 transition cursor-pointer"
								>
									<span>Tiếp theo: chọn mô hình &amp; chính sách</span>
									<ArrowRight className="w-4 h-4" />
								</button>
							</div>
						</div>
					)}

					{/* STEP 2: MODEL & HYBRID POLICY + STICKY SIMULATOR */}
					{activeStep === 'engine' && (
						<div className="flex flex-col xl:flex-row gap-4 items-start">
							<div className="flex-1 min-w-0 w-full space-y-4">
								<DecisionPolicyEditor
									value={decisionPolicy}
									onChange={setDecisionPolicy}
									approvedModels={approvedModelsList}
									isLoadingModels={isLoadingModels}
								/>

								{/* Compact Collapsible Active Rules Preview */}
								<details className="group bg-dark-900 border border-dark-800 rounded-xl overflow-hidden">
									<summary className="list-none cursor-pointer px-4 py-3 flex items-center justify-between gap-2 text-xs font-semibold text-slate-200 select-none">
										<span className="flex items-center gap-2">
											<ShieldCheck className="w-4 h-4 text-amber-400" />
											<span>
												Danh sách luật nghiệp vụ đang hoạt động ({activeRules.length})
											</span>
										</span>
										<ChevronRight className="w-4 h-4 text-slate-400 transition-transform group-open:rotate-90" />
									</summary>
									<div className="px-4 pb-4 pt-2 border-t border-dark-800">
										{!decisionPolicy.use_rules ? (
											<div className="text-xs text-slate-400">
												Đánh giá luật đang tắt trong chính sách hiện tại.
											</div>
										) : isLoadingRules ? (
											<div className="text-xs text-slate-400">Đang tải danh sách luật...</div>
										) : activeRules.length === 0 ? (
											<div className="text-xs text-slate-400">
												Chưa có luật đang hoạt động trong dự án này.
											</div>
										) : (
											<div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-48 overflow-y-auto pr-1">
												{activeRules.map((rule) => {
													const action = rule.current_version?.action || 'REVIEW';
													const badgeClass =
														action === 'REJECT'
															? 'bg-rose-500/15 text-rose-400'
															: action === 'REVIEW'
																? 'bg-amber-500/15 text-amber-400'
																: 'bg-emerald-500/15 text-emerald-400';
													const actionText =
														action === 'REJECT'
															? 'Từ chối'
															: action === 'REVIEW'
																? 'Xem xét'
																: 'Miễn trừ';
													return (
														<div
															key={rule.rule_id}
															className="p-2.5 rounded-lg bg-dark-950 border border-dark-800 flex items-center justify-between gap-2"
														>
															<div className="min-w-0">
																<div className="text-xs font-mono font-semibold text-slate-200 truncate">
																	{rule.rule_code}
																</div>
																<div className="text-xs text-slate-400 truncate">
																	{rule.name}
																</div>
															</div>
															<span className={`px-2 py-0.5 rounded text-xs font-medium shrink-0 ${badgeClass}`}>
																{actionText}
															</span>
														</div>
													);
												})}
											</div>
										)}
									</div>
								</details>

								{ruleOnlyLabelWarnings.length > 0 && (
									<div className="p-3.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-300 space-y-1">
										<div className="flex items-center gap-2 font-semibold">
											<AlertTriangle className="w-4 h-4 shrink-0" />
											<span>Lưu ý khi chạy không dùng mô hình</span>
										</div>
										<p>
											Một số luật dùng đặc trưng cần nhãn dữ liệu nên sẽ thiếu giá trị:{' '}
											<span className="font-mono">{ruleOnlyLabelWarnings.join(', ')}</span>.
										</p>
									</div>
								)}

								{!canProceedFromEngine && (
									<div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-300">
										Cần chọn ít nhất 1 mô hình, hoặc bật luật khi có luật đang hoạt động, hoặc bật danh sách đen.
									</div>
								)}

								<div className="flex items-center justify-between pt-1">
									<button
										type="button"
										onClick={() => setActiveStep('source')}
										className="px-4 py-2 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-200 flex items-center gap-1.5 transition cursor-pointer"
									>
										<ArrowLeft className="w-4 h-4" />
										<span>Quay lại</span>
									</button>
									<button
										type="button"
										disabled={!canProceedFromEngine}
										onClick={() => setActiveStep('policy')}
										className="px-4 py-2 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-40 text-xs font-semibold text-white flex items-center gap-2 transition cursor-pointer"
									>
										<span>Tiếp theo: xem lại &amp; chạy</span>
										<ArrowRight className="w-4 h-4" />
									</button>
								</div>
							</div>

							{/* Right Sticky Live Policy Simulator */}
							<div className="bg-dark-900 border border-dark-800 rounded-xl p-4 w-full xl:w-[320px] shrink-0 xl:sticky xl:top-0 space-y-3.5">
								<h3 className="text-sm font-semibold text-slate-100">
									Thử nhanh chính sách quyết định
								</h3>

								<div className="space-y-1.5">
									<div className="flex justify-between text-xs">
										<span className="text-slate-400">Điểm rủi ro ML</span>
										<strong className="font-mono tabular-nums text-slate-100">
											{simScore.toFixed(2)}
										</strong>
									</div>
									<input
										type="range"
										min={0}
										max={1}
										step={0.02}
										aria-label="Điểm rủi ro ML giả lập"
										value={simScore}
										onChange={(e) => setSimScore(parseFloat(e.target.value))}
										className="w-full accent-brand-500 cursor-pointer"
									/>
								</div>

								<div className="space-y-1">
									<label htmlFor="sim-rule-select" className="block text-xs font-medium text-slate-300">
										Kết quả luật nghiệp vụ
									</label>
									<select
										id="sim-rule-select"
										value={simRule}
										onChange={(e) =>
											setSimRule(e.target.value as 'none' | 'review' | 'reject' | 'allow')
										}
										className="w-full px-2.5 py-1.5 rounded-lg bg-dark-950 border border-dark-700 text-xs text-slate-100"
									>
										<option value="none">Không khớp luật</option>
										<option value="review">Khớp luật Xem xét</option>
										<option value="reject">Khớp luật Từ chối</option>
										<option value="allow">Khớp luật Miễn trừ</option>
									</select>
								</div>

								<label className="flex items-center gap-2 text-xs text-slate-200 cursor-pointer">
									<input
										type="checkbox"
										checked={simBlacklisted}
										onChange={(e) => setSimBlacklisted(e.target.checked)}
										className="rounded border-dark-700 bg-dark-950 text-brand-500"
									/>
									<span>Trùng danh sách đen</span>
								</label>

								<div
									className="rounded-lg border border-dark-800 bg-dark-950 p-3 space-y-1.5"
									aria-live="polite"
								>
									<div className="text-xs text-slate-400">Quyết định dự kiến</div>
									<div
										className={`inline-flex items-center px-3 py-1 rounded-full border text-sm font-bold ${simBadgeStyle}`}
									>
										{simBadgeText}
									</div>
									<p className="text-xs text-slate-300 leading-relaxed">{simResult.reason}</p>
								</div>
							</div>
						</div>
					)}

					{/* STEP 3: REVIEW & LAUNCH */}
					{activeStep === 'policy' && (
						<div className="bg-dark-900 border border-dark-800 rounded-xl p-5 space-y-5">
							<div className="flex items-center gap-2 border-b border-dark-800 pb-3">
								<Sliders className="w-4 h-4 text-brand-400" />
								<h2 className="text-sm font-semibold text-slate-100">
									Xem lại &amp; khởi chạy phiên phát hiện
								</h2>
							</div>

							<div className="space-y-1.5">
								<label
									htmlFor="detection-job-name-input"
									className="block text-xs font-medium text-slate-300"
								>
									Tên phiên phát hiện
								</label>
								<input
									id="detection-job-name-input"
									type="text"
									value={jobName}
									onChange={(e) => setJobName(e.target.value)}
									placeholder="VD: quet-gian-lan-q4"
									className="w-full max-w-md px-3 py-2 rounded-lg bg-dark-950 border border-dark-700 text-xs font-mono text-slate-100 focus:outline-none focus:border-brand-500"
								/>
							</div>

							{canUpdateProject && (
								<label className="flex items-start gap-2.5 p-3.5 rounded-lg bg-dark-950 border border-dark-800 text-xs cursor-pointer">
									<input
										type="checkbox"
										checked={saveAsProjectDefault}
										onChange={(e) => setSaveAsProjectDefault(e.target.checked)}
										className="mt-0.5 rounded border-dark-700 bg-dark-950 text-brand-500"
									/>
									<div>
										<span className="font-semibold text-slate-100">
											Lưu làm chính sách mặc định của dự án
										</span>
										<p className="text-slate-400 mt-0.5">
											Tự động dùng làm cấu hình khởi tạo cho các phiên quét thủ công và quét tự động sau này.
										</p>
									</div>
								</label>
							)}

							<div className="p-4 rounded-xl bg-dark-950 border border-dark-800 grid grid-cols-1 sm:grid-cols-3 gap-4 text-xs">
								<div>
									<span className="text-slate-400 block">Nguồn dữ liệu</span>
									<span className="font-semibold text-slate-100 mt-1 block truncate">
										{sourceOption === 'RAW_ARTIFACT'
											? selectedRawArtifactItem?.dataset.display_name ||
												selectedRawArtifactItem?.dataset.dataset_name ||
												'Dữ liệu thô'
											: selectedFileInfo?.name ||
												inputFilePath.split(/[/\\]/).pop() ||
												inputFilePath}
									</span>
								</div>
								<div>
									<span className="text-slate-400 block">
										Mô hình ({AGG_LABELS[decisionPolicy.model_aggregation] || 'Trực tiếp'})
									</span>
									<span className="font-semibold text-slate-100 mt-1 block">
										{decisionPolicy.models.length > 0
											? `${decisionPolicy.models.length} mô hình (${decisionPolicy.models
													.map((m) => m.model_name || m.model_version_id.slice(0, 8))
													.join(', ')})`
											: 'Chỉ dùng luật và danh sách đen'}
									</span>
								</div>
								<div>
									<span className="text-slate-400 block">
										{HYBRID_LABELS[decisionPolicy.hybrid_mode] || decisionPolicy.hybrid_mode}
									</span>
									<span className="font-semibold text-slate-100 mt-1 block">
										{decisionPolicy.use_rules
											? `${activeRules.length} luật đang bật`
											: 'Tắt luật'}{' '}
										· Chặn danh sách đen: {decisionPolicy.use_blacklist ? 'Bật' : 'Tắt'}
									</span>
								</div>
							</div>

							<div className="flex items-center justify-between pt-2 border-t border-dark-800">
								<button
									type="button"
									onClick={() => setActiveStep('engine')}
									className="px-4 py-2 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs font-medium text-slate-200 flex items-center gap-1.5 transition cursor-pointer"
								>
									<ArrowLeft className="w-4 h-4" />
									<span>Quay lại</span>
								</button>

								<button
									type="button"
									disabled={startJobMutation.isPending}
									onClick={() => startJobMutation.mutate()}
									className="px-5 py-2.5 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-xs font-semibold text-white flex items-center gap-2 transition cursor-pointer"
								>
									{startJobMutation.isPending ? (
										<>
											<Loader2 className="w-4 h-4 animate-spin" />
											<span>Đang chạy phát hiện...</span>
										</>
									) : (
										<>
											<Play className="w-4 h-4 fill-current" />
											<span>Bắt đầu phiên phát hiện</span>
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
