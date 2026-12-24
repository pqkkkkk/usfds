import React, { useState, useEffect, useMemo } from 'react';
import { useParams, useNavigate, useLocation } from 'react-router-dom';
import {
	Save,
	ShieldCheck,
	FileCode2,
	ArrowLeft,
	ArrowRight,
	Loader2,
} from 'lucide-react';
import { PageHeader } from '../../layout/PageHeader';
import { OwnerBadge } from '../../common/OwnerBadge';
import { WorkspaceStepper, type PipelineStep } from '../../layout/WorkspaceStepper';
import { RuleStudioWorkspace } from './RuleStudioWorkspace';
import { RuleDryRunWorkspace } from './RuleDryRunWorkspace';
import { RuleVersionHistoryModal } from './RuleVersionHistoryModal';
import type {
	RuleResponse,
	RuleGroup,
	RuleAction,
	RuleStatus,
	RuleVersionResponse,
} from '../../../types/rule';
import {
	buildAvailableFieldsWithEnrichedFeatures,
	createDefaultRuleGroupForSchema,
	groupToJsonLogic,
	isRuleGroup,
	jsonLogicToGroup,
} from '../../../utils/jsonLogicParser';
import { ruleApi } from '../../../api/ruleApi';
import { useProject } from '../../../hooks/useProjects';
import { useFeatureCatalog } from '@/hooks/useFeatures';
import { useActorContext } from '@/hooks/useActorContext';
import type { RuleDraft } from '../../../types/investigation';

const FALLBACK_PROJECT_ID = '11111111-1111-1111-1111-111111111111';

export const RuleWorkspace: React.FC = () => {
	const { ruleId, stepId = 'step-builder' } = useParams<{
		ruleId?: string;
		stepId?: string;
	}>();
	const navigate = useNavigate();
	const location = useLocation();
	const investigationDraft = (location.state as { investigationDraft?: RuleDraft } | null)?.investigationDraft;
	const { currentProject, currentProjectId, refetchProjects } = useProject();
	const effectiveProjectId = currentProjectId || FALLBACK_PROJECT_ID;
	const { features, canAccessRecord } = useActorContext(currentProjectId);
	const isNew = !ruleId || ruleId === 'new';
	const isSchemaLocked = Boolean(currentProject?.is_schema_locked);
	const { data: projectFeatures = [] } = useFeatureCatalog(effectiveProjectId, {
		include_builtin: true,
		limit: 200,
	});
	const availableFields = useMemo(
		() => buildAvailableFieldsWithEnrichedFeatures(currentProject?.raw_schema, projectFeatures),
		[currentProject?.raw_schema, projectFeatures]
	);

	const [currentRule, setCurrentRule] = useState<RuleResponse | null>(null);
	const isArchived = currentRule?.status === 'ARCHIVED';
	const canSaveRule = !isArchived && (isNew ? features.createRule.allowed : canAccessRecord('updateRule', currentRule?.user_id));
	const canDryRunRule = isNew ? features.dryRunRule.allowed : canAccessRecord('dryRunRule', currentRule?.user_id);
	const canDeployRule = !isArchived && (isNew ? features.deployRule.allowed : canAccessRecord('deployRule', currentRule?.user_id));
	const [ruleCode, setRuleCode] = useState<string>('R-001');
	const [ruleName, setRuleName] = useState<string>('Quy tắc nghiệp vụ mới');
	const [status, setStatus] = useState<RuleStatus>('DRAFT');
	const [action, setAction] = useState<RuleAction>('REVIEW');
	const [riskWeight, setRiskWeight] = useState<number>(25);
	const [description, setDescription] = useState<string>('');
	const [changeSummary, setChangeSummary] = useState<string>('Khởi tạo quy tắc');
	const [conditionGroup, setConditionGroup] = useState<RuleGroup>(() =>
		createDefaultRuleGroupForSchema(currentProject?.raw_schema)
	);

	const labelRequiredFieldsInRule = useMemo(() => {
		const labelKeys = new Set(
			availableFields.filter((f) => f.requiresLabel).map((f) => f.key)
		);
		const used = new Set<string>();
		const walk = (group: RuleGroup) => {
			for (const item of group.clauses) {
				if (isRuleGroup(item)) {
					walk(item);
				} else if (labelKeys.has(item.field)) {
					used.add(item.field);
				}
			}
		};
		walk(conditionGroup);
		return Array.from(used);
	}, [availableFields, conditionGroup]);

	const [loading, setLoading] = useState<boolean>(false);
	const [isSaving, setIsSaving] = useState<boolean>(false);
	const [saveSuccessNotice, setSaveSuccessNotice] = useState<boolean>(false);
	const [errorMessage, setErrorMessage] = useState<string | null>(null);

	// Modal version history
	const [isVersionModalOpen, setIsVersionModalOpen] = useState(false);

	useEffect(() => {
		setErrorMessage(null);
		if (!isNew && ruleId) {
			setLoading(true);
			ruleApi
				.getRule(ruleId, effectiveProjectId)
				.then((res) => {
					if (res.data) {
						const rule = res.data;
						setCurrentRule(rule);
						setRuleCode(rule.rule_code);
						setRuleName(rule.name);
						setStatus(rule.status);
						setDescription(rule.description || '');
						if (rule.current_version) {
							setAction(rule.current_version.action);
							setRiskWeight(rule.current_version.risk_weight ?? 25);
							setConditionGroup(jsonLogicToGroup(rule.current_version.condition));
							setChangeSummary(
								`Cập nhật từ v${rule.current_version.version_number}`
							);
						}
					} else {
						setErrorMessage('Không tìm thấy quy tắc nghiệp vụ.');
					}
				})
				.catch((err: any) => {
					setErrorMessage(err?.message || 'Không tìm thấy quy tắc nghiệp vụ.');
				})
				.finally(() => {
					setLoading(false);
				});
		} else {
			// New rule template tailored to currentProject.raw_schema
			const randomSuffix = Math.floor(100 + Math.random() * 900);
			setCurrentRule(null);
			setRuleCode(`R-${randomSuffix}`);
			setRuleName('Quy tắc phát hiện gian lận mới');
			setStatus('DRAFT');
			setAction('REVIEW');
			setRiskWeight(25);
			setDescription('Mô tả điều kiện phát hiện gian lận.');
			setChangeSummary('Khởi tạo phiên bản v1');
			setConditionGroup(createDefaultRuleGroupForSchema(currentProject?.raw_schema));
			if (investigationDraft) {
				if (investigationDraft.project_id !== effectiveProjectId) {
					setErrorMessage('Rule draft belongs to a different project.');
				} else {
					setRuleName(investigationDraft.name);
					setDescription(`Source case: ${investigationDraft.source_case_id}`);
					setChangeSummary(`Investigation case ${investigationDraft.source_case_id}`);
					if (investigationDraft.condition) setConditionGroup(jsonLogicToGroup(investigationDraft.condition));
				}
			}
		}
	}, [ruleId, isNew, currentProject?.raw_schema, investigationDraft, effectiveProjectId]);

	const handleSave = async (targetStatus?: RuleStatus): Promise<RuleResponse | null> => {
		setIsSaving(true);
		setErrorMessage(null);
		try {
			const compiledJsonLogic = groupToJsonLogic(conditionGroup);
			const chosenStatus = targetStatus || status;

			if (!isNew && ruleId) {
				// 1. Update rule metadata & condition
				const res = await ruleApi.updateRule(ruleId, {
					name: ruleName,
					description,
					condition: compiledJsonLogic,
					action,
					risk_weight: riskWeight,
					change_summary: changeSummary,
				});
				if (!res.success || !res.data) {
					setErrorMessage(res.error || 'Không thể cập nhật quy tắc.');
					return null;
				}
				let updatedRule = res.data;

				// 2. Update status if changed
				if (chosenStatus !== updatedRule.status) {
					const statusRes = await ruleApi.setRuleStatus(ruleId, chosenStatus);
					if (!statusRes.success || !statusRes.data) {
						setErrorMessage(statusRes.error || 'Đã lưu điều kiện nhưng không thể đổi trạng thái.');
						setCurrentRule(updatedRule);
						return null;
					}
					updatedRule = statusRes.data;
				}

				setCurrentRule(updatedRule);
				setStatus(updatedRule.status);
				setSaveSuccessNotice(true);
				refetchProjects();
				setTimeout(() => setSaveSuccessNotice(false), 3000);
				return updatedRule;
			} else {
				// Create new rule
				const res = await ruleApi.createRule({
					project_id: effectiveProjectId,
					rule_code: ruleCode.trim(),
					name: ruleName.trim(),
					description,
					condition: compiledJsonLogic,
					action,
					risk_weight: riskWeight,
					status: chosenStatus,
					change_summary: changeSummary,
				});
				if (!res.success || !res.data) {
					setErrorMessage(res.error || 'Không thể khởi tạo quy tắc mới.');
					return null;
				}
				setCurrentRule(res.data);
				setStatus(res.data.status);
				setSaveSuccessNotice(true);
				refetchProjects();
				navigate(`/rules/${res.data.rule_id}/${stepId}`, { replace: true, state: location.state });
				return res.data;
			}
		} finally {
			setIsSaving(false);
		}
	};

	const handleStepSelect = (nextStepId: string) => {
		const targetRuleId = currentRule?.rule_id || (isNew ? 'new' : ruleId);
		navigate(`/rules/${targetRuleId}/${nextStepId}`, { state: location.state });
	};

	const handleProceedToDryRun = async () => {
		if (isNew && !currentRule) {
			const saved = await handleSave('DRAFT');
			if (saved) {
				navigate(`/rules/${saved.rule_id}/step-dryrun`, { state: location.state });
			}
			return;
		}
		const targetRuleId = currentRule?.rule_id || ruleId || 'new';
		navigate(`/rules/${targetRuleId}/step-dryrun`, { state: location.state });
	};

	const handleRestoreVersion = (version: RuleVersionResponse) => {
		setAction(version.action);
		setRiskWeight(version.risk_weight ?? 25);
		setConditionGroup(jsonLogicToGroup(version.condition));
		setChangeSummary(`Khôi phục từ version v${version.version_number}`);
	};

	const pipelineSteps: PipelineStep[] = [
		{
			id: 'step-builder',
			stepNumber: 1,
			label: 'Trình thiết kế luật',
			description: 'DSL logic & cây điều kiện',
			state: stepId === 'step-builder' ? 'active' : 'completed',
		},
		{
			id: 'step-dryrun',
			stepNumber: 2,
			label: 'Mô phỏng chạy thử',
			description: 'Kiểm thử lịch sử & telemetry',
			state: stepId === 'step-dryrun' ? 'active' : 'completed',
		},
	];

	const currentStep = pipelineSteps.find((s) => s.id === stepId) || pipelineSteps[0];

	return (
		<div className="flex-1 flex flex-col overflow-hidden bg-dark-950">
			{/* 1. Common PageHeader */}
			<PageHeader
				title={
					stepId === 'step-builder'
						? `${ruleCode} - ${ruleName}`
						: `Chạy thử: ${ruleCode}`
				}
				badgeColor={stepId === 'step-builder' ? 'blue' : 'purple'}
				breadcrumbs={[
					{ label: 'Quản lý luật', tab: 'catalog' },
					{ label: ruleCode || 'Trình thiết kế luật', tab: 'builder' },
					{ label: currentStep.label },
				]}
				onNavigate={(tab) => {
					if (tab === 'catalog') navigate('/rules');
					if (tab === 'builder') {
						const targetRuleId = currentRule?.rule_id || ruleId || 'new';
						navigate(`/rules/${targetRuleId}/step-builder`);
					}
				}}
				actions={
					<div className="flex items-center gap-2.5">
						{currentRule && (
							<OwnerBadge
								owner={currentRule.owner}
								userId={currentRule.user_id}
								className="px-2.5 py-1 rounded-lg bg-dark-900 border border-slate-800"
							/>
						)}
						{/* Back Button */}
						{stepId === 'step-builder' ? (
							<button
								type="button"
								onClick={() => navigate('/rules')}
								className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-slate-800 text-slate-300 text-xs font-medium transition flex items-center gap-1.5 cursor-pointer"
							>
								<ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
								<span>Danh mục luật</span>
							</button>
						) : (
							<button
								type="button"
								onClick={() => handleStepSelect('step-builder')}
								className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-slate-800 text-slate-300 text-xs font-medium transition flex items-center gap-1.5 cursor-pointer"
							>
								<ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
								<span>Về trình thiết kế</span>
							</button>
						)}

						{/* Version History Modal Trigger */}
						{!isNew && (
							<button
								type="button"
								onClick={() => setIsVersionModalOpen(true)}
								className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-slate-800 text-slate-300 text-xs font-medium transition flex items-center gap-1.5 cursor-pointer"
								title="Lịch sử phiên bản"
							>
								<FileCode2 className="w-3.5 h-3.5 text-slate-400" />
								<span>Versions</span>
							</button>
						)}

						{/* Step 1 Actions */}
						{stepId === 'step-builder' && (
							<>
								{canSaveRule && (
									<button
										type="button"
										disabled={isSaving}
										onClick={() => handleSave()}
										className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-slate-800 text-slate-200 text-xs font-medium transition flex items-center gap-1.5 cursor-pointer"
									>
										{isSaving ? (
											<Loader2 className="w-3.5 h-3.5 animate-spin text-brand-400" />
										) : (
											<Save className="w-3.5 h-3.5 text-brand-400" />
										)}
										<span>{isNew ? 'Lưu luật' : 'Lưu thay đổi'}</span>
									</button>
								)}

								{canDryRunRule && (
									<button
										type="button"
										onClick={handleProceedToDryRun}
										disabled={isSaving}
										className="px-4 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 text-white text-xs font-semibold shadow-glow-blue transition flex items-center gap-1.5 cursor-pointer"
									>
										<span>Chuyển sang chạy thử</span>
										<ArrowRight className="w-3.5 h-3.5" />
									</button>
								)}
							</>
						)}

						{/* Step 2 Actions */}
						{stepId === 'step-dryrun' && canDeployRule && (
							<button
								type="button"
								disabled={isSaving || !isSchemaLocked}
								onClick={() => handleSave('ACTIVE')}
								title={
									!isSchemaLocked
										? 'Cần tải lên tập dữ liệu đầu tiên để khóa lược đồ thô trước khi kích hoạt ACTIVE (BR-PM-04)'
										: 'Lưu và kích hoạt quy tắc sang trạng thái ACTIVE'
								}
								className="px-4 py-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 disabled:opacity-50 text-white text-xs font-semibold shadow-glow-blue transition flex items-center gap-2 cursor-pointer"
							>
								{isSaving ? (
									<Loader2 className="w-3.5 h-3.5 animate-spin" />
								) : (
									<ShieldCheck className="w-3.5 h-3.5" />
								)}
								<span>{isSaving ? 'Đang lưu...' : 'Triển khai & Kích hoạt'}</span>
							</button>
						)}
					</div>
				}
			/>

			{/* 2. Workspace Stepper */}
			<WorkspaceStepper
				steps={pipelineSteps}
				currentStepId={stepId}
				onSelectStep={handleStepSelect}
			/>

			{investigationDraft && investigationDraft.project_id === effectiveProjectId && (
				<div className="mx-6 mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-brand-500/40 bg-brand-950/30 px-4 py-2.5 text-xs text-brand-200">
					<div>
						<span className="font-semibold text-brand-300">
							Khởi tạo từ hồ sơ điều tra:
						</span>{' '}
						<span className="font-mono">{investigationDraft.name}</span> &mdash;{' '}
						<span>{investigationDraft.message}</span>
					</div>
					<button
						type="button"
						onClick={() => navigate(`/investigation/cases/${investigationDraft.source_case_id}`)}
						className="font-mono text-brand-300 hover:underline cursor-pointer"
					>
						Quay lại hồ sơ nguồn &rarr;
					</button>
				</div>
			)}

			{/* 3. Workspace Body */}
			<div className="flex-1 flex flex-col overflow-hidden">
				{stepId === 'step-builder' && labelRequiredFieldsInRule.length > 0 && (
					<div className="mx-6 mt-4 rounded-xl border border-amber-500/40 bg-amber-950/30 px-4 py-2.5 text-xs text-amber-200">
						Cảnh báo: Quy tắc đang tham chiếu đặc trưng phụ thuộc nhãn (
						<span className="font-mono">{labelRequiredFieldsInRule.join(', ')}</span>
						). Khi chạy chế độ chỉ dùng luật (Rule-only) trên dữ liệu chưa có nhãn, các đặc trưng này sẽ trả về null.
					</div>
				)}
				{loading ? (
					<div className="flex-1 flex items-center justify-center text-slate-400 text-xs gap-2 font-mono">
						<Loader2 className="w-4 h-4 animate-spin text-brand-400" />
						<span>Đang tải không gian làm việc luật...</span>
					</div>
				) : (
					<>
						{stepId === 'step-builder' && (
							<RuleStudioWorkspace
								ruleCode={ruleCode}
								setRuleCode={setRuleCode}
								ruleName={ruleName}
								setRuleName={setRuleName}
								status={status}
								setStatus={setStatus}
								action={action}
								setAction={setAction}
								riskWeight={riskWeight}
								setRiskWeight={setRiskWeight}
								description={description}
								setDescription={setDescription}
								changeSummary={changeSummary}
								setChangeSummary={setChangeSummary}
								conditionGroup={conditionGroup}
								setConditionGroup={setConditionGroup}
								saveSuccessNotice={saveSuccessNotice}
								availableFields={availableFields}
								isSchemaLocked={isSchemaLocked}
								isNew={isNew && !currentRule}
								isArchived={isArchived}
								errorMessage={errorMessage}
							/>
						)}

						{stepId === 'step-dryrun' && (
							<RuleDryRunWorkspace
								ruleCode={ruleCode}
								ruleName={ruleName}
								ruleAction={action}
								conditionGroup={conditionGroup}
								currentRule={currentRule}
								errorMessage={errorMessage}
								preferredArtifactId={investigationDraft?.project_id === effectiveProjectId ? investigationDraft.dataset_artifact_id || undefined : undefined}
							/>
						)}
					</>
				)}
			</div>

			{/* Version History Modal */}
			<RuleVersionHistoryModal
				rule={currentRule}
				isOpen={isVersionModalOpen}
				onClose={() => setIsVersionModalOpen(false)}
				onRestoreVersion={handleRestoreVersion}
			/>
		</div>
	);
};
