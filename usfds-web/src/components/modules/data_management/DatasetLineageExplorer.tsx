import { useParams, useNavigate } from 'react-router-dom';
import {
  GitBranch,
  ChevronRight,
  ChevronDown,
  Folder,
  FolderOpen,
  FileCode,
  ArrowLeft,
  Sliders,
  FileCheck2,
  Network,
  Sparkles,
  BarChart3,
  ShieldCheck,
  Loader2
} from 'lucide-react';
import { PageHeader } from '../../layout/PageHeader';
import { OwnerBadge } from '../../common/OwnerBadge';
import { LineageCanvasView } from '../LineageCanvasView';
import { FeedbackReadinessBanner } from './FeedbackReadinessBanner';
import { useDatasetDetail } from '../../../hooks/useDatasetDetail';
import { useProject } from '@/hooks/useProjects';
import { useActorContext } from '@/hooks/useActorContext';
import type { LineageTreeNode } from '../../../types/navigation';

export const DatasetLineageExplorer = () => {
  const { datasetId } = useParams<{ datasetId: string }>();
  const navigate = useNavigate();
  const { currentProjectId } = useProject();
  const { canAccessRecord } = useActorContext(currentProjectId);

  const {
    datasetDetail,
    datasetName,
    isLoading,
    viewMode,
    setViewMode,
    selectedNodeId,
    setSelectedNodeId,
    selectedNode,
    selectedArtifactObj,
    expandedNodes,
    toggleExpand,
    lineageData,
    treeRoots,
    canvasNodes,
    canvasEdges,
    width,
    height,
    getStageBadge,
  } = useDatasetDetail(datasetId, currentProjectId);
  const canUpdateDataset = canAccessRecord('updateDataset', datasetDetail?.dataset.user_id);

  // Render recursive tree item
  const renderTreeItem = (node: LineageTreeNode, depth: number = 0) => {
    const hasChildren = node.children && node.children.length > 0;
    const isExpanded = expandedNodes[node.id] ?? true;
    const isSelected = selectedNodeId === node.id;

    return (
      <div key={node.id} className="select-none">
        <div
          onClick={() => setSelectedNodeId(node.id)}
          className={`flex items-center gap-2 px-3 py-2 rounded-lg text-xs cursor-pointer transition border ${isSelected
            ? 'bg-brand-500/15 border-brand-500/50 text-slate-100 font-medium shadow-sm'
            : 'hover:bg-dark-800/60 border-transparent text-slate-300'
            }`}
          style={{ marginLeft: `${depth * 20}px` }}
        >
          {hasChildren ? (
            <button
              onClick={(e) => {
                e.stopPropagation();
                toggleExpand(node.id);
              }}
              className="p-0.5 hover:bg-dark-700 rounded text-slate-400"
            >
              {isExpanded ? (
                <ChevronDown className="w-3.5 h-3.5" />
              ) : (
                <ChevronRight className="w-3.5 h-3.5" />
              )}
            </button>
          ) : (
            <span className="w-4" />
          )}

          {hasChildren ? (
            isExpanded ? (
              <FolderOpen className="w-4 h-4 text-brand-400 shrink-0" />
            ) : (
              <Folder className="w-4 h-4 text-brand-400 shrink-0" />
            )
          ) : (
            <FileCode className="w-4 h-4 text-slate-400 shrink-0" />
          )}

          <span className="font-mono truncate">{node.id}</span>
          <span className={`text-[10px] px-1.5 py-0.5 rounded border ml-auto font-mono ${getStageBadge(node.stage)}`}>
            {node.stage}
          </span>
        </div>

        {hasChildren && isExpanded && (
          <div className="space-y-0.5">
            {node.children.map(child => renderTreeItem(child, depth + 1))}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="flex-1 flex flex-col overflow-hidden bg-dark-950">
      {/* Header */}
      <PageHeader
        title={datasetName}
        breadcrumbs={[
          { label: 'Quản lý dữ liệu', tab: 'data-hub' },
          { label: datasetName }
        ]}
        onNavigate={() => navigate('/datasets')}
        actions={
          <div className="flex items-center gap-2.5">
            {datasetDetail?.dataset && (
              <OwnerBadge
                owner={datasetDetail.dataset.owner}
                userId={datasetDetail.dataset.user_id}
                className="px-2.5 py-1 rounded-lg bg-dark-900 border border-dark-700"
              />
            )}
            <button
              onClick={() => navigate('/datasets')}
              className="px-3 py-1.5 rounded-lg bg-dark-850 hover:bg-dark-800 border border-dark-700 text-xs text-slate-300 transition flex items-center gap-1.5"
            >
              <ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
              <span>Quay lại tập dữ liệu</span>
            </button>
          </div>
        }
      />

      {/* Sub-toolbar: Switch Canvas vs Tree View */}
      <div className="px-6 py-2.5 bg-dark-900 border-b border-dark-800 flex items-center justify-between text-xs shrink-0">
        <div className="flex items-center gap-2">
          <span className="text-slate-400 font-medium">Chế độ hiển thị:</span>
          <div className="flex items-center gap-1 bg-dark-950 p-1 rounded-lg border border-dark-800">
            <button
              onClick={() => setViewMode('canvas')}
              className={`px-3 py-1 rounded text-xs transition flex items-center gap-1.5 font-medium ${viewMode === 'canvas'
                ? 'bg-brand-500 text-white shadow-glow-blue'
                : 'text-slate-400 hover:text-slate-200'
                }`}
            >
              <Network className="w-3.5 h-3.5" />
              <span>Sơ đồ DAG</span>
            </button>
            <button
              onClick={() => setViewMode('tree')}
              className={`px-3 py-1 rounded text-xs transition flex items-center gap-1.5 font-medium ${viewMode === 'tree'
                ? 'bg-brand-500 text-white shadow-glow-blue'
                : 'text-slate-400 hover:text-slate-200'
                }`}
            >
              <GitBranch className="w-3.5 h-3.5" />
              <span>Dạng cây</span>
            </button>
          </div>
        </div>

        <div className="flex items-center gap-3 text-slate-400 text-xs font-mono">
          {isLoading ? (
            <span className="flex items-center gap-1 text-brand-400">
              <Loader2 className="w-3 h-3 animate-spin" />
              Đang tải nguồn gốc dữ liệu...
            </span>
          ) : (
            <span>{lineageData.nodes.length} Artifacts</span>
          )}
        </div>
      </div>

      {datasetDetail?.dataset && currentProjectId && datasetDetail.dataset.dataset_purpose === 'INFERENCE' && (
        <FeedbackReadinessBanner
          dataset={datasetDetail.dataset}
          projectId={currentProjectId}
          canUpdateDataset={canUpdateDataset}
        />
      )}

      {/* Main View Area: Graph Canvas / Tree View + Inspector Panel */}
      <div className="flex-1 flex overflow-hidden">
        {/* Left: Interactive Canvas or Tree View */}
        <div className="flex-1 overflow-hidden relative flex flex-col">
          {viewMode === 'canvas' ? (
            <LineageCanvasView
              canvasNodes={canvasNodes}
              canvasEdges={canvasEdges}
              selectedNodeId={selectedNodeId}
              onSelectNode={(node) => setSelectedNodeId(node.id)}
              width={width}
              height={height}
            />
          ) : (
            <div className="flex-1 p-6 overflow-y-auto bg-dark-950/80">
              <div className="max-w-2xl bg-dark-900 border border-dark-700/80 rounded-xl p-4 shadow-xl space-y-3">
                <div className="flex items-center justify-between pb-3 border-b border-dark-800 text-xs text-slate-400">
                  <span className="font-semibold text-slate-200 flex items-center gap-2">
                    <GitBranch className="w-4 h-4 text-brand-400" />
                    Cấu trúc phả hệ Artifact
                  </span>
                  <span className="font-mono text-[11px] text-slate-500">
                    {lineageData.nodes.length} nodes
                  </span>
                </div>

                <div className="space-y-1.5 pt-1">
                  {treeRoots.map(root => renderTreeItem(root))}
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Right Panel: Selected Artifact Inspector & Action Dispatcher */}
        <div className="w-[380px] min-w-[380px] bg-dark-900 border-l border-dark-800 p-5 overflow-y-auto space-y-5 flex flex-col justify-between shrink-0">
          {selectedNode ? (
            <div className="space-y-5">
              <div>
                <span className="text-[10px] uppercase font-bold tracking-wider text-slate-500 font-mono">
                  Kiểm tra artifact
                </span>
                <h3 className="text-sm font-bold text-slate-100 mt-1 font-mono break-all">
                  {selectedNode.id}
                </h3>
              </div>

              {/* Node Details */}
              <div className="bg-dark-950 p-3.5 rounded-xl border border-dark-800 space-y-2.5 text-xs font-mono">
                <div className="flex justify-between items-center">
                  <span className="text-slate-500">Giai đoạn pipeline:</span>
                  <span className={`px-2 py-0.5 rounded text-[11px] font-bold border ${getStageBadge(selectedNode.stage)}`}>
                    {selectedNode.stage}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">Artifact cha:</span>
                  <span className="text-slate-300 truncate max-w-[200px]" title={selectedNode.parent_id || 'Root'}>
                    {selectedNode.parent_id ? `${selectedNode.parent_id.slice(0, 12)}...` : 'Không có (nút gốc)'}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500">Thời điểm tạo:</span>
                  <span className="text-slate-200">
                    {new Date(selectedNode.created_at).toLocaleString()}
                  </span>
                </div>
                {selectedArtifactObj && (
                  <>
                    <div className="flex justify-between">
                      <span className="text-slate-500">Số bản ghi:</span>
                      <span className="text-slate-200">
                        {selectedArtifactObj.row_count?.toLocaleString() || '100,000'} rows
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-slate-500">Số cột:</span>
                      <span className="text-slate-200">
                        {selectedArtifactObj.column_count || 24} features
                      </span>
                    </div>
                  </>
                )}
              </div>

              {/* Pipeline Actions based on node stage */}
              <div className="space-y-2.5 pt-2 border-t border-dark-800">
                <span className="text-[11px] font-semibold text-slate-400 uppercase font-sans">
                  Thao tác pipeline
                </span>

                {/* Actions for RAW Stage */}
                {selectedNode.stage === 'RAW' && (
                  <div className="space-y-2">
                    <button
                      onClick={() => navigate(`/datasets/${datasetId}/workspace/step-profiling?artifactId=${selectedNode.id}`)}
                      className="w-full py-2.5 px-3 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold text-xs transition flex items-center justify-center gap-2"
                    >
                      <BarChart3 className="w-4 h-4" />
                      <span>Xem phân tích & chẩn đoán dữ liệu</span>
                    </button>
                    {canUpdateDataset && (
                      <button
                        type="button"
                        disabled={
                          datasetDetail?.dataset?.dataset_purpose === 'INFERENCE' &&
                          datasetDetail?.dataset?.training_readiness !== 'READY'
                        }
                        title={
                          datasetDetail?.dataset?.dataset_purpose === 'INFERENCE' &&
                          datasetDetail?.dataset?.training_readiness !== 'READY'
                            ? 'Tập dữ liệu Inference đang chờ phản hồi nhãn tự động; không thể ánh xạ thủ công trước khi sẵn sàng.'
                            : undefined
                        }
                        onClick={() => navigate(`/datasets/${datasetId}/workspace/step-mapping?artifactId=${selectedNode.id}`)}
                        className={`w-full py-2.5 px-3 rounded-lg font-semibold text-xs transition flex items-center justify-center gap-2 ${
                          datasetDetail?.dataset?.dataset_purpose === 'INFERENCE' &&
                          datasetDetail?.dataset?.training_readiness !== 'READY'
                            ? 'bg-dark-800 text-slate-500 border border-dark-700 cursor-not-allowed'
                            : 'bg-brand-500 hover:bg-brand-600 text-white shadow-glow-blue'
                        }`}
                      >
                        <FileCheck2 className="w-4 h-4" />
                        <span>Bắt đầu ánh xạ lược đồ — tạo nhánh artifact mới</span>
                      </button>
                    )}
                  </div>
                )}

                {/* Actions for MAPPED Stage */}
                {selectedNode.stage === 'MAPPED' && (
                  <div className="space-y-2">
                    <button
                      onClick={() => navigate(`/datasets/${datasetId}/workspace/step-validation?artifactId=${selectedNode.id}`)}
                      className="w-full py-2.5 px-3 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold text-xs transition flex items-center justify-center gap-2"
                    >
                      <ShieldCheck className="w-4 h-4" />
                      <span>Xem báo cáo kiểm định</span>
                    </button>
                    {canUpdateDataset && (
                      <button
                        type="button"
                        disabled={datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS'}
                        title={
                          datasetDetail?.dataset?.training_readiness === 'PENDING_LABELS'
                            ? 'Tập dữ liệu suy luận đang chờ đủ nhãn điều tra trước khi chạy kỹ nghệ đặc trưng'
                            : undefined
                        }
                        onClick={() => navigate(`/datasets/${datasetId}/workspace/step-feature-eng?artifactId=${selectedNode.id}`)}
                        className="w-full py-2.5 px-3 rounded-lg bg-brand-500 hover:bg-brand-600 text-white font-semibold text-xs shadow-glow-blue transition flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                      >
                        <Sliders className="w-4 h-4" />
                        <span>Chạy kỹ nghệ đặc trưng</span>
                      </button>
                    )}
                  </div>
                )}

                {/* Actions for PRE_PROCESSED / FEATURE_ENGINEERED Stage */}
                {(selectedNode.stage === 'PRE_PROCESSED' || selectedNode.stage === 'FEATURE_ENGINEERED') && (
                  <div className="space-y-2">
                    <button
                      onClick={() => navigate(`/datasets/${datasetId}/workspace/step-feature-eng?artifactId=${selectedNode.id}`)}
                      className="w-full py-2.5 px-3 rounded-lg bg-purple-600 hover:bg-purple-700 text-white font-semibold text-xs transition flex items-center justify-center gap-2"
                    >
                      <Sparkles className="w-4 h-4" />
                      <span>Kiểm tra đặc trưng đã tạo</span>
                    </button>
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div className="text-center text-xs text-slate-500 my-auto">
              Nhấn vào một node artifact trên cây để xem chi tiết và kích hoạt tác vụ.
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
