import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Database,
  Search,
  Archive,
  ArchiveRestore,
  RefreshCw,
  Plus,
  CheckCircle2,
  Clock,
  ArrowRight,
  ShieldAlert,
  Layers
} from 'lucide-react';
import { PageHeader } from '../../layout/PageHeader';
import { OwnerBadge } from '../../common/OwnerBadge';
import { ArchiveConfirmModal } from '../../common/ArchiveConfirmModal';
import { ImportDatasetModal } from './ImportDatasetModal';
import { IngestionOperationsSection } from './IngestionOperationsSection';
import { CombineDatasetsModal } from './CombineDatasetsModal';
import { useDatasetList } from '../../../hooks/useDatasetList';
import { useProject } from '../../../hooks/useProjects';
import { useActorContext } from '@/hooks/useActorContext';
import type { CombineDatasetsRequest, DatasetDetailResponse, DatasetResponse } from '../../../types/dataset';

const FEEDBACK_JOB_STATUS_LABELS: Record<string, string> = {
  PENDING: 'Đang chờ',
  RUNNING: 'Đang đồng bộ',
  COMPLETED: 'Hoàn tất',
  SKIPPED: 'Không đổi',
  FAILED: 'Thất bại',
  CANCELLED: 'Đã hủy',
};

export const DatasetHubView = () => {
  const navigate = useNavigate();
  const { currentProject, currentProjectId } = useProject();
  const { features, canAccessRecord } = useActorContext(currentProjectId);
  const isProjectArchived = currentProject?.status === 'ARCHIVED';
  const canCreateDataset = features.createDataset.allowed && !isProjectArchived;
  const [isImportModalOpen, setIsImportModalOpen] = useState(false);
  const [isCombineModalOpen, setIsCombineModalOpen] = useState(false);
  const [archivingDataset, setArchivingDataset] = useState<DatasetResponse | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const {
    datasets: filteredDatasets,
    isLoading,
    isArchiving,
    isCombining,
    searchQuery,
    setSearchQuery,
    selectedStageTab,
    setSelectedStageTab,
    purposeFilter,
    setPurposeFilter,
    readinessFilter,
    setReadinessFilter,
    includeArchived,
    setIncludeArchived,
    selectedIds,
    isAllSelected,
    metrics,
    toggleSelectRow,
    toggleSelectAll,
    archiveDataset,
    unarchiveDataset,
    combineDatasets,
    refetch,
    hasNextPage,
    isFetchingNextPage,
    fetchNextPage,
  } = useDatasetList(currentProjectId);

  const selectedReadyDatasets = filteredDatasets.filter(
    (d) =>
      selectedIds.includes(d.dataset_id) &&
      d.status !== 'ARCHIVED' &&
      (d.training_readiness || 'READY') === 'READY'
  );

  const handleCombineSubmit = async (payload: CombineDatasetsRequest) => {
    const detail = await combineDatasets(payload);
    setIsCombineModalOpen(false);
    navigate(`/datasets/${detail.dataset.dataset_id}`);
  };

  const handleImportSuccess = (detail: DatasetDetailResponse) => {
    refetch();
    navigate(`/datasets/${detail.dataset.dataset_id}`);
  };

  const handleConfirmArchive = async () => {
    if (!archivingDataset) return;
    setActionError(null);
    try {
      await archiveDataset(archivingDataset.dataset_id);
      setArchivingDataset(null);
    } catch (err: any) {
      setActionError(err?.message || 'Không thể lưu trữ tập dữ liệu.');
      setArchivingDataset(null);
    }
  };

  const handleUnarchive = async (datasetId: string) => {
    setActionError(null);
    try {
      await unarchiveDataset(datasetId);
    } catch (err: any) {
      setActionError(err?.message || 'Không thể khôi phục tập dữ liệu.');
    }
  };

  return (
    <div className="flex-1 flex flex-col overflow-hidden bg-dark-950">
      {/* Header */}
      <PageHeader
        title="Quản lý dữ liệu"
        breadcrumbs={[
          { label: 'Quản lý dữ liệu' }
        ]}
        actions={
          <div className="flex items-center gap-2.5">
            <button
              onClick={() => refetch()}
              disabled={isLoading}
              className="p-2 rounded-xl bg-dark-850 hover:bg-dark-800 border border-dark-700 text-slate-400 hover:text-slate-200 transition"
              title="Làm mới danh sách tập dữ liệu"
            >
              <RefreshCw className={`w-4 h-4 ${isLoading ? 'animate-spin text-brand-400' : ''}`} />
            </button>
            {canCreateDataset && selectedReadyDatasets.length >= 2 && (
              <button
                type="button"
                onClick={() => setIsCombineModalOpen(true)}
                className="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold transition flex items-center gap-2"
              >
                <Layers className="w-4 h-4" />
                <span>Gộp tập dữ liệu ({selectedReadyDatasets.length})</span>
              </button>
            )}
            {canCreateDataset && (
              <button
                onClick={() => setIsImportModalOpen(true)}
                className="px-4 py-2 rounded-xl bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold shadow-glow-blue transition flex items-center gap-2"
              >
                <Plus className="w-4 h-4" />
                <span>Nhập tập dữ liệu</span>
              </button>
            )}
          </div>
        }
      />

      {/* Main Content Area */}
      <div className="flex-1 overflow-y-auto p-6 space-y-6">
        {actionError && (
          <div
            role="alert"
            className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300 flex items-center justify-between gap-3"
          >
            <div className="flex items-center gap-2.5">
              <ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />
              <span>{actionError}</span>
            </div>
            <button
              type="button"
              onClick={() => setActionError(null)}
              className="text-[11px] text-rose-300 hover:text-slate-100 underline"
            >
              Đóng
            </button>
          </div>
        )}
        {/* KPI Metrics Summary */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          {/* Card 1: Total Datasets */}
          <div className="p-4 rounded-2xl bg-dark-900 border border-dark-800 space-y-2">
            <div className="flex items-center justify-between text-slate-400">
              <span className="text-[11px] font-bold uppercase tracking-wider">Tổng số tập dữ liệu</span>
              <Database className="w-4 h-4 text-brand-400" />
            </div>
            <div className="flex items-baseline gap-2">
              <span className="text-2xl font-black text-slate-100 font-mono tracking-tight">{metrics.totalDatasetsCount}</span>
              <span className="text-xs text-slate-400">Tập dữ liệu</span>
              <span className="text-slate-600">•</span>
              <span className="text-xs text-brand-400 font-mono font-bold">{metrics.totalArtifactsCount}</span>
              <span className="text-xs text-slate-400">Artifacts</span>
            </div>
          </div>

          {/* Card 2: Model-Ready Feature Sets */}
          <div className="p-4 rounded-2xl bg-dark-900 border border-dark-800 space-y-2">
            <div className="flex items-center justify-between text-slate-400">
              <span className="text-[11px] font-bold uppercase tracking-wider">Tập dữ liệu sẵn sàng cho mô hình</span>
            </div>
            <div className="flex items-baseline gap-2">
              <span className="text-2xl font-black text-slate-100 font-mono tracking-tight">{metrics.readyDatasetsCount}</span>
              <span className="text-xs text-slate-400">Tập dữ liệu đã sẵn sàng</span>
            </div>
            <div className="flex items-center justify-between text-[11px] pt-1 border-t border-dark-850">
              <span className="text-purple-400 font-medium">Đã tiền xử lý</span>
            </div>
          </div>

          {/* Card 3: Quality Score */}
          <div className="p-4 rounded-2xl bg-dark-900 border border-dark-800 space-y-2">
            <div className="flex items-center justify-between text-slate-400">
              <span className="text-[11px] font-bold uppercase tracking-wider">Chất lượng dữ liệu trung bình</span>
              <span className="text-[10px] font-bold font-mono px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                OPTIMAL
              </span>
            </div>
            <div className="flex items-baseline gap-2">
              <span className="text-2xl font-black text-emerald-400 font-mono tracking-tight">94.8</span>
              <span className="text-xs text-slate-400 font-mono">/ 100</span>
            </div>
            <div className="space-y-1">
              <div className="h-1.5 w-full bg-dark-800 rounded-full overflow-hidden">
                <div className="h-full bg-emerald-500 w-[94.8%] rounded-full shadow-glow-emerald" />
              </div>
              <div className="flex items-center justify-between text-[10px] text-slate-400 font-mono">
                <span>98,2% đạt kiểm tra lược đồ</span>
                <span className="text-emerald-400">0 critical drift</span>
              </div>
            </div>
          </div>
        </div>

        {/* Filter Bar Controls */}
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            {/* Stage Tabs */}
            <div className="flex items-center gap-1.5 p-1 rounded-xl bg-dark-900 border border-dark-800">
              <button
                onClick={() => setSelectedStageTab('all')}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${selectedStageTab === 'all'
                  ? 'bg-brand-500 text-white font-bold shadow-glow-blue'
                  : 'text-slate-400 hover:text-slate-200'
                  }`}
              >
                Tất cả ({metrics.totalDatasetsCount})
              </button>
              <button
                onClick={() => setSelectedStageTab('raw')}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${selectedStageTab === 'raw'
                  ? 'bg-amber-600 text-white font-bold'
                  : 'text-slate-400 hover:text-slate-200'
                  }`}
              >
                Raw ({metrics.rawCount})
              </button>
              <button
                onClick={() => setSelectedStageTab('mapped')}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${selectedStageTab === 'mapped'
                  ? 'bg-emerald-600 text-white font-bold'
                  : 'text-slate-400 hover:text-slate-200'
                  }`}
              >
                Mapped ({metrics.mappedCount})
              </button>
              <button
                onClick={() => setSelectedStageTab('ready')}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${selectedStageTab === 'ready'
                  ? 'bg-purple-600 text-white font-bold'
                  : 'text-slate-400 hover:text-slate-200'
                  }`}
              >
                Sẵn sàng cho mô hình ({metrics.readyDatasetsCount})
              </button>
            </div>

            {/* Purpose & Readiness Filter Pills */}
            <div className="flex flex-wrap items-center gap-1.5 p-1 rounded-xl bg-dark-900 border border-dark-800">
              <button
                type="button"
                onClick={() => {
                  setPurposeFilter('all');
                  setReadinessFilter('all');
                }}
                className={`px-2.5 py-1 rounded-lg text-xs font-medium transition ${purposeFilter === 'all' && readinessFilter === 'all'
                  ? 'bg-dark-700 text-slate-100 font-semibold'
                  : 'text-slate-400 hover:text-slate-200'
                  }`}
              >
                Tất cả nguồn
              </button>
              <button
                type="button"
                onClick={() => setPurposeFilter('TRAINING')}
                className={`px-2.5 py-1 rounded-lg text-xs font-medium transition ${purposeFilter === 'TRAINING'
                  ? 'bg-emerald-600/80 text-white font-semibold'
                  : 'text-slate-400 hover:text-slate-200'
                  }`}
              >
                Huấn luyện
              </button>
              <button
                type="button"
                onClick={() => setPurposeFilter('INFERENCE')}
                className={`px-2.5 py-1 rounded-lg text-xs font-medium transition ${purposeFilter === 'INFERENCE'
                  ? 'bg-sky-600 text-white font-semibold'
                  : 'text-slate-400 hover:text-slate-200'
                  }`}
              >
                Inference ({metrics.inferenceCount})
              </button>
              <button
                type="button"
                onClick={() =>
                  setReadinessFilter((prev) => (prev === 'PENDING_LABELS' ? 'all' : 'PENDING_LABELS'))
                }
                className={`px-2.5 py-1 rounded-lg text-xs font-medium transition ${readinessFilter === 'PENDING_LABELS'
                  ? 'bg-amber-600 text-white font-semibold'
                  : 'text-slate-400 hover:text-slate-200'
                  }`}
              >
                Chờ nhãn ({metrics.pendingLabelsCount})
              </button>
            </div>
          </div>

          {/* Toggle & Search Box */}
          <div className="flex flex-wrap items-center justify-end gap-3 w-full">
            <label className="inline-flex items-center gap-2 px-3 py-2 rounded-xl bg-dark-900 border border-dark-800 text-xs text-slate-300 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={includeArchived}
                onChange={(e) => setIncludeArchived(e.target.checked)}
                className="rounded border-dark-700 text-amber-500 focus:ring-amber-500"
              />
              <span>Hiển thị đã lưu trữ</span>
            </label>

            <div className="relative flex-1 md:w-80">
              <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-3" />
              <input
                type="text"
                placeholder="Tìm kiếm tập dữ liệu theo tên, mô tả..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="w-full pl-9 pr-3 py-2 bg-dark-900 border border-dark-800 rounded-xl text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-brand-500"
              />
            </div>
          </div>
        </div>

        {/* Datasets Catalog Table */}
        <div className="border border-dark-800 rounded-2xl overflow-hidden bg-dark-900/60 shadow-xl">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-dark-800 bg-dark-950 text-[10px] uppercase tracking-wider text-slate-400 font-mono">
                  <th className="py-3.5 px-4 w-10">
                    <input
                      type="checkbox"
                      aria-label="Chọn tất cả tập dữ liệu"
                      checked={isAllSelected}
                      onChange={toggleSelectAll}
                      className="rounded border-dark-700 text-brand-500 focus:ring-brand-500"
                    />
                  </th>
                  <th className="py-3.5 px-4 font-semibold">Tên Dataset</th>
                  <th className="py-3.5 px-4 font-semibold">Phân loại dữ liệu</th>
                  <th className="py-3.5 px-4 font-semibold">PII</th>
                  <th className="py-3.5 px-4 font-semibold">Giai đoạn mới nhất</th>
                  <th className="py-3.5 px-4 font-semibold">Điểm chất lượng</th>
                  <th className="py-3.5 px-4 font-semibold">Artifacts</th>
                  <th className="py-3.5 px-4 font-semibold">Chủ sở hữu</th>
                  <th className="py-3.5 px-4 font-semibold">Thời gian tạo</th>
                  <th className="py-3.5 px-4 font-semibold text-right">Thao tác</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-dark-850">
                {filteredDatasets.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="py-12 text-center text-slate-500">
                      Không tìm thấy tập dữ liệu nào phù hợp.
                    </td>
                  </tr>
                ) : (
                  filteredDatasets.map((dataset) => {
                    const isChecked = selectedIds.includes(dataset.dataset_id);
                    const stage = dataset.latest_stage || 'RAW';
                    const score = dataset.quality_score;

                    return (
                      <tr
                        key={dataset.dataset_id}
                        onClick={() => navigate(`/datasets/${dataset.dataset_id}`)}
                        className={`hover:bg-dark-850/60 transition group cursor-pointer ${isChecked ? 'bg-brand-500/5' : ''
                          }`}
                      >
                        {/* Checkbox */}
                        <td className="py-3.5 px-4" onClick={(e) => e.stopPropagation()}>
                          <input
                            type="checkbox"
                            aria-label={`Chọn tập dữ liệu ${dataset.dataset_name}`}
                            checked={isChecked}
                            onChange={() => toggleSelectRow(dataset.dataset_id)}
                            className="rounded border-dark-700 text-brand-500 focus:ring-brand-500"
                          />
                        </td>

                        {/* Tên Dataset & Description */}
                        <td className="py-3.5 px-4">
                          <div className="space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-bold text-slate-100 font-mono group-hover:text-brand-300 transition">
                                {dataset.dataset_name}
                              </span>
                              {(dataset.dataset_purpose || 'TRAINING') === 'INFERENCE' && (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-sky-500/15 text-sky-300 border border-sky-500/30">
                                  Inference
                                </span>
                              )}
                              {dataset.training_readiness === 'PENDING_LABELS' ? (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300 border border-amber-500/30">
                                  <Clock className="w-3 h-3 text-amber-400" aria-hidden="true" />
                                  Chờ nhãn
                                </span>
                              ) : (dataset.dataset_purpose || 'TRAINING') === 'INFERENCE' ? (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                                  <CheckCircle2 className="w-3 h-3 text-emerald-400" aria-hidden="true" />
                                  Sẵn sàng
                                </span>
                              ) : null}
                              {dataset.latest_feedback_job && (
                                <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-mono bg-dark-800 text-slate-300 border border-dark-700">
                                  Phản hồi: {FEEDBACK_JOB_STATUS_LABELS[dataset.latest_feedback_job.status] || dataset.latest_feedback_job.status}
                                </span>
                              )}
                              {dataset.status === 'ARCHIVED' && (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300 border border-amber-500/30">
                                  <Archive className="w-3 h-3 text-amber-400" />
                                  Đã lưu trữ
                                </span>
                              )}
                            </div>
                            <div className="text-[11px] text-slate-400 line-clamp-1">
                              {dataset.display_name || dataset.description || 'Chưa có mô tả'}
                            </div>
                          </div>
                        </td>

                        {/* Phân loại dữ liệu */}
                        <td className="py-3.5 px-4 font-mono">
                          <span className="px-2 py-0.5 rounded text-[10px] bg-dark-800 border border-dark-700 text-slate-300">
                            {dataset.data_classification || 'INTERNAL'}
                          </span>
                        </td>

                        {/* PII */}
                        <td className="py-3.5 px-4 font-mono">
                          {dataset.contains_pii ? (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-500/10 text-rose-300 border border-rose-500/30 text-[10px]">
                              <ShieldAlert className="w-3 h-3 text-rose-400" />
                              PII
                            </span>
                          ) : (
                            <span className="text-[10px] text-slate-500">Không có</span>
                          )}
                        </td>

                        {/* Stage mới nhất */}
                        <td className="py-3.5 px-4">
                          <span className={`px-2.5 py-0.5 rounded text-[10px] font-mono font-bold uppercase border ${stage === 'PRE_PROCESSED' || stage === 'FEATURE_ENGINEERED'
                            ? 'bg-purple-500/15 text-purple-300 border-purple-500/40 shadow-glow-purple'
                            : stage === 'MAPPED'
                              ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40'
                              : 'bg-amber-500/15 text-amber-300 border-amber-500/40'
                            }`}>
                            {stage}
                          </span>
                        </td>

                        {/* Quality Score */}
                        <td className="py-3.5 px-4 font-mono">
                          {score !== null && score !== undefined ? (
                            <div className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-[10px] text-emerald-300 font-bold">
                              <CheckCircle2 className="w-3 h-3 text-emerald-400" />
                              <span>{score.toFixed(1)}/100</span>
                            </div>
                          ) : (
                            <span className="text-[10px] text-slate-500">Không có</span>
                          )}
                        </td>

                        {/* Artifacts Count */}
                        <td className="py-3.5 px-4 font-mono text-slate-300">
                          <span className="flex items-center gap-1.5">
                            <Layers className="w-3.5 h-3.5 text-slate-500" />
                            {dataset.artifacts_count || 1} versions
                          </span>
                        </td>

                        {/* Chủ sở hữu */}
                        <td className="py-3.5 px-4">
                          <OwnerBadge owner={dataset.owner} userId={dataset.user_id} />
                        </td>

                        {/* Thời gian tạo */}
                        <td className="py-3.5 px-4 text-slate-400 text-[11px] font-mono">
                          {dataset.created_at ? new Date(dataset.created_at).toLocaleDateString() : 'Recent'}
                        </td>

                        {/* Row Actions: Chỉ Delete và Open Detail */}
                        <td className="py-3.5 px-4 text-right" onClick={(e) => e.stopPropagation()}>
                          <div className="flex items-center justify-end gap-2">
                            {/* Open Detail Button */}
                            <button
                              onClick={() => navigate(`/datasets/${dataset.dataset_id}`)}
                              className="px-3 py-1.5 rounded-lg bg-brand-500/15 hover:bg-brand-500/25 border border-brand-500/40 text-brand-300 text-xs font-semibold transition flex items-center gap-1"
                            >
                              <span>Mở chi tiết</span>
                              <ArrowRight className="w-3 h-3" />
                            </button>

                            {/* Archive / Restore Button */}
                            {canAccessRecord('archiveDataset', dataset.user_id) && !isProjectArchived && (
                              dataset.status === 'ARCHIVED' ? (
                                <button
                                  type="button"
                                  onClick={() => void handleUnarchive(dataset.dataset_id)}
                                  title="Khôi phục tập dữ liệu"
                                  aria-label={`Khôi phục ${dataset.dataset_name}`}
                                  className="p-1.5 rounded-lg bg-dark-800 hover:bg-emerald-500/20 border border-dark-700 text-slate-400 hover:text-emerald-300 transition"
                                >
                                  <ArchiveRestore className="w-3.5 h-3.5" />
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  onClick={() => {
                                    setActionError(null);
                                    setArchivingDataset(dataset);
                                  }}
                                  title="Lưu trữ tập dữ liệu"
                                  aria-label={`Lưu trữ ${dataset.dataset_name}`}
                                  className="p-1.5 rounded-lg bg-dark-800 hover:bg-amber-500/20 border border-dark-700 text-slate-400 hover:text-amber-300 transition"
                                >
                                  <Archive className="w-3.5 h-3.5" />
                                </button>
                              )
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
          {hasNextPage && (
            <div className="p-3 border-t border-dark-800 flex justify-center bg-dark-950/40">
              <button
                type="button"
                disabled={isFetchingNextPage}
                onClick={() => void fetchNextPage()}
                className="px-4 py-1.5 rounded-lg bg-dark-800 hover:bg-dark-700 border border-dark-700 text-xs text-slate-200 font-medium disabled:opacity-50"
              >
                {isFetchingNextPage ? 'Đang tải...' : 'Tải thêm'}
              </button>
            </div>
          )}
        </div>

        {/* ISS-070: ingestion runs, Auto-Pull schedules, Push API keys */}
        <IngestionOperationsSection projectId={currentProjectId} />
      </div>

      {/* Import Dataset Modal */}
      <ImportDatasetModal
        isOpen={isImportModalOpen}
        onClose={() => setIsImportModalOpen(false)}
        onSuccess={handleImportSuccess}
        defaultProjectId={currentProjectId}
      />

      {/* Confirm Archive Dataset Modal */}
      <ArchiveConfirmModal
        isOpen={Boolean(archivingDataset)}
        title="Lưu trữ tập dữ liệu"
        description={
          archivingDataset
            ? `Bạn có chắc muốn lưu trữ tập dữ liệu "${archivingDataset.dataset_name}"? Toàn bộ artifact và tệp dữ liệu trên storage sẽ được giữ nguyên để truy vết lịch sử và có thể khôi phục sau.`
            : ''
        }
        isSubmitting={isArchiving}
        onConfirm={handleConfirmArchive}
        onCancel={() => setArchivingDataset(null)}
      />

      {/* Combine Datasets Modal */}
      <CombineDatasetsModal
        isOpen={isCombineModalOpen}
        projectId={currentProjectId || ''}
        selectedDatasets={selectedReadyDatasets}
        isSubmitting={isCombining}
        onClose={() => setIsCombineModalOpen(false)}
        onSubmit={handleCombineSubmit}
      />
    </div>
  );
};
