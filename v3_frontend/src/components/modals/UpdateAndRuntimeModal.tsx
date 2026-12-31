import React, { useEffect, useState } from 'react';
import { CheckCircle2, Download, ExternalLink, Puzzle, RefreshCw, X, XCircle } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

export const UpdateAndRuntimeModal: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const { pushToast, legacyVersion, coreVersion } = useAppStore();
  const [checking, setChecking] = useState(false);
  const [updateInfo, setUpdateInfo] = useState<{
    ok: boolean;
    current_version: string;
    latest_version?: string;
    has_update?: boolean;
    notes?: string;
    page_url?: string;
    setup_url?: string;
    ext_url?: string;
    error?: string;
  } | null>(null);
  const [runtime, setRuntime] = useState<{
    ffmpeg_path: string;
    ffmpeg_ready: boolean;
    ffprobe_path: string;
    ffprobe_ready: boolean;
    videokit_dir: string;
    videokit_ready: boolean;
    bundled_extension_dir: string;
    bundled_extension_version: string;
  } | null>(null);
  const [syncing, setSyncing] = useState(false);

  const loadRuntime = () => api.runtimeStatus().then(setRuntime).catch(() => {});

  useEffect(() => {
    loadRuntime();
  }, []);

  const handleCheck = async () => {
    setChecking(true);
    try {
      const res = await api.updateCheck();
      setUpdateInfo(res);
      if (res.ok) {
        pushToast(res.has_update ? `发现新版本 ${res.latest_version}` : '当前已是最新版本', res.has_update ? 'info' : 'success');
      } else {
        pushToast(res.error || '检查更新失败', 'warn');
      }
    } catch (e: any) {
      pushToast(`检查更新失败: ${e.message}`, 'error');
    } finally {
      setChecking(false);
    }
  };

  const handleSyncExt = async () => {
    setSyncing(true);
    try {
      const res = await api.updateSyncExtension();
      pushToast(`已同步内置插件 v${res.bundled_version || '?'} (${res.synced?.length || 0} 个目录)`, 'success');
      loadRuntime();
    } catch (e: any) {
      pushToast(`同步插件失败: ${e.message}`, 'error');
    } finally {
      setSyncing(false);
    }
  };

  const openUrl = (u?: string) => {
    if (!u) return;
    if (window.flowcueNative?.openExternal) window.flowcueNative.openExternal(u);
    else window.open(u, '_blank');
  };

  const Row = ({ label, ready, detail }: { label: string; ready?: boolean; detail?: string }) => (
    <div className="px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-800 flex items-center justify-between gap-3">
      <div className="min-w-0 flex-1">
        <div className="font-semibold">{label}</div>
        <div className="text-[11px] text-slate-400 truncate" title={detail}>{detail || '未检测到'}</div>
      </div>
      {ready ? (
        <span className="inline-flex items-center gap-1 text-emerald-600 font-semibold shrink-0">
          <CheckCircle2 className="w-4 h-4" /> 就绪
        </span>
      ) : (
        <span className="inline-flex items-center gap-1 text-rose-500 font-semibold shrink-0">
          <XCircle className="w-4 h-4" /> 缺失
        </span>
      )}
    </div>
  );

  return (
    <div onClick={onClose} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
      <div
        onClick={(e) => e.stopPropagation()}
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-2xl max-h-[88vh] flex flex-col overflow-hidden shadow-2xl text-xs"
      >
        <div className="px-5 py-3.5 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="font-bold text-sm flex items-center gap-2">
            <Download className="w-4 h-4 text-blue-600" />
            <span>检查更新 · 插件同步 · 运行环境体检</span>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <div>
                <div className="font-bold text-sm">FlowCue v3.0 ({coreVersion}) · 兼容内核 v{legacyVersion}</div>
                <div className="text-[11px] text-slate-400">与经典版共用 %APPDATA% 数据目录，可随时并行运行</div>
              </div>
              <button
                onClick={handleCheck}
                disabled={checking}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer disabled:opacity-60"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${checking ? 'animate-spin' : ''}`} />
                {checking ? '检查中...' : '检查 GitHub 更新'}
              </button>
            </div>

            {updateInfo && (
              <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-semibold">
                    {updateInfo.ok
                      ? updateInfo.has_update
                        ? `🆕 发现新版本: ${updateInfo.latest_version}`
                        : `✅ 已是最新版本 (${updateInfo.latest_version || updateInfo.current_version})`
                      : `❌ ${updateInfo.error}`}
                  </span>
                  <div className="flex items-center gap-2">
                    {updateInfo.setup_url && (
                      <button onClick={() => openUrl(updateInfo.setup_url)} className="px-2.5 py-1 rounded bg-emerald-600 text-white cursor-pointer">
                        下载安装包
                      </button>
                    )}
                    {updateInfo.ext_url && (
                      <button onClick={() => openUrl(updateInfo.ext_url)} className="px-2.5 py-1 rounded bg-indigo-600 text-white cursor-pointer">
                        下载插件包
                      </button>
                    )}
                    {updateInfo.page_url && (
                      <button onClick={() => openUrl(updateInfo.page_url)} className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-300 dark:border-slate-700 cursor-pointer">
                        <ExternalLink className="w-3 h-3" /> Release 页
                      </button>
                    )}
                  </div>
                </div>
                {updateInfo.notes && <pre className="whitespace-pre-wrap text-[11px] text-slate-500 max-h-36 overflow-y-auto">{updateInfo.notes}</pre>}
              </div>
            )}
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-bold text-sm flex items-center gap-1.5">
                <Puzzle className="w-4 h-4 text-indigo-500" /> 浏览器扩展同步
              </span>
              <button
                onClick={handleSyncExt}
                disabled={syncing}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer disabled:opacity-60"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${syncing ? 'animate-spin' : ''}`} />
                同步至本地已解压插件目录
              </button>
            </div>
            <Row
              label={`内置 FlowCue 扩展 v${runtime?.bundled_extension_version || '—'}`}
              ready={Boolean(runtime?.bundled_extension_dir)}
              detail={runtime?.bundled_extension_dir}
            />
          </div>

          <div className="space-y-2">
            <div className="font-bold text-sm">底层音视频与渲染运行环境</div>
            <div className="space-y-1.5">
              <Row label="FFmpeg" ready={runtime?.ffmpeg_ready} detail={runtime?.ffmpeg_path} />
              <Row label="FFprobe" ready={runtime?.ffprobe_ready} detail={runtime?.ffprobe_path} />
              <Row label="VideoKit (批量 Reels 引擎)" ready={runtime?.videokit_ready} detail={runtime?.videokit_dir} />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
