import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight, Music, Rocket, Save, X } from 'lucide-react';
import { api } from '../../lib/api';
import type { AtlasCard } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';
import { AtlasRecipePickerModal } from '../atlas/AtlasRecipePickerModal';

const PRIMARY_MODES = [
  ['muse_only', '🎨 全片仅用 Muse（10~30s · 绿幕资产直出 / 插件全自动托管）'],
  ['muse_primary', '🎨 Muse 为主（10~30s），🌊 Flow 为辅（默认推荐）'],
  ['flow_muse_primary', '🌊 Flow 为主，🎨 Muse 为辅（10~30s 兜底）'],
];

const LEGACY_MODES = [
  ['pixverse_primary', '🎞️ PixVerse V6 为主（4s 参考模式），Flow 为辅'],
  ['pixverse_only', '🎞️ 全片仅用 PixVerse V6（参考模式 · 540P · 4s）'],
  ['dola_primary', '🌱 Dola Seedance 2.0 为主（10s 资产直出）'],
  ['multi_channel_smart', '🤖 全引擎智能混配（Dola + PixVerse + Colab H3 + Flow）'],
  ['flow_only', '🌊 全片仅用 Flow Omni 1.2'],
  ['flow_primary', '🌊 Omni 1.2 为主，H3 为辅（历史）'],
  ['h3_primary', '⚡ H3 为主，Omni 1.2 为辅（历史）'],
  ['h3_only', '⚡ 全片仅用 H3（历史）'],
  ['smart_hybrid', '🎯 智能混合分流（历史 · Flow+H3）'],
];

interface StoryVideoStrategyModalProps {
  projectDirs: string[];
  projectNames: string[];
  onClose: () => void;
  onSubmitted: () => void;
}

export const StoryVideoStrategyModal: React.FC<StoryVideoStrategyModalProps> = ({
  projectDirs,
  projectNames,
  onClose,
  onSubmitted,
}) => {
  const { pushToast } = useAppStore();
  const [strategy, setStrategy] = useState<Record<string, any>>({
    mode: 'muse_primary',
    h3_backend: 'colab_h3',
    colab_h3_mode: 'R2VA_MULTI_REF',
    colab_max_duration: 10,
    force_child_h3: true,
    free_account_50pt_guard: true,
    dola_fallback_engine: 'pixverse',
    dola_input_source: 'assets',
    dola_keyframe_policy: 'full_keyframes',
  });
  const [showLegacy, setShowLegacy] = useState(false);
  const [atlasCards, setAtlasCards] = useState<AtlasCard[]>([]);
  const [selectedRecipe, setSelectedRecipe] = useState<string[]>([]);
  const [showAtlasPicker, setShowAtlasPicker] = useState(false);
  const [songMode, setSongMode] = useState(false);
  const [songTitle, setSongTitle] = useState('');
  const [orchSource, setOrchSource] = useState<'assets' | 'keyframes'>('assets');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const first = projectDirs[0];
    if (first) {
      api.storyGetStrategy(first).then((r) => {
        if (r.video_strategy && Object.keys(r.video_strategy).length) {
          setStrategy((prev) => ({ ...prev, ...r.video_strategy }));
          if (LEGACY_MODES.some(([k]) => k === r.video_strategy.mode)) setShowLegacy(true);
        }
        setSelectedRecipe(r.atlas_recipe || []);
        setSongMode(Boolean(r.song_mode_enabled));
      }).catch(() => {});
      api.storyDetail(first).then((d) => {
        if (d.bgm_config?.mode === 'song_lead') {
          setSongMode(true);
          setSongTitle(d.bgm_config.bgm_title || '');
        }
      }).catch(() => {});
    }
    api.atlasOverview().then((ov) => setAtlasCards(ov.cards || [])).catch(() => {});
  }, [projectDirs]);

  const needsH3 = !['muse_only', 'muse_primary', 'flow_muse_primary', 'pixverse_only', 'pixverse_primary'].includes(strategy.mode);
  const isDola = ['dola_primary', 'multi_channel_smart'].includes(strategy.mode);

  const handlePickSong = async () => {
    if (!projectDirs[0]) return;
    const files = await window.flowcueNative?.pickFiles?.({
      title: '选择主唱歌曲音频（MP3/WAV/M4A）',
      filters: [{ name: 'Audio', extensions: ['mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac'] }],
    });
    if (!files?.[0]) return;
    try {
      const r = await api.storyImportSongAsset(projectDirs[0], files[0]);
      setSongMode(true);
      setSongTitle(r.bgm_config?.bgm_title || files[0].split(/[\\/]/).pop() || '');
      pushToast(`🎤 已导入主唱歌曲：${r.bgm_config?.bgm_title}`, 'success');
    } catch (e: any) {
      pushToast(`导入失败: ${e.message}`, 'error');
    }
  };

  const handleSave = async (submitAi: boolean) => {
    setSaving(true);
    try {
      for (const dir of projectDirs) {
        await api.storySaveStrategy({
          project_dir: dir,
          video_strategy: strategy,
          atlas_recipe: selectedRecipe,
          song_mode_enabled: songMode,
        });
      }
      if (submitAi) {
        const res = await api.storyAiStage('plan_story_videos', projectDirs, {
          strategy,
          orchestrate_source: orchSource,
          atlas_recipe: selectedRecipe,
        });
        pushToast(`🚀 已保存策略并提交 ${res.queued || 0} 个 AI 编排视频任务`, 'success');
      } else {
        pushToast('💾 已保存步骤 6 视频策略配置', 'success');
      }
      onSubmitted();
      onClose();
    } catch (e: any) {
      pushToast(`操作失败: ${e.message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-3xl max-h-[90vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">
            🎯 步骤 6 · 视频引擎与分流策略（{projectNames.length} 个项目）
          </span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {/* Orchestrate source */}
          <div className="flex items-center gap-4 p-2.5 rounded-xl bg-blue-50/70 dark:bg-blue-950/30 border border-blue-200 dark:border-blue-800">
            <span className="font-semibold text-blue-800 dark:text-blue-200">编排素材来源:</span>
            <label className="inline-flex items-center gap-1 cursor-pointer">
              <input type="radio" checked={orchSource === 'assets'} onChange={() => setOrchSource('assets')} />
              绿幕/资产图直排 (Batch1)
            </label>
            <label className="inline-flex items-center gap-1 cursor-pointer">
              <input type="radio" checked={orchSource === 'keyframes'} onChange={() => setOrchSource('keyframes')} />
              剧情关键帧编排 (Batch2)
            </label>
          </div>

          {/* Primary 3 Modes */}
          <div className="space-y-2">
            <div className="font-bold text-slate-700 dark:text-slate-200">1. 选择主分配策略（推荐前 3 种）</div>
            {PRIMARY_MODES.map(([key, label]) => (
              <label key={key} className={`flex items-center gap-2 p-2.5 rounded-xl border cursor-pointer ${strategy.mode === key ? 'border-indigo-500 bg-indigo-50/60 dark:bg-indigo-950/40 font-semibold' : 'border-slate-200 dark:border-slate-800'}`}>
                <input type="radio" checked={strategy.mode === key} onChange={() => setStrategy({ ...strategy, mode: key })} />
                <span>{label}</span>
              </label>
            ))}

            <button onClick={() => setShowLegacy((v) => !v)} className="flex items-center gap-1 text-slate-500 hover:text-slate-800 dark:hover:text-slate-200 font-semibold pt-1 cursor-pointer">
              {showLegacy ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
              其他/历史模式（共 {LEGACY_MODES.length} 种 · PixVerse / Dola / Colab H3 / RH）
            </button>
            {showLegacy && (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-1.5 p-2 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                {LEGACY_MODES.map(([key, label]) => (
                  <label key={key} className={`flex items-center gap-2 p-2 rounded-lg border cursor-pointer text-[11px] ${strategy.mode === key ? 'border-indigo-500 bg-indigo-50/60 dark:bg-indigo-950/40 font-semibold' : 'border-slate-200 dark:border-slate-800'}`}>
                    <input type="radio" checked={strategy.mode === key} onChange={() => setStrategy({ ...strategy, mode: key })} />
                    <span>{label}</span>
                  </label>
                ))}
              </div>
            )}
          </div>

          {/* Conditional H3 & Dola */}
          {needsH3 && (
            <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
              <div className="font-bold">2. H3 通道设置</div>
              <div className="flex flex-wrap gap-3 items-center">
                <select value={strategy.h3_backend} onChange={(e) => setStrategy({ ...strategy, h3_backend: e.target.value })} className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                  <option value="colab_h3">☁️ Colab H3</option>
                  <option value="runninghub">⚡ RunningHub H3</option>
                </select>
                {strategy.h3_backend === 'colab_h3' && (
                  <>
                    <select value={strategy.colab_h3_mode} onChange={(e) => setStrategy({ ...strategy, colab_h3_mode: e.target.value })} className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                      <option value="R2VA_MULTI_REF">R2VA 多图参考</option>
                      <option value="FL2VA_FRAMES">FL2VA 首尾帧</option>
                    </select>
                    <label className="inline-flex items-center gap-1">
                      最长秒数:
                      <input type="number" min={6} max={15} value={strategy.colab_max_duration} onChange={(e) => setStrategy({ ...strategy, colab_max_duration: Number(e.target.value) })} className="w-14 px-1.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center" />
                    </label>
                  </>
                )}
              </div>
            </div>
          )}

          {isDola && (
            <div className="p-3 rounded-xl border border-emerald-200 dark:border-emerald-800 bg-emerald-50/40 dark:bg-emerald-950/20 space-y-2">
              <div className="font-bold">Dola 策略与高敏兜底</div>
              <div className="flex flex-wrap gap-3">
                <select value={strategy.dola_fallback_engine} onChange={(e) => setStrategy({ ...strategy, dola_fallback_engine: e.target.value })} className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800">
                  <option value="pixverse">高敏兜底: PixVerse 4s</option>
                  <option value="colab_h3">高敏兜底: Colab H3</option>
                  <option value="flow">高敏兜底: Flow</option>
                </select>
                <select value={strategy.dola_keyframe_policy} onChange={(e) => setStrategy({ ...strategy, dola_keyframe_policy: e.target.value })} className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800">
                  <option value="full_keyframes">方案A: 全量关键帧</option>
                  <option value="selective_keyframes">方案B: 省图跳过温和关键帧</option>
                </select>
              </div>
            </div>
          )}

          {/* Safety Guardrails */}
          <div className="flex flex-wrap gap-4 p-3 rounded-xl border border-slate-200 dark:border-slate-800">
            <label className="inline-flex items-center gap-1.5 cursor-pointer font-medium">
              <input type="checkbox" checked={Boolean(strategy.force_child_h3)} onChange={(e) => setStrategy({ ...strategy, force_child_h3: e.target.checked })} className="accent-indigo-600" />
              👶 含小孩/血腥/敏感强制避开 Flow
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer font-medium">
              <input type="checkbox" checked={Boolean(strategy.free_account_50pt_guard)} onChange={(e) => setStrategy({ ...strategy, free_account_50pt_guard: e.target.checked })} className="accent-emerald-600" />
              💰 免费号 50 积分护栏（Flow ≤ 13s）
            </label>
          </div>

          {/* Singing Story Mode */}
          <div className="p-3 rounded-xl border border-pink-200 dark:border-pink-800 bg-pink-50/40 dark:bg-pink-950/20 flex flex-wrap items-center gap-3">
            <label className="inline-flex items-center gap-1.5 font-bold text-pink-700 dark:text-pink-300 cursor-pointer">
              <input type="checkbox" checked={songMode} onChange={(e) => setSongMode(e.target.checked)} className="accent-pink-600" />
              <Music className="w-3.5 h-3.5" /> 🎤 唱歌剧情模式 (song_lead)
            </label>
            {songTitle && <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-800 border text-[11px]">{songTitle}</span>}
            <button onClick={handlePickSong} className="px-2.5 py-1 rounded-lg bg-pink-600 text-white text-[11px] font-semibold cursor-pointer">
              导入主唱歌曲
            </button>
            {songTitle && (
              <button
                onClick={async () => {
                  if (!projectDirs[0]) return;
                  await api.storyClearSongAsset(projectDirs[0]);
                  setSongTitle('');
                  setSongMode(false);
                }}
                className="text-rose-500 text-[11px] cursor-pointer"
              >
                清除
              </button>
            )}
          </div>

          {/* Atlas Recipe Selector */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <div className="font-bold">📚 挂载创作图鉴配方（已选 {selectedRecipe.length} 张）</div>
              <button
                onClick={() => setShowAtlasPicker(true)}
                className="px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-white text-[11px] font-semibold cursor-pointer"
              >
                打开图鉴选择器
              </button>
            </div>
            <div className="flex flex-wrap gap-1.5 max-h-28 overflow-y-auto p-2 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950">
              {atlasCards.length === 0 ? (
                <span className="text-slate-400">暂无创作图鉴卡片</span>
              ) : (
                atlasCards.map((c) => {
                  const picked = selectedRecipe.includes(c.id);
                  return (
                    <button
                      key={c.id}
                      onClick={() => setSelectedRecipe((prev) => (picked ? prev.filter((x) => x !== c.id) : [...prev, c.id]))}
                      className={`px-2 py-1 rounded-lg border text-[11px] cursor-pointer ${
                        picked ? 'bg-indigo-600 text-white border-indigo-600 font-semibold' : 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700'
                      }`}
                    >
                      {c.title}
                    </button>
                  );
                })
              )}
            </div>
          </div>
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex justify-end gap-2">
          <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">取消</button>
          <button disabled={saving} onClick={() => handleSave(false)} className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg border border-indigo-300 dark:border-indigo-700 text-indigo-700 dark:text-indigo-300 font-semibold cursor-pointer">
            <Save className="w-3.5 h-3.5" /> 仅保存策略
          </button>
          <button disabled={saving} onClick={() => handleSave(true)} className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer">
            <Rocket className="w-3.5 h-3.5" /> 确认并提交 AI 编排视频
          </button>
        </div>
      </div>
      {showAtlasPicker && (
        <AtlasRecipePickerModal
          initialSelected={selectedRecipe}
          onClose={() => setShowAtlasPicker(false)}
          onConfirm={(ids) => {
            setSelectedRecipe(ids);
            setShowAtlasPicker(false);
          }}
        />
      )}
    </div>
  );
};
