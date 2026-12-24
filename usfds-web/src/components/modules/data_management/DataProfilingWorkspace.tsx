import { useState, useMemo } from 'react';
import {
  Search,
  Download,
  Database,
  Columns,
  AlertTriangle,
  Flame,
  CheckCircle2,
  Clock,
  Hash,
  Info,
} from 'lucide-react';
import { EmptyState } from '../../common/EmptyState';
import { MetricStrip } from '../../common/MetricStrip';
import type { DatasetArtifactResponse, DatasetProfilingSummary } from '../../../types/dataset';

interface ProfilingDisplayField {
  name: string;
  dtype: string;
  unique_count: number | null;
  null_count: number | null;
  null_percentage: number | null;
  distinct_values?: string[];
}

interface DataProfilingWorkspaceProps {
  datasetName?: string;
  artifact: DatasetArtifactResponse | null;
  onProceedToMapping?: () => void;
}

export const DataProfilingWorkspace = ({
  datasetName = '',
  artifact,
}: DataProfilingWorkspaceProps) => {
  const [searchQuery, setSearchQuery] = useState('');
  const [filterType, setFilterType] = useState<'all' | 'numeric' | 'categorical' | 'temporal' | 'clean' | 'nulls'>('all');

  const profiling: DatasetProfilingSummary | null = useMemo(() => {
    if (artifact?.validation_report?.profiling) {
      return artifact.validation_report.profiling as DatasetProfilingSummary;
    }
    return null;
  }, [artifact]);

  const hasDetailedProfiling = Boolean(profiling?.fields && profiling.fields.length > 0);

  const fields: ProfilingDisplayField[] = useMemo(() => {
    if (profiling && profiling.fields && profiling.fields.length > 0) {
      return profiling.fields.map((f) => ({
        name: f.name,
        dtype: f.dtype,
        unique_count: typeof f.unique_count === 'number' ? f.unique_count : null,
        null_count: typeof f.null_count === 'number' ? f.null_count : null,
        null_percentage: typeof f.null_percentage === 'number' ? f.null_percentage : null,
        distinct_values: f.distinct_values,
      }));
    }

    if (artifact?.schema_snapshot) {
      return Object.entries(artifact.schema_snapshot).map(([col, dtype]) => ({
        name: col,
        dtype: String(dtype),
        unique_count: null,
        null_count: null,
        null_percentage: null,
      }));
    }

    return [];
  }, [profiling, artifact]);

  const totalRows = artifact?.row_count ?? profiling?.row_count ?? null;
  const totalColumns = artifact?.column_count ?? profiling?.field_count ?? fields.length;

  const isNumeric = (dtype: string) => {
    const d = dtype.toLowerCase();
    return d.includes('int') || d.includes('float') || d.includes('double') || d.includes('decimal') || d.includes('num');
  };
  const isTemporal = (name: string, dtype: string) => {
    const n = name.toLowerCase();
    const d = dtype.toLowerCase();
    return n.includes('date') || n.includes('time') || d.includes('date') || d.includes('time') || d.includes('epoch');
  };
  const isCategorical = (name: string, dtype: string) => {
    const d = dtype.toLowerCase();
    return !isTemporal(name, dtype) && (d.includes('str') || d.includes('cat') || d.includes('object') || d.includes('bool'));
  };

  const fieldsWithNullStats = fields.filter((f) => f.null_count !== null);
  const totalNulls = hasDetailedProfiling
    ? fieldsWithNullStats.reduce((acc, f) => acc + (f.null_count ?? 0), 0)
    : null;
  const cleanColsCount = fieldsWithNullStats.filter((f) => f.null_count === 0).length;
  const nullColsCount = fieldsWithNullStats.filter((f) => (f.null_count ?? 0) > 0).length;
  const overallNullRate =
    totalNulls !== null && totalRows !== null && totalRows > 0 && totalColumns > 0
      ? ((totalNulls / (totalRows * totalColumns)) * 100).toFixed(2)
      : null;

  const numericCount = fields.filter((f) => isNumeric(f.dtype)).length;
  const categoricalCount = fields.filter((f) => isCategorical(f.name, f.dtype)).length;
  const temporalCount = fields.filter((f) => isTemporal(f.name, f.dtype)).length;

  const filteredFields = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return fields.filter((f) => {
      const matchSearch =
        !q ||
        f.name.toLowerCase().includes(q) ||
        f.dtype.toLowerCase().includes(q);
      if (!matchSearch) return false;

      if (filterType === 'numeric') return isNumeric(f.dtype);
      if (filterType === 'temporal') return isTemporal(f.name, f.dtype);
      if (filterType === 'categorical') return isCategorical(f.name, f.dtype);
      if (filterType === 'clean') return f.null_count === 0;
      if (filterType === 'nulls') return (f.null_count ?? 0) > 0;
      return true;
    });
  }, [fields, searchQuery, filterType]);

  const handleExportJson = () => {
    const payload = profiling || { fields };
    const dataStr = 'data:text/json;charset=utf-8,' + encodeURIComponent(JSON.stringify(payload, null, 2));
    const dlAnchorElem = document.createElement('a');
    dlAnchorElem.setAttribute('href', dataStr);
    dlAnchorElem.setAttribute('download', `profiling_report_${datasetName || 'dataset'}.json`);
    dlAnchorElem.click();
  };

  if (!artifact || fields.length === 0) {
    return (
      <div className="flex-1 flex flex-col overflow-hidden bg-dark-950 p-6">
        <EmptyState
          icon={<Database className="w-6 h-6 text-slate-400" aria-hidden="true" />}
          title="Chưa có báo cáo phân tích dữ liệu"
          description="Artifact này chưa có thông tin profiling hoặc lược đồ thô để hiển thị. Vui lòng kiểm tra lại quá trình nhập dữ liệu."
        />
      </div>
    );
  }

  return (
    <div className="flex-1 flex flex-col overflow-hidden bg-dark-950">
      <div className="flex-1 overflow-y-auto p-6 space-y-5">
        {!hasDetailedProfiling && (
          <div
            role="status"
            className="flex items-start gap-2.5 rounded-xl border border-sky-500/30 bg-sky-500/10 px-4 py-3 text-xs text-sky-300"
          >
            <Info className="w-4 h-4 shrink-0 mt-0.5 text-sky-400" aria-hidden="true" />
            <span>
              Chưa có báo cáo profiling chi tiết — đang hiển thị danh sách cột từ lược đồ thô.
            </span>
          </div>
        )}

        <MetricStrip
          aria-label="Tổng quan phân tích dữ liệu"
          items={[
            {
              label: 'Tổng số bản ghi',
              value: totalRows !== null ? totalRows.toLocaleString() : '—',
              subtext: totalRows !== null ? 'Số dòng trong artifact' : 'Chưa có thống kê dòng',
              icon: <Database className="w-4 h-4" aria-hidden="true" />,
              iconClassName: 'bg-brand-500/15 text-brand-400',
            },
            {
              label: 'Tổng số thuộc tính',
              value: totalColumns,
              subtext: `${numericCount} số • ${categoricalCount} phân loại • ${temporalCount} thời gian`,
              icon: <Columns className="w-4 h-4" aria-hidden="true" />,
              iconClassName: 'bg-purple-500/15 text-purple-400',
            },
            {
              label: 'Tỷ lệ thiếu dữ liệu',
              value: overallNullRate !== null ? `${overallNullRate}%` : '—',
              subtext:
                totalNulls !== null
                  ? `${totalNulls.toLocaleString()} giá trị rỗng • ${cleanColsCount} cột sạch`
                  : 'Chưa có thống kê giá trị rỗng',
              valueClassName: overallNullRate !== null && Number(overallNullRate) > 0 ? 'text-amber-400' : 'text-slate-100',
              icon: <AlertTriangle className="w-4 h-4" aria-hidden="true" />,
              iconClassName: 'bg-amber-500/15 text-amber-400',
            },
          ]}
        />

        {/* Column Profiling Diagnostics Table Container */}
        <div className="p-5 rounded-xl bg-dark-900 border border-dark-700/70 space-y-4">
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
            <div className="relative w-full md:w-72">
              <Search className="w-3.5 h-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" aria-hidden="true" />
              <input
                type="text"
                aria-label="Lọc cột theo tên hoặc kiểu dữ liệu"
                placeholder={`Lọc ${totalColumns} cột...`}
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="w-full pl-9 pr-3 py-1.5 bg-dark-950 border border-dark-700 rounded-lg text-xs text-slate-200 placeholder:text-slate-500 focus:border-brand-500 focus-ring"
              />
            </div>

            <div className="flex items-center gap-1.5 flex-wrap">
              <button
                type="button"
                onClick={() => setFilterType('all')}
                className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition focus-ring ${filterType === 'all' ? 'bg-brand-600 text-white' : 'bg-dark-800 text-slate-300 hover:text-slate-100'
                  }`}
              >
                Tất cả ({fields.length})
              </button>
              <button
                type="button"
                onClick={() => setFilterType('numeric')}
                className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition focus-ring ${filterType === 'numeric' ? 'bg-brand-600 text-white' : 'bg-dark-800 text-slate-300 hover:text-slate-100'
                  }`}
              >
                Số ({numericCount})
              </button>
              <button
                type="button"
                onClick={() => setFilterType('categorical')}
                className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition focus-ring ${filterType === 'categorical' ? 'bg-purple-600 text-white' : 'bg-dark-800 text-slate-300 hover:text-slate-100'
                  }`}
              >
                Phân loại ({categoricalCount})
              </button>
              <button
                type="button"
                onClick={() => setFilterType('temporal')}
                className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition focus-ring ${filterType === 'temporal' ? 'bg-amber-600 text-white' : 'bg-dark-800 text-slate-300 hover:text-slate-100'
                  }`}
              >
                Thời gian ({temporalCount})
              </button>
              {hasDetailedProfiling && (
                <button
                  type="button"
                  onClick={() => setFilterType('clean')}
                  className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition inline-flex items-center gap-1 focus-ring ${filterType === 'clean' ? 'bg-emerald-600 text-white' : 'bg-dark-800 text-emerald-400 hover:bg-dark-750'
                    }`}
                >
                  <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                  <span>Không rỗng ({cleanColsCount})</span>
                </button>
              )}
              {nullColsCount > 0 && (
                <button
                  type="button"
                  onClick={() => setFilterType('nulls')}
                  className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition inline-flex items-center gap-1 focus-ring ${filterType === 'nulls' ? 'bg-amber-600 text-white' : 'bg-dark-800 text-amber-400 hover:bg-dark-750'
                    }`}
                >
                  <AlertTriangle className="w-3 h-3" aria-hidden="true" />
                  <span>Có giá trị rỗng ({nullColsCount})</span>
                </button>
              )}

              <button
                type="button"
                onClick={handleExportJson}
                className="px-2.5 py-1 rounded-md text-[11px] font-medium bg-dark-800 hover:bg-dark-750 text-slate-200 border border-dark-700 transition inline-flex items-center gap-1.5 focus-ring"
                title="Tải xuống báo cáo phân tích JSON"
              >
                <Download className="w-3 h-3 text-slate-400" aria-hidden="true" />
                <span>Xuất JSON</span>
              </button>
            </div>
          </div>

          <div className="border border-dark-800 rounded-xl overflow-hidden bg-dark-950/60">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <caption className="sr-only">Chi tiết phân tích từng cột dữ liệu</caption>
                <thead>
                  <tr className="border-b border-dark-800 bg-dark-950 text-[10px] uppercase tracking-wider text-slate-400 font-mono">
                    <th scope="col" className="py-3 px-4 font-semibold"># Tên cột</th>
                    <th scope="col" className="py-3 px-4 font-semibold">Kiểu dữ liệu</th>
                    <th scope="col" className="py-3 px-4 font-semibold">Giá trị khác nhau</th>
                    <th scope="col" className="py-3 px-4 font-semibold">Tỷ lệ thiếu</th>
                    <th scope="col" className="py-3 px-4 font-semibold">Giá trị tiêu biểu</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-dark-850">
                  {filteredFields.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="py-8 text-center text-xs text-slate-400">
                        Không có cột nào khớp với bộ lọc hiện tại.
                      </td>
                    </tr>
                  ) : (
                    filteredFields.map((field, idx) => {
                      const hasNull = field.null_count !== null && field.null_count > 0;
                      const isId = field.name.toLowerCase().includes('id');
                      const isTime = isTemporal(field.name, field.dtype);
                      const isAmt = field.name.toLowerCase().includes('amt') || field.name.toLowerCase().includes('amount');
                      const isFraudCol = field.name.toLowerCase().includes('fraud') || field.name.toLowerCase().includes('label');

                      return (
                        <tr key={field.name} className="hover:bg-dark-850/60 transition font-mono">
                          <td className="py-3 px-4 font-medium text-slate-200">
                            <div className="flex items-center gap-2">
                              <span className="text-[10px] text-slate-500 tabular-nums">#{String(idx + 1).padStart(2, '0')}</span>
                              {isId && <Hash className="w-3.5 h-3.5 text-brand-400 shrink-0" aria-hidden="true" />}
                              {isTime && <Clock className="w-3.5 h-3.5 text-amber-400 shrink-0" aria-hidden="true" />}
                              {isAmt && <Database className="w-3.5 h-3.5 text-emerald-400 shrink-0" aria-hidden="true" />}
                              {isFraudCol && <Flame className="w-3.5 h-3.5 text-rose-400 shrink-0" aria-hidden="true" />}
                              <span className="font-semibold text-slate-100">{field.name}</span>
                            </div>
                          </td>

                          <td className="py-3 px-4">
                            <span className={`px-2 py-0.5 rounded text-[10px] font-mono border ${isTime
                              ? 'bg-amber-500/15 text-amber-300 border-amber-500/30'
                              : isAmt
                                ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30'
                                : isFraudCol
                                  ? 'bg-rose-500/15 text-rose-300 border-rose-500/30 font-bold'
                                  : isNumeric(field.dtype)
                                    ? 'bg-brand-500/15 text-brand-300 border-brand-500/30'
                                    : 'bg-purple-500/15 text-purple-300 border-purple-500/30'
                              }`}>
                              {field.dtype}
                            </span>
                          </td>

                          <td className="py-3 px-4 text-slate-300 tabular-nums">
                            {field.unique_count !== null ? (
                              <div className="flex items-center gap-1.5">
                                <span>{field.unique_count.toLocaleString()}</span>
                                {totalRows !== null && totalRows > 0 && field.unique_count === totalRows && (
                                  <span className="text-[10px] text-emerald-400">(100% duy nhất)</span>
                                )}
                              </div>
                            ) : (
                              <span className="text-slate-500">—</span>
                            )}
                          </td>

                          <td className="py-3 px-4 tabular-nums">
                            {field.null_count === null ? (
                              <span className="text-slate-500">—</span>
                            ) : hasNull ? (
                              <div className="flex items-center gap-2">
                                <span className="text-amber-400 font-bold">{field.null_count.toLocaleString()} rỗng</span>
                                {field.null_percentage !== null && (
                                  <span className="text-[10px] text-amber-400/90">({field.null_percentage}%)</span>
                                )}
                              </div>
                            ) : (
                              <div className="inline-flex items-center gap-1.5 text-emerald-400">
                                <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                                <span>0.0% rỗng</span>
                              </div>
                            )}
                          </td>

                          <td className="py-3 px-4 text-slate-400 text-[11px] font-mono max-w-xs truncate">
                            {field.distinct_values && field.distinct_values.length > 0
                              ? field.distinct_values.slice(0, 5).join(', ')
                              : '—'}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
