import React, { useCallback, useEffect, useState } from 'react';
import { Copy, X } from 'lucide-react';
import { api, mediaStreamUrl, mediaThumbUrl } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

interface StoryAssetReviewModalProps {
  projectDir: string;
  projectName: string;
  onClose: () => void;
}

export const StoryAssetReviewModal: React.FC<StoryAssetReviewModalProps> = ({ projectDir, projectName, onClose }) => {
  const { pushToast } = useAppStore();
  const [assets, setAssets] = useState<any[]>([]);
  const [notesDraft, setNotesDraft] = useState<Record<string, string>>({});
  const [zoom, setZoom] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await api.storyGetAssets(projectDir);
      const list = r.assets || [];
      setAssets(list);
      const map: Record<string, string> = {};
      list.forEach((a: any) => { map[a.asset_key] = a.note || ''; });
      setNotesDraft(map);
    } catch (e: any) {
      pushToast(`读取资产失败: ${e.message}`, 'error');
    }
  }, [projectDir, pushToast]);

  useEffect(() => {
    load();
  }, [load]);

  const saveNote = async (a: any) => {
    const val = notesDraft[a.asset_key] || '';
    try {
      await api.storySaveAssetNote(projectDir, a.asset_key, val, { path: a.path, name: a.name, group: a.group || a.folder || '' });
      pushToast('已保存资产备注', 'success', 1200);
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    }
  };

  const exportBrief = async () => {
    try {
      const r = await api.storyExportAssetBrief([projectDir]);
      await navigator.clipboard.writeText(r.markdown || '');
      pushToast(`📋 已导出并复制 AI 资产修改指令 (${r.path})`, 'success');
    } catch (e: any) {
      pushToast(`导出失败: ${e.message}`, 'error');
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[94vw] max-w-6xl h-[88vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">🖼️ 全部资产审核与修改备注 · {projectName} ({assets.length} 项)</span>
          <div className="flex items-center gap-2">
            <button onClick={exportBrief} className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-amber-600 text-white font-semibold cursor-pointer">
              <Copy className="w-3.5 h-3.5" /> 导出并复制 AI 资产修改指令.md
            </button>
            <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-4 grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-3">
          {assets.length === 0 ? (
            <div className="col-span-full text-center text-slate-400 py-16">该项目未扫描到资产图片</div>
          ) : (
            assets.map((a) => (
              <div key={a.asset_key} className="rounded-xl border border-slate-200 dark:border-slate-800 p-2 bg-slate-50/50 dark:bg-slate-950 flex flex-col gap-1.5">
                <img
                  src={mediaThumbUrl(a.path, undefined, 260)}
                  alt={a.name}
                  onClick={() => setZoom(a.path)}
                  className="w-full aspect-square object-cover rounded-lg cursor-zoom-in bg-slate-200 dark:bg-slate-800"
                />
                <div className="text-[11px] font-semibold truncate" title={a.name}>{a.name}</div>
                <textarea
                  rows={2}
                  value={notesDraft[a.asset_key] || ''}
                  onChange={(e) => setNotesDraft((prev) => ({ ...prev, [a.asset_key]: e.target.value }))}
                  onBlur={() => saveNote(a)}
                  placeholder="修改备注..."
                  className="w-full p-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-[11px] resize-none"
                />
              </div>
            ))
          )}
        </div>

        {zoom && (
          <div className="fixed inset-0 z-[60] bg-black/85 flex items-center justify-center p-6" onClick={() => setZoom(null)}>
            <img src={mediaStreamUrl(zoom)} alt="" className="max-w-[90vw] max-h-[86vh] object-contain rounded-xl" />
          </div>
        )}
      </div>
    </div>
  );
};
