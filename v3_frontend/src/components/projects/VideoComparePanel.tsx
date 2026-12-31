import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Film,
  Flag,
  Mic,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Scissors,
  Square,
  Trash2,
  X,
} from 'lucide-react';
import { api, mediaStreamUrl } from '../../lib/api';
import { coreWs } from '../../lib/ws';
import type { VideoCompareSegment, VideoCompareState } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

type FilterMode = 'all' | 'has_video' | 'missing' | 'verified' | 'low_sim' | 'pending_verify' | 'marked_delete';

interface VideoComparePanelProps {
  projectPath: string;
  onProjectChanged: () => void;
  onOpenBatchVerify: () => void;
  onOpenBatchSplice: () => void;
}

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 2];

export const VideoComparePanel: React.FC<VideoComparePanelProps> = ({
  projectPath,
  onProjectChanged,
  onOpenBatchVerify,
  onOpenBatchSplice,
}) => {
  const { pushToast } = useAppStore();
  const [state, setState] = useState<VideoCompareState | null>(null);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState<FilterMode>('all');
  const [selectedIdx, setSelectedIdx] = useState<number>(0);
  const [mediaRev, setMediaRev] = useState<number>(1);

  // Player controls
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [curTime, setCurTime] = useState(0);
  const [speed, setSpeed] = useState(1);
  const [keepOnly, setKeepOnly] = useState(true);
  const [continuousPlay, setContinuousPlay] = useState(false);
  const pendingAutoPlayRef = useRef(false);

  // Timeline drag state
  const timelineRef = useRef<HTMLDivElement | null>(null);
  const [dragHandle, setDragHandle] = useState<'in' | 'out' | null>(null);
  const [draftIn, setDraftIn] = useState<number>(0);
  const [draftOut, setDraftOut] = useState<number>(0);

  // Verify / Splice controls
  const [engine, setEngine] = useState<'gladia' | 'elevenlabs'>('gladia');
  const [padBefore, setPadBefore] = useState(0.15);
  const [padAfter, setPadAfter] = useState(0.15);
  const [verifyProg, setVerifyProg] = useState<{ running: boolean; done: number; total: number }>({
    running: false,
    done: 0,
    total: 0,
  });
  const [spliceProg, setSpliceProg] = useState<{ running: boolean; done: number; total: number; msg: string }>({
    running: false,
    done: 0,
    total: 0,
    msg: '',
  });

  // Insert sub-segment modal
  const [insertDir, setInsertDir] = useState<'before' | 'after' | null>(null);
  const [insertText, setInsertText] = useState('');
  const [insertDur, setInsertDur] = useState<number>(6);

  const loadState = useCallback(async () => {
    if (!projectPath) return;
    setLoading(true);
    try {
      const s = await api.vcGetState(projectPath);
      setState(s);
      setPadBefore(s.pad_before ?? 0.15);
      setPadAfter(s.pad_after ?? 0.15);
      setMediaRev((r) => r + 1);
    } catch (e: any) {
      pushToast(`加载视频比对失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [projectPath, pushToast]);

  useEffect(() => {
    loadState();
  }, [loadState]);

  useEffect(() => {
    const unsub = coreWs.subscribe((ev) => {
      if (ev.type === 'verify_progress') {
        const d = ev.data || {};
        setVerifyProg({ running: !!d.running, done: Number(d.done || 0), total: Number(d.total || 0) });
        if (!d.running && d.total > 0) {
          loadState();
          onProjectChanged();
        }
      } else if (ev.type === 'splice_progress') {
        const d = ev.data || {};
        const pInfo = d.progress?.[projectPath];
        setSpliceProg({
          running: !!d.running,
          done: Number(d.done || 0),
          total: Number(d.total || 0),
          msg: pInfo?.msg || '',
        });
        if (!d.running && d.total > 0) {
          loadState();
          onProjectChanged();
        }
      }
    });
    return unsub;
  }, [loadState, onProjectChanged, projectPath]);

  const segments = state?.segments || [];

  const filtered = useMemo(() => {
    return segments.filter((s) => {
      if (filter === 'has_video') return s.has_video;
      if (filter === 'missing') return !s.has_video;
      if (filter === 'verified') return s.verified_ok;
      if (filter === 'low_sim') return s.has_video && s.asr_text && s.similarity < 90;
      if (filter === 'pending_verify') return s.has_video && !s.verified_ok && !s.marked_delete;
      if (filter === 'marked_delete') return s.marked_delete;
      return true;
    });
  }, [segments, filter]);

  const activeSeg: VideoCompareSegment | null = useMemo(() => {
    const found = segments.find((s) => s.index === selectedIdx);
    if (found) return found;
    return filtered[0] || segments[0] || null;
  }, [filtered, segments, selectedIdx]);

  useEffect(() => {
    if (activeSeg) {
      setDraftIn(activeSeg.cut_in);
      setDraftOut(activeSeg.cut_out || activeSeg.video_duration || 0);
      setCurTime(keepOnly ? activeSeg.cut_in : 0);
    }
  }, [activeSeg?.index, activeSeg?.cut_in, activeSeg?.cut_out, activeSeg?.video_duration, keepOnly]);

  useEffect(() => {
    if (videoRef.current) videoRef.current.playbackRate = speed;
  }, [speed, activeSeg?.video_path]);

  const counts = useMemo(() => {
    let hasVid = 0;
    let verified = 0;
    let lowSim = 0;
    let markedDel = 0;
    let pendingV = 0;
    for (const s of segments) {
      if (s.has_video) {
        hasVid++;
        if (s.asr_text && s.similarity < 90) lowSim++;
        if (!s.verified_ok && !s.marked_delete) pendingV++;
      }
      if (s.verified_ok) verified++;
      if (s.marked_delete) markedDel++;
    }
    return {
      all: segments.length,
      has_video: hasVid,
      missing: segments.length - hasVid,
      verified,
      low_sim: lowSim,
      pending_verify: pendingV,
      marked_delete: markedDel,
    };
  }, [segments]);

  const advanceToNextWithVideo = useCallback(
    (fromIndex: number, autoPlay = false) => {
      const next = segments.find((s) => s.index > fromIndex && s.has_video);
      if (next) {
        pendingAutoPlayRef.current = autoPlay;
        setSelectedIdx(next.index);
      } else {
        setIsPlaying(false);
        if (autoPlay) pushToast('已连播到最后一段有视频的分句', 'info', 1800);
      }
    },
    [pushToast, segments],
  );

  const handleVideoLoadedMetadata = () => {
    const v = videoRef.current;
    if (!v || !activeSeg) return;
    v.playbackRate = speed;
    if (keepOnly && activeSeg.cut_in > 0) {
      v.currentTime = activeSeg.cut_in;
    }
    if (pendingAutoPlayRef.current) {
      pendingAutoPlayRef.current = false;
      v.play().catch(() => {});
    }
  };

  const handleTimeUpdate = () => {
    const v = videoRef.current;
    if (!v || !activeSeg) return;
    setCurTime(v.currentTime);
    if (keepOnly && draftOut > draftIn + 0.05 && v.currentTime >= draftOut) {
      if (continuousPlay) {
        v.pause();
        advanceToNextWithVideo(activeSeg.index, true);
      } else {
        v.pause();
        v.currentTime = draftIn;
      }
    }
  };

  const handleEnded = () => {
    setIsPlaying(false);
    if (continuousPlay && activeSeg) {
      advanceToNextWithVideo(activeSeg.index, true);
    }
  };

  const togglePlay = () => {
    const v = videoRef.current;
    if (!v || !activeSeg?.has_video) return;
    if (v.paused) {
      if (keepOnly && (v.currentTime < draftIn || v.currentTime >= draftOut - 0.05)) {
        v.currentTime = draftIn;
      }
      v.play().catch(() => {});
    } else {
      v.pause();
    }
  };

  const persistCuts = async (ci: number, co: number, restoreAi = false) => {
    if (!activeSeg) return;
    try {
      const next = await api.vcUpdateCutPoints({
        path: projectPath,
        segment_index: activeSeg.index,
        cut_in: ci,
        cut_out: co,
        restore_ai: restoreAi,
      });
      setState(next);
      pushToast(restoreAi ? '↩️ 已恢复 AI 默认气口' : `✂️ 已保存切点 ${ci.toFixed(2)}s – ${co.toFixed(2)}s`, 'success', 1400);
    } catch (e: any) {
      pushToast(`保存切点失败: ${e.message}`, 'error');
    }
  };

  const pointerToTime = (clientX: number): number => {
    const el = timelineRef.current;
    if (!el || !activeSeg || activeSeg.video_duration <= 0) return 0;
    const rect = el.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
    return ratio * activeSeg.video_duration;
  };

  const handleTimelinePointerMove = (e: React.PointerEvent) => {
    if (!dragHandle || !activeSeg) return;
    const t = pointerToTime(e.clientX);
    if (dragHandle === 'in') {
      const next = Math.max(0, Math.min(draftOut - 0.1, t));
      setDraftIn(next);
      if (videoRef.current) videoRef.current.currentTime = next;
    } else {
      const next = Math.max(draftIn + 0.1, Math.min(activeSeg.video_duration, t));
      setDraftOut(next);
      if (videoRef.current) videoRef.current.currentTime = next;
    }
  };

  const handleTimelinePointerUp = () => {
    if (!dragHandle) return;
    setDragHandle(null);
    persistCuts(Number(draftIn.toFixed(3)), Number(draftOut.toFixed(3)));
  };

  const releaseVideoHandle = async () => {
    const v = videoRef.current;
    if (v) {
      try {
        v.pause();
        v.removeAttribute('src');
        v.load();
      } catch {
        // ignore
      }
    }
    await new Promise((r) => setTimeout(r, 120));
  };

  const handleMark = async (action: 'mark_ok' | 'unmark' | 'mark_delete' | 'direct_delete' | 'delete_all_marked', segIdx = -1) => {
    if (action === 'direct_delete') {
      if (!window.confirm(`确定将第 #${activeSeg?.segment_key} 段视频移入回收站并清空核对记录？`)) return;
      await releaseVideoHandle();
    } else if (action === 'delete_all_marked') {
      if (counts.marked_delete === 0) return pushToast('当前没有标记待删的视频', 'warn');
      if (!window.confirm(`确定删除全部 ${counts.marked_delete} 段标记待删的视频（移入回收站）？`)) return;
      await releaseVideoHandle();
    }
    try {
      const next = await api.vcMark(projectPath, action, segIdx);
      setState(next);
      setMediaRev((r) => r + 1);
      onProjectChanged();
      if (action === 'mark_ok' && segIdx >= 0) {
        const nextSeg = next.segments.find((s) => s.index > segIdx && s.has_video && !s.verified_ok);
        if (nextSeg) setSelectedIdx(nextSeg.index);
        pushToast('✅ 已确认通过', 'success', 1200);
      } else if (action === 'direct_delete' || action === 'delete_all_marked') {
        pushToast(`🗑️ 已删除 ${next.deleted} 段视频`, 'info');
      } else if (action === 'mark_delete') {
        pushToast('🚩 已标记待删', 'warn', 1400);
      }
    } catch (e: any) {
      pushToast(`操作失败: ${e.message}`, 'error');
    }
  };

  const handleVerifyCurrent = async () => {
    if (verifyProg.running) {
      await api.vcVerifyStop();
      return;
    }
    const res = await api.vcVerifyStart({
      project_paths: [projectPath],
      engine,
      parallel_tasks: 1,
      parallel_segments: 6,
      skip_verified: false,
      pad_before: padBefore,
      pad_after: padAfter,
    });
    if (!res.ok) pushToast(res.error || '启动核对失败', 'error');
    else pushToast(`🎙️ 已开始 ${engine.toUpperCase()} 语音核对`, 'info');
  };

  const handleSpliceCurrent = async () => {
    if (spliceProg.running) {
      await api.vcSpliceStop();
      return;
    }
    const res = await api.vcSpliceStart({
      project_paths: [projectPath],
      parallel_tasks: 1,
      reuse_existing: false,
      send_to_reels: false,
    });
    if (!res.ok) pushToast(res.error || '启动拼接失败', 'error');
    else pushToast('🎬 正在按气口切点拼接当前项目并输出 SRT...', 'info');
  };

  const handleInsertSub = async () => {
    if (!insertDir || !activeSeg || !insertText.trim()) return;
    try {
      const res = await api.projInsertSubSegment(projectPath, activeSeg.index, insertDir, insertText.trim(), insertDur);
      setInsertDir(null);
      setInsertText('');
      await loadState();
      onProjectChanged();
      setSelectedIdx(res.index);
      pushToast(`✅ 已${insertDir === 'before' ? '往前' : '往后'}插入补录片段`, 'success');
    } catch (e: any) {
      pushToast(`插段失败: ${e.message}`, 'error');
    }
  };

  const dur = Math.max(0.1, activeSeg?.video_duration || 0.1);
  const inPct = Math.max(0, Math.min(100, (draftIn / dur) * 100));
  const outPct = Math.max(0, Math.min(100, (draftOut / dur) * 100));
  const playPct = Math.max(0, Math.min(100, (curTime / dur) * 100));

  const filterButtons: { id: FilterMode; label: string; count: number; color?: string }[] = [
    { id: 'all', label: '全部', count: counts.all },
    { id: 'has_video', label: '有视频', count: counts.has_video },
    { id: 'missing', label: '缺视频', count: counts.missing },
    { id: 'verified', label: '已确认✅', count: counts.verified },
    { id: 'low_sim', label: '相似度<90%', count: counts.low_sim, color: 'text-rose-600' },
    { id: 'pending_verify', label: '待核对', count: counts.pending_verify },
    { id: 'marked_delete', label: '待删🚩', count: counts.marked_delete, color: 'text-amber-600' },
  ];

  return (
    <div className="h-full flex flex-col min-h-0 bg-slate-50 dark:bg-slate-950 text-xs">
      {/* Top Toolbar */}
      <div className="px-3 py-2 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-wrap items-center gap-2 shrink-0">
        <div className="flex flex-wrap items-center gap-1">
          {filterButtons.map((b) => (
            <button
              key={b.id}
              onClick={() => setFilter(b.id)}
              className={`px-2 py-1 rounded-lg border text-[11px] font-medium cursor-pointer transition-colors ${
                filter === b.id
                  ? 'bg-blue-600 border-blue-600 text-white'
                  : 'border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700'
              }`}
            >
              <span className={filter === b.id ? '' : b.color || ''}>{b.label}</span> ({b.count})
            </button>
          ))}
        </div>

        <div className="flex-1" />

        <div className="flex flex-wrap items-center gap-1.5">
          <select
            value={engine}
            onChange={(e) => setEngine(e.target.value as 'gladia' | 'elevenlabs')}
            className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
          >
            <option value="gladia">Gladia</option>
            <option value="elevenlabs">ElevenLabs</option>
          </select>

          <button
            onClick={handleVerifyCurrent}
            className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg font-medium text-white cursor-pointer ${
              verifyProg.running ? 'bg-rose-600 hover:bg-rose-700' : 'bg-indigo-600 hover:bg-indigo-700'
            }`}
          >
            {verifyProg.running ? <Square className="w-3 h-3" /> : <Mic className="w-3 h-3" />}
            {verifyProg.running ? `停止核对 (${verifyProg.done}/${verifyProg.total})` : '核对本项目'}
          </button>

          <button
            onClick={onOpenBatchVerify}
            className="px-2 py-1 rounded-lg border border-indigo-300 dark:border-indigo-800 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 cursor-pointer"
          >
            批量核对
          </button>

          <label className="inline-flex items-center gap-1 text-[11px] text-slate-500">
            <span>前</span>
            <input
              type="number"
              step={0.05}
              min={0}
              max={2}
              value={padBefore}
              onChange={(e) => setPadBefore(Number(e.target.value))}
              className="w-12 px-1 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center"
            />
            <span>后</span>
            <input
              type="number"
              step={0.05}
              min={0}
              max={2}
              value={padAfter}
              onChange={(e) => setPadAfter(Number(e.target.value))}
              className="w-12 px-1 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center"
            />
          </label>

          <button
            onClick={async () => {
              const res = await api.vcRecalcCuts(projectPath, padBefore, padAfter);
              setState(res);
              pushToast(`✂️ 已重算 ${res.updated} 段气口切点`, 'success');
            }}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <Scissors className="w-3 h-3" />
            重算全部气口
          </button>

          <button
            onClick={handleSpliceCurrent}
            className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg font-medium text-white cursor-pointer ${
              spliceProg.running ? 'bg-rose-600' : 'bg-emerald-600 hover:bg-emerald-700'
            }`}
          >
            <Film className="w-3 h-3" />
            {spliceProg.running ? `停止拼接 ${spliceProg.msg || ''}` : '拼接本项目'}
          </button>

          <button
            onClick={onOpenBatchSplice}
            className="px-2 py-1 rounded-lg border border-emerald-300 dark:border-emerald-800 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-50 dark:hover:bg-emerald-950/50 cursor-pointer"
          >
            批量拼接
          </button>

          <button
            onClick={() => handleMark('delete_all_marked')}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-rose-300 dark:border-rose-800 text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/50 cursor-pointer"
          >
            <Trash2 className="w-3 h-3" />
            清理待删 ({counts.marked_delete})
          </button>

          <button
            onClick={loadState}
            className="p-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {/* Main Split */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Left Segment List */}
        <div className="w-72 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 overflow-y-auto p-2 space-y-1">
          {filtered.length === 0 ? (
            <div className="text-center text-slate-400 py-10">当前筛选下无分句</div>
          ) : (
            filtered.map((seg) => {
              const active = activeSeg?.index === seg.index;
              const simColor =
                !seg.asr_text
                  ? 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400'
                  : seg.similarity >= 90
                  ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
                  : seg.similarity >= 75
                  ? 'bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300'
                  : 'bg-rose-100 text-rose-700 dark:bg-rose-950 dark:text-rose-300';
              return (
                <div
                  key={seg.segment_key + ':' + seg.index}
                  onClick={() => setSelectedIdx(seg.index)}
                  className={`p-2 rounded-xl border cursor-pointer transition-colors ${
                    active
                      ? 'bg-blue-50 dark:bg-blue-950/60 border-blue-400 dark:border-blue-700'
                      : 'border-slate-100 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800/70'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <div className="flex items-center gap-1.5 font-mono font-bold">
                      <span
                        className={`w-2 h-2 rounded-full ${
                          seg.has_video ? 'bg-emerald-500' : 'bg-slate-300 dark:bg-slate-600'
                        }`}
                      />
                      <span>#{seg.segment_key}</span>
                      {seg.verified_ok && <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" />}
                      {seg.marked_delete && <Flag className="w-3.5 h-3.5 text-rose-500" />}
                    </div>
                    <span className={`text-[10px] px-1.5 py-0.5 rounded font-semibold ${simColor}`}>
                      {seg.asr_text ? `${seg.similarity}%` : seg.has_video ? '未核对' : '缺视频'}
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-600 dark:text-slate-300 line-clamp-2 mt-1 leading-snug">
                    {seg.text}
                  </div>
                  {seg.has_video && (
                    <div className="text-[10px] text-slate-400 mt-1 font-mono">
                      保留 {seg.cut_in.toFixed(2)}s–{seg.cut_out.toFixed(2)}s / {seg.video_duration.toFixed(2)}s
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>

        {/* Right Detail: Player + Interactive Timeline + Diff + Actions */}
        <div className="flex-1 min-w-0 overflow-y-auto p-4 space-y-4">
          {!activeSeg ? (
            <div className="h-full flex items-center justify-center text-slate-400">请选择左侧分句</div>
          ) : (
            <>
              {/* Video Player & Controls */}
              <div className="grid grid-cols-1 lg:grid-cols-[320px_1fr] gap-4 items-start">
                <div className="rounded-2xl overflow-hidden border border-slate-200 dark:border-slate-800 bg-black flex items-center justify-center min-h-[280px] max-h-[420px]">
                  {activeSeg.has_video ? (
                    <video
                      ref={videoRef}
                      key={activeSeg.video_path + ':' + mediaRev}
                      src={mediaStreamUrl(activeSeg.video_path, mediaRev)}
                      className="w-full max-h-[420px] object-contain"
                      controls
                      onLoadedMetadata={handleVideoLoadedMetadata}
                      onTimeUpdate={handleTimeUpdate}
                      onPlay={() => setIsPlaying(true)}
                      onPause={() => setIsPlaying(false)}
                      onEnded={handleEnded}
                    />
                  ) : (
                    <div className="text-slate-400 text-sm py-20">当前分句暂无视频文件 ({activeSeg.segment_key}.mp4)</div>
                  )}
                </div>

                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <div className="text-base font-bold">
                        片段 #{activeSeg.segment_key}{' '}
                        {activeSeg.verified_ok && (
                          <span className="ml-1 text-xs px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700">✅ 已确认</span>
                        )}
                        {activeSeg.marked_delete && (
                          <span className="ml-1 text-xs px-2 py-0.5 rounded-full bg-rose-100 text-rose-700">🚩 待删</span>
                        )}
                      </div>
                      <div className="text-[11px] text-slate-500">
                        时长 {activeSeg.video_duration.toFixed(2)}s · 保留区 {draftIn.toFixed(2)}s–{draftOut.toFixed(2)}s ({Math.max(0, draftOut - draftIn).toFixed(2)}s)
                      </div>
                    </div>

                    <div className="flex items-center gap-1.5">
                      <button
                        onClick={togglePlay}
                        disabled={!activeSeg.has_video}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold disabled:opacity-40 cursor-pointer"
                      >
                        {isPlaying ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
                        {isPlaying ? '暂停' : '播放'}
                      </button>
                      <button
                        onClick={() => {
                          const prev = [...segments].reverse().find((s) => s.index < activeSeg.index);
                          if (prev) setSelectedIdx(prev.index);
                        }}
                        className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                      >
                        <ChevronLeft className="w-4 h-4" />
                      </button>
                      <button
                        onClick={() => {
                          const next = segments.find((s) => s.index > activeSeg.index);
                          if (next) setSelectedIdx(next.index);
                        }}
                        className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                      >
                        <ChevronRight className="w-4 h-4" />
                      </button>
                    </div>
                  </div>

                  {/* Playback Speed & Modes */}
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-slate-500">倍速:</span>
                    {SPEEDS.map((sp) => (
                      <button
                        key={sp}
                        onClick={() => setSpeed(sp)}
                        className={`px-2 py-0.5 rounded border text-[11px] font-mono cursor-pointer ${
                          speed === sp
                            ? 'bg-slate-900 text-white border-slate-900 dark:bg-blue-600 dark:border-blue-600'
                            : 'border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800'
                        }`}
                      >
                        {sp}x
                      </button>
                    ))}
                    <label className="inline-flex items-center gap-1 ml-2 cursor-pointer">
                      <input type="checkbox" checked={keepOnly} onChange={(e) => setKeepOnly(e.target.checked)} className="accent-blue-600" />
                      仅播保留区
                    </label>
                    <label className="inline-flex items-center gap-1 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={continuousPlay}
                        onChange={(e) => setContinuousPlay(e.target.checked)}
                        className="accent-blue-600"
                      />
                      跨段连播
                    </label>
                  </div>

                  {/* Interactive Action Buttons */}
                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                    <button
                      onClick={() => handleMark('mark_ok', activeSeg.index)}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold cursor-pointer"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      确认通过并跳下条
                    </button>
                    <button
                      onClick={() => handleMark('unmark', activeSeg.index)}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                    >
                      <RotateCcw className="w-3.5 h-3.5" />
                      取消标记
                    </button>
                    <button
                      onClick={() => handleMark('mark_delete', activeSeg.index)}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 cursor-pointer"
                    >
                      <Flag className="w-3.5 h-3.5" />
                      标记待删
                    </button>
                    <button
                      onClick={() => handleMark('direct_delete', activeSeg.index)}
                      disabled={!activeSeg.has_video}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold disabled:opacity-40 cursor-pointer"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                      直接删除错片
                    </button>
                    <button
                      onClick={() => {
                        setInsertDir('before');
                        setInsertText('');
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-violet-300 dark:border-violet-800 text-violet-700 dark:text-violet-300 hover:bg-violet-50 dark:hover:bg-violet-950/50 cursor-pointer"
                    >
                      <Plus className="w-3 h-3" />
                      ⬅️ 往前加片段
                    </button>
                    <button
                      onClick={() => {
                        setInsertDir('after');
                        setInsertText('');
                      }}
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-violet-300 dark:border-violet-800 text-violet-700 dark:text-violet-300 hover:bg-violet-50 dark:hover:bg-violet-950/50 cursor-pointer"
                    >
                      <Plus className="w-3 h-3" />
                      ➡️ 往后加片段
                    </button>
                  </div>

                  {/* Word Diff Box */}
                  <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-3 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-700 dark:text-slate-200">🎯 目标台词 vs 🎙️ ASR 识别对比</span>
                      <span
                        className={`px-2 py-0.5 rounded-full text-[11px] font-bold ${
                          !activeSeg.asr_text
                            ? 'bg-slate-100 text-slate-500 dark:bg-slate-800'
                            : activeSeg.similarity >= 90
                            ? 'bg-emerald-100 text-emerald-700'
                            : 'bg-rose-100 text-rose-700'
                        }`}
                      >
                        相似度: {activeSeg.asr_text ? `${activeSeg.similarity}%` : '未核对'}
                      </span>
                    </div>
                    <div className="text-slate-600 dark:text-slate-300 bg-slate-50 dark:bg-slate-950 rounded-lg p-2">
                      <span className="text-[10px] text-slate-400 mr-2">目标:</span>
                      {activeSeg.text}
                    </div>
                    {activeSeg.diff && activeSeg.diff.length > 0 ? (
                      <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950 leading-relaxed flex flex-wrap gap-x-1.5 gap-y-1">
                        <span className="text-[10px] text-slate-400 mr-1">对比:</span>
                        {activeSeg.diff.map((tok, i) => {
                          if (tok.type === 'equal') {
                            return <span key={i}>{tok.expected}</span>;
                          }
                          if (tok.type === 'wrong') {
                            return (
                              <span
                                key={i}
                                className="px-1 rounded bg-rose-100 dark:bg-rose-950 text-rose-700 dark:text-rose-300 font-semibold"
                              >
                                {tok.expected} → {tok.actual}
                              </span>
                            );
                          }
                          if (tok.type === 'missing') {
                            return (
                              <span
                                key={i}
                                className="px-1 rounded bg-amber-100 dark:bg-amber-950 text-amber-800 dark:text-amber-300 line-through"
                              >
                                {tok.expected}
                              </span>
                            );
                          }
                          return (
                            <span
                              key={i}
                              className="px-1 rounded bg-violet-100 dark:bg-violet-950 text-violet-700 dark:text-violet-300 italic"
                            >
                              +{tok.actual}
                            </span>
                          );
                        })}
                      </div>
                    ) : (
                      <div className="text-[11px] text-slate-400 italic">尚未执行语音核对，点击上方「核对本项目」提取逐词时间戳</div>
                    )}
                  </div>
                </div>
              </div>

              {/* Interactive SegmentTimelineBar */}
              <div className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-semibold flex items-center gap-1.5">
                    <Scissors className="w-4 h-4 text-cyan-600" />
                    气口时间线（拖拽青色入点 / 黄色出点手柄实时裁切）
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <label className="inline-flex items-center gap-1">
                      <span className="text-cyan-600 font-semibold">入点</span>
                      <input
                        type="number"
                        step={0.05}
                        min={0}
                        max={Math.max(0, draftOut - 0.05)}
                        value={Number(draftIn.toFixed(2))}
                        onChange={(e) => setDraftIn(Math.max(0, Number(e.target.value)))}
                        onBlur={() => persistCuts(Number(draftIn.toFixed(3)), Number(draftOut.toFixed(3)))}
                        className="w-16 px-1.5 py-0.5 rounded border border-cyan-400 bg-slate-50 dark:bg-slate-800 text-center font-mono"
                      />
                    </label>
                    <label className="inline-flex items-center gap-1">
                      <span className="text-amber-600 font-semibold">出点</span>
                      <input
                        type="number"
                        step={0.05}
                        min={draftIn + 0.05}
                        max={dur}
                        value={Number(draftOut.toFixed(2))}
                        onChange={(e) => setDraftOut(Math.min(dur, Number(e.target.value)))}
                        onBlur={() => persistCuts(Number(draftIn.toFixed(3)), Number(draftOut.toFixed(3)))}
                        className="w-16 px-1.5 py-0.5 rounded border border-amber-400 bg-slate-50 dark:bg-slate-800 text-center font-mono"
                      />
                    </label>
                    <button
                      onClick={() => persistCuts(0, dur, true)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                    >
                      <RotateCcw className="w-3 h-3" />
                      恢复 AI 气口
                    </button>
                  </div>
                </div>

                {/* Track */}
                <div
                  ref={timelineRef}
                  onPointerMove={handleTimelinePointerMove}
                  onPointerUp={handleTimelinePointerUp}
                  onPointerLeave={handleTimelinePointerUp}
                  onClick={(e) => {
                    if (dragHandle || !videoRef.current || !activeSeg.has_video) return;
                    const t = pointerToTime(e.clientX);
                    videoRef.current.currentTime = t;
                    setCurTime(t);
                  }}
                  className="relative h-16 rounded-xl bg-slate-100 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 overflow-hidden select-none cursor-crosshair"
                >
                  {/* Word blocks */}
                  {(activeSeg.words || []).map((w, i) => {
                    const ws = Math.max(0, Number(w.start || 0));
                    const we = Math.max(ws + 0.04, Number(w.end || ws + 0.1));
                    const left = (ws / dur) * 100;
                    const width = Math.max(0.8, ((we - ws) / dur) * 100);
                    const lbl = String(w.word || w.text || '');
                    return (
                      <div
                        key={i}
                        title={`${lbl} (${ws.toFixed(2)}s–${we.toFixed(2)}s)`}
                        style={{ left: `${left}%`, width: `${width}%` }}
                        className="absolute top-3 bottom-3 rounded bg-indigo-500/35 border border-indigo-400/60 flex items-center justify-center overflow-hidden text-[9px] text-indigo-950 dark:text-indigo-100 px-0.5"
                      >
                        <span className="truncate">{lbl}</span>
                      </div>
                    );
                  })}

                  {/* Red cut zones */}
                  <div
                    style={{ left: 0, width: `${inPct}%` }}
                    className="absolute top-0 bottom-0 bg-rose-500/35 pointer-events-none border-r border-cyan-400"
                  />
                  <div
                    style={{ left: `${outPct}%`, right: 0 }}
                    className="absolute top-0 bottom-0 bg-rose-500/35 pointer-events-none border-l border-amber-400"
                  />

                  {/* Playhead */}
                  <div
                    style={{ left: `${playPct}%` }}
                    className="absolute top-0 bottom-0 w-0.5 bg-white shadow pointer-events-none z-10"
                  />

                  {/* Cyan cut_in handle */}
                  <div
                    onPointerDown={(e) => {
                      e.stopPropagation();
                      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
                      setDragHandle('in');
                    }}
                    style={{ left: `calc(${inPct}% - 6px)` }}
                    title={`入点 ${draftIn.toFixed(2)}s`}
                    className="absolute top-0 bottom-0 w-3 bg-cyan-500 hover:bg-cyan-400 cursor-ew-resize z-20 flex items-center justify-center rounded-l"
                  >
                    <div className="w-0.5 h-6 bg-white rounded" />
                  </div>

                  {/* Yellow cut_out handle */}
                  <div
                    onPointerDown={(e) => {
                      e.stopPropagation();
                      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
                      setDragHandle('out');
                    }}
                    style={{ left: `calc(${outPct}% - 6px)` }}
                    title={`出点 ${draftOut.toFixed(2)}s`}
                    className="absolute top-0 bottom-0 w-3 bg-amber-400 hover:bg-amber-300 cursor-ew-resize z-20 flex items-center justify-center rounded-r"
                  >
                    <div className="w-0.5 h-6 bg-slate-900 rounded" />
                  </div>
                </div>

                <div className="flex justify-between text-[10px] font-mono text-slate-400">
                  <span>0.00s</span>
                  <span>当前 {curTime.toFixed(2)}s</span>
                  <span>{dur.toFixed(2)}s</span>
                </div>
              </div>
            </>
          )}
        </div>
      </div>

      {/* Insert Sub-Segment Modal */}
      {insertDir && activeSeg && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setInsertDir(null)}>
          <div
            className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-md p-5 space-y-3 text-xs shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between text-sm font-bold">
              <span>{insertDir === 'before' ? `⬅️ 在 #${activeSeg.segment_key} 前插入补录片段` : `➡️ 在 #${activeSeg.segment_key} 后插入补录片段`}</span>
              <button onClick={() => setInsertDir(null)} className="cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <textarea
              rows={3}
              value={insertText}
              onChange={(e) => setInsertText(e.target.value)}
              placeholder="输入补录的外语台词..."
              className="w-full p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 outline-none focus:border-blue-500"
            />
            <label className="inline-flex items-center gap-2">
              <span className="text-slate-500">秒数:</span>
              <input
                type="number"
                min={3}
                max={15}
                value={insertDur}
                onChange={(e) => setInsertDur(Number(e.target.value))}
                className="w-16 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-center"
              />
            </label>
            <div className="flex justify-end gap-2">
              <button onClick={() => setInsertDir(null)} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                取消
              </button>
              <button
                onClick={handleInsertSub}
                disabled={!insertText.trim()}
                className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-semibold disabled:opacity-40 cursor-pointer"
              >
                确认插入
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
