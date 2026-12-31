import React, { useEffect, useState } from 'react';
import { MonitorPlay, Play, X } from 'lucide-react';
import { api } from '../../lib/api';

interface AllocationPreviewModalProps {
  scope: string;
  projectName: string;
  stage: 'assets' | 'keyframes';
  checkedProjects: string[];
  onClose: () => void;
  onConfirmStart: () => void;
}

export const AllocationPreviewModal: React.FC<AllocationPreviewModalProps> = ({
  scope,
  projectName,
  stage,
  checkedProjects,
  onClose,
  onConfirmStart,
}) => {
  const [data, setData] = useState<any>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    setLoading(true);
    api
      .aiPreviewAllocation({ scope, project_name: projectName, stage, checked_projects: checkedProjects })
      .then(setData)
      .finally(() => setLoading(false));
  }, [scope, projectName, stage, checkedProjects]);

  return (
    <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-2xl max-h-[82vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <MonitorPlay className="w-4 h-4 text-emerald-600" />
            <span className="text-sm font-bold">浏览器分配预演（不修改队列状态）</span>
          </div>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {loading || !data ? (
            <div className="py-10 text-center text-slate-400">正在计算浏览器分配...</div>
          ) : (
            <>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                  <div className="text-slate-400">待执行任务</div>
                  <div className="text-lg font-bold text-indigo-600">{data.pending_count}</div>
                </div>
                <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                  <div className="text-slate-400">在线可用窗口</div>
                  <div className="text-lg font-bold text-emerald-600">{data.eligible_online?.length || 0}</div>
                </div>
                <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                  <div className="text-slate-400">可自动拉起</div>
                  <div className="text-lg font-bold text-sky-600">{data.candidate_profiles?.length || 0}</div>
                </div>
                <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                  <div className="text-slate-400">冷却 / 已满</div>
                  <div className="text-lg font-bold text-amber-600">{data.cooldown_count} / {data.quota_done_count}</div>
                </div>
              </div>

              <div className="text-[11px] text-slate-500">
                引擎: <strong className="uppercase">{data.engine}</strong> · 并发上限: <strong>{data.batch_concurrency}</strong> ·
                自动开窗: <strong>{data.auto_launch ? '已开启' : '关闭'}</strong> ·
                单窗滚动: <strong>{data.single_window ? '已开启' : '关闭'}</strong>
              </div>

              <div className="space-y-1">
                <div className="font-bold">即将派发的任务样本（前 15 条）</div>
                <div className="max-h-40 overflow-y-auto border border-slate-200 dark:border-slate-800 rounded-lg divide-y divide-slate-100 dark:divide-slate-800">
                  {(data.sample_tasks || []).map((t: any) => (
                    <div key={t.id} className="px-2.5 py-1.5 flex items-center justify-between gap-2">
                      <span className="truncate font-medium">#{t.slot_label} {t.name}</span>
                      <span className="text-[10px] text-slate-400 shrink-0">{t.project_name} · {t.stage}</span>
                    </div>
                  ))}
                  {(!data.sample_tasks || data.sample_tasks.length === 0) && (
                    <div className="py-4 text-center text-slate-400">无待执行任务</div>
                  )}
                </div>
              </div>
            </>
          )}
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex justify-end gap-2">
          <button onClick={onClose} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">关闭</button>
          <button
            disabled={!data || data.pending_count === 0}
            onClick={() => { onClose(); onConfirmStart(); }}
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer disabled:opacity-50"
          >
            <Play className="w-3.5 h-3.5" /> 确认开始生图
          </button>
        </div>
      </div>
    </div>
  );
};
