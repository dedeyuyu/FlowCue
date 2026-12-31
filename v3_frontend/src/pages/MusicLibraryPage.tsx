import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ChevronDown,
  ChevronUp,
  Crosshair,
  ExternalLink,
  FolderOpen,
  Globe,
  Music,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Send,
  Square,
  Star,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { api, mediaStreamUrl } from '../lib/api';
import { coreWs } from '../lib/ws';
import type { BgmTask, BgmTrack, GeminiMusicClient, MusicOverview } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

export const MusicLibraryPage: React.FC = () => {
  const { pushToast, lastMcpEvent } = useAppStore();

  const [overview, setOverview] = useState<MusicOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [tab, setTab] = useState<'library' | 'queue'>('library');
  const [search, setSearch] = useState('');
  const [activeTag, setActiveTag] = useState('');
  const [playingTrack, setPlayingTrack] = useState<{ title: string; path: string } | null>(null);
  const [bgmRunning, setBgmRunning] = useState(false);
  const [runLogs, setRunLogs] = useState<any[]>([]);
  const [geminiClients, setGeminiClients] = useState<GeminiMusicClient[]>([]);
  const [showLogs, setShowLogs] = useState(false);
  const [layoutMode, setLayoutMode] = useState<'lr' | 'tb'>('lr');

  // Gemini concurrency controls
  const [genGroup, setGenGroup] = useState('');
  const [genMaxParallel, setGenMaxParallel] = useState(2);
  const [genWarmupSec, setGenWarmupSec] = useState(25);

  // Track rename/retag modal
  const [editingTrack, setEditingTrack] = useState<{ path: string; title: string; tags: string[] } | null>(null);
  const [customTagInput, setCustomTagInput] = useState('');

  // Add / Edit task state
  const [newTitle, setNewTitle] = useState('');
  const [newPrompt, setNewPrompt] = useState('');
  const [newTags, setNewTags] = useState('');
  const [newLinkedDir, setNewLinkedDir] = useState('');
  const [selectedTaskIds, setSelectedTaskIds] = useState<string[]>([]);
  const [editingTask, setEditingTask] = useState<BgmTask | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const ov = await api.musicOverview();
      setOverview(ov);
      setGeminiClients(ov.gemini_clients || ov.run_state?.gemini_clients || []);
      if (ov.run_state) {
        setBgmRunning(Boolean(ov.run_state.is_running));
        setRunLogs(ov.run_state.logs || []);
      }
    } catch (e: any) {
      pushToast(`加载音乐与配乐库失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'bgm_state') {
        const rs = ev.data?.run_state;
        if (rs) {
          setBgmRunning(Boolean(rs.is_running));
          setRunLogs(rs.logs || []);
          if (Array.isArray(rs.gemini_clients)) {
            setGeminiClients(rs.gemini_clients);
          }
        }
        load();
      } else if (ev.type === 'client_connected' || ev.type === 'client_updated' || ev.type === 'client_disconnected') {
        load();
      }
    });
  }, [load]);

  useEffect(() => {
    if (lastMcpEvent && (lastMcpEvent.event === 'bgm_changed' || lastMcpEvent.event === 'music_changed' || lastMcpEvent.event === 'refresh_all')) {
      load();
    }
  }, [lastMcpEvent, load]);

  const presetTags = overview?.preset_tags || [];
  const allFilterTags = useMemo(() => {
    const s = new Set([...presetTags, ...(overview?.tags || [])]);
    return Array.from(s);
  }, [presetTags, overview?.tags]);

  const filteredTracks = useMemo(() => {
    const q = search.trim().toLowerCase();
    return (overview?.tracks || []).filter((t) => {
      const title = String(t.title || t.name || '').toLowerCase();
      const tags = (t.tags || []).map((x) => x.toLowerCase());
      if (activeTag === '__NONE__' && tags.length > 0) return false;
      if (activeTag && activeTag !== '__NONE__' && !tags.includes(activeTag.toLowerCase())) return false;
      if (!q) return true;
      return title.includes(q) || tags.some((x) => x.includes(q));
    });
  }, [overview, search, activeTag]);

  const handlePickRoot = async () => {
    const picked = window.flowcueNative?.pickFolder
      ? await window.flowcueNative.pickFolder({ title: '选择本地音乐库根目录', defaultPath: overview?.library_dir })
      : [];
    const dir = picked?.[0] || window.prompt('输入音乐库目录:', overview?.library_dir || '') || '';
    if (!dir.trim()) return;
    try {
      await api.musicSetRoot(dir.trim());
      pushToast('音乐库目录已切换', 'success');
      await load();
    } catch (e: any) {
      pushToast(`切换目录失败: ${e.message}`, 'error');
    }
  };

  const handleImportAudio = async () => {
    const picked = window.flowcueNative?.pickFiles
      ? await window.flowcueNative.pickFiles({
          title: '导入本地配乐音频 (MP3/WAV/M4A)',
          multi: true,
          filters: [{ name: '音频文件', extensions: ['mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac'] }],
        })
      : [];
    if (!picked.length) return;
    try {
      const res = await api.musicImport(picked);
      pushToast(`成功导入 ${res.imported} 首本地音乐`, 'success');
      await load();
    } catch (e: any) {
      pushToast(`导入失败: ${e.message}`, 'error');
    }
  };

  const handleSaveRenameTrack = async () => {
    if (!editingTrack || !editingTrack.title.trim()) return;
    try {
      await api.musicRenameTrack(editingTrack.path, editingTrack.title.trim(), editingTrack.tags);
      pushToast('已重命名并更新标签', 'success');
      setEditingTrack(null);
      await load();
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    }
  };

  const handleAddTask = async () => {
    if (!newTitle.trim() || !newPrompt.trim()) return pushToast('请填写曲目名称与音乐风格描述词', 'warn');
    try {
      const tags = newTags.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
      const sp = (overview?.story_projects || []).find((x) => x.project_dir === newLinkedDir);
      await api.musicAddTask(newTitle.trim(), newPrompt.trim(), tags, 60, sp?.name || '', sp?.project_dir || '');
      setNewTitle('');
      setNewPrompt('');
      setNewTags('');
      setNewLinkedDir('');
      pushToast('已添加到纯音乐生成队列', 'success');
      await load();
    } catch (e: any) {
      pushToast(`添加失败: ${e.message}`, 'error');
    }
  };

  const handleSaveTask = async () => {
    if (!editingTask) return;
    try {
      const sp = (overview?.story_projects || []).find((x) => x.project_dir === editingTask.linked_project_dir);
      await api.musicUpdateTask(editingTask.task_id, {
        title: editingTask.title,
        prompt: editingTask.prompt,
        tags: editingTask.tags,
        linked_project_dir: editingTask.linked_project_dir || '',
        linked_project_name: sp?.name || editingTask.linked_project_name || '',
      });
      pushToast('已更新音乐任务', 'success');
      setEditingTask(null);
      await load();
    } catch (e: any) {
      pushToast(`更新失败: ${e.message}`, 'error');
    }
  };

  const handleDispatch = async (autoLaunch: boolean) => {
    try {
      const res = await api.musicDispatchGemini({
        browser_group: genGroup,
        auto_launch: autoLaunch,
        max_parallel: genMaxParallel,
        warmup_sec: genWarmupSec,
      });
      if (!res.ok) pushToast(res.error || '派发失败', 'warn');
      else {
        setShowLogs(true);
        pushToast(res.message || `已派发 ${res.dispatched} 个配乐任务至 Gemini`, 'success');
      }
      await load();
    } catch (e: any) {
      pushToast(`派发失败: ${e.message}`, 'error');
    }
  };

  const handleOpenBrowser = async () => {
    try {
      const res = await api.musicOpenBrowser(genGroup);
      if (!res.ok) pushToast(res.error || '打开失败', 'warn');
      else pushToast(`已打开 Gemini 窗口: ${res.name || res.profile_id}`, 'success');
      await load();
    } catch (e: any) {
      pushToast(`打开失败: ${e.message}`, 'error');
    }
  };

  const handleLocateBrowser = async (cid: string) => {
    try {
      const res = await api.musicLocateBrowser(cid);
      if (res.ok) pushToast('已发送置顶激活指令', 'info', 1800);
      else pushToast('定位失败：连接已断开', 'warn');
    } catch (e: any) {
      pushToast(`定位失败: ${e.message}`, 'error');
    }
  };

  const handleCloseBrowser = async (cid: string) => {
    try {
      await api.musicCloseBrowsers([cid]);
      pushToast('已发送关窗指令', 'info');
      await load();
    } catch (e: any) {
      pushToast(`关窗失败: ${e.message}`, 'error');
    }
  };

  const onlinePrimaryCount = geminiClients.filter((c) => !c.secondary_tab).length;

  return (
    <div className="h-full flex flex-col overflow-hidden bg-slate-50 dark:bg-slate-950">
      {/* Toolbar */}
      <div className="shrink-0 px-4 py-2 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-2 text-xs">
        <div className="flex items-center gap-2 mr-1">
          <Music className="w-4 h-4 text-pink-600" />
          <h1 className="text-sm font-bold">音乐与配乐库</h1>
        </div>

        <div className="flex rounded-lg bg-slate-100 dark:bg-slate-800 p-0.5">
          <button
            onClick={() => setTab('library')}
            className={`px-3 py-1 rounded-md font-semibold cursor-pointer ${tab === 'library' ? 'bg-white dark:bg-slate-700 shadow-xs' : 'text-slate-500'}`}
          >
            📚 配乐库 ({overview?.tracks.length || 0})
          </button>
          <button
            onClick={() => setTab('queue')}
            className={`px-3 py-1 rounded-md font-semibold cursor-pointer ${tab === 'queue' ? 'bg-white dark:bg-slate-700 shadow-xs' : 'text-slate-500'}`}
          >
            🎵 生成音乐 ({overview?.tasks.length || 0})
          </button>
        </div>

        {tab === 'library' ? (
          <>
            <button onClick={handleImportAudio} className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-pink-600 hover:bg-pink-700 text-white font-medium cursor-pointer">
              <Upload className="w-3.5 h-3.5" /> 导入音频
            </button>
            <button onClick={handlePickRoot} className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer" title={overview?.library_dir}>
              <FolderOpen className="w-3.5 h-3.5 text-amber-500" /> 切换目录
            </button>
            {overview?.library_dir && (
              <button onClick={() => window.flowcueNative?.revealPath?.(overview.library_dir) || api.qrReveal(overview.library_dir)} className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                <ExternalLink className="w-3.5 h-3.5" /> 打开目录
              </button>
            )}
          </>
        ) : (
          <div className="flex items-center gap-1.5 flex-wrap">
            <select
              value={genGroup}
              onChange={(e) => setGenGroup(e.target.value)}
              className="px-2 py-1 rounded-lg border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700"
            >
              <option value="">全部在线</option>
              {(overview?.browser_groups || []).map((g) => <option key={g} value={g}>{g}</option>)}
            </select>
            <button onClick={handleOpenBrowser} className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-sky-600 hover:bg-sky-700 text-white font-medium cursor-pointer">
              <Globe className="w-3.5 h-3.5" /> 打开 Gemini
            </button>
            {!bgmRunning ? (
              <>
                <button
                  onClick={() => handleDispatch(false)}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-medium cursor-pointer"
                  title="优先在已打开的在线 Gemini 窗口上直接开始生成（不重复开新窗）"
                >
                  <Send className="w-3.5 h-3.5" /> 一键开始 (在线 {onlinePrimaryCount})
                </button>
                <button
                  onClick={() => handleDispatch(true)}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-teal-600 hover:bg-teal-700 text-white font-medium cursor-pointer"
                  title="自动从分组拉起窗口并行生成，完单/异常自动关窗补位"
                >
                  <Globe className="w-3.5 h-3.5" /> 单窗并发
                </button>
              </>
            ) : (
              <button
                onClick={async () => {
                  const res = await api.musicStopGemini();
                  pushToast(`已停止配乐队列（回收 ${res.reverted} 首）`, 'info');
                  setBgmRunning(false);
                  await load();
                }}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-rose-600 text-white font-medium cursor-pointer"
              >
                <Square className="w-3.5 h-3.5" /> 停止生乐
              </button>
            )}
            <button onClick={async () => { const r = await api.musicRetryFailed(); pushToast(`已重置 ${r.reset_count} 首失败/卡住任务`, 'info'); await load(); }} className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
              <RotateCcw className="w-3.5 h-3.5" /> 重试失败
            </button>
            {selectedTaskIds.length > 0 && (
              <button
                onClick={async () => {
                  await api.musicDeleteTasks(selectedTaskIds);
                  setSelectedTaskIds([]);
                  await load();
                }}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-rose-50 text-rose-700 border border-rose-200 cursor-pointer"
              >
                <Trash2 className="w-3.5 h-3.5" /> 删除 ({selectedTaskIds.length})
              </button>
            )}
            <button
              onClick={() => setLayoutMode((m) => (m === 'lr' ? 'tb' : 'lr'))}
              className="px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
            >
              {layoutMode === 'lr' ? '⬓ 上下' : '◫ 左右'}
            </button>
          </div>
        )}

        <button onClick={load} disabled={loading} className="ml-auto p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      {tab === 'library' ? (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
          <div className="shrink-0 px-4 py-2 bg-white/80 dark:bg-slate-900/80 border-b border-slate-100 dark:border-slate-800 flex flex-wrap items-center gap-1.5 text-xs">
            <div className="relative w-56">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2" />
              <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="搜索曲名或标签..." className="w-full pl-8 pr-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
            </div>
            <button onClick={() => setActiveTag('')} className={`px-2 py-0.5 rounded-full cursor-pointer ${!activeTag ? 'bg-pink-600 text-white font-semibold' : 'bg-slate-100 dark:bg-slate-800 text-slate-600'}`}>全部</button>
            {allFilterTags.map((tg) => (
              <button key={tg} onClick={() => setActiveTag(tg === activeTag ? '' : tg)} className={`px-2 py-0.5 rounded-full cursor-pointer ${activeTag === tg ? 'bg-pink-600 text-white font-semibold' : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300'}`}>
                #{tg}
              </button>
            ))}
            <button onClick={() => setActiveTag(activeTag === '__NONE__' ? '' : '__NONE__')} className={`px-2 py-0.5 rounded-full cursor-pointer ${activeTag === '__NONE__' ? 'bg-slate-800 text-white font-semibold' : 'bg-slate-100 dark:bg-slate-800 text-slate-500'}`}>
              未分类
            </button>
          </div>

          <div className="flex-1 overflow-y-auto p-3 space-y-1.5">
            {filteredTracks.map((t: BgmTrack) => {
              const fp = String(t.path || t.file_path || '');
              const title = String(t.title || t.name || fp.split(/[\\/]/).pop() || '未命名');
              const isPlaying = playingTrack?.path === fp;
              return (
                <div key={fp} className={`px-3 py-2 rounded-xl border bg-white dark:bg-slate-900 flex items-center gap-2.5 ${isPlaying ? 'border-pink-400 bg-pink-50/40 dark:bg-pink-950/30' : 'border-slate-200 dark:border-slate-800'}`}>
                  <button onClick={() => setPlayingTrack({ title, path: fp })} className="w-8 h-8 rounded-full bg-pink-600 hover:bg-pink-700 text-white flex items-center justify-center shrink-0 cursor-pointer">
                    <Play className="w-3.5 h-3.5 ml-0.5" />
                  </button>
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-bold truncate">{title}</div>
                    <div className="mt-0.5 flex items-center gap-1 flex-wrap text-[10px]">
                      {(t.tags || []).map((tg) => (
                        <span key={tg} className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-500">#{tg}</span>
                      ))}
                      {(t.duration_sec ?? t.duration) ? <span className="text-slate-400">{Math.round(Number(t.duration_sec ?? t.duration))}s</span> : null}
                    </div>
                  </div>
                  <button onClick={() => setEditingTrack({ path: fp, title, tags: [...(t.tags || [])] })} title="重命名/改标签" className="p-1.5 rounded-lg text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
                    <Pencil className="w-3.5 h-3.5" />
                  </button>
                  <button onClick={() => window.flowcueNative?.revealPath?.(fp) || api.qrReveal(fp)} title="定位文件" className="p-1.5 rounded-lg text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
                    <ExternalLink className="w-3.5 h-3.5" />
                  </button>
                  <button onClick={() => api.musicToggleFav(fp).then(load)} className={`p-1.5 rounded-lg hover:bg-slate-100 cursor-pointer ${t.favorite ? 'text-amber-500' : 'text-slate-300'}`}>
                    <Star className="w-4 h-4" fill={t.favorite ? 'currentColor' : 'none'} />
                  </button>
                  <button onClick={() => window.confirm(`确认删除「${title}」？`) && api.musicDeleteTrack(fp).then(load)} className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 cursor-pointer">
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              );
            })}
            {filteredTracks.length === 0 && <div className="text-center text-xs text-slate-400 py-14">音乐库暂无匹配音频</div>}
          </div>

          {playingTrack && (
            <div className="shrink-0 px-4 py-2 bg-slate-900 text-white border-t border-slate-800 flex items-center gap-4">
              <div className="text-xs font-semibold truncate max-w-xs">🎵 {playingTrack.title}</div>
              <audio key={playingTrack.path} src={mediaStreamUrl(playingTrack.path)} controls autoPlay className="flex-1 h-8" />
            </div>
          )}
        </div>
      ) : (
        <div className="flex-1 min-h-0 flex flex-col overflow-hidden p-3 gap-2.5 text-xs">
          {/* Concurrency Parameter Strip */}
          <div className="shrink-0 px-3 py-2 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-3">
            <span className="font-bold text-teal-600">⚙️ 并发参数:</span>
            <label className="inline-flex items-center gap-1">
              最大并发:
              <input type="number" min={1} max={12} value={genMaxParallel} onChange={(e) => setGenMaxParallel(Number(e.target.value) || 2)} className="w-12 px-1 py-0.5 rounded border text-center bg-slate-50 dark:bg-slate-800" />
            </label>
            <label className="inline-flex items-center gap-1">
              预热(s):
              <input type="number" min={0} max={180} value={genWarmupSec} onChange={(e) => setGenWarmupSec(Number(e.target.value) || 0)} className="w-14 px-1 py-0.5 rounded border text-center bg-slate-50 dark:bg-slate-800" />
            </label>
            <span className="text-slate-500">
              在线主窗: <b className="text-emerald-600">{onlinePrimaryCount}</b> · 队列: <b>{overview?.tasks.length || 0}</b> 首
            </span>
            <button onClick={() => setShowLogs((v) => !v)} className="ml-auto inline-flex items-center gap-1 text-slate-500 cursor-pointer">
              {showLogs ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronUp className="w-3.5 h-3.5" />} 实时日志 ({runLogs.length})
            </button>
          </div>

          {/* Dual Pane: Online Gemini Browsers + Generation Queue (Hosted Parity) */}
          <div className={`flex-1 min-h-0 flex gap-3 overflow-hidden ${layoutMode === 'lr' ? 'flex-row' : 'flex-col'}`}>
            {/* Left/Top: Online Gemini Browsers */}
            <div className={`${layoutMode === 'lr' ? 'w-[42%]' : 'h-[40%]'} flex flex-col min-h-0 bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 overflow-hidden`}>
              <div className="shrink-0 px-3 py-2 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between font-bold">
                <span>🌐 在线 Gemini 浏览器 ({geminiClients.length})</span>
                <span className="text-[10px] font-normal text-slate-400">双击行置顶激活窗口</span>
              </div>
              <div className="flex-1 overflow-y-auto">
                <table className="w-full text-left border-collapse">
                  <thead className="sticky top-0 bg-slate-100 dark:bg-slate-800 text-[11px] text-slate-500">
                    <tr>
                      <th className="px-2 py-1.5">状态</th>
                      <th className="px-2 py-1.5">浏览器 / 账号</th>
                      <th className="px-2 py-1.5">当前任务</th>
                      <th className="px-2 py-1.5 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {geminiClients.map((c) => {
                      const stBadge = c.secondary_tab
                        ? { text: '副标签', cls: 'bg-amber-100 text-amber-700' }
                        : c.status === 'isolated'
                        ? { text: '已隔离', cls: 'bg-rose-100 text-rose-700' }
                        : c.logged_in === false
                        ? { text: '未登录', cls: 'bg-rose-100 text-rose-700' }
                        : c.active_task_id
                        ? { text: '生成中', cls: 'bg-blue-100 text-blue-700' }
                        : { text: '就绪', cls: 'bg-emerald-100 text-emerald-700' };
                      return (
                        <tr
                          key={c.client_id}
                          onDoubleClick={() => handleLocateBrowser(c.client_id)}
                          className="border-t border-slate-100 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800/50 cursor-pointer"
                          title="双击置顶激活此 Gemini 浏览器"
                        >
                          <td className="px-2 py-1.5 whitespace-nowrap">
                            <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${stBadge.cls}`}>{stBadge.text}</span>
                          </td>
                          <td className="px-2 py-1.5 min-w-0">
                            <div className="font-semibold truncate max-w-[160px]">{c.name || c.instance_id || c.client_id}</div>
                            <div className="text-[10px] text-slate-400 truncate max-w-[160px]">{c.email || c.profile || c.client_id}</div>
                          </td>
                          <td className="px-2 py-1.5 max-w-[140px]">
                            <div className="truncate">{c.active_task_title || '—'}</div>
                            {c.progress_text && <div className="text-[10px] text-blue-500 truncate">{c.progress_text}</div>}
                          </td>
                          <td className="px-2 py-1.5 text-right whitespace-nowrap">
                            <button onClick={(e) => { e.stopPropagation(); handleLocateBrowser(c.client_id); }} title="置顶激活" className="p-1 rounded hover:bg-amber-50 text-amber-600 cursor-pointer">
                              <Crosshair className="w-3.5 h-3.5" />
                            </button>
                            <button onClick={(e) => { e.stopPropagation(); handleCloseBrowser(c.client_id); }} title="关闭浏览器" className="p-1 rounded hover:bg-rose-50 text-rose-600 cursor-pointer">
                              <X className="w-3.5 h-3.5" />
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                    {geminiClients.length === 0 && (
                      <tr>
                        <td colSpan={4} className="text-center text-slate-400 py-10">
                          暂无在线 Gemini 浏览器，请点「打开 Gemini」或「单窗并发」
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>

            {/* Right/Bottom: Queue & Add Task */}
            <div className="flex-1 min-h-0 flex flex-col gap-2 overflow-hidden">
              <div className="shrink-0 bg-white dark:bg-slate-900 p-2.5 rounded-xl border border-slate-200 dark:border-slate-800 space-y-1.5">
                <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                  <input value={newTitle} onChange={(e) => setNewTitle(e.target.value)} placeholder="曲目名称" className="px-2 py-1 rounded-lg border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700" />
                  <input value={newTags} onChange={(e) => setNewTags(e.target.value)} placeholder="标签（逗号分隔）" className="px-2 py-1 rounded-lg border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700" />
                  <select value={newLinkedDir} onChange={(e) => setNewLinkedDir(e.target.value)} className="px-2 py-1 rounded-lg border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700">
                    <option value="">（可选）绑定故事项目</option>
                    {(overview?.story_projects || []).map((sp) => <option key={sp.project_dir} value={sp.project_dir}>{sp.name}</option>)}
                  </select>
                </div>
                <div className="flex gap-2">
                  <input value={newPrompt} onChange={(e) => setNewPrompt(e.target.value)} placeholder="英文纯音乐描述词（instrumental only, no vocals...）" className="flex-1 px-2 py-1 rounded-lg border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700" />
                  <button onClick={handleAddTask} className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-pink-600 text-white font-semibold cursor-pointer">
                    <Plus className="w-3.5 h-3.5" /> 加入队列
                  </button>
                </div>
              </div>

              <div className="flex-1 overflow-y-auto space-y-1.5">
                {(overview?.tasks || []).map((tk) => (
                  <div key={tk.task_id} className="p-2.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex items-start gap-2">
                    <input
                      type="checkbox"
                      checked={selectedTaskIds.includes(tk.task_id)}
                      onChange={() => setSelectedTaskIds((prev) => (prev.includes(tk.task_id) ? prev.filter((x) => x !== tk.task_id) : [...prev, tk.task_id]))}
                      className="mt-1 accent-blue-600"
                    />
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className="font-bold">{tk.title}</span>
                        <span className={`text-[10px] px-1.5 py-0.5 rounded font-semibold ${tk.status === 'done' ? 'bg-emerald-100 text-emerald-700' : tk.status === 'running' ? 'bg-blue-100 text-blue-700' : tk.status === 'failed' ? 'bg-rose-100 text-rose-700' : 'bg-slate-100 text-slate-600'}`}>
                          {tk.status}
                        </span>
                        {(tk.tags || []).map((tg) => <span key={tg} className="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-500">#{tg}</span>)}
                        {tk.linked_project_name && <span className="text-[10px] text-indigo-500">🔗 {tk.linked_project_name}</span>}
                      </div>
                      <div className="text-[11px] text-slate-500 line-clamp-1">{tk.prompt}</div>
                      {(tk.error || tk.progress_text) && <div className={`text-[11px] ${tk.error ? 'text-rose-500' : 'text-blue-500'}`}>{tk.error || tk.progress_text}</div>}
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      {tk.output_path && (
                        <button onClick={() => setPlayingTrack({ title: tk.title, path: tk.output_path! })} className="p-1 rounded-lg bg-pink-50 text-pink-600 cursor-pointer"><Play className="w-3.5 h-3.5" /></button>
                      )}
                      <button onClick={() => setEditingTask(tk)} className="p-1 rounded-lg text-slate-500 hover:bg-slate-100 cursor-pointer"><Pencil className="w-3.5 h-3.5" /></button>
                      <button onClick={() => api.musicDeleteTasks([tk.task_id]).then(load)} className="p-1 rounded-lg text-slate-400 hover:text-rose-600 cursor-pointer"><Trash2 className="w-3.5 h-3.5" /></button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {showLogs && (
            <div className="shrink-0 max-h-28 overflow-y-auto p-2 rounded-lg bg-slate-950 text-slate-300 font-mono text-[11px] space-y-0.5">
              {runLogs.map((lg, i) => <div key={i}><span className="text-slate-500 mr-2">[{lg.ts}]</span>{lg.text}</div>)}
              {runLogs.length === 0 && <div className="text-slate-500">暂无运行日志</div>}
            </div>
          )}

          {playingTrack && (
            <div className="shrink-0 px-4 py-1.5 rounded-xl bg-slate-900 text-white flex items-center gap-3">
              <span className="text-xs font-semibold truncate max-w-xs">🎵 {playingTrack.title}</span>
              <audio key={playingTrack.path} src={mediaStreamUrl(playingTrack.path)} controls autoPlay className="flex-1 h-8" />
            </div>
          )}
        </div>
      )}

      {/* Track Rename & Retag Modal */}
      {editingTrack && (
        <div onClick={() => setEditingTrack(null)} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
          <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 rounded-2xl border p-4 w-full max-w-md space-y-3 text-xs">
            <div className="flex items-center justify-between font-bold text-sm">
              <span>重命名与情绪标签</span>
              <button onClick={() => setEditingTrack(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <input value={editingTrack.title} onChange={(e) => setEditingTrack({ ...editingTrack, title: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
            <div className="flex flex-wrap gap-1.5">
              {presetTags.map((tg) => {
                const on = editingTrack.tags.includes(tg);
                return (
                  <button
                    key={tg}
                    onClick={() => setEditingTrack({ ...editingTrack, tags: on ? editingTrack.tags.filter((x) => x !== tg) : [...editingTrack.tags, tg] })}
                    className={`px-2 py-0.5 rounded-full border cursor-pointer ${on ? 'bg-pink-600 text-white border-pink-600' : 'bg-slate-50 dark:bg-slate-800'}`}
                  >
                    #{tg}
                  </button>
                );
              })}
            </div>
            <div className="flex gap-1.5">
              <input value={customTagInput} onChange={(e) => setCustomTagInput(e.target.value)} placeholder="添加自定义标签..." className="flex-1 px-2 py-1 rounded border bg-slate-50 dark:bg-slate-800" />
              <button
                onClick={() => {
                  const v = customTagInput.trim();
                  if (v && !editingTrack.tags.includes(v)) setEditingTrack({ ...editingTrack, tags: [...editingTrack.tags, v] });
                  setCustomTagInput('');
                }}
                className="px-2.5 py-1 rounded bg-slate-800 text-white cursor-pointer"
              >
                添加
              </button>
            </div>
            <div className="flex justify-end gap-2">
              <button onClick={() => setEditingTrack(null)} className="px-3 py-1.5 rounded-lg border cursor-pointer">取消</button>
              <button onClick={handleSaveRenameTrack} className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer"><Save className="w-3.5 h-3.5" /> 保存</button>
            </div>
          </div>
        </div>
      )}

      {/* Task Edit Modal */}
      {editingTask && (
        <div onClick={() => setEditingTask(null)} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
          <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 rounded-2xl border p-4 w-full max-w-lg space-y-3 text-xs">
            <div className="flex items-center justify-between font-bold text-sm">
              <span>编辑配乐任务</span>
              <button onClick={() => setEditingTask(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <input value={editingTask.title} onChange={(e) => setEditingTask({ ...editingTask, title: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
            <input value={(editingTask.tags || []).join(', ')} onChange={(e) => setEditingTask({ ...editingTask, tags: e.target.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean) })} placeholder="标签逗号分隔" className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800" />
            <select value={editingTask.linked_project_dir || ''} onChange={(e) => setEditingTask({ ...editingTask, linked_project_dir: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border bg-slate-50 dark:bg-slate-800">
              <option value="">不绑定故事项目</option>
              {(overview?.story_projects || []).map((sp) => <option key={sp.project_dir} value={sp.project_dir}>{sp.name}</option>)}
            </select>
            <textarea rows={4} value={editingTask.prompt} onChange={(e) => setEditingTask({ ...editingTask, prompt: e.target.value })} className="w-full p-2.5 rounded-lg border bg-slate-50 dark:bg-slate-950" />
            <div className="flex justify-end gap-2">
              <button onClick={() => setEditingTask(null)} className="px-3 py-1.5 rounded-lg border cursor-pointer">取消</button>
              <button onClick={handleSaveTask} className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer"><Save className="w-3.5 h-3.5" /> 保存</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
