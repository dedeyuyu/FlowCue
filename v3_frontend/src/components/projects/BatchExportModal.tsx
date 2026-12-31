import React, { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, Copy, RefreshCw, X } from 'lucide-react';
import { api } from '../../lib/api';
import type { BatchExportResult, PresetItem } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface BatchExportModalProps {
  projectPaths: string[];
  templates: PresetItem[];
  motions: PresetItem[];
  onClose: () => void;
}

export const BatchExportModal: React.FC<BatchExportModalProps> = ({
  projectPaths,
  templates,
  motions,
  onClose,
}) => {
  const { pushToast } = useAppStore();
  const [subTab, setSubTab] = useState<'batches' | 'vids' | 'tsv' | 'report'>('batches');
  const [fallbackTpl, setFallbackTpl] = useState('');
  const [fallbackMot, setFallbackMot] = useState('');
  const [result, setResult] = useState<BatchExportResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [reportText, setReportText] = useState('');
  const [reportStats, setReportStats] = useState<{ total: number; success_count: number; fail_count: number } | null>(null);

  const runExport = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.projExportBatches(projectPaths, fallbackTpl, fallbackMot);
      setResult(r);
    } catch (e: any) {
      pushToast(`分批导出计算失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [fallbackMot, fallbackTpl, projectPaths, pushToast]);

  useEffect(() => {
    runExport();
  }, [runExport]);

  const copyText = async (txt: string, label: string) => {
    try {
      await navigator.clipboard.writeText(txt);
      pushToast(`📋 已复制 ${label}`, 'success', 1400);
    } catch {
      pushToast('复制失败，请手动全选复制', 'error');
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[94vw] max-w-5xl h-[86vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">📦 分批导出 JSON 大窗（已选 {projectPaths.length} 个项目 · 0/1 背包凑单）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        {/* Warnings */}
        {result?.is_16_9 && (
          <div className="px-4 py-2 bg-rose-600 text-white font-bold flex items-center gap-2 shrink-0">
            <AlertTriangle className="w-4 h-4" />
            🚨 警告：当前全局画幅为 16:9 横屏模式！请确认是否为目标比例，避免误导成竖屏口播任务。
          </div>
        )}
        {result && result.missing_template_projects.length > 0 && (
          <div className="px-4 py-2 bg-amber-50 dark:bg-amber-950/60 border-b border-amber-300 dark:border-amber-800 flex flex-wrap items-center gap-2 shrink-0">
            <span className="text-amber-800 dark:text-amber-200 font-semibold">
              ⚠️ {result.missing_template_projects.length} 个项目未选择默认模板（{result.missing_template_projects.slice(0, 3).join('、')}）
            </span>
            <select
              value={fallbackTpl}
              onChange={(e) => setFallbackTpl(e.target.value)}
              className="px-2 py-1 rounded border border-amber-400 bg-white dark:bg-slate-800"
            >
              <option value="">选择兜底模板...</option>
              {templates.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
            <select
              value={fallbackMot}
              onChange={(e) => setFallbackMot(e.target.value)}
              className="px-2 py-1 rounded border border-amber-400 bg-white dark:bg-slate-800"
            >
              <option value="">兜底运镜（可选）</option>
              {motions.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select>
            <button
              onClick={runExport}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-amber-600 text-white font-semibold cursor-pointer"
            >
              <RefreshCw className="w-3 h-3" /> 重新生成分批
            </button>
          </div>
        )}

        {/* Sub Tabs */}
        <div className="px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 flex gap-1.5 shrink-0">
          {[
            { id: 'batches', label: `📦 50分拆批 JSON (${result?.batches.length || 0})` },
            { id: 'vids', label: `🎬 Vids 全量 JSON (${result?.vids_task_count || 0})` },
            { id: 'tsv', label: '📋 尾帧列 & 5列 TSV' },
            { id: 'report', label: '📊 导入执行报告' },
          ].map((t) => (
            <button
              key={t.id}
              onClick={() => setSubTab(t.id as any)}
              className={`px-3 py-1 rounded-lg font-medium cursor-pointer ${
                subTab === t.id
                  ? 'bg-blue-600 text-white'
                  : 'bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700'
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {loading ? (
            <div className="text-center py-12 text-slate-400">正在执行 0/1 背包拆批计算...</div>
          ) : subTab === 'batches' ? (
            (result?.batches || []).length === 0 ? (
              <div className="text-center py-12 text-slate-400">暂无可导出的批次（可能缺少模板或分句为空）</div>
            ) : (
              (result?.batches || []).map((b, i) => (
                <div key={i} className="rounded-xl border border-slate-200 dark:border-slate-800 p-3 space-y-2 bg-slate-50/50 dark:bg-slate-950/50">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="font-bold">
                      {b.project_id} · 第 {b.batch_no} 批{' '}
                      <span className="ml-2 px-2 py-0.5 rounded-full bg-blue-100 text-blue-700 dark:bg-blue-950 dark:text-blue-300 text-[11px]">
                        {b.task_count} 条 · {b.total_points} 分
                      </span>
                    </div>
                    <div className="flex gap-1.5">
                      <button
                        onClick={() => copyText(b.tasks_json, `第 ${b.batch_no} 批 JSON`)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer"
                      >
                        <Copy className="w-3 h-3" /> 复制 JSON
                      </button>
                      <button
                        onClick={() => copyText(b.image_paths_str, `第 ${b.batch_no} 批图片路径命令`)}
                        disabled={!b.image_paths_str}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 disabled:opacity-40 cursor-pointer"
                      >
                        <Copy className="w-3 h-3" /> 复制图片路径
                      </button>
                    </div>
                  </div>
                  <details>
                    <summary className="cursor-pointer text-[11px] text-slate-500">展开预览 JSON</summary>
                    <pre className="mt-2 p-2.5 rounded-lg bg-slate-900 text-slate-100 overflow-auto max-h-56 text-[10px]">
                      {b.tasks_json}
                    </pre>
                  </details>
                </div>
              ))
            )
          ) : subTab === 'vids' ? (
            <div className="space-y-2">
              <div className="flex justify-between items-center">
                <span className="font-semibold">共 {result?.vids_task_count || 0} 条任务（Vids 全量 JSON）</span>
                <button
                  onClick={() => copyText(result?.vids_all_json || '[]', 'Vids 全量 JSON')}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-indigo-600 text-white font-semibold cursor-pointer"
                >
                  <Copy className="w-3.5 h-3.5" /> 复制全部 Vids JSON
                </button>
              </div>
              <pre className="p-3 rounded-xl bg-slate-900 text-slate-100 overflow-auto max-h-[58vh] text-[10px]">
                {result?.vids_all_json || '[]'}
              </pre>
            </div>
          ) : subTab === 'tsv' ? (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 h-full">
              <div className="space-y-1.5">
                <div className="flex justify-between items-center">
                  <span className="font-semibold">尾帧列</span>
                  <button
                    onClick={() => copyText(result?.end_frame_column || '', '尾帧列')}
                    className="px-2.5 py-1 rounded bg-blue-600 text-white cursor-pointer"
                  >
                    复制尾帧列
                  </button>
                </div>
                <textarea readOnly rows={18} value={result?.end_frame_column || ''} className="w-full p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono text-[11px]" />
              </div>
              <div className="space-y-1.5">
                <div className="flex justify-between items-center">
                  <span className="font-semibold">5 列 TSV (序号/文案/秒数/图片/提示词)</span>
                  <button
                    onClick={() => copyText(result?.tsv_text || '', '5列 TSV')}
                    className="px-2.5 py-1 rounded bg-emerald-600 text-white cursor-pointer"
                  >
                    复制 5 列 TSV
                  </button>
                </div>
                <textarea readOnly rows={18} value={result?.tsv_text || ''} className="w-full p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono text-[11px]" />
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              <div className="text-slate-500">粘贴浏览器插件导出的执行报告 JSON，快速统计成功/失败条目：</div>
              <textarea
                rows={10}
                value={reportText}
                onChange={(e) => setReportText(e.target.value)}
                placeholder='{"results": [{"status": "success"}, ...]}'
                className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono"
              />
              <div className="flex items-center gap-3">
                <button
                  onClick={async () => {
                    if (!projectPaths[0]) return;
                    try {
                      const r = await api.projImportReport(projectPaths[0], reportText);
                      setReportStats({ total: r.total, success_count: r.success_count, fail_count: r.fail_count });
                      pushToast(`📊 报告解析完成：成功 ${r.success_count} / 失败 ${r.fail_count}`, 'success');
                    } catch (e: any) {
                      pushToast(`解析失败: ${e.message}`, 'error');
                    }
                  }}
                  className="px-4 py-1.5 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer"
                >
                  解析统计
                </button>
                {reportStats && (
                  <span className="font-semibold">
                    总计 {reportStats.total} · <span className="text-emerald-600">成功 {reportStats.success_count}</span> ·{' '}
                    <span className="text-rose-600">失败 {reportStats.fail_count}</span>
                  </span>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
