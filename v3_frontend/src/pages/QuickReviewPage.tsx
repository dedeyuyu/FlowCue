import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import {
  Bot,
  Check,
  ClipboardCopy,
  Eye,
  FlipHorizontal2,
  FolderInput,
  FolderOpen,
  FolderPlus,
  Loader2,
  Maximize2,
  Pause,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Volume2,
  VolumeX,
  Wrench,
  X,
  ChevronLeft,
  ChevronRight,
  RotateCcw,
} from 'lucide-react';
import { api, mediaStreamUrl, mediaThumbUrl } from '../lib/api';
import { coreWs } from '../lib/ws';
import type {
  QuickReviewItem,
  QuickReviewPayload,
  QuickReviewPrefs,
  ReviewStatus,
  WorkspaceProjectEntry,
} from '../lib/types';
import { useAppStore } from '../store/useAppStore';

const ALL_SUITES_KEY = '__ALL__';

const CARD_DIMS: Record<'小图' | '中图' | '大图', { w: number; h: number; rowH: number }> = {
  小图: { w: 196, h: 348, rowH: 380 },
  中图: { w: 272, h: 484, rowH: 516 },
  大图: { w: 348, h: 618, rowH: 652 },
};

const DEFAULT_PREFS: QuickReviewPrefs = {
  bg_speed: '4x',
  hover_speed: '2x',
  hover_sound: true,
  audio_device_id: '',
  quick_delete: false,
  auto_advance: true,
  card_size: '中图',
  ai_review_enabled: true,
  ai_only_unreviewed: true,
};

function parseSpeed(label: string): number {
  if (!label || label === '停止') return 0;
  const v = parseFloat(label.replace(/x/i, ''));
  return Number.isFinite(v) && v > 0 ? v : 0;
}

function formatBytes(b: number): string {
  if (!b || b <= 0) return '0 B';
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(0)} KB`;
  return `${(b / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDuration(sec: number): string {
  if (!sec || sec <= 0) return '—';
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function statusBadgeMeta(status: ReviewStatus): { label: string; cls: string } {
  switch (status) {
    case 'approved':
      return { label: '✅ 通过', cls: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300' };
    case 'rework':
      return { label: '🔧 待返修', cls: 'bg-rose-100 text-rose-700 dark:bg-rose-950 dark:text-rose-300' };
    case 'deferred':
      return { label: '⏸️ 暂缓', cls: 'bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300' };
    case 'rejected':
      return { label: '✕ 淘汰', cls: 'bg-slate-200 text-slate-600 dark:bg-slate-800 dark:text-slate-300' };
    default:
      return { label: '⬜ 未审', cls: 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400' };
  }
}

interface HoverVideoProps {
  src: string;
  rate: number;
  muted: boolean;
  audioDeviceId: string;
  poster: string;
  videoRef: React.RefObject<HTMLVideoElement | null>;
}

const ActiveHoverVideo: React.FC<HoverVideoProps> = ({ src, rate, muted, audioDeviceId, poster, videoRef }) => {
  useEffect(() => {
    const el = videoRef.current;
    if (!el) return;
    el.muted = muted;
    if (rate > 0) {
      el.playbackRate = rate;
    }
  }, [rate, muted, videoRef]);

  useEffect(() => {
    const el = videoRef.current as (HTMLVideoElement & { setSinkId?: (id: string) => Promise<void> }) | null;
    if (!el || !audioDeviceId || typeof el.setSinkId !== 'function') return;
    el.setSinkId(audioDeviceId).catch(() => {});
  }, [audioDeviceId, videoRef]);

  useEffect(() => {
    const el = videoRef.current;
    return () => {
      if (el) {
        try {
          el.pause();
          el.removeAttribute('src');
          el.load();
        } catch {
          // ignore
        }
      }
    };
  }, [videoRef]);

  return (
    <video
      ref={videoRef}
      src={src}
      poster={poster}
      autoPlay
      loop
      playsInline
      muted={muted}
      preload="auto"
      onLoadedMetadata={(e) => {
        const v = e.currentTarget;
        v.muted = muted;
        if (rate > 0) v.playbackRate = rate;
        v.play().catch(() => {});
      }}
      onPlay={(e) => {
        const v = e.currentTarget;
        v.muted = muted;
        if (rate > 0 && Math.abs(v.playbackRate - rate) > 0.05) {
          v.playbackRate = rate;
        }
      }}
      className="w-full h-full object-contain bg-black"
    />
  );
};

export const QuickReviewPage: React.FC = () => {
  const { pushToast, openModal } = useAppStore();

  const [payload, setPayload] = useState<QuickReviewPayload>({
    suites: [],
    summary: { total: 0, flip: 0, approved: 0, rework: 0, deferred: 0, rejected: 0, unreviewed: 0 },
    suite_count: 0,
    true_rework_suites: 0,
    true_rework_clips: 0,
    batch_flip_running: false,
  });
  const [workspaceProjects, setWorkspaceProjects] = useState<WorkspaceProjectEntry[]>([]);
  const [workspaceBasePath, setWorkspaceBasePath] = useState('');
  const [selectedWorkspaceProj, setSelectedWorkspaceProj] = useState('');
  const [prefs, setPrefs] = useState<QuickReviewPrefs>(DEFAULT_PREFS);
  const [audioDevices, setAudioDevices] = useState<MediaDeviceInfo[]>([]);

  const [activeSuiteKey, setActiveSuiteKey] = useState<string>(ALL_SUITES_KEY);
  const [crossSuite, setCrossSuite] = useState<boolean>(false);
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [selectedPath, setSelectedPath] = useState<string>('');
  const [inspectorNote, setInspectorNote] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(false);
  const [flippingPaths, setFlippingPaths] = useState<Record<string, boolean>>({});
  const [batchFlipProgress, setBatchFlipProgress] = useState<{ current: number; total: number; file_name: string } | null>(null);
  const [dragOver, setDragOver] = useState<boolean>(false);
  const [lightboxPath, setLightboxPath] = useState<string>('');
  const [loadProgress, setLoadProgress] = useState<{ current: number; total: number; suite_name: string } | null>(null);
  const [suiteCtxMenu, setSuiteCtxMenu] = useState<{ x: number; y: number; suiteDir: string; suiteName: string } | null>(null);

  useEffect(() => {
    const closeMenu = () => setSuiteCtxMenu(null);
    window.addEventListener('click', closeMenu);
    return () => window.removeEventListener('click', closeMenu);
  }, []);

  // Single active hover video state (NEVER mounts more than 1 <video> across the entire list!)
  const [hoverState, setHoverState] = useState<{ path: string; zone: 'row_blank' | 'video' } | null>(null);
  const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hoverVideoRef = useRef<HTMLVideoElement | null>(null);
  const lightboxVideoRef = useRef<HTMLVideoElement | null>(null);
  const inspectorNoteRef = useRef<HTMLTextAreaElement | null>(null);
  const listParentRef = useRef<HTMLDivElement | null>(null);
  const [lbSpeed, setLbSpeed] = useState<number>(1);
  const [lbMuted, setLbMuted] = useState<boolean>(false);
  const [lbNote, setLbNote] = useState<string>('');

  const releaseLightboxVideo = useCallback(() => {
    const el = lightboxVideoRef.current;
    if (el) {
      try {
        el.pause();
        el.removeAttribute('src');
        el.load();
      } catch {
        // ignore
      }
    }
  }, []);

  const releaseActiveVideo = useCallback(() => {
    if (hoverTimerRef.current) {
      clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
    const el = hoverVideoRef.current;
    if (el) {
      try {
        el.pause();
        el.removeAttribute('src');
        el.load();
      } catch {
        // ignore
      }
    }
    setHoverState(null);
  }, []);

  const updatePref = useCallback(<K extends keyof QuickReviewPrefs>(key: K, value: QuickReviewPrefs[K]) => {
    setPrefs((prev) => {
      const next = { ...prev, [key]: value };
      api.qrSavePrefs({ [key]: value }).catch(() => {});
      return next;
    });
  }, []);

  // Load initial data + audio devices
  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const [suitesData, wsData, savedPrefs] = await Promise.all([
          api.qrGetSuites(),
          api.qrWorkspaceProjects(),
          api.qrGetPrefs(),
        ]);
        if (!mounted) return;
        setPayload(suitesData);
        setWorkspaceProjects(wsData.projects || []);
        setWorkspaceBasePath(wsData.base_path || '');
        if (wsData.projects?.length) {
          setSelectedWorkspaceProj(wsData.projects[0].path);
        }
        setPrefs({ ...DEFAULT_PREFS, ...savedPrefs });
        if (suitesData.suites.length === 1) {
          setActiveSuiteKey(suitesData.suites[0].suite_dir);
        } else if (suitesData.suites.length === 0 && wsData.base_path) {
          // Cold-start auto-load workspace folder (parity with Classic)
          api.qrLoadSuites([wsData.base_path], false)
            .then((autoData) => {
              if (!mounted) return;
              setPayload(autoData);
              if (autoData.suites.length > 0) setActiveSuiteKey(autoData.suites[0].suite_dir);
            })
            .catch(() => {});
        }
      } catch (e: any) {
        if (mounted) pushToast(`加载快速审核失败: ${e.message}`, 'error');
      }
    })();

    if (navigator.mediaDevices?.enumerateDevices) {
      navigator.mediaDevices
        .enumerateDevices()
        .then((devs) => {
          if (mounted) setAudioDevices(devs.filter((d) => d.kind === 'audiooutput'));
        })
        .catch(() => {});
    }

    return () => {
      mounted = false;
    };
  }, [pushToast]);

  // Subscribe to backend WebSocket events (batch flip progress, AI audit finished -> refresh)
  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'quick_review_load_progress') {
        const d = ev.data || {};
        if (d.done) {
          setLoadProgress(null);
        } else {
          setLoadProgress({
            current: Number(d.current || 0),
            total: Number(d.total || 0),
            suite_name: String(d.suite_name || ''),
          });
        }
      } else if (ev.type === 'quick_review_batch_flip_progress') {
        setBatchFlipProgress(ev.data);
      } else if (ev.type === 'quick_review_batch_flip_done') {
        setBatchFlipProgress(null);
        const { ok_count, fail_count } = ev.data || {};
        pushToast(
          fail_count
            ? `批量翻转完成：成功 ${ok_count} 条，失败 ${fail_count} 条`
            : `✅ 一键翻转完成：成功 ${ok_count} 条（原片已备份至 _flip_backup/）`,
          fail_count ? 'warn' : 'success',
        );
        api.qrRefresh().then(setPayload).catch(() => {});
      } else if (ev.type === 'ai_job_finished') {
        const st = ev.data?.finished_job?.stage || '';
        if (st.startsWith('quick_review')) {
          api.qrRefresh().then(setPayload).catch(() => {});
          pushToast(`🤖 ${ev.data?.finished_job?.project_name || 'AI 审片任务'} 已完成，已自动刷新结果`, 'success');
        }
      } else if (ev.type === 'quick_review_meta_updated') {
        const updates: any[] = ev.data?.updates || [];
        if (updates.length) {
          const byPath = new Map(updates.map((u) => [String(u.file_path || ''), u]));
          setPayload((prev) => ({
            ...prev,
            suites: prev.suites.map((s) => ({
              ...s,
              items: s.items.map((it) => {
                const u = byPath.get(it.file_path);
                if (!u) return it;
                return { ...it, duration: u.duration ?? it.duration, width: u.width ?? it.width, height: u.height ?? it.height };
              }),
            })),
          }));
        }
      } else if (
        ev.type === 'quick_review_suites_changed' ||
        ev.type === 'quick_review_item_updated' ||
        ev.type === 'quick_review_item_removed' ||
        (ev.type === 'mcp_event' && (ev.data?.event === 'quick_review_changed' || ev.data?.event === 'refresh_all'))
      ) {
        api.qrGetSuites().then(setPayload).catch(() => {});
      }
    });
  }, [pushToast]);

  const allItems = useMemo(() => payload.suites.flatMap((s) => s.items || []), [payload.suites]);

  const scopeItems = useMemo(() => {
    if (crossSuite || activeSuiteKey === ALL_SUITES_KEY) return allItems;
    const found = payload.suites.find((s) => s.suite_dir === activeSuiteKey);
    return found ? found.items : allItems;
  }, [allItems, crossSuite, activeSuiteKey, payload.suites]);

  const scopeSummary = useMemo(() => {
    const out = { total: scopeItems.length, flip: 0, approved: 0, rework: 0, deferred: 0, rejected: 0, unreviewed: 0 };
    for (const it of scopeItems) {
      if (it.status in out) (out as any)[it.status] += 1;
      if (it.flip_suggested) out.flip += 1;
    }
    return out;
  }, [scopeItems]);

  const filteredItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return scopeItems.filter((it) => {
      if (statusFilter === 'flip') {
        if (!it.flip_suggested) return false;
      } else if (statusFilter !== 'all') {
        if (it.status !== statusFilter) return false;
      }
      if (q) {
        const hay = `${it.suite_name} ${it.file_name} ${it.item_key} ${it.note}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [scopeItems, statusFilter, searchQuery]);

  const selectedItem = useMemo(
    () => allItems.find((it) => it.file_path === selectedPath) || null,
    [allItems, selectedPath],
  );

  useEffect(() => {
    setInspectorNote(selectedItem?.note || '');
  }, [selectedItem?.file_path, selectedItem?.note]);

  const dims = CARD_DIMS[prefs.card_size] || CARD_DIMS['中图'];

  const rowVirtualizer = useVirtualizer({
    count: filteredItems.length,
    getScrollElement: () => listParentRef.current,
    estimateSize: () => dims.rowH,
    overscan: 3,
  });

  // Re-measure when card size changes
  useEffect(() => {
    rowVirtualizer.measure();
  }, [dims.rowH, rowVirtualizer]);

  const loadFolderPaths = useCallback(
    async (paths: string[], append = false) => {
      if (!paths.length) return;
      releaseActiveVideo();
      setLoading(true);
      try {
        const data = await api.qrLoadSuites(paths, append);
        setPayload(data);
        if (data.suites.length > 0) {
          if (!append) {
            setActiveSuiteKey(data.suites[0].suite_dir);
            setCrossSuite(false);
          } else {
            setActiveSuiteKey(data.suites[data.suites.length - 1].suite_dir);
          }
        }
        pushToast(`已极速载入 ${data.suite_count} 套 · 共 ${data.summary.total} 条片段`, 'success');
      } catch (e: any) {
        pushToast(`载入失败: ${e.message}`, 'error');
      } finally {
        setLoading(false);
      }
    },
    [pushToast, releaseActiveVideo],
  );

  const handleLoadSelectedProject = () => {
    if (!selectedWorkspaceProj) {
      pushToast('请先选择一个 FlowCue 项目', 'warn');
      return;
    }
    loadFolderPaths([selectedWorkspaceProj], false);
  };

  const handleLoadAllRoot = () => {
    if (!workspaceBasePath) {
      pushToast('未检测到默认工作区路径，请使用「导入外部文件夹」', 'warn');
      return;
    }
    loadFolderPaths([workspaceBasePath], false);
  };

  const handleImportExternal = async () => {
    if (window.flowcueNative?.pickFolder) {
      const dirs = await window.flowcueNative.pickFolder({
        title: '导入外部视频文件夹（支持多选及含子文件夹分套）',
        defaultPath: workspaceBasePath || undefined,
        multi: true,
      });
      if (dirs.length) {
        await loadFolderPaths(dirs, payload.suites.length > 0);
      }
      return;
    }
    const manual = window.prompt('请输入本地视频文件夹绝对路径：', workspaceBasePath || '');
    if (manual && manual.trim()) {
      await loadFolderPaths([manual.trim()], payload.suites.length > 0);
    }
  };

  const handleRefresh = async () => {
    releaseActiveVideo();
    setLoading(true);
    try {
      const [suitesData, wsData] = await Promise.all([api.qrRefresh(), api.qrWorkspaceProjects()]);
      setPayload(suitesData);
      setWorkspaceProjects(wsData.projects || []);
      setWorkspaceBasePath(wsData.base_path || '');
      pushToast('已刷新磁盘审片状态', 'info', 2000);
    } catch (e: any) {
      pushToast(`刷新失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  };

  // In-place optimistic item update (ZERO scroll jump, ZERO list rebuild!)
  const patchLocalItem = useCallback((filePath: string, patch: Partial<QuickReviewItem>) => {
    setPayload((prev) => {
      let changed = false;
      const suites = prev.suites.map((s) => {
        let sChanged = false;
        const items = s.items.map((it) => {
          if (it.file_path !== filePath) return it;
          sChanged = true;
          changed = true;
          return { ...it, ...patch };
        });
        if (!sChanged) return s;
        const summary = { total: items.length, flip: 0, approved: 0, rework: 0, deferred: 0, rejected: 0, unreviewed: 0 };
        let trCount = 0;
        for (const it of items) {
          if (it.status in summary) (summary as any)[it.status] += 1;
          if (it.flip_suggested) summary.flip += 1;
          if (it.status === 'rework' && !it.flip_suggested) trCount += 1;
        }
        return { ...s, items, summary, true_rework_count: trCount };
      });
      if (!changed) return prev;
      const all = suites.flatMap((s) => s.items);
      const summary = { total: all.length, flip: 0, approved: 0, rework: 0, deferred: 0, rejected: 0, unreviewed: 0 };
      for (const it of all) {
        if (it.status in summary) (summary as any)[it.status] += 1;
        if (it.flip_suggested) summary.flip += 1;
      }
      const true_rework_suites = suites.filter((s) => (s.true_rework_count || 0) > 0).length;
      const true_rework_clips = suites.reduce((acc, s) => acc + (s.true_rework_count || 0), 0);
      return { ...prev, suites, summary, true_rework_suites, true_rework_clips };
    });
  }, []);

  // Zero-jump in-place removal (deleting #16 anchors cleanly on #15, never jumps back to #1!)
  const removeLocalItemWithAnchor = useCallback(
    (filePath: string) => {
      const curIndex = filteredItems.findIndex((it) => it.file_path === filePath);
      const anchorIndex = curIndex > 0 ? curIndex - 1 : curIndex === 0 && filteredItems.length > 1 ? 1 : -1;
      const anchorPath = anchorIndex >= 0 ? filteredItems[anchorIndex]?.file_path || '' : '';

      setPayload((prev) => {
        const suites = prev.suites.map((s) => {
          const items = s.items.filter((it) => it.file_path !== filePath);
          if (items.length === s.items.length) return s;
          const summary = { total: items.length, flip: 0, approved: 0, rework: 0, deferred: 0, rejected: 0, unreviewed: 0 };
          let trCount = 0;
          for (const it of items) {
            if (it.status in summary) (summary as any)[it.status] += 1;
            if (it.flip_suggested) summary.flip += 1;
            if (it.status === 'rework' && !it.flip_suggested) trCount += 1;
          }
          return { ...s, items, summary, true_rework_count: trCount };
        });
        const all = suites.flatMap((s) => s.items);
        const summary = { total: all.length, flip: 0, approved: 0, rework: 0, deferred: 0, rejected: 0, unreviewed: 0 };
        for (const it of all) {
          if (it.status in summary) (summary as any)[it.status] += 1;
          if (it.flip_suggested) summary.flip += 1;
        }
        const true_rework_suites = suites.filter((s) => (s.true_rework_count || 0) > 0).length;
        const true_rework_clips = suites.reduce((acc, s) => acc + (s.true_rework_count || 0), 0);
        return { ...prev, suites, summary, true_rework_suites, true_rework_clips };
      });

      setSelectedPath(anchorPath);
      if (lightboxPath === filePath) {
        setLightboxPath(anchorPath);
      }
    },
    [filteredItems, lightboxPath],
  );

  const handleSetStatus = useCallback(
    async (item: QuickReviewItem, status: ReviewStatus, customNote?: string) => {
      const curIdx = filteredItems.findIndex((x) => x.file_path === item.file_path);
      const nextItem = curIdx >= 0 && curIdx + 1 < filteredItems.length ? filteredItems[curIdx + 1] : null;
      try {
        const res = await api.qrUpdateItem({
          suite_dir: item.suite_dir,
          item_key: item.item_key,
          file_path: item.file_path,
          status,
          note: customNote !== undefined ? customNote : item.note,
          source: 'human',
        });
        patchLocalItem(item.file_path, {
          status: res.saved?.status || status,
          note: res.saved?.note ?? (customNote !== undefined ? customNote : item.note),
          flip_suggested: Boolean(res.saved?.flip_suggested ?? item.flip_suggested),
          source: 'human',
          updated_at: res.saved?.updated_at || '',
        });
        if (status === 'approved' && prefs.auto_advance && nextItem) {
          setSelectedPath(nextItem.file_path);
          const nextIdx = curIdx + 1;
          if (statusFilter === 'all') {
            rowVirtualizer.scrollToIndex(nextIdx, { align: 'auto' });
          }
        }
      } catch (e: any) {
        pushToast(`保存审核状态失败: ${e.message}`, 'error');
      }
    },
    [filteredItems, patchLocalItem, prefs.auto_advance, pushToast, rowVirtualizer, statusFilter],
  );

  const handleDefer = useCallback(
    async (item: QuickReviewItem) => {
      releaseActiveVideo();
      // Tiny microtask tick lets Chromium abort range fetch cleanly before Windows rename
      await new Promise((r) => setTimeout(r, 40));
      try {
        await api.qrDeferItem(item.file_path, item.suite_dir);
        removeLocalItemWithAnchor(item.file_path);
        pushToast(`⏸️ 已移入「暂缓」：${item.file_name}`, 'info', 2200);
      } catch (e: any) {
        pushToast(`移入暂缓失败: ${e.message}`, 'error');
      }
    },
    [pushToast, releaseActiveVideo, removeLocalItemWithAnchor],
  );

  const handleDelete = useCallback(
    async (item: QuickReviewItem, skipConfirm = false) => {
      if (!skipConfirm && !prefs.quick_delete) {
        const ok = window.confirm(`确定将以下片段移入系统回收站？\n\n${item.suite_name} / ${item.file_name}`);
        if (!ok) return;
      }
      releaseActiveVideo();
      await new Promise((r) => setTimeout(r, 40));
      try {
        await api.qrDeleteItem(item.file_path, item.suite_dir);
        removeLocalItemWithAnchor(item.file_path);
        pushToast(`🗑️ 已移入回收站：${item.file_name}`, 'info', 2000);
      } catch (e: any) {
        pushToast(`删除失败: ${e.message}`, 'error');
      }
    },
    [prefs.quick_delete, pushToast, releaseActiveVideo, removeLocalItemWithAnchor],
  );

  const handleFlip = useCallback(
    async (item: QuickReviewItem) => {
      if (flippingPaths[item.file_path]) return;
      releaseActiveVideo();
      setFlippingPaths((p) => ({ ...p, [item.file_path]: true }));
      await new Promise((r) => setTimeout(r, 40));
      try {
        const res = await api.qrFlipItem(item.file_path, item.suite_dir);
        if (res.item) {
          patchLocalItem(item.file_path, res.item);
        }
        pushToast(`✅ 已左右翻转：${item.file_name}（原片已备份至 _flip_backup/）`, 'success');
      } catch (e: any) {
        pushToast(`左右翻转失败: ${e.message}`, 'error');
      } finally {
        setFlippingPaths((p) => {
          const n = { ...p };
          delete n[item.file_path];
          return n;
        });
      }
    },
    [flippingPaths, patchLocalItem, pushToast, releaseActiveVideo],
  );

  const handleBatchFlipAll = async () => {
    const flipCnt = payload.summary.flip;
    if (flipCnt <= 0) {
      pushToast('当前没有标记「建议翻转」的视频片段', 'info');
      return;
    }
    if (!window.confirm(`确定对 ${flipCnt} 条标记为「🔄 建议翻转」的视频执行一键水平左右翻转？\n原片将自动备份到各自的 _flip_backup/ 目录。`)) {
      return;
    }
    releaseActiveVideo();
    try {
      const res = await api.qrBatchFlip();
      if (res.started) {
        pushToast(`🔄 已启动后台批量翻转 (${res.total} 条)...`, 'info');
      } else {
        pushToast(res.message || res.error || '未能启动批量翻转', 'warn');
      }
    } catch (e: any) {
      pushToast(`批量翻转失败: ${e.message}`, 'error');
    }
  };

  const handleAiAudit = async (allSuites: boolean) => {
    const suiteDirs =
      allSuites || crossSuite || activeSuiteKey === ALL_SUITES_KEY
        ? payload.suites.map((s) => s.suite_dir)
        : activeSuiteKey
        ? [activeSuiteKey]
        : [];
    if (!suiteDirs.length) {
      pushToast('请先载入至少一个视频项目', 'warn');
      return;
    }
    try {
      const res = await api.qrAiAudit({
        all_suites: allSuites,
        suite_dirs: suiteDirs,
        only_unreviewed: prefs.ai_only_unreviewed,
      });
      if (!res.ok) {
        pushToast(res.error || '未能提交 AI 审核', 'warn');
      } else if (res.queued === 0) {
        pushToast(res.message || '所选套均已在队列中或无需审核', 'info');
      } else {
        pushToast(`🤖 已按项目拆分为 ${res.queued} 个独立 AI 审核任务（共 ${res.clip_count} 条视频）`, 'success');
      }
    } catch (e: any) {
      pushToast(`AI 审核入队失败: ${e.message}`, 'error');
    }
  };

  const handleAiRework = async (allSuites: boolean) => {
    const suiteDirs =
      allSuites || crossSuite || activeSuiteKey === ALL_SUITES_KEY
        ? payload.suites.map((s) => s.suite_dir)
        : activeSuiteKey
        ? [activeSuiteKey]
        : [];
    if (!suiteDirs.length) {
      pushToast('请先载入至少一个视频项目', 'warn');
      return;
    }
    try {
      const res = await api.qrAiRework({ all_suites: allSuites, suite_dirs: suiteDirs });
      if (res.queued > 0) {
        pushToast(`🛠️ 已提交 ${res.queued} 个独立 AI 返修任务（共 ${res.clip_count} 条待返修视频）`, 'success');
      } else {
        pushToast(res.message || '暂无待返修视频', 'info');
      }
    } catch (e: any) {
      pushToast(`AI 返修入队失败: ${e.message}`, 'error');
    }
  };

  const handleCopyReworkSummary = () => {
    const items = scopeItems.filter((it) => it.status === 'rework');
    if (!items.length) {
      pushToast('当前范围内暂无待返修片段', 'info');
      return;
    }
    const lines = [`# 待返修片段清单（共 ${items.length} 条）`];
    let cur = '';
    for (const it of items) {
      if (it.suite_name !== cur) {
        cur = it.suite_name;
        lines.push(`\n## ${cur}`);
      }
      lines.push(`- \`${it.file_name}\`：${it.note || '（未填写原因）'}`);
    }
    navigator.clipboard?.writeText(lines.join('\n')).then(
      () => pushToast(`📋 已复制 ${items.length} 条待返修清单`, 'success'),
      () => pushToast('复制失败', 'error'),
    );
  };

  // Native folder drag-and-drop handler
  const handleDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    setDragOver(false);
    const files = Array.from(e.dataTransfer.files || []);
    const paths: string[] = [];
    for (const f of files) {
      const p = window.flowcueNative?.getPathForFile?.(f) || (f as any).path || '';
      if (p) paths.push(p);
    }
    if (paths.length) {
      await loadFolderPaths(paths, payload.suites.length > 0);
    }
  };

  // Lightbox navigation & keyboard shortcuts
  const lightboxIdx = useMemo(
    () => (lightboxPath ? filteredItems.findIndex((it) => it.file_path === lightboxPath) : -1),
    [filteredItems, lightboxPath],
  );
  const lightboxItem = lightboxIdx >= 0 ? filteredItems[lightboxIdx] : null;

  useEffect(() => {
    if (lightboxItem) setLbNote(lightboxItem.note || '');
  }, [lightboxItem?.file_path]); // eslint-disable-line react-hooks/exhaustive-deps

  const flushLbNote = useCallback(
    (item: QuickReviewItem | null) => {
      if (!item) return;
      if ((item.note || '') !== lbNote) {
        api.qrUpdateItem({
          suite_dir: item.suite_dir,
          item_key: item.item_key,
          file_path: item.file_path,
          note: lbNote,
          source: 'human',
        }).then(() => patchLocalItem(item.file_path, { note: lbNote })).catch(() => {});
      }
    },
    [lbNote, patchLocalItem],
  );

  // Keyboard shortcuts work BOTH in the main list AND inside the Lightbox!
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLTextAreaElement ||
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLSelectElement
      ) {
        return;
      }
      const activeIdx = lightboxItem
        ? lightboxIdx
        : filteredItems.findIndex((it) => it.file_path === selectedPath);
      const activeItem = activeIdx >= 0 ? filteredItems[activeIdx] : null;

      if (lightboxItem) {
        if (e.key === 'Escape') {
          flushLbNote(lightboxItem);
          releaseLightboxVideo();
          setLightboxPath('');
          return;
        }
        if (e.key === ' ') {
          e.preventDefault();
          const v = lightboxVideoRef.current;
          if (v) { if (v.paused) v.play().catch(() => {}); else v.pause(); }
          return;
        }
        if (e.key === 'ArrowRight' && lightboxIdx + 1 < filteredItems.length) {
          flushLbNote(lightboxItem);
          setLightboxPath(filteredItems[lightboxIdx + 1].file_path);
          return;
        }
        if (e.key === 'ArrowLeft' && lightboxIdx > 0) {
          flushLbNote(lightboxItem);
          setLightboxPath(filteredItems[lightboxIdx - 1].file_path);
          return;
        }
      } else {
        if (e.key === 'ArrowDown' && filteredItems.length) {
          e.preventDefault();
          const next = Math.min(filteredItems.length - 1, Math.max(0, activeIdx + 1));
          setSelectedPath(filteredItems[next].file_path);
          rowVirtualizer.scrollToIndex(next, { align: 'auto' });
          return;
        }
        if (e.key === 'ArrowUp' && filteredItems.length) {
          e.preventDefault();
          const prev = Math.max(0, activeIdx <= 0 ? 0 : activeIdx - 1);
          setSelectedPath(filteredItems[prev].file_path);
          rowVirtualizer.scrollToIndex(prev, { align: 'auto' });
          return;
        }
      }

      if (!activeItem) return;
      if (e.key === '1') {
        handleSetStatus(activeItem, 'approved');
      } else if (e.key === '2') {
        handleSetStatus(activeItem, 'rework');
        if (!lightboxItem) setTimeout(() => inspectorNoteRef.current?.focus(), 60);
      } else if (e.key === '3') {
        if (lightboxItem) releaseLightboxVideo();
        handleDefer(activeItem);
      } else if (e.key.toLowerCase() === 'f') {
        if (lightboxItem) releaseLightboxVideo();
        handleFlip(activeItem);
      } else if (e.key === 'Delete') {
        if (lightboxItem) releaseLightboxVideo();
        handleDelete(activeItem);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [filteredItems, flushLbNote, handleDefer, handleDelete, handleFlip, handleSetStatus, lightboxIdx, lightboxItem, releaseLightboxVideo, rowVirtualizer, selectedPath]);

  const bgRate = parseSpeed(prefs.bg_speed);
  const videoRate = parseSpeed(prefs.hover_speed) || 2;

  return (
    <div
      className={`h-full flex flex-col bg-slate-50 dark:bg-slate-950 text-slate-800 dark:text-slate-100 relative ${
        dragOver ? 'ring-2 ring-inset ring-blue-500' : ''
      }`}
      onDragOver={(e) => {
        e.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target) setDragOver(false);
      }}
      onDrop={handleDrop}
    >
      {/* Top Toolbar */}
      <div className="px-4 py-2.5 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 space-y-2 shrink-0">
        {/* Row 1: Load & AI controls */}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-emerald-50 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-300 font-semibold border border-emerald-200/70 dark:border-emerald-800">
            <span className="w-2 h-2 rounded-full bg-emerald-500" />
            已载入 {payload.suite_count} 套 · {payload.summary.total} 条
          </span>

          <div className="flex items-center gap-1.5">
            <select
              value={selectedWorkspaceProj}
              onChange={(e) => {
                setSelectedWorkspaceProj(e.target.value);
                if (e.target.value) loadFolderPaths([e.target.value], false);
              }}
              className="max-w-[240px] px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-xs outline-none focus:border-blue-500"
            >
              {workspaceProjects.length === 0 ? (
                <option value="">（工作区暂无任务）</option>
              ) : (
                workspaceProjects.map((p) => (
                  <option key={p.path} value={p.path}>
                    [{p.group}] {p.label}
                  </option>
                ))
              )}
            </select>
            <button
              onClick={handleRefresh}
              disabled={loading}
              title="刷新磁盘审核状态"
              className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              onClick={handleLoadSelectedProject}
              className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-medium cursor-pointer"
            >
              <FolderInput className="w-3.5 h-3.5" />
              载入任务
            </button>
            <button
              onClick={handleLoadAllRoot}
              className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-sky-500 hover:bg-sky-600 text-white font-medium cursor-pointer"
            >
              <FolderOpen className="w-3.5 h-3.5" />
              载入总目录
            </button>
            <button
              onClick={handleImportExternal}
              className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-medium cursor-pointer"
            >
              <FolderPlus className="w-3.5 h-3.5" />
              导入外部文件夹
            </button>
          </div>

          <div className="flex-1" />

          {/* AI Audit / Rework Controls */}
          <div className="flex items-center gap-1.5">
            <label className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-indigo-200 dark:border-indigo-900 bg-indigo-50/70 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300 font-medium cursor-pointer">
              <input
                type="checkbox"
                checked={prefs.ai_review_enabled}
                onChange={(e) => updatePref('ai_review_enabled', e.target.checked)}
                className="accent-indigo-600"
              />
              <Bot className="w-3.5 h-3.5" />
              AI 审核
            </label>
            {prefs.ai_review_enabled && (
              <>
                <label className="inline-flex items-center gap-1 text-slate-600 dark:text-slate-300 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={prefs.ai_only_unreviewed}
                    onChange={(e) => updatePref('ai_only_unreviewed', e.target.checked)}
                    className="accent-indigo-600"
                  />
                  仅审未审
                </label>
                <button
                  onClick={() => handleAiAudit(false)}
                  className="px-2.5 py-1 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-medium cursor-pointer"
                >
                  AI 审当前套
                </button>
                <button
                  onClick={() => handleAiAudit(true)}
                  className="px-2.5 py-1 rounded-lg bg-purple-600 hover:bg-purple-700 text-white font-medium cursor-pointer"
                >
                  AI 审全部 ({payload.suite_count}套)
                </button>
                <button
                  onClick={() => handleAiRework(false)}
                  className="px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-white font-medium cursor-pointer"
                >
                  AI 返修当前套
                </button>
                <button
                  onClick={() => handleAiRework(true)}
                  className="px-2.5 py-1 rounded-lg bg-orange-600 hover:bg-orange-700 text-white font-medium cursor-pointer"
                >
                  AI 返修全部 ({payload.true_rework_suites}套·{payload.true_rework_clips}条)
                </button>
              </>
            )}
            <button
              onClick={() => openModal('unified_settings', 5)}
              title="打开统一设置 → AI 技能配置面板"
              className="px-2 py-1 rounded-lg border border-indigo-300 dark:border-indigo-700 bg-white dark:bg-slate-800 text-indigo-700 dark:text-indigo-300 font-medium cursor-pointer hover:bg-indigo-50"
            >
              🎯 技能
            </button>
          </div>
        </div>

        {/* Row 2: Filters, Batch Flip, Playback Speeds & Audio Output Device */}
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {[
            { k: 'all', label: `全部 (${scopeSummary.total})`, activeCls: 'bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900' },
            { k: 'rework', label: `待返修 (${scopeSummary.rework})`, activeCls: 'bg-rose-600 text-white' },
            { k: 'flip', label: `待翻转 (${scopeSummary.flip})`, activeCls: 'bg-cyan-600 text-white' },
            { k: 'approved', label: `通过 (${scopeSummary.approved})`, activeCls: 'bg-emerald-600 text-white' },
            { k: 'unreviewed', label: `未审 (${scopeSummary.unreviewed})`, activeCls: 'bg-slate-600 text-white' },
            { k: 'deferred', label: `暂缓 (${scopeSummary.deferred})`, activeCls: 'bg-amber-600 text-white' },
          ].map((f) => (
            <button
              key={f.k}
              onClick={() => setStatusFilter(f.k)}
              className={`px-2.5 py-1 rounded-full font-medium transition-colors cursor-pointer ${
                statusFilter === f.k
                  ? f.activeCls
                  : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
              }`}
            >
              {f.label}
            </button>
          ))}

          <button
            onClick={() => {
              setCrossSuite(true);
              setActiveSuiteKey(ALL_SUITES_KEY);
              setStatusFilter('rework');
            }}
            className="px-2.5 py-1 rounded-full bg-rose-50 hover:bg-rose-100 dark:bg-rose-950/60 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800 font-medium cursor-pointer"
          >
            汇总全部待返修 ({payload.summary.rework})
          </button>

          <button
            onClick={handleBatchFlipAll}
            disabled={payload.summary.flip === 0 || Boolean(batchFlipProgress)}
            className="px-2.5 py-1 rounded-full bg-sky-50 hover:bg-sky-100 disabled:opacity-45 dark:bg-sky-950/60 text-sky-700 dark:text-sky-300 border border-sky-200 dark:border-sky-800 font-medium cursor-pointer flex items-center gap-1"
          >
            {batchFlipProgress ? (
              <>
                <Loader2 className="w-3 h-3 animate-spin" />
                翻转中 {batchFlipProgress.current}/{batchFlipProgress.total}
              </>
            ) : (
              <>
                <FlipHorizontal2 className="w-3 h-3" />
                一键翻转镜像 ({payload.summary.flip})
              </>
            )}
          </button>

          <label className="inline-flex items-center gap-1 text-slate-600 dark:text-slate-300 ml-1 cursor-pointer">
            <input
              type="checkbox"
              checked={crossSuite}
              onChange={(e) => setCrossSuite(e.target.checked)}
              className="accent-blue-600"
            />
            跨任务
          </label>

          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="搜文件名 / 备注..."
              className="w-36 pl-7 pr-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 outline-none focus:border-blue-500"
            />
          </div>

          <div className="flex-1" />

          {/* Dual-zone Hover Speed & Audio Output Device */}
          <div className="flex items-center gap-2">
            <span className="text-slate-500">空白区:</span>
            <select
              value={prefs.bg_speed}
              onChange={(e) => updatePref('bg_speed', e.target.value)}
              className="px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
            >
              {['3x', '4x', '5x', '6x', '停止'].map((v) => (
                <option key={v} value={v}>
                  {v}
                </option>
              ))}
            </select>

            <span className="text-slate-500">视频区:</span>
            <select
              value={prefs.hover_speed}
              onChange={(e) => updatePref('hover_speed', e.target.value)}
              className="px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
            >
              {['1x', '1.5x', '2x', '3x'].map((v) => (
                <option key={v} value={v}>
                  {v}
                </option>
              ))}
            </select>

            <label className="inline-flex items-center gap-1 cursor-pointer">
              <input
                type="checkbox"
                checked={prefs.hover_sound}
                onChange={(e) => updatePref('hover_sound', e.target.checked)}
                className="accent-blue-600"
              />
              {prefs.hover_sound ? <Volume2 className="w-3.5 h-3.5 text-emerald-600" /> : <VolumeX className="w-3.5 h-3.5 text-slate-400" />}
              出声
            </label>

            {audioDevices.length > 0 && (
              <select
                value={prefs.audio_device_id}
                onChange={(e) => updatePref('audio_device_id', e.target.value)}
                title="选择有声悬停输出设备（支持蓝牙耳机如 Bose SoundLink 热切换）"
                className="max-w-[140px] px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 truncate"
              >
                <option value="">默认扬声器/耳机</option>
                {audioDevices.map((d) => (
                  <option key={d.deviceId} value={d.deviceId}>
                    {d.label || `输出设备 ${d.deviceId.slice(0, 6)}`}
                  </option>
                ))}
              </select>
            )}

            <label className="inline-flex items-center gap-1 cursor-pointer" title="勾选后点删除免二次弹窗直接移入回收站">
              <input
                type="checkbox"
                checked={prefs.quick_delete}
                onChange={(e) => updatePref('quick_delete', e.target.checked)}
                className="accent-rose-600"
              />
              直删
            </label>

            <label className="inline-flex items-center gap-1 cursor-pointer" title="点击通过后自动选中下一条">
              <input
                type="checkbox"
                checked={prefs.auto_advance}
                onChange={(e) => updatePref('auto_advance', e.target.checked)}
                className="accent-emerald-600"
              />
              跳下条
            </label>

            <select
              value={prefs.card_size}
              onChange={(e) => updatePref('card_size', e.target.value as QuickReviewPrefs['card_size'])}
              className="px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
            >
              <option value="小图">小图</option>
              <option value="中图">中图</option>
              <option value="大图">大图</option>
            </select>
          </div>
        </div>
      </div>

      {/* Main 3-Pane Body */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Left: Suites List */}
        <div className="w-64 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col">
          <div className="px-3 py-2 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between text-xs font-semibold text-slate-600 dark:text-slate-300">
            <span>已载入套列表 ({payload.suite_count})</span>
            {payload.suite_count > 0 && (
              <button
                onClick={async () => {
                  releaseActiveVideo();
                  const data = await api.qrRemoveOrClear('');
                  setPayload(data);
                  setSelectedPath('');
                }}
                className="text-slate-400 hover:text-rose-600 font-normal cursor-pointer"
              >
                清空
              </button>
            )}
          </div>

          <div className="flex-1 overflow-y-auto p-2 space-y-1 text-xs">
            {payload.suite_count > 0 && (
              <button
                onClick={() => {
                  releaseActiveVideo();
                  setActiveSuiteKey(ALL_SUITES_KEY);
                  setCrossSuite(true);
                }}
                className={`w-full text-left px-2.5 py-2 rounded-lg border transition-colors cursor-pointer ${
                  activeSuiteKey === ALL_SUITES_KEY || crossSuite
                    ? 'bg-blue-50 dark:bg-blue-950/60 border-blue-300 dark:border-blue-800 text-blue-900 dark:text-blue-200'
                    : 'bg-slate-50 dark:bg-slate-800/50 border-transparent hover:bg-slate-100 dark:hover:bg-slate-800'
                }`}
              >
                <div className="font-semibold">🌐 全部已载入汇总 ({payload.suite_count} 套)</div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                  总{payload.summary.total} · ✅{payload.summary.approved} · 🔧{payload.summary.rework} · ⬜{payload.summary.unreviewed}
                </div>
              </button>
            )}

            {payload.suites.map((s) => {
              const active = !crossSuite && activeSuiteKey === s.suite_dir;
              return (
                <div
                  key={s.suite_dir}
                  onClick={() => {
                    releaseActiveVideo();
                    setCrossSuite(false);
                    setActiveSuiteKey(s.suite_dir);
                  }}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    setSuiteCtxMenu({ x: e.clientX, y: e.clientY, suiteDir: s.suite_dir, suiteName: s.suite_name });
                  }}
                  className={`group px-2.5 py-2 rounded-lg border transition-colors cursor-pointer ${
                    active
                      ? 'bg-slate-900 text-white dark:bg-blue-600 border-transparent shadow-xs'
                      : 'border-slate-100 dark:border-slate-800/80 hover:bg-slate-100 dark:hover:bg-slate-800/80'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="font-medium truncate" title={s.suite_name}>
                      {s.suite_name}
                    </span>
                    <button
                      onClick={async (e) => {
                        e.stopPropagation();
                        releaseActiveVideo();
                        const data = await api.qrRemoveOrClear(s.suite_dir);
                        setPayload(data);
                      }}
                      title="移除此套"
                      className="opacity-0 group-hover:opacity-100 p-0.5 rounded hover:bg-black/10 cursor-pointer shrink-0"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </div>
                  <div className={`text-[11px] mt-0.5 ${active ? 'text-white/80' : 'text-slate-500 dark:text-slate-400'}`}>
                    总{s.summary.total} · ✅{s.summary.approved} · 🔧{s.summary.rework} · 🔄{s.summary.flip}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="px-3 py-2 border-t border-slate-100 dark:border-slate-800 text-[11px] text-slate-400 text-center">
            可直接将任意本地文件夹拖入界面
          </div>
        </div>

        {/* Center: Virtualized Single-Row 60fps Video List */}
        <div className="flex-1 min-w-0 flex flex-col">
          {/* Status Banner */}
          <div className="px-4 py-1.5 bg-slate-100/80 dark:bg-slate-900/60 border-b border-slate-200 dark:border-slate-800 text-xs text-slate-600 dark:text-slate-300 flex items-center justify-between">
            <span className="truncate">
              显示 <strong>{filteredItems.length}</strong> / {scopeSummary.total} 条（✅ {scopeSummary.approved} · 🔧 {scopeSummary.rework} · 🔄{' '}
              {scopeSummary.flip} · ⬜ {scopeSummary.unreviewed}）
            </span>
            <span className="text-[11px] text-slate-400 shrink-0">
              空白区悬停={prefs.bg_speed}静音 · 视频区悬停={prefs.hover_speed}{prefs.hover_sound ? '有声' : '静音'} · 离开即静止零占用
            </span>
          </div>

          {/* Virtual Scroll Container */}
          <div
            ref={listParentRef}
            onMouseLeave={releaseActiveVideo}
            className="flex-1 overflow-y-auto px-4 py-3"
          >
            {loading ? (
              <div className="h-full flex flex-col items-center justify-center text-slate-400 gap-3 px-8">
                <Loader2 className="w-8 h-8 animate-spin text-blue-500" />
                {loadProgress && loadProgress.total > 0 ? (
                  <div className="w-full max-w-md space-y-1.5 text-center">
                    <div className="text-sm font-medium text-slate-600 dark:text-slate-200">
                      正在载入 {loadProgress.current} / {loadProgress.total}：{loadProgress.suite_name}
                    </div>
                    <div className="h-2 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
                      <div
                        className="h-full bg-blue-600 transition-all duration-150"
                        style={{ width: `${Math.min(100, Math.round((loadProgress.current / loadProgress.total) * 100))}%` }}
                      />
                    </div>
                  </div>
                ) : (
                  <span className="text-sm">正在后台极速扫描目录并建立缓存...</span>
                )}
              </div>
            ) : filteredItems.length === 0 ? (
              <div className="h-full flex flex-col items-center justify-center text-slate-400 gap-2">
                <Eye className="w-10 h-10 opacity-30" />
                <div className="text-sm font-medium">
                  {payload.suite_count === 0
                    ? '请点击顶部「载入任务 / 载入总目录 / 导入外部文件夹」，或直接拖入视频文件夹'
                    : '当前筛选条件下无匹配视频片段'}
                </div>
              </div>
            ) : (
              <div
                style={{
                  height: `${rowVirtualizer.getTotalSize()}px`,
                  width: '100%',
                  position: 'relative',
                }}
              >
                {rowVirtualizer.getVirtualItems().map((vRow) => {
                  const item = filteredItems[vRow.index];
                  if (!item) return null;
                  const isSelected = selectedPath === item.file_path;
                  const isFlipping = Boolean(flippingPaths[item.file_path]);
                  const isHovered = hoverState?.path === item.file_path && !isFlipping;
                  const activeZone = isHovered ? hoverState.zone : null;
                  const wantPlay =
                    item.media_type === 'video' &&
                    isHovered &&
                    (activeZone === 'video' || (activeZone === 'row_blank' && bgRate > 0));
                  const playRate = activeZone === 'video' ? videoRate : bgRate;
                  const playMuted = activeZone === 'video' ? !prefs.hover_sound : true;
                  const badge = statusBadgeMeta(item.status);
                  const thumbUrl = mediaThumbUrl(item.file_path, item.mtime);
                  const streamUrl = mediaStreamUrl(item.file_path, item.mtime);

                  return (
                    <div
                      key={item.file_path}
                      style={{
                        position: 'absolute',
                        top: 0,
                        left: 0,
                        width: '100%',
                        height: `${vRow.size - 12}px`,
                        transform: `translateY(${vRow.start}px)`,
                      }}
                      onClick={() => setSelectedPath(item.file_path)}
                      onDoubleClick={() => setLightboxPath(item.file_path)}
                      onMouseEnter={() => setHoverState({ path: item.file_path, zone: 'row_blank' })}
                      onMouseMove={(e) => {
                        const target = e.target as HTMLElement;
                        const inVideo = Boolean(target.closest('[data-video-zone="1"]'));
                        const nextZone: 'video' | 'row_blank' = inVideo ? 'video' : 'row_blank';
                        if (!hoverState || hoverState.path !== item.file_path || hoverState.zone !== nextZone) {
                          if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
                          hoverTimerRef.current = setTimeout(() => {
                            setHoverState({ path: item.file_path, zone: nextZone });
                          }, 55);
                        }
                      }}
                      className={`rounded-2xl border bg-white dark:bg-slate-900 p-3 flex gap-4 transition-shadow cursor-pointer ${
                        isSelected
                          ? 'border-blue-500 ring-2 ring-blue-500/20 shadow-md'
                          : item.status === 'rework'
                          ? 'border-rose-200 dark:border-rose-900/70 hover:border-rose-300 shadow-xs'
                          : 'border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700 shadow-xs'
                      }`}
                    >
                      {/* Left: Video / First-Frame Cover Box (adapts to 16:9 landscape videos!) */}
                      <div
                        data-video-zone="1"
                        style={{
                          width: `${item.width > item.height && item.height > 0 ? Math.min(Math.round(dims.h * 1.65), 360) : dims.w}px`,
                          height: `${dims.h}px`,
                        }}
                        className="shrink-0 rounded-xl overflow-hidden bg-slate-900 relative flex items-center justify-center border border-slate-200 dark:border-slate-800"
                      >
                        {wantPlay ? (
                          <ActiveHoverVideo
                            src={streamUrl}
                            poster={thumbUrl}
                            rate={playRate}
                            muted={playMuted}
                            audioDeviceId={prefs.audio_device_id}
                            videoRef={hoverVideoRef}
                          />
                        ) : (
                          <img
                            src={thumbUrl}
                            alt={item.file_name}
                            loading="lazy"
                            decoding="async"
                            className="w-full h-full object-contain bg-slate-950"
                          />
                        )}

                        {isFlipping && (
                          <div className="absolute inset-0 bg-black/65 flex flex-col items-center justify-center text-white gap-2 text-xs">
                            <Loader2 className="w-6 h-6 animate-spin" />
                            <span>正在水平翻转...</span>
                          </div>
                        )}

                        {/* Row index badge */}
                        <span className="absolute top-2 left-2 px-2 py-0.5 rounded-md bg-black/70 text-white text-[11px] font-mono font-semibold">
                          #{String(vRow.index + 1).padStart(2, '0')}
                        </span>
                      </div>

                      {/* Right: Metadata, AI Rework Note, & Quick Actions */}
                      <div className="flex-1 min-w-0 flex flex-col justify-between py-0.5">
                        <div className="space-y-2.5">
                          <div className="flex items-start justify-between gap-2 flex-wrap">
                            <div className="flex items-center gap-2 flex-wrap min-w-0">
                              <span className="text-base font-bold text-slate-900 dark:text-white truncate">
                                {item.file_name}
                              </span>
                              <span className={`px-2 py-0.5 rounded-full text-xs font-semibold ${badge.cls}`}>
                                {badge.label}
                              </span>
                              {item.flip_suggested && (
                                <span className="px-2 py-0.5 rounded-full text-xs font-semibold bg-cyan-100 text-cyan-700 dark:bg-cyan-950 dark:text-cyan-300">
                                  🔄 建议左右翻转
                                </span>
                              )}
                              {(crossSuite || activeSuiteKey === ALL_SUITES_KEY) && (
                                <span className="px-2 py-0.5 rounded-md text-[11px] bg-indigo-50 text-indigo-700 dark:bg-indigo-950/70 dark:text-indigo-300 truncate max-w-[300px]">
                                  📁 {item.suite_name}
                                </span>
                              )}
                            </div>

                            {/* Live playback zone indicator */}
                            <span
                              className={`px-2.5 py-1 rounded-full text-[11px] font-semibold shrink-0 ${
                                wantPlay
                                  ? activeZone === 'video'
                                    ? 'bg-emerald-500 text-white'
                                    : 'bg-amber-400/90 text-amber-950'
                                  : 'bg-slate-100 dark:bg-slate-800 text-slate-500'
                              }`}
                            >
                              {wantPlay
                                ? activeZone === 'video'
                                  ? `${prefs.hover_sound ? '🔊 有声精听' : '🔇 精看'} ${videoRate}x (视频区)`
                                  : `⚡ 静音高速速览 ${bgRate}x (空白区)`
                                : '⏸ 静止首帧 · 悬停空白区高倍速 / 视频区有声精听'}
                            </span>
                          </div>

                          <div className="text-xs text-slate-500 dark:text-slate-400 flex items-center gap-3 flex-wrap">
                            <span>⏱ {formatDuration(item.duration)}</span>
                            {item.width > 0 && (
                              <span>
                                📐 {item.width}×{item.height}
                              </span>
                            )}
                            <span>💾 {formatBytes(item.size_bytes)}</span>
                            {item.source && <span>{item.source === 'ai' ? '🤖 AI 审核' : '👤 人工审核'}</span>}
                          </div>

                          {item.note && (
                            <div
                              className={`p-3 rounded-xl text-sm leading-relaxed border ${
                                item.status === 'rework'
                                  ? 'bg-rose-50/90 dark:bg-rose-950/40 border-rose-200 dark:border-rose-900 text-rose-800 dark:text-rose-200'
                                  : 'bg-slate-50 dark:bg-slate-800/60 border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200'
                              }`}
                            >
                              {item.note}
                            </div>
                          )}
                        </div>

                        {/* Bottom Action Buttons */}
                        <div className="flex items-center gap-2 flex-wrap pt-2" onClick={(e) => e.stopPropagation()}>
                          <button
                            onClick={() => handleDefer(item)}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 hover:bg-amber-100 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 text-xs font-medium cursor-pointer"
                          >
                            <Pause className="w-3.5 h-3.5" />
                            暂缓
                          </button>
                          <button
                            onClick={() => handleFlip(item)}
                            disabled={isFlipping}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-sky-200 dark:border-sky-800 bg-sky-50 hover:bg-sky-100 dark:bg-sky-950/50 text-sky-700 dark:text-sky-300 text-xs font-medium cursor-pointer"
                          >
                            <FlipHorizontal2 className="w-3.5 h-3.5" />
                            左右翻转
                          </button>
                          <button
                            onClick={() => handleDelete(item)}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-rose-200 dark:border-rose-800 bg-rose-50 hover:bg-rose-100 dark:bg-rose-950/50 text-rose-700 dark:text-rose-300 text-xs font-medium cursor-pointer"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                            删除
                          </button>
                          <div className="w-px h-4 bg-slate-200 dark:bg-slate-700 mx-1" />
                          <button
                            onClick={() => handleSetStatus(item, 'approved')}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-semibold cursor-pointer"
                          >
                            <Check className="w-3.5 h-3.5" />
                            通过
                          </button>
                          <button
                            onClick={() => {
                              setSelectedPath(item.file_path);
                              handleSetStatus(item, 'rework');
                            }}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold cursor-pointer"
                          >
                            <Wrench className="w-3.5 h-3.5" />
                            待返修
                          </button>
                          <button
                            onClick={() => setLightboxPath(item.file_path)}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white hover:bg-slate-100 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 text-xs font-medium cursor-pointer"
                          >
                            <Maximize2 className="w-3.5 h-3.5" />
                            大图
                          </button>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        {/* Right: Inspector Panel */}
        <div className="w-72 shrink-0 border-l border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-3.5 flex flex-col gap-3 overflow-y-auto text-xs">
          <div className="font-semibold text-slate-700 dark:text-slate-200 flex items-center justify-between">
            <span>片段审核与返修备注</span>
            <button
              onClick={handleCopyReworkSummary}
              title="复制当前范围内全部待返修清单"
              className="inline-flex items-center gap-1 text-[11px] text-blue-600 dark:text-blue-400 hover:underline cursor-pointer"
            >
              <ClipboardCopy className="w-3 h-3" />
              复制待返修
            </button>
          </div>

          {!selectedItem ? (
            <div className="rounded-xl bg-slate-50 dark:bg-slate-800/50 p-4 text-slate-400 leading-relaxed">
              单击任意片段行即可查看或修改审核状态与返修原因；双击弹出高清大图复核。
            </div>
          ) : (
            <>
              <div className="rounded-xl bg-slate-50 dark:bg-slate-800/60 p-3 space-y-1">
                <div className="font-bold text-sm text-slate-900 dark:text-white break-all">{selectedItem.file_name}</div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400">所属套：{selectedItem.suite_name}</div>
                <div className="text-[11px] text-slate-500 dark:text-slate-400">
                  大小：{formatBytes(selectedItem.size_bytes)} · 更新：{selectedItem.updated_at || '—'}
                </div>
              </div>

              <div className="grid grid-cols-2 gap-1.5">
                <button
                  onClick={() => handleSetStatus(selectedItem, 'approved', inspectorNote)}
                  className="py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer"
                >
                  ✅ 通过 (1)
                </button>
                <button
                  onClick={() => {
                    handleSetStatus(selectedItem, 'rework', inspectorNote);
                    setTimeout(() => inspectorNoteRef.current?.focus(), 60);
                  }}
                  className="py-2 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold cursor-pointer"
                >
                  🔧 待返修 (2)
                </button>
                <button
                  onClick={() => handleDefer(selectedItem)}
                  className="py-2 rounded-lg bg-amber-100 hover:bg-amber-200 dark:bg-amber-950 text-amber-800 dark:text-amber-200 font-semibold cursor-pointer"
                >
                  ⏸️ 移入暂缓 (3)
                </button>
                <button
                  onClick={() => handleFlip(selectedItem)}
                  className="py-2 rounded-lg bg-sky-100 hover:bg-sky-200 dark:bg-sky-950 text-sky-800 dark:text-sky-200 font-semibold cursor-pointer"
                >
                  🔄 左右翻转 (F)
                </button>
              </div>

              <button
                onClick={() => handleSetStatus(selectedItem, 'unreviewed', inspectorNote)}
                className="w-full py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-300 flex items-center justify-center gap-1 cursor-pointer"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                重置未审
              </button>

              <div className="flex-1 flex flex-col gap-1.5 min-h-[140px]">
                <label className="font-medium text-slate-600 dark:text-slate-300">返修原因 / 备注（AI 审片结果也会写入此处）</label>
                <textarea
                  ref={inspectorNoteRef}
                  value={inspectorNote}
                  onChange={(e) => setInspectorNote(e.target.value)}
                  placeholder="例如：第 2 秒左手多指穿帮，需重新生成..."
                  className="flex-1 min-h-[120px] p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 resize-none outline-none focus:border-blue-500 text-xs leading-relaxed"
                />
                <button
                  onClick={() => {
                    const nextSt = inspectorNote.trim() && selectedItem.status === 'unreviewed' ? 'rework' : selectedItem.status;
                    handleSetStatus(selectedItem, nextSt, inspectorNote);
                    pushToast('💾 已保存备注', 'success', 1600);
                  }}
                  className="w-full py-2 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer"
                >
                  💾 保存备注
                </button>
              </div>

              <div className="grid grid-cols-2 gap-1.5 pt-2 border-t border-slate-100 dark:border-slate-800">
                <button
                  onClick={() => setLightboxPath(selectedItem.file_path)}
                  className="py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                >
                  🔍 大图播放
                </button>
                <button
                  onClick={() => {
                    if (window.flowcueNative?.revealPath) {
                      window.flowcueNative.revealPath(selectedItem.file_path);
                    } else {
                      api.qrReveal(selectedItem.file_path).catch(() => {});
                    }
                  }}
                  className="py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                >
                  📂 定位文件
                </button>
              </div>

              <button
                onClick={() => handleDelete(selectedItem)}
                className="w-full py-2 rounded-lg border border-rose-200 dark:border-rose-900 bg-rose-50 hover:bg-rose-100 dark:bg-rose-950/50 text-rose-700 dark:text-rose-300 font-semibold cursor-pointer"
              >
                🗑️ 移入回收站
              </button>
            </>
          )}
        </div>
      </div>

      {/* Drag-and-Drop Overlay */}
      {dragOver && (
        <div className="absolute inset-0 z-40 bg-blue-600/15 backdrop-blur-xs flex items-center justify-center pointer-events-none">
          <div className="px-6 py-4 rounded-2xl bg-white dark:bg-slate-900 shadow-2xl border-2 border-blue-500 text-blue-600 dark:text-blue-300 font-bold text-base flex items-center gap-2">
            <Sparkles className="w-5 h-5" />
            松开鼠标即可导入该视频文件夹至快速审核
          </div>
        </div>
      )}

      {/* HD Lightbox Modal (with note auto-save, speed, mute, Space play/pause, defer, reset, reveal & handle release) */}
      {lightboxItem && (
        <div
          className="fixed inset-0 z-50 bg-black/85 backdrop-blur-xs flex items-center justify-center p-6"
          onClick={() => {
            flushLbNote(lightboxItem);
            releaseLightboxVideo();
            setLightboxPath('');
          }}
        >
          <div
            className="bg-slate-950 border border-slate-800 rounded-2xl w-full max-w-5xl h-[90vh] flex flex-col overflow-hidden shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between text-white text-sm gap-3">
              <div className="flex items-center gap-2 truncate">
                <span className="font-bold">{lightboxItem.file_name}</span>
                <span className="text-xs text-slate-400">
                  ({lightboxIdx + 1}/{filteredItems.length}) · {lightboxItem.suite_name}
                </span>
                <span className="text-[11px] text-sky-300 font-mono">
                  {lightboxItem.duration > 0 ? `${lightboxItem.duration.toFixed(1)}s` : '—'} ·{' '}
                  {lightboxItem.width > 0 ? `${lightboxItem.width}×${lightboxItem.height}` : '—'}
                </span>
              </div>
              <div className="flex items-center gap-2 text-xs shrink-0">
                <select
                  value={lbSpeed}
                  onChange={(e) => {
                    const r = Number(e.target.value);
                    setLbSpeed(r);
                    if (lightboxVideoRef.current) lightboxVideoRef.current.playbackRate = r;
                  }}
                  className="bg-slate-900 border border-slate-700 rounded px-2 py-1 text-white"
                >
                  {[0.5, 1, 1.5, 2, 4].map((sp) => (
                    <option key={sp} value={sp}>{sp}x</option>
                  ))}
                </select>
                <button
                  onClick={() => {
                    const next = !lbMuted;
                    setLbMuted(next);
                    if (lightboxVideoRef.current) lightboxVideoRef.current.muted = next;
                  }}
                  className="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 cursor-pointer"
                >
                  {lbMuted ? '🔇 静音' : '🔊 有声'}
                </button>
                <button
                  onClick={() => api.qrReveal(lightboxItem.file_path).catch(() => {})}
                  className="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 cursor-pointer"
                >
                  📂 定位
                </button>
                <button
                  onClick={() => {
                    flushLbNote(lightboxItem);
                    releaseLightboxVideo();
                    setLightboxPath('');
                  }}
                  className="p-1 text-slate-400 hover:text-white cursor-pointer"
                >
                  <X className="w-5 h-5" />
                </button>
              </div>
            </div>

            <div className="flex-1 min-h-0 flex items-center justify-center bg-black relative">
              <button
                disabled={lightboxIdx <= 0}
                onClick={() => {
                  flushLbNote(lightboxItem);
                  if (lightboxIdx > 0) setLightboxPath(filteredItems[lightboxIdx - 1].file_path);
                }}
                className="absolute left-3 z-10 p-2 rounded-full bg-white/10 hover:bg-white/20 disabled:opacity-20 text-white cursor-pointer"
              >
                <ChevronLeft className="w-6 h-6" />
              </button>

              <video
                ref={(el) => {
                  lightboxVideoRef.current = el;
                  if (el) {
                    el.playbackRate = lbSpeed;
                    el.muted = lbMuted;
                  }
                }}
                key={lightboxItem.file_path + ':' + lightboxItem.mtime}
                src={mediaStreamUrl(lightboxItem.file_path, lightboxItem.mtime)}
                controls
                autoPlay
                loop
                className="max-h-full max-w-full object-contain"
              />

              <button
                disabled={lightboxIdx + 1 >= filteredItems.length}
                onClick={() => {
                  flushLbNote(lightboxItem);
                  if (lightboxIdx + 1 < filteredItems.length) setLightboxPath(filteredItems[lightboxIdx + 1].file_path);
                }}
                className="absolute right-3 z-10 p-2 rounded-full bg-white/10 hover:bg-white/20 disabled:opacity-20 text-white cursor-pointer"
              >
                <ChevronRight className="w-6 h-6" />
              </button>
            </div>

            <div className="px-4 py-3 border-t border-slate-800 space-y-2 text-xs text-slate-300">
              <div className="flex items-center gap-2">
                <input
                  value={lbNote}
                  onChange={(e) => setLbNote(e.target.value)}
                  onBlur={() => flushLbNote(lightboxItem)}
                  placeholder="返修/审片备注（切图或关闭时自动保存）..."
                  className="flex-1 px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-700 text-white placeholder-slate-500"
                />
                <span className="text-[11px] text-slate-500 shrink-0">Space 播停 · ←/→ 切图 · 1/2/3/F/Del</span>
              </div>
              <div className="flex items-center justify-end gap-2 flex-wrap">
                <button
                  onClick={() => handleSetStatus(lightboxItem, 'unreviewed', lbNote)}
                  className="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 cursor-pointer"
                >
                  ↺ 重置未审
                </button>
                <button
                  onClick={() => { releaseLightboxVideo(); handleDefer(lightboxItem); }}
                  className="px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-700 text-white font-semibold cursor-pointer"
                >
                  ⏸ 暂缓 (3)
                </button>
                <button
                  onClick={() => handleSetStatus(lightboxItem, 'approved', lbNote)}
                  className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer"
                >
                  ✅ 通过 (1)
                </button>
                <button
                  onClick={() => handleSetStatus(lightboxItem, 'rework', lbNote)}
                  className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold cursor-pointer"
                >
                  🔧 待返修 (2)
                </button>
                <button
                  onClick={() => { releaseLightboxVideo(); handleFlip(lightboxItem); }}
                  className="px-3 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-700 text-white font-semibold cursor-pointer"
                >
                  🔄 翻转 (F)
                </button>
                <button
                  onClick={() => { releaseLightboxVideo(); handleDelete(lightboxItem); }}
                  className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-rose-700 text-rose-300 hover:text-white font-semibold cursor-pointer"
                >
                  🗑️ 删除
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
      {suiteCtxMenu && (
        <div
          style={{ left: Math.min(suiteCtxMenu.x, window.innerWidth - 190), top: Math.min(suiteCtxMenu.y, window.innerHeight - 220) }}
          onClick={(e) => e.stopPropagation()}
          className="fixed z-50 w-44 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 shadow-xl py-1 text-xs"
        >
          <button
            onClick={async () => {
              const dir = suiteCtxMenu.suiteDir;
              setSuiteCtxMenu(null);
              const r = await api.qrAiAudit({ all_suites: false, suite_dirs: [dir], only_unreviewed: prefs.ai_only_unreviewed });
              pushToast(r.ok ? `🤖 已提交 AI 审核: ${suiteCtxMenu.suiteName}` : r.error || '提交失败', r.ok ? 'success' : 'warn');
            }}
            className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            🤖 AI 审核此套件
          </button>
          <button
            onClick={async () => {
              const dir = suiteCtxMenu.suiteDir;
              setSuiteCtxMenu(null);
              const r = await api.qrAiRework({ all_suites: false, suite_dirs: [dir] });
              pushToast(r.ok ? `🔧 已提交 AI 返修: ${suiteCtxMenu.suiteName}` : r.error || '提交失败', r.ok ? 'success' : 'warn');
            }}
            className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            🔧 AI 返修此套件
          </button>
          <button
            onClick={() => {
              const dir = suiteCtxMenu.suiteDir;
              setSuiteCtxMenu(null);
              api.qrReveal(dir);
            }}
            className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            📂 打开套件目录
          </button>
          <button
            onClick={async () => {
              const dir = suiteCtxMenu.suiteDir;
              setSuiteCtxMenu(null);
              await loadFolderPaths([dir], true);
            }}
            className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            🔄 刷新此套件
          </button>
          <button
            onClick={async () => {
              const dir = suiteCtxMenu.suiteDir;
              setSuiteCtxMenu(null);
              releaseActiveVideo();
              const data = await api.qrRemoveOrClear(dir);
              setPayload(data);
            }}
            className="w-full text-left px-3 py-1.5 hover:bg-slate-100 dark:hover:bg-slate-800 text-rose-600 cursor-pointer"
          >
            ❌ 从列表移除
          </button>
        </div>
      )}
    </div>
  );
};
