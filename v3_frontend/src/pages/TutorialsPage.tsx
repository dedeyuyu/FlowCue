import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Clock,
  Film,
  Lock,
  Play,
  RefreshCw,
  Search,
  Sparkles,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import type { TutorialCatalogResponse, TutorialItem } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

type FilterKey = 'all' | 'new' | 'must_watch' | 'th_primary' | 'th_secondary' | 'st_primary' | 'st_secondary';

const FILTER_DEFS: { key: FilterKey; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'new', label: '🆕 最新' },
  { key: 'must_watch', label: '🔥 必看' },
  { key: 'th_primary', label: '🎙️ 口播 · 主要' },
  { key: 'th_secondary', label: '🎙️ 口播 · 次要' },
  { key: 'st_primary', label: '🎬 故事 · 主要' },
  { key: 'st_secondary', label: '🎬 故事 · 次要' },
];

function tagClass(kind: string): string {
  switch (kind) {
    case 'new':
      return 'bg-orange-50 text-orange-700 border-orange-200 dark:bg-orange-950/60 dark:text-orange-300 dark:border-orange-800';
    case 'required':
      return 'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/60 dark:text-red-300 dark:border-red-900';
    case 'th_primary':
      return 'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-950/60 dark:text-blue-300 dark:border-blue-900';
    case 'st_primary':
      return 'bg-violet-50 text-violet-700 border-violet-200 dark:bg-violet-950/60 dark:text-violet-300 dark:border-violet-900';
    case 'th_secondary':
    case 'st_secondary':
      return 'bg-slate-100 text-slate-600 border-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700';
    default:
      return 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/60 dark:text-emerald-300 dark:border-emerald-900';
  }
}

export const TutorialsPage: React.FC = () => {
  const { pushToast } = useAppStore();
  const [data, setData] = useState<TutorialCatalogResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState<FilterKey>('all');
  const [search, setSearch] = useState('');
  const [password, setPassword] = useState('');
  const [unlocking, setUnlocking] = useState(false);
  const [activeItem, setActiveItem] = useState<TutorialItem | null>(null);
  const [renewing, setRenewing] = useState(false);
  const autoRenewedRef = useRef<string>('');
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const resumeTimeRef = useRef<number>(0);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.tutorialsCatalog();
      setData(res);
      return res;
    } catch (e: any) {
      pushToast(`加载使用教程失败: ${e.message}`, 'error');
      return null;
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    load();
  }, [load]);

  const handleRefresh = async () => {
    if (data?.unlocked) {
      setLoading(true);
      try {
        await api.tutorialsRefresh();
      } catch (e: any) {
        pushToast(`续签教程目录失败: ${e.message}`, 'warn');
      } finally {
        setLoading(false);
      }
    }
    await load();
  };

  const handleRenewVideo = async () => {
    if (!activeItem || renewing) return;
    resumeTimeRef.current = videoRef.current?.currentTime || 0;
    setRenewing(true);
    try {
      await api.tutorialsRefresh();
      const res = await load();
      const fresh = res?.items.find((x) => x.id === activeItem.id);
      if (fresh?.stream_url) {
        setActiveItem(fresh);
      }
    } catch (e: any) {
      pushToast(`续签播放链接失败: ${e.message}`, 'error');
    } finally {
      setRenewing(false);
    }
  };

  const filteredSections = useMemo(() => {
    if (!data?.sections) return [];
    const q = search.trim().toLowerCase();
    return data.sections
      .map((sec) => {
        const matchItem = (it: TutorialItem) => {
          if (filter === 'new' && !it.is_new) return false;
          if (filter === 'must_watch' && it.section !== 'must_watch') return false;
          if (filter === 'th_primary' && !(it.section === 'talking_head' && it.priority !== 'secondary')) return false;
          if (filter === 'th_secondary' && !(it.section === 'talking_head' && it.priority === 'secondary')) return false;
          if (filter === 'st_primary' && !(it.section === 'story_video' && it.priority !== 'secondary')) return false;
          if (filter === 'st_secondary' && !(it.section === 'story_video' && it.priority === 'secondary')) return false;
          if (q) {
            const hay = `${it.title} ${it.description} ${(it.tags || []).join(' ')} ${(it.display_tags || []).map((t) => t.label).join(' ')}`.toLowerCase();
            if (!hay.includes(q)) return false;
          }
          return true;
        };
        const items = sec.items.filter(matchItem);
        if (!items.length) return null;
        return {
          ...sec,
          items,
          primary_items: sec.has_priority_groups ? items.filter((x) => x.priority !== 'secondary') : items,
          secondary_items: sec.has_priority_groups ? items.filter((x) => x.priority === 'secondary') : [],
          total_count: items.length,
        };
      })
      .filter((x): x is NonNullable<typeof x> => x !== null);
  }, [data, filter, search]);

  const handleUnlock = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const pwd = password;
    setPassword('');
    if (!pwd) return;
    setUnlocking(true);
    try {
      await api.tutorialsUnlock(pwd);
      pushToast('已解锁使用教程（本次运行有效）', 'success');
      await load();
    } catch (err: any) {
      pushToast(`${err?.message || '教程密码不正确'}（提示：${data?.password_hint || ''}）`, 'error');
    } finally {
      setUnlocking(false);
    }
  };

  const handleRelock = async () => {
    setActiveItem(null);
    await api.tutorialsLock();
    await load();
  };

  const openPlayer = (item: TutorialItem) => {
    autoRenewedRef.current = '';
    resumeTimeRef.current = 0;
    setActiveItem(item);
  };

  const renderCard = (item: TutorialItem) => {
    const streamUrl = item.stream_url || item.view_url || '';
    return (
      <div
        key={item.id}
        className="group flex flex-col sm:flex-row sm:items-center gap-3 p-3.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-slate-300 dark:hover:border-slate-700 transition-colors"
      >
        <div
          className={`w-10 h-10 rounded-lg flex items-center justify-center shrink-0 ${
            item.has_video
              ? 'bg-blue-50 text-blue-600 dark:bg-blue-950/70 dark:text-blue-300'
              : 'bg-slate-100 text-slate-400 dark:bg-slate-800 dark:text-slate-500'
          }`}
        >
          {item.has_video ? <Play className="w-5 h-5 fill-current" /> : <Film className="w-5 h-5" />}
        </div>

        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">{item.title}</h3>
            {(item.display_tags || []).map((tg, idx) => (
              <span
                key={`${item.id}_tg_${idx}`}
                title={tg.title || tg.label}
                className={`px-2 py-0.5 text-[11px] font-medium rounded-full border ${tagClass(tg.kind)}`}
              >
                {tg.label}
              </span>
            ))}
            {item.duration && (
              <span className="inline-flex items-center gap-0.5 text-[11px] text-slate-400">
                <Clock className="w-3 h-3" /> {item.duration}
              </span>
            )}
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400 leading-relaxed">
            {item.description || '暂无简介说明'}
          </p>
          {item.published_at && (
            <div className="text-[11px] text-slate-400">
              更新日期：{item.published_at}
              {item.is_new && ` · 剩余 ${item.new_remaining_days} 天自动取消「新」标`}
            </div>
          )}
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          {item.has_video && !item.locked && streamUrl ? (
            <button
              onClick={() => openPlayer(item)}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium transition-colors"
            >
              <Play className="w-3.5 h-3.5 fill-current" />
              播放教程
            </button>
          ) : item.has_video ? (
            <span className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400 text-xs border border-slate-200/70 dark:border-slate-700">
              <Lock className="w-3 h-3" /> 输入密码后观看
            </span>
          ) : (
            <span className="px-2.5 py-1.5 rounded-lg bg-slate-100 dark:bg-slate-800 text-slate-400 dark:text-slate-500 text-xs border border-slate-200/70 dark:border-slate-700">
              ⏳ 待上传录屏
            </span>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="h-full flex flex-col bg-slate-50/70 dark:bg-slate-950 overflow-hidden">
      {/* Header */}
      <div className="px-6 py-4 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 shrink-0 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-slate-900 dark:text-white flex items-center gap-2">
              📖 使用教程 · 录屏导航
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
              {data?.summary
                ? `共 ${data.summary.total} 个教程位 · 已上线 ${data.summary.ready_count} 个录屏 · 🆕 最新 ${data.summary.new_count} 个（新录屏 7 天内自动标新，到期自动取消）`
                : '按「基础必看 / 口播 / 故事」单页上下滚动浏览'}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索教程标题或标签…"
                className="pl-8 pr-3 py-1.5 text-xs rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-100 w-56 focus:outline-none focus:ring-2 focus:ring-blue-500/30"
              />
            </div>
            <button
              onClick={handleRefresh}
              disabled={loading}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-xs text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> 刷新目录
            </button>
          </div>
        </div>

        {/* Password Unlock Bar */}
        {data && !data.unlocked ? (
          <form onSubmit={handleUnlock} className="flex flex-wrap items-center gap-2 px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/60 text-xs">
            <span className="text-slate-600 dark:text-slate-300">🔒 录屏已受密码保护，请输入教程密码后在软件内观看</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="输入教程密码"
              autoComplete="off"
              className="px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 w-52"
            />
            <button type="submit" disabled={unlocking} className="px-3 py-1 rounded-md bg-blue-600 hover:bg-blue-700 text-white font-medium disabled:opacity-60">
              {unlocking ? '验证中…' : '🔓 解锁'}
            </button>
            <span className="text-slate-400">💡 密码提示：{data.password_hint}</span>
          </form>
        ) : data?.unlocked ? (
          <div className="flex items-center gap-2 text-xs text-slate-500">
            🔓 已解锁（云端验证通过 · 播放链接 2 小时内有效 · 关闭软件后需重新输入密码）
            <button onClick={handleRelock} className="px-2 py-0.5 rounded-md border border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800">
              🔒 重新锁定
            </button>
          </div>
        ) : null}

        {/* Filter Chips */}
        <div className="flex flex-wrap items-center gap-1.5">
          {FILTER_DEFS.map((f) => {
            const active = filter === f.key;
            const label = f.key === 'new' ? `${f.label} (${data?.summary?.new_count ?? 0})` : f.label;
            return (
              <button
                key={f.key}
                onClick={() => setFilter(f.key)}
                className={`px-3 py-1 rounded-full text-xs font-medium border transition-colors ${
                  active
                    ? 'bg-slate-900 text-white border-slate-900 dark:bg-blue-600 dark:border-blue-600'
                    : 'bg-white dark:bg-slate-800 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:border-slate-300 dark:hover:border-slate-600'
                }`}
              >
                {label}
              </button>
            );
          })}
          <span className="ml-auto hidden lg:inline-flex items-center gap-1 text-[11px] text-slate-400">
            <Sparkles className="w-3 h-3" /> 单页上下滑动即可看全三大板块，点击播放即用内置播放器观看
          </span>
        </div>
      </div>

      {/* Scrollable Vertical Body */}
      <div className="flex-1 overflow-y-auto px-6 py-5 space-y-7">
        {filteredSections.length === 0 ? (
          <div className="text-center py-20 text-sm text-slate-400">
            {loading ? '正在加载教程目录…' : '没有匹配的教程条目，试试清空搜索词或切换筛选标签。'}
          </div>
        ) : (
          filteredSections.map((sec) => (
            <section key={sec.id} className="space-y-2.5 max-w-5xl">
              <div className="flex flex-wrap items-baseline gap-2 pb-1 border-b border-slate-200/80 dark:border-slate-800">
                <h2 className="text-base font-bold text-slate-900 dark:text-white">
                  {sec.emoji} {sec.title}
                </h2>
                <span className="text-[11px] px-2 py-0.5 rounded-full bg-slate-200/70 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
                  {sec.total_count} 条
                </span>
                <span className="text-xs text-slate-400">{sec.subtitle}</span>
              </div>

              {sec.has_priority_groups ? (
                <div className="space-y-4">
                  {sec.primary_items.length > 0 && (
                    <div className="space-y-2">
                      <div className="text-xs font-bold text-blue-600 dark:text-blue-400">★ 主要</div>
                      {sec.primary_items.map(renderCard)}
                    </div>
                  )}
                  {sec.secondary_items.length > 0 && (
                    <div className="space-y-2">
                      <div className="text-xs font-semibold text-slate-500 dark:text-slate-400">◇ 次要</div>
                      {sec.secondary_items.map(renderCard)}
                    </div>
                  )}
                </div>
              ) : (
                <div className="space-y-2">{sec.items.map(renderCard)}</div>
              )}
            </section>
          ))
        )}
      </div>

      {/* In-app Video Player Modal */}
      {activeItem && (
        <div
          className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm flex items-center justify-center p-4"
          onClick={() => setActiveItem(null)}
        >
          <div
            className="w-full max-w-5xl bg-slate-950 border border-slate-800 rounded-2xl overflow-hidden shadow-2xl flex flex-col"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3 px-4 py-3 border-b border-slate-800 bg-slate-900">
              <div className="min-w-0">
                <h3 className="text-sm font-semibold text-white truncate">{activeItem.title}</h3>
                <p className="text-[11px] text-slate-400">
                  FlowCue 内置播放器 · 签名链接 2 小时内有效，支持拖动进度条与倍速播放
                </p>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <button
                  onClick={handleRenewVideo}
                  disabled={renewing}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${renewing ? 'animate-spin' : ''}`} />
                  续签链接
                </button>
                <button
                  onClick={() => setActiveItem(null)}
                  className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300"
                  title="关闭播放器"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>
            <div className="bg-black flex items-center justify-center">
              <video
                ref={videoRef}
                key={activeItem.stream_url || activeItem.view_url}
                src={activeItem.stream_url || activeItem.view_url}
                controls
                autoPlay
                playsInline
                controlsList="nodownload"
                className="w-full max-h-[75vh] bg-black"
                onLoadedMetadata={() => {
                  if (resumeTimeRef.current > 0 && videoRef.current) {
                    videoRef.current.currentTime = resumeTimeRef.current;
                    resumeTimeRef.current = 0;
                  }
                }}
                onError={() => {
                  if (autoRenewedRef.current !== activeItem.id) {
                    autoRenewedRef.current = activeItem.id;
                    handleRenewVideo();
                  } else {
                    pushToast('视频播放失败，请点击右上角「续签链接」或重新输入密码解锁', 'error');
                  }
                }}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
