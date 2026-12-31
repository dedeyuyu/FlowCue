import React, { useEffect, useState } from 'react';
import { ClipboardPaste, Maximize2, Undo2, X } from 'lucide-react';
import { api } from '../../lib/api';
import type { ProjectSummaryRow } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface MetaRow {
  path: string;
  name: string;
  title_brief: string;
  custom_srt_text: string;
  spanish_text: string;
  chinese_text: string;
  phone_card_name: string;
}

type EditableField = 'title_brief' | 'custom_srt_text' | 'spanish_text' | 'chinese_text' | 'phone_card_name';

function parseRfc4180SingleColumn(raw: string): string[] {
  const s = raw.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const out: string[] = [];
  let i = 0;
  while (i < s.length) {
    if (s[i] === '"') {
      i++;
      let cell = '';
      while (i < s.length) {
        if (s[i] === '"' && s[i + 1] === '"') {
          cell += '"';
          i += 2;
        } else if (s[i] === '"') {
          i++;
          break;
        } else {
          cell += s[i++];
        }
      }
      // skip rest of line until newline
      while (i < s.length && s[i] !== '\n') i++;
      if (i < s.length && s[i] === '\n') i++;
      out.push(cell.trim());
    } else {
      let cell = '';
      while (i < s.length && s[i] !== '\n') {
        if (s[i] === '\t') {
          while (i < s.length && s[i] !== '\n') i++;
          break;
        }
        cell += s[i++];
      }
      if (i < s.length && s[i] === '\n') i++;
      out.push(cell.trim());
    }
  }
  while (out.length && !out[out.length - 1]) out.pop();
  return out;
}

interface ProjectMetadataEditorModalProps {
  allProjects: ProjectSummaryRow[];
  checkedPaths: Set<string>;
  onClose: () => void;
  onSaved: () => void;
}

export const ProjectMetadataEditorModal: React.FC<ProjectMetadataEditorModalProps> = ({
  allProjects,
  checkedPaths,
  onClose,
  onSaved,
}) => {
  const { pushToast } = useAppStore();
  const buildRows = (src: ProjectSummaryRow[]): MetaRow[] =>
    src.map((p) => ({
      path: p.path,
      name: `${String(p.index).padStart(2, '0')}_${p.col1_name || p.id}`,
      title_brief: p.title_brief || '',
      custom_srt_text: p.custom_srt_text || '',
      spanish_text: p.spanish_text || '',
      chinese_text: p.chinese_text || '',
      phone_card_name: p.phone_card_name || '',
    }));

  const [onlyChecked, setOnlyChecked] = useState(checkedPaths.size > 0);
  const [rows, setRows] = useState<MetaRow[]>(() =>
    buildRows(checkedPaths.size > 0 ? allProjects.filter((p) => checkedPaths.has(p.path)) : allProjects),
  );
  const [initialSnapshot] = useState<Record<string, MetaRow>>(() => {
    const map: Record<string, MetaRow> = {};
    for (const r of buildRows(allProjects)) map[r.path] = r;
    return map;
  });
  const [history, setHistory] = useState<MetaRow[][]>([]);
  const [resegment, setResegment] = useState(false);
  const [zoomCell, setZoomCell] = useState<{ rowIdx: number; field: EditableField; label: string } | null>(null);

  const pushHistory = (prev: MetaRow[]) => {
    setHistory((h) => [...h.slice(-24), prev.map((r) => ({ ...r }))]);
  };

  const handleUndo = () => {
    setHistory((h) => {
      if (!h.length) return h;
      const prev = h[h.length - 1];
      setRows(prev);
      pushToast('↩️ 已撤销上一步修改', 'info', 1200);
      return h.slice(0, -1);
    });
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !zoomCell) {
        e.preventDefault();
        handleUndo();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [zoomCell]);

  const updateCell = (idx: number, field: EditableField, val: string) => {
    setRows((prev) => {
      pushHistory(prev);
      return prev.map((r, i) => (i === idx ? { ...r, [field]: val } : r));
    });
  };

  const handlePasteColumn = async (field: EditableField, label: string) => {
    let raw = '';
    try {
      raw = await navigator.clipboard.readText();
    } catch {
      raw = window.prompt(`请粘贴「${label}」整列内容（支持引号多行单元格）：`, '') || '';
    }
    if (!raw.trim()) return pushToast('剪贴板为空', 'warn');
    const vals = parseRfc4180SingleColumn(raw);
    if (!vals.length) return;
    setRows((prev) => {
      pushHistory(prev);
      return prev.map((r, i) => (i < vals.length ? { ...r, [field]: vals[i] } : r));
    });
    pushToast(`📋 已整列填充 ${Math.min(vals.length, rows.length)} 行「${label}」`, 'info');
  };

  const isRowDirty = (r: MetaRow) => {
    const orig = initialSnapshot[r.path];
    if (!orig) return false;
    return (
      orig.title_brief !== r.title_brief ||
      orig.custom_srt_text !== r.custom_srt_text ||
      orig.spanish_text !== r.spanish_text ||
      orig.chinese_text !== r.chinese_text ||
      orig.phone_card_name !== r.phone_card_name
    );
  };

  const toggleOnlyChecked = (nextVal: boolean) => {
    setOnlyChecked(nextVal);
    setRows((prev) => {
      const byPath = new Map(prev.map((r) => [r.path, r]));
      const src = nextVal && checkedPaths.size > 0 ? allProjects.filter((p) => checkedPaths.has(p.path)) : allProjects;
      return src.map((p) => byPath.get(p.path) || buildRows([p])[0]);
    });
  };

  const fieldDefs: { key: EditableField; label: string; color: string }[] = [
    { key: 'title_brief', label: '标题与备注', color: 'bg-violet-100 text-violet-700 dark:bg-violet-950 dark:text-violet-300' },
    { key: 'custom_srt_text', label: '断行字幕', color: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300' },
    { key: 'spanish_text', label: '外语文案', color: 'bg-blue-100 text-blue-700 dark:bg-blue-950 dark:text-blue-300' },
    { key: 'chinese_text', label: '中文文案', color: 'bg-cyan-100 text-cyan-800 dark:bg-cyan-950 dark:text-cyan-300' },
    { key: 'phone_card_name', label: '电话卡预设', color: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300' },
  ];

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-3" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[96vw] h-[90vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">📝 批量任务信息编辑器（多行防串行整列粘贴 · 25 步撤销 · 单元格放大）</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-4 py-2 border-b border-slate-100 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 flex flex-wrap items-center gap-1.5">
          {fieldDefs.map((f) => (
            <button
              key={f.key}
              onClick={() => handlePasteColumn(f.key, f.label)}
              className={`inline-flex items-center gap-1 px-2 py-1 rounded-lg font-medium cursor-pointer ${f.color}`}
            >
              <ClipboardPaste className="w-3 h-3" />
              粘贴「{f.label}」列
            </button>
          ))}
          <button
            onClick={handleUndo}
            disabled={history.length === 0}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 disabled:opacity-40 cursor-pointer ml-2"
          >
            <Undo2 className="w-3.5 h-3.5" />
            撤销 ({history.length})
          </button>
          <div className="flex-1" />
          <label className="inline-flex items-center gap-1 cursor-pointer">
            <input type="checkbox" checked={onlyChecked} onChange={(e) => toggleOnlyChecked(e.target.checked)} className="accent-blue-600" />
            仅看已勾选 ({checkedPaths.size})
          </label>
          <label className="inline-flex items-center gap-1 ml-2 cursor-pointer">
            <input type="checkbox" checked={resegment} onChange={(e) => setResegment(e.target.checked)} className="accent-blue-600" />
            修改外语文案后自动重新断句
          </label>
        </div>

        <div className="flex-1 overflow-auto p-3">
          <table className="w-full border-collapse text-[11px]">
            <thead className="bg-slate-100 dark:bg-slate-800 sticky top-0 z-10">
              <tr>
                <th className="p-2 text-left w-44 border border-slate-200 dark:border-slate-700">项目名</th>
                {fieldDefs.map((f) => (
                  <th key={f.key} className="p-2 text-left border border-slate-200 dark:border-slate-700">{f.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => {
                const dirty = isRowDirty(r);
                return (
                  <tr
                    key={r.path}
                    className={dirty ? 'bg-amber-50/60 dark:bg-amber-950/20' : 'hover:bg-slate-50 dark:hover:bg-slate-800/40'}
                  >
                    <td className="p-1.5 border border-slate-200 dark:border-slate-800 align-top font-semibold">
                      <div className="truncate w-40" title={r.name}>
                        {dirty && <span className="text-amber-600 mr-1">●</span>}
                        {i + 1}. {r.name}
                      </div>
                    </td>
                    {fieldDefs.map((f) => (
                      <td key={f.key} className="p-1 border border-slate-200 dark:border-slate-800 align-top relative group">
                        <textarea
                          rows={2}
                          value={r[f.key]}
                          onChange={(e) => updateCell(i, f.key, e.target.value)}
                          onDoubleClick={() => setZoomCell({ rowIdx: i, field: f.key, label: f.label })}
                          className="w-full min-w-[140px] p-1 rounded border border-transparent focus:border-blue-500 bg-transparent resize-y outline-none"
                        />
                        <button
                          onClick={() => setZoomCell({ rowIdx: i, field: f.key, label: f.label })}
                          title="放大编辑"
                          className="absolute top-1 right-1 opacity-0 group-hover:opacity-100 p-0.5 rounded bg-slate-200/80 dark:bg-slate-700 cursor-pointer"
                        >
                          <Maximize2 className="w-3 h-3" />
                        </button>
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-slate-500">已修改 {rows.filter(isRowDirty).length} / {rows.length} 行（双击任意单元格可放大编辑）</span>
          <div className="flex gap-2">
            <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
              取消
            </button>
            <button
              onClick={async () => {
                try {
                  const res = await api.projBatchMetadata(rows.map((r) => ({ ...r, resegment })));
                  pushToast(`✅ 已保存 ${res.updated_count} 个大任务（已自动提取标题口播句与电话卡路径）`, 'success');
                  onSaved();
                  onClose();
                } catch (e: any) {
                  pushToast(`保存失败: ${e.message}`, 'error');
                }
              }}
              className="px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer"
            >
              保存全部修改
            </button>
          </div>
        </div>

        {zoomCell && rows[zoomCell.rowIdx] && (
          <div
            className="fixed inset-0 z-[60] bg-black/60 flex items-center justify-center p-4"
            onClick={() => setZoomCell(null)}
          >
            <div
              className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-2xl p-4 space-y-3 shadow-2xl"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-center justify-between text-sm font-bold">
                <span>放大编辑 · {rows[zoomCell.rowIdx].name} — {zoomCell.label}</span>
                <button onClick={() => setZoomCell(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
              </div>
              <textarea
                rows={12}
                autoFocus
                value={rows[zoomCell.rowIdx][zoomCell.field]}
                onChange={(e) => updateCell(zoomCell.rowIdx, zoomCell.field, e.target.value)}
                className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono text-xs outline-none focus:border-blue-500"
              />
              <div className="flex justify-end">
                <button onClick={() => setZoomCell(null)} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer">
                  完成
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
