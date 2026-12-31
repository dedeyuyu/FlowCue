import React, { useMemo, useState } from 'react';
import { AlertTriangle, X } from 'lucide-react';

export interface CloseCandidate {
  id: string;
  label: string;
  points?: number | null;
  busy?: boolean;
  email?: string;
}

export const CloseConfirmModal: React.FC<{
  title?: string;
  candidates: CloseCandidate[];
  defaultThreshold?: number;
  onConfirm: (selectedIds: string[]) => void;
  onClose: () => void;
}> = ({ title = '确认关闭浏览器窗口', candidates, defaultThreshold = 7, onConfirm, onClose }) => {
  const [threshold, setThreshold] = useState(defaultThreshold);
  const [selected, setSelected] = useState<Set<string>>(() => new Set(candidates.map((c) => c.id)));

  const busySelectedCount = useMemo(
    () => candidates.filter((c) => selected.has(c.id) && c.busy).length,
    [candidates, selected],
  );

  const selectBelowThreshold = () => {
    setSelected(new Set(candidates.filter((c) => c.points != null && c.points < threshold).map((c) => c.id)));
  };

  const excludeBusy = () => {
    setSelected((prev) => new Set(Array.from(prev).filter((id) => !candidates.find((c) => c.id === id)?.busy)));
  };

  return (
    <div onClick={onClose} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
      <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-xl max-h-[82vh] flex flex-col overflow-hidden shadow-2xl text-xs">
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="font-bold text-sm">{title}</span>
          <button onClick={onClose} className="p-1 rounded hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="p-4 space-y-3">
          {busySelectedCount > 0 && (
            <div className="p-2.5 rounded-xl border border-rose-300 bg-rose-50 dark:bg-rose-950/40 dark:border-rose-900 text-rose-700 dark:text-rose-300 flex items-center gap-2 font-semibold">
              <AlertTriangle className="w-4 h-4 shrink-0" />
              <span>⚠️ 其中有 {busySelectedCount} 个浏览器正在执行任务，关闭可能会中断当前生成！</span>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <span className="text-slate-500">积分阈值:</span>
            <input
              type="number"
              min={0}
              max={1000}
              value={threshold}
              onChange={(e) => setThreshold(Number(e.target.value))}
              className="w-16 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
            />
            <button onClick={selectBelowThreshold} className="px-2 py-1 rounded bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200 cursor-pointer">
              仅选低于 {threshold} 分
            </button>
            <button onClick={excludeBusy} className="px-2 py-1 rounded bg-slate-100 dark:bg-slate-800 cursor-pointer">
              排除运行中
            </button>
            <button onClick={() => setSelected(new Set(candidates.map((c) => c.id)))} className="px-2 py-1 rounded bg-slate-100 dark:bg-slate-800 cursor-pointer">
              全选
            </button>
            <button onClick={() => setSelected(new Set())} className="px-2 py-1 rounded bg-slate-100 dark:bg-slate-800 cursor-pointer">
              清空
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto px-4 divide-y divide-slate-100 dark:divide-slate-800 border-t border-b border-slate-100 dark:border-slate-800">
          {candidates.map((c) => (
            <label key={c.id} className="py-2 flex items-center gap-2.5 cursor-pointer">
              <input
                type="checkbox"
                checked={selected.has(c.id)}
                onChange={(e) => {
                  const next = new Set(selected);
                  if (e.target.checked) next.add(c.id);
                  else next.delete(c.id);
                  setSelected(next);
                }}
                className="accent-rose-600"
              />
              <span className="font-semibold flex-1 truncate">{c.label}</span>
              {c.email && <span className="text-[11px] text-slate-400 truncate max-w-[140px]">{c.email}</span>}
              <span className="text-[11px] font-mono text-slate-500">
                {c.points != null ? `${c.points}分` : '未知'}
              </span>
              {c.busy && <span className="px-1.5 py-0.5 rounded bg-rose-100 text-rose-700 text-[10px] font-semibold">任务中</span>}
            </label>
          ))}
        </div>

        <div className="px-4 py-3 flex items-center justify-between">
          <span className="text-slate-500">已勾选 {selected.size} / {candidates.length} 个浏览器</span>
          <div className="flex gap-2">
            <button onClick={onClose} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">取消</button>
            <button
              disabled={selected.size === 0}
              onClick={() => {
                onConfirm(Array.from(selected));
                onClose();
              }}
              className="px-4 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 disabled:opacity-50 text-white font-semibold cursor-pointer"
            >
              确认关闭 ({selected.size})
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
