import React, { useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  Film,
  FolderOpen,
  Music,
  Play,
  Plus,
  Trash2,
  Zap,
} from 'lucide-react';
import { api, mediaStreamUrl } from '../lib/api';
import type { ComposerClip } from '../lib/types';
import { useAppStore } from '../store/useAppStore';
import { BgmPickerModal } from '../components/music/BgmPickerModal';

export const ComposerPage: React.FC = () => {
  const { pushToast } = useAppStore();

  const [folder, setFolder] = useState('');
  const [clips, setClips] = useState<ComposerClip[]>([]);
  const [bgmPath, setBgmPath] = useState('');
  const [bgmVolume, setBgmVolume] = useState(0.18);
  const [reencode, setReencode] = useState(false);
  const [merging, setMerging] = useState(false);
  const [outputPath, setOutputPath] = useState('');
  const [showBgmPicker, setShowBgmPicker] = useState(false);

  const handlePickFolder = async () => {
    const picked = window.flowcueNative?.pickFolder
      ? await window.flowcueNative.pickFolder({ title: '选择待拼接的视频文件夹' })
      : [];
    const dir = picked?.[0] || window.prompt('输入视频文件夹路径:') || '';
    if (!dir.trim()) return;
    try {
      const res = await api.composerScanFolder(dir.trim());
      setFolder(res.folder);
      setClips(res.clips);
      pushToast(`已扫描到 ${res.clips.length} 条有序视频片段`, 'success');
    } catch (e: any) {
      pushToast(`扫描失败: ${e.message}`, 'error');
    }
  };

  const handleAddFiles = async () => {
    const picked = window.flowcueNative?.pickFiles
      ? await window.flowcueNative.pickFiles({
          title: '追加视频片段',
          multi: true,
          filters: [{ name: '视频', extensions: ['mp4', 'mov', 'mkv', 'webm'] }],
        })
      : [];
    if (!picked.length) return;
    setClips((prev) => [
      ...prev,
      ...picked.map((p) => ({ name: p.split(/[\\/]/).pop() || p, path: p, size_bytes: 0 })),
    ]);
  };

  const handlePickBgm = async () => {
    const picked = window.flowcueNative?.pickFiles
      ? await window.flowcueNative.pickFiles({
          title: '选择背景配乐 BGM (可选)',
          filters: [{ name: '音频', extensions: ['mp3', 'wav', 'm4a', 'aac'] }],
        })
      : [];
    if (picked?.[0]) setBgmPath(picked[0]);
  };

  const moveClip = (idx: number, delta: number) => {
    setClips((prev) => {
      const target = idx + delta;
      if (target < 0 || target >= prev.length) return prev;
      const copy = [...prev];
      const [item] = copy.splice(idx, 1);
      copy.splice(target, 0, item);
      return copy;
    });
  };

  const handleMerge = async () => {
    if (!clips.length) return pushToast('请先扫描文件夹或添加视频片段', 'warn');
    setMerging(true);
    try {
      const res = await api.composerMerge({
        clip_paths: clips.map((c) => c.path),
        bgm_path: bgmPath,
        bgm_volume: bgmVolume,
        reencode,
      });
      setOutputPath(res.output_path);
      pushToast(`🎬 极速合成完成: ${res.output_path}`, 'success');
    } catch (e: any) {
      pushToast(`合成失败: ${e.message}`, 'error');
    } finally {
      setMerging(false);
    }
  };

  return (
    <div className="h-full flex flex-col overflow-hidden bg-slate-50 dark:bg-slate-950">
      <div className="shrink-0 px-4 py-2.5 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-2">
        <div className="flex items-center gap-2 mr-2">
          <Film className="w-5 h-5 text-emerald-600" />
          <h1 className="text-sm font-bold">制作合成</h1>
          <span className="text-xs px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300">
            {clips.length} 片段
          </span>
        </div>

        <button onClick={handlePickFolder} className="text-xs px-3 py-1.5 rounded-lg bg-slate-900 dark:bg-blue-600 text-white font-medium flex items-center gap-1 cursor-pointer">
          <FolderOpen className="w-3.5 h-3.5" /> 扫描视频文件夹
        </button>
        <button onClick={handleAddFiles} className="text-xs px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 flex items-center gap-1 cursor-pointer">
          <Plus className="w-3.5 h-3.5" /> 追加片段
        </button>
        <button onClick={handlePickBgm} className="text-xs px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 flex items-center gap-1 cursor-pointer">
          <Music className="w-3.5 h-3.5 text-pink-500" /> {bgmPath ? '更换 BGM' : '本地 BGM'}
        </button>
        <button onClick={() => setShowBgmPicker(true)} className="text-xs px-2.5 py-1.5 rounded-lg border border-pink-200 dark:border-pink-800 text-pink-700 dark:text-pink-300 hover:bg-pink-50 dark:hover:bg-pink-950/40 flex items-center gap-1 cursor-pointer">
          <Music className="w-3.5 h-3.5" /> 音乐库选曲
        </button>

        {bgmPath && (
          <div className="flex items-center gap-1.5 text-xs">
            <span className="text-slate-500">音量 {Math.round(bgmVolume * 100)}%</span>
            <input type="range" min={0.05} max={0.6} step={0.01} value={bgmVolume} onChange={(e) => setBgmVolume(Number(e.target.value))} className="w-20" />
            <button onClick={() => setBgmPath('')} className="text-rose-500 hover:underline cursor-pointer">移除</button>
          </div>
        )}

        <label className="flex items-center gap-1.5 text-xs text-slate-600 dark:text-slate-300 ml-2 cursor-pointer">
          <input type="checkbox" checked={reencode} onChange={(e) => setReencode(e.target.checked)} />
          统一重编码 (720×1280 30fps)
        </label>

        <button
          onClick={handleMerge}
          disabled={merging || clips.length === 0}
          className="ml-auto text-xs px-4 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold flex items-center gap-1 cursor-pointer disabled:opacity-50"
        >
          <Zap className="w-3.5 h-3.5" /> {merging ? '极速合成中...' : '🚀 极速拼接成片'}
        </button>
      </div>

      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Left Ordered Clip Timeline */}
        <div className="w-96 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col">
          <div className="px-3 py-2 border-b border-slate-100 dark:border-slate-800 flex items-center justify-between text-xs">
            <span className="font-semibold text-slate-600 dark:text-slate-300 truncate" title={folder}>
              拼接序列 {folder ? `· ${folder.split(/[\\/]/).pop()}` : ''}
            </span>
            {clips.length > 0 && (
              <button onClick={() => setClips([])} className="text-rose-500 hover:underline cursor-pointer">清空</button>
            )}
          </div>
          <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
            {clips.map((c, idx) => (
              <div key={`${c.path}-${idx}`} className="p-2 rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 flex items-center gap-2 text-xs">
                <span className="w-6 h-6 rounded bg-slate-900 text-white text-[10px] font-bold flex items-center justify-center shrink-0">
                  {idx + 1}
                </span>
                <div className="min-w-0 flex-1 truncate font-medium" title={c.path}>{c.name}</div>
                <button onClick={() => moveClip(idx, -1)} className="p-1 hover:bg-slate-200 dark:hover:bg-slate-800 rounded cursor-pointer"><ArrowUp className="w-3 h-3" /></button>
                <button onClick={() => moveClip(idx, 1)} className="p-1 hover:bg-slate-200 dark:hover:bg-slate-800 rounded cursor-pointer"><ArrowDown className="w-3 h-3" /></button>
                <button onClick={() => setClips((prev) => prev.filter((_, i) => i !== idx))} className="p-1 text-rose-500 hover:bg-rose-50 rounded cursor-pointer"><Trash2 className="w-3 h-3" /></button>
              </div>
            ))}
            {clips.length === 0 && (
              <div className="text-center text-xs text-slate-400 py-14">点击「扫描视频文件夹」加载有序片段进行秒级无损拼接</div>
            )}
          </div>
        </div>

        {/* Right Output Preview Stage */}
        <div className="flex-1 flex flex-col items-center justify-center p-6 bg-slate-950 text-white">
          {outputPath ? (
            <div className="w-full max-w-md flex flex-col items-center gap-3">
              <div className="text-xs text-emerald-400 font-semibold flex items-center gap-1.5">
                <Play className="w-3.5 h-3.5" /> 合成成品预览 · {outputPath.split(/[\\/]/).pop()}
              </div>
              <video key={outputPath} src={mediaStreamUrl(outputPath)} controls autoPlay className="max-h-[70vh] rounded-2xl border border-slate-700 bg-black shadow-2xl" />
              <button
                onClick={() => window.flowcueNative?.revealPath?.(outputPath) || api.qrReveal(outputPath)}
                className="text-xs px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 cursor-pointer"
              >
                📂 在资源管理器中定位成片
              </button>
            </div>
          ) : (
            <div className="text-sm text-slate-400">拼接完成后可在此直接播放预览成片</div>
          )}
        </div>
      </div>
      {showBgmPicker && (
        <BgmPickerModal
          selectedPath={bgmPath}
          onClose={() => setShowBgmPicker(false)}
          onSelect={(track) => setBgmPath(String(track.file_path || track.path || ''))}
        />
      )}
    </div>
  );
};
