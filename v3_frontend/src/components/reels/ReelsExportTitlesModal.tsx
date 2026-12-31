import React from 'react';
import { Copy, Save, X } from 'lucide-react';
import { useAppStore } from '../../store/useAppStore';

interface ReelsExportTitlesModalProps {
  rows: { title: string; preset: string; file_name: string }[];
  tsv: string;
  csv: string;
  onClose: () => void;
}

export const ReelsExportTitlesModal: React.FC<ReelsExportTitlesModalProps> = ({ rows, tsv, csv, onClose }) => {
  const { pushToast } = useAppStore();

  const copy = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      pushToast(`📋 已复制 ${label}`, 'success', 1400);
    } catch {
      pushToast('复制失败', 'error');
    }
  };

  const saveFile = async (ext: 'tsv' | 'csv') => {
    const content = ext === 'csv' ? csv : tsv;
    const defaultName = `批量Reels_标题与预设.${ext}`;
    if (window.flowcueNative?.saveTextFile) {
      const r = await window.flowcueNative.saveTextFile({
        title: '保存标题与预设导出',
        defaultPath: defaultName,
        content,
      });
      if (r.ok) pushToast(`💾 已保存至 ${r.filePath}`, 'success');
      return;
    }
    const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = defaultName;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[90vw] max-w-3xl max-h-[82vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">📤 导出标题 / 字幕预设（{rows.length} 条）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-4 py-2 bg-slate-50 dark:bg-slate-950 border-b border-slate-200 dark:border-slate-800 flex flex-wrap gap-1.5">
          <button onClick={() => copy(tsv, '两列 TSV')} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer">
            <Copy className="w-3 h-3" /> 复制两列 TSV
          </button>
          <button onClick={() => copy(rows.map((r) => r.title).join('\n'), '标题整列')} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer">
            <Copy className="w-3 h-3" /> 复制标题列
          </button>
          <button onClick={() => copy(rows.map((r) => r.preset).join('\n'), '预设整列')} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 cursor-pointer">
            <Copy className="w-3 h-3" /> 复制预设列
          </button>
          <div className="flex-1" />
          <button onClick={() => saveFile('tsv')} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 text-white cursor-pointer">
            <Save className="w-3 h-3" /> 保存 .tsv
          </button>
          <button onClick={() => saveFile('csv')} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-indigo-600 text-white cursor-pointer">
            <Save className="w-3 h-3" /> 保存 .csv
          </button>
        </div>

        <div className="flex-1 overflow-auto p-3">
          <table className="w-full border-collapse text-[11px]">
            <thead className="bg-slate-100 dark:bg-slate-800 sticky top-0">
              <tr>
                <th className="p-2 text-left w-10">#</th>
                <th className="p-2 text-left">标题</th>
                <th className="p-2 text-left w-40">预设名称</th>
                <th className="p-2 text-left w-44">文件名</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i} className="border-t border-slate-100 dark:border-slate-800">
                  <td className="p-2 font-mono text-slate-400">{i + 1}</td>
                  <td className="p-2 font-medium">{r.title}</td>
                  <td className="p-2">{r.preset || '—'}</td>
                  <td className="p-2 font-mono text-slate-500 truncate max-w-[180px]">{r.file_name}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
