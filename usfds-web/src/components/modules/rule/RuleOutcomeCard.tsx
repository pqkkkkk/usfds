import React from 'react';
import { CheckCircle2, Sliders, ShieldAlert, Ban, Check } from 'lucide-react';
import type { RuleAction } from '../../../types/rule';

interface RuleOutcomeCardProps {
  action: RuleAction;
  riskWeight?: number;
  description: string;
  changeSummary?: string;
  onChangeAction: (action: RuleAction) => void;
  onChangeRiskWeight?: (weight: number) => void;
  onChangeDescription: (desc: string) => void;
  onChangeChangeSummary?: (summary: string) => void;
}

export const RuleOutcomeCard: React.FC<RuleOutcomeCardProps> = ({
  action,
  riskWeight = 25,
  description,
  changeSummary,
  onChangeAction,
  onChangeRiskWeight,
  onChangeDescription,
  onChangeChangeSummary,
}) => {
  return (
    <div className="pt-2">
      {/* Header */}
      <div className="flex items-center gap-2 pb-3 border-b border-slate-800/80">
        <Sliders className="w-4 h-4 text-amber-400" />
        <h2 className="text-xs font-bold tracking-wider uppercase text-slate-200 font-mono">
          KẾT QUẢ THỰC THI &amp; HÀNH ĐỘNG (THEN)
        </h2>
      </div>

      <div className="mt-4 space-y-4">
        {/* Decision Action: ALLOW, REVIEW, REJECT */}
        <div>
          <label className="block text-[11px] font-mono text-slate-400 uppercase tracking-wider mb-2">
            Hành động quyết định (khi khớp điều kiện)
          </label>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            {/* ALLOW */}
            <button
              type="button"
              onClick={() => onChangeAction('ALLOW')}
              className={`p-3 rounded-lg border text-left transition-all flex items-center gap-2.5 cursor-pointer ${
                action === 'ALLOW'
                  ? 'bg-emerald-950/30 border-emerald-500/80 text-emerald-300 shadow-[0_0_12px_rgba(16,185,129,0.2)]'
                  : 'bg-dark-950/90 border-slate-800/80 hover:border-slate-700 text-slate-400'
              }`}
            >
              <Check className={`w-4 h-4 shrink-0 ${action === 'ALLOW' ? 'text-emerald-400' : 'text-slate-500'}`} />
              <div>
                <div className="text-xs font-bold text-emerald-400 flex items-center gap-1">
                  ALLOW
                  {action === 'ALLOW' && <CheckCircle2 className="w-3 h-3 text-emerald-400" />}
                </div>
                <div className="text-[10px] text-slate-400 leading-tight">Chấp nhận / Vượt qua kiểm tra</div>
              </div>
            </button>

            {/* REVIEW (Amber) */}
            <button
              type="button"
              onClick={() => onChangeAction('REVIEW')}
              className={`p-3 rounded-lg border text-left transition-all flex items-center gap-2.5 cursor-pointer ${
                action === 'REVIEW'
                  ? 'bg-amber-950/30 border-amber-500/80 text-amber-300 shadow-[0_0_12px_rgba(245,158,11,0.2)]'
                  : 'bg-dark-950/90 border-slate-800/80 hover:border-slate-700 text-slate-400'
              }`}
            >
              <ShieldAlert className={`w-4 h-4 shrink-0 ${action === 'REVIEW' ? 'text-amber-400' : 'text-slate-500'}`} />
              <div>
                <div className="text-xs font-bold text-amber-400 flex items-center gap-1">
                  REVIEW
                  {action === 'REVIEW' && <CheckCircle2 className="w-3 h-3 text-amber-400" />}
                </div>
                <div className="text-[10px] text-amber-300/80 leading-tight">Gửi vào hàng đợi duyệt thủ công</div>
              </div>
            </button>

            {/* REJECT (Red) */}
            <button
              type="button"
              onClick={() => onChangeAction('REJECT')}
              className={`p-3 rounded-lg border text-left transition-all flex items-center gap-2.5 cursor-pointer ${
                action === 'REJECT'
                  ? 'bg-red-950/30 border-red-500/80 text-red-300 shadow-[0_0_12px_rgba(239,68,68,0.2)]'
                  : 'bg-dark-950/90 border-slate-800/80 hover:border-slate-700 text-slate-400'
              }`}
            >
              <Ban className={`w-4 h-4 shrink-0 ${action === 'REJECT' ? 'text-red-400' : 'text-slate-500'}`} />
              <div>
                <div className="text-xs font-bold text-red-400 flex items-center gap-1">
                  REJECT
                  {action === 'REJECT' && <CheckCircle2 className="w-3 h-3 text-red-400" />}
                </div>
                <div className="text-[10px] text-slate-400 leading-tight">Từ chối giao dịch ngay lập tức</div>
              </div>
            </button>
          </div>
        </div>

        {/* Risk Weight (0-100) */}
        {onChangeRiskWeight && (
          <div className="flex flex-wrap items-center justify-between gap-3 p-3 rounded-lg bg-dark-950 border border-slate-800">
            <div>
              <label
                htmlFor="rule-risk-weight-input"
                className="block text-[11px] font-mono text-slate-300 uppercase tracking-wider"
              >
                Trọng số rủi ro (Risk Weight: 0 – 100)
              </label>
              <p className="text-[11px] text-slate-400">
                {action === 'ALLOW'
                  ? 'Luật ALLOW mang tính miễn trừ, không cộng điểm rủi ro.'
                  : 'Dùng cho chính sách H2 (Unified Risk Score) và H3 (Matrix 2D).'}
              </p>
            </div>
            <input
              id="rule-risk-weight-input"
              aria-label="Trọng số rủi ro"
              type="number"
              min={0}
              max={100}
              step={1}
              disabled={action === 'ALLOW'}
              value={action === 'ALLOW' ? 0 : riskWeight}
              onChange={(e) => {
                const parsed = parseFloat(e.target.value);
                if (!Number.isNaN(parsed)) {
                  onChangeRiskWeight(Math.min(100, Math.max(0, parsed)));
                }
              }}
              className="w-24 bg-dark-900 border border-slate-700 text-slate-100 text-xs font-mono font-bold text-right rounded-lg px-3 py-1.5 focus:border-brand-500 focus:outline-none disabled:opacity-50"
            />
          </div>
        )}

        {/* Description (Mô tả quy tắc) */}
        <div>
          <label className="block text-[11px] font-mono text-slate-400 uppercase tracking-wider mb-1">
            Mô tả quy tắc nghiệp vụ
          </label>
          <textarea
            rows={2}
            value={description}
            onChange={(e) => onChangeDescription(e.target.value)}
            placeholder="Mô tả lý do, ngữ cảnh nghiệp vụ hoặc dấu hiệu nhận biết của quy tắc..."
            className="w-full bg-dark-950 border border-slate-800 text-slate-300 text-xs font-sans rounded-lg p-3 focus:border-brand-500 focus:outline-none resize-none leading-relaxed"
          />
        </div>

        {/* Tóm tắt thay đổi phiên bản */}
        {onChangeChangeSummary && (
          <div>
            <label className="block text-[11px] font-mono text-slate-400 uppercase tracking-wider mb-1">
              Tóm tắt thay đổi phiên bản
            </label>
            <input
              type="text"
              value={changeSummary || ''}
              onChange={(e) => onChangeChangeSummary(e.target.value)}
              placeholder="Ví dụ: Điều chỉnh ngưỡng số tiền lên $2,000 và thêm MCC crypto"
              className="w-full bg-dark-950 border border-slate-800 text-slate-200 text-xs font-mono rounded-lg px-3 py-2 focus:border-brand-500 focus:outline-none"
            />
          </div>
        )}
      </div>
    </div>
  );
};
