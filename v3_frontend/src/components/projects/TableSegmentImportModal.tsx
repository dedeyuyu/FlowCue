import React, { useCallback, useEffect, useState } from 'react';
import { ArrowLeftRight, X } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

interface TableSegmentImportModalProps {
  projectPath: string;
  onClose: () => void;
  onApplied: () => void;
}

export const TableSegmentImportModal: React.FC<TableSegmentImportModalProps> = ({
  projectPath,
  onClose,
  onApplied,
}) => {
  const { pushToast } = useAppStore();
  const [text, setText] = useState('');
  const [html, setHtml] = useState('');
  const [skipHeader, setSkipHeader] = useState(true);
  const [textCol, setTextCol] = useState(0);
  const [imageCol, setImageCol] = useState(1);
  const [rows, setRows] = useState<
    { text: string; length: number; duration: number; raw_image: string; matched_image: string; image_status: string }[]
  >([]);

  const runPreview = useCallback(async () => {
    if (!text.trim() && !html.trim()) {
      setRows([]);
      return;
    }
    try {
      const r = await api.projTableImportSegments({
        path: projectPath,
        text,
        html,
        skip_header: skipHeader,
        text_col: textCol,
        image_col: imageCol,
        preview_only: true,
      });
      setRows(r.rows || []);
    } catch {
      setRows([]);
    }
  }, [projectPath, text, html, skipHeader, textCol, imageCol]);

  useEffect(() => {
    const t = setTimeout(runPreview, 200);
    return () => clearTimeout(t);
  }, [runPreview]);

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[90vw] max-w-4xl max-h-[88vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">📋 单任务表格复制导入（断行文案 + 图片名匹配）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="p-4 space-y-3 overflow-y-auto flex-1">
          <div className="flex flex-wrap items-center gap-3">
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={skipHeader} onChange={(e) => setSkipHeader(e.target.checked)} className="accent-blue-600" />
              跳过首行表头
            </label>
            <label className="inline-flex items-center gap-1">
              文案列序号:
              <input
                type="number"
                min={0}
                value={textCol}
                onChange={(e) => setTextCol(Math.max(0, Number(e.target.value)))}
                className="w-12 px-1.5 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center"
              />
            </label>
            <button
              onClick={() => {
                setTextCol(imageCol);
                setImageCol(textCol);
              }}
              className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              <ArrowLeftRight className="w-3 h-3" /> 交换列
            </button>
            <label className="inline-flex items-center gap-1">
              图片名列序号:
              <input
                type="number"
                min={0}
                value={imageCol}
                onChange={(e) => setImageCol(Math.max(0, Number(e.target.value)))}
                className="w-12 px-1.5 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center"
              />
            </label>
          </div>

          <textarea
            rows={5}
            value={text}
            onPaste={(e) => {
              const ch = e.clipboardData.getData('text/html') || '';
              if (ch && ch.toLowerCase().includes('<table')) setHtml(ch);
              else setHtml('');
            }}
            onChange={(e) => {
              setText(e.target.value);
              if (!e.target.value.trim()) setHtml('');
            }}
            placeholder="从 Excel / Google Sheets 复制 2 列以上粘贴至此（如：文案 [Tab] 图片名）..."
            className="w-full p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono outline-none focus:border-blue-500"
          />

          <div className="border border-slate-200 dark:border-slate-800 rounded-xl overflow-auto max-h-64">
            <table className="w-full text-[11px] border-collapse">
              <thead className="bg-slate-100 dark:bg-slate-800 sticky top-0">
                <tr>
                  <th className="p-1.5 text-left w-10">#</th>
                  <th className="p-1.5 text-left">清洗后文案</th>
                  <th className="p-1.5 text-center w-14">字数</th>
                  <th className="p-1.5 text-center w-14">秒数</th>
                  <th className="p-1.5 text-left w-28">表格图片名</th>
                  <th className="p-1.5 text-left w-28">本地匹配状态</th>
                </tr>
              </thead>
              <tbody>
                {rows.length === 0 ? (
                  <tr><td colSpan={6} className="p-4 text-center text-slate-400">粘贴表格后将自动显示 6 列预览</td></tr>
                ) : (
                  rows.map((r, i) => (
                    <tr key={i} className="border-t border-slate-100 dark:border-slate-800">
                      <td className="p-1.5 font-mono text-slate-400">{i + 1}</td>
                      <td className="p-1.5">{r.text}</td>
                      <td className="p-1.5 text-center font-mono">{r.length}</td>
                      <td className="p-1.5 text-center font-mono">{r.duration}s</td>
                      <td className="p-1.5 truncate max-w-[120px]">{r.raw_image || '—'}</td>
                      <td className="p-1.5">{r.image_status}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex justify-end gap-2">
          <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            取消
          </button>
          <button
            disabled={rows.length === 0}
            onClick={async () => {
              try {
                const res = await api.projTableImportSegments({
                  path: projectPath,
                  text,
                  html,
                  skip_header: skipHeader,
                  text_col: textCol,
                  image_col: imageCol,
                  preview_only: false,
                });
                pushToast(`✅ 已覆盖写入 ${res.count} 条分句`, 'success');
                onApplied();
                onClose();
              } catch (e: any) {
                pushToast(`导入失败: ${e.message}`, 'error');
              }
            }}
            className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold disabled:opacity-40 cursor-pointer"
          >
            确认覆盖写入分句 ({rows.length})
          </button>
        </div>
      </div>
    </div>
  );
};
