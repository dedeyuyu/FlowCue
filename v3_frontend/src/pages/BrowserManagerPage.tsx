import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import {
  Crosshair,
  Eraser,
  ExternalLink,
  Globe,
  Link2Off,
  Lock,
  Palette,
  Pencil,
  Pin,
  Play,
  Plus,
  RefreshCw,
  ScanSearch,
  Search,
  Settings2,
  Square,
  Tag,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { CloseConfirmModal, type CloseCandidate } from '../components/modals/CloseConfirmModal';
import { AddBrowserModal, LaunchVidsBatchModal, WebSettingsModal } from '../components/browsers/BrowserModals';
import { coreWs } from '../lib/ws';
import type { BrowserOverview, BrowserProfileRow } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

type QuotaFilterId =
  | 'all'
  | 'online'
  | 'offline'
  | 'leased'
  | 'flow_avail'
  | 'flow_zero'
  | 'flow_untested'
  | 'vids_avail'
  | 'vids_exhausted'
  | 'vids_pro'
  | 'gpt_avail'
  | 'gpt_cooldown'
  | 'muse_avail'
  | 'muse_cooldown'
  | 'dola_avail'
  | 'rh_logged';

const QUOTA_FILTERS: { id: QuotaFilterId; label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'online', label: '在线' },
  { id: 'offline', label: '离线' },
  { id: 'leased', label: '被占用' },
  { id: 'flow_avail', label: 'Flow有分' },
  { id: 'flow_zero', label: 'Flow无分' },
  { id: 'flow_untested', label: 'Flow未测' },
  { id: 'vids_avail', label: 'Vids可用' },
  { id: 'vids_exhausted', label: 'Vids满额' },
  { id: 'vids_pro', label: 'Vids Pro' },
  { id: 'gpt_avail', label: 'GPT可用' },
  { id: 'gpt_cooldown', label: 'GPT冷却' },
  { id: 'muse_avail', label: 'Muse可用' },
  { id: 'muse_cooldown', label: 'Muse冷却' },
  { id: 'dola_avail', label: 'Dola可用' },
  { id: 'rh_logged', label: 'RH已登' },
];

const GROUP_PALETTE = ['#2563EB', '#059669', '#D97706', '#DC2626', '#7C3AED', '#DB2777', '#0891B2', '#475569'];

function matchQuotaFilter(p: BrowserProfileRow, f: QuotaFilterId): boolean {
  const qs = p.quota_summary || {};
  const livePts = p.online_clients.find((c) => c.points_known)?.remaining_points;
  const fPts = livePts !== undefined ? Number(livePts) : (p.flow_points !== undefined && p.flow_points !== null ? Number(p.flow_points) : null);
  const fState = fPts !== null ? (fPts > 0 ? 'available' : 'exhausted') : (qs.flow?.state || 'untested');
  const vState = qs.vids?.state || p.vids_status || 'available';
  const gState = qs.gpt?.state || 'untested';
  const mState = qs.muse?.state || 'available';
  const dState = qs.dola?.state || 'available';
  const rState = qs.rh?.state || 'untested';

  switch (f) {
    case 'all': return true;
    case 'online': return p.is_online;
    case 'offline': return !p.is_online;
    case 'leased': return Boolean(p.leased_by);
    case 'flow_avail': return fState === 'available';
    case 'flow_zero': return fState === 'exhausted';
    case 'flow_untested': return fState === 'untested';
    case 'vids_avail': return vState === 'available';
    case 'vids_exhausted': return vState === 'exhausted';
    case 'vids_pro': return Boolean(p.vids_is_pro || qs.vids?.is_pro);
    case 'gpt_avail': return gState === 'available' || gState === 'pro_unlimited' || gState === 'untested';
    case 'gpt_cooldown': return gState === 'cooldown' || gState === 'exhausted' || gState === 'not_logged_in';
    case 'muse_avail': return mState === 'available';
    case 'muse_cooldown': return mState === 'cooldown' || mState === 'not_logged_in';
    case 'dola_avail': return dState === 'available';
    case 'rh_logged': return rState === 'available' || rState === 'used';
    default: return true;
  }
}

function fmtRemShort(sec: number): string {
  if (!sec || sec <= 0) return '';
  if (sec >= 3600) return `${Math.ceil(sec / 3600)}h`;
  return `${Math.ceil(sec / 60)}m`;
}

const LAUNCH_BUTTONS: { target: string; label: string; cls: string }[] = [
  { target: 'flow', label: '🌊 打开 Flow', cls: 'bg-blue-600 hover:bg-blue-700 text-white' },
  { target: 'vids', label: '🎬 打开 Vids', cls: 'bg-orange-600 hover:bg-orange-700 text-white' },
  { target: 'gpt', label: '🎨 打开 GPT', cls: 'bg-emerald-600 hover:bg-emerald-700 text-white' },
  { target: 'muse', label: '🎵 打开 Muse', cls: 'bg-indigo-600 hover:bg-indigo-700 text-white' },
  { target: 'dola', label: '🌱 打开 Dola', cls: 'bg-sky-600 hover:bg-sky-700 text-white' },
  { target: 'pixverse', label: '🎞️ 打开 PixVerse', cls: 'bg-pink-600 hover:bg-pink-700 text-white' },
  { target: 'runninghub', label: '⚡ 打开 RH', cls: 'bg-purple-600 hover:bg-purple-700 text-white' },
];

export const BrowserManagerPage: React.FC = () => {
  const { pushToast } = useAppStore();

  const [overview, setOverview] = useState<BrowserOverview | null>(null);
  const [activeGroup, setActiveGroup] = useState<string>('全部');
  const [quotaFilter, setQuotaFilter] = useState<QuotaFilterId>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [lastClickedIdx, setLastClickedIdx] = useState<number>(-1);
  const [customUrl, setCustomUrl] = useState('');
  const [targetGroupOp, setTargetGroupOp] = useState('');
  const [loading, setLoading] = useState(false);
  const [launching, setLaunching] = useState(false);
  const [closeCandidates, setCloseCandidates] = useState<CloseCandidate[] | null>(null);
  const [editingProfile, setEditingProfile] = useState<BrowserProfileRow | null>(null);
  const [showAddModal, setShowAddModal] = useState(false);
  const [showWebModal, setShowWebModal] = useState(false);
  const [showVidsBatchModal, setShowVidsBatchModal] = useState(false);
  const [showVidsLimitsModal, setShowVidsLimitsModal] = useState(false);
  const [vidsNormalLim, setVidsNormalLim] = useState(25);
  const [vidsProLim, setVidsProLim] = useState(150);

  const listRef = useRef<HTMLDivElement | null>(null);

  const loadData = useCallback(async () => {
    try {
      const data = await api.bmOverview();
      setOverview(data);
      if (data.vids_limits) {
        setVidsNormalLim(data.vids_limits.normal);
        setVidsProLim(data.vids_limits.pro);
      }
      if (!targetGroupOp && data.groups.length > 0) {
        setTargetGroupOp(data.groups[0].name);
      }
    } catch (e: any) {
      pushToast(`加载浏览器管理失败: ${e.message}`, 'error');
    }
  }, [pushToast, targetGroupOp]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'client_connected' || ev.type === 'client_updated' || ev.type === 'client_disconnected') {
        loadData();
      }
    });
  }, [loadData]);

  const groupScopedProfiles = useMemo(() => {
    return (overview?.profiles || []).filter((p) => {
      if (activeGroup !== '全部' && !p.groups.includes(activeGroup)) return false;
      return true;
    });
  }, [overview?.profiles, activeGroup]);

  const filterCounts = useMemo(() => {
    const counts: Record<QuotaFilterId, number> = {} as Record<QuotaFilterId, number>;
    for (const f of QUOTA_FILTERS) {
      counts[f.id] = groupScopedProfiles.filter((p) => matchQuotaFilter(p, f.id)).length;
    }
    return counts;
  }, [groupScopedProfiles]);

  const filteredProfiles = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return groupScopedProfiles.filter((p) => {
      if (!matchQuotaFilter(p, quotaFilter)) return false;
      if (q) {
        const hay = `${p.display_name} ${p.email || ''} ${p.instance_id || ''} ${p.profile_dir} ${p.notes || ''} ${p.groups.join(' ')} ${p.leased_by || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [groupScopedProfiles, quotaFilter, searchQuery]);

  const rowVirtualizer = useVirtualizer({
    count: filteredProfiles.length,
    getScrollElement: () => listRef.current,
    estimateSize: () => 62,
    overscan: 8,
  });

  const handleToggleRow = (idx: number, pid: string, shiftKey: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (shiftKey && lastClickedIdx >= 0 && lastClickedIdx < filteredProfiles.length) {
        const [a, b] = idx < lastClickedIdx ? [idx, lastClickedIdx] : [lastClickedIdx, idx];
        for (let i = a; i <= b; i++) {
          next.add(filteredProfiles[i].id);
        }
      } else {
        if (next.has(pid)) next.delete(pid);
        else next.add(pid);
      }
      return next;
    });
    setLastClickedIdx(idx);
  };

  const handleLaunch = async (target: string, overrideIds?: string[]) => {
    const ids = overrideIds || Array.from(selectedIds);
    if (!ids.length) {
      pushToast('请先勾选至少一个浏览器分身', 'warn');
      return;
    }
    if (target === 'custom' && !customUrl.trim()) {
      pushToast('请先输入自定义网址', 'warn');
      return;
    }
    setLaunching(true);
    try {
      const res = await api.bmLaunch(ids, target, customUrl.trim());
      pushToast(
        `🚀 已启动 ${res.launched} 个浏览器 (${target.toUpperCase()})${res.failed.length ? ` · 失败 ${res.failed.length}` : ''}`,
        res.failed.length ? 'warn' : 'success',
      );
    } catch (e: any) {
      pushToast(`启动失败: ${e.message}`, 'error');
    } finally {
      setLaunching(false);
    }
  };

  const handleCloseSelected = async (overrideIds?: string[]) => {
    const ids = overrideIds || Array.from(selectedIds);
    if (!ids.length) {
      pushToast('请先勾选要关闭的浏览器分身', 'warn');
      return;
    }
    const cands: CloseCandidate[] = (overview?.profiles || [])
      .filter((p) => ids.includes(p.id))
      .map((p) => ({
        id: p.id,
        label: p.display_name || p.id,
        email: p.email || '',
        points: p.flow_points ?? null,
        busy: (p.online_clients || []).some((c) => c.status === 'busy'),
      }));
    setCloseCandidates(cands);
  };

  const handleDeleteProfiles = async (ids: string[]) => {
    if (!ids.length) {
      pushToast('请先勾选要删除的浏览器分身记录', 'warn');
      return;
    }
    if (!window.confirm(`确定从 FlowCue 列表删除这 ${ids.length} 个分身记录吗？（不会删除电脑上的浏览器用户数据目录）`)) {
      return;
    }
    try {
      const res = await api.bmDeleteProfiles(ids);
      setOverview(res.overview);
      setSelectedIds((prev) => {
        const next = new Set(prev);
        for (const id of ids) next.delete(id);
        return next;
      });
      pushToast(`🗑 已删除 ${res.removed ?? ids.length} 个分身记录`, 'info');
    } catch (e: any) {
      pushToast(`删除分身失败: ${e.message}`, 'error');
    }
  };

  const handleCreateGroup = async () => {
    const name = window.prompt('输入新分组名称（例如：Vids分组 / Muse分组 / Dola分组 / PixVerse分组）：', '');
    if (!name || !name.trim()) return;
    const res = await api.bmCreateGroup(name.trim());
    setOverview(res.overview);
    setTargetGroupOp(name.trim());
    pushToast(`✅ 已添加分组：${name.trim()}`, 'success');
  };

  const handleRenameGroup = async (oldName: string) => {
    const newName = window.prompt(`重命名分组「${oldName}」为：`, oldName);
    if (!newName || !newName.trim() || newName.trim() === oldName) return;
    try {
      const res = await api.bmRenameGroup(oldName, newName.trim());
      setOverview(res.overview);
      if (activeGroup === oldName) setActiveGroup(newName.trim());
      if (targetGroupOp === oldName) setTargetGroupOp(newName.trim());
      pushToast(`✏️ 已将分组「${oldName}」重命名为「${newName.trim()}」`, 'success');
    } catch (e: any) {
      pushToast(`重命名失败: ${e.message}`, 'error');
    }
  };

  const handleDeleteGroup = async (name: string) => {
    if (!window.confirm(`确定删除分组「${name}」吗？（分身本身不会被删除）`)) return;
    try {
      const res = await api.bmDeleteGroup(name);
      setOverview(res.overview);
      if (activeGroup === name) setActiveGroup('全部');
      if (targetGroupOp === name) setTargetGroupOp(res.overview.groups[0]?.name || '');
      pushToast(`🗑 已删除分组：${name}`, 'info');
    } catch (e: any) {
      pushToast(`删除分组失败: ${e.message}`, 'error');
    }
  };

  const handleCycleGroupColor = async (name: string) => {
    const cur = groupColors[name] || GROUP_PALETTE[0];
    const idx = GROUP_PALETTE.findIndex((c) => c.toLowerCase() === cur.toLowerCase());
    const next = GROUP_PALETTE[(idx + 1) % GROUP_PALETTE.length];
    try {
      const res = await api.bmSetGroupColor(name, next);
      setOverview(res.overview);
      pushToast(`🎨 已更新分组「${name}」颜色`, 'success', 1400);
    } catch (e: any) {
      pushToast(`改色失败: ${e.message}`, 'error');
    }
  };

  const groupColors = useMemo(() => {
    const m: Record<string, string> = {};
    for (const g of overview?.groups || []) m[g.name] = g.color;
    return m;
  }, [overview?.groups]);

  const groupNames = useMemo(() => (overview?.groups || []).map((g) => g.name), [overview?.groups]);

  const renderQuotaPills = (p: BrowserProfileRow) => {
    const qs = p.quota_summary || {};
    const livePts = p.online_clients.find((c) => c.points_known)?.remaining_points;
    const fPts = livePts !== undefined ? livePts : p.flow_points;
    const fOk = fPts !== undefined && fPts !== null && Number(fPts) > 0;
    const fZero = fPts !== undefined && fPts !== null && Number(fPts) <= 0;

    const vState = qs.vids?.state || p.vids_status || 'available';
    const vIsPro = Boolean(p.vids_is_pro || qs.vids?.is_pro);
    const vLim = qs.vids?.limit ?? p.vids_limit;
    const vCd = fmtRemShort(qs.vids?.remaining_sec || p.vids_remaining_sec || 0);

    const gState = qs.gpt?.state || 'untested';
    const gRem = qs.gpt?.remaining;
    const gUsed = qs.gpt?.used ?? 0;

    const mState = qs.muse?.state || 'available';
    const mCd = fmtRemShort(qs.muse?.remaining_sec || 0);

    const dState = qs.dola?.state || 'available';
    const dCd = fmtRemShort(qs.dola?.remaining_sec || 0);

    const pState = qs.pixverse?.state || 'untested';
    const pPts = qs.pixverse?.points;

    const rState = qs.rh?.state || 'untested';

    return (
      <div className="flex items-center gap-1 flex-wrap text-[10px] font-semibold">
        <span
          title={`Flow 积分: ${fPts ?? '未测'}`}
          className={`px-1.5 py-0.5 rounded font-mono ${
            fOk
              ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/70 dark:text-emerald-300'
              : fZero
                ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300'
                : 'bg-slate-100 text-slate-400 dark:bg-slate-800'
          }`}
        >
          F:{fPts !== undefined && fPts !== null ? fPts : '?'}
        </span>

        <span
          title={`Vids ${vIsPro ? 'Pro' : '普通'} (${vLim}/月) · 状态: ${vState}${vCd ? ` · 冷却 ${vCd}` : ''}`}
          className={`px-1.5 py-0.5 rounded ${
            vState === 'exhausted'
              ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300'
              : vIsPro
                ? 'bg-amber-100 text-amber-800 dark:bg-amber-950/80 dark:text-amber-300'
                : 'bg-orange-50 text-orange-700 dark:bg-orange-950/70 dark:text-orange-300'
          }`}
        >
          V:{vState === 'exhausted' ? `满${vCd}` : vIsPro ? `P${vLim}` : `${vLim}`}
        </span>

        <span
          title={`GPT 状态: ${gState} · 今日已用 ${gUsed}${qs.gpt?.cooldown_reason ? ` · ${qs.gpt.cooldown_reason}` : ''}`}
          className={`px-1.5 py-0.5 rounded ${
            gState === 'pro_unlimited'
              ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300'
              : gState === 'cooldown' || gState === 'exhausted' || gState === 'not_logged_in'
                ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300'
                : gState === 'available'
                  ? 'bg-teal-50 text-teal-700 dark:bg-teal-950/70 dark:text-teal-300'
                  : 'bg-slate-100 text-slate-400 dark:bg-slate-800'
          }`}
        >
          G:{gState === 'pro_unlimited' ? '∞' : gState === 'not_logged_in' ? '未登' : gState === 'cooldown' ? '冷' : gState === 'exhausted' ? '满' : gRem !== null && gRem !== undefined ? gRem : gUsed > 0 ? `用${gUsed}` : '·'}
        </span>

        <span
          title={`Muse 状态: ${mState}${mCd ? ` · 冷却 ${mCd}` : ''}`}
          className={`px-1.5 py-0.5 rounded ${
            mState === 'cooldown' || mState === 'not_logged_in'
              ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300'
              : 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950/70 dark:text-indigo-300'
          }`}
        >
          M:{mState === 'not_logged_in' ? '未登' : mState === 'cooldown' ? `冷${mCd}` : '✓'}
        </span>

        <span
          title={`Dola 状态: ${dState}${dCd ? ` · 冷却 ${dCd}` : ''}`}
          className={`px-1.5 py-0.5 rounded ${
            dState === 'cooldown' || dState === 'not_logged_in'
              ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300'
              : 'bg-sky-50 text-sky-700 dark:bg-sky-950/70 dark:text-sky-300'
          }`}
        >
          D:{dState === 'not_logged_in' ? '未登' : dState === 'cooldown' ? `冷${dCd}` : '✓'}
        </span>

        <span
          title={`PixVerse 状态: ${pState} · 积分: ${pPts ?? '-'}`}
          className={`px-1.5 py-0.5 rounded ${
            pState === 'not_logged_in'
              ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300'
              : pState === 'available'
                ? 'bg-pink-50 text-pink-700 dark:bg-pink-950/70 dark:text-pink-300'
                : 'bg-slate-100 text-slate-400 dark:bg-slate-800'
          }`}
        >
          P:{pPts !== undefined && pPts !== null ? pPts : pState === 'not_logged_in' ? '未登' : '·'}
        </span>

        <span
          title={`RunningHub H3 状态: ${rState}`}
          className={`px-1.5 py-0.5 rounded ${
            rState === 'not_logged_in'
              ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300'
              : rState === 'used'
                ? 'bg-amber-50 text-amber-700 dark:bg-amber-950/70 dark:text-amber-300'
                : rState === 'available'
                  ? 'bg-purple-50 text-purple-700 dark:bg-purple-950/70 dark:text-purple-300'
                  : 'bg-slate-100 text-slate-400 dark:bg-slate-800'
          }`}
        >
          R:{rState === 'used' ? '已用' : rState === 'available' ? '✓' : rState === 'not_logged_in' ? '未登' : '·'}
        </span>
      </div>
    );
  };

  return (
    <div className="h-full flex flex-col bg-slate-50 dark:bg-slate-950 text-slate-800 dark:text-slate-100">
      {/* Top Toolbar */}
      <div className="px-4 py-2.5 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 space-y-2 shrink-0 text-xs">
        {/* Row 1: Launch buttons across all platforms */}
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-blue-50 dark:bg-blue-950/60 text-blue-700 dark:text-blue-300 font-semibold">
            <Globe className="w-3.5 h-3.5" />
            共 {overview?.total_profiles ?? 0} 个分身 · 在线 {overview?.online_profiles ?? 0} · 已选 {selectedIds.size}
          </span>

          {LAUNCH_BUTTONS.map((b) => (
            <button
              key={b.target}
              disabled={launching}
              onClick={() => handleLaunch(b.target)}
              className={`px-2 py-1.5 rounded-lg font-medium transition-colors cursor-pointer disabled:opacity-50 ${b.cls}`}
            >
              {b.label}
            </button>
          ))}

          <div className="flex items-center gap-1 ml-1">
            <input
              type="text"
              value={customUrl}
              onChange={(e) => setCustomUrl(e.target.value)}
              placeholder="自定义网址 https://..."
              className="w-36 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 outline-none focus:border-blue-500"
            />
            <button
              onClick={() => handleLaunch('custom')}
              className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              <ExternalLink className="w-3.5 h-3.5" />
              打开
            </button>
          </div>

          <div className="flex-1" />

          <button
            onClick={() => setShowAddModal(true)}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 font-medium cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" />
            添加/导入.lnk
          </button>

          <button
            onClick={() => setShowWebModal(true)}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 font-medium cursor-pointer"
          >
            <Settings2 className="w-3.5 h-3.5" />
            网页设置
          </button>

          <button
            onClick={async () => {
              try {
                const r = await api.bmRememberOnline();
                setOverview(r.overview);
                pushToast(`📌 已记住 ${r.updated} 个在线窗口当前页面`, 'success');
              } catch (e: any) {
                pushToast(`记忆失败: ${e.message}`, 'error');
              }
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-emerald-50 hover:bg-emerald-100 dark:bg-emerald-950/60 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800 font-medium cursor-pointer"
          >
            <Pin className="w-3.5 h-3.5" />
            记在线页
          </button>

          <button
            onClick={() => setShowVidsBatchModal(true)}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-orange-50 hover:bg-orange-100 dark:bg-orange-950/60 text-orange-700 dark:text-orange-300 border border-orange-200 dark:border-orange-800 font-medium cursor-pointer"
          >
            <Play className="w-3.5 h-3.5" />
            批量开Vids
          </button>

          <button
            onClick={() => handleCloseSelected()}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-rose-50 hover:bg-rose-100 dark:bg-rose-950/50 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800 font-medium cursor-pointer"
          >
            <Square className="w-3 h-3" />
            关闭选中
          </button>

          <button
            onClick={async () => {
              setLoading(true);
              try {
                const res = await api.bmScan();
                setOverview(res.overview);
                pushToast(`🔍 扫描完成：新增 ${res.profiles_added}，更新 ${res.profiles_updated}`, 'success');
              } finally {
                setLoading(false);
              }
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <ScanSearch className="w-3.5 h-3.5" />
            扫描浏览器
          </button>

          <button
            onClick={async () => {
              setLoading(true);
              try {
                const d = await api.bmRefresh();
                setOverview(d);
              } finally {
                setLoading(false);
              }
            }}
            className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>

        {/* Row 2: Group Pills + Group Management */}
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            onClick={() => setActiveGroup('全部')}
            className={`px-2.5 py-1 rounded-full font-medium cursor-pointer ${
              activeGroup === '全部'
                ? 'bg-slate-900 text-white dark:bg-blue-600'
                : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200'
            }`}
          >
            全部 ({overview?.total_profiles ?? 0})
          </button>
          {(overview?.groups || []).map((g) => {
            const cnt = (overview?.profiles || []).filter((p) => p.groups.includes(g.name)).length;
            const active = activeGroup === g.name;
            return (
              <button
                key={g.name}
                onClick={() => setActiveGroup(g.name)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full font-medium cursor-pointer transition-colors ${
                  active
                    ? 'bg-slate-900 text-white dark:bg-blue-600'
                    : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200'
                }`}
              >
                <span className="w-2 h-2 rounded-full" style={{ backgroundColor: g.color || '#64748B' }} />
                {g.name} ({cnt})
              </button>
            );
          })}
          <button
            onClick={handleCreateGroup}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-full border border-dashed border-slate-300 dark:border-slate-700 text-slate-500 hover:text-blue-600 cursor-pointer"
          >
            <Plus className="w-3 h-3" />
            新分组
          </button>
          {activeGroup !== '全部' && (
            <div className="inline-flex items-center gap-1 ml-1 pl-2 border-l border-slate-200 dark:border-slate-700">
              <button
                onClick={() => handleRenameGroup(activeGroup)}
                title="重命名当前分组"
                className="inline-flex items-center gap-0.5 px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 cursor-pointer"
              >
                <Pencil className="w-3 h-3" /> 重命名
              </button>
              <button
                onClick={() => handleCycleGroupColor(activeGroup)}
                title="切换当前分组颜色"
                className="inline-flex items-center gap-0.5 px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 cursor-pointer"
              >
                <Palette className="w-3 h-3" /> 改色
              </button>
              <button
                onClick={() => handleDeleteGroup(activeGroup)}
                title="删除当前分组"
                className="inline-flex items-center gap-0.5 px-2 py-0.5 rounded bg-rose-50 dark:bg-rose-950/50 text-rose-600 hover:bg-rose-100 cursor-pointer"
              >
                <Trash2 className="w-3 h-3" /> 删分组
              </button>
            </div>
          )}
        </div>

        {/* Row 3: 16-Dimension Quota Filter Bar */}
        <div className="flex flex-wrap items-center gap-1 pt-0.5">
          {QUOTA_FILTERS.map((f) => {
            const active = quotaFilter === f.id;
            const cnt = filterCounts[f.id] ?? 0;
            return (
              <button
                key={f.id}
                onClick={() => setQuotaFilter(f.id)}
                className={`px-2 py-0.5 rounded-md text-[11px] font-medium cursor-pointer transition-colors ${
                  active
                    ? 'bg-blue-600 text-white'
                    : cnt === 0 && f.id !== 'all'
                      ? 'bg-slate-100/60 dark:bg-slate-800/40 text-slate-400 hover:bg-slate-200'
                      : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200'
                }`}
              >
                {f.label} <span className="opacity-70">{cnt}</span>
              </button>
            );
          })}
        </div>

        {/* Row 4: Search, Selection & Batch Operations */}
        <div className="flex flex-wrap items-center gap-2 pt-0.5">
          <button
            onClick={() => setSelectedIds(new Set(filteredProfiles.map((p) => p.id)))}
            className="px-2 py-1 rounded bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 cursor-pointer"
          >
            全选当前 ({filteredProfiles.length})
          </button>
          <button
            onClick={() => setSelectedIds(new Set())}
            className="px-2 py-1 rounded bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 cursor-pointer"
          >
            全不选
          </button>

          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="搜名称 / 邮箱 / FC-ID / 占用 / 备注..."
              className="w-52 pl-7 pr-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 outline-none focus:border-blue-500"
            />
          </div>

          <div className="flex items-center gap-1 border-l border-slate-200 dark:border-slate-700 pl-2">
            <Tag className="w-3.5 h-3.5 text-slate-400" />
            <select
              value={targetGroupOp}
              onChange={(e) => setTargetGroupOp(e.target.value)}
              className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
            >
              {(overview?.groups || []).map((g) => (
                <option key={g.name} value={g.name}>
                  {g.name}
                </option>
              ))}
            </select>
            <button
              onClick={async () => {
                if (!selectedIds.size || !targetGroupOp) return;
                const res = await api.bmProfileGroups(Array.from(selectedIds), targetGroupOp, 'add');
                setOverview(res.overview);
                pushToast(`🏷️ 已将 ${res.affected} 个分身加入「${targetGroupOp}」`, 'success');
              }}
              className="px-2 py-1 rounded bg-blue-50 hover:bg-blue-100 dark:bg-blue-950 text-blue-700 dark:text-blue-300 font-medium cursor-pointer"
            >
              + 加入
            </button>
            <button
              onClick={async () => {
                if (!selectedIds.size || !targetGroupOp) return;
                const res = await api.bmProfileGroups(Array.from(selectedIds), targetGroupOp, 'remove');
                setOverview(res.overview);
                pushToast(`🏷️ 已将 ${res.affected} 个分身移出「${targetGroupOp}」`, 'info');
              }}
              className="px-2 py-1 rounded bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 cursor-pointer"
            >
              - 移出
            </button>
          </div>

          <div className="flex items-center gap-1 border-l border-slate-200 dark:border-slate-700 pl-2">
            <button
              onClick={async () => {
                if (!selectedIds.size) return;
                const res = await api.bmSetVidsTier(Array.from(selectedIds), 'normal');
                setOverview(res.overview);
                pushToast(`已将 ${res.affected} 个账号设为 Vids 普通 (${overview?.vids_limits?.normal ?? 25}次/月)`, 'success');
              }}
              className="px-2 py-1 rounded bg-orange-50 hover:bg-orange-100 dark:bg-orange-950/60 text-orange-700 dark:text-orange-300 cursor-pointer"
            >
              Vids普通({overview?.vids_limits?.normal ?? 25})
            </button>
            <button
              onClick={async () => {
                if (!selectedIds.size) return;
                const res = await api.bmSetVidsTier(Array.from(selectedIds), 'pro');
                setOverview(res.overview);
                pushToast(`已将 ${res.affected} 个账号设为 Vids Pro (${overview?.vids_limits?.pro ?? 150}次/月)`, 'success');
              }}
              className="px-2 py-1 rounded bg-amber-100 hover:bg-amber-200 dark:bg-amber-950 text-amber-800 dark:text-amber-300 font-medium cursor-pointer"
            >
              Vids Pro({overview?.vids_limits?.pro ?? 150})
            </button>
            <button
              onClick={() => setShowVidsLimitsModal(true)}
              className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              Vids月额度
            </button>
            <button
              onClick={async () => {
                const res = await api.bmClearCooldown(Array.from(selectedIds), 'all');
                setOverview(res.overview);
                pushToast(`🧹 已清除冷却记录 (${res.cleared})`, 'success');
              }}
              className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              <Eraser className="w-3 h-3" />
              清冷却
            </button>
            <button
              onClick={async () => {
                if (!selectedIds.size) return;
                const res = await api.bmResetUrls(Array.from(selectedIds));
                setOverview(res.overview);
                pushToast(`🔗 已重置 ${res.affected} 个分身的记忆页面`, 'info');
              }}
              className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              <Link2Off className="w-3 h-3" />
              重置记忆页
            </button>
            <button
              onClick={() => handleDeleteProfiles(Array.from(selectedIds))}
              className="inline-flex items-center gap-1 px-2 py-1 rounded bg-rose-50 hover:bg-rose-100 dark:bg-rose-950/60 text-rose-700 dark:text-rose-300 border border-rose-200 dark:border-rose-800 cursor-pointer"
            >
              <Trash2 className="w-3 h-3" />
              删除选中
            </button>
          </div>
        </div>
      </div>

      {/* Table Header */}
      <div className="px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-slate-100 dark:bg-slate-900 grid grid-cols-[28px_100px_170px_160px_280px_1fr_140px] gap-2 text-[11px] font-semibold text-slate-500 shrink-0">
        <div>选</div>
        <div>状态 / 租约</div>
        <div>分身名称 / 浏览器</div>
        <div>邮箱 / FC-ID</div>
        <div>7 平台额度与冷却胶囊</div>
        <div>分组标签</div>
        <div className="text-right">快捷操作</div>
      </div>

      {/* Virtualized Profile Rows */}
      <div ref={listRef} className="flex-1 overflow-y-auto bg-white dark:bg-slate-950">
        {filteredProfiles.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-slate-400 gap-2 text-sm">
            <Globe className="w-9 h-9 opacity-30" />
            <span>暂无匹配的浏览器分身（点击右上角「扫描浏览器」或「添加/导入.lnk」）</span>
          </div>
        ) : (
          <div style={{ height: `${rowVirtualizer.getTotalSize()}px`, position: 'relative' }}>
            {rowVirtualizer.getVirtualItems().map((vr) => {
              const p = filteredProfiles[vr.index];
              if (!p) return null;
              const checked = selectedIds.has(p.id);
              const firstOnline = p.online_clients[0];

              return (
                <div
                  key={p.id}
                  style={{
                    position: 'absolute',
                    top: 0,
                    left: 0,
                    width: '100%',
                    height: `${vr.size}px`,
                    transform: `translateY(${vr.start}px)`,
                  }}
                  onDoubleClick={() => setEditingProfile(p)}
                  className={`px-4 border-b border-slate-100 dark:border-slate-800/80 grid grid-cols-[28px_100px_170px_160px_280px_1fr_140px] gap-2 items-center text-xs hover:bg-slate-50 dark:hover:bg-slate-900/70 ${
                    checked ? 'bg-blue-50/50 dark:bg-blue-950/30' : ''
                  }`}
                >
                  <div>
                    <input
                      type="checkbox"
                      checked={checked}
                      onClick={(e) => {
                        e.stopPropagation();
                        handleToggleRow(vr.index, p.id, e.shiftKey);
                      }}
                      onChange={() => {}}
                      className="accent-blue-600 cursor-pointer"
                    />
                  </div>

                  <div className="flex flex-col gap-0.5">
                    {p.is_online ? (
                      <button
                        onClick={() => firstOnline && api.bmLocate(firstOnline.client_id).catch(() => {})}
                        title="点击将此浏览器窗口置顶并闪烁定位"
                        className="inline-flex w-fit items-center gap-1 px-1.5 py-0.5 rounded-full bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300 font-semibold text-[10px] cursor-pointer"
                      >
                        <Crosshair className="w-2.5 h-2.5" />
                        在线({p.online_clients.length})
                      </button>
                    ) : (
                      <span className="text-slate-400 text-[10px]">离线</span>
                    )}
                    {p.leased_by && (
                      <span
                        title={`当前被模块租约占用：${p.leased_by}`}
                        className="inline-flex w-fit items-center gap-0.5 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300 text-[10px] font-semibold truncate max-w-full"
                      >
                        <Lock className="w-2.5 h-2.5 shrink-0" />
                        {p.leased_by}
                      </span>
                    )}
                  </div>

                  <div className="min-w-0">
                    <div className="font-semibold text-slate-800 dark:text-slate-100 truncate">{p.display_name || p.profile_dir}</div>
                    <div className="text-[11px] text-slate-400 truncate">
                      {p.browser_kind || 'chromium'} · {p.profile_dir}
                    </div>
                  </div>

                  <div className="min-w-0">
                    <div className="truncate text-slate-700 dark:text-slate-200">{p.email || '—'}</div>
                    <div className="text-[11px] font-mono text-slate-400 truncate">{p.instance_id || '未绑定'}</div>
                  </div>

                  <div>{renderQuotaPills(p)}</div>

                  <div className="flex items-center gap-1 flex-wrap overflow-hidden max-h-11">
                    {p.groups.map((g) => (
                      <span
                        key={g}
                        className="px-1.5 py-0.5 rounded text-[10px] font-medium text-white"
                        style={{ backgroundColor: groupColors[g] || '#64748B' }}
                      >
                        {g}
                      </span>
                    ))}
                  </div>

                  <div className="flex items-center justify-end gap-1 text-[10px]">
                    <button
                      onClick={() => handleLaunch('flow', [p.id])}
                      title="打开 Flow"
                      className="px-1.5 py-1 rounded bg-blue-50 hover:bg-blue-100 text-blue-700 dark:bg-blue-950 dark:text-blue-300 cursor-pointer font-semibold"
                    >
                      Flow
                    </button>
                    {p.is_online && firstOnline && (
                      <button
                        onClick={() => api.bmLocate(firstOnline.client_id).catch(() => {})}
                        title="置顶定位窗口"
                        className="p-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                      >
                        <Crosshair className="w-3 h-3 text-emerald-600" />
                      </button>
                    )}
                    <button
                      onClick={() => setEditingProfile(p)}
                      title="编辑分身"
                      className="p-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                    >
                      <Pencil className="w-3 h-3" />
                    </button>
                    {p.is_online && (
                      <button
                        onClick={() => handleCloseSelected([p.id])}
                        title="关闭窗口"
                        className="p-1 rounded border border-rose-200 dark:border-rose-800 text-rose-600 hover:bg-rose-50 cursor-pointer"
                      >
                        <Square className="w-3 h-3" />
                      </button>
                    )}
                    <button
                      onClick={() => handleDeleteProfiles([p.id])}
                      title="删除分身记录"
                      className="p-1 rounded border border-slate-200 dark:border-slate-700 text-slate-400 hover:text-rose-600 hover:bg-rose-50 cursor-pointer"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Modals */}
      {showAddModal && (
        <AddBrowserModal
          groups={groupNames}
          onClose={() => setShowAddModal(false)}
          onUpdated={(ov) => setOverview(ov)}
        />
      )}

      {showWebModal && overview && (
        <WebSettingsModal
          selectedIds={Array.from(selectedIds)}
          overview={overview}
          onClose={() => setShowWebModal(false)}
          onUpdated={(ov) => setOverview(ov)}
        />
      )}

      {showVidsBatchModal && (
        <LaunchVidsBatchModal
          groups={groupNames}
          onClose={() => setShowVidsBatchModal(false)}
        />
      )}

      {showVidsLimitsModal && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setShowVidsLimitsModal(false)}>
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-80 p-5 space-y-3 text-xs shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between font-bold text-sm">
              <span>🎬 Vids 月额度上限设置</span>
              <button onClick={() => setShowVidsLimitsModal(false)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <label className="block space-y-1">
              <span className="text-slate-500">普通账号每月上限</span>
              <input type="number" min={1} max={1000} value={vidsNormalLim} onChange={(e) => setVidsNormalLim(Number(e.target.value) || 25)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
            </label>
            <label className="block space-y-1">
              <span className="text-slate-500">Pro 账号每月上限</span>
              <input type="number" min={1} max={5000} value={vidsProLim} onChange={(e) => setVidsProLim(Number(e.target.value) || 150)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
            </label>
            <div className="flex justify-end gap-2 pt-1">
              <button onClick={() => setShowVidsLimitsModal(false)} className="px-3 py-1.5 rounded-lg border cursor-pointer">取消</button>
              <button
                onClick={async () => {
                  try {
                    await api.bmSetVidsLimits(vidsNormalLim, vidsProLim);
                    setShowVidsLimitsModal(false);
                    await loadData();
                    pushToast(`✅ 已更新 Vids 月额度：普通 ${vidsNormalLim} / Pro ${vidsProLim}`, 'success');
                  } catch (e: any) {
                    pushToast(`保存失败: ${e.message}`, 'error');
                  }
                }}
                className="px-4 py-1.5 rounded-lg bg-orange-600 text-white font-semibold cursor-pointer"
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Edit Profile Modal */}
      {editingProfile && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setEditingProfile(null)}>
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-xl p-5 space-y-3 text-xs shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between text-sm font-bold">
              <span>✏️ 编辑浏览器分身：{editingProfile.display_name}</span>
              <button onClick={() => setEditingProfile(null)} className="cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-3">
              {[
                { k: 'display_name', l: '显示名称' },
                { k: 'email', l: '账号邮箱' },
                { k: 'flow_url', l: '记忆 Flow 链接' },
                { k: 'vids_url', l: '记忆 Vids 链接' },
                { k: 'gpt_url', l: '记忆 GPT 链接' },
                { k: 'muse_url', l: '记忆 Muse 链接' },
                { k: 'dola_url', l: '记忆 Dola 链接' },
                { k: 'pixverse_url', l: '记忆 PixVerse 链接' },
              ].map((f) => (
                <label key={f.k} className="space-y-1">
                  <span className="text-slate-500">{f.l}</span>
                  <input
                    type="text"
                    value={String(editingProfile[f.k] || '')}
                    onChange={(e) => setEditingProfile({ ...editingProfile, [f.k]: e.target.value })}
                    className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 outline-none focus:border-blue-500"
                  />
                </label>
              ))}
            </div>
            <label className="block space-y-1">
              <span className="text-slate-500">备注</span>
              <input
                type="text"
                value={editingProfile.notes || ''}
                onChange={(e) => setEditingProfile({ ...editingProfile, notes: e.target.value })}
                className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
              />
            </label>
            <div className="flex justify-end gap-2 pt-2 border-t border-slate-100 dark:border-slate-800">
              <button onClick={() => setEditingProfile(null)} className="px-3.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                取消
              </button>
              <button
                onClick={async () => {
                  await api.bmUpdateProfile(editingProfile.id, {
                    display_name: editingProfile.display_name,
                    email: editingProfile.email,
                    notes: editingProfile.notes,
                    flow_url: editingProfile.flow_url,
                    vids_url: editingProfile.vids_url,
                    gpt_url: editingProfile.gpt_url,
                    muse_url: editingProfile.muse_url,
                    dola_url: editingProfile.dola_url,
                    pixverse_url: editingProfile.pixverse_url,
                  });
                  setEditingProfile(null);
                  await loadData();
                  pushToast('💾 已保存分身配置', 'success', 1600);
                }}
                className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer"
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}
      {closeCandidates && (
        <CloseConfirmModal
          title="确认关闭所选浏览器分身"
          candidates={closeCandidates}
          onClose={() => setCloseCandidates(null)}
          onConfirm={async (chosenIds) => {
            try {
              const res = await api.bmClose(chosenIds);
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
