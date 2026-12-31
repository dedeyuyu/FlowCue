import React, { useEffect, useMemo, useState } from 'react';
import { Check, Music, Play, Search, Star, X } from 'lucide-react';
import { api, mediaStreamUrl } from '../../lib/api';
import type { BgmTrack } from '../../lib/types';

interface BgmPickerModalProps {
  selectedPath?: string;
  onClose: () => void;
  onSelect: (track: BgmTrack) => void;
}

export const BgmPickerModal: React.FC<BgmPickerModalProps> = ({ selectedPath, onClose, onSelect }) => {
  const [tracks, setTracks] = useState<BgmTrack[]>([]);
  const [presetTags, setPresetTags] = useState<string[]>([]);
  const [activeTag, setActiveTag] = useState('');
  const [query, setQuery] = useState('');
  const [previewTrack, setPreviewTrack] = useState<BgmTrack | null>(null);

  useEffect(() => {
    api
      .musicOverview()
      .then((ov) => {
        setTracks(ov.tracks || []);
        setPresetTags(ov.preset_tags || ov.tags || []);
      })
      .catch(() => {});
  }, []);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return tracks.filter((t) => {
      const tags = t.tags || [];
      if (activeTag === '__NONE__' && tags.length > 0) return false;
      if (activeTag && activeTag !== '__NONE__' && !tags.some((x) => x.toLowerCase() === activeTag.toLowerCase())) return false;
      if (!q) return true;
      const hay = `${t.title || t.name || ''} ${tags.join(' ')}`.toLowerCase();
      return hay.includes(q);
    });
  }, [tracks, activeTag, query]);

  return (
    <div className="fixed inset-0 z-[70] bg-black/70 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-3xl h-[78vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Music className="w-4 h-4 text-pink-600" />
            <span className="text-sm font-bold">从本地音乐库选曲 ({filtered.length})</span>
          </div>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-4 py-2 border-b border-slate-100 dark:border-slate-800 space-y-2 bg-slate-50 dark:bg-slate-950/60">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索曲名或情绪标签..."
              className="w-full pl-8 pr-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900"
            />
          </div>
          <div className="flex flex-wrap gap-1">
            <button onClick={() => setActiveTag('')} className={`px-2 py-0.5 rounded-full cursor-pointer ${!activeTag ? 'bg-pink-600 text-white font-semibold' : 'bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700'}`}>全部</button>
            {presetTags.map((tg) => (
              <button key={tg} onClick={() => setActiveTag(tg === activeTag ? '' : tg)} className={`px-2 py-0.5 rounded-full cursor-pointer ${activeTag === tg ? 'bg-pink-600 text-white font-semibold' : 'bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700'}`}>
                #{tg}
              </button>
            ))}
            <button onClick={() => setActiveTag(activeTag === '__NONE__' ? '' : '__NONE__')} className={`px-2 py-0.5 rounded-full cursor-pointer ${activeTag === '__NONE__' ? 'bg-slate-800 text-white font-semibold' : 'bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700'}`}>
              未分类
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-3 space-y-1.5">
          {filtered.map((t) => {
            const p = String(t.file_path || t.path || '');
            const active = selectedPath && p === selectedPath;
            return (
              <div key={p} className={`px-3 py-2 rounded-xl border flex items-center gap-2.5 ${active ? 'border-pink-500 bg-pink-50/50 dark:bg-pink-950/30' : 'border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900'}`}>
                <button
                  onClick={() => setPreviewTrack(t)}
                  className="w-7 h-7 rounded-full bg-pink-600 hover:bg-pink-700 text-white flex items-center justify-center shrink-0 cursor-pointer"
                >
                  <Play className="w-3 h-3 ml-0.5" />
                </button>
                <div className="min-w-0 flex-1">
                  <div className="font-bold truncate flex items-center gap-1">
                    {t.favorite && <Star className="w-3 h-3 text-amber-500 shrink-0" fill="currentColor" />}
                    <span className="truncate">{t.title || t.name || p}</span>
                  </div>
                  <div className="flex items-center gap-1 flex-wrap text-[10px] text-slate-400">
                    {(t.tags || []).map((tg) => (
                      <span key={tg} className="px-1 py-0.5 rounded bg-slate-100 dark:bg-slate-800">#{tg}</span>
                    ))}
                    {(t.duration_sec ?? t.duration) ? <span>{Math.round(Number(t.duration_sec ?? t.duration))}s</span> : null}
                  </div>
                </div>
                <button
                  onClick={() => { onSelect(t); onClose(); }}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer"
                >
                  <Check className="w-3 h-3" /> 选择
                </button>
              </div>
            );
          })}
          {filtered.length === 0 && (
            <div className="py-12 text-center text-slate-400">暂无匹配曲目</div>
          )}
        </div>

        {previewTrack && (
          <div className="px-4 py-2 bg-slate-900 text-white flex items-center gap-3">
            <span className="truncate max-w-[180px] font-semibold">🎵 {previewTrack.title || previewTrack.name}</span>
            <audio key={String(previewTrack.file_path || previewTrack.path)} src={mediaStreamUrl(String(previewTrack.file_path || previewTrack.path))} controls autoPlay className="flex-1 h-8" />
          </div>
        )}
      </div>
    </div>
  );
};
