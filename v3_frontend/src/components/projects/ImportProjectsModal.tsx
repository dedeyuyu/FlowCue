import React, { useCallback, useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

interface ImportProjectsModalProps {
  basePath: string;
  onClose: () => void;
  onImported: () => void;
}

export const ImportProjectsModal: React.FC<ImportProjectsModalProps> = ({ basePath, onClose, onImported }) => {
  const { pushToast } = useAppStore();
  const [text, setText] = useState('');
  const [html, setHtml] = useState('');
  const [useCols, setUseCols] = useState(true);
  const [autoDownload, setAutoDownload] = useState(true);
  const [preview, setPreview] = useState<{ columns: string[]; row_count: number; rows: Record<string, string>[] } | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const runPreview = useCallback(async (t: string, h: string) => {
    if (!t.trim() && !h.trim()) {
      setPreview(null);
      return;
    }
    try {
      const r = await api.projImportPreview(t, h);
      setPreview({ columns: r.columns, row_count: r.row_count, rows: r.rows });
    } catch {
      setPreview(null);
    }
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => runPreview(text, html), 220);
    return () => clearTimeout(timer);
  }, [text, html, runPreview]);

  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const clipHtml = e.clipboardData.getData('text/html') || '';
    const clipText = e.clipboardData.getData('text/plain') || '';
    if (clipHtml && clipHtml.toLowerCase().includes('<table')) {
      setHtml(clipHtml);
      setText(clipText);
      e.preventDefault();
      pushToast('📋 已捕获 HTML 表格（保留超链接与单元格内换行）', 'info', 2000);
    } else {
      setHtml('');
    }
  };

  const colKeys = ['name', 'chinese', 'original', 'link', 'title', 'phone', 'notes', 'srt_lines'];

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[92vw] max-w-5xl max-h-[90vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">📥 从表格粘贴批量导入新项目（支持 HTML 超链接与多行引号 TSV）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="p-4 space-y-3 overflow-y-auto flex-1">
          <div className="flex flex-wrap items-center gap-4 text-[11px] text-slate-600 dark:text-slate-300">
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={useCols} onChange={(e) => setUseCols(e.target.checked)} className="accent-blue-600" />
              按系统「导入列映射 (import_columns)」解析
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={autoDownload} onChange={(e) => setAutoDownload(e.target.checked)} className="accent-blue-600" />
              自动后台下载网盘 / 本地链接图片（最多 3 并发）
            </label>
            {html && (
              <span className="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300 font-semibold">
                已识别 HTML 表格
              </span>
            )}
          </div>

          <textarea
            rows={6}
            value={text}
            onPaste={handlePaste}
            onChange={(e) => {
              setText(e.target.value);
              if (!e.target.value.trim()) setHtml('');
            }}
            placeholder="直接从 Google Sheets / Excel 全选复制并 Ctrl+V 粘贴到此处（自动识别 <a href> 网盘链接和单元格内换行）..."
            className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono outline-none focus:border-blue-500"
          />

          {preview && preview.rows.length > 0 && (
            <div className="space-y-1.5">
              <div className="font-semibold text-slate-700 dark:text-slate-200">
                实时解析预览（共 {preview.row_count} 行 · 列映射: {preview.columns.join(' / ')}）
              </div>
              <div className="border border-slate-200 dark:border-slate-800 rounded-xl overflow-auto max-h-60">
                <table className="w-full text-[11px] border-collapse">
                  <thead className="bg-slate-100 dark:bg-slate-800 sticky top-0">
                    <tr>
                      <th className="p-1.5 border-b border-slate-200 dark:border-slate-700 text-left">#</th>
                      {colKeys.map((k) => (
                        <th key={k} className="p-1.5 border-b border-slate-200 dark:border-slate-700 text-left">
                          {k}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {preview.rows.slice(0, 30).map((r, i) => (
                      <tr key={i} className="border-b border-slate-100 dark:border-slate-800">
                        <td className="p-1.5 font-mono text-slate-400">{i + 1}</td>
                        {colKeys.map((k) => (
                          <td key={k} className="p-1.5 max-w-[160px] truncate" title={r[k] || ''}>
                            {r[k] || '—'}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex justify-end gap-2">
          <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            取消
          </button>
          <button
            disabled={submitting || (!text.trim() && !html.trim())}
            onClick={async () => {
              setSubmitting(true);
              try {
                const res = await api.projImport(text, basePath, {
                  html,
                  use_import_columns: useCols,
                  auto_download_links: autoDownload,
                });
                const dlCount = res.download_jobs?.length || 0;
                pushToast(
                  `✅ 已导入 ${res.created_count} 个新项目并自动断句${dlCount ? `，已入队后台下载 ${dlCount} 个资源链接` : ''}`,
                  'success',
                );
                onImported();
                onClose();
              } catch (e: any) {
                pushToast(`导入失败: ${e.message}`, 'error');
              } finally {
                setSubmitting(false);
              }
            }}
            className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold disabled:opacity-40 cursor-pointer"
          >
            {submitting ? '导入中...' : '确认导入'}
          </button>
        </div>
      </div>
    </div>
  );
};
