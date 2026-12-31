import React, { useEffect, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  Download,
  Palette,
  Plus,
  RotateCcw,
  Save,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

type PresetKind = 'template' | 'motion' | 'batch_template';

const DEFAULT_COLORS = [
  { label: '默认无色', value: '' },
  { label: '浅蓝', value: '#DBEAFE' },
  { label: '浅绿', value: '#DCFCE7' },
  { label: '浅黄', value: '#FEF9C3' },
  { label: '浅橙', value: '#FFEDD5' },
  { label: '浅粉', value: '#FCE7F3' },
  { label: '浅紫', value: '#F3E8FF' },
  { label: '浅青', value: '#CFFAFE' },
];

export const TemplateConfigModal: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const { pushToast } = useAppStore();
  const [kind, setKind] = useState<PresetKind>('template');
  const [templates, setTemplates] = useState<any[]>([]);
  const [motions, setMotions] = useState<any[]>([]);
  const [batchTemplates, setBatchTemplates] = useState<any[]>([]);
  const [batchCats, setBatchCats] = useState<string[]>([]);
  const [palette, setPalette] = useState<{ label?: string; name?: string; hex?: string; color?: string; value?: string }[]>([]);
  const [selectedCat, setSelectedCat] = useState('');
  const [editing, setEditing] = useState<any | null>(null);
  const [checkedBatchIds, setCheckedBatchIds] = useState<Set<string>>(new Set());

  const [showTableImport, setShowTableImport] = useState(false);
  const [importText, setImportText] = useState('');
  const [importMode, setImportMode] = useState<'append' | 'overwrite'>('append');

  const applySnap = (res: any) => {
    if (res.templates) setTemplates(res.templates);
    if (res.motions) setMotions(res.motions);
    if (res.batch_templates) setBatchTemplates(res.batch_templates);
    if (res.batch_categories) setBatchCats(res.batch_categories);
    if (res.color_palette) setPalette(res.color_palette);
  };

  const load = async () => {
    try {
      const res = await api.presetsGetAll();
      applySnap(res);
    } catch (e: any) {
      pushToast(`加载预设失败: ${e.message}`, 'error');
    }
  };

  useEffect(() => {
    load();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const items = kind === 'template'
    ? templates
    : kind === 'motion'
    ? motions
    : batchTemplates.filter((b) => !selectedCat || (b.category || '') === selectedCat);

  const colorChoices = palette.length > 0
    ? [{ label: '默认无色', value: '' }, ...palette.map((c: any) => {
        if (typeof c === 'string') return { label: c, value: c };
        return { label: c.name || c.label || c.hex || c.color || '', value: c.hex || c.color || c.value || '' };
      }).filter((c) => c.value)]
    : DEFAULT_COLORS;

  const handleSave = async () => {
    if (!editing || !editing.name?.trim()) return pushToast('预设名称不能为空', 'warn');
    if (kind === 'template' && !String(editing.content || '').includes('{spanish_text}')) {
      if (!window.confirm('模板内容未包含 {spanish_text} 占位符，仍要保存吗？')) return;
    }
    try {
      const res = await api.presetsSave({
        kind,
        id: editing.id || '',
        name: editing.name.trim(),
        content: editing.content || '',
        color: editing.color || '',
        group: editing.group || '',
        category: editing.category || '',
      });
      applySnap(res);
      pushToast(`已保存预设「${editing.name}」`, 'success');
      setEditing(null);
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    }
  };

  const handleDelete = async (id: string) => {
    if (!window.confirm('确认删除该预设？')) return;
    try {
      const res = await api.presetsDelete(kind, id);
      applySnap(res);
      if (editing?.id === id) setEditing(null);
      pushToast('已删除预设', 'info');
    } catch (e: any) {
      pushToast(`删除失败: ${e.message}`, 'error');
    }
  };

  const handleMove = async (idx: number, dir: -1 | 1) => {
    const src = kind === 'template' ? [...templates] : kind === 'motion' ? [...motions] : [...batchTemplates];
    const target = idx + dir;
    if (target < 0 || target >= src.length) return;
    const tmp = src[idx];
    src[idx] = src[target];
    src[target] = tmp;
    const res = await api.presetsReorder(kind, src.map((x) => x.id));
    applySnap(res);
  };

  const handleReset = async () => {
    if (!window.confirm('确认重置当前分类预设为系统默认？（建议先导出备份）')) return;
    const res = await api.presetsReset(kind);
    applySnap(res);
    pushToast('已恢复默认预设', 'info');
  };

  const handleExport = async () => {
    try {
      const data = await api.presetsExportJson();
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `flowcue_presets_backup.json`;
      a.click();
      URL.revokeObjectURL(url);
      pushToast('已导出预设备份 JSON', 'success');
    } catch (e: any) {
      pushToast(`导出失败: ${e.message}`, 'error');
    }
  };

  const handleImportJson = async (ev: React.ChangeEvent<HTMLInputElement>) => {
    const file = ev.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const json = JSON.parse(text);
      const res = await api.presetsImportJson(json);
      applySnap(res);
      pushToast('已增量导入预设 JSON', 'success');
    } catch (e: any) {
      pushToast(`导入失败: ${e.message}`, 'error');
    }
    ev.target.value = '';
  };

  return (
    <div onClick={onClose} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
      <div
        onClick={(e) => e.stopPropagation()}
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-5xl h-[86vh] flex flex-col overflow-hidden shadow-2xl text-xs"
      >
        {/* Header */}
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-bold text-sm">
            <Palette className="w-4 h-4 text-amber-500" />
            <span>预设与模板管理</span>
          </div>
          <div className="flex items-center gap-1 rounded-lg bg-slate-100 dark:bg-slate-800 p-0.5">
            {([
              ['template', `📝 提示词模板 (${templates.length})`],
              ['motion', `🎥 运镜预设 (${motions.length})`],
              ['batch_template', `🚀 批量模板 (${batchTemplates.length})`],
            ] as const).map(([k, lbl]) => (
              <button
                key={k}
                onClick={() => { setKind(k); setEditing(null); }}
                className={`px-3 py-1 rounded-md font-semibold cursor-pointer ${kind === k ? 'bg-white dark:bg-slate-700 shadow-xs' : 'text-slate-500'}`}
              >
                {lbl}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-1.5">
            <button onClick={handleExport} className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 cursor-pointer">
              <Download className="w-3.5 h-3.5" /> 导出 JSON
            </button>
            <label className="inline-flex items-center gap-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 cursor-pointer">
              <Upload className="w-3.5 h-3.5" /> 导入 JSON
              <input type="file" accept=".json" onChange={handleImportJson} className="hidden" />
            </label>
            <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Sub-toolbar */}
        <div className="px-4 py-2 border-b border-slate-100 dark:border-slate-800 flex flex-wrap items-center gap-2 bg-slate-50/70 dark:bg-slate-900/60">
          <button
            onClick={() => setEditing({ id: '', name: '', content: kind === 'template' ? '{spanish_text}' : '', color: '', group: '', category: selectedCat })}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-900 dark:bg-blue-600 text-white font-semibold cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" /> 新建预设
          </button>
          <button
            onClick={() => setShowTableImport((v) => !v)}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            📋 表格两列批量导入
          </button>
          <button
            onClick={handleReset}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <RotateCcw className="w-3.5 h-3.5" /> 重置默认
          </button>

          {kind === 'batch_template' && (
            <div className="ml-auto flex items-center gap-1.5 flex-wrap">
              <select value={selectedCat} onChange={(e) => setSelectedCat(e.target.value)} className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800">
                <option value="">全部分类</option>
                {batchCats.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
              <button
                onClick={async () => {
                  const n = window.prompt('新增批量模板分类名称：');
                  if (n?.trim()) applySnap(await api.presetsBatchCategories('add', n.trim()));
                }}
                className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 cursor-pointer"
              >
                ＋分类
              </button>
              {selectedCat && (
                <button
                  onClick={async () => {
                    if (!window.confirm(`删除分类「${selectedCat}」？`)) return;
                    applySnap(await api.presetsBatchCategories('delete', selectedCat));
                    setSelectedCat('');
                  }}
                  className="px-2 py-1 rounded text-rose-500 border border-rose-200 cursor-pointer"
                >
                  删分类
                </button>
              )}
              {checkedBatchIds.size > 0 && (
                <button
                  onClick={async () => {
                    const cat = window.prompt(`将已选 ${checkedBatchIds.size} 项归入分类：`, selectedCat);
                    if (cat !== null) {
                      applySnap(await api.presetsBatchCategories('assign', cat.trim(), Array.from(checkedBatchIds)));
                      setCheckedBatchIds(new Set());
                      pushToast('已完成批量归类', 'success');
                    }
                  }}
                  className="px-2 py-1 rounded bg-amber-500 text-white font-semibold cursor-pointer"
                >
                  批量归类 ({checkedBatchIds.size})
                </button>
              )}
            </div>
          )}
        </div>

        {/* Table Import Panel */}
        {showTableImport && (
          <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 bg-amber-50/50 dark:bg-amber-950/20 space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-semibold">从 Excel/表格粘贴两列（`名称\t提示词内容`）</span>
              <div className="flex items-center gap-2">
                <select value={importMode} onChange={(e) => setImportMode(e.target.value as any)} className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800">
                  <option value="append">跳过重名（仅追加）</option>
                  <option value="overwrite">覆盖重名内容</option>
                </select>
                <button
                  onClick={async () => {
                    try {
                      const res = await api.presetsImportTable({ kind, text: importText, mode: importMode, category: selectedCat });
                      applySnap(res);
                      setImportText('');
                      setShowTableImport(false);
                      pushToast(`批量导入完成：新增 ${res.added} 条，更新 ${res.updated} 条`, 'success');
                    } catch (e: any) {
                      pushToast(`导入失败: ${e.message}`, 'error');
                    }
                  }}
                  className="px-3 py-1 rounded bg-blue-600 text-white font-semibold cursor-pointer"
                >
                  执行导入
                </button>
              </div>
            </div>
            <textarea
              rows={4}
              value={importText}
              onChange={(e) => setImportText(e.target.value)}
              placeholder="预设名1	提示词内容1&#10;预设名2	提示词内容2"
              className="w-full p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-950 font-mono"
            />
          </div>
        )}

        {/* Split: List + Editor */}
        <div className="flex-1 min-h-0 flex overflow-hidden">
          <div className="w-80 shrink-0 border-r border-slate-200 dark:border-slate-800 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800">
            {items.map((it, idx) => {
              const active = editing?.id === it.id;
              return (
                <div
                  key={it.id}
                  onClick={() => setEditing({ ...it })}
                  style={it.color ? { backgroundColor: `${it.color}33` } : undefined}
                  className={`px-3 py-2 flex items-center gap-2 cursor-pointer ${active ? 'ring-2 ring-inset ring-blue-500' : 'hover:bg-slate-50 dark:hover:bg-slate-800/50'}`}
                >
                  {kind === 'batch_template' && (
                    <input
                      type="checkbox"
                      checked={checkedBatchIds.has(it.id)}
                      onClick={(e) => e.stopPropagation()}
                      onChange={(e) => {
                        const next = new Set(checkedBatchIds);
                        if (e.target.checked) next.add(it.id);
                        else next.delete(it.id);
                        setCheckedBatchIds(next);
                      }}
                      className="accent-amber-500"
                    />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="font-semibold truncate">{it.name}</div>
                    <div className="text-[10px] text-slate-400 truncate">{it.category || it.group || String(it.content || '').slice(0, 40)}</div>
                  </div>
                  <div className="flex items-center gap-0.5 shrink-0">
                    {!selectedCat && (
                      <>
                        <button onClick={(e) => { e.stopPropagation(); handleMove(idx, -1); }} className="p-0.5 hover:bg-slate-200 dark:hover:bg-slate-700 rounded cursor-pointer"><ArrowUp className="w-3 h-3" /></button>
                        <button onClick={(e) => { e.stopPropagation(); handleMove(idx, 1); }} className="p-0.5 hover:bg-slate-200 dark:hover:bg-slate-700 rounded cursor-pointer"><ArrowDown className="w-3 h-3" /></button>
                      </>
                    )}
                    <button onClick={(e) => { e.stopPropagation(); handleDelete(it.id); }} className="p-0.5 text-rose-500 hover:bg-rose-50 rounded cursor-pointer"><Trash2 className="w-3 h-3" /></button>
                  </div>
                </div>
              );
            })}
            {items.length === 0 && <div className="p-6 text-center text-slate-400">暂无预设</div>}
          </div>

          <div className="flex-1 min-w-0 p-4 overflow-y-auto">
            {!editing ? (
              <div className="h-full flex items-center justify-center text-slate-400">请从左侧选择或新建一条预设</div>
            ) : (
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-3">
                  <label className="space-y-1">
                    <span className="font-semibold text-slate-500">预设名称</span>
                    <input value={editing.name || ''} onChange={(e) => setEditing({ ...editing, name: e.target.value })} className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                  </label>
                  {kind === 'batch_template' ? (
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-500">所属分类</span>
                      <input value={editing.category || ''} onChange={(e) => setEditing({ ...editing, category: e.target.value })} placeholder="可选" className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                    </label>
                  ) : (
                    <label className="space-y-1">
                      <span className="font-semibold text-slate-500">分组（可选）</span>
                      <input value={editing.group || ''} onChange={(e) => setEditing({ ...editing, group: e.target.value })} className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                    </label>
                  )}
                </div>

                <div className="space-y-1">
                  <span className="font-semibold text-slate-500 block">专属卡片浅色标识</span>
                  <div className="flex flex-wrap gap-1.5">
                    {colorChoices.map((c) => (
                      <button
                        key={c.value || 'none'}
                        onClick={() => setEditing({ ...editing, color: c.value })}
                        style={c.value ? { backgroundColor: c.value } : undefined}
                        className={`px-2 py-1 rounded-md border text-[11px] cursor-pointer text-slate-700 ${
                          (editing.color || '') === c.value ? 'border-blue-600 ring-1 ring-blue-500 font-semibold' : 'border-slate-300'
                        }`}
                      >
                        {c.label}
                      </button>
                    ))}
                  </div>
                </div>

                <label className="space-y-1 block">
                  <span className="font-semibold text-slate-500">
                    提示词内容 {kind === 'template' ? '（支持 {spanish_text} 占位符）' : ''}
                  </span>
                  <textarea
                    rows={14}
                    value={editing.content || ''}
                    onChange={(e) => setEditing({ ...editing, content: e.target.value })}
                    className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono leading-relaxed"
                  />
                </label>

                <div className="flex justify-end gap-2 pt-2">
                  <button onClick={() => setEditing(null)} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">取消</button>
                  <button onClick={handleSave} className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer">
                    <Save className="w-3.5 h-3.5" /> 保存预设
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
