import React, { useEffect, useState } from 'react';
import { Music, Plus, Save, Trash2, Upload } from 'lucide-react';
import { api } from '../../lib/api';
import type { BgmTrack, StoryBgmConfig, StoryBgmTrackItem } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';
import { BgmPickerModal } from '../music/BgmPickerModal';

interface StoryBgmPanelProps {
  projectDir: string;
  initialConfig?: StoryBgmConfig;
  onSaved: (cfg: StoryBgmConfig) => void;
}

const MODES: { id: StoryBgmConfig['mode']; label: string }[] = [
  { id: 'none', label: '无 BGM' },
  { id: 'library', label: '本地曲库选曲' },
  { id: 'ai_auto_library', label: 'AI 自动从曲库配曲' },
  { id: 'generate', label: 'Gemini 生成配乐' },
  { id: 'song_lead', label: '🎤 唱歌剧情主唱 (song_lead)' },
];

export const StoryBgmPanel: React.FC<StoryBgmPanelProps> = ({ projectDir, initialConfig, onSaved }) => {
  const { pushToast } = useAppStore();
  const [cfg, setCfg] = useState<StoryBgmConfig>(
    initialConfig || {
      mode: 'none',
      bgm_path: '',
      bgm_title: '',
      bgm_tracks: [],
      volume: 0.16,
      ducking: true,
      fade_in_s: 0.6,
      fade_out_s: 1.5,
      song_start_s: 0,
      song_end_s: null,
      song_duration_s: 0,
      song_mute_original: true,
      song_orig_volume: 0,
      song_lyrics: '',
    },
  );
  const [libTracks, setLibTracks] = useState<BgmTrack[]>([]);
  const [pickerTarget, setPickerTarget] = useState<'main' | number | null>(null);

  useEffect(() => {
    if (initialConfig) setCfg(initialConfig);
  }, [initialConfig]);

  useEffect(() => {
    api.musicOverview().then((ov) => setLibTracks(ov.tracks || [])).catch(() => {});
  }, []);

  const handleSave = async () => {
    try {
      const r = await api.storySaveBgmConfig(projectDir, cfg);
      setCfg(r.bgm_config);
      onSaved(r.bgm_config);
      pushToast('🎵 已保存项目 BGM / 主唱配置', 'success', 1500);
    } catch (e: any) {
      pushToast(`保存 BGM 失败: ${e.message}`, 'error');
    }
  };

  const handleImportSong = async () => {
    const files = await window.flowcueNative?.pickFiles?.({
      title: '导入主唱歌曲音频',
      filters: [{ name: 'Audio', extensions: ['mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac'] }],
    });
    if (!files?.[0]) return;
    try {
      const r = await api.storyImportSongAsset(projectDir, files[0], cfg.song_lyrics || '');
      setCfg(r.bgm_config);
      onSaved(r.bgm_config);
      pushToast(`🎤 已导入主唱歌曲：${r.bgm_config?.bgm_title}`, 'success');
    } catch (e: any) {
      pushToast(`导入失败: ${e.message}`, 'error');
    }
  };

  const addTrack = () => {
    const item: StoryBgmTrackItem = {
      act: `幕${(cfg.bgm_tracks?.length || 0) + 1}`,
      emotion: '',
      segment_range: '',
      bgm_path: '',
      bgm_title: '',
      volume: 0.16,
      ducking: true,
      role: 'bgm',
    };
    setCfg({ ...cfg, bgm_tracks: [...(cfg.bgm_tracks || []), item] });
  };

  return (
    <div className="p-3 rounded-xl border border-pink-200 dark:border-pink-900 bg-pink-50/30 dark:bg-slate-900 space-y-2.5 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-bold flex items-center gap-1 text-pink-700 dark:text-pink-300">
          <Music className="w-3.5 h-3.5" /> 5 模式配乐 & 主唱设置
        </span>
        <div className="flex flex-wrap gap-1">
          {MODES.map((m) => (
            <button
              key={m.id}
              onClick={() => setCfg({ ...cfg, mode: m.id })}
              className={`px-2 py-0.5 rounded-lg border text-[11px] cursor-pointer ${
                cfg.mode === m.id ? 'bg-pink-600 text-white border-pink-600 font-semibold' : 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700'
              }`}
            >
              {m.label}
            </button>
          ))}
        </div>
        <button onClick={handleSave} className="ml-auto inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer">
          <Save className="w-3 h-3" /> 保存配乐
        </button>
      </div>

      {cfg.mode === 'library' && (
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={cfg.bgm_path || ''}
            onChange={(e) => {
              const chosen = libTracks.find((t) => (t.file_path || t.path) === e.target.value);
              setCfg({ ...cfg, bgm_path: e.target.value, bgm_title: String(chosen?.title || chosen?.name || '') });
            }}
            className="flex-1 min-w-[200px] px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800"
          >
            <option value="">（从音乐库选择曲目）</option>
            {libTracks.map((t, i) => {
              const p = String(t.file_path || t.path || '');
              return <option key={p || i} value={p}>{t.title || t.name || p}</option>;
            })}
          </select>
          <button onClick={() => setPickerTarget('main')} className="px-2.5 py-1 rounded-lg bg-pink-600 text-white text-[11px] font-semibold cursor-pointer">
            音乐库选曲
          </button>
          <label className="inline-flex items-center gap-1">音量:<input type="number" step={0.02} min={0.01} max={1.5} value={cfg.volume} onChange={(e) => setCfg({ ...cfg, volume: Number(e.target.value) })} className="w-14 px-1 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 text-center" /></label>
          <label className="inline-flex items-center gap-1 cursor-pointer"><input type="checkbox" checked={cfg.ducking} onChange={(e) => setCfg({ ...cfg, ducking: e.target.checked })} />人声闪避</label>
        </div>
      )}

      {cfg.mode === 'song_lead' && (
        <div className="space-y-2 p-2.5 rounded-lg bg-white dark:bg-slate-950 border border-pink-200 dark:border-pink-800">
          <div className="flex flex-wrap items-center gap-2">
            <button onClick={handleImportSong} className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-pink-600 text-white font-semibold cursor-pointer">
              <Upload className="w-3 h-3" /> 导入主唱音频
            </button>
            <span className="font-medium truncate max-w-xs">{cfg.bgm_title || '尚未导入'} ({cfg.song_duration_s || 0}s)</span>
            <label className="inline-flex items-center gap-1">起:<input type="number" step={0.5} min={0} value={cfg.song_start_s ?? 0} onChange={(e) => setCfg({ ...cfg, song_start_s: Number(e.target.value) })} className="w-14 px-1 py-0.5 rounded border bg-slate-50 dark:bg-slate-800 text-center" /></label>
            <label className="inline-flex items-center gap-1">止:<input type="number" step={0.5} min={0} value={cfg.song_end_s ?? ''} placeholder="末尾" onChange={(e) => setCfg({ ...cfg, song_end_s: e.target.value ? Number(e.target.value) : null })} className="w-14 px-1 py-0.5 rounded border bg-slate-50 dark:bg-slate-800 text-center" /></label>
            <label className="inline-flex items-center gap-1 cursor-pointer"><input type="checkbox" checked={Boolean(cfg.song_mute_original)} onChange={(e) => setCfg({ ...cfg, song_mute_original: e.target.checked })} />静音原片音轨</label>
          </div>
          <textarea
            rows={2}
            value={cfg.song_lyrics || ''}
            onChange={(e) => setCfg({ ...cfg, song_lyrics: e.target.value })}
            placeholder="可选：主唱歌词备注..."
            className="w-full p-1.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900 text-[11px]"
          />
        </div>
      )}

      {/* Multi-track act editor */}
      <div className="space-y-1">
        <div className="flex items-center justify-between text-[11px]">
          <span className="font-semibold text-slate-600 dark:text-slate-300">多幕分轨配乐 (bgm_tracks · {cfg.bgm_tracks?.length || 0})</span>
          <button onClick={addTrack} className="inline-flex items-center gap-0.5 text-pink-600 hover:underline cursor-pointer">
            <Plus className="w-3 h-3" /> 加一幕
          </button>
        </div>
        {(cfg.bgm_tracks || []).map((tr, i) => (
          <div key={i} className="grid grid-cols-[70px_90px_1fr_65px_28px] gap-1.5 items-center">
            <input value={tr.act || ''} onChange={(e) => setCfg({ ...cfg, bgm_tracks: cfg.bgm_tracks.map((x, idx) => (idx === i ? { ...x, act: e.target.value } : x)) })} placeholder="幕名" className="px-1.5 py-0.5 rounded border bg-white dark:bg-slate-800 text-[11px]" />
            <input value={tr.segment_range || ''} onChange={(e) => setCfg({ ...cfg, bgm_tracks: cfg.bgm_tracks.map((x, idx) => (idx === i ? { ...x, segment_range: e.target.value } : x)) })} placeholder="如 1-4" className="px-1.5 py-0.5 rounded border bg-white dark:bg-slate-800 text-[11px]" />
            <select
              value={tr.bgm_path || ''}
              onChange={(e) => {
                const chosen = libTracks.find((t) => (t.file_path || t.path) === e.target.value);
                setCfg({
                  ...cfg,
                  bgm_tracks: cfg.bgm_tracks.map((x, idx) =>
                    idx === i ? { ...x, bgm_path: e.target.value, bgm_title: String(chosen?.title || chosen?.name || '') } : x,
                  ),
                });
              }}
              className="px-1.5 py-0.5 rounded border bg-white dark:bg-slate-800 text-[11px]"
            >
              <option value="">（选曲）</option>
              {libTracks.map((t, ti) => {
                const p = String(t.file_path || t.path || '');
                return <option key={p || ti} value={p}>{t.title || t.name || p}</option>;
              })}
            </select>
            <input type="number" step={0.02} min={0.01} max={1.5} value={tr.volume ?? 0.16} onChange={(e) => setCfg({ ...cfg, bgm_tracks: cfg.bgm_tracks.map((x, idx) => (idx === i ? { ...x, volume: Number(e.target.value) } : x)) })} className="px-1 py-0.5 rounded border bg-white dark:bg-slate-800 text-center text-[11px]" />
            <button onClick={() => setCfg({ ...cfg, bgm_tracks: cfg.bgm_tracks.filter((_, idx) => idx !== i) })} className="text-rose-500 p-0.5 cursor-pointer">
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          </div>
        ))}
      </div>
      {pickerTarget !== null && (
        <BgmPickerModal
          selectedPath={pickerTarget === 'main' ? cfg.bgm_path : cfg.bgm_tracks[pickerTarget]?.bgm_path}
          onClose={() => setPickerTarget(null)}
          onSelect={(track) => {
            const p = String(track.file_path || track.path || '');
            const title = String(track.title || track.name || '');
            if (pickerTarget === 'main') {
              setCfg((prev) => ({ ...prev, bgm_path: p, bgm_title: title }));
            } else {
              setCfg((prev) => ({
                ...prev,
                bgm_tracks: prev.bgm_tracks.map((x, idx) =>
                  idx === pickerTarget ? { ...x, bgm_path: p, bgm_title: title } : x,
                ),
              }));
            }
          }}
        />
      )}
    </div>
  );
};
