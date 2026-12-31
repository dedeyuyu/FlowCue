import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Layers,
  Plus,
  RotateCcw,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { api, mediaThumbUrl } from '../../lib/api';
import type { PresetGroupItem, PresetItem, ProjectDetail, ProjectSummaryRow } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface VisualBatchManagerModalProps {
  projects: ProjectSummaryRow[];
  initialProjectPath: string;
  templates: PresetItem[];
  motions: PresetItem[];
  onClose: () => void;
  onAnySaved: () => void;
}

export const VisualBatchManagerModal: React.FC<VisualBatchManagerModalProps> = ({
  projects,
  initialProjectPath,
  templates,
  motions,
  onClose,
  onAnySaved,
}) => {
  const { pushToast } = useAppStore();
  const [curPath, setCurPath] = useState(initialProjectPath || projects[0]?.path || '');
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [selectedSegs, setSelectedSegs] = useState<Set<number>>(new Set());
  const [cardWidth, setCardWidth] = useState<number>(176);
  const [endFrameMode, setEndFrameMode] = useState<boolean>(false);
  const [slotTarget, setSlotTarget] = useState<'start' | 'end'>('start');
  const [galleryOpen, setGalleryOpen] = useState<boolean>(true);
  const [mediaRev, setMediaRev] = useState(1);

  // Batch apply fields
  const [tplId, setTplId] = useState('');
  const [motId, setMotId] = useState('');
  const [mode, setMode] = useState('');
  const [duration, setDuration] = useState<string>('');
  const [resolution, setResolution] = useState('');

  // Preset groups
  const [tplGroups, setTplGroups] = useState<PresetGroupItem[]>([]);
  const [motGroups, setMotGroups] = useState<PresetGroupItem[]>([]);
  const [groupKind, setGroupKind] = useState<'template' | 'motion'>('template');
  const [activeGroupId, setActiveGroupId] = useState('');
  const [distribution, setDistribution] = useState<'round_robin' | 'block'>('round_robin');
  const [editingGroup, setEditingGroup] = useState<{ id: string; name: string; item_ids: string[] } | null>(null);

  // Marquee selection
  const gridRef = useRef<HTMLDivElement | null>(null);
  const [marquee, setMarquee] = useState<{ x1: number; y1: number; x2: number; y2: number; additive: boolean } | null>(null);
  const baseSelectionRef = useRef<Set<number>>(new Set());

  const loadDetail = useCallback(async (p: string) => {
    if (!p) return;
    try {
      const d = await api.projDetail(p);
      setDetail(d);
      setSelectedSegs(new Set());
      setEndFrameMode(Boolean(d.enable_end_frame));
    } catch (e: any) {
      pushToast(`加载项目详情失败: ${e.message}`, 'error');
    }
  }, [pushToast]);

  const loadGroups = useCallback(async () => {
    try {
      const g = await api.presetsGetGroups();
      setTplGroups(g.template_groups || []);
      setMotGroups(g.motion_groups || []);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    loadDetail(curPath);
  }, [curPath, loadDetail]);

  useEffect(() => {
    loadGroups();
  }, [loadGroups]);

  // Keyboard Ctrl+A
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (editingGroup) setEditingGroup(null);
        else onClose();
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') {
        const tag = (e.target as HTMLElement | null)?.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
        e.preventDefault();
        if (detail) setSelectedSegs(new Set(detail.segments.map((s) => s.index)));
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [detail, editingGroup, onClose]);

  const curProjIdx = projects.findIndex((p) => p.path === curPath);
  const tplMap = useMemo(() => new Map(templates.map((t) => [t.id, t])), [templates]);
  const motMap = useMemo(() => new Map(motions.map((m) => [m.id, m])), [motions]);

  const imageUsageCounts = useMemo(() => {
    const m = new Map<string, number>();
    for (const s of detail?.segments || []) {
      if (s.image_name) m.set(s.image_name, (m.get(s.image_name) || 0) + 1);
      if (s.end_image_name) m.set(s.end_image_name, (m.get(s.end_image_name) || 0) + 1);
    }
    return m;
  }, [detail?.segments]);

  const handleGridWheel = (e: React.WheelEvent) => {
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      setCardWidth((w) => Math.max(120, Math.min(260, w + (e.deltaY < 0 ? 12 : -12))));
    }
  };

  const handleMarqueeStart = (e: React.MouseEvent) => {
    if (e.button !== 0) return;
    if ((e.target as HTMLElement).closest('[data-seg-card]')) return;
    const rect = gridRef.current?.getBoundingClientRect();
    if (!rect) return;
    const x = e.clientX - rect.left + (gridRef.current?.scrollLeft || 0);
    const y = e.clientY - rect.top + (gridRef.current?.scrollTop || 0);
    baseSelectionRef.current = e.shiftKey || e.ctrlKey || e.metaKey ? new Set(selectedSegs) : new Set();
    setMarquee({ x1: x, y1: y, x2: x, y2: y, additive: e.shiftKey || e.ctrlKey || e.metaKey });
  };

  const handleMarqueeMove = (e: React.MouseEvent) => {
    if (!marquee || !gridRef.current) return;
    const rect = gridRef.current.getBoundingClientRect();
    const x2 = e.clientX - rect.left + gridRef.current.scrollLeft;
    const y2 = e.clientY - rect.top + gridRef.current.scrollTop;
    setMarquee({ ...marquee, x2, y2 });

    const left = Math.min(marquee.x1, x2);
    const right = Math.max(marquee.x1, x2);
    const top = Math.min(marquee.y1, y2);
    const bottom = Math.max(marquee.y1, y2);

    const next = new Set(baseSelectionRef.current);
    const cards = gridRef.current.querySelectorAll<HTMLElement>('[data-seg-idx]');
    cards.forEach((el) => {
      const idx = Number(el.dataset.segIdx);
      const cr = el.getBoundingClientRect();
      const cl = cr.left - rect.left + gridRef.current!.scrollLeft;
      const ct = cr.top - rect.top + gridRef.current!.scrollTop;
      const cRight = cl + cr.width;
      const cBottom = ct + cr.height;
      const hit = !(cRight < left || cl > right || cBottom < top || ct > bottom);
      if (hit) next.add(idx);
    });
    setSelectedSegs(next);
  };

  const handleMarqueeEnd = () => {
    if (marquee) setMarquee(null);
  };

  const applyBatch = async (payload: Omit<Parameters<typeof api.projApplyPresetBatch>[0], 'path' | 'segment_indices'>) => {
    if (!detail) return;
    const idxs = Array.from(selectedSegs).sort((a, b) => a - b);
    if (!idxs.length) return pushToast('请先在网格中框选或点击至少一个分句', 'warn');
    try {
      await api.projApplyPresetBatch({ path: detail.path, segment_indices: idxs, ...payload });
      await loadDetail(detail.path);
      setSelectedSegs(new Set(idxs));
      onAnySaved();
      pushToast(`✅ 已更新 ${idxs.length} 个分句`, 'success', 1500);
    } catch (e: any) {
      pushToast(`应用失败: ${e.message}`, 'error');
    }
  };

  const handleToggleEndFrameMode = async (enabled: boolean) => {
    setEndFrameMode(enabled);
    if (!detail) return;
    try {
      await api.projSaveDetail(detail.path, { enable_end_frame: enabled }, { auto_recalc: false });
      onAnySaved();
    } catch {
      // ignore
    }
  };

  const handleUploadImg = async () => {
    if (!detail) return;
    const files = await window.flowcueNative?.pickFiles?.({
      title: '上传图片到本项目',
      multi: true,
      filters: [{ name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'] }],
    });
    if (!files?.length) return;
    try {
      const r = await api.projMediaUpload(detail.path, files);
      setMediaRev((x) => x + 1);
      await loadDetail(detail.path);
      pushToast(`📤 已上传 ${r.copied_count} 张图片`, 'success');
    } catch (e: any) {
      pushToast(`上传失败: ${e.message}`, 'error');
    }
  };

  const groups = groupKind === 'template' ? tplGroups : motGroups;
  const availableItemsForGroup = groupKind === 'template' ? templates : motions;

  return (
    <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-3">
      <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[97vw] h-[94vh] flex flex-col overflow-hidden shadow-2xl text-xs">
        {/* Header + Inline Project Switcher */}
        <div className="px-4 py-2.5 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-2 shrink-0 bg-slate-50 dark:bg-slate-950">
          <span className="text-sm font-bold flex items-center gap-1.5">
            <Layers className="w-4 h-4 text-violet-600" />
            🖼️ 批量预设可视化管理
          </span>

          <div className="flex items-center gap-1 ml-2">
            <button
              disabled={curProjIdx <= 0}
              onClick={() => setCurPath(projects[curProjIdx - 1].path)}
              className="p-1 rounded border border-slate-200 dark:border-slate-700 disabled:opacity-30 cursor-pointer"
            >
              <ChevronLeft className="w-3.5 h-3.5" />
            </button>
            <select
              value={curPath}
              onChange={(e) => setCurPath(e.target.value)}
              className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800 max-w-[260px]"
            >
              {projects.map((p) => (
                <option key={p.path} value={p.path}>
                  {String(p.index).padStart(2, '0')}_{p.col1_name} ({p.segment_count}句)
                </option>
              ))}
            </select>
            <button
              disabled={curProjIdx < 0 || curProjIdx >= projects.length - 1}
              onClick={() => setCurPath(projects[curProjIdx + 1].path)}
              className="p-1 rounded border border-slate-200 dark:border-slate-700 disabled:opacity-30 cursor-pointer"
            >
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>

          <label className="inline-flex items-center gap-1.5 ml-3 cursor-pointer">
            <span className="text-slate-500">缩放:</span>
            <input
              type="range"
              min={120}
              max={260}
              value={cardWidth}
              onChange={(e) => setCardWidth(Number(e.target.value))}
              className="w-24 accent-blue-600"
            />
          </label>

          <label className="inline-flex items-center gap-1.5 ml-2 px-2 py-1 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-800 cursor-pointer font-medium">
            <input
              type="checkbox"
              checked={endFrameMode}
              onChange={(e) => handleToggleEndFrameMode(e.target.checked)}
              className="accent-amber-600"
            />
            🎬 首尾帧模式（改尾帧自动联动下句首帧）
          </label>

          <div className="flex-1" />

          <span className="px-2 py-0.5 rounded-full bg-blue-100 dark:bg-blue-950 text-blue-700 dark:text-blue-300 font-bold">
            已选 {selectedSegs.size} / {detail?.segments.length || 0}
          </span>
          <button
            onClick={() => detail && setSelectedSegs(new Set(detail.segments.map((s) => s.index)))}
            className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            全选
          </button>
          <button
            onClick={() => {
              if (!detail) return;
              const next = new Set<number>();
              detail.segments.forEach((s) => {
                if (!selectedSegs.has(s.index)) next.add(s.index);
              });
              setSelectedSegs(next);
            }}
            className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            反选
          </button>
          <button
            onClick={() => setSelectedSegs(new Set())}
            className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            清空
          </button>
          <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-slate-200 dark:hover:bg-slate-800 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 min-h-0 flex overflow-hidden">
          {/* Left: Marquee-Selectable Cards Grid */}
          <div
            ref={gridRef}
            onWheel={handleGridWheel}
            onMouseDown={handleMarqueeStart}
            onMouseMove={handleMarqueeMove}
            onMouseUp={handleMarqueeEnd}
            onMouseLeave={handleMarqueeEnd}
            className="flex-1 min-w-0 overflow-auto p-4 relative select-none bg-slate-100/70 dark:bg-slate-950"
          >
            <div
              className="grid gap-2.5"
              style={{ gridTemplateColumns: `repeat(auto-fill, minmax(${cardWidth}px, 1fr))` }}
            >
              {(detail?.segments || []).map((seg) => {
                const isSel = selectedSegs.has(seg.index);
                const effTpl = tplMap.get(seg.template_id || detail?.selected_template_id || '');
                const effMot = motMap.get(seg.motion_id || detail?.selected_motion_id || '');
                const tint = effTpl?.color || effMot?.color || '';
                const startImg = detail?.images.find((i) => i.name === seg.image_name);
                const endImg = detail?.images.find((i) => i.name === seg.end_image_name);

                return (
                  <div
                    key={seg.segment_key + ':' + seg.index}
                    data-seg-card="1"
                    data-seg-idx={seg.index}
                    onClick={(e) => {
                      e.stopPropagation();
                      setSelectedSegs((prev) => {
                        const next = new Set(e.ctrlKey || e.metaKey || e.shiftKey ? prev : []);
                        if (prev.has(seg.index) && (e.ctrlKey || e.metaKey)) next.delete(seg.index);
                        else next.add(seg.index);
                        return next;
                      });
                    }}
                    style={
                      tint
                        ? {
                            backgroundColor: `${tint}22`,
                            borderColor: isSel ? '#2563eb' : `${tint}99`,
                          }
                        : undefined
                    }
                    className={`rounded-xl border-2 p-2 cursor-pointer transition-all flex flex-col gap-1.5 ${
                      isSel
                        ? 'ring-2 ring-blue-500/40 border-blue-600 shadow-md'
                        : tint
                        ? ''
                        : 'bg-white dark:bg-slate-900 border-slate-200 dark:border-slate-800 hover:border-blue-400'
                    }`}
                  >
                    <div className="flex items-center justify-between text-[11px] font-bold">
                      <span className="font-mono">#{seg.segment_key}</span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-black/5 dark:bg-white/10">
                        {seg.duration}s · {seg.effective_resolution.toUpperCase()} · {seg.points}分
                      </span>
                    </div>

                    {/* Single or Dual Image Slot */}
                    <div className={`grid gap-1 ${endFrameMode ? 'grid-cols-2' : 'grid-cols-1'}`}>
                      <div className="relative rounded-lg overflow-hidden bg-slate-200 dark:bg-slate-800 aspect-[3/4] flex items-center justify-center">
                        {startImg ? (
                          <img src={mediaThumbUrl(startImg.path, mediaRev, 200)} alt={startImg.name} className="w-full h-full object-cover" />
                        ) : (
                          <span className="text-[10px] text-slate-400">无首帧</span>
                        )}
                        {endFrameMode && (
                          <span className="absolute bottom-0 inset-x-0 bg-black/55 text-white text-[9px] text-center">首</span>
                        )}
                      </div>
                      {endFrameMode && (
                        <div className="relative rounded-lg overflow-hidden bg-slate-200 dark:bg-slate-800 aspect-[3/4] flex items-center justify-center">
                          {endImg ? (
                            <img src={mediaThumbUrl(endImg.path, mediaRev, 200)} alt={endImg.name} className="w-full h-full object-cover" />
                          ) : (
                            <span className="text-[10px] text-slate-400">无尾帧</span>
                          )}
                          <span className="absolute bottom-0 inset-x-0 bg-amber-600/80 text-white text-[9px] text-center">尾</span>
                        </div>
                      )}
                    </div>

                    <div className="text-[10px] text-slate-700 dark:text-slate-200 line-clamp-2 leading-tight">
                      {seg.text}
                    </div>
                    <div className="flex flex-wrap gap-1 text-[9px]">
                      {effTpl && (
                        <span className="px-1.5 py-0.5 rounded bg-indigo-100 dark:bg-indigo-950 text-indigo-700 dark:text-indigo-300 truncate max-w-full">
                          模: {effTpl.name}
                        </span>
                      )}
                      {effMot && (
                        <span className="px-1.5 py-0.5 rounded bg-fuchsia-100 dark:bg-fuchsia-950 text-fuchsia-700 dark:text-fuchsia-300 truncate max-w-full">
                          镜: {effMot.name}
                        </span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>

            {marquee && (
              <div
                style={{
                  left: Math.min(marquee.x1, marquee.x2),
                  top: Math.min(marquee.y1, marquee.y2),
                  width: Math.abs(marquee.x2 - marquee.x1),
                  height: Math.abs(marquee.y2 - marquee.y1),
                }}
                className="absolute border border-blue-500 bg-blue-500/15 pointer-events-none z-30"
              />
            )}
          </div>

          {/* Right Batch Control Panel */}
          <div className="w-80 shrink-0 border-l border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-col overflow-y-auto p-3 space-y-4">
            {/* Direct Batch Assign */}
            <div className="space-y-2">
              <div className="font-bold text-slate-700 dark:text-slate-200">🎯 批量指定参数（作用于已选 {selectedSegs.size} 句）</div>
              <select
                value={tplId}
                onChange={(e) => setTplId(e.target.value)}
                className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
              >
                <option value="">模板（不修改）</option>
                {templates.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </select>
              <select
                value={motId}
                onChange={(e) => setMotId(e.target.value)}
                className="w-full px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
              >
                <option value="">运镜（不修改）</option>
                {motions.map((m) => (
                  <option key={m.id} value={m.id}>{m.name}</option>
                ))}
              </select>
              <div className="grid grid-cols-3 gap-1.5">
                <select
                  value={mode}
                  onChange={(e) => setMode(e.target.value)}
                  className="px-1.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-[11px]"
                >
                  <option value="">模式不变</option>
                  <option value="VIDEO_FRAMES">首尾帧</option>
                  <option value="VIDEO_REFERENCES">素材多图</option>
                </select>
                <input
                  type="number"
                  min={3}
                  max={15}
                  value={duration}
                  onChange={(e) => setDuration(e.target.value)}
                  placeholder="秒(3-15)"
                  className="px-1.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-[11px] text-center"
                />
                <select
                  value={resolution}
                  onChange={(e) => setResolution(e.target.value)}
                  className="px-1.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-[11px]"
                >
                  <option value="">画质不变</option>
                  <option value="720p">720P</option>
                  <option value="360p">360P</option>
                </select>
              </div>
              <div className="flex gap-1.5">
                <button
                  onClick={() => {
                    const p: any = {};
                    if (tplId) p.template_id = tplId;
                    if (motId) p.motion_id = motId;
                    if (mode) p.mode = mode;
                    if (duration) p.duration = Number(duration);
                    if (resolution) p.resolution = resolution;
                    if (!Object.keys(p).length) return pushToast('请至少选择一项要修改的参数', 'warn');
                    applyBatch(p);
                  }}
                  className="flex-1 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer"
                >
                  应用至已选
                </button>
                <button
                  onClick={() => applyBatch({ reset_to_default: true })}
                  title="清空单句覆盖，恢复项目默认"
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  重置
                </button>
              </div>
            </div>

            {/* Preset Groups Distribution */}
            <div className="border-t border-slate-200 dark:border-slate-800 pt-3 space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-bold text-slate-700 dark:text-slate-200">📦 预设组合分配</span>
                <button
                  onClick={() => setEditingGroup({ id: '', name: '', item_ids: [] })}
                  className="inline-flex items-center gap-0.5 px-2 py-0.5 rounded bg-violet-100 dark:bg-violet-950 text-violet-700 dark:text-violet-300 text-[11px] font-semibold cursor-pointer"
                >
                  <Plus className="w-3 h-3" /> 新建组
                </button>
              </div>
              <div className="flex gap-1">
                <button
                  onClick={() => { setGroupKind('template'); setActiveGroupId(''); }}
                  className={`flex-1 py-1 rounded-lg border cursor-pointer ${
                    groupKind === 'template' ? 'bg-indigo-600 text-white border-indigo-600' : 'border-slate-200 dark:border-slate-700'
                  }`}
                >
                  模板组 ({tplGroups.length})
                </button>
                <button
                  onClick={() => { setGroupKind('motion'); setActiveGroupId(''); }}
                  className={`flex-1 py-1 rounded-lg border cursor-pointer ${
                    groupKind === 'motion' ? 'bg-fuchsia-600 text-white border-fuchsia-600' : 'border-slate-200 dark:border-slate-700'
                  }`}
                >
                  运镜组 ({motGroups.length})
                </button>
              </div>
              <div className="space-y-1 max-h-32 overflow-y-auto">
                {groups.length === 0 ? (
                  <div className="text-[11px] text-slate-400 text-center py-2">暂无组合，点击「新建组」创建</div>
                ) : (
                  groups.map((g) => (
                    <div
                      key={g.id}
                      onClick={() => setActiveGroupId(g.id)}
                      className={`px-2 py-1.5 rounded-lg border flex items-center justify-between cursor-pointer ${
                        activeGroupId === g.id
                          ? 'border-blue-500 bg-blue-50 dark:bg-blue-950/50'
                          : 'border-slate-200 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800'
                      }`}
                    >
                      <div className="truncate">
                        <span className="font-semibold">{g.name}</span>
                        <span className="text-[10px] text-slate-400 ml-1">({g.item_ids.length}项)</span>
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            setEditingGroup({ id: g.id, name: g.name, item_ids: [...g.item_ids] });
                          }}
                          className="text-[10px] text-blue-600 px-1 cursor-pointer"
                        >
                          改
                        </button>
                        <button
                          onClick={async (e) => {
                            e.stopPropagation();
                            const r = await api.presetsDeleteGroup(groupKind, g.id);
                            setTplGroups(r.template_groups);
                            setMotGroups(r.motion_groups);
                            if (activeGroupId === g.id) setActiveGroupId('');
                          }}
                          className="text-rose-500 p-0.5 cursor-pointer"
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>
              <div className="flex items-center gap-2">
                <select
                  value={distribution}
                  onChange={(e) => setDistribution(e.target.value as 'round_robin' | 'block')}
                  className="flex-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-[11px]"
                >
                  <option value="round_robin">轮流分配 (A,B,A,B)</option>
                  <option value="block">分段平均 (A,A,B,B)</option>
                </select>
                <button
                  disabled={!activeGroupId}
                  onClick={() => applyBatch({ group_kind: groupKind, group_id: activeGroupId, distribution })}
                  className="px-3 py-1 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-semibold disabled:opacity-40 cursor-pointer"
                >
                  分配
                </button>
              </div>
            </div>

            {/* Collapsible Asset Gallery */}
            <div className="border-t border-slate-200 dark:border-slate-800 pt-3 space-y-2">
              <button
                onClick={() => setGalleryOpen((o) => !o)}
                className="w-full flex items-center justify-between font-bold text-slate-700 dark:text-slate-200 cursor-pointer"
              >
                <span>🖼️ 资源图库 ({detail?.images.length || 0})</span>
                {galleryOpen ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
              </button>
              {galleryOpen && (
                <div className="space-y-2">
                  {endFrameMode && (
                    <div className="flex gap-1">
                      <button
                        onClick={() => setSlotTarget('start')}
                        className={`flex-1 py-1 rounded border text-[11px] cursor-pointer ${
                          slotTarget === 'start' ? 'bg-blue-600 text-white border-blue-600' : 'border-slate-200 dark:border-slate-700'
                        }`}
                      >
                        设为首帧
                      </button>
                      <button
                        onClick={() => setSlotTarget('end')}
                        className={`flex-1 py-1 rounded border text-[11px] cursor-pointer ${
                          slotTarget === 'end' ? 'bg-amber-600 text-white border-amber-600' : 'border-slate-200 dark:border-slate-700'
                        }`}
                      >
                        设为尾帧(联动)
                      </button>
                    </div>
                  )}
                  <div className="flex gap-1.5">
                    <button
                      onClick={handleUploadImg}
                      className="flex-1 inline-flex items-center justify-center gap-1 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] cursor-pointer"
                    >
                      <Upload className="w-3 h-3" /> 上传本地图
                    </button>
                    <button
                      onClick={() => applyBatch(endFrameMode && slotTarget === 'end' ? { end_image_name: '' } : { image_name: '' })}
                      className="px-2 py-1 rounded-lg border border-rose-300 dark:border-rose-800 text-rose-600 text-[11px] cursor-pointer"
                    >
                      清空所选图
                    </button>
                  </div>
                  <div className="grid grid-cols-3 gap-1.5 max-h-60 overflow-y-auto">
                    {(detail?.images || []).map((im) => {
                      const cnt = imageUsageCounts.get(im.name) || 0;
                      return (
                        <div
                          key={im.name}
                          onClick={() =>
                            applyBatch(endFrameMode && slotTarget === 'end' ? { end_image_name: im.name } : { image_name: im.name })
                          }
                          title={`点击将 ${im.name} 指定给已选分句`}
                          className="relative rounded-lg border border-slate-200 dark:border-slate-700 hover:border-blue-500 p-0.5 cursor-pointer"
                        >
                          <img src={mediaThumbUrl(im.path, mediaRev, 140)} alt={im.name} className="w-full aspect-[3/4] object-cover rounded" />
                          {cnt > 0 && (
                            <span className="absolute top-1 right-1 px-1 rounded-full bg-blue-600 text-white text-[9px] font-bold">
                              ×{cnt}
                            </span>
                          )}
                          <div className="text-[9px] truncate text-center mt-0.5">{im.name}</div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Group Editor Sub-Modal */}
        {editingGroup && (
          <div
            className="fixed inset-0 z-[60] bg-black/60 flex items-center justify-center p-4"
            onClick={() => setEditingGroup(null)}
          >
            <div
              className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-md p-4 space-y-3 shadow-2xl"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="font-bold text-sm">
                {editingGroup.id ? '编辑' : '新建'}{groupKind === 'template' ? '模板' : '运镜'}组合
              </div>
              <input
                type="text"
                value={editingGroup.name}
                onChange={(e) => setEditingGroup({ ...editingGroup, name: e.target.value })}
                placeholder="组合名称..."
                className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800"
              />
              <div className="max-h-56 overflow-y-auto space-y-1 border border-slate-100 dark:border-slate-800 rounded-xl p-2">
                {availableItemsForGroup.map((it) => {
                  const checked = editingGroup.item_ids.includes(it.id);
                  return (
                    <label key={it.id} className="flex items-center gap-2 py-1 px-1.5 rounded hover:bg-slate-50 dark:hover:bg-slate-800 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() =>
                          setEditingGroup({
                            ...editingGroup,
                            item_ids: checked
                              ? editingGroup.item_ids.filter((x) => x !== it.id)
                              : [...editingGroup.item_ids, it.id],
                          })
                        }
                        className="accent-blue-600"
                      />
                      <span className="truncate">{it.name}</span>
                    </label>
                  );
                })}
              </div>
              <div className="flex justify-end gap-2">
                <button onClick={() => setEditingGroup(null)} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
                  取消
                </button>
                <button
                  onClick={async () => {
                    if (!editingGroup.name.trim()) return pushToast('请输入组合名称', 'warn');
                    const r = await api.presetsSaveGroup({
                      kind: groupKind,
                      id: editingGroup.id,
                      name: editingGroup.name.trim(),
                      item_ids: editingGroup.item_ids,
                    });
                    setTplGroups(r.template_groups);
                    setMotGroups(r.motion_groups);
                    setEditingGroup(null);
                    pushToast('✅ 已保存预设组合', 'success');
                  }}
                  className="px-4 py-1.5 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer"
                >
                  保存
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
