import React, { useCallback, useEffect, useState } from 'react';
import { FolderOpen, PackageCheck, RefreshCw, X } from 'lucide-react';
import { api } from '../../lib/api';
import type { VideoCheckProjectReport } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface VideoCheckModalProps {
  projectPaths: string[];
  initialSingleMode?: boolean;
  onClose: () => void;
  onRelocated: () => void;
}

export const VideoCheckModal: React.FC<VideoCheckModalProps> = ({
  projectPaths,
  initialSingleMode = false,
  onClose,
  onRelocated,
}) => {
  const { pushToast } = useAppStore();
  const [singleMode, setSingleMode] = useState(initialSingleMode || projectPaths.length === 1);
  const [customDir, setCustomDir] = useState('');
  const [loading, setLoading] = useState(false);
  const [summary, setSummary] = useState({ total_projects: 0, ready_projects: 0, total_pending: 0, total_missing: 0 });
  const [reports, setReports] = useState<VideoCheckProjectReport[]>([]);

  const runCheck = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.projCheckVideos(projectPaths, customDir);
      setSummary({
        total_projects: r.total_projects,
        ready_projects: r.ready_projects,
        total_pending: r.total_pending,
        total_missing: r.total_missing,
      });
      setReports(r.reports || []);
    } catch (e: any) {
      pushToast(`核查失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [customDir, projectPaths, pushToast]);

  useEffect(() => {
    runCheck();
  }, [runCheck]);

  const handleRelocate = async (paths: string[]) => {
    const r = await api.projRelocate(paths);
    pushToast(`📦 已归位 ${r.moved_count} 条视频`, 'success');
    onRelocated();
    runCheck();
  };

  const firstReport = reports[0];
  const singleRows: any[] = firstReport?.segments || firstReport?.items || firstReport?.details || [];

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[92vw] max-w-5xl h-[84vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">🔍 视频完整性核查明细（单项目 & 批量汇总）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-4 py-2 border-b border-slate-100 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 flex flex-wrap items-center gap-2">
          <button
            onClick={() => setSingleMode(true)}
            className={`px-2.5 py-1 rounded-lg border cursor-pointer ${singleMode ? 'bg-blue-600 text-white border-blue-600' : 'border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800'}`}
          >
            单项目明细
          </button>
          <button
            onClick={() => setSingleMode(false)}
            className={`px-2.5 py-1 rounded-lg border cursor-pointer ${!singleMode ? 'bg-blue-600 text-white border-blue-600' : 'border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800'}`}
          >
            批量汇总 ({reports.length})
          </button>

          <input
            type="text"
            value={customDir}
            onChange={(e) => setCustomDir(e.target.value)}
            placeholder="自定义扫描目录（留空则扫描工作区/Downloads）"
            className="flex-1 min-w-[200px] px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
          />
          <button
            onClick={async () => {
              const dirs = await window.flowcueNative?.pickFolder?.({ title: '选择自定义视频扫描目录' });
              if (dirs?.[0]) setCustomDir(dirs[0]);
            }}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer"
          >
            <FolderOpen className="w-3.5 h-3.5" /> 浏览
          </button>
          <button
            onClick={runCheck}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 text-white font-medium cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> 重新扫描
          </button>
          <button
            onClick={() => handleRelocate(projectPaths)}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer"
          >
            <PackageCheck className="w-3.5 h-3.5" /> 一键归位全部待归位
          </button>
        </div>

        {/* Summary Pills */}
        <div className="px-4 py-2 border-b border-slate-200 dark:border-slate-800 flex gap-3 text-[11px] font-semibold">
          <span>总项目: {summary.total_projects}</span>
          <span className="text-emerald-600">已齐备: {summary.ready_projects}</span>
          <span className="text-amber-600">待归位: {summary.total_pending}</span>
          <span className="text-rose-600">缺失: {summary.total_missing}</span>
        </div>

        <div className="flex-1 overflow-auto p-3">
          {singleMode && firstReport ? (
            <table className="w-full border-collapse text-[11px]">
              <thead className="bg-slate-100 dark:bg-slate-800 sticky top-0">
                <tr>
                  <th className="p-2 text-left w-12">#</th>
                  <th className="p-2 text-left">分句文案</th>
                  <th className="p-2 text-center w-24">状态</th>
                  <th className="p-2 text-left w-36">文件名</th>
                  <th className="p-2 text-left">找到位置</th>
                  <th className="p-2 text-center w-20">操作</th>
                </tr>
              </thead>
              <tbody>
                {singleRows.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="p-6 text-center text-slate-400">
                      共 {firstReport.total_segments} 段 · 已就绪 {firstReport.already_count || 0} · 待归位 {firstReport.pending_count} · 缺失 {firstReport.missing_count}
                    </td>
                  </tr>
                ) : (
                  singleRows.map((row: any, i: number) => (
                    <tr key={i} className="border-t border-slate-100 dark:border-slate-800">
                      <td className="p-1.5 font-mono">{row.segment_key || row.index || i + 1}</td>
                      <td className="p-1.5 max-w-[260px] truncate">{row.text || '—'}</td>
                      <td className="p-1.5 text-center">{row.status || (row.found ? '待归位' : '缺失')}</td>
                      <td className="p-1.5 font-mono truncate">{row.target_filename || row.filename || '—'}</td>
                      <td className="p-1.5 truncate max-w-[240px]" title={row.found_path || ''}>{row.found_path || '—'}</td>
                      <td className="p-1.5 text-center">
                        <button
                          onClick={() => handleRelocate([firstReport.project_dir || projectPaths[0]])}
                          className="text-emerald-600 hover:underline cursor-pointer"
                        >
                          归位
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          ) : (
            <table className="w-full border-collapse text-[11px]">
              <thead className="bg-slate-100 dark:bg-slate-800 sticky top-0">
                <tr>
                  <th className="p-2 text-left">#</th>
                  <th className="p-2 text-left">项目名称</th>
                  <th className="p-2 text-center">总段数</th>
                  <th className="p-2 text-center text-emerald-600">已就绪</th>
                  <th className="p-2 text-center text-amber-600">待归位</th>
                  <th className="p-2 text-center text-rose-600">缺失</th>
                  <th className="p-2 text-center">完成率</th>
                  <th className="p-2 text-center">操作</th>
                </tr>
              </thead>
              <tbody>
                {reports.map((rep, i) => {
                  const tot = rep.total_segments || 0;
                  const ready = rep.already_count || Math.max(0, tot - rep.pending_count - rep.missing_count);
                  const pct = tot > 0 ? Math.round((ready / tot) * 100) : 0;
                  const pDir = rep.project_dir || projectPaths[i] || '';
                  return (
                    <tr key={i} className="border-t border-slate-100 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800/40">
                      <td className="p-2 font-mono">{i + 1}</td>
                      <td className="p-2 font-semibold truncate max-w-[260px]">{rep.project_id || rep.col1_name || pDir}</td>
                      <td className="p-2 text-center">{tot}</td>
                      <td className="p-2 text-center text-emerald-600 font-bold">{ready}</td>
                      <td className="p-2 text-center text-amber-600 font-bold">{rep.pending_count}</td>
                      <td className="p-2 text-center text-rose-600 font-bold">{rep.missing_count}</td>
                      <td className="p-2 text-center font-mono">{pct}%</td>
                      <td className="p-2 text-center">
                        <button
                          onClick={() => pDir && handleRelocate([pDir])}
                          disabled={!rep.pending_count}
                          className="px-2 py-0.5 rounded bg-emerald-600 text-white disabled:opacity-30 cursor-pointer"
                        >
                          归位
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
};
