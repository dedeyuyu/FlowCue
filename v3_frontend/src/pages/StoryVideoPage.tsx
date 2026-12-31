import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Archive,
  ArrowLeft,
  ArrowRight,
  BookOpen,
  CalendarCheck,
  Clapperboard,
  ClipboardList,
  Cloud,
  Copy,
  Download,
  ExternalLink,
  FileCode2,
  Film,
  FolderOpen,
  ImagePlus,
  Images,
  Music,
  Play,
  Radio,
  RefreshCw,
  Repeat2,
  Save,
  Search,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Target,
  Trash2,
  Wrench,
  X,
  Zap,
} from 'lucide-react';
import { api, mediaStreamUrl, mediaThumbUrl } from '../lib/api';
import { coreWs } from '../lib/ws';
import type { StoryDetail, StoryOverview, StoryProjectSummary, StorySegmentItem } from '../lib/types';
import { useAppStore } from '../store/useAppStore';
import { StoryVideoStrategyModal } from '../components/story/StoryVideoStrategyModal';
import { StoryEditRulesModal } from '../components/story/StoryEditRulesModal';
import { StoryAssetReviewModal } from '../components/story/StoryAssetReviewModal';
import { StoryOutlineModal } from '../components/story/StoryOutlineModal';
import { MusePromptsModal } from '../components/story/MusePromptsModal';
import { StoryReviewPanel } from '../components/story/StoryReviewPanel';

type SubTab = 'segments' | 'dispatch' | 'review';
type ProjectFilter =
  | 'all'
  | 'in_progress'
  | 'rework'
  | 'ready'
  | 'merged'
  | 'approved'
  | 'reedit'
  | 'collected';

const PLATFORMS = [
  { id: 'muse', label: 'Muse (10-30s)' },
  { id: 'flow', label: 'Flow (4-15s)' },
  { id: 'dola', label: 'Dola (Seedance)' },
  { id: 'pixverse', label: 'PixVerse' },
  { id: 'colab_h3', label: 'Colab H3' },
  { id: 'runninghub', label: 'RunningHub' },
];

const FLOW_MODES = ['INGREDIENTS_TO_VIDEO', 'TEXT_TO_VIDEO', 'FRAMES_TO_VIDEO'];
const COLAB_MODES = ['R2VA_MULTI_REF', 'I2VA_START_FRAME', 'FLF2V', 'T2VA'];
const HOSTED_PLATFORMS = ['muse', 'flow', 'dola', 'pixverse', 'runninghub'] as const;

export const StoryVideoPage: React.FC = () => {
  const { pushToast, gateway } = useAppStore();

  const [overview, setOverview] = useState<StoryOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState('');
  const [projFilter, setProjFilter] = useState<ProjectFilter>('all');
  const [checkedDirs, setCheckedDirs] = useState<string[]>([]);
  const [activeDir, setActiveDir] = useState('');
  const [detail, setDetail] = useState<StoryDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [subTab, setSubTab] = useState<SubTab>('segments');

  // Modals
  const [showStrategy, setShowStrategy] = useState(false);
  const [showEditRules, setShowEditRules] = useState(false);
  const [showAssetReview, setShowAssetReview] = useState(false);
  const [showOutline, setShowOutline] = useState(false);
  const [showMusePrompts, setShowMusePrompts] = useState(false);

  // Segment editor state
  const [selectedSegName, setSelectedSegName] = useState('');
  const [draftPrompt, setDraftPrompt] = useState('');
  const [draftPlatform, setDraftPlatform] = useState('muse');
  const [draftDuration, setDraftDuration] = useState(10);
  const [draftMode, setDraftMode] = useState('');
  const [savingSeg, setSavingSeg] = useState(false);

  // Muse sheet & auto-poll state
  const [museSheetUrl, setMuseSheetUrl] = useState('');
  const [museDriveUrl, setMuseDriveUrl] = useState('');
  const [museSyncing, setMuseSyncing] = useState(false);
  const [museSyncResult, setMuseSyncResult] = useState<any>(null);
  const [autoPollMuse, setAutoPollMuse] = useState(false);

  // 5-Platform Rolling Pool state
  const [hostedSnapshot, setHostedSnapshot] = useState<Record<string, any> | null>(null);
  const [poolGroup, setPoolGroup] = useState('');
  const [poolProGroup, setPoolProGroup] = useState('');
  const [poolMaxParallel, setPoolMaxParallel] = useState(2);
  const [poolSingleWindow, setPoolSingleWindow] = useState(true);
  const [availableGroups, setAvailableGroups] = useState<string[]>([]);

  // Merge progress & preview modals
  const [editJob, setEditJob] = useState<Record<string, any> | null>(null);
  const [merging, setMerging] = useState(false);
  const [previewModal, setPreviewModal] = useState<{ title: string; path: string } | null>(null);
  const [zoomImg, setZoomImg] = useState<string | null>(null);

  const loadOverview = useCallback(async () => {
    setLoading(true);
    try {
      const ov = await api.storyOverview();
      setOverview(ov);
      if (ov.story_hosted) setHostedSnapshot(ov.story_hosted);
      if (ov.muse_sheet_url) setMuseSheetUrl((prev) => prev || ov.muse_sheet_url);
      if (!activeDir && ov.projects.length > 0) {
        const preferred = ov.projects.find((p) => p.segment_count > 0) || ov.projects[0];
        setActiveDir(preferred.project_dir);
      }
    } catch (e: any) {
      pushToast(`加载故事项目失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [activeDir, pushToast]);

  const loadDetail = useCallback(
    async (dir: string) => {
      if (!dir) {
        setDetail(null);
        return;
      }
      setLoadingDetail(true);
      try {
        const d = await api.storyDetail(dir);
        setDetail(d);
        if (d.latest_edit_job) setEditJob(d.latest_edit_job);
        if (d.segments.length > 0) {
          const cur = d.segments.find((s) => s.name === selectedSegName) || d.segments[0];
          setSelectedSegName(cur.name);
          setDraftPrompt(cur.prompt || '');
          setDraftPlatform(cur.platform || 'muse');
          setDraftDuration(cur.duration || 10);
          setDraftMode(cur.mode || '');
        } else {
          setSelectedSegName('');
          setDraftPrompt('');
          setDraftMode('');
        }
      } catch (e: any) {
        pushToast(`加载故事详情失败: ${e.message}`, 'error');
      } finally {
        setLoadingDetail(false);
      }
    },
    [pushToast, selectedSegName],
  );

  useEffect(() => {
    loadOverview();
    api.bmOverview().then((b) => setAvailableGroups((b.groups || []).map((g) => g.name))).catch(() => {});
  }, [loadOverview]);

  useEffect(() => {
    if (activeDir) loadDetail(activeDir);
  }, [activeDir]);

  // Real-time WS updates for story edit, hosted rolling pool, and MCP mutations
  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'story_edit_progress' && ev.data) {
        setEditJob(ev.data);
        if (ev.data.status === 'completed') {
          pushToast(ev.data.message || '故事成片合拼完成！', 'success');
          if (activeDir) loadDetail(activeDir);
          loadOverview();
        } else if (ev.data.status === 'failed') {
          pushToast(ev.data.message || '合拼失败', 'error');
        }
      } else if (ev.type === 'story_hosted_update' && ev.data) {
        setHostedSnapshot(ev.data);
        if (ev.data.refresh_needed) {
          if (activeDir) loadDetail(activeDir);
          loadOverview();
        }
      } else if (ev.type === 'mcp_event' && (ev.data?.event === 'story_changed' || ev.data?.event === 'refresh_all')) {
        loadOverview();
        if (activeDir) loadDetail(activeDir);
      }
    });
  }, [activeDir, loadDetail, loadOverview, pushToast]);

  const targetProjectDirs = useCallback(
    () => (checkedDirs.length > 0 ? checkedDirs : activeDir ? [activeDir] : []),
    [checkedDirs, activeDir],
  );

  // Silent 60s Muse auto-poll
  useEffect(() => {
    if (!autoPollMuse) return;
    const timer = setInterval(async () => {
      const dirs = targetProjectDirs();
      if (!dirs.length) return;
      try {
        const res = await api.storyMuseSync(dirs, museSheetUrl, true);
        setMuseSyncResult(res);
        if (res.downloaded > 0) {
          pushToast(`🔔 自动轮询下载完成 ${res.downloaded} 个 Muse 视频`, 'success');
          if (activeDir) loadDetail(activeDir);
          loadOverview();
        }
      } catch {
        // silent poll
      }
    }, 60000);
    return () => clearInterval(timer);
  }, [autoPollMuse, targetProjectDirs, museSheetUrl, activeDir, loadDetail, loadOverview, pushToast]);

  const matchesFilter = (p: StoryProjectSummary, f: ProjectFilter) => {
    const allDone = Boolean(p.is_all_done) || (p.segment_count > 0 && p.completed_count >= p.segment_count);
    if (f === 'all') return true;
    if (f === 'in_progress') return !allDone && !p.has_merged;
    if (f === 'rework') return (p.rework_count || 0) > 0 || (p.blocked_count || 0) > 0;
    if (f === 'ready') return allDone && !p.has_merged;
    if (f === 'merged') return p.has_merged;
    if (f === 'approved') return p.final_review_status === 'approved';
    if (f === 'reedit') return p.final_review_status === 'reedit';
    if (f === 'collected') return Boolean(p.collected_date || p.collected_dest);
    return true;
  };

  const filterCounts = useMemo(() => {
    const list = overview?.projects || [];
    const keys: ProjectFilter[] = ['all', 'in_progress', 'rework', 'ready', 'merged', 'approved', 'reedit', 'collected'];
    const out: Record<ProjectFilter, number> = {
      all: 0, in_progress: 0, rework: 0, ready: 0, merged: 0, approved: 0, reedit: 0, collected: 0,
    };
    for (const k of keys) out[k] = list.filter((p) => matchesFilter(p, k)).length;
    return out;
  }, [overview]);

  const filteredProjects = useMemo(() => {
    const q = search.trim().toLowerCase();
    return (overview?.projects || []).filter((p) => {
      if (!matchesFilter(p, projFilter)) return false;
      if (!q) return true;
      return p.name.toLowerCase().includes(q) || p.outline.toLowerCase().includes(q);
    });
  }, [overview, search, projFilter]);

  const selectedSeg: StorySegmentItem | null = useMemo(() => {
    if (!detail) return null;
    return detail.segments.find((s) => s.name === selectedSegName) || detail.segments[0] || null;
  }, [detail, selectedSegName]);

  const targetProjectNames = useMemo(() => {
    const dirs = targetProjectDirs();
    const map = new Map((overview?.projects || []).map((p) => [p.project_dir, p.name]));
    return dirs.map((d) => map.get(d) || d.split(/[\\/]/).pop() || d);
  }, [targetProjectDirs, overview]);

  const handleSelectSeg = (seg: StorySegmentItem) => {
    setSelectedSegName(seg.name);
    setDraftPrompt(seg.prompt || '');
    setDraftPlatform(seg.platform || 'muse');
    setDraftDuration(seg.duration || 10);
    setDraftMode(seg.mode || '');
  };

  const toggleCheck = (dir: string) => {
    setCheckedDirs((prev) => (prev.includes(dir) ? prev.filter((x) => x !== dir) : [...prev, dir]));
  };

  const handlePickRoot = async () => {
    try {
      const picked = window.flowcueNative?.pickFolder
        ? await window.flowcueNative.pickFolder({ title: '选择故事视频根目录', defaultPath: overview?.story_root_dir })
        : [];
      const dir = picked?.[0] || window.prompt('请输入故事视频根目录路径:', overview?.story_root_dir || '') || '';
      if (!dir.trim()) return;
      await api.storySetRoot(dir.trim());
      pushToast('已切换故事视频根目录', 'success');
      setActiveDir('');
      await loadOverview();
    } catch (e: any) {
      pushToast(`切换目录失败: ${e.message}`, 'error');
    }
  };

  const handleSaveSegment = async (applyAll = false, clearBlock = false) => {
    if (!detail || !selectedSeg) return;
    setSavingSeg(true);
    try {
      await api.storySaveSegment({
        project_dir: detail.project_dir,
        segment_dir: selectedSeg.dir,
        segment_name: selectedSeg.name,
        prompt: applyAll ? undefined : draftPrompt,
        platform: draftPlatform,
        duration: draftDuration,
        mode: draftMode || undefined,
        apply_all: applyAll,
      });
      if (clearBlock) {
        await api.storyClearBlocked({
          project_dir: detail.project_dir,
          segment_dir: selectedSeg.dir,
          segment_name: selectedSeg.name,
          prompt: draftPrompt,
        });
      }
      pushToast(
        clearBlock
          ? '已保存提示词并解除 [平台限制]！'
          : applyAll
            ? `已将全项目分镜切换为 ${draftPlatform} (${draftDuration}s)`
            : '分镜提示词与平台已保存',
        'success',
      );
      await loadDetail(detail.project_dir);
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    } finally {
      setSavingSeg(false);
    }
  };

  const handleQuick10s = async (applyAll = false) => {
    if (!detail || (!applyAll && !selectedSeg)) return;
    try {
      const r = await api.storyQuick10s(detail.project_dir, applyAll ? '' : selectedSeg?.name || '', applyAll, 10);
      pushToast(`⚡ 已快速设为 10s（更新 ${r.updated} 段）`, 'success');
      await loadDetail(detail.project_dir);
    } catch (e: any) {
      pushToast(`操作失败: ${e.message}`, 'error');
    }
  };

  const handleDeleteRerun = async (seg: StorySegmentItem) => {
    if (!detail) return;
    if (!window.confirm(`确定将 ${seg.name} 的当前视频归档至 返修/ 并准备重跑吗？`)) return;
    try {
      const r = await api.storyDeleteRerun({
        project_dir: detail.project_dir,
        segment_name: seg.name,
        video_path: seg.video_path,
        rerun_platform: seg.platform || '',
      });
      pushToast(r.archived_path ? `已归档并触发重跑 (${seg.platform})` : `已清空待重跑 (${seg.name})`, 'success');
      await loadDetail(detail.project_dir);
      await loadOverview();
    } catch (e: any) {
      pushToast(`删重跑失败: ${e.message}`, 'error');
    }
  };

  const handleCopyJson = async (singleSeg: boolean) => {
    if (!detail) return;
    try {
      const r = await api.storyCopyJson(detail.project_dir, singleSeg ? selectedSeg?.name || '' : '', draftPlatform);
      await navigator.clipboard.writeText(JSON.stringify(r.payload, null, 2));
      pushToast(singleSeg ? '📋 已复制单段任务 JSON' : `📋 已复制整项目 (${draftPlatform}) JSON`, 'success');
    } catch (e: any) {
      pushToast(`复制 JSON 失败: ${e.message}`, 'error');
    }
  };

  const handleColabDispatch = async () => {
    const dirs = targetProjectDirs();
    if (!dirs.length) return pushToast('请先选择或勾选至少一个故事项目', 'warn');
    try {
      const r = await api.storyColabDispatch(dirs, true);
      pushToast(
        r.dispatched > 0
          ? `☁️ 已向 Colab H3 派发 ${r.dispatched} 个任务`
          : `已生成 ${r.task_count} 个 Colab 任务（当前在线 Colab: ${r.online_colab}）`,
        r.dispatched > 0 ? 'success' : 'info',
      );
    } catch (e: any) {
      pushToast(`派发 Colab H3 失败: ${e.message}`, 'error');
    }
  };

  // Ref-image CRUD
  const handleRefAdd = async () => {
    if (!selectedSeg) return;
    const files = await window.flowcueNative?.pickFiles?.({
      title: '添加参考图 (@imageN)',
      filters: [{ name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp'] }],
    });
    if (!files?.length) return;
    try {
      await api.storyRefAdd(selectedSeg.dir, files);
      pushToast(`已添加 ${files.length} 张参考图`, 'success');
      if (detail) await loadDetail(detail.project_dir);
    } catch (e: any) {
      pushToast(`添加参考图失败: ${e.message}`, 'error');
    }
  };

  const handleRefReplace = async (oldPath: string) => {
    if (!selectedSeg) return;
    const files = await window.flowcueNative?.pickFiles?.({
      title: '选择替换图片（原图自动备份至 返修/）',
      filters: [{ name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp'] }],
    });
    if (!files?.[0]) return;
    try {
      await api.storyRefReplace(selectedSeg.dir, oldPath, files[0]);
      pushToast('已替换参考图（旧图已备份至 返修/）', 'success');
      if (detail) await loadDetail(detail.project_dir);
    } catch (e: any) {
      pushToast(`替换失败: ${e.message}`, 'error');
    }
  };

  const handleRefMove = async (imgPath: string, delta: number) => {
    if (!selectedSeg) return;
    try {
      await api.storyRefMove(selectedSeg.dir, imgPath, delta);
      if (detail) await loadDetail(detail.project_dir);
    } catch (e: any) {
      pushToast(`调整顺序失败: ${e.message}`, 'error');
    }
  };

  const handleRefRemove = async (imgPath: string) => {
    if (!selectedSeg) return;
    if (!window.confirm('确认移出该参考图并自动重排 @imageN 编号吗？')) return;
    try {
      await api.storyRefRemove(selectedSeg.dir, imgPath);
      pushToast('已移出参考图并重排编号', 'success');
      if (detail) await loadDetail(detail.project_dir);
    } catch (e: any) {
      pushToast(`移出失败: ${e.message}`, 'error');
    }
  };

  // Multi-engine & rolling pool actions
  const handleDispatch = async (platform: string) => {
    const dirs = targetProjectDirs();
    if (!dirs.length) return pushToast('请先选择或勾选至少一个故事项目', 'warn');
    try {
      const res = await api.storyDispatch(dirs, platform);
      if (!res.ok) pushToast(res.error || '派单失败', 'warn');
      else pushToast(res.message || `已向 ${res.clients_used} 台 ${platform.toUpperCase()} 派发 ${res.dispatched} 个分镜`, 'success');
    } catch (e: any) {
      pushToast(`派单失败: ${e.message}`, 'error');
    }
  };

  const handleStartPool = async (platform: string) => {
    const dirs = targetProjectDirs();
    if (!dirs.length) return pushToast('请先勾选至少一个故事项目', 'warn');
    try {
      const r = await api.storyHostedStartPool({
        platform,
        project_dirs: dirs,
        group: poolGroup,
        pro_group: platform === 'flow' ? poolProGroup : '',
        max_parallel: poolMaxParallel,
        single_window: poolSingleWindow,
      });
      if (!r.ok) pushToast(r.error || '启动滚动池失败', 'warn');
      else pushToast(`🚀 已启动 ${platform.toUpperCase()} 滚动托管池 (${r.task_count ?? 0} 任务 / ${r.batch_count ?? 0} 批)`, 'success');
      const st = await api.storyHostedStatus();
      setHostedSnapshot(st);
    } catch (e: any) {
      pushToast(`启动失败: ${e.message}`, 'error');
    }
  };

  const handleStopPool = async (platform: string) => {
    try {
      await api.storyHostedStopPool(platform);
      pushToast(`已停止 ${platform.toUpperCase()} 滚动池`, 'info');
      setHostedSnapshot(await api.storyHostedStatus());
    } catch (e: any) {
      pushToast(`停止失败: ${e.message}`, 'error');
    }
  };

  const handleToggleRhCruise = async () => {
    const cur = Boolean(hostedSnapshot?.rh_cruise_running);
    try {
      const r = await api.storyHostedRhCruise(!cur);
      pushToast(r.running ? '🛰️ 已开启 RunningHub 防休眠巡航' : '已关闭 RunningHub 防休眠巡航', 'info');
      setHostedSnapshot(await api.storyHostedStatus());
    } catch (e: any) {
      pushToast(`巡航切换失败: ${e.message}`, 'error');
    }
  };

  const handleMuseSync = async (autoDownload: boolean) => {
    const dirs = targetProjectDirs();
    if (!dirs.length) return pushToast('请先勾选故事项目', 'warn');
    setMuseSyncing(true);
    try {
      const res = await api.storyMuseSync(dirs, museSheetUrl, autoDownload);
      setMuseSyncResult(res);
      pushToast(`已拉取表格 ${res.rows_fetched} 行${autoDownload ? `，下载完成 ${res.downloaded} 个视频` : ''}`, 'success');
      if (autoDownload && activeDir) {
        await loadDetail(activeDir);
        await loadOverview();
      }
    } catch (e: any) {
      pushToast(`同步 Muse 表格失败: ${e.message}`, 'error');
    } finally {
      setMuseSyncing(false);
    }
  };

  const handleMerge = async () => {
    if (!detail) return pushToast('请先选择一个故事项目', 'warn');
    setMerging(true);
    try {
      const res = await api.storyMerge(detail.project_dir);
      setEditJob(res.job);
      pushToast(`已启动 GPU 极速合拼 (${res.job?.encoder || 'FFmpeg'})`, 'info');
    } catch (e: any) {
      pushToast(`合拼失败: ${e.message}`, 'error');
    } finally {
      setMerging(false);
    }
  };

  const handleAiStage = async (stage: string, label: string, force = false) => {
    const dirs = targetProjectDirs();
    if (!dirs.length) return pushToast('请先选择或勾选至少一个故事项目', 'warn');
    try {
      const res = await api.storyAiStage(stage, dirs, { force });
      if (res.rework_blocked && !force) {
        const ok = window.confirm(
          `检测到尚有 ${res.rework_count || '若干'} 个分镜处于「需返修」状态！是否仍要强制提交 ${label}？`,
        );
        if (ok) return handleAiStage(stage, label, true);
        return;
      }
      if (!res.ok) pushToast(res.error || `提交 ${label} 失败`, 'warn');
      else pushToast(`已加入 AI 队列 (${label} · ${res.queued ?? 0} 个故事)`, 'success');
    } catch (e: any) {
      pushToast(`提交 AI 任务失败: ${e.message}`, 'error');
    }
  };

  const handleCollectByDate = async () => {
    const dirs = targetProjectDirs();
    if (!dirs.length) return pushToast('请先勾选需要按日期归位的故事项目', 'warn');
    try {
      const r = await api.storyCollectByDate(dirs);
      pushToast(`📦 已按日期归位 ${r.moved_count ?? 0} 个成片（跳过 ${r.skipped_count ?? 0}）`, 'success');
      await loadOverview();
      if (activeDir) await loadDetail(activeDir);
    } catch (e: any) {
      pushToast(`按日期归位失败: ${e.message}`, 'error');
    }
  };

  const handleArchiveCompleted = async () => {
    const dirs = targetProjectDirs();
    if (!dirs.length) return pushToast('请先勾选要归档至 已完成/ 的故事项目', 'warn');
    if (!window.confirm(`确定将选中的 ${dirs.length} 个故事项目移动至「已完成/」归档目录吗？`)) return;
    try {
      const r = await api.storyArchiveCompleted(dirs);
      pushToast(`📦 已归档 ${r.moved_count} 个项目至 已完成/`, r.errors?.length ? 'warn' : 'success');
      setCheckedDirs([]);
      setActiveDir('');
      await loadOverview();
    } catch (e: any) {
      pushToast(`归档失败: ${e.message}`, 'error');
    }
  };

  const handleAdoptDownloads = async () => {
    const dirs = targetProjectDirs();
    if (!dirs.length) return pushToast('请先选择或勾选故事项目', 'warn');
    try {
      const r = await api.storyAdoptDownloads(dirs);
      pushToast(`🔍 已回收匹配下载视频 ${r.adopted_count ?? 0} 个`, 'success');
      await loadOverview();
      if (activeDir) await loadDetail(activeDir);
    } catch (e: any) {
      pushToast(`回收下载视频失败: ${e.message}`, 'error');
    }
  };

  const byPlat = gateway.by_platform || overview?.online_by_platform || {};
  const hostedPlats = hostedSnapshot?.platforms || {};
  const activeFlowModeList = draftPlatform === 'colab_h3' ? COLAB_MODES : FLOW_MODES;

  return (
    <div className="h-full flex flex-col overflow-hidden bg-slate-50 dark:bg-slate-950">
      {/* Top Toolbar */}
      <div className="shrink-0 px-3 py-2 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-1.5 text-xs">
        <div className="flex items-center gap-1.5 mr-1">
          <Clapperboard className="w-4 h-4 text-indigo-600" />
          <h1 className="text-sm font-bold">故事视频</h1>
          <span className="text-[11px] px-1.5 py-0.5 rounded-full bg-indigo-50 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300">
            {overview?.projects.length || 0}
          </span>
        </div>

        <button onClick={loadOverview} disabled={loading} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> 刷新
        </button>
        <button onClick={handlePickRoot} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer" title={overview?.story_root_dir || ''}>
          <FolderOpen className="w-3.5 h-3.5 text-amber-500" /> 根目录
        </button>

        <div className="h-4 w-px bg-slate-200 dark:bg-slate-700" />

        <button onClick={() => setShowOutline(true)} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
          <BookOpen className="w-3.5 h-3.5 text-indigo-500" /> 大纲/导入
        </button>
        <button onClick={() => targetProjectDirs().length ? setShowStrategy(true) : pushToast('请先选择故事项目', 'warn')} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-violet-600 hover:bg-violet-700 text-white cursor-pointer">
          <Target className="w-3.5 h-3.5" /> 策略编排
        </button>
        <button onClick={() => detail ? setShowAssetReview(true) : pushToast('请先选择故事项目', 'warn')} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
          <Images className="w-3.5 h-3.5 text-teal-600" /> 全资产审核
        </button>
        <button onClick={() => setShowEditRules(true)} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
          <ClipboardList className="w-3.5 h-3.5 text-slate-600 dark:text-slate-300" /> 剪辑规则
        </button>

        <div className="h-4 w-px bg-slate-200 dark:bg-slate-700" />

        <button onClick={() => handleAiStage('rework_story_videos', 'AI返修分镜')} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-white cursor-pointer">
          <Wrench className="w-3.5 h-3.5" /> AI 返修
        </button>
        <button onClick={() => handleAiStage('muse_compliance_rework', 'Muse合规改词')} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white cursor-pointer">
          <ShieldAlert className="w-3.5 h-3.5" /> 合规改词
        </button>
        <button onClick={() => handleAiStage('plan_story_bgm', 'AI策划配乐')} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
          <Music className="w-3.5 h-3.5 text-pink-500" /> AI 配乐
        </button>
        <button onClick={() => handleAiStage('edit_and_merge_video', 'AI剪辑合拼')} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer">
          <Sparkles className="w-3.5 h-3.5" /> AI 剪辑合拼
        </button>

        <div className="ml-auto flex items-center gap-1.5">
          <button onClick={handleAdoptDownloads} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-emerald-300 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-50 dark:hover:bg-emerald-950/40 cursor-pointer" title="扫描下载目录回收匹配视频">
            <Download className="w-3.5 h-3.5" /> 回收下载
          </button>
          <button onClick={handleCollectByDate} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-blue-300 text-blue-700 dark:text-blue-300 hover:bg-blue-50 dark:hover:bg-blue-950/40 cursor-pointer" title="按日期归位成片（零重复拷贝）">
            <CalendarCheck className="w-3.5 h-3.5" /> 按日期归位
          </button>
          <button onClick={handleArchiveCompleted} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
            <Archive className="w-3.5 h-3.5" /> 归档已完成
          </button>
          <button onClick={handleMerge} disabled={merging || !detail} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-900 dark:bg-emerald-600 hover:opacity-90 text-white font-semibold cursor-pointer disabled:opacity-50">
            <Film className="w-3.5 h-3.5" /> {merging ? '合拼中...' : '直拼成片'}
          </button>
        </div>
      </div>

      {/* Live Merge Progress Banner */}
      {editJob && (editJob.status === 'running' || editJob.status === 'queued') && (
        <div className="shrink-0 px-4 py-1.5 bg-indigo-50 dark:bg-indigo-950/60 border-b border-indigo-200 dark:border-indigo-900 flex items-center gap-3 text-xs">
          <span className="font-semibold text-indigo-700 dark:text-indigo-300">⚡ GPU 极速合拼 ({editJob.encoder || 'FFmpeg'})</span>
          <div className="flex-1 h-2 bg-indigo-200 dark:bg-indigo-900 rounded-full overflow-hidden">
            <div className="h-full bg-indigo-600 transition-all" style={{ width: `${Math.min(100, Number(editJob.progress || 5))}%` }} />
          </div>
          <span className="text-indigo-700 dark:text-indigo-200 truncate max-w-md">{editJob.message}</span>
        </div>
      )}

      {/* Main Split View */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Left Project List with 8-State Filter Pills */}
        <div className="w-72 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col">
          <div className="p-2.5 border-b border-slate-100 dark:border-slate-800 space-y-2">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2" />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="筛选故事项目..."
                className="w-full pl-8 pr-2.5 py-1 text-xs rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
            </div>

            {/* 8-State Filter Pills */}
            <div className="flex flex-wrap gap-1">
              {(
                [
                  ['all', '全部'],
                  ['in_progress', '进行中'],
                  ['rework', '待返修'],
                  ['ready', '素材已齐'],
                  ['merged', '已合拼'],
                  ['approved', '成品过关'],
                  ['reedit', '待重剪'],
                  ['collected', '已归集'],
                ] as [ProjectFilter, string][]
              ).map(([id, label]) => (
                <button
                  key={id}
                  onClick={() => setProjFilter(id)}
                  className={`px-1.5 py-0.5 rounded text-[10px] font-medium border cursor-pointer ${
                    projFilter === id
                      ? 'bg-indigo-600 text-white border-indigo-600'
                      : 'bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300'
                  }`}
                >
                  {label} {filterCounts[id] > 0 ? filterCounts[id] : ''}
                </button>
              ))}
            </div>

            <div className="flex items-center justify-between text-[11px] text-slate-500">
              <span>已勾选 {checkedDirs.length} / {filteredProjects.length}</span>
              <div className="flex gap-2">
                <button onClick={() => setCheckedDirs(filteredProjects.map((p) => p.project_dir))} className="text-blue-600 hover:underline cursor-pointer">全选</button>
                <button onClick={() => setCheckedDirs([])} className="text-slate-400 hover:underline cursor-pointer">清空</button>
              </div>
            </div>
          </div>

          <div className="flex-1 overflow-y-auto p-1.5 space-y-1">
            {filteredProjects.map((p) => {
              const active = p.project_dir === activeDir;
              const checked = checkedDirs.includes(p.project_dir);
              const allDone = Boolean(p.is_all_done) || (p.segment_count > 0 && p.completed_count >= p.segment_count);
              return (
                <div
                  key={p.project_dir}
                  onClick={() => setActiveDir(p.project_dir)}
                  className={`p-2 rounded-lg border cursor-pointer transition-colors ${
                    active
                      ? 'bg-indigo-50/90 border-indigo-300 dark:bg-indigo-950/60 dark:border-indigo-700'
                      : 'border-transparent hover:bg-slate-100 dark:hover:bg-slate-800/70'
                  }`}
                >
                  <div className="flex items-start gap-2">
                    <input
                      type="checkbox"
                      checked={checked}
                      onClick={(e) => e.stopPropagation()}
                      onChange={() => toggleCheck(p.project_dir)}
                      className="mt-0.5 rounded border-slate-300"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-semibold truncate" title={p.name}>{p.name}</div>
                      <div className="mt-1 flex items-center gap-1 flex-wrap text-[10px]">
                        <span className={`px-1.5 py-0.5 rounded font-medium ${allDone ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300' : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'}`}>
                          {p.completed_count}/{p.segment_count}
                        </span>
                        {(p.rework_count || 0) > 0 && (
                          <span className="px-1 py-0.5 rounded bg-rose-100 text-rose-700 font-semibold">返修{p.rework_count}</span>
                        )}
                        {(p.blocked_count || 0) > 0 && (
                          <span className="px-1 py-0.5 rounded bg-rose-600 text-white font-semibold">限{p.blocked_count}</span>
                        )}
                        {p.has_merged && (
                          <span className="px-1 py-0.5 rounded bg-blue-100 text-blue-700 dark:bg-blue-950 dark:text-blue-300">合拼</span>
                        )}
                        {p.final_review_status === 'approved' && (
                          <span className="px-1 py-0.5 rounded bg-emerald-600 text-white">过关</span>
                        )}
                        {p.final_review_status === 'reedit' && (
                          <span className="px-1 py-0.5 rounded bg-amber-500 text-white">重剪</span>
                        )}
                        {p.collected_date && (
                          <span className="px-1 py-0.5 rounded bg-teal-100 text-teal-700">归:{p.collected_date}</span>
                        )}
                        {p.has_song_lead && (
                          <span className="px-1 py-0.5 rounded bg-pink-100 text-pink-700">🎤</span>
                        )}
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}
            {filteredProjects.length === 0 && (
              <div className="p-6 text-center text-xs text-slate-400">当前筛选下无故事项目</div>
            )}
          </div>
        </div>

        {/* Right Detail Area */}
        <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
          <div className="shrink-0 px-4 pt-2 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
            <div className="flex items-center gap-1">
              {[
                { id: 'segments' as SubTab, label: '📝 分镜与提示词' },
                { id: 'dispatch' as SubTab, label: '🚀 多引擎托管与 Muse 表格' },
                { id: 'review' as SubTab, label: '👁️ 60fps 审片与成品验收' },
              ].map((t) => (
                <button
                  key={t.id}
                  onClick={() => setSubTab(t.id)}
                  className={`px-3 py-2 text-xs font-semibold border-b-2 transition-colors cursor-pointer ${
                    subTab === t.id
                      ? 'border-indigo-600 text-indigo-600 dark:text-indigo-400'
                      : 'border-transparent text-slate-500 hover:text-slate-800 dark:hover:text-slate-200'
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </div>
            {detail && (
              <div className="flex items-center gap-2 pb-1.5 text-xs text-slate-500">
                <span className="font-semibold text-slate-700 dark:text-slate-200 truncate max-w-xs">{detail.name}</span>
                <button
                  onClick={() => window.flowcueNative?.revealPath?.(detail.project_dir) || api.qrReveal(detail.project_dir)}
                  className="p-1 rounded hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                  title="打开项目文件夹"
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                </button>
              </div>
            )}
          </div>

          {!detail ? (
            <div className="flex-1 flex items-center justify-center text-sm text-slate-400">
              {loadingDetail ? '加载故事项目中...' : '请在左侧选择一个故事项目'}
            </div>
          ) : subTab === 'segments' ? (
            /* Sub-tab 1: Segments & Prompt Editor with Ref-Image CRUD */
            <div className="flex-1 min-h-0 flex overflow-hidden">
              <div className="w-76 shrink-0 border-r border-slate-200 dark:border-slate-800 overflow-y-auto p-2 space-y-1.5 bg-slate-50/70 dark:bg-slate-950/60">
                {detail.segments.map((s) => {
                  const active = selectedSeg?.name === s.name;
                  return (
                    <div
                      key={s.name}
                      onClick={() => handleSelectSeg(s)}
                      className={`p-2.5 rounded-xl border cursor-pointer transition-all ${
                        active
                          ? 'bg-white dark:bg-slate-900 border-indigo-400 shadow-xs'
                          : 'bg-white/70 dark:bg-slate-900/50 border-slate-200/70 dark:border-slate-800 hover:border-slate-300'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-bold truncate">#{String(s.index + 1).padStart(2, '0')} {s.clean_stem || s.name}</span>
                        <span className={`text-[10px] px-1.5 py-0.5 rounded font-medium ${s.completed ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300' : 'bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300'}`}>
                          {s.completed ? '已成片' : '待生成'}
                        </span>
                      </div>
                      <div className="mt-1 flex items-center gap-1 text-[10px] text-slate-500 flex-wrap">
                        <span className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800">{s.platform}</span>
                        <span>{s.duration}s</span>
                        <span>· {s.images.length} 图</span>
                        {s.is_platform_blocked && (
                          <span className="px-1 py-0.5 rounded bg-rose-600 text-white font-semibold">[限制x{s.platform_block_count || 1}]</span>
                        )}
                        {s.muse_safety_hits.length > 0 && (
                          <span className="px-1 py-0.5 rounded bg-rose-100 text-rose-700 font-semibold">⚠Muse {s.muse_safety_hits.length}</span>
                        )}
                        {s.dola_sensitive_hits.length > 0 && (
                          <span className="px-1 py-0.5 rounded bg-orange-100 text-orange-700 font-semibold">⚠Dola {s.dola_sensitive_hits.length}</span>
                        )}
                      </div>
                    </div>
                  );
                })}
                {detail.segments.length === 0 && (
                  <div className="p-6 text-center text-xs text-slate-400">该项目尚未生成分镜，点击上方「策略编排」提交 AI 编排</div>
                )}
              </div>

              <div className="flex-1 min-w-0 overflow-y-auto p-4 space-y-3">
                {selectedSeg ? (
                  <>
                    <div className="flex flex-wrap items-center justify-between gap-2 bg-white dark:bg-slate-900 p-3 rounded-xl border border-slate-200 dark:border-slate-800 text-xs">
                      <div className="min-w-0">
                        <div className="text-sm font-bold flex items-center gap-2">
                          <span>{selectedSeg.name}</span>
                          {selectedSeg.is_platform_blocked && (
                            <span className="px-1.5 py-0.5 rounded bg-rose-600 text-white text-[10px]">[平台限制 x{selectedSeg.platform_block_count || 1}]</span>
                          )}
                        </div>
                        {selectedSeg.readme && <div className="text-[11px] text-slate-500 mt-0.5">{selectedSeg.readme}</div>}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <select
                          value={draftPlatform}
                          onChange={(e) => setDraftPlatform(e.target.value)}
                          className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                        >
                          {PLATFORMS.map((pl) => <option key={pl.id} value={pl.id}>{pl.label}</option>)}
                        </select>
                        {(draftPlatform === 'flow' || draftPlatform === 'colab_h3') && (
                          <select
                            value={draftMode}
                            onChange={(e) => setDraftMode(e.target.value)}
                            className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                          >
                            <option value="">默认模式</option>
                            {activeFlowModeList.map((m) => <option key={m} value={m}>{m}</option>)}
                          </select>
                        )}
                        <input
                          type="number"
                          min={3}
                          max={30}
                          value={draftDuration}
                          onChange={(e) => setDraftDuration(Number(e.target.value) || 10)}
                          className="w-14 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center"
                        />
                        <span className="text-slate-400">s</span>
                        <button onClick={() => handleQuick10s(false)} className="inline-flex items-center gap-0.5 px-2 py-1 rounded-lg bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300 font-semibold cursor-pointer" title="快速设为 10 秒">
                          <Zap className="w-3 h-3" /> 10s
                        </button>
                        <button onClick={() => handleSaveSegment(false, false)} disabled={savingSeg} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer">
                          <Save className="w-3.5 h-3.5" /> 保存
                        </button>
                        {selectedSeg.is_platform_blocked && (
                          <button onClick={() => handleSaveSegment(false, true)} disabled={savingSeg} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-teal-600 hover:bg-teal-700 text-white font-semibold cursor-pointer">
                            <ShieldCheck className="w-3.5 h-3.5" /> 保存并解除受限
                          </button>
                        )}
                        <button onClick={() => handleSaveSegment(true, false)} disabled={savingSeg} className="px-2 py-1 rounded-lg border border-indigo-300 text-indigo-600 hover:bg-indigo-50 dark:hover:bg-indigo-950 cursor-pointer">
                          应用全项目
                        </button>
                      </div>
                    </div>

                    {/* Reference Images Strip with CRUD */}
                    <div className="bg-white dark:bg-slate-900 p-3 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-slate-600 dark:text-slate-300">
                          参考图顺序 (@image1 ~ @image{selectedSeg.images.length})
                        </span>
                        <div className="flex items-center gap-1.5">
                          <button onClick={handleRefAdd} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-medium cursor-pointer">
                            <ImagePlus className="w-3.5 h-3.5" /> 添加参考图
                          </button>
                          <button onClick={() => handleCopyJson(true)} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                            <Copy className="w-3 h-3" /> 复制单段JSON
                          </button>
                          <button onClick={() => handleCopyJson(false)} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                            <Copy className="w-3 h-3" /> 复制整项目JSON
                          </button>
                          <button onClick={handleColabDispatch} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-violet-300 text-violet-700 dark:text-violet-300 cursor-pointer">
                            <Cloud className="w-3.5 h-3.5" /> 派发 Colab H3
                          </button>
                          <button onClick={() => handleDeleteRerun(selectedSeg)} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-rose-50 text-rose-700 border border-rose-200 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-900 cursor-pointer">
                            <Trash2 className="w-3 h-3" /> 删重跑
                          </button>
                        </div>
                      </div>
                      {selectedSeg.images.length > 0 ? (
                        <div className="flex gap-2.5 overflow-x-auto pb-1">
                          {selectedSeg.images.map((imgPath, idx) => (
                            <div
                              key={imgPath}
                              className="shrink-0 w-28 rounded-lg border border-slate-200 dark:border-slate-700 overflow-hidden bg-slate-100 dark:bg-slate-800 flex flex-col"
                            >
                              <div className="text-[10px] font-semibold text-center py-0.5 bg-slate-900/85 text-white">
                                @image{idx + 1}
                              </div>
                              <img
                                src={mediaThumbUrl(imgPath, undefined, 240)}
                                alt=""
                                loading="lazy"
                                onClick={() => setZoomImg(imgPath)}
                                className="w-28 h-24 object-cover cursor-zoom-in"
                              />
                              <div className="grid grid-cols-4 divide-x divide-slate-200 dark:divide-slate-700 border-t border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-[10px]">
                                <button onClick={() => handleRefMove(imgPath, -1)} disabled={idx === 0} title="左移" className="py-1 flex justify-center hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-30 cursor-pointer">
                                  <ArrowLeft className="w-3 h-3" />
                                </button>
                                <button onClick={() => handleRefMove(imgPath, 1)} disabled={idx === selectedSeg.images.length - 1} title="右移" className="py-1 flex justify-center hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-30 cursor-pointer">
                                  <ArrowRight className="w-3 h-3" />
                                </button>
                                <button onClick={() => handleRefReplace(imgPath)} title="替换（原图备份返修/）" className="py-1 flex justify-center hover:bg-blue-50 text-blue-600 cursor-pointer">
                                  <Repeat2 className="w-3 h-3" />
                                </button>
                                <button onClick={() => handleRefRemove(imgPath)} title="移出并重排" className="py-1 flex justify-center hover:bg-rose-50 text-rose-600 cursor-pointer">
                                  <Trash2 className="w-3 h-3" />
                                </button>
                              </div>
                            </div>
                          ))}
                        </div>
                      ) : (
                        <div className="py-4 text-center text-slate-400">暂无参考图，可点击右上角「添加参考图」</div>
                      )}
                    </div>

                    {/* Prompt Textarea */}
                    <div className="bg-white dark:bg-slate-900 p-3 rounded-xl border border-slate-200 dark:border-slate-800 flex flex-col gap-2">
                      <div className="flex items-center justify-between text-xs">
                        <span className="font-semibold text-slate-600 dark:text-slate-300">分镜视频提示词</span>
                        <span className="text-[11px] text-slate-400">{draftPrompt.length} 字符</span>
                      </div>
                      <textarea
                        rows={11}
                        value={draftPrompt}
                        onChange={(e) => setDraftPrompt(e.target.value)}
                        className="w-full p-3 text-xs leading-relaxed font-mono rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 focus:outline-none focus:ring-2 focus:ring-indigo-500"
                      />
                    </div>
                  </>
                ) : (
                  <div className="text-center text-xs text-slate-400 py-12">请选择左侧分镜查看提示词与参考图</div>
                )}
              </div>
            </div>
          ) : subTab === 'dispatch' ? (
            /* Sub-tab 2: 5-Platform Rolling Pool & Muse Sheet */
            <div className="flex-1 overflow-y-auto p-4 space-y-4 text-xs">
              {/* Rolling Pool Global Settings */}
              <div className="bg-white dark:bg-slate-900 p-4 rounded-xl border border-slate-200 dark:border-slate-800 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-sm font-bold">🌐 5 平台单窗动态滚动池（直连 :18188 网关）</div>
                  <button
                    onClick={handleToggleRhCruise}
                    className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-lg font-semibold cursor-pointer ${
                      hostedSnapshot?.rh_cruise_running
                        ? 'bg-emerald-600 text-white'
                        : 'border border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800'
                    }`}
                  >
                    <Radio className={`w-3.5 h-3.5 ${hostedSnapshot?.rh_cruise_running ? 'animate-pulse' : ''}`} />
                    {hostedSnapshot?.rh_cruise_running ? 'RH 防休眠巡航运行中' : '开启 RH 防休眠巡航'}
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-3 p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                  <label className="inline-flex items-center gap-1">
                    浏览器分组:
                    <select value={poolGroup} onChange={(e) => setPoolGroup(e.target.value)} className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900">
                      <option value="">全部在线</option>
                      {availableGroups.map((g) => <option key={g} value={g}>{g}</option>)}
                    </select>
                  </label>
                  <label className="inline-flex items-center gap-1">
                    Flow Pro 分组:
                    <select value={poolProGroup} onChange={(e) => setPoolProGroup(e.target.value)} className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900">
                      <option value="">不使用</option>
                      {availableGroups.map((g) => <option key={g} value={g}>{g}</option>)}
                    </select>
                  </label>
                  <label className="inline-flex items-center gap-1">
                    最大并发:
                    <input type="number" min={1} max={12} value={poolMaxParallel} onChange={(e) => setPoolMaxParallel(Number(e.target.value) || 2)} className="w-12 px-1 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-center" />
                  </label>
                  <label className="inline-flex items-center gap-1 cursor-pointer">
                    <input type="checkbox" checked={poolSingleWindow} onChange={(e) => setPoolSingleWindow(e.target.checked)} className="accent-indigo-600" />
                    单窗动态并发
                  </label>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5">
                  {HOSTED_PLATFORMS.map((pl) => {
                    const cnt = Number(byPlat[pl] || hostedSnapshot?.online_by_platform?.[pl] || 0);
                    const pState = hostedPlats[pl] || {};
                    const running = Boolean(pState.is_running || pState.running);
                    return (
                      <div key={pl} className={`p-3 rounded-xl border flex flex-col gap-2 ${running ? 'border-emerald-400 bg-emerald-50/40 dark:bg-emerald-950/20' : 'border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60'}`}>
                        <div className="flex items-center justify-between">
                          <span className="font-bold uppercase">{pl}</span>
                          <span className={`text-[11px] font-semibold ${cnt > 0 ? 'text-emerald-600' : 'text-slate-400'}`}>
                            在线 {cnt}
                          </span>
                        </div>
                        {pState.status_text && (
                          <div className="text-[10px] text-slate-500 truncate" title={pState.status_text}>{pState.status_text}</div>
                        )}
                        <div className="flex gap-1.5 mt-auto">
                          {running ? (
                            <button onClick={() => handleStopPool(pl)} className="flex-1 inline-flex items-center justify-center gap-1 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold cursor-pointer">
                              <Square className="w-3 h-3" /> 停止池
                            </button>
                          ) : (
                            <button onClick={() => handleStartPool(pl)} className="flex-1 inline-flex items-center justify-center gap-1 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer">
                              <Play className="w-3 h-3" /> 启动滚动池
                            </button>
                          )}
                          <button onClick={() => handleDispatch(pl)} className="px-2 py-1.5 rounded-lg border border-indigo-300 text-indigo-600 dark:text-indigo-300 cursor-pointer" title="单次直接派发">
                            直发
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>

              {/* Muse Sheet Sync & 5 Prompt Templates */}
              <div className="bg-white dark:bg-slate-900 p-4 rounded-xl border border-slate-200 dark:border-slate-800 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-sm font-bold">📊 Muse Google 表格 4 模式打包派单 & 成品回传</div>
                  <div className="flex items-center gap-2">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer text-[11px] font-medium">
                      <input type="checkbox" checked={autoPollMuse} onChange={(e) => setAutoPollMuse(e.target.checked)} className="accent-emerald-600" />
                      静默 60s 自动轮询下载
                    </label>
                    <button onClick={() => setShowMusePrompts(true)} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-50 text-blue-700 border border-blue-200 dark:bg-blue-950/50 dark:text-blue-300 dark:border-blue-800 font-semibold cursor-pointer">
                      <FileCode2 className="w-3.5 h-3.5" /> 5套 Muse 指令库 / 4模式提交
                    </button>
                  </div>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <div>
                    <label className="text-slate-500 block mb-1">Muse 派单 Google 表格链接</label>
                    <input value={museSheetUrl} onChange={(e) => setMuseSheetUrl(e.target.value)} placeholder="https://docs.google.com/spreadsheets/d/..." className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                  </div>
                  <div>
                    <label className="text-slate-500 block mb-1">参考图 Google Drive 目录链接（可选）</label>
                    <input value={museDriveUrl} onChange={(e) => setMuseDriveUrl(e.target.value)} placeholder="https://drive.google.com/drive/folders/..." className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button onClick={() => setShowMusePrompts(true)} className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer">
                    <Send className="w-3.5 h-3.5" /> 打包提交至 Muse ({targetProjectDirs().length} 个项目)
                  </button>
                  <button onClick={() => handleMuseSync(false)} disabled={museSyncing} className="px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
                    🔄 仅刷新表格进度
                  </button>
                  <button onClick={() => handleMuseSync(true)} disabled={museSyncing} className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer">
                    ⬇️ 同步并自动下载已出片视频
                  </button>
                </div>
                {museSyncResult && (
                  <div className="p-3 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 space-y-1">
                    <div className="font-semibold text-emerald-700 dark:text-emerald-400">
                      最近同步：拉取 {museSyncResult.rows_fetched} 行 · 新下载 {museSyncResult.downloaded} 个视频
                    </div>
                    {(museSyncResult.statuses || []).map((st: any) => (
                      <div key={st.project_name} className="text-slate-600 dark:text-slate-300">
                        · {st.project_name}: 已匹配表格 {st.status?.matched_count ?? 0} 段 / 已完成 {st.status?.done_count ?? 0} 段
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          ) : (
            /* Sub-tab 3: Full Classic-Parity Review & Final Acceptance */
            <StoryReviewPanel
              detail={detail}
              checkedProjectDirs={checkedDirs}
              onRefresh={() => { loadDetail(detail.project_dir); loadOverview(); }}
              onTriggerMerge={handleMerge}
              onTriggerAiEdit={(force) => handleAiStage('edit_and_merge_video', 'AI剪辑合拼', force)}
              onOpenPreview={(title, path) => setPreviewModal({ title, path })}
              onZoomImage={(path) => setZoomImg(path)}
            />
          )}
        </div>
      </div>

      {/* Modals */}
      {showStrategy && (
        <StoryVideoStrategyModal
          projectDirs={targetProjectDirs()}
          projectNames={targetProjectNames}
          onClose={() => setShowStrategy(false)}
          onSubmitted={() => {
            setShowStrategy(false);
            loadOverview();
            if (activeDir) loadDetail(activeDir);
          }}
        />
      )}

      {showEditRules && (
        <StoryEditRulesModal
          initialRules={overview?.global_edit_rules || {}}
          onClose={() => setShowEditRules(false)}
          onSaved={() => {
            setShowEditRules(false);
            loadOverview();
          }}
        />
      )}

      {showAssetReview && detail && (
        <StoryAssetReviewModal
          projectDir={detail.project_dir}
          projectName={detail.name}
          onClose={() => setShowAssetReview(false)}
        />
      )}

      {showOutline && (
        <StoryOutlineModal
          projectDir={detail?.project_dir || ''}
          projectName={detail?.name || ''}
          initialOutline={detail?.outline || ''}
          storyRootDir={overview?.story_root_dir || ''}
          onClose={() => setShowOutline(false)}
          onSaved={() => {
            loadOverview();
            if (activeDir) loadDetail(activeDir);
          }}
        />
      )}

      {showMusePrompts && (
        <MusePromptsModal
          projectDirs={targetProjectDirs()}
          activeProjectDir={detail?.project_dir || ''}
          activeSegmentNames={selectedSeg ? [selectedSeg.name] : []}
          defaultSheetUrl={museSheetUrl}
          defaultDriveUrl={museDriveUrl}
          onClose={() => setShowMusePrompts(false)}
          onSubmitted={() => {
            loadOverview();
            if (activeDir) loadDetail(activeDir);
          }}
        />
      )}

      {previewModal && (
        <div className="fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-6" onClick={() => setPreviewModal(null)}>
          <div className="bg-slate-950 border border-slate-700 rounded-2xl max-w-4xl w-full overflow-hidden shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="px-4 py-2.5 border-b border-slate-800 flex items-center justify-between text-white text-xs">
              <span className="font-bold truncate">{previewModal.title}</span>
              <button onClick={() => setPreviewModal(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <video src={mediaStreamUrl(previewModal.path)} controls autoPlay className="w-full max-h-[78vh] bg-black" />
          </div>
        </div>
      )}

      {zoomImg && (
        <div className="fixed inset-0 z-[60] bg-black/85 flex items-center justify-center p-6" onClick={() => setZoomImg(null)}>
          <img src={mediaStreamUrl(zoomImg)} alt="" className="max-w-[90vw] max-h-[86vh] object-contain rounded-xl" />
        </div>
      )}
    </div>
  );
};
