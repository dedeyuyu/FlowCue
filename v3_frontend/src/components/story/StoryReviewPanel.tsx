import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Film,
  FolderOpen,
  Music,
  Play,
  RotateCcw,
  Scissors,
  ShieldCheck,
  Sparkles,
  Volume2,
  VolumeX,
  Wrench,
} from 'lucide-react';
import { api, mediaStreamUrl, mediaThumbUrl } from '../../lib/api';
import type { StoryBgmConfig, StoryDetail, StorySegmentItem } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';
import { StoryBgmPanel } from './StoryBgmPanel';

type ReviewMode = 'segments' | 'final';
type SegFilter = 'all' | 'unreviewed' | 'approved' | 'edit' | 'rework' | 'reworked' | 'blocked';
type CardSize = 'sm' | 'md' | 'lg';

const TAG_COLORS = [
  { id: '', label: '无', cls: 'bg-slate-200 dark:bg-slate-700' },
  { id: 'green', label: '绿', cls: 'bg-emerald-500' },
  { id: 'yellow', label: '黄', cls: 'bg-amber-400' },
  { id: 'orange', label: '橙', cls: 'bg-orange-500' },
  { id: 'purple', label: '紫', cls: 'bg-violet-500' },
  { id: 'cyan', label: '青', cls: 'bg-cyan-500' },
  { id: 'pink', label: '粉', cls: 'bg-pink-500' },
];

const TAG_BORDER_MAP: Record<string, string> = {
  green: 'border-l-4 border-l-emerald-500',
  yellow: 'border-l-4 border-l-amber-400',
  orange: 'border-l-4 border-l-orange-500',
  purple: 'border-l-4 border-l-violet-500',
  cyan: 'border-l-4 border-l-cyan-500',
  pink: 'border-l-4 border-l-pink-500',
};

interface StoryReviewPanelProps {
  detail: StoryDetail;
  checkedProjectDirs: string[];
  onRefresh: () => void;
  onTriggerMerge: () => void;
  onTriggerAiEdit: (force?: boolean) => void;
  onOpenPreview: (title: string, path: string) => void;
  onZoomImage: (path: string) => void;
}

export const StoryReviewPanel: React.FC<StoryReviewPanelProps> = ({
  detail,
  checkedProjectDirs,
  onRefresh,
  onTriggerMerge,
  onTriggerAiEdit,
  onOpenPreview,
  onZoomImage,
}) => {
  const { pushToast } = useAppStore();

  const [mode, setMode] = useState<ReviewMode>('segments');
  const [segFilter, setSegFilter] = useState<SegFilter>('all');
  const [cardSize, setCardSize] = useState<CardSize>('md');
  const [autoJumpNext, setAutoJumpNext] = useState(true);
  const [showBgm, setShowBgm] = useState(false);

  // Playback & edit-lock
  const [hoverRow, setHoverRow] = useState<{ name: string; zone: 'blank' | 'video' } | null>(null);
  const [bgSpeed, setBgSpeed] = useState(4);
  const [hoverSpeed, setHoverSpeed] = useState(2);
  const [finalSpeed, setFinalSpeed] = useState(1);
  const [audioDevices, setAudioDevices] = useState<MediaDeviceInfo[]>([]);
  const [audioDeviceId, setAudioDeviceId] = useState('');
  const [isEditingNote, setIsEditingNote] = useState(false);

  // Draft notes per segment
  const [noteDrafts, setNoteDrafts] = useState<Record<string, string>>({});
  const [finalNote, setFinalNote] = useState('');
  const [finalStatus, setFinalStatus] = useState<'pending' | 'approved' | 'reedit'>('pending');
  const [savingFinal, setSavingFinal] = useState(false);

  const activeVideoRef = useRef<HTMLVideoElement | null>(null);
  const finalVideoRef = useRef<HTMLVideoElement | null>(null);
  const segRefs = useRef<Record<string, HTMLDivElement | null>>({});

  useEffect(() => {
    const map: Record<string, string> = {};
    for (const s of detail.segments) {
      map[s.name] = s.review_note || s.rework_note || s.edit_note || '';
    }
    setNoteDrafts(map);
    setFinalNote(detail.final_review?.note || '');
    setFinalStatus((detail.final_review?.status as 'pending' | 'approved' | 'reedit') || 'pending');
  }, [detail.project_dir, detail.segments, detail.final_review]);

  useEffect(() => {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    navigator.mediaDevices
      .enumerateDevices()
      .then((devs) => setAudioDevices(devs.filter((d) => d.kind === 'audiooutput')))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const v = activeVideoRef.current;
    if (!v || !hoverRow || isEditingNote) return;
    const isVideoZone = hoverRow.zone === 'video';
    v.muted = !isVideoZone;
    v.playbackRate = isVideoZone ? hoverSpeed : bgSpeed;
    if (audioDeviceId && typeof (v as any).setSinkId === 'function') {
      (v as any).setSinkId(audioDeviceId).catch(() => {});
    }
    v.play().catch(() => {});
  }, [hoverRow, bgSpeed, hoverSpeed, audioDeviceId, isEditingNote]);

  useEffect(() => {
    const fv = finalVideoRef.current;
    if (!fv) return;
    fv.playbackRate = finalSpeed;
    if (audioDeviceId && typeof (fv as any).setSinkId === 'function') {
      (fv as any).setSinkId(audioDeviceId).catch(() => {});
    }
  }, [finalSpeed, audioDeviceId, mode]);

  const counts = useMemo(() => {
    const c = { all: detail.segments.length, unreviewed: 0, approved: 0, edit: 0, rework: 0, reworked: 0, blocked: 0 };
    for (const s of detail.segments) {
      if (s.is_platform_blocked) c.blocked += 1;
      if (s.review_status === 'approved') c.approved += 1;
      else if (s.review_status === 'rework') c.rework += 1;
      else if (s.review_status === 'reworked') c.reworked += 1;
      else if (s.review_status === 'edit' || Boolean(s.edit_note)) c.edit += 1;
      else c.unreviewed += 1;
    }
    return c;
  }, [detail.segments]);

  const filteredSegments = useMemo(() => {
    return detail.segments.filter((s) => {
      if (segFilter === 'all') return true;
      if (segFilter === 'blocked') return Boolean(s.is_platform_blocked);
      if (segFilter === 'edit') return s.review_status === 'edit' || Boolean(s.edit_note);
      return s.review_status === segFilter;
    });
  }, [detail.segments, segFilter]);

  const scrollToSegment = (name: string) => {
    const el = segRefs.current[name];
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' });
  };

  const handleReviewSeg = async (
    seg: StorySegmentItem,
    status: string,
    opts?: { archiveVideo?: boolean; tagColor?: string; silent?: boolean },
  ) => {
    try {
      const res = await api.storyReviewSegment({
        project_dir: detail.project_dir,
        segment_name: seg.name,
        status,
        note: noteDrafts[seg.name] || '',
        tag_color: opts?.tagColor !== undefined ? opts.tagColor : seg.tag_color,
        archive_video: opts?.archiveVideo ?? false,
        video_path: seg.video_path,
      });
      if (!opts?.silent) {
        pushToast(
          opts?.archiveVideo && res.archived_path
            ? `已归档至返修目录并标记需返修: ${seg.name}`
            : `已更新状态 [${seg.name}]`,
          'success',
          1400,
        );
      }
      onRefresh();
      if (autoJumpNext && status === 'approved') {
        const idx = filteredSegments.findIndex((x) => x.name === seg.name);
        const next = filteredSegments[idx + 1];
        if (next) setTimeout(() => scrollToSegment(next.name), 80);
      }
    } catch (e: any) {
      pushToast(`审片操作失败: ${e.message}`, 'error');
    }
  };

  const handleClearBlocked = async (seg: StorySegmentItem) => {
    try {
      await api.storyClearBlocked({ project_dir: detail.project_dir, segment_dir: seg.dir, segment_name: seg.name });
      pushToast(`已解除 [平台限制]: ${seg.name}`, 'success');
      onRefresh();
    } catch (e: any) {
      pushToast(`解除失败: ${e.message}`, 'error');
    }
  };

  const handleExportBrief = async (batch: boolean) => {
    const dirs = batch && checkedProjectDirs.length > 0 ? checkedProjectDirs : [detail.project_dir];
    try {
      const r = await api.storyExportEditBrief(dirs, batch ? '批量勾选项目' : detail.name);
      await navigator.clipboard.writeText(r.markdown || '');
      pushToast(`📋 已导出并复制 AI 后期指令 (${r.path})`, 'success');
    } catch (e: any) {
      pushToast(`导出指令失败: ${e.message}`, 'error');
    }
  };

  const handleSaveFinalReview = async (status: 'approved' | 'reedit' | 'pending', triggerReedit = false) => {
    setSavingFinal(true);
    try {
      const r = await api.storyFinalReview({
        project_dir: detail.project_dir,
        status,
        note: finalNote,
        merged_video_path: String(detail.merged?.path || ''),
        trigger_ai_reedit: triggerReedit,
      });
      setFinalStatus(r.final_review?.status || status);
      pushToast(
        triggerReedit
          ? '已保存复审意见并提交 AI 重剪任务！'
          : status === 'approved'
            ? '🏆 已标记成品过关！'
            : '已保存成品验收记录',
        'success',
      );
      onRefresh();
    } catch (e: any) {
      pushToast(`保存成品验收失败: ${e.message}`, 'error');
    } finally {
      setSavingFinal(false);
    }
  };

  const cardHeightCls = cardSize === 'sm' ? 'h-44' : cardSize === 'lg' ? 'h-72' : 'h-60';
  const thumbWidthCls = cardSize === 'sm' ? 'w-28' : cardSize === 'lg' ? 'w-48' : 'w-40';

  const statusBadge = (s: StorySegmentItem) => {
    if (s.review_status === 'approved') return 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300';
    if (s.review_status === 'rework') return 'bg-rose-100 text-rose-700 dark:bg-rose-950 dark:text-rose-300';
    if (s.review_status === 'reworked') return 'bg-indigo-100 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300';
    if (s.review_status === 'edit' || s.edit_note) return 'bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-300';
    return 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400';
  };

  const statusText = (s: StorySegmentItem) => {
    if (s.review_status === 'approved') return '✅ 通过';
    if (s.review_status === 'rework') return '🔁 需返修';
    if (s.review_status === 'reworked') return '🔄 已返修';
    if (s.review_status === 'edit' || s.edit_note) return '✂️ 剪辑备注';
    return '待审核';
  };

  return (
    <div className="flex-1 min-h-0 flex flex-col overflow-hidden text-xs">
      {/* Dual View Switcher & Global Controls */}
      <div className="shrink-0 px-4 py-2 bg-slate-100/80 dark:bg-slate-900/90 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-2">
        <div className="inline-flex rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 p-0.5">
          <button
            onClick={() => setMode('segments')}
            className={`px-2.5 py-1 rounded-md font-semibold cursor-pointer ${
              mode === 'segments' ? 'bg-indigo-600 text-white' : 'text-slate-600 dark:text-slate-300'
            }`}
          >
            🎞️ 分镜素材审核 ({detail.segments.length})
          </button>
          <button
            onClick={() => setMode('final')}
            className={`px-2.5 py-1 rounded-md font-semibold cursor-pointer ${
              mode === 'final' ? 'bg-emerald-600 text-white' : 'text-slate-600 dark:text-slate-300'
            }`}
          >
            🏆 成品视频验收与复审 {finalStatus === 'approved' ? '✅' : finalStatus === 'reedit' ? '🔁' : ''}
          </button>
        </div>

        <div className="flex items-center gap-1.5 ml-1">
          <Volume2 className="w-3.5 h-3.5 text-emerald-600" />
          <select
            value={audioDeviceId}
            onChange={(e) => setAudioDeviceId(e.target.value)}
            className="px-2 py-1 rounded border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 max-w-44"
          >
            <option value="">默认输出设备</option>
            {audioDevices.map((d) => (
              <option key={d.deviceId} value={d.deviceId}>{d.label || `设备 ${d.deviceId.slice(0, 6)}`}</option>
            ))}
          </select>
        </div>

        <div className="ml-auto flex items-center gap-1.5 flex-wrap">
          <button
            onClick={() => setShowBgm((v) => !v)}
            className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border font-medium cursor-pointer ${
              showBgm ? 'bg-pink-600 text-white border-pink-600' : 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700'
            }`}
          >
            <Music className="w-3.5 h-3.5" /> 配乐/主唱 {showBgm ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
          </button>
          <button
            onClick={() => handleExportBrief(false)}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-white font-semibold cursor-pointer"
          >
            <Copy className="w-3.5 h-3.5" /> 导出AI后期指令
          </button>
          {checkedProjectDirs.length > 1 && (
            <button
              onClick={() => handleExportBrief(true)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-amber-400 text-amber-700 dark:text-amber-300 cursor-pointer"
            >
              批量导出({checkedProjectDirs.length})
            </button>
          )}
        </div>
      </div>

      {/* Collapsible 5-mode BGM panel */}
      {showBgm && (
        <div className="shrink-0 px-4 py-2 bg-white dark:bg-slate-950 border-b border-slate-200 dark:border-slate-800">
          <StoryBgmPanel
            projectDir={detail.project_dir}
            initialConfig={detail.bgm_config}
            onSaved={(_cfg: StoryBgmConfig) => onRefresh()}
          />
        </div>
      )}

      {mode === 'segments' ? (
        <>
          {/* Filter Pills + Speed + Mini-Grid Navigator */}
          <div className="shrink-0 px-4 py-2 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 space-y-2">
            <div className="flex flex-wrap items-center gap-1.5">
              {(
                [
                  ['all', `全部 ${counts.all}`],
                  ['unreviewed', `待审核 ${counts.unreviewed}`],
                  ['approved', `✅ 通过 ${counts.approved}`],
                  ['edit', `✂️ 剪辑备注 ${counts.edit}`],
                  ['rework', `🔁 需返修 ${counts.rework}`],
                  ['reworked', `🔄 已返修 ${counts.reworked}`],
                  ['blocked', `🚫 平台受限 ${counts.blocked}`],
                ] as [SegFilter, string][]
              ).map(([id, label]) => (
                <button
                  key={id}
                  onClick={() => setSegFilter(id)}
                  className={`px-2 py-0.5 rounded-full text-[11px] font-medium border cursor-pointer ${
                    segFilter === id
                      ? 'bg-slate-900 text-white border-slate-900 dark:bg-indigo-600 dark:border-indigo-600'
                      : 'bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300'
                  }`}
                >
                  {label}
                </button>
              ))}

              <div className="ml-auto flex items-center gap-2 text-[11px]">
                <label className="inline-flex items-center gap-1 cursor-pointer">
                  <input type="checkbox" checked={autoJumpNext} onChange={(e) => setAutoJumpNext(e.target.checked)} className="accent-emerald-600" />
                  通过自动跳下条
                </label>
                <div className="inline-flex rounded border border-slate-200 dark:border-slate-700 overflow-hidden">
                  {(['sm', 'md', 'lg'] as CardSize[]).map((sz) => (
                    <button
                      key={sz}
                      onClick={() => setCardSize(sz)}
                      className={`px-1.5 py-0.5 cursor-pointer ${cardSize === sz ? 'bg-indigo-600 text-white' : 'bg-white dark:bg-slate-800'}`}
                    >
                      {sz === 'sm' ? '小' : sz === 'md' ? '中' : '大'}
                    </button>
                  ))}
                </div>
                <select value={bgSpeed} onChange={(e) => setBgSpeed(Number(e.target.value))} className="px-1.5 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800">
                  {[3, 4, 5, 6].map((x) => <option key={x} value={x}>空白{x}x静音</option>)}
                </select>
                <select value={hoverSpeed} onChange={(e) => setHoverSpeed(Number(e.target.value))} className="px-1.5 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800">
                  {[1, 1.5, 2, 2.5].map((x) => <option key={x} value={x}>画面{x}x有声</option>)}
                </select>
              </div>
            </div>

            {/* Segment Mini-Grid Navigator */}
            {detail.segments.length > 0 && (
              <div className="flex flex-wrap gap-1">
                {detail.segments.map((s) => {
                  const dotCls =
                    s.is_platform_blocked
                      ? 'bg-rose-600 text-white'
                      : s.review_status === 'approved'
                        ? 'bg-emerald-500 text-white'
                        : s.review_status === 'rework'
                          ? 'bg-rose-400 text-white'
                          : s.review_status === 'reworked'
                            ? 'bg-indigo-500 text-white'
                            : s.review_status === 'edit' || s.edit_note
                              ? 'bg-amber-400 text-slate-900'
                              : 'bg-slate-200 dark:bg-slate-700 text-slate-700 dark:text-slate-200';
                  return (
                    <button
                      key={s.name}
                      onClick={() => scrollToSegment(s.name)}
                      title={`${s.name} · ${statusText(s)}`}
                      className={`w-6 h-5 rounded text-[10px] font-bold cursor-pointer hover:opacity-80 ${dotCls}`}
                    >
                      {String(s.index + 1).padStart(2, '0')}
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Segment Cards */}
          <div className="flex-1 overflow-y-auto p-3 space-y-2.5">
            {filteredSegments.map((seg) => {
              const isHovered = !isEditingNote && hoverRow?.name === seg.name && Boolean(seg.video_path);
              const isVideoHover = isHovered && hoverRow?.zone === 'video';
              const tagBorder = seg.tag_color ? TAG_BORDER_MAP[seg.tag_color] || '' : '';
              return (
                <div
                  key={seg.name}
                  ref={(el) => { segRefs.current[seg.name] = el; }}
                  onMouseEnter={() => seg.video_path && !isEditingNote && setHoverRow({ name: seg.name, zone: 'blank' })}
                  onMouseLeave={() => setHoverRow((cur) => (cur?.name === seg.name ? null : cur))}
                  className={`${cardHeightCls} ${tagBorder} rounded-xl border bg-white dark:bg-slate-900 flex overflow-hidden transition-colors ${
                    isHovered ? 'border-blue-400 shadow-sm' : 'border-slate-200 dark:border-slate-800'
                  }`}
                >
                  {/* Video/Thumb Box */}
                  <div
                    onMouseEnter={(e) => {
                      e.stopPropagation();
                      if (seg.video_path && !isEditingNote) setHoverRow({ name: seg.name, zone: 'video' });
                    }}
                    onMouseLeave={() => {
                      if (seg.video_path && !isEditingNote) setHoverRow({ name: seg.name, zone: 'blank' });
                    }}
                    className={`${thumbWidthCls} shrink-0 h-full bg-black relative flex items-center justify-center overflow-hidden`}
                  >
                    {!seg.video_path ? (
                      <span className="text-[11px] text-slate-400">未生成视频</span>
                    ) : isHovered ? (
                      <video
                        ref={activeVideoRef}
                        src={mediaStreamUrl(seg.video_path)}
                        loop
                        playsInline
                        autoPlay
                        muted={!isVideoHover}
                        className="w-full h-full object-contain"
                      />
                    ) : (
                      <img
                        src={mediaThumbUrl(seg.video_path, undefined, 480)}
                        alt={seg.name}
                        loading="lazy"
                        className="w-full h-full object-contain"
                      />
                    )}
                    {isHovered && (
                      <div className={`absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded-full text-[10px] font-bold flex items-center gap-1 ${isVideoHover ? 'bg-emerald-600 text-white' : 'bg-slate-900/80 text-amber-300'}`}>
                        {isVideoHover ? <><Volume2 className="w-2.5 h-2.5" /> {hoverSpeed}x</> : <><VolumeX className="w-2.5 h-2.5" /> {bgSpeed}x</>}
                      </div>
                    )}
                  </div>

                  {/* Right Details & Controls */}
                  <div className="flex-1 min-w-0 p-2.5 flex flex-col justify-between gap-1.5">
                    <div className="space-y-1">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className="px-1.5 py-0.5 rounded bg-slate-900 text-white font-bold text-[11px]">
                          #{String(seg.index + 1).padStart(2, '0')}
                        </span>
                        <span className="font-bold truncate max-w-xs" title={seg.name}>{seg.clean_stem || seg.name}</span>
                        <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${statusBadge(seg)}`}>
                          {statusText(seg)}
                        </span>
                        {seg.is_platform_blocked && (
                          <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-rose-600 text-white text-[10px] font-bold">
                            [平台限制 x{seg.platform_block_count || 1}]
                          </span>
                        )}
                        <span className="text-[10px] text-slate-400">
                          {seg.platform} · {seg.video_duration ? `${seg.video_duration.toFixed(1)}s` : `${seg.duration}s`}
                        </span>
                        {seg.images.length > 0 && (
                          <div className="flex gap-1 ml-auto">
                            {seg.images.slice(0, 4).map((im) => (
                              <img
                                key={im}
                                src={mediaThumbUrl(im, undefined, 80)}
                                alt=""
                                onClick={() => onZoomImage(im)}
                                className="w-7 h-7 rounded object-cover border border-slate-200 dark:border-slate-700 cursor-zoom-in"
                              />
                            ))}
                          </div>
                        )}
                      </div>
                      <div className="text-[11px] text-slate-500 line-clamp-2">{seg.prompt}</div>
                    </div>

                    {/* Note input (pauses hover playback on focus) */}
                    <div className="flex items-center gap-2">
                      <textarea
                        rows={cardSize === 'sm' ? 1 : 2}
                        value={noteDrafts[seg.name] ?? ''}
                        onFocus={() => { setIsEditingNote(true); setHoverRow(null); }}
                        onBlur={() => setIsEditingNote(false)}
                        onChange={(e) => setNoteDrafts((prev) => ({ ...prev, [seg.name]: e.target.value }))}
                        placeholder="输入剪辑备注或返修原因（聚焦自动暂停悬停播放）..."
                        className="flex-1 p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-[11px] resize-none outline-none focus:border-blue-500"
                      />
                    </div>

                    {/* Action buttons + 6-color tag picker */}
                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        onClick={() => handleReviewSeg(seg, 'approved')}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-semibold cursor-pointer"
                      >
                        <CheckCircle2 className="w-3 h-3" /> 通过
                      </button>
                      <button
                        onClick={() => handleReviewSeg(seg, 'edit')}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-white text-[11px] font-semibold cursor-pointer"
                      >
                        <Scissors className="w-3 h-3" /> 剪辑备注
                      </button>
                      <button
                        onClick={() => handleReviewSeg(seg, 'rework', { archiveVideo: true })}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11px] font-semibold cursor-pointer"
                        title="归档原视频至 返修/ 并标记需返修"
                      >
                        <Wrench className="w-3 h-3" /> 需返修+归档
                      </button>
                      <button
                        onClick={() => handleReviewSeg(seg, 'reworked')}
                        className="px-2 py-1 rounded-lg border border-indigo-300 text-indigo-600 dark:text-indigo-300 text-[11px] cursor-pointer"
                      >
                        已返修
                      </button>
                      <button
                        onClick={() => handleReviewSeg(seg, 'unreviewed')}
                        className="inline-flex items-center gap-0.5 px-1.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-500 text-[11px] cursor-pointer"
                      >
                        <RotateCcw className="w-3 h-3" /> 重置
                      </button>
                      {seg.is_platform_blocked && (
                        <button
                          onClick={() => handleClearBlocked(seg)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-teal-600 text-white text-[11px] font-semibold cursor-pointer"
                        >
                          <ShieldCheck className="w-3 h-3" /> 解除受限
                        </button>
                      )}
                      <div className="flex items-center gap-1 ml-auto">
                        {TAG_COLORS.map((tc) => (
                          <button
                            key={tc.id || 'none'}
                            onClick={() => handleReviewSeg(seg, seg.review_status, { tagColor: tc.id, silent: true })}
                            title={`色标: ${tc.label}`}
                            className={`w-3.5 h-3.5 rounded-full ${tc.cls} cursor-pointer ${
                              (seg.tag_color || '') === tc.id ? 'ring-2 ring-offset-1 ring-slate-900 dark:ring-white' : 'opacity-70 hover:opacity-100'
                            }`}
                          />
                        ))}
                        {seg.video_path && (
                          <button
                            onClick={() => onOpenPreview(seg.name, seg.video_path)}
                            className="ml-1 p-1 rounded hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                            title="大窗播放"
                          >
                            <Play className="w-3.5 h-3.5 text-blue-600" />
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}
            {filteredSegments.length === 0 && (
              <div className="py-16 text-center text-slate-400">当前筛选条件下没有分镜</div>
            )}
          </div>
        </>
      ) : (
        /* Final Merged Video Acceptance & Re-edit Split View */
        <div className="flex-1 min-h-0 flex overflow-hidden p-4 gap-4">
          {/* Left large player */}
          <div className="flex-1 min-w-0 flex flex-col gap-2 bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-bold text-sm flex items-center gap-1.5">
                <Film className="w-4 h-4 text-emerald-600" /> 完整成品视频
              </span>
              <select
                value={finalSpeed}
                onChange={(e) => setFinalSpeed(Number(e.target.value))}
                className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
              >
                {[0.75, 1, 1.25, 1.5, 2, 3].map((x) => <option key={x} value={x}>{x}x</option>)}
              </select>
              {detail.merged?.path && (
                <button
                  onClick={() => window.flowcueNative?.revealPath?.(String(detail.merged.path)) || api.qrReveal(String(detail.merged.path))}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  <FolderOpen className="w-3.5 h-3.5" /> 打开所在目录
                </button>
              )}
              <button
                onClick={onTriggerMerge}
                className="ml-auto inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-800 dark:bg-slate-700 text-white cursor-pointer"
              >
                <Film className="w-3.5 h-3.5" /> FFmpeg 直拼重合
              </button>
              <button
                onClick={() => onTriggerAiEdit(false)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer"
              >
                <Sparkles className="w-3.5 h-3.5" /> AI 极速剪辑合拼
              </button>
            </div>

            <div className="flex-1 min-h-0 bg-black rounded-xl overflow-hidden flex items-center justify-center">
              {detail.merged?.exists && detail.merged?.path ? (
                <video
                  ref={finalVideoRef}
                  src={mediaStreamUrl(String(detail.merged.path))}
                  controls
                  className="w-full h-full object-contain"
                />
              ) : (
                <div className="text-slate-400 text-center space-y-2">
                  <div>尚未生成合并成片</div>
                  <button onClick={onTriggerMerge} className="px-3 py-1.5 rounded-lg bg-indigo-600 text-white cursor-pointer">
                    立即合拼成片
                  </button>
                </div>
              )}
            </div>
            {detail.merged?.path && (
              <div className="text-[11px] font-mono text-slate-500 truncate flex items-center gap-1.5">
                <ExternalLink className="w-3 h-3 shrink-0" />
                {String(detail.merged.path)}
              </div>
            )}
          </div>

          {/* Right Final Review Decision Card */}
          <div className="w-80 shrink-0 bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-4 flex flex-col gap-3">
            <div className="flex items-center justify-between">
              <span className="font-bold text-sm">🏆 最终复审判定</span>
              <span
                className={`px-2 py-0.5 rounded-full text-[11px] font-bold ${
                  finalStatus === 'approved'
                    ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
                    : finalStatus === 'reedit'
                      ? 'bg-rose-100 text-rose-700 dark:bg-rose-950 dark:text-rose-300'
                      : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                }`}
              >
                {finalStatus === 'approved' ? '成品过关' : finalStatus === 'reedit' ? '待重剪' : '待复审'}
              </span>
            </div>

            <div className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 space-y-1 text-[11px] text-slate-600 dark:text-slate-300">
              <div>分镜总计：{counts.all} 段</div>
              <div>已通过：{counts.approved} 段 · 需返修：{counts.rework} 段</div>
              <div>剪辑备注：{counts.edit} 段 · 平台受限：{counts.blocked} 段</div>
              {detail.final_review?.updated_at && (
                <div className="text-slate-400">上次判定：{detail.final_review.updated_at}</div>
              )}
            </div>

            <div className="flex-1 flex flex-col gap-1.5">
              <label className="font-semibold text-slate-600 dark:text-slate-300">成品复审 / 重剪修改意见</label>
              <textarea
                value={finalNote}
                onChange={(e) => setFinalNote(e.target.value)}
                placeholder="例如：03-04 衔接处略紧，多留 0.3s 呼吸感；结尾 BGM 提前淡出..."
                className="flex-1 p-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 resize-none outline-none focus:border-emerald-500"
              />
            </div>

            <div className="space-y-2">
              <button
                disabled={savingFinal}
                onClick={() => handleSaveFinalReview('approved', false)}
                className="w-full py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white font-bold flex items-center justify-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <CheckCircle2 className="w-4 h-4" /> 成品过关
              </button>
              <button
                disabled={savingFinal}
                onClick={() => handleSaveFinalReview('reedit', true)}
                className="w-full py-2 rounded-xl bg-rose-600 hover:bg-rose-700 text-white font-bold flex items-center justify-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <Wrench className="w-4 h-4" /> 保存并提交 AI 重剪
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
