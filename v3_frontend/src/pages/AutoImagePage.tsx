import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import {
  Archive,
  ArrowDown,
  ArrowUp,
  Bot,
  ChevronDown,
  ChevronUp,
  Eraser,
  FileSpreadsheet,
  FolderOpen,
  FolderPlus,
  Image as ImageIcon,
  ImagePlus,
  Loader2,
  MonitorPlay,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Settings,
  Square,
  Trash2,
  Wrench,
  X,
} from 'lucide-react';
import { api, mediaThumbUrl } from '../lib/api';
import { coreWs } from '../lib/ws';
import type { AutoImageOverview, AutoImageProjectSummary, AutoImageStageSlots, AutoImageTaskSlot } from '../lib/types';
import { useAppStore } from '../store/useAppStore';
import { ImageReviewModal } from '../components/ImageReviewModal';
import { ProjectIntakeImportModal } from '../components/auto_image/ProjectIntakeImportModal';
import { AllocationPreviewModal } from '../components/auto_image/AllocationPreviewModal';

export const AutoImagePage: React.FC = () => {
  const { pushToast } = useAppStore();

  const [overview, setOverview] = useState<AutoImageOverview | null>(null);
  const [selectedProject, setSelectedProject] = useState<string>('');
  const [checkedProjects, setCheckedProjects] = useState<Set<string>>(new Set());
  const [stage, setStage] = useState<'assets' | 'keyframes'>('assets');
  const [slotsData, setSlotsData] = useState<AutoImageStageSlots | null>(null);
  const [selectedTaskIds, setSelectedTaskIds] = useState<Set<string>>(new Set());
  const [projectFilter, setProjectFilter] = useState('');
  const [projDim, setProjDim] = useState<string>('all');
  const [slotFilter, setSlotFilter] = useState<'all' | 'pending' | 'failed' | 'dup' | 'done'>('all');
  const [runScope, setRunScope] = useState<string>('global_all');
  const [loading, setLoading] = useState(false);
  const [showLogs, setShowLogs] = useState(false);

  // Modals & context menu
  const [showReviewModal, setShowReviewModal] = useState(false);
  const [showSettingsModal, setShowSettingsModal] = useState(false);
  const [showImportModal, setShowImportModal] = useState(false);
  const [intakeModalTab, setIntakeModalTab] = useState<'import' | 'edit' | null>(null);
  const [showAllocPreview, setShowAllocPreview] = useState(false);
  const [editingTask, setEditingTask] = useState<AutoImageTaskSlot | null>(null);
  const [ctxMenu, setCtxMenu] = useState<{ x: number; y: number; task: AutoImageTaskSlot } | null>(null);

  // Form states for modals
  const [importText, setImportText] = useState('');
  const [importReplace, setImportReplace] = useState(false);
  const [settingsDraft, setSettingsDraft] = useState<Record<string, any>>({});

  const tableScrollRef = useRef<HTMLDivElement | null>(null);

  const loadOverview = useCallback(async () => {
    try {
      const ov = await api.aiOverview();
      setOverview(ov);
      setSettingsDraft(ov.settings || {});
      setSelectedProject((prev) => {
        if (prev && ov.projects.some((p) => p.project_name === prev)) return prev;
        return ov.projects[0]?.project_name || '';
      });
    } catch (e: any) {
      pushToast(`加载全自动生图失败: ${e.message}`, 'error');
    }
  }, [pushToast]);

  const loadSlots = useCallback(
    async (pname: string, st: 'assets' | 'keyframes') => {
      if (!pname) {
        setSlotsData(null);
        return;
      }
      try {
        const data = await api.aiProjectSlots(pname, st);
        setSlotsData(data);
      } catch (e: any) {
        pushToast(`加载槽位失败: ${e.message}`, 'error');
      }
    },
    [pushToast],
  );

  useEffect(() => {
    loadOverview();
  }, [loadOverview]);

  useEffect(() => {
    if (selectedProject) {
      setSelectedTaskIds(new Set());
      loadSlots(selectedProject, stage);
    }
  }, [selectedProject, stage, loadSlots]);

  // Live WS updates
  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'auto_image_log' && ev.data?.entry) {
        setOverview((prev) =>
          prev
            ? {
                ...prev,
                run_state: {
                  ...prev.run_state,
                  logs: [...(prev.run_state.logs || []).slice(-120), ev.data.entry],
                },
              }
            : prev,
        );
      } else if (ev.type === 'auto_image_state') {
        if (ev.data?.run_state) {
          setOverview((prev) => (prev ? { ...prev, run_state: ev.data.run_state } : prev));
        }
        if (ev.data?.refresh_slots) {
          loadOverview();
          if (selectedProject) loadSlots(selectedProject, stage);
        }
      } else if (ev.type === 'client_connected' || ev.type === 'client_updated' || ev.type === 'client_disconnected') {
        loadOverview();
      }
    });
  }, [loadOverview, loadSlots, selectedProject, stage]);

  const matchesProjDim = (p: AutoImageProjectSummary, dim: string) => {
    const m = p.intake_meta || {};
    const dup = Number(p.assets?.duplicate ?? p.assets_dup ?? 0) + Number(p.keyframes?.duplicate ?? p.keyframes_dup ?? 0);
    if (dim === 'all') return true;
    if (dim === 'pending') return Number(p.pending_tasks ?? 0) > 0;
    if (dim === 'failed') return Number(p.failed_tasks ?? 0) > 0;
    if (dim === 'dup') return dup > 0;
    if (dim === 'rework') return (m.rework_note_count || 0) > 0;
    if (dim === 'insert') return (m.insert_count || 0) > 0;
    if (dim === 'atlas') return (m.atlas_recipe_count || 0) > 0;
    if (dim === 'song') return Boolean(m.has_song_asset);
    if (dim === 'oral') return Boolean(m.has_oral_segments);
    if (dim === 'story') return Boolean(p.story_status?.matched || p.has_story);
    return true;
  };

  const filteredProjects = useMemo(() => {
    const q = projectFilter.trim().toLowerCase();
    return (overview?.projects || []).filter((p) => matchesProjDim(p, projDim) && (!q || p.project_name.toLowerCase().includes(q)));
  }, [overview?.projects, projectFilter, projDim]);

  const filteredTasks = useMemo(() => {
    const list = slotsData?.tasks || [];
    return list.filter((t) => {
      if (slotFilter === 'pending') return t.status === 'pending' || t.status === 'running';
      if (slotFilter === 'failed') return t.status === 'failed';
      if (slotFilter === 'dup') return t.file_count >= 2;
      if (slotFilter === 'done') return t.file_count >= 1;
      return true;
    });
  }, [slotsData?.tasks, slotFilter]);

  const rowVirtualizer = useVirtualizer({
    count: filteredTasks.length,
    getScrollElement: () => tableScrollRef.current,
    estimateSize: () => 74,
    overscan: 6,
  });

  const handleRefresh = async () => {
    setLoading(true);
    try {
      const res = await api.aiRefresh(selectedProject);
      setOverview(res.overview);
      if (selectedProject) await loadSlots(selectedProject, stage);
      pushToast(`🔄 已同步磁盘占位（变更 ${res.synced_changes} 处）`, 'info', 2000);
    } catch (e: any) {
      pushToast(`刷新失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  };

  const handleQuickSetting = async (patch: Record<string, any>) => {
    try {
      const res = await api.aiUpdateSettings(patch);
      setOverview((prev) => (prev ? { ...prev, settings: res.settings } : prev));
      setSettingsDraft(res.settings);
    } catch (e: any) {
      pushToast(`更新设置失败: ${e.message}`, 'error');
    }
  };

  const handleStartRun = async () => {
    try {
      const res = await api.aiStartRun({
        scope: runScope,
        project_name: selectedProject,
        stage,
        checked_projects: Array.from(checkedProjects),
      });
      if (!res.ok) {
        pushToast(res.error || '无法启动生图', 'warn', 4500);
      } else {
        setShowLogs(true);
        pushToast(`🚀 已派发 ${res.dispatched} 路并行生图（引擎：${res.platform === 'flow' ? 'Flow' : 'GPT'}）`, 'success');
        loadOverview();
      }
    } catch (e: any) {
      pushToast(`启动失败: ${e.message}`, 'error');
    }
  };

  const handleStopRun = async () => {
    try {
      const res = await api.aiStopRun();
      pushToast(`⏹ 已停止生图（退回 ${res.reverted_tasks} 条进行中任务）`, 'info');
      loadOverview();
      if (selectedProject) loadSlots(selectedProject, stage);
    } catch (e: any) {
      pushToast(`停止失败: ${e.message}`, 'error');
    }
  };

  const handleRetryFailed = async () => {
    try {
      const res = await api.aiRetryFailed();
      if (res.total > 0) {
        pushToast(`🔄 已重置 ${res.total} 条未完成任务（失败 ${res.failed} · 卡住 ${res.running}）为待生成`, 'success');
        loadOverview();
        if (selectedProject) loadSlots(selectedProject, stage);
      } else {
        pushToast('当前没有失败或卡住的未完成任务', 'info');
      }
    } catch (e: any) {
      pushToast(`重置失败: ${e.message}`, 'error');
    }
  };

  const handleCreateProject = async () => {
    const name = window.prompt('请输入新建大任务名称：', '');
    if (!name || !name.trim()) return;
    try {
      await api.aiCreateProject(name.trim());
      await loadOverview();
      setSelectedProject(name.trim());
      pushToast(`✅ 已创建大任务：${name.trim()}`, 'success');
    } catch (e: any) {
      pushToast(`创建失败: ${e.message}`, 'error');
    }
  };

  const handleAiStage = async (aiStage: string, orchestrateSource = '') => {
    const targets = checkedProjects.size > 0 ? Array.from(checkedProjects) : selectedProject ? [selectedProject] : [];
    if (!targets.length) {
      pushToast('请先选择一个大任务', 'warn');
      return;
    }
    try {
      const res = await api.aiTriggerStage(aiStage, targets, orchestrateSource);
      pushToast(`🤖 已加入 ${res.queued} 个 AI 队列任务`, 'success');
    } catch (e: any) {
      pushToast(`AI 派单失败: ${e.message}`, 'error');
    }
  };

  const engine = String(overview?.settings?.image_engine || 'gpt');
  const isRunning = Boolean(overview?.run_state?.is_running);
  const groups = overview?.browser_groups || ['全部'];

  return (
    <div className="h-full flex flex-col bg-slate-50 dark:bg-slate-950 text-slate-800 dark:text-slate-100">
      {/* Top Action Bar */}
      <div className="px-4 py-2.5 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-wrap items-center gap-2 text-xs shrink-0">
        <button
          onClick={() => setShowImportModal(true)}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-medium cursor-pointer"
        >
          <FileSpreadsheet className="w-3.5 h-3.5" />
          任务表导入
        </button>

        <button
          onClick={() => setIntakeModalTab('import')}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-violet-300 text-violet-700 dark:text-violet-300 font-medium cursor-pointer"
        >
          7列建档
        </button>

        <button
          onClick={() => selectedProject ? setIntakeModalTab('edit') : pushToast('请先选择大任务', 'warn')}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
        >
          档案/配方/歌曲
        </button>

        <button
          onClick={() => setShowAllocPreview(true)}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-emerald-300 text-emerald-700 dark:text-emerald-300 cursor-pointer"
        >
          <MonitorPlay className="w-3.5 h-3.5" />
          分配预览
        </button>

        <button
          onClick={async () => {
            const picked = await window.flowcueNative?.pickFolder?.({ title: '选择生图总项目根目录', defaultPath: overview?.projects_root_dir });
            const dir = picked?.[0] || window.prompt('输入生图总项目根目录:', overview?.projects_root_dir || '') || '';
            if (!dir.trim()) return;
            await api.aiSetRoot(dir.trim());
            pushToast('已切换生图根目录', 'success');
            loadOverview();
          }}
          title={overview?.projects_root_dir || ''}
          className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
        >
          <FolderOpen className="w-3.5 h-3.5 text-amber-500" />
          根目录
        </button>

        <button
          onClick={async () => {
            if (!selectedProject) return pushToast('请先选择要归档的大任务', 'warn');
            if (!window.confirm(`确定将大任务「${selectedProject}」移入 已完成/ 归档吗？`)) return;
            const r = await api.aiArchiveProject(selectedProject);
            pushToast(`📦 已归档「${selectedProject}」（清理队列 ${r.removed_tasks} 条）`, 'success');
            setSelectedProject('');
            loadOverview();
          }}
          className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
        >
          <Archive className="w-3.5 h-3.5" />
          归档已完成
        </button>

        <button
          onClick={() => {
            if (!selectedProject) {
              pushToast('请先选择一个大任务', 'warn');
              return;
            }
            setShowReviewModal(true);
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-medium cursor-pointer"
        >
          <ImageIcon className="w-3.5 h-3.5" />
          看图与返修
        </button>

        <div className="flex items-center gap-1">
          <span className="text-slate-500">引擎:</span>
          <select
            value={engine}
            onChange={(e) => handleQuickSetting({ image_engine: e.target.value })}
            className="px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-medium"
          >
            <option value="gpt">🎨 GPT 生图</option>
            <option value="flow">🌊 Flow 生图 (0点数)</option>
            <option value="gpt_then_flow">🎨→🌊 先 GPT 后 Flow</option>
          </select>
        </div>

        <div className="flex items-center gap-1">
          <span className="text-slate-500">范围:</span>
          <select
            value={runScope}
            onChange={(e) => setRunScope(e.target.value)}
            className="px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
          >
            <option value="global_all">全局全部</option>
            <option value="global_assets">全局绿幕资产</option>
            <option value="global_keyframes">全局剧情关键帧</option>
            <option value="current_project">当前大任务</option>
            <option value="current_stage">当前阶段</option>
            <option value="checked_projects">已勾选大任务 ({checkedProjects.size})</option>
          </select>
        </div>

        {engine !== 'flow' && (
          <div className="flex items-center gap-1">
            <span className="text-slate-500">GPT分组:</span>
            <select
              value={overview?.settings?.browser_group || '全部'}
              onChange={(e) => handleQuickSetting({ browser_group: e.target.value })}
              className="px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 max-w-[120px]"
            >
              {groups.map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
          </div>
        )}

        {(engine === 'flow' || engine === 'gpt_then_flow') && (
          <div className="flex items-center gap-1">
            <span className="text-slate-500">Flow分组:</span>
            <select
              value={overview?.settings?.flow_browser_group || '全部'}
              onChange={(e) => handleQuickSetting({ flow_browser_group: e.target.value })}
              className="px-2 py-1.5 rounded-lg border border-sky-200 dark:border-sky-800 bg-sky-50/50 dark:bg-sky-950/50 max-w-[120px]"
            >
              {groups.map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
          </div>
        )}

        {!isRunning ? (
          <button
            onClick={handleStartRun}
            className="inline-flex items-center gap-1 px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold shadow-xs cursor-pointer"
          >
            <Play className="w-3.5 h-3.5" />
            开始
          </button>
        ) : (
          <button
            onClick={handleStopRun}
            className="inline-flex items-center gap-1 px-3.5 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold shadow-xs cursor-pointer"
          >
            <Square className="w-3.5 h-3.5" />
            停止 ({overview?.run_state.in_flight_tasks || 0} 路运行)
          </button>
        )}

        <div className="flex-1" />

        <button
          onClick={handleRefresh}
          disabled={loading}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-medium cursor-pointer"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          刷新
        </button>

        <button
          onClick={() => setShowSettingsModal(true)}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
        >
          <Settings className="w-3.5 h-3.5" />
          设置
        </button>

        <button
          onClick={async () => {
            const res = await api.aiClearAnomalies(true, true);
            pushToast(`🧹 已清除冷却 (${res.cleared_anomalies}) 与今日计数 (${res.cleared_usage})`, 'success');
            loadOverview();
          }}
          title="清除冷却/异常账号标记及今日次数统计"
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
        >
          <Eraser className="w-3.5 h-3.5" />
          清冷却 ({overview?.anomalies_count || 0})
        </button>
      </div>

      {/* Main Split: Left Projects + Right Stage & Virtual Table */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Left: Projects List */}
        <div className="w-72 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col">
          <div className="p-2.5 border-b border-slate-100 dark:border-slate-800 space-y-2 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-bold text-slate-700 dark:text-slate-200">
                大任务 ({filteredProjects.length})
              </span>
              <div className="flex items-center gap-1">
                <button
                  onClick={() => setCheckedProjects(new Set(filteredProjects.map((p) => p.project_name)))}
                  className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 cursor-pointer"
                >
                  全选
                </button>
                <button
                  onClick={() => setCheckedProjects(new Set())}
                  className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 cursor-pointer"
                >
                  清空
                </button>
                <button
                  onClick={handleCreateProject}
                  title="新建大任务"
                  className="p-1 rounded bg-blue-50 dark:bg-blue-950 text-blue-600 dark:text-blue-300 hover:bg-blue-100 cursor-pointer"
                >
                  <FolderPlus className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
            <input
              type="text"
              value={projectFilter}
              onChange={(e) => setProjectFilter(e.target.value)}
              placeholder="筛选大任务名称..."
              className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 outline-none focus:border-blue-500"
            />
            <div className="flex flex-wrap gap-1">
              {([
                ['all', '全部'],
                ['pending', '待生'],
                ['failed', '失败'],
                ['dup', '重图'],
                ['rework', '返修'],
                ['insert', '补插'],
                ['atlas', '图鉴'],
                ['song', '歌曲'],
                ['oral', '口播'],
                ['story', '故事'],
              ] as const).map(([id, label]) => (
                <button
                  key={id}
                  onClick={() => setProjDim(id)}
                  className={`px-1.5 py-0.5 rounded text-[10px] border cursor-pointer ${
                    projDim === id ? 'bg-blue-600 text-white border-blue-600 font-semibold' : 'bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1 text-xs">
            {filteredProjects.map((p) => {
              const active = selectedProject === p.project_name;
              const checked = checkedProjects.has(p.project_name);
              const aTot = Number(p.assets?.total ?? p.assets_total ?? 0);
              const aDone = Number(p.assets?.done ?? p.assets_done ?? 0);
              const aDup = Number(p.assets?.duplicate ?? p.assets_dup ?? 0);
              const kTot = Number(p.keyframes?.total ?? p.keyframes_total ?? 0);
              const kDone = Number(p.keyframes?.done ?? p.keyframes_done ?? 0);
              const kDup = Number(p.keyframes?.duplicate ?? p.keyframes_dup ?? 0);
              const allDone = aTot + kTot > 0 && aDone >= aTot && kDone >= kTot;
              const partial = aDone + kDone > 0 && !allDone;
              return (
                <div
                  key={p.project_name}
                  onClick={() => setSelectedProject(p.project_name)}
                  className={`px-2.5 py-2 rounded-xl border flex items-start gap-2 cursor-pointer transition-colors ${
                    active
                      ? 'bg-blue-50 dark:bg-blue-950/60 border-blue-300 dark:border-blue-800'
                      : 'border-transparent hover:bg-slate-100 dark:hover:bg-slate-800/70'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => {
                      const next = new Set(checkedProjects);
                      if (e.target.checked) next.add(p.project_name);
                      else next.delete(p.project_name);
                      setCheckedProjects(next);
                    }}
                    className="mt-1 accent-blue-600"
                  />
                  <span
                    className={`mt-1.5 w-2.5 h-2.5 rounded-full shrink-0 ${
                      allDone ? 'bg-emerald-500' : partial ? 'bg-amber-400' : 'bg-slate-300 dark:bg-slate-600'
                    }`}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="font-semibold text-slate-800 dark:text-slate-100 truncate" title={p.project_name}>
                      {p.project_name}
                    </div>
                    <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                      资产 {aDone}/{aTot} · 关键帧 {kDone}/{kTot}
                      {aDup + kDup > 0 && (
                        <span className="text-amber-600 ml-1">
                          · ⚠重{aDup + kDup}
                        </span>
                      )}
                    </div>
                    <div className="mt-0.5 flex flex-wrap gap-1 text-[10px]">
                      {p.story_status?.matched && (
                        <span className="px-1 py-0.5 rounded bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300">
                          故事 {p.story_status.completed_segments}/{p.story_status.total_segments}{p.story_status.has_merged ? '✓' : ''}
                        </span>
                      )}
                      {p.intake_meta?.has_song_asset && <span className="px-1 py-0.5 rounded bg-pink-100 text-pink-700">🎤</span>}
                      {(p.intake_meta?.atlas_recipe_count || 0) > 0 && <span className="px-1 py-0.5 rounded bg-amber-100 text-amber-700">图{p.intake_meta?.atlas_recipe_count}</span>}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* Right: Stage Tabs + Virtualized Slot Table */}
        <div className="flex-1 min-w-0 flex flex-col">
          {/* Stage Tabs & AI Stage Triggers */}
          <div className="px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-1.5">
              <button
                onClick={() => setStage('assets')}
                className={`px-3 py-1.5 rounded-lg font-semibold cursor-pointer ${
                  stage === 'assets'
                    ? 'bg-emerald-600 text-white shadow-xs'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300'
                }`}
              >
                1. 绿幕/资产库
              </button>
              <button
                onClick={() => setStage('keyframes')}
                className={`px-3 py-1.5 rounded-lg font-semibold cursor-pointer ${
                  stage === 'keyframes'
                    ? 'bg-blue-600 text-white shadow-xs'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300'
                }`}
              >
                2. 剧情关键帧
              </button>
            </div>

            <div className="flex items-center gap-1.5 flex-wrap">
              {stage === 'assets' ? (
                <>
                  <button
                    onClick={() => handleAiStage('analyze_and_assets')}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-medium cursor-pointer"
                  >
                    <Bot className="w-3.5 h-3.5" />
                    AI分析+写资产
                  </button>
                  <button
                    onClick={() => handleAiStage('rework_assets')}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-white font-medium cursor-pointer"
                  >
                    AI返修资产
                  </button>
                  <button
                    onClick={() => handleAiStage('plan_story_videos', 'assets')}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-teal-600 hover:bg-teal-700 text-white font-medium cursor-pointer"
                  >
                    绿幕直排视频
                  </button>
                </>
              ) : (
                <>
                  <button
                    onClick={() => handleAiStage('generate_keyframes')}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-medium cursor-pointer"
                  >
                    <Bot className="w-3.5 h-3.5" />
                    AI写关键帧
                  </button>
                  <button
                    onClick={() => handleAiStage('rework_keyframes')}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-white font-medium cursor-pointer"
                  >
                    AI返修关键帧
                  </button>
                  <button
                    onClick={() => handleAiStage('plan_story_videos', 'keyframes')}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-teal-600 hover:bg-teal-700 text-white font-medium cursor-pointer"
                  >
                    关键帧编排视频
                  </button>
                </>
              )}

              <button
                onClick={handleRetryFailed}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-orange-600 hover:bg-orange-700 text-white font-medium cursor-pointer"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                重试失败/卡住
              </button>
            </div>
          </div>

          {/* Slot Audit & Batch Row Controls */}
          <div className="px-4 py-1.5 border-b border-slate-200 dark:border-slate-800 bg-amber-50/50 dark:bg-slate-900/60 flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-3 text-slate-600 dark:text-slate-300">
              <span>固定占位 <strong>{slotsData?.tasks.length || 0}</strong></span>
              <span className="text-emerald-700 dark:text-emerald-400">
                已完成 <strong>{(slotsData?.tasks || []).filter((t) => t.file_count >= 1).length}</strong>
              </span>
              <span className="text-amber-700 dark:text-amber-400">
                重复多图 <strong>{(slotsData?.tasks || []).filter((t) => t.file_count >= 2).length}</strong>
              </span>
              <span className="text-rose-700 dark:text-rose-400">
                失败 <strong>{(slotsData?.tasks || []).filter((t) => t.status === 'failed').length}</strong>
              </span>
            </div>

            <div className="flex items-center gap-1.5">
              {selectedTaskIds.size > 0 && (
                <>
                  <button
                    onClick={async () => {
                      await api.aiReworkTasks(Array.from(selectedTaskIds));
                      setSelectedTaskIds(new Set());
                      if (selectedProject) await loadSlots(selectedProject, stage);
                      pushToast('🔧 已将选中任务移入「返修/」并重置待生成', 'success');
                    }}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded bg-amber-500 text-white font-medium cursor-pointer"
                  >
                    <Wrench className="w-3 h-3" />
                    返修选中 ({selectedTaskIds.size})
                  </button>
                  <button
                    onClick={async () => {
                      if (!window.confirm(`确定删除选中的 ${selectedTaskIds.size} 个占位？`)) return;
                      await api.aiDeleteTasks(Array.from(selectedTaskIds));
                      setSelectedTaskIds(new Set());
                      if (selectedProject) await loadSlots(selectedProject, stage);
                      loadOverview();
                    }}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded bg-rose-600 text-white font-medium cursor-pointer"
                  >
                    <Trash2 className="w-3 h-3" />
                    删除选中
                  </button>
                </>
              )}

              <button
                onClick={async () => {
                  if (!selectedProject) return;
                  await api.aiInsertEmpty(selectedProject, stage);
                  await loadSlots(selectedProject, stage);
                  pushToast('➕ 已插入空位占位', 'info', 1600);
                }}
                className="inline-flex items-center gap-1 px-2 py-1 rounded bg-violet-600 hover:bg-violet-700 text-white font-medium cursor-pointer"
              >
                <Plus className="w-3 h-3" />
                插入空位
              </button>

              <select
                value={slotFilter}
                onChange={(e) => setSlotFilter(e.target.value as any)}
                className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
              >
                <option value="all">全部占位</option>
                <option value="pending">待生成 / 执行中</option>
                <option value="failed">失败</option>
                <option value="dup">重复多图</option>
                <option value="done">已落盘</option>
              </select>
            </div>
          </div>

          {/* Table Header */}
          <div className="px-4 py-1.5 border-b border-slate-200 dark:border-slate-800 bg-slate-100 dark:bg-slate-900 grid grid-cols-[32px_60px_64px_170px_70px_1fr_170px] gap-2 text-[11px] font-semibold text-slate-500">
            <div>选</div>
            <div>占位#</div>
            <div>预览</div>
            <div>小任务名称</div>
            <div>尺寸</div>
            <div>描述词</div>
            <div>状态 / 落盘</div>
          </div>

          {/* Virtualized Rows */}
          <div ref={tableScrollRef} className="flex-1 overflow-y-auto bg-white dark:bg-slate-950">
            {filteredTasks.length === 0 ? (
              <div className="h-full flex items-center justify-center text-slate-400 text-sm">
                {selectedProject ? '当前阶段暂无占位任务' : '请先在左侧选择或新建一个大任务'}
              </div>
            ) : (
              <div style={{ height: `${rowVirtualizer.getTotalSize()}px`, position: 'relative' }}>
                {rowVirtualizer.getVirtualItems().map((vr) => {
                  const t = filteredTasks[vr.index];
                  if (!t) return null;
                  const checked = selectedTaskIds.has(t.id);
                  const statusTone =
                    t.file_count >= 2
                      ? 'bg-amber-50 dark:bg-amber-950/30 text-amber-800 dark:text-amber-300'
                      : t.file_count === 1 && t.status !== 'running'
                      ? 'bg-emerald-50 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300'
                      : t.status === 'running'
                      ? 'bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300'
                      : t.status === 'failed'
                      ? 'bg-rose-50 dark:bg-rose-950/40 text-rose-700 dark:text-rose-300'
                      : 'text-slate-500';

                  return (
                    <div
                      key={t.id}
                      style={{
                        position: 'absolute',
                        top: 0,
                        left: 0,
                        width: '100%',
                        height: `${vr.size}px`,
                        transform: `translateY(${vr.start}px)`,
                      }}
                      onDoubleClick={() => setEditingTask(t)}
                      onContextMenu={(e) => {
                        e.preventDefault();
                        setCtxMenu({ x: e.clientX, y: e.clientY, task: t });
                      }}
                      className="px-4 border-b border-slate-100 dark:border-slate-800/80 grid grid-cols-[32px_60px_64px_170px_70px_1fr_170px] gap-2 items-center text-xs hover:bg-slate-50 dark:hover:bg-slate-900/70"
                    >
                      <div>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            const next = new Set(selectedTaskIds);
                            if (e.target.checked) next.add(t.id);
                            else next.delete(t.id);
                            setSelectedTaskIds(next);
                          }}
                          className="accent-blue-600"
                        />
                      </div>
                      <div className="font-mono font-semibold text-slate-600 dark:text-slate-300">
                        #{t.slot_label || String(vr.index + 1).padStart(2, '0')}
                      </div>
                      <div>
                        {t.primary_file ? (
                          <img
                            src={mediaThumbUrl(t.primary_file, '', 200)}
                            alt={t.name}
                            loading="lazy"
                            onClick={() => setShowReviewModal(true)}
                            className="w-12 h-14 object-cover rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
                          />
                        ) : (
                          <div className="w-12 h-14 rounded-lg bg-slate-100 dark:bg-slate-800 flex items-center justify-center text-[10px] text-slate-400">
                            缺图
                          </div>
                        )}
                      </div>
                      <div className="font-semibold text-slate-800 dark:text-slate-100 truncate" title={t.name}>
                        {t.name}
                      </div>
                      <div className="text-slate-500">
                        {((t as any).images?.length || t.image_paths?.length) ? `${(t as any).images?.length || t.image_paths?.length}图·` : ''}
                        {t.size || '默认'}
                      </div>
                      <div className="text-slate-600 dark:text-slate-300 line-clamp-2 leading-snug" title={t.prompt}>
                        {t.prompt || <span className="text-slate-400 italic">（空位，双击填写描述词）</span>}
                      </div>
                      <div className={`px-2 py-1.5 rounded-lg text-[11px] font-medium truncate ${statusTone}`} title={t.message}>
                        {t.status === 'running' && <Loader2 className="w-3 h-3 inline animate-spin mr-1" />}
                        {t.file_count >= 2
                          ? `⚠ 重复完成 (${t.file_count}张)`
                          : t.file_count === 1 && t.status !== 'running'
                          ? '✅ 已完成 (1张)'
                          : t.status === 'running'
                          ? t.message || '生成中...'
                          : t.status === 'failed'
                          ? `❌ ${t.message || '失败'}`
                          : '⬜ 待生成'}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Footer Status & Collapsible Log Drawer */}
          <div className="border-t border-slate-200 dark:border-slate-800 bg-slate-900 text-slate-200 text-xs shrink-0">
            <div
              onClick={() => setShowLogs((v) => !v)}
              className="px-4 py-1.5 flex items-center justify-between cursor-pointer hover:bg-slate-800"
            >
              <div className="flex items-center gap-2 min-w-0">
                {showLogs ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronUp className="w-3.5 h-3.5" />}
                <span className="font-semibold text-amber-300">全自动生图执行日志</span>
                <span className="text-slate-400 truncate">
                  {overview?.run_state.logs?.slice(-1)[0]?.text || '就绪'}
                </span>
              </div>
              <div className="flex items-center gap-3 shrink-0">
                <span className="text-emerald-400">GPT 在线: {overview?.online.gpt ?? 0}</span>
                <span className="text-sky-400">Flow 在线: {overview?.online.flow ?? 0}</span>
                <span className="text-amber-400">冷却: {overview?.anomalies_count ?? 0}</span>
              </div>
            </div>
            {showLogs && (
              <div className="max-h-40 overflow-y-auto px-4 py-2 bg-slate-950 font-mono text-[11px] space-y-1 border-t border-slate-800">
                {(overview?.run_state.logs || []).length === 0 ? (
                  <div className="text-slate-500">暂无运行日志</div>
                ) : (
                  (overview?.run_state.logs || []).map((lg, i) => (
                    <div key={i} className="text-slate-300">
                      <span className="text-slate-500 mr-2">[{lg.ts}]</span>
                      {lg.text}
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Image Review & Rework Modal */}
      {showReviewModal && selectedProject && (
        <ImageReviewModal
          projectName={selectedProject}
          initialStage={stage}
          onClose={() => setShowReviewModal(false)}
          onChanged={() => {
            loadOverview();
            loadSlots(selectedProject, stage);
          }}
        />
      )}

      {/* Settings Modal */}
      {showSettingsModal && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setShowSettingsModal(false)}>
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-lg p-5 space-y-4 text-xs shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between text-sm font-bold">
              <span>⚙️ 全自动生图设置 (GPT + Flow Nano Banana)</span>
              <button onClick={() => setShowSettingsModal(false)} className="cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="text-slate-500 font-medium">GPT 额度模式</span>
                <select
                  value={settingsDraft.gpt_quota_mode === 'fixed_cap' ? 'fixed' : (settingsDraft.gpt_quota_mode || 'feedback')}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, gpt_quota_mode: e.target.value })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                >
                  <option value="feedback">反馈检测（默认 · 没写时间自动冷却24h）</option>
                  <option value="fixed">固定上限次数</option>
                </select>
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">固定上限（仅固定模式生效）</span>
                <input
                  type="number"
                  min={1}
                  max={20}
                  value={settingsDraft.max_tasks_per_account ?? settingsDraft.max_per_account ?? 3}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, max_tasks_per_account: Number(e.target.value) })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">Flow 生图模型 (0点数)</span>
                <select
                  value={settingsDraft.flow_image_model || 'nano_banana_3'}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, flow_image_model: e.target.value })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                >
                  <option value="nano_banana_3">🍌 Nano Banana 3</option>
                  <option value="nano_banana_2_1">🍌 Nano Banana 2.1</option>
                  <option value="nano_banana_2_lite">🍌 Nano Banana 2 Lite</option>
                </select>
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">Flow 分辨率 / 思考级别</span>
                <div className="flex gap-2">
                  <select
                    value={settingsDraft.flow_image_resolution || '2K'}
                    onChange={(e) => setSettingsDraft({ ...settingsDraft, flow_image_resolution: e.target.value })}
                    className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                  >
                    <option value="2K">2K</option>
                    <option value="1K">1K</option>
                  </select>
                  <select
                    value={settingsDraft.flow_image_thinking || '中'}
                    onChange={(e) => setSettingsDraft({ ...settingsDraft, flow_image_thinking: e.target.value })}
                    className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                  >
                    <option value="高">高</option>
                    <option value="中">中</option>
                    <option value="低">低</option>
                  </select>
                </div>
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">并行窗口数</span>
                <input
                  type="number"
                  min={1}
                  max={20}
                  value={settingsDraft.batch_concurrency ?? 3}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, batch_concurrency: Number(e.target.value) })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">单图超时 (秒)</span>
                <input
                  type="number"
                  min={60}
                  max={900}
                  value={settingsDraft.task_timeout_sec ?? 300}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, task_timeout_sec: Number(e.target.value) })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">参考图上传超时 (秒)</span>
                <input
                  type="number"
                  min={30}
                  max={900}
                  value={settingsDraft.upload_timeout_sec ?? 180}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, upload_timeout_sec: Number(e.target.value) })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">成图加载缓冲 (秒)</span>
                <input
                  type="number"
                  min={10}
                  max={300}
                  value={settingsDraft.image_load_grace_sec ?? 45}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, image_load_grace_sec: Number(e.target.value) })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">普通号连败冷却阈值</span>
                <input
                  type="number"
                  min={1}
                  max={20}
                  value={settingsDraft.max_consecutive_fails ?? 3}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, max_consecutive_fails: Number(e.target.value) })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
              </label>

              <label className="space-y-1">
                <span className="text-slate-500 font-medium">Pro号连败冷却 / 失败重试轮数</span>
                <div className="flex gap-2">
                  <input
                    type="number"
                    min={1}
                    max={30}
                    title="Pro号连续失败冷却阈值"
                    value={settingsDraft.pro_max_consecutive_fails ?? 6}
                    onChange={(e) => setSettingsDraft({ ...settingsDraft, pro_max_consecutive_fails: Number(e.target.value) })}
                    className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                  />
                  <input
                    type="number"
                    min={0}
                    max={10}
                    title="全流程结束后失败自动重试遍数"
                    value={settingsDraft.auto_retry_rounds ?? 1}
                    onChange={(e) => setSettingsDraft({ ...settingsDraft, auto_retry_rounds: Number(e.target.value) })}
                    className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                  />
                </div>
              </label>
            </div>

            {((overview?.browser_groups || []).filter((g) => g && g !== '全部').length > 0) && (
              <div className="space-y-1.5">
                <div className="text-slate-500 font-medium">付费 ChatGPT Pro 分组（无限额度优先不冷却）</div>
                <div className="flex flex-wrap gap-2">
                  {(overview?.browser_groups || []).filter((g) => g && g !== '全部').map((grp) => {
                    const paidList: string[] = Array.isArray(settingsDraft.paid_gpt_groups) ? settingsDraft.paid_gpt_groups : [];
                    const checked = paidList.includes(grp);
                    return (
                      <label key={grp} className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 dark:border-slate-700 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            const next = e.target.checked
                              ? [...paidList, grp]
                              : paidList.filter((x) => x !== grp);
                            setSettingsDraft({ ...settingsDraft, paid_gpt_groups: next });
                          }}
                          className="accent-indigo-600"
                        />
                        {grp}
                      </label>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="flex flex-wrap gap-4 pt-1">
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(settingsDraft.auto_collage_over_3 ?? settingsDraft.collage_over_3 ?? true)}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, auto_collage_over_3: e.target.checked })}
                  className="accent-blue-600"
                />
                超 3 张参考图自动拼图
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(settingsDraft.auto_nudge ?? true)}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, auto_nudge: e.target.checked })}
                  className="accent-blue-600"
                />
                仅文字回复自动补发一次
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(settingsDraft.web_search ?? false)}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, web_search: e.target.checked })}
                  className="accent-blue-600"
                />
                启用网页搜索
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(settingsDraft.auto_launch_browsers ?? false)}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, auto_launch_browsers: e.target.checked })}
                  className="accent-emerald-600"
                />
                分批自动拉起浏览器
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(settingsDraft.single_window_mode ?? false)}
                  onChange={(e) => setSettingsDraft({ ...settingsDraft, single_window_mode: e.target.checked })}
                  className="accent-indigo-600"
                />
                单窗动态滚动池
              </label>
            </div>
            <label className="block space-y-1">
              <span className="text-slate-500 font-medium">Pro 优先浏览器分组（优先派单）</span>
              <select
                value={settingsDraft.pro_browser_group || ''}
                onChange={(e) => setSettingsDraft({ ...settingsDraft, pro_browser_group: e.target.value })}
                className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
              >
                <option value="">不单独指定</option>
                {(overview?.browser_groups || []).filter((g) => g && g !== '全部').map((g) => (
                  <option key={g} value={g}>{g}</option>
                ))}
              </select>
            </label>

            <div className="flex justify-end gap-2 pt-2 border-t border-slate-100 dark:border-slate-800">
              <button
                onClick={() => setShowSettingsModal(false)}
                className="px-3.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
              >
                取消
              </button>
              <button
                onClick={async () => {
                  await handleQuickSetting(settingsDraft);
                  setShowSettingsModal(false);
                  pushToast('✅ 已保存全自动生图设置', 'success');
                }}
                className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer"
              >
                保存设置
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Table Import Modal */}
      {showImportModal && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setShowImportModal(false)}>
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-2xl p-5 space-y-3 text-xs shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between text-sm font-bold">
              <span>📥 表格粘贴导入任务（目标：{selectedProject || '未分组任务'} · {stage === 'assets' ? '绿幕/资产库' : '剧情关键帧'}）</span>
              <button onClick={() => setShowImportModal(false)} className="cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="text-slate-500">支持从 Excel / Google 表格直接复制粘贴，列顺序：任务名称 [Tab] 描述词 [Tab] 尺寸(如9:16) [Tab] 参考图路径</p>
            <textarea
              value={importText}
              onChange={(e) => setImportText(e.target.value)}
              rows={10}
              placeholder="B1_C1_Hero	RAW photo studio full-body ...	16:9"
              className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono outline-none focus:border-blue-500"
            />
            <div className="flex items-center justify-between">
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={importReplace}
                  onChange={(e) => setImportReplace(e.target.checked)}
                  className="accent-rose-600"
                />
                替换同名现有占位
              </label>
              <div className="flex gap-2">
                <button
                  onClick={() => setShowImportModal(false)}
                  className="px-3.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  取消
                </button>
                <button
                  onClick={async () => {
                    try {
                      const res = await api.aiImportTable({
                        text: importText,
                        default_project_name: selectedProject || '未分组任务',
                        default_stage: stage,
                        replace_existing: importReplace,
                      });
                      setShowImportModal(false);
                      setImportText('');
                      await loadOverview();
                      if (selectedProject) await loadSlots(selectedProject, stage);
                      pushToast(`✅ 已导入 ${res.added_count} 条生图任务`, 'success');
                    } catch (e: any) {
                      pushToast(`导入失败: ${e.message}`, 'error');
                    }
                  }}
                  className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-semibold cursor-pointer"
                >
                  确认导入
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Edit Task Modal */}
      {editingTask && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setEditingTask(null)}>
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-xl p-5 space-y-3 text-xs shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between text-sm font-bold">
              <span>✏️ 编辑任务占位 #{editingTask.slot_label}</span>
              <button onClick={() => setEditingTask(null)} className="cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="text-slate-500">任务名称</span>
                <input
                  type="text"
                  value={editingTask.name}
                  onChange={(e) => setEditingTask({ ...editingTask, name: e.target.value })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
              </label>
              <label className="space-y-1">
                <span className="text-slate-500">画幅比例</span>
                <select
                  value={editingTask.size || ''}
                  onChange={(e) => setEditingTask({ ...editingTask, size: e.target.value })}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                >
                  {(overview?.constants.sizes || ['', '9:16', '16:9', '1:1', '3:4', '4:3']).map((s) => (
                    <option key={s} value={s}>
                      {s || '默认'}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label className="block space-y-1">
              <span className="text-slate-500">描述词 Prompt</span>
              <textarea
                rows={7}
                value={editingTask.prompt}
                onChange={(e) => setEditingTask({ ...editingTask, prompt: e.target.value })}
                className="w-full p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 outline-none focus:border-blue-500"
              />
            </label>
            {/* Reference Images CRUD */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="text-slate-500 font-medium">参考图 ({(editingTask.image_paths || []).length})</span>
                <button
                  onClick={async () => {
                    const files = await window.flowcueNative?.pickFiles?.({
                      title: '添加参考图',
                      multi: true,
                      filters: [{ name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp'] }],
                    });
                    if (!files?.length) return;
                    setEditingTask({ ...editingTask, image_paths: [...(editingTask.image_paths || []), ...files] });
                  }}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-blue-600 text-white text-[11px] cursor-pointer"
                >
                  <ImagePlus className="w-3 h-3" /> 添加
                </button>
              </div>
              <div className="space-y-1 max-h-28 overflow-y-auto">
                {(editingTask.image_paths || []).map((ip, idx) => (
                  <div key={`${ip}-${idx}`} className="flex items-center gap-1.5 px-2 py-1 rounded border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 text-[11px]">
                    <span className="truncate flex-1 font-mono" title={ip}>{ip.split(/[\\/]/).pop()}</span>
                    <button
                      disabled={idx === 0}
                      onClick={() => {
                        const arr = [...(editingTask.image_paths || [])];
                        [arr[idx - 1], arr[idx]] = [arr[idx], arr[idx - 1]];
                        setEditingTask({ ...editingTask, image_paths: arr });
                      }}
                      className="p-0.5 disabled:opacity-30 cursor-pointer"
                    >
                      <ArrowUp className="w-3 h-3" />
                    </button>
                    <button
                      disabled={idx === (editingTask.image_paths || []).length - 1}
                      onClick={() => {
                        const arr = [...(editingTask.image_paths || [])];
                        [arr[idx + 1], arr[idx]] = [arr[idx], arr[idx + 1]];
                        setEditingTask({ ...editingTask, image_paths: arr });
                      }}
                      className="p-0.5 disabled:opacity-30 cursor-pointer"
                    >
                      <ArrowDown className="w-3 h-3" />
                    </button>
                    <button
                      onClick={() => setEditingTask({ ...editingTask, image_paths: (editingTask.image_paths || []).filter((_, i) => i !== idx) })}
                      className="p-0.5 text-rose-500 cursor-pointer"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                ))}
              </div>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <button
                onClick={() => setEditingTask(null)}
                className="px-3.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
              >
                取消
              </button>
              <button
                onClick={async () => {
                  await api.aiUpdateTask(editingTask.id, {
                    name: editingTask.name,
                    size: editingTask.size,
                    prompt: editingTask.prompt,
                    images: editingTask.image_paths || [],
                  });
                  setEditingTask(null);
                  if (selectedProject) await loadSlots(selectedProject, stage);
                  pushToast('💾 已保存任务修改', 'success', 1600);
                }}
                className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer"
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Right-click Context Menu */}
      {ctxMenu && (
        <div className="fixed inset-0 z-50" onClick={() => setCtxMenu(null)}>
          <div
            style={{ top: Math.min(ctxMenu.y, window.innerHeight - 220), left: Math.min(ctxMenu.x, window.innerWidth - 190) }}
            onClick={(e) => e.stopPropagation()}
            className="fixed w-44 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-2xl py-1 text-xs"
          >
            <button
              onClick={async () => {
                const tid = ctxMenu.task.id;
                setCtxMenu(null);
                const ids = selectedTaskIds.has(tid) ? Array.from(selectedTaskIds) : [tid];
                const r = await api.aiRunSelected(ids, selectedProject, stage);
                if (!r.ok) pushToast(r.error || '执行失败', 'warn');
                else pushToast(`🚀 已派发 ${r.dispatched} 条选中任务`, 'success');
              }}
              className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              ▶ 仅执行选中任务
            </button>
            <button
              onClick={async () => {
                const tid = ctxMenu.task.id;
                setCtxMenu(null);
                await api.aiKeepPrimary(tid);
                if (selectedProject) await loadSlots(selectedProject, stage);
                pushToast('⭐ 已去重（仅留首图）', 'success');
              }}
              className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              ⭐ 去重（仅留首图）
            </button>
            <button
              onClick={async () => {
                const tid = ctxMenu.task.id;
                setCtxMenu(null);
                await api.aiReworkTasks([tid]);
                if (selectedProject) await loadSlots(selectedProject, stage);
                pushToast('🔧 已移入返修并重置待生成', 'success');
              }}
              className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              🔧 返修此占位
            </button>
            <button
              onClick={async () => {
                const t = ctxMenu.task;
                setCtxMenu(null);
                try {
                  await api.atlasCollectFromImage({
                    title: t.name,
                    summary: t.project_name,
                    prompt_blueprint: t.prompt,
                    image_paths: t.primary_file ? [t.primary_file] : [],
                  });
                  pushToast('📚 已收藏到创作图鉴！', 'success');
                } catch (e: any) {
                  pushToast(`收藏失败: ${e.message}`, 'error');
                }
              }}
              className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              📚 收藏到创作图鉴
            </button>
            <button
              onClick={() => { setEditingTask(ctxMenu.task); setCtxMenu(null); }}
              className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              ✏️ 编辑任务
            </button>
            <button
              onClick={async () => {
                const t = ctxMenu.task;
                setCtxMenu(null);
                if (!window.confirm(`确定删除占位「${t.name}」？`)) return;
                await api.aiDeleteTasks([t.id]);
                if (selectedProject) await loadSlots(selectedProject, stage);
                loadOverview();
              }}
              className="w-full text-left px-3 py-1.5 text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/50 cursor-pointer"
            >
              🗑️ 删除占位
            </button>
          </div>
        </div>
      )}

      {intakeModalTab && (
        <ProjectIntakeImportModal
          projectName={selectedProject}
          initialTab={intakeModalTab}
          onClose={() => setIntakeModalTab(null)}
          onChanged={() => { loadOverview(); if (selectedProject) loadSlots(selectedProject, stage); }}
        />
      )}

      {showAllocPreview && (
        <AllocationPreviewModal
          scope={runScope}
          projectName={selectedProject}
          stage={stage}
          checkedProjects={Array.from(checkedProjects)}
          onClose={() => setShowAllocPreview(false)}
          onConfirmStart={handleStartRun}
        />
      )}
    </div>
  );
};
