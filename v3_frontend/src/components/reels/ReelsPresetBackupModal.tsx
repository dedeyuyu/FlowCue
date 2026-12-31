import React, { useCallback, useEffect, useState } from 'react';
import { FolderOpen, Save, X } from 'lucide-react';
import { api } from '../../lib/api';
import type { ReelsPresetBackupInfo } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface ReelsPresetBackupModalProps {
  onClose: () => void;
}

export const ReelsPresetBackupModal: React.FC<ReelsPresetBackupModalProps> = ({ onClose }) => {
  const { pushToast } = useAppStore();
  const [info, setInfo] = useState<ReelsPresetBackupInfo | null>(null);
  const [backing, setBacking] = useState(false);

  const loadInfo = useCallback(async () => {
    try {
      const r = await api.reelsPresetsInfo();
      setInfo(r);
    } catch (e: any) {
      pushToast(`读取预设目录失败: ${e.message}`, 'error');
    }
  }, [pushToast]);

  useEffect(() => {
    loadInfo();
  }, [loadInfo]);

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-2xl p-5 space-y-4 shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between text-sm font-bold">
          <span>📂 字幕与覆层预设目录（双保险备份 + 14 天快照）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        {info && (
          <>
            <div className="grid grid-cols-2 gap-2.5 text-[11px]">
              <div className="p-3 rounded-xl bg-blue-50/70 dark:bg-blue-950/30 border border-blue-200 dark:border-blue-800">
                <div className="text-slate-500">已加载真实字幕预设</div>
                <div className="text-lg font-bold text-blue-700 dark:text-blue-300">{info.subtitle_presets.length} 套</div>
              </div>
              <div className="p-3 rounded-xl bg-violet-50/70 dark:bg-violet-950/30 border border-violet-200 dark:border-violet-800">
                <div className="text-slate-500">已加载覆层预设</div>
                <div className="text-lg font-bold text-violet-700 dark:text-violet-300">{info.overlay_presets.length} 套</div>
              </div>
            </div>

            <div className="space-y-2 text-[11px]">
              <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-semibold">1️⃣ 主预设目录 {info.primary_exists ? '✅' : '⚠️ 未生成'}</div>
                  <div className="font-mono text-slate-500 truncate">{info.paths.primary_file}</div>
                </div>
                <button onClick={() => api.qrReveal(info.paths.primary_dir)} className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-300 dark:border-slate-700 shrink-0 cursor-pointer">
                  <FolderOpen className="w-3 h-3" /> 打开
                </button>
              </div>
              <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-semibold">2️⃣ FlowCue 自动双保险备份 {info.backup_exists ? '✅' : '⚠️ 尚无'}</div>
                  <div className="font-mono text-slate-500 truncate">{info.paths.backup_file}</div>
                </div>
                <button onClick={() => api.qrReveal(info.paths.backup_dir)} className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-300 dark:border-slate-700 shrink-0 cursor-pointer">
                  <FolderOpen className="w-3 h-3" /> 打开
                </button>
              </div>
            </div>

            <div className="space-y-1">
              <div className="font-semibold">🕒 14 天滚动每日快照 ({info.snapshots.length})</div>
              <div className="max-h-36 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-800 divide-y divide-slate-100 dark:divide-slate-800">
                {info.snapshots.length === 0 ? (
                  <div className="p-3 text-center text-slate-400">暂无历史快照</div>
                ) : (
                  info.snapshots.map((s) => (
                    <div key={s.name} className="px-3 py-1.5 flex items-center justify-between font-mono text-[11px]">
                      <span>{s.name}</span>
                      <span className="text-slate-400">{(s.size_bytes / 1024).toFixed(1)} KB</span>
                    </div>
                  ))
                )}
              </div>
            </div>
          </>
        )}

        <div className="flex justify-end gap-2">
          <button
            disabled={backing}
            onClick={async () => {
              setBacking(true);
              try {
                const r = await api.reelsPresetsBackup();
                pushToast(`💾 已完成双保险同步与快照 (${r.synced_action}，清理旧快照 ${r.pruned_count} 个)`, 'success');
                await loadInfo();
              } catch (e: any) {
                pushToast(`备份失败: ${e.message}`, 'error');
              } finally {
                setBacking(false);
              }
            }}
            className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer disabled:opacity-50"
          >
            <Save className="w-3.5 h-3.5" /> 立即双保险备份 + 快照
          </button>
          <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            关闭
          </button>
        </div>
      </div>
    </div>
  );
};
