import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  Cpu,
  Download,
  ExternalLink,
  FileText,
  FolderOpen,
  FolderPlus,
  Image as ImageIcon,
  Layers,
  Loader2,
  Mic,
  Phone,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Sparkles,
  Square,
  Trash2,
  Upload,
  Zap,
} from 'lucide-react';
import { api, mediaStreamUrl } from '../lib/api';
import { coreWs } from '../lib/ws';
import { ReelsCardsDrawer } from '../components/reels/ReelsCardsDrawer';
import { ReelsAutoEquipReportModal } from '../components/reels/ReelsAutoEquipReportModal';
import { ReelsExportTitlesModal } from '../components/reels/ReelsExportTitlesModal';
import { ReelsPresetBackupModal } from '../components/reels/ReelsPresetBackupModal';
import type {
  ReelsAutoEquipReport,
  ReelsEngineStatus,
  ReelsMergedProject,
  ReelsOverview,
  ReelsTaskItem,
} from '../lib/types';
import { useAppStore } from '../store/useAppStore';

export const BatchReelsPage: React.FC = () => {
  const { pushToast, activeTab, activeModal, openModal } = useAppStore();

  const [mode, setMode] = useState<'videokit' | 'lite'>('videokit');
  const [engineStatus, setEngineStatus] = useState<ReelsEngineStatus | null>(null);
  const [mergedProjects, setMergedProjects] = useState<ReelsMergedProject[]>([]);
  const [selectedMergedPath, setSelectedMergedPath] = useState('');
  const [showCardsDrawer, setShowCardsDrawer] = useState(false);
  const [limit3Min, setLimit3Min] = useState(true);
  const [slimMode, setSlimMode] = useState(true);
  const [burnSubtitles, setBurnSubtitles] = useState(true);
  const [parallelExport, setParallelExport] = useState(2);
  const [customOutputDir, setCustomOutputDir] = useState('');

  // Modals
  const [equipReport, setEquipReport] = useState<ReelsAutoEquipReport | null>(null);
  const [exportTitlesData, setExportTitlesData] = useState<{
    rows: { title: string; preset: string; file_name: string }[];
    tsv: string;
    csv: string;
  } | null>(null);
  const [showPresetModal, setShowPresetModal] = useState(false);

  // Lite / fallback studio state
  const [overview, setOverview] = useState<ReelsOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [checkedIds, setCheckedIds] = useState<string[]>([]);
  const [activeId, setActiveId] = useState('');
  const [dateStr, setDateStr] = useState('');
  const [phoneStartDefault, setPhoneStartDefault] = useState(30);
  const [equipping, setEquipping] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [asrRunning, setAsrRunning] = useState(false);
  const [exportProgress, setExportProgress] = useState<{ current: number; total: number; name: string } | null>(null);
  const [newPresetName, setNewPresetName] = useState('');
  const [currentTime, setCurrentTime] = useState(0);
  const [videoDuration, setVideoDuration] = useState(0);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [subDraft, setSubDraft] = useState('');

  // Native Win32 HWND host container ref
  const hostRef = useRef<HTMLDivElement | null>(null);
  const anyModalOpen = Boolean(activeModal || equipReport || exportTitlesData || showPresetModal);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [ov, merged, eng] = await Promise.all([
        api.reelsOverview(),
        api.reelsMergedProjects(),
        api.reelsEngineStatus(),
      ]);
      setOverview(ov);
      setMergedProjects(merged.items || []);
      setEngineStatus(eng);
      setDateStr((prev) => prev || ov.today_str || new Date().toISOString().slice(0, 10));
      setSelectedMergedPath((prev) => {
        if (prev && merged.items.some((m) => m.video_path === prev)) return prev;
        return merged.items[0]?.video_path || '';
      });
      setActiveId((prev) => {
        if (prev && ov.tasks.some((t) => t.id === prev)) return prev;
        return ov.tasks[0]?.id || '';
      });
      if (!eng.runtime_installed) {
        setMode('lite');
      }
      setLimit3Min(eng.limit_under_3min ?? true);
      setSlimMode(eng.slim_mode ?? true);
    } catch (e: any) {
      pushToast(`加载批量 Reels 失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  // Auto-start VideoKit engine on first visit if installed & in videokit mode
  useEffect(() => {
    if (activeTab !== 'batch_reels' || mode !== 'videokit') return;
    if (!engineStatus?.runtime_installed || engineStatus.running) return;
    api.reelsEngineStart()
      .then(() => api.reelsEngineStatus().then(setEngineStatus))
      .catch(() => {});
  }, [activeTab, mode, engineStatus?.runtime_installed, engineStatus?.running]);

  // WS listeners
  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'reels_export_progress' && ev.data) {
        setExportProgress(ev.data);
      } else if (ev.type === 'reels_export_done') {
        setExportProgress(null);
      } else if (ev.type === 'reels_engine_status' && ev.data) {
        setEngineStatus(ev.data);
      } else if (ev.type === 'reels_push_ready') {
        loadAll();
      }
    });
  }, [loadAll]);

  // Poll engine status briefly while booting
  useEffect(() => {
    if (!engineStatus?.running || engineStatus.ready) return;
    const t = setInterval(() => {
      api.reelsEngineStatus().then(setEngineStatus).catch(() => {});
    }, 900);
    return () => clearInterval(t);
  }, [engineStatus?.running, engineStatus?.ready]);

  // Pixel-perfect Win32 HWND docking sync (auto-hides on tab switch or modal open!)
  const syncNativeHost = useCallback(async () => {
    if (!engineStatus?.ready || !window.flowcueNative?.getWindowHwnd) return;
    const isDocked = engineStatus.docked !== false;
    const shouldShow =
      mode === 'videokit' &&
      activeTab === 'batch_reels' &&
      !anyModalOpen &&
      isDocked;
    if (!isDocked) {
      // Popout window stays visible only when user popped it out; do not hide popout on modal
      return;
    }
    const parentHwnd = await window.flowcueNative.getWindowHwnd();
    const scale = (await window.flowcueNative.getWindowScale?.()) || window.devicePixelRatio || 1;
    const rect = hostRef.current?.getBoundingClientRect();
    const x = Math.round((rect?.left || 0) * scale);
    const y = Math.round((rect?.top || 0) * scale);
    const w = Math.round((rect?.width || 0) * scale);
    const h = Math.round((rect?.height || 0) * scale);
    await api
      .reelsEngineHost({
        parent_hwnd: parentHwnd,
        x,
        y,
        width: w,
        height: h,
        visible: shouldShow && w > 20 && h > 20,
        docked: true,
      })
      .catch(() => {});
  }, [activeTab, anyModalOpen, engineStatus?.docked, engineStatus?.ready, mode]);

  useEffect(() => {
    syncNativeHost();
    const onResize = () => syncNativeHost();
    window.addEventListener('resize', onResize);
    let ro: ResizeObserver | null = null;
    if (hostRef.current && typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(() => syncNativeHost());
      ro.observe(hostRef.current);
    }
    return () => {
      window.removeEventListener('resize', onResize);
      ro?.disconnect();
    };
  }, [syncNativeHost]);

  const tasks = overview?.tasks || [];
  const activeTask: ReelsTaskItem | null = useMemo(
    () => tasks.find((t) => t.id === activeId) || tasks[0] || null,
    [tasks, activeId],
  );

  useEffect(() => {
    setSubDraft(activeTask?.subtitle_text || '');
    setCurrentTime(0);
    setVideoDuration(0);
  }, [activeTask?.id]);

  const showTitleCard = Boolean(
    activeTask?.title_card_path && currentTime >= 0 && currentTime <= (activeTask.title_card_end_sec || 6),
  );
  const showPhoneCard = Boolean(
    activeTask?.phone_card_path && currentTime >= (activeTask.phone_card_start_sec ?? 30),
  );
  const trimCutoff = activeTask?.trim_leading_subtitles
    ? Number(activeTask.trim_subtitle_before_sec || activeTask.title_card_end_sec || 0)
    : 0;
  const activeSubtitleCue = useMemo(() => {
    if (!activeTask?.srt_segments?.length) return null;
    if (activeTask.title_card_path && trimCutoff > 0 && currentTime < trimCutoff) return null;
    return activeTask.srt_segments.find((c) => currentTime >= c.start && currentTime <= c.end) || null;
  }, [activeTask, currentTime, trimCutoff]);

  const readyCardsCount = mergedProjects.filter((it) => Boolean(it.cards_info?.title_card_path)).length;

  const handleImportSelectedMerged = async () => {
    const item = mergedProjects.find((m) => m.video_path === selectedMergedPath);
    if (!item) return pushToast('请先选择已合并成片项目', 'warn');
    if (mode === 'videokit' && engineStatus?.ready) {
      const r = await api.reelsEngineLoadTask(item);
      if (r.ok) pushToast(`📥 已导入 VideoKit: ${r.fileName || item.project_name}`, 'success');
      else pushToast(r.error || '导入失败', 'error');
    } else {
      const r = await api.reelsImport([item.video_path], false);
      pushToast(`📥 已导入 ${r.added_count} 条成片`, 'success');
      loadAll();
    }
  };

  const handleImportAllMerged = async () => {
    if (!mergedProjects.length) return pushToast('暂无已合并成片', 'warn');
    if (mode === 'videokit' && engineStatus?.ready) {
      const r = await api.reelsEngineLoadBatch(mergedProjects);
      if (r.ok) pushToast(`📚 已批量导入 ${r.count} 条成片到 VideoKit`, 'success');
      else pushToast(r.error || '批量导入失败', 'error');
    } else {
      const r = await api.reelsImport([], true);
      pushToast(`📚 已从多工作区导入 ${r.added_count} 条成片`, 'success');
      loadAll();
    }
  };

  const handleClearAll = async () => {
    if (!window.confirm('确定清空当前批量 Reels 队列？（不会删除磁盘视频与 SRT 文件）')) return;
    if (mode === 'videokit' && engineStatus?.ready) {
      const r = await api.reelsEngineClearAll();
      if (r.ok) pushToast(`🗑️ 已清空 VideoKit 队列 (${r.removedCount || 0} 项)`, 'info');
      else pushToast(r.error || '清空失败', 'error');
    } else {
      await api.reelsDeleteTasks(tasks.map((t) => t.id));
      setCheckedIds([]);
      loadAll();
      pushToast('🗑️ 已清空轻量队列', 'info');
    }
  };

  const handleTogglePopout = async () => {
    if (!engineStatus?.ready) return;
    const nextDocked = !engineStatus.docked;
    const parentHwnd = (await window.flowcueNative?.getWindowHwnd?.()) || 0;
    const scale = (await window.flowcueNative?.getWindowScale?.()) || window.devicePixelRatio || 1;
    const rect = hostRef.current?.getBoundingClientRect();
    const r = await api.reelsEngineHost({
      parent_hwnd: parentHwnd,
      x: Math.round((rect?.left || 0) * scale),
      y: Math.round((rect?.top || 0) * scale),
      width: Math.round((rect?.width || 800) * scale),
      height: Math.round((rect?.height || 600) * scale),
      visible: true,
      docked: nextDocked,
    });
    if (r.ok) {
      setEngineStatus((prev) => (prev ? { ...prev, docked: nextDocked } : prev));
      if (nextDocked) setTimeout(() => api.reelsEngineCommand('/fit-preview').catch(() => {}), 220);
    } else {
      pushToast(r.error || '切换窗口模式失败', 'error');
    }
  };

  const handleAutoEquip = async () => {
    setEquipping(true);
    try {
      if (mode === 'videokit' && engineStatus?.ready) {
        const res = await api.reelsEngineAutoEquip(dateStr);
        if (!res.ok) pushToast(res.error || '自动配装失败', 'error');
        else if (res.plans) {
          setEquipReport({
            plans: res.plans,
            stats: res.stats || {},
            apply_res: res.apply_res || {},
            title_cards_dir: res.title_cards_dir || '',
            phone_cards_dir: res.phone_cards_dir || '',
          });
          pushToast('⚡ VideoKit 一键自动配装完成', 'success');
        }
      } else {
        const res = await api.reelsAutoEquip({
          date_str: dateStr,
          apply_subtitle_preset: true,
          apply_title_card: true,
          trim_leading_subtitles: true,
          apply_phone_card: true,
          phone_card_start_sec: phoneStartDefault,
        });
        pushToast(
          `⚡ 自动配装完成：标题卡 ${res.matched_title} · 电话卡 ${res.matched_phone} · 字幕预设 ${res.matched_sub}`,
          'success',
        );
        await loadAll();
      }
    } catch (e: any) {
      pushToast(`自动配装失败: ${e.message}`, 'error');
    } finally {
      setEquipping(false);
    }
  };

  const handleExportTitlesPresets = async () => {
    if (mode === 'videokit' && engineStatus?.ready) {
      const r = await api.reelsExportTitlesPresets(true);
      if (r.ok) return;
    }
    const r = await api.reelsExportTitlesPresets(false);
    if (r.ok) {
      setExportTitlesData({ rows: r.rows || [], tsv: r.tsv || '', csv: r.csv || '' });
    }
  };

  const handleExternalAsr = async () => {
    if (!activeTask) return;
    setAsrRunning(true);
    try {
      const r = await api.reelsExternalAsr({ task_id: activeTask.id, engine: 'gladia' });
      pushToast(`🎙️ Gladia 字幕识别完成：共 ${r.cue_count} 句并已写入 .srt`, 'success');
      await loadAll();
    } catch (e: any) {
      pushToast(`ASR 识别失败: ${e.message}`, 'error');
    } finally {
      setAsrRunning(false);
    }
  };

  const handleImportExternalFiles = async () => {
    const paths = window.flowcueNative?.pickFiles
      ? await window.flowcueNative.pickFiles({
          title: '选择外部视频文件',
          multi: true,
          filters: [{ name: '视频文件', extensions: ['mp4', 'mov', 'mkv', 'webm', 'avi'] }],
        })
      : [];
    if (!paths.length) return;
    const res = await api.reelsImport(paths, false);
    pushToast(`已导入 ${res.added_count} 条外部视频`, 'success');
    await loadAll();
  };

  const handleImportExternalFolder = async () => {
    const dirs = window.flowcueNative?.pickFolder
      ? await window.flowcueNative.pickFolder({ title: '选择外部视频文件夹' })
      : [];
    const dir = dirs?.[0] || window.prompt('输入视频文件夹路径:') || '';
    if (!dir.trim()) return;
    const res = await api.reelsImport([dir.trim()], false);
    pushToast(`已导入 ${res.added_count} 条视频`, 'success');
    await loadAll();
  };

  const handleUpdateField = async (taskId: string, fields: Record<string, any>, toastMsg?: string) => {
    try {
      const res = await api.reelsUpdateTask(taskId, fields);
      setOverview((prev) =>
        prev ? { ...prev, tasks: prev.tasks.map((t) => (t.id === taskId ? res.task : t)) } : prev,
      );
      if (toastMsg) pushToast(toastMsg, 'success');
    } catch (e: any) {
      pushToast(`更新失败: ${e.message}`, 'error');
    }
  };

  const handlePickCardFile = async (kind: 'title' | 'phone') => {
    if (!activeTask) return;
    const defaultPath = kind === 'title' ? overview?.title_cards_dir : overview?.phone_cards_dir;
    const picked = window.flowcueNative?.pickFiles
      ? await window.flowcueNative.pickFiles({
          title: kind === 'title' ? '选择标题卡片 PNG' : '选择电话卡片 PNG',
          defaultPath,
          filters: [{ name: '透明卡片', extensions: ['png', 'webp', 'jpg', 'jpeg'] }],
        })
      : [];
    const fp = picked?.[0] || window.prompt('输入卡片图片路径:', defaultPath || '') || '';
    if (!fp.trim()) return;
    await handleUpdateField(
      activeTask.id,
      kind === 'title' ? { title_card_path: fp.trim() } : { phone_card_path: fp.trim() },
      `已绑定${kind === 'title' ? '标题' : '电话'}卡片`,
    );
  };

  const handleExportLite = async () => {
    if (exporting) {
      await api.reelsExportCancel();
      return;
    }
    const ids = checkedIds.length > 0 ? checkedIds : tasks.map((t) => t.id);
    if (!ids.length) return pushToast('请先导入视频任务', 'warn');
    setExporting(true);
    try {
      const res = await api.reelsExport(ids, customOutputDir, {
        limit_under_3min: limit3Min,
        burn_subtitles: burnSubtitles,
        parallel: parallelExport,
      });
      pushToast(
        res.errors.length
          ? `导出完成 ${res.exported} 条，失败 ${res.errors.length} 条`
          : `🚀 导出完成（共 ${res.exported} 条，编码器 ${overview?.encoder}）`,
        res.errors.length ? 'warn' : 'success',
      );
      await loadAll();
    } catch (e: any) {
      pushToast(`导出失败: ${e.message}`, 'error');
    } finally {
      setExporting(false);
      setExportProgress(null);
    }
  };

  return (
    <div
      onDragOver={(e) => e.preventDefault()}
      onDrop={async (e) => {
        e.preventDefault();
        const paths = Array.from(e.dataTransfer.files || [])
          .map((f) => window.flowcueNative?.getPathForFile?.(f) || (f as any).path || '')
          .filter(Boolean);
        if (!paths.length) return;
        const r = await api.reelsImport(paths, false);
        pushToast(`拖入成功：新增 ${r.added_count} 条视频`, 'success');
        loadAll();
      }}
      className="h-full flex flex-col overflow-hidden bg-slate-50 dark:bg-slate-950"
    >
      {/* Classic 2-Row Compact Toolbar */}
      <div className="shrink-0 px-3 py-2 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 space-y-1.5 text-xs">
        {/* Row 1 */}
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="flex items-center gap-1.5 mr-1">
            <Layers className="w-4 h-4 text-blue-600" />
            <span className="font-bold">批量 Reels</span>
            <span
              className={`text-[10px] px-2 py-0.5 rounded-full font-semibold ${
                engineStatus?.ready
                  ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
                  : engineStatus?.running
                  ? 'bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300'
                  : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
              }`}
            >
              {engineStatus?.ready
                ? `🟢 VideoKit 就绪 (${engineStatus.task_count})`
                : engineStatus?.running
                ? '⏳ VideoKit 启动中...'
                : engineStatus?.runtime_installed
                ? '⚪ 引擎待命'
                : '轻量模式'}
            </span>
          </div>

          <select
            value={selectedMergedPath}
            onChange={(e) => setSelectedMergedPath(e.target.value)}
            className="max-w-[240px] px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
          >
            {mergedProjects.length === 0 ? (
              <option value="">（暂无已合并成片）</option>
            ) : (
              mergedProjects.map((m) => (
                <option key={m.video_path} value={m.video_path}>
                  {m.label}
                </option>
              ))
            )}
          </select>

          <button onClick={loadAll} title="刷新" className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
          <button onClick={handleImportSelectedMerged} className="px-2 py-1 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-medium cursor-pointer">
            📥 导入选中
          </button>
          <button onClick={handleImportAllMerged} className="px-2 py-1 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-medium cursor-pointer">
            📚 导入全部
          </button>
          <button onClick={handleClearAll} className="px-2 py-1 rounded-lg bg-rose-500 hover:bg-rose-600 text-white font-medium cursor-pointer">
            🗑️ 清空
          </button>

          <div className="flex-1" />

          <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-700 overflow-hidden text-[11px]">
            <button
              onClick={() => setMode('videokit')}
              className={`px-2 py-1 cursor-pointer ${mode === 'videokit' ? 'bg-blue-600 text-white font-semibold' : 'bg-white dark:bg-slate-800'}`}
            >
              VideoKit 完整版
            </button>
            <button
              onClick={() => setMode('lite')}
              className={`px-2 py-1 cursor-pointer ${mode === 'lite' ? 'bg-slate-800 text-white dark:bg-blue-600 font-semibold' : 'bg-white dark:bg-slate-800'}`}
            >
              轻量/外部视频
            </button>
          </div>

          {engineStatus?.ready && mode === 'videokit' && (
            <button onClick={handleTogglePopout} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-teal-600 text-white font-medium cursor-pointer">
              <ExternalLink className="w-3 h-3" />
              {engineStatus.docked ? '弹出窗口' : '嵌回标签'}
            </button>
          )}
          {engineStatus?.runtime_installed && (
            <button
              onClick={async () => {
                await api.reelsEngineRestart();
                pushToast('🔄 正在重启 VideoKit 渲染引擎...', 'info');
                setTimeout(loadAll, 1200);
              }}
              className="px-2 py-1 rounded-lg bg-amber-600 text-white font-medium cursor-pointer"
            >
              重启引擎
            </button>
          )}
        </div>

        {/* Row 2 */}
        <div className="flex flex-wrap items-center gap-1.5">
          <label className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg border border-emerald-300 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-950/40 text-emerald-800 dark:text-emerald-200 font-medium cursor-pointer">
            <input
              type="checkbox"
              checked={limit3Min}
              onChange={(e) => {
                setLimit3Min(e.target.checked);
                if (engineStatus?.ready) api.reelsEngineLimit3Min(e.target.checked).catch(() => {});
              }}
              className="accent-emerald-600"
            />
            ⏱️ 自动调速 ≤2分58秒 (SRT同步)
          </label>
          {mode === 'videokit' && (
            <label className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg border border-blue-300 dark:border-blue-800 bg-blue-50 dark:bg-blue-950/40 text-blue-800 dark:text-blue-200 font-medium cursor-pointer">
              <input
                type="checkbox"
                checked={slimMode}
                onChange={(e) => {
                  setSlimMode(e.target.checked);
                  if (engineStatus?.ready) api.reelsEngineSlimMode(e.target.checked).catch(() => {});
                }}
                className="accent-blue-600"
              />
              ✨ 精简模式
            </label>
          )}
          <button
            onClick={() => setShowCardsDrawer((o) => !o)}
            className={`px-2 py-1 rounded-lg font-semibold cursor-pointer ${
              showCardsDrawer ? 'bg-amber-700 text-white' : 'bg-amber-500 hover:bg-amber-600 text-white'
            }`}
          >
            🎴 卡片台 ({readyCardsCount}/{mergedProjects.length})
          </button>
          <button
            onClick={handleAutoEquip}
            disabled={equipping}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer disabled:opacity-50"
          >
            <Zap className="w-3 h-3" /> {equipping ? '配装中...' : '一键自动配装'}
          </button>
          {mode === 'videokit' && engineStatus?.ready && (
            <button
              onClick={async () => {
                const r = await api.reelsEngineRestoreSubtitles();
                pushToast(r.ok ? `↩️ 已恢复 ${r.restoredTasks || 0} 个任务开头字幕` : r.error || '恢复失败', r.ok ? 'success' : 'warn');
              }}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-amber-100 dark:bg-amber-950 text-amber-800 dark:text-amber-200 border border-amber-300 dark:border-amber-700 cursor-pointer"
            >
              <RotateCcw className="w-3 h-3" /> 恢复开头字幕
            </button>
          )}
          <input
            type="date"
            value={dateStr}
            onChange={(e) => setDateStr(e.target.value)}
            className="px-1.5 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-[11px]"
          />

          <div className="flex-1" />

          <button onClick={handleExportTitlesPresets} className="px-2 py-1 rounded-lg bg-indigo-600 text-white font-medium cursor-pointer">
            📤 导出标题/预设
          </button>
          <button onClick={() => setShowPresetModal(true)} className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer">
            📂 预设目录
          </button>
          {mode === 'videokit' && engineStatus?.ready && (
            <>
              <button onClick={() => api.reelsEngineCommand('/fit-preview')} className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                📐 适应画布
              </button>
              <button onClick={() => api.reelsEngineCommand('/toggle-header')} className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                🧭 导航栏
              </button>
            </>
          )}
        </div>
      </div>

      {/* Collapsible Native 卡片台 Drawer */}
      {showCardsDrawer && (
        <ReelsCardsDrawer
          items={mergedProjects}
          onRefresh={loadAll}
          onPushCards={async () => {
            const r = await api.reelsEnginePushCards();
            pushToast(
              r.ok ? `🎴 已推送 ${r.totalCards || 0} 张卡片到 ${r.updatedTasks || 0} 个任务` : r.error || '推送失败',
              r.ok ? 'success' : 'warn',
            );
          }}
          onOpenCardSettings={() => openModal('unified_settings', 0)}
        />
      )}

      {/* Main Content Area: VideoKit Native Host vs Lite Studio */}
      {mode === 'videokit' ? (
        <div ref={hostRef} className="flex-1 min-h-0 relative flex items-center justify-center bg-slate-100 dark:bg-slate-950">
          {!engineStatus?.runtime_installed ? (
            <div className="p-8 rounded-2xl border-2 border-dashed border-amber-400 bg-white dark:bg-slate-900 text-center space-y-3 max-w-lg text-xs">
              <div className="text-base font-bold">📦 未检测到 VideoKit 运行环境</div>
              <p className="text-slate-500">请点击「检查更新/运行时」下载安装 VideoKit，或切换至右上角「轻量/外部视频」模式继续使用。</p>
              <div className="flex justify-center gap-2">
                <button onClick={() => openModal('update_runtime')} className="px-4 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer">
                  打开运行时体检
                </button>
                <button onClick={() => setMode('lite')} className="px-4 py-1.5 rounded-lg bg-slate-800 text-white cursor-pointer">
                  切换轻量模式
                </button>
              </div>
            </div>
          ) : !engineStatus?.ready ? (
            <div className="p-8 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 text-center space-y-3 text-xs">
              <Loader2 className="w-8 h-8 animate-spin text-blue-600 mx-auto" />
              <div className="font-bold">🎬 正在启动 VideoKit 全功能渲染引擎...</div>
              <div className="text-slate-500">含 80+ 字幕样式、18+ 逐词动画、6 大类覆层、多轨时间线与 GPU 加速导出</div>
            </div>
          ) : !engineStatus.docked ? (
            <div className="p-8 rounded-2xl border border-teal-300 bg-white dark:bg-slate-900 text-center space-y-3 text-xs">
              <div className="text-base font-bold">🗖 VideoKit 当前已弹出为独立大窗口</div>
              <button onClick={handleTogglePopout} className="px-4 py-1.5 rounded-lg bg-teal-600 text-white font-semibold cursor-pointer">
                📥 重新嵌回标签页
              </button>
            </div>
          ) : null}
        </div>
      ) : (
        /* Upgraded Lightweight / External Video Studio */
        <div className="flex-1 min-h-0 flex flex-col">
          {/* Lite Sub-Toolbar */}
          <div className="shrink-0 px-3 py-1.5 bg-slate-100/80 dark:bg-slate-900/60 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-2 text-xs">
            <span className={`px-2 py-0.5 rounded-full text-[11px] font-semibold flex items-center gap-1 ${overview?.hw_accelerated ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-200 text-slate-600'}`}>
              <Cpu className="w-3 h-3" /> {overview?.encoder || 'libx264'}
            </span>
            <button onClick={handleImportExternalFiles} className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer">
              <Upload className="w-3 h-3 text-blue-600" /> 导入外部视频
            </button>
            <button onClick={handleImportExternalFolder} className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer">
              <FolderPlus className="w-3 h-3 text-amber-500" /> 导入文件夹
            </button>
            <label className="inline-flex items-center gap-1 cursor-pointer">
              <input type="checkbox" checked={burnSubtitles} onChange={(e) => setBurnSubtitles(e.target.checked)} className="accent-blue-600" />
              烧录 SRT 字幕
            </label>
            <label className="inline-flex items-center gap-1">
              并行:
              <input type="number" min={1} max={3} value={parallelExport} onChange={(e) => setParallelExport(Math.max(1, Math.min(3, Number(e.target.value))))} className="w-10 px-1 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-center" />
            </label>
            <button
              onClick={async () => {
                const dirs = await window.flowcueNative?.pickFolder?.({ title: '选择导出目录' });
                if (dirs?.[0]) setCustomOutputDir(dirs[0]);
              }}
              className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 max-w-[180px] truncate cursor-pointer"
              title={customOutputDir || '默认输出至源视频同级 reels_export/'}
            >
              <FolderOpen className="w-3 h-3 text-amber-600 shrink-0" />
              <span className="truncate">{customOutputDir ? customOutputDir.split(/[\\/]/).pop() : '默认导出目录'}</span>
            </button>
            <div className="flex-1" />
            <button
              onClick={handleExportLite}
              className={`inline-flex items-center gap-1 px-3 py-1 rounded-lg text-white font-semibold cursor-pointer ${
                exporting ? 'bg-rose-600 hover:bg-rose-700' : 'bg-emerald-600 hover:bg-emerald-700'
              }`}
            >
              {exporting ? <Square className="w-3 h-3" /> : <Sparkles className="w-3.5 h-3.5" />}
              {exporting ? '取消导出' : `🚀 并行导出 (${checkedIds.length || tasks.length})`}
            </button>
          </div>

          {exportProgress && (
            <div className="shrink-0 px-4 py-1 bg-emerald-50 dark:bg-emerald-950/60 border-b border-emerald-200 dark:border-emerald-900 flex items-center gap-3 text-xs">
              <span className="font-semibold text-emerald-700">导出进度 {exportProgress.current}/{exportProgress.total}</span>
              <div className="flex-1 h-2 bg-emerald-200 rounded-full overflow-hidden">
                <div className="h-full bg-emerald-600 transition-all" style={{ width: `${(exportProgress.current / Math.max(1, exportProgress.total)) * 100}%` }} />
              </div>
              <span className="truncate max-w-xs">{exportProgress.name}</span>
            </div>
          )}

          {/* 3-Column Lite Studio */}
          <div className="flex-1 min-h-0 flex overflow-hidden">
            <div className="w-64 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col">
              <div className="px-3 py-2 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between text-xs">
                <span className="font-semibold">队列 ({tasks.length})</span>
                <div className="flex items-center gap-2">
                  <button onClick={() => setCheckedIds(tasks.map((t) => t.id))} className="text-blue-600 cursor-pointer">全选</button>
                  <button onClick={() => setCheckedIds([])} className="text-slate-400 cursor-pointer">取消</button>
                  <button
                    onClick={async () => {
                      const ids = checkedIds.length ? checkedIds : activeTask ? [activeTask.id] : [];
                      if (!ids.length) return;
                      await api.reelsDeleteTasks(ids);
                      setCheckedIds([]);
                      loadAll();
                    }}
                    className="text-rose-500 cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
              <div className="flex-1 overflow-y-auto p-1.5 space-y-1 text-xs">
                {tasks.map((t, idx) => (
                  <div
                    key={t.id}
                    onClick={() => setActiveId(t.id)}
                    className={`p-2 rounded-lg border cursor-pointer ${
                      activeTask?.id === t.id ? 'bg-blue-50 border-blue-300 dark:bg-blue-950/50 dark:border-blue-700' : 'border-transparent hover:bg-slate-100 dark:hover:bg-slate-800'
                    }`}
                  >
                    <div className="flex items-start gap-2">
                      <input
                        type="checkbox"
                        checked={checkedIds.includes(t.id)}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => setCheckedIds((prev) => (prev.includes(t.id) ? prev.filter((x) => x !== t.id) : [...prev, t.id]))}
                        className="mt-0.5"
                      />
                      <div className="min-w-0 flex-1">
                        <div className="font-semibold truncate">{idx + 1}. {t.name}</div>
                        <div className="text-[10px] text-slate-400 flex gap-1 flex-wrap mt-0.5">
                          <span>{t.source_type === 'external' ? '外部' : '工作区'}</span>
                          {t.title_card_path && <span className="text-blue-600">标题卡</span>}
                          {t.phone_card_path && <span className="text-amber-600">电话卡</span>}
                          {t.export_status === 'done' && <span className="text-emerald-600 font-bold">✅已导出</span>}
                        </div>
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="flex-1 min-w-0 flex flex-col items-center justify-center p-4 bg-slate-900/95 text-white">
              {activeTask ? (
                <div className="relative h-[66vh] aspect-[9/16] bg-black rounded-2xl overflow-hidden shadow-2xl border border-slate-700 flex items-center justify-center">
                  <video
                    ref={videoRef}
                    key={activeTask.video_path}
                    src={mediaStreamUrl(activeTask.video_path)}
                    controls
                    playsInline
                    onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
                    onLoadedMetadata={(e) => setVideoDuration(e.currentTarget.duration || 0)}
                    className="w-full h-full object-contain"
                  />
                  {showTitleCard && (
                    <img src={mediaStreamUrl(activeTask.title_card_path)} alt="" className="absolute inset-0 w-full h-full object-contain pointer-events-none z-10" />
                  )}
                  {showPhoneCard && (
                    <img src={mediaStreamUrl(activeTask.phone_card_path)} alt="" className="absolute inset-0 w-full h-full object-contain pointer-events-none z-20" />
                  )}
                  {activeSubtitleCue && (
                    <div className="absolute bottom-14 inset-x-4 z-30 pointer-events-none text-center">
                      <span className="inline-block px-2 py-0.5 rounded bg-black/55 text-white text-sm font-bold">{activeSubtitleCue.text}</span>
                    </div>
                  )}
                  <div className="absolute top-2 left-2 bg-black/60 px-2 py-0.5 rounded text-[10px] font-mono">
                    {currentTime.toFixed(1)}s / {videoDuration.toFixed(1)}s
                  </div>
                </div>
              ) : (
                <div className="text-sm text-slate-400">拖入外部视频或点击导入工作区成片</div>
              )}
            </div>

            <div className="w-80 shrink-0 border-l border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 overflow-y-auto p-3 space-y-3 text-xs">
              {activeTask && (
                <>
                  <div className="space-y-1.5 pb-2 border-b border-slate-100 dark:border-slate-800">
                    <div className="font-bold flex items-center gap-1"><FileText className="w-3.5 h-3.5 text-blue-600" /> 字幕预设（含真实 VideoKit 预设）</div>
                    <select
                      value={activeTask.subtitle_preset}
                      onChange={(e) => handleUpdateField(activeTask.id, { subtitle_preset: e.target.value })}
                      className="w-full px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                    >
                      {(overview?.subtitle_presets || []).map((pr) => <option key={pr} value={pr}>{pr}</option>)}
                    </select>
                    <div className="flex gap-1">
                      <input value={newPresetName} onChange={(e) => setNewPresetName(e.target.value)} placeholder="新增预设名..." className="flex-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                      <button
                        onClick={async () => {
                          if (!newPresetName.trim()) return;
                          const r = await api.reelsManagePreset(newPresetName.trim(), 'add');
                          setOverview((prev) => (prev ? { ...prev, subtitle_presets: r.subtitle_presets } : prev));
                          setNewPresetName('');
                        }}
                        className="px-2 py-1 rounded bg-blue-600 text-white cursor-pointer"
                      >
                        <Plus className="w-3 h-3" />
                      </button>
                    </div>
                  </div>

                  <div className="space-y-1.5 pb-2 border-b border-slate-100 dark:border-slate-800">
                    <div className="flex justify-between font-bold">
                      <span className="flex items-center gap-1"><ImageIcon className="w-3.5 h-3.5 text-indigo-600" /> 标题卡</span>
                      <button onClick={() => handlePickCardFile('title')} className="text-indigo-600 cursor-pointer">选图</button>
                    </div>
                    <input type="number" step={0.5} min={0.5} value={activeTask.title_card_end_sec} onChange={(e) => handleUpdateField(activeTask.id, { title_card_end_sec: Number(e.target.value) || 6 })} className="w-24 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                  </div>

                  <div className="space-y-1.5 pb-2 border-b border-slate-100 dark:border-slate-800">
                    <div className="flex justify-between font-bold">
                      <span className="flex items-center gap-1"><Phone className="w-3.5 h-3.5 text-amber-600" /> 电话卡</span>
                      <button onClick={() => handlePickCardFile('phone')} className="text-amber-600 cursor-pointer">选图</button>
                    </div>
                    <input type="number" step={1} min={0} value={activeTask.phone_card_start_sec} onChange={(e) => { const v = Number(e.target.value) || 0; setPhoneStartDefault(v); handleUpdateField(activeTask.id, { phone_card_start_sec: v }); }} className="w-24 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                  </div>

                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between font-bold">
                      <span className="flex items-center gap-1"><CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" /> 字幕核对</span>
                      <div className="flex gap-1">
                        <button
                          disabled={asrRunning}
                          onClick={handleExternalAsr}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-indigo-600 text-white text-[11px] cursor-pointer disabled:opacity-50"
                        >
                          <Mic className="w-3 h-3" /> {asrRunning ? '识别中...' : 'Gladia 识别'}
                        </button>
                        <button onClick={() => handleUpdateField(activeTask.id, { subtitle_text: subDraft }, '已保存字幕')} className="px-2 py-0.5 rounded bg-emerald-600 text-white text-[11px] cursor-pointer">
                          <Save className="w-3 h-3" />
                        </button>
                      </div>
                    </div>
                    <textarea rows={7} value={subDraft} onChange={(e) => setSubDraft(e.target.value)} className="w-full p-2 font-mono text-[11px] rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950" />
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {equipReport && (
        <ReelsAutoEquipReportModal
          report={equipReport}
          onClose={() => setEquipReport(null)}
          onOpenCardSettings={() => openModal('unified_settings', 0)}
          onRestoreSubtitles={async () => {
            const r = await api.reelsEngineRestoreSubtitles();
            pushToast(r.ok ? `↩️ 已恢复 ${r.restoredTasks || 0} 个任务开头字幕` : r.error || '恢复失败', r.ok ? 'success' : 'warn');
          }}
        />
      )}
      {exportTitlesData && (
        <ReelsExportTitlesModal
          rows={exportTitlesData.rows}
          tsv={exportTitlesData.tsv}
          csv={exportTitlesData.csv}
          onClose={() => setExportTitlesData(null)}
        />
      )}
      {showPresetModal && <ReelsPresetBackupModal onClose={() => setShowPresetModal(false)} />}
    </div>
  );
};
