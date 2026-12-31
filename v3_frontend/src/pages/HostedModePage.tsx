import React, { useCallback, useEffect, useState } from 'react';
import {
  BarChart3,
  ChevronDown,
  ChevronUp,
  Crosshair,
  Eraser,
  ListChecks,
  PackageCheck,
  Play,
  Radio,
  RefreshCw,
  Square,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { CloseConfirmModal, type CloseCandidate } from '../components/modals/CloseConfirmModal';
import { coreWs } from '../lib/ws';
import type { HostedSnapshot } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

export const HostedModePage: React.FC = () => {
  const { pushToast, checkedProjectPaths } = useAppStore();

  const [snap, setSnap] = useState<HostedSnapshot | null>(null);
  const [vidsQuota, setVidsQuota] = useState<number>(25);
  const [showLogs, setShowLogs] = useState(true);
  const [layoutMode, setLayoutMode] = useState<'lr' | 'tb'>('lr');
  const [workspaces, setWorkspaces] = useState<any[]>([]);
  const [workspaceBase, setWorkspaceBase] = useState('');
  const [confirmPreview, setConfirmPreview] = useState<any>(null);
  const [closeCandidates, setCloseCandidates] = useState<CloseCandidate[] | null>(null);
  const [completionModal, setCompletionModal] = useState<{
    total_projects: number;
    ready_projects: number;
    total_waiting_relocate: number;
    total_missing: number;
    rows: any[];
  } | null>(null);

  const loadSnapshot = useCallback(async () => {
    try {
      const s = await api.hostedSnapshot();
      setSnap(s);
    } catch (e: any) {
      pushToast(`加载全局托管失败: ${e.message}`, 'error');
    }
  }, [pushToast]);

  useEffect(() => {
    loadSnapshot();
    api.projOverview().then((ov) => setWorkspaces(ov.workspaces || [])).catch(() => {});
  }, [loadSnapshot]);

  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'hosted_state' && ev.data) {
        setSnap(ev.data);
      } else if (ev.type === 'hosted_log' && ev.data?.entry) {
        setSnap((prev) =>
          prev ? { ...prev, logs: [...(prev.logs || []).slice(-120), ev.data.entry] } : prev,
        );
      } else if (ev.type === 'client_connected' || ev.type === 'client_updated' || ev.type === 'client_disconnected') {
        loadSnapshot();
      }
    });
  }, [loadSnapshot]);

  const updateCfg = async (patch: Record<string, any>) => {
    const next = await api.hostedUpdateConfig(patch);
    setSnap(next);
  };

  const handleAllocate = async (useCheckedOnly: boolean) => {
    const paths = useCheckedOnly ? checkedProjectPaths : [];
    if (useCheckedOnly && !paths.length) {
      pushToast('「项目管理」中尚未勾选任何大任务，可直接点「分配全部」或先勾选项目', 'warn');
      return;
    }
    try {
      const res = await api.hostedAllocate(paths, snap?.engine, vidsQuota, workspaceBase);
      await loadSnapshot();
      if (res.batch_count === 0) {
        pushToast(res.message || '没有待生成的片段', 'info');
      } else {
        pushToast(
          `📋 分配完成：${res.total_tasks} 条任务 -> ${res.batch_count} 批（引擎：${res.engine.toUpperCase()}）`,
          'success',
        );
      }
    } catch (e: any) {
      pushToast(`分配失败: ${e.message}`, 'error');
    }
  };

  const handleOpenConfirmStart = async () => {
    const paths = checkedProjectPaths;
    try {
      const pv = await api.hostedConfirmPreview(paths, snap?.engine, vidsQuota, workspaceBase);
      setConfirmPreview(pv);
    } catch {
      await handleStart();
    }
  };

  const handleStart = async () => {
    try {
      const res = await api.hostedStart();
      if (!res.ok) {
        pushToast(res.error || '未能启动托管', 'warn', 4500);
      } else {
        pushToast(`🚀 已启动全局托管，已派发 ${res.dispatched_batches} 批并行任务`, 'success');
      }
    } catch (e: any) {
      pushToast(`启动失败: ${e.message}`, 'error');
    }
  };

  const handleStop = async () => {
    const res = await api.hostedStop();
    pushToast(`⏹ 已停止全局托管（通知 ${res.stopped} 个浏览器）`, 'info');
  };

  const handleClearFlowMedia = async () => {
    const res = await api.hostedClearFlowMedia();
    pushToast(`🧹 已向 ${res.sent_flow_clients} 个 Flow 浏览器发送清理媒体指令（Vids 页面已严格跳过保护）`, 'success');
  };

  const handleOpenCompletion = async () => {
    try {
      const data = await api.hostedCompletionSummary();
      setCompletionModal(data);
    } catch (e: any) {
      pushToast(`汇总失败: ${e.message}`, 'error');
    }
  };

  const engine = snap?.engine || 'flow';
  const isRunning = Boolean(snap?.is_running);

  return (
    <div className="h-full flex flex-col bg-slate-50 dark:bg-slate-950 text-slate-800 dark:text-slate-100">
      {/* Top Toolbar */}
      <div className="px-4 py-2.5 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 space-y-2 text-xs shrink-0">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 font-semibold">
            <Radio className="w-3.5 h-3.5" />
            Flow 在线 {snap?.online_flow_count ?? 0} · Vids 在线 {snap?.online_vids_count ?? 0}
          </span>

          <select
            value={engine}
            onChange={(e) => updateCfg({ engine: e.target.value })}
            className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-semibold"
          >
            <option value="flow">🌊 Flow 托管模式 (含360P计分)</option>
            <option value="vids">🎬 Vids 托管模式 (25/150次·防重)</option>
            <option value="dual">🌊→🎬 双引擎模式 (先Flow后Vids)</option>
            <option value="muse">🎵 Muse 托管模式</option>
          </select>

          {workspaces.length > 0 && (
            <select
              value={workspaceBase}
              onChange={(e) => setWorkspaceBase(e.target.value)}
              className="px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 max-w-40"
            >
              <option value="">当前活动工作区</option>
              {workspaces.map((ws: any) => {
                const bp = String(ws.base_path || ws.path || '');
                return <option key={bp} value={bp}>{ws.name || bp}</option>;
              })}
            </select>
          )}

          {engine !== 'flow' && (
            <label className="inline-flex items-center gap-1">
              <span className="text-slate-500">Vids 单号配额:</span>
              <select
                value={vidsQuota}
                onChange={(e) => setVidsQuota(Number(e.target.value))}
                className="px-2 py-1 rounded border border-orange-200 dark:border-orange-800 bg-orange-50/50 dark:bg-orange-950/50"
              >
                <option value={25}>普通号 25 次/月</option>
                <option value={150}>Pro 号 150 次/月</option>
              </select>
            </label>
          )}

          <button
            onClick={() => handleAllocate(true)}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-medium cursor-pointer"
          >
            <ListChecks className="w-3.5 h-3.5" />
            分勾选 ({checkedProjectPaths.length})
          </button>

          <button
            onClick={() => handleAllocate(false)}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-medium cursor-pointer"
          >
            分配全部
          </button>

          {!isRunning ? (
            <button
              onClick={handleOpenConfirmStart}
              className="inline-flex items-center gap-1 px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold shadow-xs cursor-pointer"
            >
              <Play className="w-3.5 h-3.5" />
              一键开始
            </button>
          ) : (
            <button
              onClick={handleStop}
              className="inline-flex items-center gap-1 px-3.5 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold shadow-xs cursor-pointer"
            >
              <Square className="w-3.5 h-3.5" />
              停止
            </button>
          )}

          <div className="flex-1" />

          <button
            onClick={async () => {
              const res = await api.hostedRefreshPoints();
              pushToast(`🔄 已向 ${res.queried} 个在线 Flow 浏览器查询最新积分`, 'info', 2000);
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            刷积分
          </button>

          <button
            onClick={() => {
              const cands: CloseCandidate[] = (snap?.online_clients || []).map((c: any) => ({
                id: String(c.client_id || ''),
                label: String(c.name || c.client_id || ''),
                email: String(c.email || ''),
                points: c.points_known ? Number(c.remaining_points ?? 0) : null,
                busy: String(c.status || '') === 'busy',
              })).filter((c) => c.id);
              if (!cands.length) {
                pushToast('当前没有在线浏览器可关闭', 'warn');
                return;
              }
              setCloseCandidates(cands);
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-rose-200 dark:border-rose-900 bg-rose-50 hover:bg-rose-100 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300 font-medium cursor-pointer"
          >
            <Square className="w-3.5 h-3.5" />
            关低积分窗
          </button>

          <button
            onClick={handleClearFlowMedia}
            title="严格仅清理 Flow 页面媒体，绝不触碰 Google Vids 页面"
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-sky-200 dark:border-sky-800 bg-sky-50 hover:bg-sky-100 dark:bg-sky-950/50 text-sky-700 dark:text-sky-300 font-medium cursor-pointer"
          >
            <Eraser className="w-3.5 h-3.5" />
            清 Flow 媒体 (不动 Vids)
          </button>

          <button
            onClick={async () => {
              const res = await api.projRelocate([]);
              pushToast(`📦 全项目视频归位完成：移动 ${res.moved_count} 条视频`, 'success');
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-emerald-50 hover:bg-emerald-100 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 font-medium cursor-pointer"
          >
            <PackageCheck className="w-3.5 h-3.5" />
            归位
          </button>

          <button
            onClick={handleOpenCompletion}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <BarChart3 className="w-3.5 h-3.5 text-indigo-600" />
            完成度汇总
          </button>

          <button
            onClick={async () => {
              await api.hostedClear();
              await loadSnapshot();
            }}
            className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg text-slate-500 hover:text-rose-600 cursor-pointer"
          >
            <Trash2 className="w-3.5 h-3.5" />
            清空分配
          </button>
        </div>

        {/* Row 2: Tuned Single-Window / Parallel Timeout Bar */}
        <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-500 dark:text-slate-400">
          <label className="inline-flex items-center gap-1 cursor-pointer text-slate-700 dark:text-slate-200 font-medium">
            <input
              type="checkbox"
              checked={Boolean(snap?.single_window_mode)}
              onChange={(e) => updateCfg({ single_window_mode: e.target.checked })}
              className="accent-blue-600"
            />
            单窗并发防风控轮换（失败关 A 开 B）
          </label>
          <span>⏱ 超时设定：</span>
          <span>页面加载 <strong>{snap?.timeouts.page_load_sec ?? 30}s</strong></span>
          <span>图片上传 <strong>{snap?.timeouts.upload_sec ?? 60}s</strong></span>
          <span>检测报错 <strong>{snap?.timeouts.fail_fast_sec ?? 5}s</strong></span>
          <span>正常生成 <strong>{snap?.timeouts.normal_gen_sec ?? 90}s</strong></span>
          <label className="inline-flex items-center gap-1 cursor-pointer text-slate-700 dark:text-slate-200 font-medium">
            <input
              type="checkbox"
              checked={Boolean(snap?.low_points_first ?? true)}
              onChange={(e) => updateCfg({ low_points_first: e.target.checked })}
              className="accent-emerald-600"
            />
            低积分优先
          </label>
          <label className="inline-flex items-center gap-1 cursor-pointer text-slate-700 dark:text-slate-200 font-medium">
            <input
              type="checkbox"
              checked={Boolean(snap?.split_by_project)}
              onChange={(e) => updateCfg({ split_by_project: e.target.checked })}
              className="accent-violet-600"
            />
            单项目拆批
          </label>
          <button onClick={() => api.hostedPreupload(false).then((r) => pushToast(r.ok ? `已预上传 ${r.total} 张至 ${r.sent_clients} 台 Flow` : (r.error || '失败'), r.ok ? 'success' : 'warn'))} className="px-2 py-0.5 rounded border border-blue-300 text-blue-600 cursor-pointer">
            📤 预上传
          </button>
          <button onClick={() => api.hostedPreupload(true).then((r) => pushToast(r.ok ? `已翻转重试 ${r.flipped} 张` : (r.error || '失败'), r.ok ? 'success' : 'warn'))} className="px-2 py-0.5 rounded border border-amber-300 text-amber-700 cursor-pointer">
            🔁 失败翻转重传
          </button>
          <button onClick={() => api.hostedCruise('once').then((r) => pushToast(`单次巡航唤醒 ${r.pinged || 0} 窗`, 'info'))} className="px-2 py-0.5 rounded border cursor-pointer">
            单次巡航
          </button>
          <button
            onClick={() => api.hostedCruise(snap?.cruise_running ? 'stop' : 'loop').then(loadSnapshot)}
            className={`px-2 py-0.5 rounded border cursor-pointer ${snap?.cruise_running ? 'bg-emerald-600 text-white border-emerald-600' : ''}`}
          >
            {snap?.cruise_running ? '⏹ 停巡航' : '🛰️ 循环巡航'}
          </button>
          <button onClick={() => api.hostedSyncWindowTitles().then((r) => pushToast(`已同步 ${r.synced} 个窗口标题`, 'success'))} className="px-2 py-0.5 rounded border cursor-pointer">
            同步标题
          </button>
          <button onClick={() => setLayoutMode((m) => (m === 'lr' ? 'tb' : 'lr'))} className="px-2 py-0.5 rounded border cursor-pointer">
            {layoutMode === 'lr' ? '上下布局' : '左右布局'}
          </button>
          <span className="ml-auto text-emerald-600 dark:text-emerald-400">
            ✓ 任务完成后自动刷新并持久化最新积分至浏览器管理
          </span>
        </div>
      </div>

      {/* Split Tables: Online Browsers | Allocated Hosted Batches */}
      <div className={`flex-1 min-h-0 grid ${layoutMode === 'lr' ? 'grid-cols-2 divide-x' : 'grid-rows-2 divide-y'} divide-slate-200 dark:divide-slate-800 overflow-hidden`}>
        {/* Left: Online Browsers */}
        <div className="flex flex-col min-h-0 bg-white dark:bg-slate-950">
          <div className="px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 font-semibold text-xs flex items-center justify-between">
            <span>🌐 在线可用浏览器 ({snap?.online_clients.length ?? 0})</span>
            <span className="text-[11px] text-slate-400">点击定位按钮可将窗口置顶</span>
          </div>
          <div className="flex-1 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800 text-xs">
            {(snap?.online_clients || []).length === 0 ? (
              <div className="h-full flex items-center justify-center text-slate-400 p-6 text-center">
                暂无在线 Flow / Vids 浏览器连接至 :18188 网关
              </div>
            ) : (
              (snap?.online_clients || []).map((c: any) => (
                <div key={c.client_id} className="px-4 py-2.5 flex items-center justify-between gap-2 hover:bg-slate-50 dark:hover:bg-slate-900/60">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span
                        className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                          c.platform === 'vids'
                            ? 'bg-orange-100 text-orange-700 dark:bg-orange-950 dark:text-orange-300'
                            : 'bg-blue-100 text-blue-700 dark:bg-blue-950 dark:text-blue-300'
                        }`}
                      >
                        {String(c.platform || 'flow').toUpperCase()}
                      </span>
                      <span className="font-mono font-semibold truncate">{c.client_id}</span>
                      <span
                        className={`px-1.5 py-0.5 rounded-full text-[10px] ${
                          c.status === 'busy'
                            ? 'bg-amber-100 text-amber-800'
                            : 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
                        }`}
                      >
                        {c.status || 'idle'}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-500 truncate mt-0.5">
                      {c.profile_name ? `${c.profile_name} · ` : ''}
                      {c.email || '未识别邮箱'}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    {c.platform !== 'vids' && (
                      <span className="font-mono font-bold text-emerald-600 dark:text-emerald-400">
                        {c.points_known ? `${c.remaining_points} 分` : '待查分'}
                      </span>
                    )}
                    <button
                      onClick={() => api.bmLocate(c.client_id).catch(() => {})}
                      className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                      title="定位窗口"
                    >
                      <Crosshair className="w-3.5 h-3.5 text-blue-600" />
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>

        {/* Right: Hosted Task Batches */}
        <div className="flex flex-col min-h-0 bg-white dark:bg-slate-950">
          <div className="px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900 font-semibold text-xs flex items-center justify-between">
            <span>📦 托管任务批次 ({snap?.batches.length ?? 0})</span>
            <span className="text-[11px] text-slate-400">严格防重分配 · 独立归位目标路径</span>
          </div>
          <div className="flex-1 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800 text-xs">
            {(snap?.batches || []).length === 0 ? (
              <div className="h-full flex items-center justify-center text-slate-400 p-6 text-center">
                点击顶部「分勾选」或「分配全部」生成精确凑单批次
              </div>
            ) : (
              (snap?.batches || []).map((b) => (
                <div key={b.batch_id} className="px-4 py-2.5 space-y-1 hover:bg-slate-50 dark:hover:bg-slate-900/60">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span
                        className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                          b.engine === 'vids'
                            ? 'bg-orange-100 text-orange-700 dark:bg-orange-950 dark:text-orange-300'
                            : 'bg-blue-100 text-blue-700 dark:bg-blue-950 dark:text-blue-300'
                        }`}
                      >
                        {b.engine.toUpperCase()}
                      </span>
                      <span className="font-semibold truncate">{b.label}</span>
                      <span className="text-slate-500 truncate">· {b.project_summary}</span>
                      {b.engine === 'vids' && !b.quota_full && (
                        <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px]">未满不标冷却</span>
                      )}
                    </div>
                    <span
                      className={`px-2 py-0.5 rounded-full text-[10px] font-semibold shrink-0 ${
                        b.status === 'done'
                          ? 'bg-emerald-100 text-emerald-700'
                          : b.status === 'running'
                          ? 'bg-blue-100 text-blue-700'
                          : b.status === 'partial'
                          ? 'bg-amber-100 text-amber-800'
                          : 'bg-slate-100 text-slate-600 dark:bg-slate-800'
                      }`}
                    >
                      {b.status === 'running'
                        ? `执行中 (${b.done_count}/${b.task_count})`
                        : b.status === 'done'
                        ? `✅ 完成 (${b.task_count})`
                        : b.status === 'partial'
                        ? `⚠️ 完${b.done_count}/败${b.fail_count}`
                        : '待派发'}
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-500 truncate">
                    分镜：{b.segment_summary} {b.assigned_client ? ` · 浏览器：${b.assigned_client}` : ''}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>

      {/* Collapsible Log Drawer */}
      <div className="border-t border-slate-200 dark:border-slate-800 bg-slate-900 text-slate-200 text-xs shrink-0">
        <div
          onClick={() => setShowLogs((v) => !v)}
          className="px-4 py-1.5 flex items-center justify-between cursor-pointer hover:bg-slate-800"
        >
          <div className="flex items-center gap-2 min-w-0">
            {showLogs ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronUp className="w-3.5 h-3.5" />}
            <span className="font-semibold text-sky-300">全局托管实时日志</span>
            <span className="text-slate-400 truncate">{snap?.logs?.slice(-1)[0]?.text || '就绪'}</span>
          </div>
        </div>
        {showLogs && (
          <div className="max-h-36 overflow-y-auto px-4 py-2 bg-slate-950 font-mono text-[11px] space-y-1 border-t border-slate-800">
            {(snap?.logs || []).length === 0 ? (
              <div className="text-slate-500">暂无运行日志</div>
            ) : (
              (snap?.logs || []).map((lg, i) => (
                <div key={i} className="text-slate-300">
                  <span className="text-slate-500 mr-2">[{lg.ts}]</span>
                  {lg.text}
                </div>
              ))
            )}
          </div>
        )}
      </div>

      {/* Completion Summary Modal */}
      {completionModal && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setCompletionModal(null)}>
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-4xl max-h-[82vh] flex flex-col overflow-hidden shadow-2xl text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
              <div className="space-y-0.5">
                <div className="text-sm font-bold">📊 全项目视频完成度汇总概览</div>
                <div className="text-slate-500">
                  总项目 {completionModal.total_projects} · ✅ 100%就绪 {completionModal.ready_projects} · ⚠️ 待归位{' '}
                  {completionModal.total_waiting_relocate} · ❌ 缺失 {completionModal.total_missing}
                </div>
              </div>
              <button onClick={() => setCompletionModal(null)} className="cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800">
              {completionModal.rows.map((r: any, idx: number) => (
                <div key={r.path} className="px-5 py-2 grid grid-cols-[40px_1fr_70px_70px_70px_70px_80px] gap-2 items-center">
                  <span className="text-slate-400">{idx + 1}</span>
                  <span className="font-medium truncate">{r.project_id}</span>
                  <span>总 {r.total_segments}</span>
                  <span className="text-emerald-600">已归 {r.relocated}</span>
                  <span className="text-amber-600">待归 {r.waiting_relocate}</span>
                  <span className="text-rose-600">缺 {r.missing}</span>
                  <span className="font-bold text-right">{r.completion_pct}%</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
      {confirmPreview && (
        <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={() => setConfirmPreview(null)}>
          <div className="bg-white dark:bg-slate-900 rounded-2xl border w-full max-w-lg p-5 space-y-3 text-xs" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between font-bold text-sm">
              <span>🚀 步骤 3 启动确认</span>
              <button onClick={() => setConfirmPreview(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div>引擎：<strong className="uppercase">{confirmPreview.engine}</strong> · 待跑 <strong>{confirmPreview.total_tasks}</strong> 条 · 预估 <strong>{confirmPreview.total_points}</strong> 分 / <strong>{confirmPreview.estimated_batches}</strong> 批</div>
            {confirmPreview.is_landscape_16_9 && (
              <div className="p-2.5 rounded-lg bg-rose-600 text-white font-bold">
                ⚠️ 红色警告：当前为 16:9 横屏模式！若需竖屏 Reels 请先去设置切回 9:16！
              </div>
            )}
            {(confirmPreview.preset_warnings || []).length > 0 && (
              <div className="p-2 rounded bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300">
                预设提醒：{confirmPreview.preset_warnings.slice(0, 5).join('；')}
              </div>
            )}
            {(confirmPreview.image_warnings || []).length > 0 && (
              <div className="p-2 rounded bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300">
                缺图提醒：{confirmPreview.image_warnings.slice(0, 5).join('；')}
              </div>
            )}
            <div className="flex justify-end gap-2 pt-2">
              <button onClick={() => setConfirmPreview(null)} className="px-3 py-1.5 rounded border cursor-pointer">取消</button>
              <button onClick={() => { setConfirmPreview(null); handleStart(); }} className="px-4 py-1.5 rounded bg-emerald-600 text-white font-semibold cursor-pointer">确认启动托管</button>
            </div>
          </div>
        </div>
      )}
      {closeCandidates && (
        <CloseConfirmModal
          title="关闭低积分 / 在线浏览器"
          candidates={closeCandidates}
          onClose={() => setCloseCandidates(null)}
          onConfirm={async (ids) => {
            try {
              const res = await api.bmClose(ids);
              pushToast(`⏹ 已发送关闭指令至 ${res.closed} 个浏览器`, 'info');
            } catch (e: any) {
              pushToast(`关闭失败: ${e.message}`, 'error');
            }
          }}
        />
      )}
    </div>
  );
};
