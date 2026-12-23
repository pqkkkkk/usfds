import { useState, useCallback } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { PageHeader } from '../../layout/PageHeader';
import { OwnerBadge } from '../../common/OwnerBadge';
import { WorkspaceStepper } from '../../layout/WorkspaceStepper';
import { DataProfilingWorkspace } from './DataProfilingWorkspace';
import { SchemaMappingWorkspace } from './SchemaMappingWorkspace';
import { DataValidationWorkspace } from './DataValidationWorkspace';
import { FeatureEngineeringWorkspace } from './FeatureEngineeringWorkspace';
import { FeedbackReadinessBanner } from './FeedbackReadinessBanner';
import { useDatasetPipeline } from '../../../hooks/useDatasetPipeline';
import { useProject } from '@/hooks/useProjects';
import { useActorContext } from '@/hooks/useActorContext';
import type { DataMappingConfig, FeatureEngineeringConfig } from '../../../types/dataset';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  ShieldCheck,
  Sparkles,
  Loader2,
  X,
} from 'lucide-react';

export const DataPipelineWorkspace = () => {
  const { datasetId, stepId = 'step-profiling' } = useParams<{ datasetId: string; stepId: string }>();
  const navigate = useNavigate();
  const { currentProjectId } = useProject();
  const { features, canAccessRecord } = useActorContext(currentProjectId);
  const canOpenModels = features.modelManagement.allowed;

  const [mappingConfig, setMappingConfig] = useState<DataMappingConfig | null>(null);
  const [isMappingValid, setIsMappingValid] = useState<boolean>(false);
  const [feConfig, setFeConfig] = useState<FeatureEngineeringConfig | null>(null);

  const handleMappingConfigChange = useCallback((cfg: DataMappingConfig, valid: boolean) => {
    setMappingConfig(cfg);
    setIsMappingValid(valid);
  }, []);

  const {
    datasetDetail,
    datasetName,
    isLoading,
    currentStep,
    pipelineSteps,
    sourceRawArtifact,
    activeMappedArtifact,
    activeFeArtifact,
    isNewMappingBranch,
    backButtonText,
    handleStepSelect,
    handleBack,
    stepNotice,
    dismissStepNotice,
    saveSchemaMapping,
    isSavingMapping,
    mappingError,
    executeFeatureEngineering,
    isExecutingFE,
    feError,
  } = useDatasetPipeline(datasetId, stepId, currentProjectId);
  const canUpdateDataset = canAccessRecord('updateDataset', datasetDetail?.dataset.user_id);
  const isInferencePendingLabels =
    datasetDetail?.dataset?.dataset_purpose === 'INFERENCE' &&
    datasetDetail?.dataset?.training_readiness !== 'READY';

  return (
    <div className="flex-1 flex flex-col overflow-hidden bg-dark-950">
      {/* Header */}
      <PageHeader
        title={currentStep.label}
        subtitle={currentStep.description}
        badge={`Bước ${currentStep.stepNumber} / 4`}
        badgeColor={
          currentStep.stepNumber === 1
            ? 'blue'
            : currentStep.stepNumber === 2
              ? 'green'
              : currentStep.stepNumber === 3
                ? 'blue'
                : 'purple'
        }
        breadcrumbs={[
          { label: 'Quản lý dữ liệu', tab: 'data-hub' },
          { label: datasetName, tab: 'lineage' },
          { label: currentStep.label }
        ]}
        onNavigate={(tab) => {
          if (tab === 'data-hub') navigate('/datasets');
          if (tab === 'lineage') navigate(`/datasets/${datasetId}`);
        }}
        actions={
          <div className="flex items-center gap-2.5">
            {/* Back Button */}
            <button
              onClick={handleBack}
              className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-300 transition flex items-center gap-1.5"
            >
              <ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
              <span>{backButtonText}</span>
            </button>

            {/* Step 1: Profiling -> Proceed to Mapping */}
            {stepId === 'step-profiling' && canUpdateDataset && (
              <button
                type="button"
                disabled={isInferencePendingLabels}
                title={
                  isInferencePendingLabels
                    ? 'Tập dữ liệu Inference đang chờ phản hồi nhãn tự động; không thể ánh xạ thủ công trước khi sẵn sàng.'
                    : undefined
                }
                onClick={() => handleStepSelect('step-mapping')}
                className={`px-4 py-1.5 rounded-lg text-xs font-semibold transition flex items-center gap-1.5 ${
                  isInferencePendingLabels
                    ? 'bg-dark-700 text-slate-500 cursor-not-allowed border border-dark-600'
                    : 'bg-brand-500 hover:bg-brand-600 text-white shadow-glow-blue'
                }`}
              >
                <span>Tiếp tục tới Ánh xạ lược đồ</span>
                <ArrowRight className="w-3.5 h-3.5" />
              </button>
            )}

            {/* Step 2: Schema Mapping -> Validate Data action */}
            {stepId === 'step-mapping' && canUpdateDataset && (
              <button
                onClick={async () => {
                  if (!mappingConfig || !isMappingValid || isSavingMapping) return;
                  try {
                    const res = await saveSchemaMapping(mappingConfig);
                    if (res?.artifact_id) {
                      navigate(`/datasets/${datasetId}/workspace/step-validation?artifactId=${res.artifact_id}`);
                    }
                  } catch (e) {
                    console.error('Validation failed:', e);
                  }
                }}
                disabled={!isMappingValid || isSavingMapping}
                className={`px-4 py-1.5 rounded-lg text-xs font-semibold transition flex items-center gap-1.5 shadow-glow-blue ${
                  !isMappingValid || isSavingMapping
                    ? 'bg-dark-700 text-slate-500 cursor-not-allowed border border-dark-600'
                    : 'bg-brand-500 hover:bg-brand-600 text-white'
                }`}
                title={!isMappingValid ? 'Vui lòng ánh xạ tất cả trường bắt buộc (User ID, Timestamp, Amount, Label)' : 'Kiểm định lược đồ và tạo báo cáo kiểm định'}
              >
                {isSavingMapping ? (
                  <>
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    <span>Đang kiểm định dữ liệu...</span>
                  </>
                ) : (
                  <>
                    <ShieldCheck className="w-3.5 h-3.5" />
                    <span>Kiểm định dữ liệu</span>
                  </>
                )}
              </button>
            )}

            {/* Step 3: Validation Report -> Proceed to Feature Engineering */}
            {stepId === 'step-validation' && canUpdateDataset && (
              <button
                onClick={() => handleStepSelect('step-feature-eng')}
                className="px-4 py-1.5 rounded-lg bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold shadow-glow-blue transition flex items-center gap-1.5"
              >
                <span>Tiếp tục tới Kỹ nghệ đặc trưng</span>
                <ArrowRight className="w-3.5 h-3.5" />
              </button>
            )}

            {/* Step 4: Feature Engineering -> Execute & Proceed to Training */}
            {stepId === 'step-feature-eng' && (
              <div className="flex items-center gap-2">
                {datasetDetail?.dataset && (
                  <OwnerBadge
                    owner={datasetDetail.dataset.owner}
                    userId={datasetDetail.dataset.user_id}
                    className="px-2.5 py-1 rounded-lg bg-dark-900 border border-dark-700"
                  />
                )}
                {activeFeArtifact && canUpdateDataset && (
                  <button
                    onClick={async () => {
                      if (!feConfig || isExecutingFE || datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS') return;
                      try {
                        await executeFeatureEngineering(feConfig);
                      } catch (e) {
                        console.error('Re-run feature engineering failed:', e);
                      }
                    }}
                    disabled={isExecutingFE || datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS'}
                    title={
                      datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS'
                        ? 'Tập dữ liệu suy luận đang chờ đủ nhãn điều tra trước khi chạy kỹ nghệ đặc trưng'
                        : undefined
                    }
                    className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-brand-300 transition flex items-center gap-1.5 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {isExecutingFE ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Sparkles className="w-3.5 h-3.5 text-brand-400" />
                    )}
                    <span>Chạy lại đặc trưng</span>
                  </button>
                )}

                {((activeFeArtifact && canOpenModels) || (!activeFeArtifact && canUpdateDataset)) && (
                  <button
                    onClick={async () => {
                      if (activeFeArtifact) {
                        navigate('/models');
                      } else {
                        if (!feConfig || isExecutingFE || datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS') return;
                        try {
                          await executeFeatureEngineering(feConfig);
                        } catch (e) {
                          console.error('Feature engineering failed:', e);
                        }
                      }
                    }}
                    disabled={
                      !activeFeArtifact &&
                      (!feConfig || isExecutingFE || datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS')
                    }
                    title={
                      !activeFeArtifact && datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS'
                        ? 'Tập dữ liệu suy luận đang chờ đủ nhãn điều tra trước khi chạy kỹ nghệ đặc trưng'
                        : undefined
                    }
                    className={`px-4 py-1.5 rounded-lg text-xs font-semibold transition flex items-center gap-1.5 ${
                      !activeFeArtifact &&
                      (!feConfig || isExecutingFE || datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS')
                        ? 'bg-dark-700 text-slate-500 cursor-not-allowed border border-dark-600'
                        : 'bg-brand-500 hover:bg-brand-600 text-white shadow-glow-blue'
                    }`}
                  >
                    {isExecutingFE ? (
                      <>
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        <span>Đang chạy kỹ nghệ đặc trưng...</span>
                      </>
                    ) : activeFeArtifact ? (
                      <>
                        <span>Tiếp tục tới Huấn luyện mô hình</span>
                        <ArrowRight className="w-3.5 h-3.5" />
                      </>
                    ) : (
                      <>
                        <Sparkles className="w-3.5 h-3.5" />
                        <span>Chạy kỹ nghệ đặc trưng</span>
                      </>
                    )}
                  </button>
                )}
              </div>
            )}
          </div>
        }
      />

      {/* Stepper Navigation */}
      <WorkspaceStepper
        steps={pipelineSteps}
        currentStepId={stepId}
        onSelectStep={handleStepSelect}
        branchName={isNewMappingBranch ? 'new-schema-branch' : (activeMappedArtifact ? `branch-${activeMappedArtifact.artifact_id.slice(-6)}` : 'main')}
        forkedFromArtifactId={activeMappedArtifact?.artifact_id || sourceRawArtifact?.artifact_id}
      />

      {stepNotice && (
        <div
          role="status"
          className="mx-6 mt-3 px-4 py-2.5 rounded-xl bg-amber-500/15 border border-amber-500/30 text-amber-200 text-xs flex items-center justify-between gap-3"
        >
          <div className="flex items-center gap-2 min-w-0">
            <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" aria-hidden="true" />
            <span>{stepNotice}</span>
          </div>
          <button
            type="button"
            onClick={dismissStepNotice}
            aria-label="Đóng thông báo"
            className="p-1 rounded-lg text-amber-300 hover:text-amber-200 hover:bg-amber-500/20 transition focus-ring shrink-0"
          >
            <X className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
        </div>
      )}

      {datasetDetail?.dataset && currentProjectId && datasetDetail.dataset.dataset_purpose === 'INFERENCE' && (
        <FeedbackReadinessBanner
          dataset={datasetDetail.dataset}
          projectId={currentProjectId}
          canUpdateDataset={canUpdateDataset}
        />
      )}

      {/* Workspace Body */}
      <div className="flex-1 flex flex-col overflow-hidden">
        {isLoading && !datasetDetail ? (
          <div className="flex-1 flex items-center justify-center text-slate-400 text-xs gap-2">
            <Loader2 className="w-4 h-4 animate-spin text-brand-400" />
            <span>Đang tải dữ liệu không gian làm việc...</span>
          </div>
        ) : (
          <>
            {/* Step 1: RAW Data & Profiling */}
            {stepId === 'step-profiling' && (
              <DataProfilingWorkspace
                datasetName={datasetName}
                artifact={sourceRawArtifact}
              />
            )}

            {/* Step 2: Schema Mapping */}
            {stepId === 'step-mapping' && (
              <SchemaMappingWorkspace
                rawArtifact={sourceRawArtifact}
                mappedArtifact={activeMappedArtifact}
                onConfigChange={handleMappingConfigChange}
                saveError={mappingError}
              />
            )}

            {/* Step 3: Data Validation Report */}
            {stepId === 'step-validation' && (
              <DataValidationWorkspace
                datasetId={datasetId || ''}
                datasetName={datasetName}
                mappedArtifact={activeMappedArtifact}
              />
            )}

            {/* Step 4: Feature Engineering */}
            {stepId === 'step-feature-eng' && (
              <FeatureEngineeringWorkspace
                projectId={currentProjectId || ''}
                datasetId={datasetId}
                mappedArtifact={activeMappedArtifact}
                feArtifact={activeFeArtifact}
                onConfigChange={setFeConfig}
                executionError={feError}
              />
            )}
          </>
        )}
      </div>
    </div>
  );
};

export default DataPipelineWorkspace;
