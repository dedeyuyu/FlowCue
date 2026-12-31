import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Bot,
  ChevronDown,
  ChevronUp,
  Copy,
  Download,
  Eye,
  Film,
  FolderInput,
  FolderOpen,
  Layers,
  Loader2,
  Mic,
  Package,
  PackageCheck,
  Pencil,
  Plus,
  Radio,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Settings,
  Sparkles,
  TableProperties,
  Trash2,
  Upload,
  Wand2,
  X,
} from 'lucide-react';
import { api, mediaThumbUrl } from '../lib/api';
import { coreWs } from '../lib/ws';
import { FlowVoiceManagerModal } from '../components/modals/FlowVoiceManagerModal';
import { VideoComparePanel } from '../components/projects/VideoComparePanel';
import { ProjectMediaPanel } from '../components/projects/ProjectMediaPanel';
import { VisualBatchManagerModal } from '../components/projects/VisualBatchManagerModal';
import { ImportProjectsModal } from '../components/projects/ImportProjectsModal';
import { TableSegmentImportModal } from '../components/projects/TableSegmentImportModal';
import { ProjectMetadataEditorModal } from '../components/projects/ProjectMetadataEditorModal';
import { BatchExportModal } from '../components/projects/BatchExportModal';
import { VideoCheckModal } from '../components/projects/VideoCheckModal';
import { BatchSpliceModal, BatchVerifyModal } from '../components/projects/BatchVerifySpliceModals';
import { RenameProjectModal } from '../components/projects/RenameProjectModal';
import type { ProjectDetail, ProjectSegmentItem, ProjectsOverview, ProjectSummaryRow } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

type DetailSubTab = 'segments' | 'media' | 'compare';

export const ProjectManagementPage: React.FC = () => {
  const { pushToast, checkedProjectPaths, setCheckedProjectPaths, setActiveTab, lastMcpEvent } = useAppStore();

  const [overview, setOverview] = useState<ProjectsOverview | null>(null);
  const [selectedPath, setSelectedPath] = useState<string>('');
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [subTab, setSubTab] = useState<DetailSubTab>('segments');
  const [searchQuery, setSearchQuery] = useState('');
  const [segSearchQuery, setSegSearchQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [sourceOpen, setSourceOpen] = useState(false);
  const [mediaRev, setMediaRev] = useState(1);
  const [activeDlCount, setActiveDlCount] = useState(0);

  // Check states disk hydration guard
  const hydratedBaseRef = useRef<string>('');

  // Project list selection + context menu
  const [lastClickedIdx, setLastClickedIdx] = useState<number>(-1);
  const dragSelectRef = useRef<{ active: boolean; mode: 'add' | 'remove' }>({ active: false, mode: 'add' });
  const [ctxMenu, setCtxMenu] = useState<{ x: number; y: number; project: ProjectSummaryRow } | null>(null);

  // Segment multi-selection
  const [selectedSegIdxs, setSelectedSegIdxs] = useState<Set<number>>(new Set());

  // Modals
  const [showImportModal, setShowImportModal] = useState(false);
  const [showBatchMetaModal, setShowBatchMetaModal] = useState(false);
  const [showVisualBatchModal, setShowVisualBatchModal] = useState(false);
  const [showTableSegModal, setShowTableSegModal] = useState(false);
  const [showBatchExportModal, setShowBatchExportModal] = useState(false);
  const [videoCheckPaths, setVideoCheckPaths] = useState<string[] | null>(null);
  const [videoCheckSingle, setVideoCheckSingle] = useState(false);
  const [showBatchVerifyModal, setShowBatchVerifyModal] = useState(false);
  const [showBatchSpliceModal, setShowBatchSpliceModal] = useState(false);
  const [renameTarget, setRenameTarget] = useState<ProjectSummaryRow | null>(null);
  const [showRulesModal, setShowRulesModal] = useState(false);
  const [showVoiceModal, setShowVoiceModal] = useState(false);
  const [voiceOptions, setVoiceOptions] = useState<{ name: string; style?: string }[]>([]);
  const [rulesDraft, setRulesDraft] = useState<Record<string, any>>({});
  const [refPickerSegIdx, setRefPickerSegIdx] = useState<number | null>(null);
  const [endFramePickerSegIdx, setEndFramePickerSegIdx] = useState<number | null>(null);
  const [promptPreviewSeg, setPromptPreviewSeg] = useState<ProjectSegmentItem | null>(null);

  const checkedSet = useMemo(() => new Set(checkedProjectPaths), [checkedProjectPaths]);

  const loadOverview = useCallback(async (basePathOverride = '') => {
    setLoading(true);
    try {
      const ov = await api.projOverview(basePathOverride);
      setOverview(ov);
      setRulesDraft(ov.rules || {});
      setSelectedPath((prev) => {
        if (prev && ov.projects.some((p) => p.path === prev)) return prev;
        return ov.projects[0]?.path || '';
      });
      // Hydrate disk-persisted check states whenever workspace changes
      if (ov.base_path && hydratedBaseRef.current !== ov.base_path) {
        try {
          const cs = await api.projGetCheckStates(ov.base_path);
          const valid = new Set(ov.projects.map((p) => p.path));
          const restored = (cs.checked_paths || []).filter((p) => valid.has(p));
          setCheckedProjectPaths(restored);
        } catch {
          // ignore
        }
        hydratedBaseRef.current = ov.base_path;
      }
    } catch (e: any) {
      pushToast(`加载项目管理失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [pushToast, setCheckedProjectPaths]);

  const loadDetail = useCallback(async (p: string) => {
    if (!p) {
      setDetail(null);
      return;
    }
    try {
      const d = await api.projDetail(p);
      setDetail(d);
      setDirty(false);
      setSelectedSegIdxs(new Set());
    } catch (e: any) {
      pushToast(`加载项目详情失败: ${e.message}`, 'error');
    }
  }, [pushToast]);

  useEffect(() => {
    loadOverview();
  }, [loadOverview]);

  useEffect(() => {
    if (selectedPath) loadDetail(selectedPath);
  }, [selectedPath, loadDetail]);

  // Persist checked states to disk (`project_check_states.json`) with debounce
  useEffect(() => {
    const bp = overview?.base_path || '';
    if (!bp || hydratedBaseRef.current !== bp) return;
    const timer = setTimeout(() => {
      api.projSaveCheckStates(checkedProjectPaths, bp).catch(() => {});
    }, 250);
    return () => clearTimeout(timer);
  }, [checkedProjectPaths, overview?.base_path]);

  // MCP live refresh
  useEffect(() => {
    if (!lastMcpEvent) return;
    const evName = lastMcpEvent.event || '';
    if (evName === 'projects_changed' || evName === 'refresh_all') {
      loadOverview();
      if (selectedPath) loadDetail(selectedPath);
    }
  }, [lastMcpEvent, loadDetail, loadOverview, selectedPath]);

  // Background download badge
  useEffect(() => {
    const dlJobs = new Set<string>();
    const unsub = coreWs.subscribe((ev) => {
      if (ev.type === 'media_download_progress') {
        const jid = String(ev.data?.job_id || '');
        if (ev.data?.status === 'running' && jid) dlJobs.add(jid);
        else if (ev.data?.status === 'done' && jid) dlJobs.delete(jid);
        setActiveDlCount(dlJobs.size);
      }
    });
    return unsub;
  }, []);

  useEffect(() => {
    const onUp = () => { dragSelectRef.current.active = false; };
    const onClick = () => setCtxMenu(null);
    window.addEventListener('mouseup', onUp);
    window.addEventListener('click', onClick);
    return () => {
      window.removeEventListener('mouseup', onUp);
      window.removeEventListener('click', onClick);
    };
  }, []);

  const saveDetailNow = useCallback(
    async (target: ProjectDetail, opts?: { stripPunctuation?: boolean; silent?: boolean }) => {
      setSaving(true);
      try {
        await api.projSaveDetail(
          target.path,
          {
            selected_template_id: target.selected_template_id,
            selected_motion_id: target.selected_motion_id,
            selected_voice: target.selected_voice || '',
            selected_voice_style: target.selected_voice_style || '',
            selected_resolution: target.selected_resolution,
            head_720p_count: target.head_720p_count,
            enable_end_frame: target.enable_end_frame,
            title_brief: target.title_brief,
            phone_card_name: target.phone_card_name,
            col7_notes: target.col7_notes,
            chinese_text: target.chinese_text,
            spanish_text: target.spanish_text,
            spanish_segments: target.segments,
          },
          { auto_recalc: true, strip_punctuation: Boolean(opts?.stripPunctuation) },
        );
        setDirty(false);
        await loadDetail(target.path);
        await loadOverview();
        if (!opts?.silent) pushToast('💾 已保存项目与分镜修改', 'success', 1600);
      } catch (e: any) {
        pushToast(`保存失败: ${e.message}`, 'error');
      } finally {
        setSaving(false);
      }
    },
    [loadDetail, loadOverview, pushToast],
  );

  // Debounced auto-save after edits (2.5s)
  useEffect(() => {
    if (!dirty || !detail) return;
    const t = setTimeout(() => {
      saveDetailNow(detail, { silent: true });
    }, 2500);
    return () => clearTimeout(t);
  }, [dirty, detail, saveDetailNow]);

  const switchSelectedProject = async (nextPath: string) => {
    if (nextPath === selectedPath) return;
    if (dirty && detail) {
      await saveDetailNow(detail, { silent: true });
    }
    setSelectedPath(nextPath);
  };

  // Strict checked-only helper for batch operations
  const requireCheckedPaths = useCallback((): string[] | null => {
    if (checkedProjectPaths.length === 0) {
      pushToast('请先在左侧勾选至少一个大任务', 'warn');
      return null;
    }
    return checkedProjectPaths;
  }, [checkedProjectPaths, pushToast]);

  const filteredProjects = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return (overview?.projects || []).filter(
      (p) => !q || `${p.id} ${p.col1_name} ${p.title_brief} ${p.phone_card_name}`.toLowerCase().includes(q),
    );
  }, [overview?.projects, searchQuery]);

  const checkedProjectsObjs = useMemo(
    () => (overview?.projects || []).filter((p) => checkedSet.has(p.path)),
    [overview?.projects, checkedSet],
  );

  const segments = detail?.segments || [];
  const filteredSegments = useMemo(() => {
    const q = segSearchQuery.trim().toLowerCase();
    if (!q) return segments;
    return segments.filter(
      (s) =>
        `${s.segment_key} ${s.text || ''} ${s.image_name || ''} ${s.end_image_name || ''} ${s.final_prompt || ''}`
          .toLowerCase()
          .includes(q),
    );
  }, [segments, segSearchQuery]);

  const handleProjectCheck = (idx: number, path: string, shiftKey: boolean) => {
    const next = new Set(checkedSet);
    if (shiftKey && lastClickedIdx >= 0 && lastClickedIdx < filteredProjects.length) {
      const [a, b] = idx < lastClickedIdx ? [idx, lastClickedIdx] : [lastClickedIdx, idx];
      for (let i = a; i <= b; i++) next.add(filteredProjects[i].path);
    } else {
      if (next.has(path)) next.delete(path);
      else next.add(path);
    }
    setLastClickedIdx(idx);
    setCheckedProjectPaths(Array.from(next));
  };

  // Spacebar toggles checked for selectedPath when list is active
  const handleListKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === ' ') {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      e.preventDefault();
      if (!selectedPath) return;
      const next = new Set(checkedSet);
      if (next.has(selectedPath)) next.delete(selectedPath);
      else next.add(selectedPath);
      setCheckedProjectPaths(Array.from(next));
    }
  };

  const updateSegmentLocal = (idx: number, patch: Partial<ProjectSegmentItem>) => {
    if (!detail) return;
    const nextSegs = detail.segments.map((s, i) => (i === idx ? { ...s, ...patch } : s));
    setDetail({ ...detail, segments: nextSegs });
    setDirty(true);
  };

  const handleSetEndFrame = (idx: number, imgName: string) => {
    if (!detail) return;
    const nextSegs = detail.segments.map((s, i) => {
      if (i === idx) return { ...s, end_image_name: imgName };
      if (i === idx + 1 && imgName) return { ...s, image_name: imgName }; // Auto-link to next start frame!
      return s;
    });
    setDetail({ ...detail, segments: nextSegs });
    setDirty(true);
  };

  const handleAddWorkspace = async () => {
    let chosen = '';
    if (window.flowcueNative?.pickFolder) {
      const dirs = await window.flowcueNative.pickFolder({ title: '选择新工作区目录' });
      chosen = dirs[0] || '';
    } else {
      chosen = window.prompt('请输入新工作区目录路径：', '') || '';
    }
    if (!chosen) return;
    const name = window.prompt('请输入工作区标签名：', chosen.split(/[\\/]/).pop() || '工作区') || '';
    try {
      await api.projWorkspaceAdd(name, chosen);
      hydratedBaseRef.current = '';
      setCheckedProjectPaths([]);
      await loadOverview(chosen);
      pushToast(`📂 已新增工作区「${name}」`, 'success');
    } catch (e: any) {
      pushToast(`新增工作区失败: ${e.message}`, 'error');
    }
  };

  const handleSelectWorkspace = async (wsId: string, basePath: string) => {
    try {
      const r = await api.projWorkspaceSelect(wsId, basePath);
      hydratedBaseRef.current = '';
      await loadOverview(r.base_path);
      pushToast(`📂 已切换工作区`, 'info', 1200);
    } catch (e: any) {
      pushToast(`切换失败: ${e.message}`, 'error');
    }
  };

  const handleCopySegmentsTsv = async () => {
    const lines = segments.map((s) =>
      [s.segment_key, (s.text || '').replace(/\s+/g, ' '), s.duration, s.image_name || '', (s.final_prompt || '').replace(/\s+/g, ' ')].join('\t'),
    );
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      pushToast(`📊 已复制 ${lines.length} 行分句表 (TSV)`, 'success', 1500);
    } catch {
      pushToast('复制失败', 'error');
    }
  };

  const handleBatchAiFixSegments = async () => {
    if (!detail) return;
    const idxs = Array.from(selectedSegIdxs).sort((a, b) => a - b);
    if (!idxs.length) return pushToast('请先在右侧表格勾选至少一条分句', 'warn');
    const note = window.prompt(`已选 ${idxs.length} 句，请输入改词说明（可选）：`, '') ?? null;
    if (note === null) return;
    await api.projAiFixSegment(detail.path, idxs[0], note, { segment_indices: idxs, user_note: note });
    pushToast(`✏️ 已提交 ${idxs.length} 句批量 AI 改词任务`, 'info');
  };

  const handleUploadToRefPicker = async () => {
    if (!detail) return;
    const files = await window.flowcueNative?.pickFiles?.({
      title: '上传参考图片',
      multi: true,
      filters: [{ name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'] }],
    });
    if (!files?.length) return;
    try {
      const r = await api.projMediaUpload(detail.path, files);
      setMediaRev((x) => x + 1);
      setDetail({ ...detail, images: r.images });
      pushToast(`📤 已上传 ${r.copied_count} 张图片`, 'success');
    } catch (e: any) {
      pushToast(`上传失败: ${e.message}`, 'error');
    }
  };

  const detailTotalPoints = useMemo(() => segments.reduce((acc, s) => acc + Number(s.points || 0), 0), [segments]);
  const detail360Count = useMemo(() => segments.filter((s) => s.effective_resolution === '360p').length, [segments]);

  const workspaces = overview?.workspaces || [];

  return (
    <div className="h-full flex flex-col bg-slate-50 dark:bg-slate-950 text-slate-800 dark:text-slate-100">
      {/* Multi-Workspace Tab Bar */}
      <div className="px-3 pt-1.5 bg-slate-100 dark:bg-slate-950 border-b border-slate-200 dark:border-slate-800 flex items-center gap-1 overflow-x-auto text-[11px] shrink-0">
        {workspaces.map((w, i) => {
          const wId = w.id || `ws_${i}`;
          const wBp = w.base_path || w.path || '';
          const isActive =
            (overview?.active_workspace_id && overview.active_workspace_id === wId) ||
            (!overview?.active_workspace_id && i === 0);
          return (
            <div
              key={wId}
              onClick={() => handleSelectWorkspace(wId, wBp)}
              title={wBp}
              className={`group flex items-center gap-1.5 px-2.5 py-1 rounded-t-lg border border-b-0 cursor-pointer shrink-0 transition-colors ${
                isActive
                  ? 'bg-white dark:bg-slate-900 border-slate-300 dark:border-slate-700 font-bold text-blue-600 dark:text-blue-400'
                  : 'bg-slate-200/70 dark:bg-slate-900/50 border-transparent hover:bg-slate-200 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-400'
              }`}
            >
              <FolderOpen className="w-3 h-3 shrink-0" />
              <span className="max-w-[140px] truncate">{w.name || wBp.split(/[\\/]/).pop() || '工作区'}</span>
              <button
                onClick={async (e) => {
                  e.stopPropagation();
                  const nextName = window.prompt('重命名工作区标签：', w.name || '');
                  if (!nextName?.trim()) return;
                  try {
                    await api.projWorkspaceUpdate(wId, nextName.trim(), '');
                    await loadOverview();
                  } catch (err: any) {
                    pushToast(err.message, 'error');
                  }
                }}
                title="重命名工作区"
                className="opacity-0 group-hover:opacity-100 hover:text-blue-600 cursor-pointer"
              >
                <Pencil className="w-2.5 h-2.5" />
              </button>
              {workspaces.length > 1 && (
                <button
                  onClick={async (e) => {
                    e.stopPropagation();
                    if (!window.confirm(`确认移除工作区标签「${w.name}」？（不会删除磁盘文件）`)) return;
                    try {
                      const r = await api.projWorkspaceDelete(wId);
                      hydratedBaseRef.current = '';
                      const nextWs = r.workspaces.find((x: any) => x.id === r.active_workspace_id);
                      await loadOverview(nextWs?.base_path || '');
                    } catch (err: any) {
                      pushToast(err.message, 'error');
                    }
                  }}
                  title="移除工作区"
                  className="opacity-0 group-hover:opacity-100 hover:text-rose-500 cursor-pointer"
                >
                  <X className="w-2.5 h-2.5" />
                </button>
              )}
            </div>
          );
        })}
        <button
          onClick={handleAddWorkspace}
          className="inline-flex items-center gap-0.5 px-2 py-1 mb-0.5 rounded-lg text-slate-600 dark:text-slate-400 hover:bg-slate-200 dark:hover:bg-slate-800 shrink-0 cursor-pointer"
        >
          <Plus className="w-3 h-3" /> 新增工作区
        </button>
        <div className="flex-1" />
        {activeDlCount > 0 && (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 mb-0.5 rounded-full bg-blue-100 dark:bg-blue-950 text-blue-700 dark:text-blue-300 font-semibold shrink-0">
            <Download className="w-3 h-3 animate-bounce" />
            后台下载中 ({activeDlCount})
          </span>
        )}
      </div>

      {/* Top Toolbar */}
      <div className="px-3 py-2 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-wrap items-center gap-1.5 text-xs shrink-0">
        <button onClick={() => setShowImportModal(true)} className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-medium cursor-pointer">
          <FolderInput className="w-3.5 h-3.5" /> 表格导入
        </button>
        <button
          onClick={() => {
            if (!requireCheckedPaths()) return;
            setShowBatchMetaModal(true);
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-medium cursor-pointer"
        >
          <TableProperties className="w-3.5 h-3.5" /> 批量编辑 ({checkedProjectPaths.length})
        </button>
        <button
          onClick={() => {
            if (!(overview?.projects || []).length) return pushToast('当前工作区无项目', 'warn');
            setShowVisualBatchModal(true);
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-purple-600 hover:bg-purple-700 text-white font-medium cursor-pointer"
        >
          <Layers className="w-3.5 h-3.5" /> 🖼️ 批量预设
        </button>
        <button
          onClick={async () => {
            const paths = requireCheckedPaths();
            if (!paths) return;
            const res = await api.projAiSelectPresets(paths);
            pushToast(`🤖 已将 ${paths.length} 个任务打包为 1 个 AI 选预设队列 (${res.job?.job_id})`, 'success');
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-medium cursor-pointer"
        >
          <Bot className="w-3.5 h-3.5" /> AI选预设 ({checkedProjectPaths.length})
        </button>
        <button
          onClick={async () => {
            const paths = requireCheckedPaths();
            if (!paths) return;
            await api.projAiTitleCards(paths);
            pushToast(`🎨 已将 ${paths.length} 张标题卡打包为 1 个 AI 任务`, 'success');
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-fuchsia-600 hover:bg-fuchsia-700 text-white font-medium cursor-pointer"
        >
          <Sparkles className="w-3.5 h-3.5" /> AI标题卡 ({checkedProjectPaths.length})
        </button>
        <button
          onClick={() => {
            const targets = checkedProjectPaths.length > 0 ? checkedProjectPaths : selectedPath ? [selectedPath] : [];
            setVideoCheckSingle(targets.length === 1);
            setVideoCheckPaths(targets);
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
        >
          <Search className="w-3.5 h-3.5 text-sky-600" /> 视频核查
        </button>
        <button
          onClick={() => {
            if (!requireCheckedPaths()) return;
            setShowBatchVerifyModal(true);
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-indigo-300 dark:border-indigo-800 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 cursor-pointer"
        >
          <Mic className="w-3.5 h-3.5" /> 批量核对 ({checkedProjectPaths.length})
        </button>
        <button
          onClick={() => {
            if (!requireCheckedPaths()) return;
            setShowBatchSpliceModal(true);
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-medium cursor-pointer"
        >
          <Film className="w-3.5 h-3.5" /> 批量拼接 ({checkedProjectPaths.length})
        </button>
        <button
          onClick={() => {
            if (!requireCheckedPaths()) return;
            setShowBatchExportModal(true);
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-teal-600 hover:bg-teal-700 text-white font-medium cursor-pointer"
        >
          <Package className="w-3.5 h-3.5" /> 分批导出 ({checkedProjectPaths.length})
        </button>
        <button
          onClick={async () => {
            const paths = checkedProjectPaths.length > 0 ? checkedProjectPaths : [];
            const res = await api.projRelocate(paths);
            pushToast(`📦 视频归位完成：移动 ${res.moved_count} 条视频`, 'success');
            loadOverview();
            if (selectedPath) loadDetail(selectedPath);
          }}
          className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
        >
          <PackageCheck className="w-3.5 h-3.5 text-emerald-600" /> 归位
        </button>
        <button onClick={() => setActiveTab('hosted')} className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-700 text-white font-medium cursor-pointer">
          <Radio className="w-3.5 h-3.5" /> 去托管
        </button>
        <div className="flex-1" />
        <button
          onClick={() => setShowRulesModal(true)}
          className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg border border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/50 text-amber-800 dark:text-amber-200 font-medium cursor-pointer"
        >
          <Settings className="w-3.5 h-3.5" /> 规则
        </button>
        <button onClick={() => loadOverview()} disabled={loading} className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      {/* Main Split */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Left Project List */}
        <div
          tabIndex={0}
          onKeyDown={handleListKeyDown}
          className="w-80 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col select-none outline-none"
        >
          <div className="p-2.5 border-b border-slate-100 dark:border-slate-800 space-y-2 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-bold text-slate-700 dark:text-slate-200">
                大任务 ({filteredProjects.length}) · 已勾选 {checkedProjectPaths.length}
              </span>
              <div className="flex items-center gap-1">
                <button onClick={() => setCheckedProjectPaths(filteredProjects.map((p) => p.path))} className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 cursor-pointer">
                  全选
                </button>
                <button onClick={() => setCheckedProjectPaths([])} className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 cursor-pointer">
                  清空
                </button>
                <button
                  onClick={async () => {
                    const paths = requireCheckedPaths();
                    if (!paths) return;
                    if (!window.confirm(`确定将勾选的 ${paths.length} 个大任务移入回收站？`)) return;
                    const res = await api.projDelete(paths);
                    setCheckedProjectPaths([]);
                    await loadOverview();
                    pushToast(`🗑️ 已移入回收站 ${res.deleted} 个项目`, 'info');
                  }}
                  title="删除勾选项目"
                  className="p-1 rounded text-rose-500 hover:bg-rose-50 dark:hover:bg-rose-950 cursor-pointer"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="搜项目名/标题/电话卡（双击复制名 · 右键菜单）"
              className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 outline-none focus:border-blue-500"
            />
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1 text-xs">
            {filteredProjects.map((p, idx) => {
              const active = selectedPath === p.path;
              const checked = checkedSet.has(p.path);
              const doneAll = p.segment_count > 0 && p.completed_count >= p.segment_count;
              const partial = p.completed_count > 0 && !doneAll;
              const dotClass = doneAll
                ? 'bg-emerald-500'
                : partial
                ? 'bg-amber-400'
                : 'bg-slate-300 dark:bg-slate-600';
              const dotTip = doneAll ? '全部视频已完成' : partial ? `部分完成 (${p.completed_count}/${p.segment_count})` : '尚未开始生成视频';

              return (
                <div
                  key={p.path}
                  onClick={(e) => {
                    if (e.ctrlKey || e.metaKey || e.shiftKey) handleProjectCheck(idx, p.path, e.shiftKey);
                    switchSelectedProject(p.path);
                  }}
                  onDoubleClick={() => {
                    navigator.clipboard.writeText(p.id).then(() => pushToast(`已复制完整项目名: ${p.id}`, 'success', 1300)).catch(() => {});
                  }}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    setCtxMenu({ x: e.clientX, y: e.clientY, project: p });
                  }}
                  onMouseEnter={() => {
                    if (dragSelectRef.current.active) {
                      const next = new Set(checkedSet);
                      if (dragSelectRef.current.mode === 'add') next.add(p.path);
                      else next.delete(p.path);
                      setCheckedProjectPaths(Array.from(next));
                    }
                  }}
                  className={`px-2.5 py-2 rounded-xl border flex items-start gap-2 cursor-pointer transition-colors ${
                    active
                      ? 'bg-blue-50 dark:bg-blue-950/60 border-blue-400 dark:border-blue-700'
                      : checked
                      ? 'bg-indigo-50/40 dark:bg-indigo-950/30 border-indigo-200 dark:border-indigo-900'
                      : 'border-transparent hover:bg-slate-100 dark:hover:bg-slate-800/70'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onMouseDown={(e) => {
                      e.stopPropagation();
                      dragSelectRef.current = { active: true, mode: checked ? 'remove' : 'add' };
                    }}
                    onClick={(e) => {
                      e.stopPropagation();
                      handleProjectCheck(idx, p.path, e.shiftKey);
                    }}
                    onChange={() => {}}
                    className="mt-1 accent-blue-600 cursor-pointer"
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-1">
                      <span className="flex items-center gap-1.5 min-w-0">
                        <span title={dotTip} className={`w-2 h-2 rounded-full shrink-0 ${dotClass}`} />
                        <span className="font-semibold text-slate-800 dark:text-slate-100 truncate" title={p.id}>
                          {String(p.index).padStart(2, '0')}_{p.col1_name}
                        </span>
                      </span>
                      <span
                        className={`text-[10px] px-1.5 py-0.5 rounded font-semibold shrink-0 ${
                          doneAll
                            ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
                            : partial
                            ? 'bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300'
                            : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                        }`}
                      >
                        {p.completed_count}/{p.segment_count}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5 flex items-center gap-2">
                      <span>{p.total_points}分</span>
                      {p.p360_count > 0 && <span className="text-sky-600">360P×{p.p360_count}</span>}
                      <span>图{p.image_count}</span>
                      {p.phone_card_name && <span className="truncate text-indigo-500">📞{p.phone_card_name}</span>}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* Right: 3 Sub-Tabs Detail Workspace */}
        <div className="flex-1 min-w-0 flex flex-col">
          {!detail ? (
            <div className="flex-1 flex items-center justify-center text-slate-400 text-sm">
              请在左侧选择一个项目，或点击顶部「表格导入」新建项目
            </div>
          ) : (
            <>
              {/* Project Header & Sub-Tab Switcher */}
              <div className="px-4 pt-2 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 space-y-2 text-xs shrink-0">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="text-sm font-bold truncate" title={detail.project_id}>{detail.project_id}</span>
                    <span className="px-2 py-0.5 rounded-full bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300 font-semibold">
                      {segments.length} 句 · 预计 {detailTotalPoints} 分 {detail360Count > 0 ? `(含 ${detail360Count} 条 360P)` : ''}
                    </span>
                    {dirty && <span className="text-[11px] text-amber-600 font-semibold">● 未保存（2.5s后自动保存）</span>}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      onClick={() => api.qrReveal(detail.path)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                    >
                      <FolderOpen className="w-3.5 h-3.5 text-amber-600" /> 打开目录
                    </button>
                    <button
                      onClick={async () => {
                        await api.qrLoadSuites([detail.path], false);
                        setActiveTab('quick_review');
                      }}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                    >
                      <Eye className="w-3.5 h-3.5 text-emerald-600" /> 快速审核
                    </button>
                    <button
                      onClick={() => saveDetailNow(detail)}
                      disabled={saving || !dirty}
                      className={`inline-flex items-center gap-1 px-3 py-1 rounded-lg font-semibold cursor-pointer ${
                        dirty ? 'bg-blue-600 hover:bg-blue-700 text-white' : 'bg-slate-100 dark:bg-slate-800 text-slate-400'
                      }`}
                    >
                      {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                      {dirty ? '保存修改' : '已保存'}
                    </button>
                  </div>
                </div>

                {/* Sub-Tab Bar */}
                <div className="flex items-center gap-1">
                  {[
                    { id: 'segments' as DetailSubTab, label: `📝 分句与提示词 (${segments.length})` },
                    { id: 'media' as DetailSubTab, label: `📁 资源管理 (${detail.images.length})` },
                    { id: 'compare' as DetailSubTab, label: '🎬 视频比对与核对' },
                  ].map((t) => (
                    <button
                      key={t.id}
                      onClick={() => setSubTab(t.id)}
                      className={`px-3 py-1.5 rounded-t-lg border border-b-0 font-semibold cursor-pointer transition-colors ${
                        subTab === t.id
                          ? 'bg-slate-50 dark:bg-slate-950 border-slate-300 dark:border-slate-700 text-blue-600 dark:text-blue-400'
                          : 'border-transparent text-slate-500 hover:text-slate-700 dark:hover:text-slate-200'
                      }`}
                    >
                      {t.label}
                    </button>
                  ))}
                </div>
              </div>

              {/* Sub-Tab #1: Segments & Prompts */}
              {subTab === 'segments' && (
                <div className="flex-1 min-h-0 flex flex-col">
                  {/* Project Defaults Controls */}
                  <div className="px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-wrap items-center gap-2 text-xs shrink-0">
                    <label className="inline-flex items-center gap-1">
                      <span className="text-slate-500">模板:</span>
                      <select
                        value={detail.selected_template_id}
                        onChange={(e) => { setDetail({ ...detail, selected_template_id: e.target.value }); setDirty(true); }}
                        className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 max-w-[140px]"
                      >
                        <option value="">（未选）</option>
                        {(overview?.templates || []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                      </select>
                    </label>
                    <label className="inline-flex items-center gap-1">
                      <span className="text-slate-500">运镜:</span>
                      <select
                        value={detail.selected_motion_id}
                        onChange={(e) => { setDetail({ ...detail, selected_motion_id: e.target.value }); setDirty(true); }}
                        className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 max-w-[130px]"
                      >
                        <option value="">（无）</option>
                        {(overview?.motions || []).map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
                      </select>
                    </label>
                    <label className="inline-flex items-center gap-1">
                      <span className="text-slate-500">画质:</span>
                      <select
                        value={detail.selected_resolution || ''}
                        onChange={(e) => { setDetail({ ...detail, selected_resolution: e.target.value }); setDirty(true); }}
                        className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                      >
                        <option value="">跟随全局</option>
                        <option value="720p">全720P</option>
                        <option value="360p">全360P</option>
                        <option value="head_720p">前N句720P</option>
                      </select>
                    </label>
                    {detail.selected_resolution === 'head_720p' && (
                      <input
                        type="number"
                        min={0}
                        max={50}
                        value={detail.head_720p_count ?? 3}
                        onChange={(e) => { setDetail({ ...detail, head_720p_count: Number(e.target.value) }); setDirty(true); }}
                        className="w-12 px-1 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-center"
                      />
                    )}
                    <button
                      onClick={async () => {
                        const paths = requireCheckedPaths();
                        if (!paths) return;
                        const r = await api.projApplyResolutionRule(paths, detail.selected_resolution || '720p', detail.head_720p_count ?? 3);
                        pushToast(`✅ 已应用画质策略至 ${r.updated_projects} 个勾选项目`, 'success');
                        loadOverview();
                        loadDetail(detail.path);
                      }}
                      className="px-2 py-1 rounded bg-sky-50 hover:bg-sky-100 dark:bg-sky-950/60 text-sky-700 dark:text-sky-300 font-medium cursor-pointer"
                    >
                      画质应用至勾选
                    </button>
                    <label className="inline-flex items-center gap-1 px-2 py-1 rounded border border-amber-200 dark:border-amber-800 bg-amber-50/70 dark:bg-amber-950/40 cursor-pointer font-medium">
                      <input
                        type="checkbox"
                        checked={Boolean(detail.enable_end_frame)}
                        onChange={(e) => { setDetail({ ...detail, enable_end_frame: e.target.checked }); setDirty(true); }}
                        className="accent-amber-600"
                      />
                      启用尾帧
                    </label>
                    <label className="inline-flex items-center gap-1 ml-auto">
                      <span className="text-slate-500">语音:</span>
                      <input
                        list="fc-voice-list"
                        value={detail.selected_voice || ''}
                        onFocus={() => api.voicesList().then((r) => setVoiceOptions(r.voices || [])).catch(() => {})}
                        onChange={(e) => { setDetail({ ...detail, selected_voice: e.target.value }); setDirty(true); }}
                        placeholder="默认"
                        className="w-20 px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                      />
                      <datalist id="fc-voice-list">
                        {voiceOptions.map((v) => <option key={v.name} value={v.name}>{v.style || ''}</option>)}
                      </datalist>
                      <button onClick={() => setShowVoiceModal(true)} title="管理语音库" className="px-1.5 py-1 rounded border border-violet-200 dark:border-violet-800 cursor-pointer">
                        🎤
                      </button>
                    </label>
                    <label className="inline-flex items-center gap-1">
                      <span className="text-slate-500">电话卡:</span>
                      <input
                        type="text"
                        value={detail.phone_card_name || ''}
                        onChange={(e) => { setDetail({ ...detail, phone_card_name: e.target.value }); setDirty(true); }}
                        className="w-24 px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                      />
                    </label>
                  </div>

                  {/* Collapsible CN / ES Source Script & Resegment */}
                  <div className="px-4 py-1.5 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-900/60 text-xs shrink-0">
                    <button
                      onClick={() => setSourceOpen((o) => !o)}
                      className="flex items-center gap-1.5 font-semibold text-slate-600 dark:text-slate-300 cursor-pointer"
                    >
                      {sourceOpen ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
                      中 / 西语原文与智能切分
                    </button>
                    {sourceOpen && (
                      <div className="mt-2 grid grid-cols-1 md:grid-cols-2 gap-2">
                        <textarea
                          rows={3}
                          value={detail.chinese_text || ''}
                          onChange={(e) => { setDetail({ ...detail, chinese_text: e.target.value }); setDirty(true); }}
                          placeholder="中文参考原文..."
                          className="p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 resize-y"
                        />
                        <div className="space-y-1.5">
                          <textarea
                            rows={3}
                            value={detail.spanish_text || ''}
                            onChange={(e) => { setDetail({ ...detail, spanish_text: e.target.value }); setDirty(true); }}
                            placeholder="西语/外语完整口播原文..."
                            className="w-full p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 resize-y"
                          />
                          <div className="flex justify-end">
                            <button
                              onClick={async () => {
                                if (!window.confirm('将根据当前外语原文重新智能切分分句（保留同序号已有图片/模板绑定），确定继续？')) return;
                                const r = await api.projResegment(detail.path, detail.spanish_text || '', detail.chinese_text || '');
                                await loadDetail(detail.path);
                                await loadOverview();
                                pushToast(`✨ 已清洗并智能切分为 ${r.segment_count} 句`, 'success');
                              }}
                              className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-semibold cursor-pointer"
                            >
                              <Sparkles className="w-3 h-3" /> 清洗并智能切分
                            </button>
                          </div>
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Segment Action Bar */}
                  <div className="px-4 py-1.5 border-b border-slate-200 dark:border-slate-800 bg-slate-100/80 dark:bg-slate-900 flex flex-wrap items-center gap-1.5 text-[11px] shrink-0">
                    <button
                      onClick={() => {
                        const nextIdx = segments.length + 1;
                        const newSeg: ProjectSegmentItem = {
                          index: segments.length,
                          segment_key: String(nextIdx).padStart(2, '0'),
                          text: '',
                          duration: 6,
                          effective_resolution: '720p',
                          points: 18,
                          reference_images: [],
                          has_video: false,
                          video_path: '',
                        };
                        setDetail({ ...detail, segments: [...segments, newSeg] });
                        setDirty(true);
                      }}
                      className="px-2 py-1 rounded bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 font-medium cursor-pointer"
                    >
                      ＋ 加行
                    </button>
                    <button
                      onClick={() => {
                        if (selectedSegIdxs.size === 0) return pushToast('请先勾选要删除的分句行', 'warn');
                        const next = segments.filter((s) => !selectedSegIdxs.has(s.index));
                        setDetail({ ...detail, segments: next });
                        setSelectedSegIdxs(new Set());
                        setDirty(true);
                      }}
                      className="px-2 py-1 rounded bg-white dark:bg-slate-800 border border-rose-300 dark:border-rose-800 text-rose-600 font-medium cursor-pointer"
                    >
                      － 删行 ({selectedSegIdxs.size})
                    </button>
                    <button
                      onClick={() => saveDetailNow(detail, { stripPunctuation: true })}
                      className="px-2 py-1 rounded bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 cursor-pointer"
                    >
                      🧹 去标点并重算
                    </button>
                    <button
                      onClick={async () => {
                        await api.projResetSegments(detail.path, 'reset_to_unified');
                        await loadDetail(detail.path);
                        pushToast('⚡ 已重置为统一默认预设', 'info');
                      }}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 cursor-pointer"
                    >
                      <RotateCcw className="w-3 h-3" /> 重置为统一
                    </button>
                    <button
                      onClick={async () => {
                        await api.projResetSegments(detail.path, 'reset_uncompleted');
                        await loadDetail(detail.path);
                        pushToast('🔄 已重置未完成状态标记', 'info');
                      }}
                      className="px-2 py-1 rounded bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 cursor-pointer"
                    >
                      重置未完成
                    </button>
                    <button
                      onClick={() => setShowTableSegModal(true)}
                      className="px-2 py-1 rounded bg-white dark:bg-slate-800 border border-indigo-300 dark:border-indigo-800 text-indigo-700 dark:text-indigo-300 cursor-pointer"
                    >
                      📋 表格导入分句
                    </button>
                    <button
                      onClick={handleBatchAiFixSegments}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded bg-amber-100 dark:bg-amber-950 text-amber-800 dark:text-amber-300 font-medium cursor-pointer"
                    >
                      <Wand2 className="w-3 h-3" /> 批量AI改词 ({selectedSegIdxs.size})
                    </button>
                    <button
                      onClick={handleCopySegmentsTsv}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 cursor-pointer"
                    >
                      <Copy className="w-3 h-3" /> 复制表 TSV
                    </button>
                    <div className="flex-1" />
                    <input
                      type="text"
                      value={segSearchQuery}
                      onChange={(e) => setSegSearchQuery(e.target.value)}
                      placeholder="过滤分句/图片/提示词..."
                      className="w-44 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 outline-none focus:border-blue-500"
                    />
                  </div>

                  {/* Segments Scroll Table */}
                  <div className="flex-1 overflow-auto bg-white dark:bg-slate-950">
                    <table className="w-full border-collapse text-xs">
                      <thead className="bg-slate-100 dark:bg-slate-900 sticky top-0 z-10 text-[11px] text-slate-500">
                        <tr>
                          <th className="p-2 w-8 border-b border-slate-200 dark:border-slate-800">
                            <input
                              type="checkbox"
                              checked={segments.length > 0 && selectedSegIdxs.size === segments.length}
                              onChange={(e) =>
                                setSelectedSegIdxs(e.target.checked ? new Set(segments.map((s) => s.index)) : new Set())
                              }
                              className="accent-blue-600"
                            />
                          </th>
                          <th className="p-2 w-12 text-left border-b border-slate-200 dark:border-slate-800">序号</th>
                          <th className="p-2 min-w-[200px] text-left border-b border-slate-200 dark:border-slate-800">外语文案</th>
                          <th className="p-2 w-20 text-center border-b border-slate-200 dark:border-slate-800">秒/分</th>
                          <th className="p-2 w-24 text-left border-b border-slate-200 dark:border-slate-800">画质</th>
                          <th className="p-2 w-32 text-left border-b border-slate-200 dark:border-slate-800">单句模板/运镜</th>
                          <th className="p-2 w-36 text-left border-b border-slate-200 dark:border-slate-800">首帧 / 多参考</th>
                          {detail.enable_end_frame && (
                            <th className="p-2 w-24 text-left border-b border-slate-200 dark:border-slate-800">尾帧(联动)</th>
                          )}
                          <th className="p-2 w-40 text-left border-b border-slate-200 dark:border-slate-800">最终提示词预览</th>
                          <th className="p-2 w-20 text-center border-b border-slate-200 dark:border-slate-800">状态/操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredSegments.map((seg) => {
                          const refCount = seg.reference_images?.length || (seg.image_name ? 1 : 0);
                          const isRefMode = seg.mode === 'VIDEO_REFERENCES';
                          const primaryImgObj = detail.images.find((im) => im.name === (seg.reference_images?.[0] || seg.image_name));
                          const endImgObj = detail.images.find((im) => im.name === seg.end_image_name);
                          const checked = selectedSegIdxs.has(seg.index);

                          return (
                            <tr
                              key={seg.segment_key + ':' + seg.index}
                              className={`border-b border-slate-100 dark:border-slate-800/70 align-top ${
                                checked ? 'bg-blue-50/40 dark:bg-blue-950/20' : 'hover:bg-slate-50/70 dark:hover:bg-slate-900/40'
                              }`}
                            >
                              <td className="p-2 text-center">
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() =>
                                    setSelectedSegIdxs((prev) => {
                                      const next = new Set(prev);
                                      if (next.has(seg.index)) next.delete(seg.index);
                                      else next.add(seg.index);
                                      return next;
                                    })
                                  }
                                  className="accent-blue-600 mt-1"
                                />
                              </td>
                              <td className="p-2 font-mono font-bold text-slate-600 dark:text-slate-300">#{seg.segment_key}</td>
                              <td className="p-1.5">
                                <textarea
                                  rows={2}
                                  value={seg.text || ''}
                                  onChange={(e) => updateSegmentLocal(seg.index, { text: e.target.value, length: e.target.value.length })}
                                  className="w-full p-1.5 rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-900 text-xs resize-y outline-none focus:border-blue-500"
                                />
                              </td>
                              <td className="p-1.5 text-center">
                                <input
                                  type="number"
                                  min={3}
                                  max={15}
                                  value={seg.duration}
                                  onChange={(e) =>
                                    updateSegmentLocal(seg.index, {
                                      duration: Math.max(3, Math.min(15, Number(e.target.value))),
                                      duration_locked: true,
                                    })
                                  }
                                  className="w-12 px-1 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-center font-mono"
                                />
                                <div className="text-[10px] text-blue-600 dark:text-blue-400 font-semibold mt-1">{seg.points}分</div>
                              </td>
                              <td className="p-1.5">
                                <select
                                  value={seg.resolution || ''}
                                  onChange={(e) => updateSegmentLocal(seg.index, { resolution: e.target.value })}
                                  className="w-full px-1 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[11px]"
                                >
                                  <option value="">默认({seg.effective_resolution.toUpperCase()})</option>
                                  <option value="720p">720P</option>
                                  <option value="360p">360P</option>
                                </select>
                                <select
                                  value={seg.mode || ''}
                                  onChange={(e) =>
                                    updateSegmentLocal(seg.index, { mode: e.target.value, mode_overridden: Boolean(e.target.value) })
                                  }
                                  className="w-full mt-1 px-1 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[10px]"
                                >
                                  <option value="">默认模式</option>
                                  <option value="VIDEO_FRAMES">首尾帧</option>
                                  <option value="VIDEO_REFERENCES">素材多图</option>
                                </select>
                              </td>
                              <td className="p-1.5 space-y-1">
                                <select
                                  value={seg.template_id || ''}
                                  onChange={(e) => updateSegmentLocal(seg.index, { template_id: e.target.value })}
                                  className="w-full px-1 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[10px]"
                                >
                                  <option value="">（继承模板）</option>
                                  {(overview?.templates || []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                                </select>
                                <select
                                  value={seg.motion_id || ''}
                                  onChange={(e) => updateSegmentLocal(seg.index, { motion_id: e.target.value })}
                                  className="w-full px-1 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-[10px]"
                                >
                                  <option value="">（继承运镜）</option>
                                  {(overview?.motions || []).map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
                                </select>
                              </td>
                              <td className="p-1.5">
                                <div className="flex items-center gap-1.5">
                                  {primaryImgObj ? (
                                    <img src={mediaThumbUrl(primaryImgObj.path, mediaRev, 100)} alt={primaryImgObj.name} className="w-8 h-11 object-cover rounded border shrink-0" />
                                  ) : (
                                    <div className="w-8 h-11 rounded bg-slate-100 dark:bg-slate-800 flex items-center justify-center text-[9px] text-slate-400 shrink-0">无图</div>
                                  )}
                                  <button
                                    onClick={() => setRefPickerSegIdx(seg.index)}
                                    className="flex-1 px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-left truncate cursor-pointer"
                                  >
                                    <div className="text-[10px] font-semibold text-indigo-600">{isRefMode ? `素材(${refCount})` : '首帧'}</div>
                                    <div className="text-[10px] text-slate-500 truncate">{seg.image_name || '选图'}</div>
                                  </button>
                                </div>
                              </td>
                              {detail.enable_end_frame && (
                                <td className="p-1.5">
                                  <button
                                    onClick={() => setEndFramePickerSegIdx(seg.index)}
                                    className="w-full flex items-center gap-1 p-1 rounded border border-amber-300 dark:border-amber-800 bg-amber-50/50 dark:bg-amber-950/30 cursor-pointer"
                                  >
                                    {endImgObj ? (
                                      <img src={mediaThumbUrl(endImgObj.path, mediaRev, 80)} alt={endImgObj.name} className="w-6 h-8 object-cover rounded shrink-0" />
                                    ) : (
                                      <span className="text-[9px] text-amber-700 px-0.5">尾</span>
                                    )}
                                    <span className="text-[10px] truncate">{seg.end_image_name || '选尾帧'}</span>
                                  </button>
                                </td>
                              )}
                              <td className="p-1.5">
                                <div
                                  onDoubleClick={() => setPromptPreviewSeg(seg)}
                                  title="双击查看完整最终提示词"
                                  className="text-[10px] text-slate-500 line-clamp-2 leading-snug cursor-pointer"
                                >
                                  {seg.final_prompt || '（保存后刷新预览）'}
                                </div>
                                {seg.final_prompt && (
                                  <button
                                    onClick={() => {
                                      navigator.clipboard.writeText(seg.final_prompt || '').then(() => pushToast('已复制最终提示词', 'success', 1200));
                                    }}
                                    className="mt-0.5 inline-flex items-center gap-0.5 text-[10px] text-blue-600 hover:underline cursor-pointer"
                                  >
                                    <Copy className="w-2.5 h-2.5" /> 复制
                                  </button>
                                )}
                              </td>
                              <td className="p-1.5 text-center space-y-1">
                                <div>
                                  {seg.has_video ? (
                                    <span className="px-1.5 py-0.5 rounded-full bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300 text-[10px] font-semibold">✅ 完成</span>
                                  ) : (
                                    <span className="px-1.5 py-0.5 rounded-full bg-slate-100 text-slate-500 dark:bg-slate-800 text-[10px]">待生成</span>
                                  )}
                                </div>
                                <button
                                  onClick={async () => {
                                    await api.projAiFixSegment(detail.path, seg.index);
                                    pushToast(`✏️ 已提交第 #${seg.segment_key} 句 AI 改词`, 'info');
                                  }}
                                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-amber-50 hover:bg-amber-100 dark:bg-amber-950/60 text-amber-700 dark:text-amber-300 text-[10px] cursor-pointer"
                                >
                                  <Wand2 className="w-2.5 h-2.5" /> AI改词
                                </button>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* Sub-Tab #2: Media Manager */}
              {subTab === 'media' && (
                <div className="flex-1 min-h-0">
                  <ProjectMediaPanel
                    projectPath={detail.path}
                    basePath={overview?.base_path || ''}
                    initialDriveUrl={detail.google_drive_url || ''}
                    images={detail.images}
                    onImagesChanged={() => {
                      setMediaRev((r) => r + 1);
                      loadDetail(detail.path);
                      loadOverview();
                    }}
                  />
                </div>
              )}

              {/* Sub-Tab #3: Video Compare & Speech Verification */}
              {subTab === 'compare' && (
                <div className="flex-1 min-h-0">
                  <VideoComparePanel
                    projectPath={detail.path}
                    onProjectChanged={() => {
                      loadDetail(detail.path);
                      loadOverview();
                    }}
                    onOpenBatchVerify={() => {
                      if (!requireCheckedPaths()) return;
                      setShowBatchVerifyModal(true);
                    }}
                    onOpenBatchSplice={() => {
                      if (!requireCheckedPaths()) return;
                      setShowBatchSpliceModal(true);
                    }}
                  />
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {/* Left Project List Right-Click Context Menu */}
      {ctxMenu && (
        <div
          style={{ left: Math.min(ctxMenu.x, window.innerWidth - 180), top: Math.min(ctxMenu.y, window.innerHeight - 260) }}
          onClick={(e) => e.stopPropagation()}
          className="fixed z-50 w-44 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-xl py-1 text-xs"
        >
          {[
            { label: '✏️ 重命名项目', action: () => setRenameTarget(ctxMenu.project) },
            {
              label: '📋 复制完整项目名',
              action: () => navigator.clipboard.writeText(ctxMenu.project.id).then(() => pushToast('已复制项目名', 'success', 1200)),
            },
            { label: '📂 打开项目文件夹', action: () => api.qrReveal(ctxMenu.project.path) },
            {
              label: '👁️ 去快速审核',
              action: async () => {
                await api.qrLoadSuites([ctxMenu.project.path], false);
                setActiveTab('quick_review');
              },
            },
            {
              label: '🔍 核查该项目视频',
              action: () => {
                setVideoCheckSingle(true);
                setVideoCheckPaths([ctxMenu.project.path]);
              },
            },
            {
              label: '📦 归位该项目视频',
              action: async () => {
                const r = await api.projRelocate([ctxMenu.project.path]);
                pushToast(`已归位 ${r.moved_count} 条视频`, 'success');
                loadOverview();
              },
            },
            {
              label: '🗑️ 移入回收站',
              danger: true,
              action: async () => {
                if (!window.confirm(`确认将「${ctxMenu.project.col1_name}」移入回收站？`)) return;
                await api.projDelete([ctxMenu.project.path]);
                setCheckedProjectPaths(checkedProjectPaths.filter((x) => x !== ctxMenu.project.path));
                loadOverview();
              },
            },
          ].map((item, i) => (
            <button
              key={i}
              onClick={() => {
                setCtxMenu(null);
                item.action();
              }}
              className={`w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer ${
                item.danger ? 'text-rose-600' : ''
              }`}
            >
              {item.label}
            </button>
          ))}
        </div>
      )}

      {/* Upgraded Multi-Reference Image Picker Modal */}
      {refPickerSegIdx !== null && detail && segments[refPickerSegIdx] && (() => {
        const curSeg = segments[refPickerSegIdx];
        const curRefs = curSeg.reference_images || (curSeg.image_name ? [curSeg.image_name] : []);
        const moveRef = (pos: number, delta: number) => {
          const next = [...curRefs];
          const to = pos + delta;
          if (to < 0 || to >= next.length) return;
          [next[pos], next[to]] = [next[to], next[pos]];
          updateSegmentLocal(refPickerSegIdx, { reference_images: next, image_name: next[0] || '' });
        };
        return (
          <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setRefPickerSegIdx(null)}>
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-3xl p-5 space-y-3 text-xs shadow-2xl" onClick={(e) => e.stopPropagation()}>
              <div className="flex items-center justify-between text-sm font-bold">
                <span>🖼️ 第 #{curSeg.segment_key} 句参考图选择（多图排序 · 本地上传 · 批量应用）</span>
                <button onClick={() => setRefPickerSegIdx(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input type="radio" checked={curSeg.mode !== 'VIDEO_REFERENCES'} onChange={() => updateSegmentLocal(refPickerSegIdx, { mode: 'VIDEO_FRAMES', mode_overridden: true })} />
                  首尾帧模式
                </label>
                <label className="inline-flex items-center gap-1.5 cursor-pointer font-semibold text-indigo-600 dark:text-indigo-400">
                  <input type="radio" checked={curSeg.mode === 'VIDEO_REFERENCES'} onChange={() => updateSegmentLocal(refPickerSegIdx, { mode: 'VIDEO_REFERENCES', mode_overridden: true })} />
                  素材模式 (多参考图)
                </label>
                <div className="flex-1" />
                <button onClick={handleUploadToRefPicker} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 text-white cursor-pointer">
                  <Upload className="w-3 h-3" /> 上传本地图
                </button>
                <button
                  onClick={() =>
                    updateSegmentLocal(refPickerSegIdx, {
                      reference_images: detail.images.map((i) => i.name),
                      image_name: detail.images[0]?.name || '',
                      mode: 'VIDEO_REFERENCES',
                      mode_overridden: true,
                    })
                  }
                  className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  全选
                </button>
                <button
                  onClick={() => updateSegmentLocal(refPickerSegIdx, { reference_images: [], image_name: '' })}
                  className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  清空
                </button>
              </div>

              {curRefs.length > 0 && (
                <div className="p-2 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 space-y-1">
                  <div className="text-[11px] font-semibold text-slate-500">已选顺序（第 1 张为主首帧）:</div>
                  <div className="flex flex-wrap gap-1.5">
                    {curRefs.map((name, pos) => (
                      <div key={name + pos} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-white dark:bg-slate-800 border border-blue-300 dark:border-blue-700">
                        <span className="font-mono text-blue-600">{pos + 1}.</span>
                        <span className="max-w-[100px] truncate">{name}</span>
                        <button onClick={() => moveRef(pos, -1)} className="px-0.5 hover:text-blue-600 cursor-pointer">↑</button>
                        <button onClick={() => moveRef(pos, 1)} className="px-0.5 hover:text-blue-600 cursor-pointer">↓</button>
                        <button
                          onClick={() => {
                            const next = curRefs.filter((_, idx) => idx !== pos);
                            updateSegmentLocal(refPickerSegIdx, { reference_images: next, image_name: next[0] || '' });
                          }}
                          className="text-rose-500 cursor-pointer"
                        >
                          ×
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="grid grid-cols-5 gap-2 max-h-64 overflow-y-auto p-1">
                {detail.images.map((im) => {
                  const picked = curRefs.includes(im.name);
                  return (
                    <div
                      key={im.name}
                      onClick={() => {
                        if (curSeg.mode === 'VIDEO_REFERENCES') {
                          const next = picked ? curRefs.filter((x) => x !== im.name) : [...curRefs, im.name];
                          updateSegmentLocal(refPickerSegIdx, {
                            reference_images: next,
                            image_name: next[0] || '',
                            mode: 'VIDEO_REFERENCES',
                            mode_overridden: true,
                          });
                        } else {
                          updateSegmentLocal(refPickerSegIdx, { image_name: im.name, reference_images: [im.name] });
                        }
                      }}
                      className={`rounded-lg border p-1 cursor-pointer transition-all ${
                        picked ? 'border-blue-500 ring-2 ring-blue-500/30 bg-blue-50 dark:bg-blue-950/40' : 'border-slate-200 dark:border-slate-700 hover:border-slate-400'
                      }`}
                    >
                      <img src={mediaThumbUrl(im.path, mediaRev, 200)} alt={im.name} className="w-full aspect-[3/4] object-cover rounded" />
                      <div className="text-[10px] truncate mt-1 text-center font-medium">{im.name}</div>
                    </div>
                  );
                })}
              </div>

              <div className="flex justify-between items-center pt-1">
                <button
                  disabled={selectedSegIdxs.size === 0}
                  onClick={() => {
                    const nextSegs = detail.segments.map((s) =>
                      selectedSegIdxs.has(s.index)
                        ? { ...s, reference_images: [...curRefs], image_name: curRefs[0] || '', mode: curSeg.mode, mode_overridden: curSeg.mode_overridden }
                        : s,
                    );
                    setDetail({ ...detail, segments: nextSegs });
                    setDirty(true);
                    pushToast(`已应用到选中的 ${selectedSegIdxs.size} 句`, 'success', 1400);
                  }}
                  className="px-3 py-1.5 rounded-lg border border-indigo-300 dark:border-indigo-700 text-indigo-700 dark:text-indigo-300 disabled:opacity-40 cursor-pointer"
                >
                  应用到所有已选分句 ({selectedSegIdxs.size})
                </button>
                <button onClick={() => setRefPickerSegIdx(null)} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer">
                  完成
                </button>
              </div>
            </div>
          </div>
        );
      })()}

      {/* End-Frame Picker Modal */}
      {endFramePickerSegIdx !== null && detail && segments[endFramePickerSegIdx] && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setEndFramePickerSegIdx(null)}>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-2xl p-5 space-y-3 text-xs shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between text-sm font-bold">
              <span>🎬 选择第 #{segments[endFramePickerSegIdx].segment_key} 句尾帧（自动联动下句首帧）</span>
              <button onClick={() => setEndFramePickerSegIdx(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div className="grid grid-cols-5 gap-2 max-h-72 overflow-y-auto p-1">
              {detail.images.map((im) => {
                const picked = segments[endFramePickerSegIdx].end_image_name === im.name;
                return (
                  <div
                    key={im.name}
                    onClick={() => {
                      handleSetEndFrame(endFramePickerSegIdx, im.name);
                      setEndFramePickerSegIdx(null);
                    }}
                    className={`rounded-lg border p-1 cursor-pointer ${picked ? 'border-amber-500 ring-2 ring-amber-400/40' : 'border-slate-200 dark:border-slate-700'}`}
                  >
                    <img src={mediaThumbUrl(im.path, mediaRev, 160)} alt={im.name} className="w-full aspect-[3/4] object-cover rounded" />
                    <div className="text-[10px] truncate mt-1 text-center">{im.name}</div>
                  </div>
                );
              })}
            </div>
            <div className="flex justify-between">
              <button
                onClick={() => { handleSetEndFrame(endFramePickerSegIdx, ''); setEndFramePickerSegIdx(null); }}
                className="px-3 py-1.5 rounded-lg border border-rose-300 text-rose-600 cursor-pointer"
              >
                清除尾帧
              </button>
              <button onClick={() => setEndFramePickerSegIdx(null)} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                取消
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Full Final Prompt Preview Modal */}
      {promptPreviewSeg && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setPromptPreviewSeg(null)}>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-2xl p-5 space-y-3 text-xs shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between text-sm font-bold">
              <span>提示词预览 · #{promptPreviewSeg.segment_key}</span>
              <button onClick={() => setPromptPreviewSeg(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <pre className="p-3 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 whitespace-pre-wrap max-h-96 overflow-y-auto font-mono text-[11px]">
              {promptPreviewSeg.final_prompt || ''}
            </pre>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => navigator.clipboard.writeText(promptPreviewSeg.final_prompt || '').then(() => pushToast('已复制完整提示词', 'success', 1200))}
                className="px-4 py-1.5 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer"
              >
                复制全部
              </button>
              <button onClick={() => setPromptPreviewSeg(null)} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                关闭
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Modular M2 Modals */}
      {showImportModal && (
        <ImportProjectsModal basePath={overview?.base_path || ''} onClose={() => setShowImportModal(false)} onImported={() => loadOverview()} />
      )}
      {showBatchMetaModal && (
        <ProjectMetadataEditorModal
          allProjects={overview?.projects || []}
          checkedPaths={checkedSet}
          onClose={() => setShowBatchMetaModal(false)}
          onSaved={() => { loadOverview(); if (selectedPath) loadDetail(selectedPath); }}
        />
      )}
      {showVisualBatchModal && (
        <VisualBatchManagerModal
          projects={overview?.projects || []}
          initialProjectPath={selectedPath}
          templates={overview?.templates || []}
          motions={overview?.motions || []}
          onClose={() => setShowVisualBatchModal(false)}
          onAnySaved={() => { loadOverview(); if (selectedPath) loadDetail(selectedPath); }}
        />
      )}
      {showTableSegModal && detail && (
        <TableSegmentImportModal
          projectPath={detail.path}
          onClose={() => setShowTableSegModal(false)}
          onApplied={() => { loadDetail(detail.path); loadOverview(); }}
        />
      )}
      {showBatchExportModal && (
        <BatchExportModal
          projectPaths={checkedProjectPaths}
          templates={overview?.templates || []}
          motions={overview?.motions || []}
          onClose={() => setShowBatchExportModal(false)}
        />
      )}
      {videoCheckPaths && (
        <VideoCheckModal
          projectPaths={videoCheckPaths}
          initialSingleMode={videoCheckSingle}
          onClose={() => setVideoCheckPaths(null)}
          onRelocated={() => { loadOverview(); if (selectedPath) loadDetail(selectedPath); }}
        />
      )}
      {showBatchVerifyModal && (
        <BatchVerifyModal
          projectPaths={checkedProjectPaths}
          onClose={() => setShowBatchVerifyModal(false)}
          onFinished={() => { loadOverview(); if (selectedPath) loadDetail(selectedPath); }}
        />
      )}
      {showBatchSpliceModal && (
        <BatchSpliceModal
          projects={checkedProjectsObjs}
          onClose={() => setShowBatchSpliceModal(false)}
          onFinished={() => { loadOverview(); if (selectedPath) loadDetail(selectedPath); }}
        />
      )}
      {renameTarget && (
        <RenameProjectModal
          project={renameTarget}
          onClose={() => setRenameTarget(null)}
          onRenamed={(oldPath, newPath) => {
            setCheckedProjectPaths(checkedProjectPaths.map((x) => (x === oldPath ? newPath : x)));
            if (selectedPath === oldPath) setSelectedPath(newPath);
            loadOverview();
          }}
        />
      )}

      {/* Inline Oral & Points Rules Modal */}
      {showRulesModal && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setShowRulesModal(false)}>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-2xl max-h-[88vh] overflow-y-auto p-5 space-y-4 text-xs shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between text-sm font-bold">
              <span>⚙️ 口播断句、720P/360P 积分与卡片路径规则</span>
              <button onClick={() => setShowRulesModal(false)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div className="grid grid-cols-3 gap-3">
              <label className="space-y-1">
                <span className="text-slate-500">默认分辨率策略</span>
                <select value={rulesDraft.default_video_resolution || '720p'} onChange={(e) => setRulesDraft({ ...rulesDraft, default_video_resolution: e.target.value })} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                  <option value="720p">默认全 720P</option>
                  <option value="360p">默认全 360P</option>
                  <option value="head_720p">前 N 句 720P + 其余 360P</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="text-slate-500">前 N 句 720P 数量</span>
                <input type="number" min={0} max={50} value={rulesDraft.default_head_720p_count ?? 3} onChange={(e) => setRulesDraft({ ...rulesDraft, default_head_720p_count: Number(e.target.value) })} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-500">单批积分上限 (默认50)</span>
                <input type="number" min={5} max={500} value={rulesDraft.max_batch_points ?? 50} onChange={(e) => setRulesDraft({ ...rulesDraft, max_batch_points: Number(e.target.value) })} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-500">最短分句字符数</span>
                <input type="number" min={0} max={120} value={rulesDraft.min_segment_chars ?? 45} onChange={(e) => setRulesDraft({ ...rulesDraft, min_segment_chars: Number(e.target.value) })} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-500">首尾句额外秒数</span>
                <input type="number" min={0} max={5} value={rulesDraft.edge_extra_duration ?? 1} onChange={(e) => setRulesDraft({ ...rulesDraft, edge_extra_duration: Number(e.target.value) })} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-500">单批最大子任务数</span>
                <input type="number" min={0} max={50} value={rulesDraft.max_subtasks_per_batch ?? 10} onChange={(e) => setRulesDraft({ ...rulesDraft, max_subtasks_per_batch: Number(e.target.value) })} className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="text-slate-500">AI 标题卡片输出根目录</span>
                <input type="text" value={rulesDraft.title_cards_output_dir || ''} onChange={(e) => setRulesDraft({ ...rulesDraft, title_cards_output_dir: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="text-slate-500">本地电话卡片目录</span>
                <input type="text" value={rulesDraft.phone_cards_dir || ''} onChange={(e) => setRulesDraft({ ...rulesDraft, phone_cards_dir: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
            </div>
            <div className="flex justify-end gap-2 pt-2 border-t border-slate-100 dark:border-slate-800">
              <button onClick={() => setShowRulesModal(false)} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">取消</button>
              <button
                onClick={async () => {
                  await api.projSaveRules(rulesDraft);
                  setShowRulesModal(false);
                  await loadOverview();
                  if (selectedPath) await loadDetail(selectedPath);
                  pushToast('💾 已保存口播与积分规则', 'success');
                }}
                className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer"
              >
                保存规则
              </button>
            </div>
          </div>
        </div>
      )}

      {showVoiceModal && detail && (
        <FlowVoiceManagerModal
          onClose={() => setShowVoiceModal(false)}
          onSelect={(vName, vStyle) => {
            setDetail({ ...detail, selected_voice: vName, selected_voice_style: vStyle || detail.selected_voice_style || '' });
            setDirty(true);
          }}
        />
      )}
    </div>
  );
};
