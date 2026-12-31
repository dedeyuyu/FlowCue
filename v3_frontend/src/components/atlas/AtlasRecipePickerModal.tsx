import React, { useEffect, useMemo, useState } from 'react';
import { BookOpen, Check, Search, X } from 'lucide-react';
import { api, mediaThumbUrl } from '../../lib/api';
import type { AtlasCard, AtlasCategory } from '../../lib/types';

interface AtlasRecipePickerModalProps {
  initialSelected: string[];
  onClose: () => void;
  onConfirm: (selectedIds: string[]) => void;
}

const STAGE_OPTIONS = [
  { id: '', label: '全部阶段' },
  { id: 'script', label: '剧本' },
  { id: 'assets', label: '资产' },
  { id: 'keyframes', label: '关键帧' },
  { id: 'video_prompt', label: '视频' },
  { id: 'review', label: '审片' },
  { id: 'duet_reaction', label: '合拍反应' },
  { id: 'duet_layout', label: '合拍排版' },
  { id: 'duet_cards', label: '合拍卡片' },
];

export const AtlasRecipePickerModal: React.FC<AtlasRecipePickerModalProps> = ({
  initialSelected,
  onClose,
  onConfirm,
}) => {
  const [domain, setDomain] = useState<'all' | 'story' | 'duet'>('all');
  const [stage, setStage] = useState('');
  const [query, setQuery] = useState('');
  const [cards, setCards] = useState<AtlasCard[]>([]);
  const [categories, setCategories] = useState<AtlasCategory[]>([]);
  const [selected, setSelected] = useState<string[]>(initialSelected || []);

  useEffect(() => {
    api
      .atlasOverview('', '', domain === 'all' ? '' : domain, stage)
      .then((ov) => {
        setCards(ov.cards || []);
        setCategories(
          (ov.categories || []).map((c) => (typeof c === 'string' ? { id: c, name: c } : c)),
        );
      })
      .catch(() => {});
  }, [domain, stage]);

  const catMap = useMemo(() => new Map(categories.map((c) => [c.id, c])), [categories]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return cards;
    return cards.filter((c) =>
      `${c.title} ${c.cli_alias || ''} ${c.summary || ''} ${(c.tags || []).join(' ')}`.toLowerCase().includes(q),
    );
  }, [cards, query]);

  const toggle = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  return (
    <div className="fixed inset-0 z-[70] bg-black/70 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-4xl h-[82vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <BookOpen className="w-4 h-4 text-amber-600" />
            <span className="text-sm font-bold">选择创作图鉴配方 ({selected.length} 已选)</span>
          </div>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-4 py-2 border-b border-slate-100 dark:border-slate-800 flex flex-wrap items-center gap-2 bg-slate-50 dark:bg-slate-950/60">
          <div className="inline-flex rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-0.5">
            {([
              ['all', '全部'],
              ['story', '故事 8 板块'],
              ['duet', '合拍 4 板块'],
            ] as const).map(([id, label]) => (
              <button
                key={id}
                onClick={() => setDomain(id)}
                className={`px-2 py-1 rounded font-semibold cursor-pointer ${
                  domain === id ? 'bg-amber-500 text-white' : 'text-slate-500'
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <select
            value={stage}
            onChange={(e) => setStage(e.target.value)}
            className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900"
          >
            {STAGE_OPTIONS.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
          </select>

          <div className="relative flex-1 min-w-[160px]">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2 top-2" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索标题、#别名、标签..."
              className="w-full pl-7 pr-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900"
            />
          </div>
          {selected.length > 0 && (
            <button onClick={() => setSelected([])} className="text-rose-500 hover:underline cursor-pointer">
              清空已选
            </button>
          )}
        </div>

        <div className="flex-1 overflow-y-auto p-3 grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2.5">
          {filtered.map((c) => {
            const on = selected.includes(c.id);
            const cat = catMap.get(c.category);
            return (
              <div
                key={c.id}
                onClick={() => toggle(c.id)}
                className={`rounded-xl border overflow-hidden cursor-pointer flex flex-col transition-all ${
                  on
                    ? 'border-amber-500 ring-2 ring-amber-400/50 bg-amber-50/40 dark:bg-amber-950/30'
                    : 'border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-amber-300'
                }`}
              >
                <div className="h-24 bg-slate-100 dark:bg-slate-800 relative">
                  {c.cover_abs_path && (
                    <img src={mediaThumbUrl(c.cover_abs_path, undefined, 280)} alt="" className="w-full h-full object-cover" />
                  )}
                  <div className={`absolute top-1.5 right-1.5 w-5 h-5 rounded-full flex items-center justify-center ${on ? 'bg-amber-500 text-white' : 'bg-black/40 text-transparent'}`}>
                    <Check className="w-3 h-3" />
                  </div>
                </div>
                <div className="p-2 space-y-1">
                  <div className="font-bold truncate" title={c.title}>{c.title}</div>
                  <div className="flex items-center gap-1 flex-wrap text-[10px]">
                    <span className="px-1 py-0.5 rounded bg-amber-100 dark:bg-amber-950 text-amber-800 dark:text-amber-300">
                      {cat ? `${cat.icon || ''} ${cat.name}`.trim() : c.category}
                    </span>
                    {c.cli_alias && <span className="font-mono text-indigo-600 dark:text-indigo-400">#{c.cli_alias}</span>}
                  </div>
                </div>
              </div>
            );
          })}
          {filtered.length === 0 && (
            <div className="col-span-full py-16 text-center text-slate-400">暂无匹配的图鉴卡片</div>
          )}
        </div>

        <div className="px-4 py-3 border-t border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-slate-500">已选择 {selected.length} 张图鉴卡（AI 编排时自动引用）</span>
          <div className="flex gap-2">
            <button onClick={onClose} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">取消</button>
            <button onClick={() => onConfirm(selected)} className="px-4 py-1.5 rounded-lg bg-amber-500 hover:bg-amber-600 text-white font-semibold cursor-pointer">
              确定挂载配方
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
