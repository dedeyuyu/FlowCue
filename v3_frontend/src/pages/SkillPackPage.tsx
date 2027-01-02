import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  Download,
  FolderOpen,
  Lock,
  RefreshCw,
  Search,
  Unlock,
} from 'lucide-react';
import { api } from '../lib/api';
import type { SkillPackCatalogResponse, SkillPackItem } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

const FALLBACK_WARNING_TITLE = '⚠️ 严正保密声明 · 严禁公开传播';
const FALLBACK_WARNING_TEXT =
  '该技能包严禁公开，严禁发送给本分无关的人员。技能包中，融合了外邦购买的教程，所以不允许直接公开。注：不允许直接公开，是指不允许直接发布到公共网络上，比如GitHub，Youtube，或者放在谷歌云端，没有设置权限的情况下，把链接公开发布到网络上。';

function fmtSize(bytes: number): string {
  const b = Math.max(0, Number(bytes || 0));
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / (1024 * 1024)).toFixed(2)} MB`;
}

export const SkillPackPage: React.FC = () => {
  const { pushToast } = useAppStore();
  const [data, setData] = useState<SkillPackCatalogResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [password, setPassword] = useState('');
  const [unlocking, setUnlocking] = useState(false);
  const [category, setCategory] = useState('');
  const [search, setSearch] = useState('');
  const [installDir, setInstallDir] = useState('');
  const [busyKey, setBusyKey] = useState('');

  const load = useCallback(
    async (dirOverride?: string) => {
      setLoading(true);
      try {
        const res = await api.skillPackCatalog({
          install_dir: dirOverride !== undefined ? dirOverride : installDir || undefined,
        });
        setData(res);
        if (!dirOverride && !installDir && res.default_install_dir) {
          setInstallDir(res.default_install_dir);
        }
      } catch (e: any) {
        pushToast(`加载技能包失败: ${e.message}`, 'error');
      } finally {
        setLoading(false);
      }
    },
    [installDir, pushToast],
  );

  useEffect(() => {
    load();
  }, [load]);

  const filteredItems = useMemo(() => {
    if (!data?.unlocked) return [];
    const q = search.trim().toLowerCase();
    return (data.items || []).filter((it) => {
      if (category && it.category !== category) return false;
      if (q) {
        const hay = `${it.title} ${it.folder_name} ${it.description}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [data, category, search]);

  const handleUnlock = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const pwd = password;
    setPassword('');
    if (!pwd) return;
    setUnlocking(true);
    try {
      await api.skillPackUnlock(pwd);
      pushToast('已解锁技能包（与使用教程共享本次会话）', 'success');
      await load();
    } catch (err: any) {
      pushToast(`${err?.message || '访问密码不正确'}（提示：${data?.password_hint || ''}）`, 'error');
    } finally {
      setUnlocking(false);
    }
  };

  const handleRefresh = async () => {
    if (!data?.unlocked) {
      await load();
      return;
    }
    setLoading(true);
    try {
      await api.skillPackRefresh();
      await load();
      pushToast('已刷新技能包目录与下载链接', 'success');
    } catch (err: any) {
      pushToast(`刷新失败: ${err.message}`, 'error');
    } finally {
      setLoading(false);
    }
  };

  const handleRelock = async () => {
    await api.skillPackLock();
    await load();
  };

  const handlePickDir = async () => {
    if (!window.flowcueNative?.pickFolder) {
      pushToast('当前环境不支持原生文件夹选择', 'warn');
      return;
    }
    const picked = await window.flowcueNative.pickFolder({
      title: '选择技能安装目录',
      defaultPath: installDir || data?.default_install_dir,
    });
    if (picked && picked[0]) {
      setInstallDir(picked[0]);
      await load(picked[0]);
    }
  };

  const handleInstall = async (opts: { skill_id?: string; all?: boolean; label: string }) => {
    const key = opts.all ? '__ALL__' : opts.skill_id || '__ONE__';
    setBusyKey(key);
    try {
      const res = await api.skillPackInstall({
        skill_id: opts.skill_id,
        all: opts.all,
        target_dir: installDir || undefined,
      });
      pushToast(
        `已完成「${opts.label}」安装：共 ${res.folders.length} 个技能 / ${res.file_count} 个文件`,
        'success',
      );
      await load();
    } catch (err: any) {
      pushToast(`安装失败: ${err.message}`, 'error');
    } finally {
      setBusyKey('');
    }
  };

  const handleDownloadZip = async (url: string, label: string) => {
    if (!url) {
      pushToast('下载链接不可用，请点击「刷新列表」重试', 'warn');
      return;
    }
    if (window.flowcueNative?.openExternal) {
      await window.flowcueNative.openExternal(url);
    } else {
      window.open(url, '_blank', 'noopener,noreferrer');
    }
    pushToast(`已发起下载：${label}`, 'info');
  };

  const catLabelMap = useMemo(() => {
    const m: Record<string, string> = {};
    for (const c of data?.categories || []) m[c.id] = c.label;
    return m;
  }, [data]);

  const warningTitle = data?.warning_title || FALLBACK_WARNING_TITLE;
  const warningText = data?.warning_text || FALLBACK_WARNING_TEXT;

  return (
    <div className="h-full flex flex-col bg-slate-50/70 dark:bg-slate-950 overflow-hidden">
      <div className="px-6 py-4 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 shrink-0 space-y-3">
        {/* Huge High-Contrast Confidentiality Warning Banner */}
        <div className="rounded-xl border-4 border-red-600 dark:border-red-500 bg-red-50 dark:bg-red-950/60 px-6 py-5 space-y-2 shadow-sm">
          <div className="flex items-center gap-2.5 text-2xl font-extrabold text-red-700 dark:text-red-300 tracking-wide">
            <AlertTriangle className="w-7 h-7 shrink-0" />
            <span>{warningTitle}</span>
          </div>
          <p className="text-xl font-bold leading-relaxed text-red-900 dark:text-red-100 select-text">
            {warningText}
          </p>
        </div>

        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-slate-900 dark:text-white">
              📦 团队技能包 · 加密下载中心
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
              {data?.unlocked
                ? `共 ${data.total_count} 个技能包 · 全量合集 ${fmtSize(data.bundle_size_bytes)} · 更新日期：${data.updated_at || '-'}`
                : '受密码保护 · 与「使用教程」共用同一密码，解锁后可单个或全部下载'}
            </p>
          </div>
          <div className="flex items-center gap-2">
            {data?.unlocked && (
              <div className="relative">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜索技能名称或说明…"
                  className="pl-8 pr-3 py-1.5 text-xs rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-slate-800 dark:text-slate-100 w-56 focus:outline-none focus:ring-2 focus:ring-blue-500/30"
                />
              </div>
            )}
            <button
              onClick={handleRefresh}
              disabled={loading}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-xs text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> 刷新列表
            </button>
          </div>
        </div>

        {/* Unlock Bar */}
        {!data?.unlocked ? (
          <form
            onSubmit={handleUnlock}
            className="flex flex-wrap items-center gap-2 px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/60 text-xs"
          >
            <span className="inline-flex items-center gap-1 text-slate-600 dark:text-slate-300">
              <Lock className="w-3.5 h-3.5" /> 请输入与使用教程相同的密码以解锁技能包
            </span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="输入访问密码"
              autoComplete="off"
              className="px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 w-52"
            />
            <button
              type="submit"
              disabled={unlocking}
              className="inline-flex items-center gap-1 px-3 py-1 rounded-md bg-blue-600 hover:bg-blue-700 text-white font-medium disabled:opacity-60"
            >
              <Unlock className="w-3.5 h-3.5" /> {unlocking ? '验证中…' : '解锁技能包'}
            </button>
            <span className="text-slate-400">💡 密码提示：{data?.password_hint || ''}</span>
          </form>
        ) : (
          <div className="space-y-2.5">
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
              <span>🔓 已解锁（与使用教程共享本次会话 · 下载链接 2 小时内有效，关闭软件后需重新输入密码）</span>
              <button
                onClick={handleRelock}
                className="px-2 py-0.5 rounded-md border border-slate-200 dark:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800"
              >
                🔒 重新锁定
              </button>
            </div>

            {/* Install Directory + Download All */}
            <div className="flex flex-wrap items-center gap-2 px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/40 text-xs">
              <span className="text-slate-600 dark:text-slate-300 truncate max-w-md" title={installDir}>
                📁 安装目录：{installDir || data.default_install_dir}
              </span>
              <button
                onClick={handlePickDir}
                className="px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-50 dark:hover:bg-slate-800"
              >
                更改目录
              </button>
              <button
                onClick={() => window.flowcueNative?.revealPath(installDir || data.default_install_dir)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-50 dark:hover:bg-slate-800"
              >
                <FolderOpen className="w-3.5 h-3.5" /> 打开目录
              </button>
              <div className="ml-auto flex flex-wrap items-center gap-2">
                <button
                  onClick={() => handleInstall({ all: true, label: '全部技能包' })}
                  disabled={busyKey !== ''}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-blue-600 hover:bg-blue-700 text-white font-medium disabled:opacity-60"
                >
                  <Download className="w-3.5 h-3.5" />
                  {busyKey === '__ALL__' ? '安装中…' : `一键下载全部并解压 (${data.total_count} 个)`}
                </button>
                <button
                  onClick={() => handleDownloadZip(data.bundle_download_url, data.bundle_filename)}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800"
                >
                  <Archive className="w-3.5 h-3.5" /> 下载全部 ZIP ({fmtSize(data.bundle_size_bytes)})
                </button>
              </div>
            </div>

            {/* Category Chips */}
            <div className="flex flex-wrap items-center gap-1.5">
              {[{ id: '', label: '全部' }, ...(data.categories || [])].map((c) => {
                const active = category === c.id;
                return (
                  <button
                    key={c.id || '__all__'}
                    onClick={() => setCategory(c.id)}
                    className={`px-3 py-1 rounded-full text-xs font-medium border transition-colors ${
                      active
                        ? 'bg-slate-900 text-white border-slate-900 dark:bg-blue-600 dark:border-blue-600'
                        : 'bg-white dark:bg-slate-800 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:border-slate-300 dark:hover:border-slate-600'
                    }`}
                  >
                    {c.label}
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto px-6 py-5">
        {!data?.unlocked ? (
          <div className="max-w-2xl mx-auto mt-10 p-10 rounded-2xl border border-dashed border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-center space-y-2">
            <Lock className="w-8 h-8 text-slate-400 mx-auto" />
            <div className="text-base font-bold text-slate-800 dark:text-slate-100">
              请输入密码解锁技能包
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              解锁后可按需单独下载某个技能，或一键下载全部技能并自动解压到技能目录。
            </p>
          </div>
        ) : filteredItems.length === 0 ? (
          <div className="text-center py-20 text-sm text-slate-400">
            {loading ? '正在加载技能包目录…' : '没有匹配的技能包，试试清空搜索词或切换分类。'}
          </div>
        ) : (
          <div className="space-y-2.5 max-w-5xl">
            {filteredItems.map((it: SkillPackItem) => (
              <div
                key={it.id}
                className="flex flex-col sm:flex-row sm:items-center gap-3 p-4 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-slate-300 dark:hover:border-slate-700 transition-colors"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <h3 className="text-sm font-bold text-slate-900 dark:text-white">{it.title}</h3>
                    {catLabelMap[it.category] && (
                      <span className="px-2 py-0.5 text-[11px] font-medium rounded-full bg-violet-50 text-violet-700 dark:bg-violet-950/60 dark:text-violet-300">
                        {catLabelMap[it.category]}
                      </span>
                    )}
                    {it.installed && (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] font-medium rounded-full bg-emerald-50 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300">
                        <CheckCircle2 className="w-3 h-3" /> 本地已安装
                      </span>
                    )}
                    <span className="text-[11px] text-slate-400">
                      {it.file_count} 个文件 · {fmtSize(it.zip_size_bytes)}
                    </span>
                  </div>
                  <p className="text-xs text-slate-500 dark:text-slate-400 leading-relaxed">
                    {it.description || '暂无简介说明'}
                  </p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    onClick={() => handleInstall({ skill_id: it.id, label: it.title })}
                    disabled={busyKey !== ''}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium disabled:opacity-60"
                  >
                    <Download className="w-3.5 h-3.5" />
                    {busyKey === it.id ? '安装中…' : '下载并安装'}
                  </button>
                  <button
                    onClick={() => handleDownloadZip(it.download_url, it.zip_filename)}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-xs text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800"
                  >
                    <Archive className="w-3.5 h-3.5" /> 保存 ZIP
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
