import React, { useCallback, useEffect, useState } from 'react';
import {
  Cookie,
  Download,
  FlipHorizontal2,
  FolderOpen,
  Hash,
  Pencil,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { api, mediaStreamUrl, mediaThumbUrl } from '../../lib/api';
import { coreWs } from '../../lib/ws';
import type { ProjectMediaImage } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface ProjectMediaPanelProps {
  projectPath: string;
  basePath: string;
  initialDriveUrl: string;
  images: ProjectMediaImage[];
  onImagesChanged: () => void;
}

export const ProjectMediaPanel: React.FC<ProjectMediaPanelProps> = ({
  projectPath,
  basePath,
  initialDriveUrl,
  images,
  onImagesChanged,
}) => {
  const { pushToast } = useAppStore();
  const [urlsText, setUrlsText] = useState(initialDriveUrl || '');
  const [autoRename, setAutoRename] = useState(true);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [rev, setRev] = useState(1);
  const [previewImg, setPreviewImg] = useState<ProjectMediaImage | null>(null);
  const [dlProg, setDlProg] = useState<{ running: boolean; current: number; total: number; msg: string }>({
    running: false,
    current: 0,
    total: 0,
    msg: '',
  });

  // Cookies modal
  const [showCookiesModal, setShowCookiesModal] = useState(false);
  const [cookiesInfo, setCookiesInfo] = useState<{ file_path: string; exists: boolean; summary: Record<string, any> }>({
    file_path: '',
    exists: false,
    summary: {},
  });
  const [cookiesPathDraft, setCookiesPathDraft] = useState('');
  const [cookiesPaste, setCookiesPaste] = useState('');

  useEffect(() => {
    setUrlsText(initialDriveUrl || '');
    setSelected(new Set());
  }, [projectPath, initialDriveUrl]);

  const loadCookies = useCallback(async () => {
    try {
      const r = await api.projGdriveCookiesGet();
      setCookiesInfo({ file_path: r.file_path, exists: r.exists, summary: r.summary || {} });
      setCookiesPathDraft(r.file_path || '');
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    loadCookies();
  }, [loadCookies]);

  useEffect(() => {
    const unsub = coreWs.subscribe((ev) => {
      if (ev.type === 'media_download_progress' && ev.data?.project_path === projectPath) {
        if (ev.data.status === 'running') {
          setDlProg({
            running: true,
            current: Number(ev.data.current || 0),
            total: Number(ev.data.total || 0),
            msg: String(ev.data.entry || ''),
          });
        } else if (ev.data.status === 'done') {
          setDlProg({ running: false, current: 0, total: 0, msg: '' });
          setRev((r) => r + 1);
          onImagesChanged();
          const errs = Array.isArray(ev.data.errors) ? ev.data.errors : [];
          pushToast(
            errs.length
              ? `下载完成 ${ev.data.downloaded || 0} 张，${errs.length} 项失败`
              : `✅ 资源下载完成：共 ${ev.data.downloaded || 0} 张图片`,
            errs.length ? 'warn' : 'success',
          );
        }
      }
    });
    return unsub;
  }, [onImagesChanged, projectPath, pushToast]);

  const toggleSelect = (name: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  };

  const handleUploadLocal = async () => {
    let files: string[] = [];
    if (window.flowcueNative?.pickFiles) {
      files = await window.flowcueNative.pickFiles({
        title: '选择要上传到本项目的图片',
        multi: true,
        filters: [{ name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'] }],
      });
    } else {
      const raw = window.prompt('请输入图片完整路径（多条用逗号分隔）：', '') || '';
      files = raw.split(',').map((s) => s.trim()).filter(Boolean);
    }
    if (!files.length) return;
    try {
      const r = await api.projMediaUpload(projectPath, files);
      setRev((x) => x + 1);
      onImagesChanged();
      pushToast(`📤 已导入 ${r.copied_count} 张本地图片`, 'success');
    } catch (e: any) {
      pushToast(`上传失败: ${e.message}`, 'error');
    }
  };

  const handleFlip = async () => {
    const names = Array.from(selected);
    if (!names.length) return pushToast('请先选择至少一张图片', 'warn');
    try {
      const r = await api.projMediaFlip(projectPath, names);
      setRev((x) => x + 1);
      onImagesChanged();
      pushToast(`↔️ 已左右翻转 ${r.flipped} 张图片`, r.errors.length ? 'warn' : 'success');
    } catch (e: any) {
      pushToast(`翻转失败: ${e.message}`, 'error');
    }
  };

  const handleRenameSingle = async () => {
    const names = Array.from(selected);
    if (names.length !== 1) return pushToast('请选择恰好 1 张图片进行重命名', 'warn');
    const oldName = names[0];
    const nextName = window.prompt('请输入新文件名（保留扩展名可不填后缀，自动同步全分句引用）：', oldName);
    if (!nextName || nextName.trim() === oldName) return;
    try {
      const r = await api.projMediaRename(projectPath, oldName, nextName.trim());
      setSelected(new Set([r.new_name]));
      setRev((x) => x + 1);
      onImagesChanged();
      pushToast(`✏️ 已重命名为 ${r.new_name}（同步更新 ${r.updated_refs} 处引用）`, 'success');
    } catch (e: any) {
      pushToast(`重命名失败: ${e.message}`, 'error');
    }
  };

  const handleAutoNumberProject = async () => {
    if (!window.confirm('确定将本项目所有图片按 FC0001.jpg... 顺序重编号并自动同步分句引用？')) return;
    try {
      await api.projMediaAutoNumber({ scope: 'project', project_path: projectPath });
      setSelected(new Set());
      setRev((x) => x + 1);
      onImagesChanged();
      pushToast('🔢 本项目图片重编号完成', 'success');
    } catch (e: any) {
      pushToast(`重编号失败: ${e.message}`, 'error');
    }
  };

  const handleAutoNumberWorkspace = async () => {
    if (!window.confirm('确定对整个工作区所有项目的图片连续重编号（FC0001...）？')) return;
    try {
      const r = await api.projMediaAutoNumber({ scope: 'workspace', base_path: basePath });
      setSelected(new Set());
      setRev((x) => x + 1);
      onImagesChanged();
      pushToast(`🌐 已完成 ${r.projects_renumbered || 0} 个项目的全局连号`, 'success');
    } catch (e: any) {
      pushToast(`全局连号失败: ${e.message}`, 'error');
    }
  };

  const handleDelete = async () => {
    const names = Array.from(selected);
    if (!names.length) return pushToast('请先选择要删除的图片', 'warn');
    if (!window.confirm(`确定将选中的 ${names.length} 张图片移入回收站并清除对应分句引用？`)) return;
    try {
      const r = await api.projMediaDelete(projectPath, names);
      setSelected(new Set());
      setRev((x) => x + 1);
      onImagesChanged();
      pushToast(`🗑️ 已删除 ${r.deleted} 张图片`, 'info');
    } catch (e: any) {
      pushToast(`删除失败: ${e.message}`, 'error');
    }
  };

  const handleStartDownload = async () => {
    if (!urlsText.trim()) return pushToast('请输入 Google Drive 链接或本地文件夹路径', 'warn');
    try {
      const r = await api.projMediaDownload(projectPath, urlsText.trim(), autoRename);
      setDlProg({ running: true, current: 0, total: r.entry_count, msg: '队列已启动...' });
      pushToast(`📥 已入队下载 ${r.entry_count} 条资源（后台最多 3 并发）`, 'info');
    } catch (e: any) {
      pushToast(`下载启动失败: ${e.message}`, 'error');
    }
  };

  return (
    <div className="h-full flex flex-col min-h-0 bg-slate-50 dark:bg-slate-950 text-xs">
      {/* Download Bar */}
      <div className="p-3 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 space-y-2 shrink-0">
        <div className="flex items-start gap-2">
          <textarea
            rows={2}
            value={urlsText}
            onChange={(e) => setUrlsText(e.target.value)}
            placeholder="每行一个 Google Drive 文件/文件夹链接，或本地图片/文件夹路径..."
            className="flex-1 p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 outline-none focus:border-blue-500 font-mono text-[11px] resize-none"
          />
          <div className="flex flex-col gap-1.5 shrink-0">
            <button
              onClick={handleStartDownload}
              disabled={dlProg.running}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold disabled:opacity-50 cursor-pointer"
            >
              <Download className="w-3.5 h-3.5" />
              {dlProg.running ? `下载中 ${dlProg.current}/${dlProg.total}` : '开始导入下载'}
            </button>
            <div className="flex items-center gap-2">
              <label className="inline-flex items-center gap-1 text-[11px] cursor-pointer">
                <input
                  type="checkbox"
                  checked={autoRename}
                  onChange={(e) => setAutoRename(e.target.checked)}
                  className="accent-blue-600"
                />
                自动编号
              </label>
              <button
                onClick={() => setShowCookiesModal(true)}
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold cursor-pointer ${
                  cookiesInfo.exists
                    ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
                    : 'bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300'
                }`}
              >
                <Cookie className="w-3 h-3" />
                {cookiesInfo.exists ? 'Cookies 已配置' : '配置 Cookies'}
              </button>
            </div>
          </div>
        </div>
        {dlProg.running && (
          <div className="space-y-1">
            <div className="h-1.5 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
              <div
                className="h-full bg-blue-600 transition-all"
                style={{ width: `${dlProg.total ? (dlProg.current / dlProg.total) * 100 : 20}%` }}
              />
            </div>
            <div className="text-[10px] text-slate-500 truncate">正在处理：{dlProg.msg}</div>
          </div>
        )}
      </div>

      {/* Action Toolbar */}
      <div className="px-3 py-2 border-b border-slate-200 dark:border-slate-800 bg-slate-100/70 dark:bg-slate-900/60 flex flex-wrap items-center gap-1.5 shrink-0">
        <button
          onClick={handleUploadLocal}
          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-medium cursor-pointer"
        >
          <Upload className="w-3.5 h-3.5" />
          上传本地图片
        </button>
        <button
          onClick={() => setSelected(new Set(images.map((i) => i.name)))}
          className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer"
        >
          全选
        </button>
        <button
          onClick={() => setSelected(new Set())}
          className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer"
        >
          全不选
        </button>
        <span className="text-slate-500 px-1">已选 {selected.size}/{images.length}</span>

        <button
          onClick={handleFlip}
          disabled={selected.size === 0}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 disabled:opacity-40 cursor-pointer"
        >
          <FlipHorizontal2 className="w-3.5 h-3.5" />
          左右翻转
        </button>
        <button
          onClick={handleRenameSingle}
          disabled={selected.size !== 1}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 disabled:opacity-40 cursor-pointer"
        >
          <Pencil className="w-3.5 h-3.5" />
          重命名
        </button>
        <button
          onClick={handleAutoNumberProject}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-indigo-200 dark:border-indigo-800 bg-white dark:bg-slate-800 text-indigo-700 dark:text-indigo-300 cursor-pointer"
        >
          <Hash className="w-3.5 h-3.5" />
          本项目重编号
        </button>
        <button
          onClick={handleAutoNumberWorkspace}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-violet-200 dark:border-violet-800 bg-white dark:bg-slate-800 text-violet-700 dark:text-violet-300 cursor-pointer"
        >
          <Hash className="w-3.5 h-3.5" />
          全工作区连号
        </button>
        <button
          onClick={handleDelete}
          disabled={selected.size === 0}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-rose-300 dark:border-rose-800 text-rose-600 bg-white dark:bg-slate-800 disabled:opacity-40 cursor-pointer"
        >
          <Trash2 className="w-3.5 h-3.5" />
          删除选中
        </button>
        <div className="flex-1" />
        <button
          onClick={() => api.qrReveal(`${projectPath}\\downloads`)}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer"
        >
          <FolderOpen className="w-3.5 h-3.5 text-amber-600" />
          打开 downloads
        </button>
      </div>

      {/* Thumbnail Grid */}
      <div className="flex-1 overflow-y-auto p-3">
        {images.length === 0 ? (
          <div className="h-full flex items-center justify-center text-slate-400">
            本项目 downloads 目录暂无图片，请粘贴链接下载或点击「上传本地图片」
          </div>
        ) : (
          <div className="grid grid-cols-3 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6 gap-2.5">
            {images.map((im) => {
              const checked = selected.has(im.name);
              return (
                <div
                  key={im.name}
                  onClick={() => toggleSelect(im.name)}
                  onDoubleClick={() => setPreviewImg(im)}
                  className={`relative rounded-xl border p-1.5 cursor-pointer transition-all bg-white dark:bg-slate-900 ${
                    checked
                      ? 'border-blue-500 ring-2 ring-blue-500/30'
                      : 'border-slate-200 dark:border-slate-800 hover:border-slate-400'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onClick={(e) => e.stopPropagation()}
                    onChange={() => toggleSelect(im.name)}
                    className="absolute top-2.5 left-2.5 accent-blue-600 cursor-pointer z-10"
                  />
                  <img
                    src={mediaThumbUrl(im.path, rev, 280)}
                    alt={im.name}
                    loading="lazy"
                    className="w-full aspect-[3/4] object-cover rounded-lg bg-slate-100 dark:bg-slate-800"
                  />
                  <div className="mt-1.5 text-[11px] font-medium truncate text-center" title={im.name}>
                    {im.name}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Lightbox */}
      {previewImg && (
        <div
          className="fixed inset-0 z-50 bg-black/80 flex flex-col items-center justify-center p-6"
          onClick={() => setPreviewImg(null)}
        >
          <img
            src={mediaStreamUrl(previewImg.path, rev)}
            alt={previewImg.name}
            className="max-w-[90vw] max-h-[82vh] object-contain rounded-xl shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          />
          <div className="mt-3 text-white text-sm font-medium">{previewImg.name}</div>
        </div>
      )}

      {/* GDrive Cookies Modal */}
      {showCookiesModal && (
        <div
          className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4"
          onClick={() => setShowCookiesModal(false)}
        >
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-lg p-5 space-y-3 text-xs shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between text-sm font-bold">
              <span>🍪 Google Drive cookies.txt 配置</span>
              <button onClick={() => setShowCookiesModal(false)} className="cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-[11px]">
              状态：{cookiesInfo.exists ? '✅ 已加载' : '⚠️ 未配置'}{' '}
              {cookiesInfo.file_path && <span className="text-slate-500 break-all">({cookiesInfo.file_path})</span>}
              {cookiesInfo.summary?.count !== undefined && (
                <div className="text-slate-500 mt-1">Cookie 条目数：{String(cookiesInfo.summary.count)}</div>
              )}
            </div>
            <div className="space-y-1">
              <div className="text-slate-500">方式一：选择本地 cookies.txt 文件路径</div>
              <div className="flex gap-1.5">
                <input
                  type="text"
                  value={cookiesPathDraft}
                  onChange={(e) => setCookiesPathDraft(e.target.value)}
                  className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
                />
                <button
                  onClick={async () => {
                    const fs = await window.flowcueNative?.pickFiles?.({
                      title: '选择 cookies.txt',
                      filters: [{ name: 'Cookies', extensions: ['txt'] }],
                    });
                    if (fs?.[0]) setCookiesPathDraft(fs[0]);
                  }}
                  className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  浏览
                </button>
              </div>
            </div>
            <div className="space-y-1">
              <div className="text-slate-500">方式二：直接粘贴 Netscape 格式内容（优先）</div>
              <textarea
                rows={4}
                value={cookiesPaste}
                onChange={(e) => setCookiesPaste(e.target.value)}
                placeholder="# Netscape HTTP Cookie File..."
                className="w-full p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono text-[11px]"
              />
            </div>
            <div className="flex justify-between pt-2">
              <button
                onClick={async () => {
                  await api.projGdriveCookiesClear();
                  setCookiesPaste('');
                  setCookiesPathDraft('');
                  await loadCookies();
                  pushToast('已清除 GDrive Cookies 配置', 'info');
                }}
                className="px-3 py-1.5 rounded-lg text-rose-600 border border-rose-300 dark:border-rose-800 cursor-pointer"
              >
                清除配置
              </button>
              <div className="flex gap-2">
                <button onClick={() => setShowCookiesModal(false)} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                  取消
                </button>
                <button
                  onClick={async () => {
                    try {
                      await api.projGdriveCookiesSave(
                        cookiesPaste.trim() ? { content: cookiesPaste } : { file_path: cookiesPathDraft },
                      );
                      setCookiesPaste('');
                      await loadCookies();
                      setShowCookiesModal(false);
                      pushToast('✅ 已保存 GDrive Cookies', 'success');
                    } catch (e: any) {
                      pushToast(`保存失败: ${e.message}`, 'error');
                    }
                  }}
                  className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer"
                >
                  保存
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
