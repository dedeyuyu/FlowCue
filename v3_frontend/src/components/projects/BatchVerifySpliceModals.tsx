import React, { useEffect, useState } from 'react';
import { ClipboardPaste, Film, FolderOpen, Mic, Square, X } from 'lucide-react';
import { api } from '../../lib/api';
import { coreWs } from '../../lib/ws';
import type { ProjectSummaryRow } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface BatchVerifyModalProps {
  projectPaths: string[];
  onClose: () => void;
  onFinished: () => void;
}

export const BatchVerifyModal: React.FC<BatchVerifyModalProps> = ({ projectPaths, onClose, onFinished }) => {
  const { pushToast } = useAppStore();
  const [engine, setEngine] = useState<'gladia' | 'elevenlabs'>('gladia');
  const [parallelTasks, setParallelTasks] = useState(2);
  const [parallelSegs, setParallelSegs] = useState(6);
  const [skipVerified, setSkipVerified] = useState(true);
  const [ignoreCache, setIgnoreCache] = useState(false);
  const [padBefore, setPadBefore] = useState(0.15);
  const [padAfter, setPadAfter] = useState(0.15);
  const [prog, setProg] = useState<{ running: boolean; done: number; total: number; errors: string[] }>({
    running: false,
    done: 0,
    total: 0,
    errors: [],
  });

  useEffect(() => {
    api.vcVerifyStatus().then((s) => setProg({ running: s.running, done: s.done, total: s.total, errors: s.errors || [] })).catch(() => {});
    const unsub = coreWs.subscribe((ev) => {
      if (ev.type === 'verify_progress') {
        const d = ev.data || {};
        setProg({ running: !!d.running, done: Number(d.done || 0), total: Number(d.total || 0), errors: d.errors || [] });
        if (!d.running && d.total > 0) onFinished();
      }
    });
    return unsub;
  }, [onFinished]);

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-lg p-5 space-y-4 shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between text-sm font-bold">
          <span>🎙️ 批量语音核对（{projectPaths.length} 个项目）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <label className="space-y-1">
            <span className="text-slate-500">ASR 识别引擎</span>
            <select value={engine} onChange={(e) => setEngine(e.target.value as any)} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
              <option value="gladia">Gladia（推荐，支持多 Key 池）</option>
              <option value="elevenlabs">ElevenLabs Scribe</option>
            </select>
          </label>
          <label className="space-y-1">
            <span className="text-slate-500">并发项目数 / 单项目分段并发</span>
            <div className="flex gap-1.5">
              <input type="number" min={1} max={4} value={parallelTasks} onChange={(e) => setParallelTasks(Number(e.target.value))} className="w-1/2 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center" />
              <input type="number" min={1} max={16} value={parallelSegs} onChange={(e) => setParallelSegs(Number(e.target.value))} className="w-1/2 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center" />
            </div>
          </label>
          <label className="space-y-1">
            <span className="text-slate-500">句首前留白 (秒)</span>
            <input type="number" step={0.05} min={0} max={2} value={padBefore} onChange={(e) => setPadBefore(Number(e.target.value))} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center" />
          </label>
          <label className="space-y-1">
            <span className="text-slate-500">句尾后留白 (秒)</span>
            <input type="number" step={0.05} min={0} max={2} value={padAfter} onChange={(e) => setPadAfter(Number(e.target.value))} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center" />
          </label>
        </div>

        <div className="flex gap-4">
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={skipVerified} onChange={(e) => setSkipVerified(e.target.checked)} className="accent-blue-600" />
            跳过已确认片段
          </label>
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={ignoreCache} onChange={(e) => setIgnoreCache(e.target.checked)} className="accent-blue-600" />
            忽略本地缓存强制重识
          </label>
        </div>

        {(prog.running || prog.total > 0) && (
          <div className="space-y-1.5 p-3 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
            <div className="flex justify-between font-semibold">
              <span>{prog.running ? '正在识别...' : '核对已完成'}</span>
              <span className="font-mono">{prog.done} / {prog.total}</span>
            </div>
            <div className="h-2 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
              <div className="h-full bg-indigo-600 transition-all" style={{ width: `${prog.total ? (prog.done / prog.total) * 100 : 0}%` }} />
            </div>
            {prog.errors.length > 0 && (
              <div className="max-h-24 overflow-y-auto text-[11px] text-rose-600 space-y-0.5 pt-1">
                {prog.errors.map((err, i) => <div key={i}>• {err}</div>)}
              </div>
            )}
          </div>
        )}

        <div className="flex justify-end gap-2">
          <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">关闭</button>
          {prog.running ? (
            <button onClick={() => api.vcVerifyStop()} className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-rose-600 text-white font-semibold cursor-pointer">
              <Square className="w-3.5 h-3.5" /> 停止核对
            </button>
          ) : (
            <button
              onClick={async () => {
                const res = await api.vcVerifyStart({
                  project_paths: projectPaths,
                  engine,
                  parallel_tasks: parallelTasks,
                  parallel_segments: parallelSegs,
                  skip_verified: skipVerified,
                  ignore_cache: ignoreCache,
                  pad_before: padBefore,
                  pad_after: padAfter,
                });
                if (!res.ok) pushToast(res.error || '启动失败', 'error');
                else pushToast('🎙️ 批量语音核对已启动', 'info');
              }}
              className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer"
            >
              <Mic className="w-3.5 h-3.5" /> 开始核对
            </button>
          )}
        </div>
      </div>
    </div>
  );
};

interface BatchSpliceModalProps {
  projects: ProjectSummaryRow[];
  onClose: () => void;
  onFinished: () => void;
}

export const BatchSpliceModal: React.FC<BatchSpliceModalProps> = ({ projects, onClose, onFinished }) => {
  const { pushToast } = useAppStore();
  const [srtMap, setSrtMap] = useState<Record<string, string>>(() => {
    const m: Record<string, string> = {};
    projects.forEach((p) => { m[p.path] = p.custom_srt_text || ''; });
    return m;
  });
  const [parallelTasks, setParallelTasks] = useState(2);
  const [reuseExisting, setReuseExisting] = useState(false);
  const [sendToReels, setSendToReels] = useState(false);
  const [prog, setProg] = useState<{
    running: boolean;
    done: number;
    total: number;
    outputs: string[];
    errors: string[];
    progress: Record<string, { pct: number; msg: string }>;
  }>({ running: false, done: 0, total: 0, outputs: [], errors: [], progress: {} });

  useEffect(() => {
    api.vcSpliceStatus().then((s) => setProg({
      running: s.running, done: s.done, total: s.total,
      outputs: s.outputs || [], errors: s.errors || [], progress: s.progress || {},
    })).catch(() => {});
    const unsub = coreWs.subscribe((ev) => {
      if (ev.type === 'splice_progress') {
        const d = ev.data || {};
        setProg({
          running: !!d.running,
          done: Number(d.done || 0),
          total: Number(d.total || 0),
          outputs: d.outputs || [],
          errors: d.errors || [],
          progress: d.progress || {},
        });
        if (!d.running && d.total > 0) onFinished();
      }
    });
    return unsub;
  }, [onFinished]);

  const pasteSrtColumn = async () => {
    let raw = '';
    try { raw = await navigator.clipboard.readText(); } catch { raw = window.prompt('请粘贴整列断行文本：', '') || ''; }
    const lines = raw.replace(/\r\n/g, '\n').split('\n');
    setSrtMap((prev) => {
      const next = { ...prev };
      projects.forEach((p, i) => { if (i < lines.length) next[p.path] = lines[i].trim(); });
      return next;
    });
    pushToast('📋 已整列填充断行字幕文本', 'info', 1400);
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[92vw] max-w-4xl h-[82vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">🎬 批量并行拼接（气口裁切 + SRT + 清单输出）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-4 py-2 border-b border-slate-100 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 flex flex-wrap items-center gap-3">
          <label className="inline-flex items-center gap-1.5">
            并行数 (1–4):
            <input type="number" min={1} max={4} value={parallelTasks} onChange={(e) => setParallelTasks(Math.max(1, Math.min(4, Number(e.target.value))))} className="w-14 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-center" />
          </label>
          <label className="inline-flex items-center gap-1.5 cursor-pointer">
            <input type="checkbox" checked={reuseExisting} onChange={(e) => setReuseExisting(e.target.checked)} className="accent-blue-600" />
            复用已存在的合成片
          </label>
          <label className="inline-flex items-center gap-1.5 cursor-pointer font-medium text-emerald-700 dark:text-emerald-300">
            <input type="checkbox" checked={sendToReels} onChange={(e) => setSendToReels(e.target.checked)} className="accent-emerald-600" />
            完成后自动送入「批量 Reels」
          </label>
          <button onClick={pasteSrtColumn} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-100 dark:bg-amber-950 text-amber-800 dark:text-amber-300 ml-auto cursor-pointer">
            <ClipboardPaste className="w-3.5 h-3.5" /> 整列粘贴断行文本
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-3 space-y-2">
          {projects.map((p, i) => {
            const pState = prog.progress?.[p.path];
            return (
              <div key={p.path} className="p-2.5 rounded-xl border border-slate-200 dark:border-slate-800 grid grid-cols-[200px_1fr_140px] gap-2 items-center">
                <div className="min-w-0">
                  <div className="font-semibold truncate">{i + 1}. {String(p.index).padStart(2, '0')}_{p.col1_name}</div>
                  <div className="text-[10px] text-slate-400">完成 {p.completed_count}/{p.segment_count} 段</div>
                </div>
                <textarea
                  rows={2}
                  value={srtMap[p.path] || ''}
                  onChange={(e) => setSrtMap((m) => ({ ...m, [p.path]: e.target.value }))}
                  placeholder="可选：该项目自定义 SRT 断行字幕..."
                  className="p-1.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 resize-none text-[11px]"
                />
                <div className="text-right">
                  {pState ? (
                    <div className="space-y-1">
                      <div className="text-[10px] font-mono text-emerald-600 truncate">{pState.pct}% {pState.msg}</div>
                      <div className="h-1.5 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
                        <div className="h-full bg-emerald-500 transition-all" style={{ width: `${pState.pct}%` }} />
                      </div>
                    </div>
                  ) : (
                    <span className="text-[11px] text-slate-400">待执行</span>
                  )}
                </div>
              </div>
            );
          })}

          {prog.outputs.length > 0 && (
            <div className="p-3 rounded-xl bg-emerald-50/70 dark:bg-emerald-950/30 border border-emerald-200 dark:border-emerald-800 space-y-1">
              <div className="font-bold text-emerald-700 dark:text-emerald-300">✅ 已输出成片 ({prog.outputs.length})</div>
              {prog.outputs.map((op, i) => (
                <div key={i} className="flex items-center justify-between gap-2 text-[11px]">
                  <span className="truncate font-mono">{op}</span>
                  <button onClick={() => api.qrReveal(op)} className="inline-flex items-center gap-1 text-emerald-700 hover:underline shrink-0 cursor-pointer">
                    <FolderOpen className="w-3 h-3" /> 打开目录
                  </button>
                </div>
              ))}
            </div>
          )}

          {prog.errors.length > 0 && (
            <div className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-800 text-rose-700 dark:text-rose-300 text-[11px] space-y-0.5">
              <div className="font-bold">❌ 失败项目 ({prog.errors.length})</div>
              {prog.errors.map((err, i) => <div key={i}>• {err}</div>)}
            </div>
          )}
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="font-mono text-slate-500">
            {prog.running ? `正在拼接 ${prog.done}/${prog.total}...` : prog.total > 0 ? `完成 ${prog.done}/${prog.total}` : '就绪'}
          </span>
          <div className="flex gap-2">
            <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">关闭</button>
            {prog.running ? (
              <button onClick={() => api.vcSpliceStop()} className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-rose-600 text-white font-semibold cursor-pointer">
                <Square className="w-3.5 h-3.5" /> 停止拼接
              </button>
            ) : (
              <button
                onClick={async () => {
                  const res = await api.vcSpliceStart({
                    project_paths: projects.map((p) => p.path),
                    parallel_tasks: parallelTasks,
                    reuse_existing: reuseExisting,
                    custom_srt_by_path: srtMap,
                    send_to_reels: sendToReels,
                  });
                  if (!res.ok) pushToast(res.error || '启动失败', 'error');
                  else pushToast('🎬 批量并行拼接已启动', 'info');
                }}
                className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer"
              >
                <Film className="w-3.5 h-3.5" /> 开始拼接
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
