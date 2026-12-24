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
import { MetricStrip } from '../../common/MetricStrip';
import { Spinner } from '../../common/Spinner';
import { EmptyState } from '../../common/EmptyState';
import { Button } from '../../common/Button';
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
        <MetricStrip
          aria-label="Thống kê tập dữ liệu"
          items={[
            {
              label: 'Tổng số tập dữ liệu',
              value: metrics.totalDatasetsCount,
              subtext: `${metrics.totalArtifactsCount} artifacts · ${metrics.inferenceCount} Inference`,
              icon: <Database className="w-4 h-4" aria-hidden="true" />,
              iconClassName: 'bg-brand-500/15 text-brand-400',
            },
            {
              label: 'Tập dữ liệu sẵn sàng cho mô hình',
              value: metrics.readyDatasetsCount,
              valueClassName: 'text-purple-400',
              subtext: metrics.pendingLabelsCount > 0 ? `${metrics.pendingLabelsCount} tập đang chờ nhãn` : 'Đã tiền xử lý',
              icon: <Layers className="w-4 h-4" aria-hidden="true" />,
              iconClassName: 'bg-purple-500/15 text-purple-400',
            },
            {
              label: 'Chất lượng dữ liệu trung bình',
              value: metrics.avgQualityScore !== null ? `${metrics.avgQualityScore.toFixed(1)} / 100` : '—',
              valueClassName: metrics.avgQualityScore !== null ? 'text-emerald-400' : 'text-slate-400',
              subtext:
                metrics.avgQualityScore !== null
                  ? `Trung bình trên ${metrics.scoredDatasetsCount} tập dữ liệu`
                  : 'Chưa có điểm đánh giá',
              icon: <CheckCircle2 className="w-4 h-4" aria-hidden="true" />,
              iconClassName: 'bg-emerald-500/15 text-emerald-400',
            },
          ]}
        />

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
          {isLoading && filteredDatasets.length === 0 ? (
            <div className="py-12">
              <Spinner label="Đang tải danh sách tập dữ liệu..." />
            </div>
          ) : filteredDatasets.length === 0 ? (
            <EmptyState
              title={
                searchQuery || selectedStageTab !== 'all' || purposeFilter !== 'all' || readinessFilter !== 'all'
                  ? 'Không tìm thấy tập dữ liệu phù hợp'
                  : 'Chưa có tập dữ liệu nào'
              }
              description={
                searchQuery || selectedStageTab !== 'all' || purposeFilter !== 'all' || readinessFilter !== 'all'
                  ? 'Thử thay đổi từ khóa tìm kiếm hoặc các bộ lọc giai đoạn/nguồn dữ liệu.'
                  : 'Nhập tập dữ liệu đầu tiên để bắt đầu chuẩn hóa lược đồ, kiểm tra chất lượng và huấn luyện mô hình.'
              }
              action={
                searchQuery || selectedStageTab !== 'all' || purposeFilter !== 'all' || readinessFilter !== 'all' ? (
                  <Button
                    variant="secondary"
                    onClick={() => {
                      setSearchQuery('');
                      setSelectedStageTab('all');
                      setPurposeFilter('all');
                      setReadinessFilter('all');
                    }}
                  >
                    Đặt lại bộ lọc
                  </Button>
                ) : canCreateDataset ? (
                  <Button onClick={() => setIsImportModalOpen(true)}>
                    <Plus className="w-4 h-4" aria-hidden="true" />
                    <span>Nhập tập dữ liệu đầu tiên</span>
                  </Button>
                ) : undefined
              }
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <caption className="sr-only">Danh sách tập dữ liệu trong dự án</caption>
                <thead>
                  <tr className="border-b border-dark-800 bg-dark-950 text-[10px] uppercase tracking-wider text-slate-400 font-mono">
                    <th scope="col" className="py-3 px-3 w-9">
                      <input
                        type="checkbox"
                        aria-label="Chọn tất cả tập dữ liệu"
                        checked={isAllSelected}
                        onChange={toggleSelectAll}
                        className="rounded border-dark-700 text-brand-500 focus:ring-brand-500"
                      />
                    </th>
                    <th scope="col" className="py-3 px-3 font-semibold">Tên tập dữ liệu</th>
                    <th scope="col" className="py-3 px-2.5 font-semibold whitespace-nowrap">Phân loại</th>
                    <th scope="col" className="py-3 px-2.5 font-semibold whitespace-nowrap">PII</th>
                    <th scope="col" className="py-3 px-2.5 font-semibold whitespace-nowrap">Giai đoạn</th>
                    <th scope="col" className="py-3 px-2.5 font-semibold whitespace-nowrap">Chất lượng</th>
                    <th scope="col" className="py-3 px-2.5 font-semibold whitespace-nowrap">Artifacts</th>
                    <th scope="col" className="py-3 px-2.5 font-semibold whitespace-nowrap">Chủ sở hữu</th>
                    <th scope="col" className="py-3 px-2.5 font-semibold whitespace-nowrap">Ngày tạo</th>
                    <th scope="col" className="py-3 px-3 font-semibold text-right whitespace-nowrap">Thao tác</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-dark-850">
                  {filteredDatasets.map((dataset) => {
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
                        <td className="py-3 px-3" onClick={(e) => e.stopPropagation()}>
                          <input
                            type="checkbox"
                            aria-label={`Chọn tập dữ liệu ${dataset.dataset_name}`}
                            checked={isChecked}
                            onChange={() => toggleSelectRow(dataset.dataset_id)}
                            className="rounded border-dark-700 text-brand-500 focus:ring-brand-500"
                          />
                        </td>

                        {/* Tên Dataset & Description */}
                        <td className="py-3 px-3 max-w-[230px]">
                          <div className="space-y-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="font-bold text-slate-100 font-mono group-hover:text-brand-300 transition truncate">
                                {dataset.dataset_name}
                              </span>
                              {(dataset.dataset_purpose || 'TRAINING') === 'INFERENCE' && (
                                <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-sky-500/15 text-sky-300 border border-sky-500/30 whitespace-nowrap">
                                  Inference
                                </span>
                              )}
                              {dataset.training_readiness === 'PENDING_LABELS' ? (
                                <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300 border border-amber-500/30 whitespace-nowrap">
                                  <Clock className="w-3 h-3 text-amber-400" aria-hidden="true" />
                                  Chờ nhãn
                                </span>
                              ) : (dataset.dataset_purpose || 'TRAINING') === 'INFERENCE' ? (
                                <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 whitespace-nowrap">
                                  <CheckCircle2 className="w-3 h-3 text-emerald-400" aria-hidden="true" />
                                  Sẵn sàng
                                </span>
                              ) : null}
                              {dataset.latest_feedback_job && (
                                <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-mono bg-dark-800 text-slate-300 border border-dark-700 whitespace-nowrap">
                                  Phản hồi: {FEEDBACK_JOB_STATUS_LABELS[dataset.latest_feedback_job.status] || dataset.latest_feedback_job.status}
                                </span>
                              )}
                              {dataset.status === 'ARCHIVED' && (
                                <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-500/15 text-amber-300 border border-amber-500/30 whitespace-nowrap">
                                  <Archive className="w-3 h-3 text-amber-400" aria-hidden="true" />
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
                        <td className="py-3 px-2.5 font-mono whitespace-nowrap">
                          <span className="px-2 py-0.5 rounded text-[10px] bg-dark-800 border border-dark-700 text-slate-300">
                            {dataset.data_classification || 'INTERNAL'}
                          </span>
                        </td>

                        {/* PII */}
                        <td className="py-3 px-2.5 font-mono whitespace-nowrap">
                          {dataset.contains_pii ? (
                            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-rose-500/10 text-rose-300 border border-rose-500/30 text-[10px]">
                              <ShieldAlert className="w-3 h-3 text-rose-400" aria-hidden="true" />
                              PII
                            </span>
                          ) : (
                            <span className="text-[10px] text-slate-500">Không</span>
                          )}
                        </td>

                        {/* Stage mới nhất */}
                        <td className="py-3 px-2.5 whitespace-nowrap">
                          <span className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold uppercase border ${stage === 'PRE_PROCESSED' || stage === 'FEATURE_ENGINEERED'
                            ? 'bg-purple-500/15 text-purple-300 border-purple-500/40 shadow-glow-purple'
                            : stage === 'MAPPED'
                              ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40'
                              : 'bg-amber-500/15 text-amber-300 border-amber-500/40'
                            }`}>
                            {stage}
                          </span>
                        </td>

                        {/* Quality Score */}
                        <td className="py-3 px-2.5 font-mono whitespace-nowrap">
                          {score !== null && score !== undefined ? (
                            <div className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-[10px] text-emerald-300 font-bold">
                              <CheckCircle2 className="w-3 h-3 text-emerald-400" aria-hidden="true" />
                              <span>{score.toFixed(1)}/100</span>
                            </div>
                          ) : (
                            <span className="text-[10px] text-slate-500">—</span>
                          )}
                        </td>

                        {/* Artifacts Count */}
                        <td className="py-3 px-2.5 font-mono text-slate-300 whitespace-nowrap">
                          <span className="inline-flex items-center gap-1">
                            <Layers className="w-3.5 h-3.5 text-slate-500 shrink-0" aria-hidden="true" />
                            <span>{dataset.artifacts_count || 1} bản</span>
                          </span>
                        </td>

                        {/* Chủ sở hữu */}
                        <td className="py-3 px-2.5 whitespace-nowrap">
                          <OwnerBadge owner={dataset.owner} userId={dataset.user_id} />
                        </td>

                        {/* Thời gian tạo */}
                        <td className="py-3 px-2.5 text-slate-400 text-[11px] font-mono whitespace-nowrap">
                          {dataset.created_at ? new Date(dataset.created_at).toLocaleDateString('vi-VN') : '—'}
                        </td>

                        {/* Row Actions: Chỉ Delete và Open Detail */}
                        <td className="py-3 px-3 text-right whitespace-nowrap" onClick={(e) => e.stopPropagation()}>
                          <div className="flex items-center justify-end gap-1.5">
                            {/* Open Detail Button */}
                            <button
                              type="button"
                              onClick={() => navigate(`/datasets/${dataset.dataset_id}`)}
                              className="px-2.5 py-1 rounded-lg bg-brand-500/15 hover:bg-brand-500/25 border border-brand-500/40 text-brand-300 text-xs font-semibold transition inline-flex items-center gap-1 whitespace-nowrap focus-ring"
                            >
                              <span>Chi tiết</span>
                              <ArrowRight className="w-3 h-3" aria-hidden="true" />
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
                  })}
                </tbody>
              </table>
            </div>
          )}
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
