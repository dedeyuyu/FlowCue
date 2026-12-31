import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Bot,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Star,
  Trash2,
  Wrench,
  X,
  ZoomIn,
} from 'lucide-react';
import { api, mediaStreamUrl, mediaThumbUrl } from '../lib/api';
import type { AutoImageReviewItem } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

interface ImageReviewModalProps {
  projectName: string;
  initialStage: 'assets' | 'keyframes';
  onClose: () => void;
  onChanged?: () => void;
}

export const ImageReviewModal: React.FC<ImageReviewModalProps> = ({
  projectName,
  initialStage,
  onClose,
  onChanged,
}) => {
  const { pushToast } = useAppStore();
  const [stage, setStage] = useState<'assets' | 'keyframes'>(initialStage);
  const [items, setItems] = useState<AutoImageReviewItem[]>([]);
  const [inserts, setInserts] = useState<any[]>([]);
  const [projectNote, setProjectNote] = useState('');
  const [loading, setLoading] = useState(true);
  const [cols, setCols] = useState<number>(3);
  const [filter, setFilter] = useState<'all' | 'has_img' | 'rework' | 'dup' | 'missing'>('all');
  const [undoStack, setUndoStack] = useState<any[]>([]);
  const [draftNotes, setDraftNotes] = useState<Record<string, string>>({});
  const [insertNotes, setInsertNotes] = useState<Record<string, string>>({});
  const [slideIdxMap, setSlideIdxMap] = useState<Record<string, number>>({});

  // Lightbox with zoom & keyboard navigation
  const [lightbox, setLightbox] = useState<{ paths: string[]; idx: number; zoom: number } | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const loadData = useCallback(
    async (preserveScroll = false) => {
      const savedTop = preserveScroll ? scrollRef.current?.scrollTop ?? 0 : 0;
      setLoading(true);
      try {
        const res = await api.aiReviewItems(projectName, stage);
        setItems(res.items || []);
        setInserts(res.inserts || []);
        setProjectNote(res.project_review_note || '');
        const notesMap: Record<string, string> = {};
        for (const it of res.items || []) {
          const k = it.task_id || it.image_path || it.key || it.name || '';
          if (k) notesMap[k] = String(it.review_note || '');
        }
        setDraftNotes(notesMap);
        const insMap: Record<string, string> = {};
        for (const ins of res.inserts || []) {
          if (ins.insert_id) insMap[ins.insert_id] = String(ins.note || '');
        }
        setInsertNotes(insMap);
      } catch (e: any) {
        pushToast(`加载看图台失败: ${e.message}`, 'error');
      } finally {
        setLoading(false);
        if (preserveScroll) {
          requestAnimationFrame(() => {
            if (scrollRef.current) scrollRef.current.scrollTop = savedTop;
          });
        }
      }
    },
    [projectName, stage, pushToast],
  );

  useEffect(() => {
    loadData(false);
  }, [loadData]);

  // Lightbox keyboard navigation
  useEffect(() => {
    if (!lightbox) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setLightbox(null);
      else if (e.key === 'ArrowLeft') setLightbox((lb) => (lb ? { ...lb, idx: (lb.idx - 1 + lb.paths.length) % lb.paths.length } : null));
      else if (e.key === 'ArrowRight') setLightbox((lb) => (lb ? { ...lb, idx: (lb.idx + 1) % lb.paths.length } : null));
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [lightbox]);

  // True 1 task = 1 slot card layout!
  const slots = useMemo(() => {
    return items
      .map((it) => {
        const imgs: string[] = Array.isArray(it.image_paths)
          ? it.image_paths.filter(Boolean)
          : it.image_path
          ? [it.image_path]
          : [];
        const slotKey = String(it.task_id || it.image_path || it.key || it.name || '');
        return {
          slotKey,
          name: it.name || it.slot_label || '未命名',
          slotLabel: it.slot_label || '',
          taskId: it.task_id || '',
          allPaths: imgs,
          reviewStatus: it.review_status || 'pending',
          reviewNote: it.review_note || '',
          isMissing: imgs.length === 0,
          isDuplicate: imgs.length >= 2 || Boolean(it.is_duplicate),
        };
      })
      .filter((s) => {
        if (filter === 'has_img') return !s.isMissing;
        if (filter === 'missing') return s.isMissing;
        if (filter === 'dup') return s.isDuplicate;
        if (filter === 'rework') return s.reviewStatus === 'rework' || Boolean(draftNotes[s.slotKey]?.trim());
        return true;
      });
  }, [items, filter, draftNotes]);

  const handleDeleteCurrentImage = async (slot: (typeof slots)[number], imgPath: string) => {
    if (!imgPath) return;
    const savedTop = scrollRef.current?.scrollTop ?? 0;
    try {
      const res = await api.aiReviewDeleteImage({
        project_name: projectName,
        stage,
        image_path: imgPath,
        task_id: slot.taskId,
        name: slot.name,
      });
      if (res.undo_token) setUndoStack((prev) => [...prev.slice(-15), res.undo_token]);
      setItems((prev) =>
        prev.map((it) => {
          if (Array.isArray(it.image_paths)) {
            return { ...it, image_paths: it.image_paths.filter((p: string) => p !== imgPath) };
          }
          if (it.image_path === imgPath) return { ...it, image_path: '', is_missing: true };
          return it;
        }),
      );
      requestAnimationFrame(() => {
        if (scrollRef.current) scrollRef.current.scrollTop = savedTop;
      });
      onChanged?.();
      pushToast('🗑️ 已无损删当前图（可撤销）', 'info', 1800);
    } catch (e: any) {
      pushToast(`删图失败: ${e.message}`, 'error');
    }
  };

  const handleDeleteSlot = async (slot: (typeof slots)[number]) => {
    if (!window.confirm(`确定删除整个占位「${slot.name}」吗？（其下图片将安全移入 已删除/，可撤销）`)) return;
    try {
      const res = await api.aiDeleteReviewSlot({
        project_name: projectName,
        stage,
        task_id: slot.taskId,
        image_paths: slot.allPaths,
        name: slot.name,
      });
      if (res.undo_token) setUndoStack((prev) => [...prev.slice(-15), res.undo_token]);
      await loadData(true);
      onChanged?.();
      pushToast('🗑️ 已删除整个占位（可撤销）', 'info', 1800);
    } catch (e: any) {
      pushToast(`删占位失败: ${e.message}`, 'error');
    }
  };

  const handleUndo = async () => {
    const token = undoStack[undoStack.length - 1];
    if (!token) return;
    try {
      await api.aiReviewRestoreImage(token);
      setUndoStack((prev) => prev.slice(0, -1));
      await loadData(true);
      onChanged?.();
      pushToast('↩️ 已恢复刚才删除的内容', 'success');
    } catch (e: any) {
      pushToast(`撤销失败: ${e.message}`, 'error');
    }
  };

  const handleKeepOnly = async (slot: (typeof slots)[number], keepPath: string) => {
    try {
      await api.aiReviewKeepOnly({
        project_name: projectName,
        stage,
        keep_path: keepPath,
        all_paths: slot.allPaths,
        task_id: slot.taskId,
        name: slot.name,
      });
      await loadData(true);
      onChanged?.();
      pushToast('⭐ 已仅保留此图，其余重复图已归档', 'success');
    } catch (e: any) {
      pushToast(`操作失败: ${e.message}`, 'error');
    }
  };

  const handleReworkImage = async (imgPath: string) => {
    try {
      await api.aiReviewReworkImage(projectName, stage, imgPath);
      await loadData(true);
      onChanged?.();
      pushToast('🔧 已移入「返修/」并重置待生成', 'success');
    } catch (e: any) {
      pushToast(`返修操作失败: ${e.message}`, 'error');
    }
  };

  const handleSaveSlotReview = async (slot: (typeof slots)[number], nextStatus?: string) => {
    const note = draftNotes[slot.slotKey] ?? slot.reviewNote;
    const st = nextStatus || (note.trim() ? 'rework' : slot.reviewStatus);
    try {
      await api.aiReviewUpdateItem({
        project_name: projectName,
        stage,
        image_path: slot.allPaths[0] || undefined,
        task_id: slot.taskId || undefined,
        review_status: st,
        review_note: note,
      });
      setItems((prev) =>
        prev.map((it) => {
          const match = (slot.taskId && it.task_id === slot.taskId) || (slot.allPaths[0] && it.image_path === slot.allPaths[0]);
          return match ? { ...it, review_status: st, review_note: note } : it;
        }),
      );
      onChanged?.();
      pushToast('💾 已保存审图状态', 'success', 1200);
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    }
  };

  const handleInsertAfter = async (afterSlot: (typeof slots)[number], beforeSlot?: (typeof slots)[number]) => {
    try {
      await api.aiAddReviewInsert({
        project_name: projectName,
        stage,
        after_key: afterSlot.slotKey,
        after_name: afterSlot.slotLabel || afterSlot.name,
        after_image_path: afterSlot.allPaths[0] || '',
        before_key: beforeSlot?.slotKey || '',
        before_name: beforeSlot?.slotLabel || beforeSlot?.name || '',
        before_image_path: beforeSlot?.allPaths[0] || '',
      });
      await loadData(true);
      onChanged?.();
      pushToast(`➕ 已在「${afterSlot.slotLabel || afterSlot.name}」后插入补插占位`, 'success');
    } catch (e: any) {
      pushToast(`补插失败: ${e.message}`, 'error');
    }
  };

  const handleCopyBrief = async () => {
    try {
      const r = await api.aiReviewBrief(projectName, stage);
      await navigator.clipboard.writeText(r.ai_rework_brief || '');
      pushToast(`📋 已复制返修指令（共 ${r.count} 项：返修 ${r.rework_count} · 补插 ${r.insert_count}）`, 'success');
    } catch (e: any) {
      pushToast(`复制指令失败: ${e.message}`, 'error');
    }
  };

  const handleAutoRework = async () => {
    const aiStage = stage === 'assets' ? 'rework_assets' : 'rework_keyframes';
    try {
      const res = await api.aiTriggerStage(aiStage, [projectName]);
      if (res.skipped_no_notes?.includes(projectName)) {
        pushToast('当前阶段没有填写任何返修备注或补插占位，已自动跳过', 'info');
      } else {
        pushToast(`🤖 已提交 AI 自动返修任务 (${aiStage})`, 'success');
      }
    } catch (e: any) {
      pushToast(`AI 返修失败: ${e.message}`, 'error');
    }
  };

  const gridColsClass =
    cols === 2 ? 'grid-cols-2' : cols === 3 ? 'grid-cols-3' : cols === 5 ? 'grid-cols-5' : 'grid-cols-4';

  return (
    <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-xs flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[95vw] h-[91vh] flex flex-col overflow-hidden shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-4 py-2.5 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex items-center gap-2">
            <span className="text-sm font-bold">🖼️ 看图与返修（1任务=1占位）· {projectName}</span>
            <div className="inline-flex rounded-lg bg-slate-100 dark:bg-slate-800 p-0.5">
              <button onClick={() => setStage('assets')} className={`px-2.5 py-1 rounded-md font-medium cursor-pointer ${stage === 'assets' ? 'bg-white dark:bg-slate-700 text-emerald-700 dark:text-emerald-300 shadow-xs' : 'text-slate-500'}`}>
                🟢 绿幕/资产库
              </button>
              <button onClick={() => setStage('keyframes')} className={`px-2.5 py-1 rounded-md font-medium cursor-pointer ${stage === 'keyframes' ? 'bg-white dark:bg-slate-700 text-blue-700 dark:text-blue-300 shadow-xs' : 'text-slate-500'}`}>
                🎬 剧情关键帧
              </button>
            </div>
          </div>

          <div className="flex items-center gap-1.5 flex-wrap">
            {([['all', '全部'], ['has_img', '有图'], ['rework', '需返修'], ['dup', '重复多图'], ['missing', '缺图']] as const).map(([k, l]) => (
              <button key={k} onClick={() => setFilter(k)} className={`px-2 py-1 rounded-md font-medium cursor-pointer ${filter === k ? 'bg-slate-900 text-white dark:bg-blue-600' : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300'}`}>
                {l}
              </button>
            ))}

            <div className="flex items-center gap-1 ml-1 text-slate-500">
              <span>列:</span>
              <input type="range" min={2} max={5} value={cols} onChange={(e) => setCols(Number(e.target.value))} className="w-16 accent-blue-600" />
              <span className="w-3 text-center font-semibold">{cols}</span>
            </div>

            <button onClick={handleCopyBrief} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-white font-semibold cursor-pointer">
              <Copy className="w-3.5 h-3.5" /> 复制返修指令
            </button>
            <button onClick={handleAutoRework} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-semibold cursor-pointer">
              <Bot className="w-3.5 h-3.5" /> AI 自动返修
            </button>

            {undoStack.length > 0 && (
              <button onClick={handleUndo} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-amber-100 hover:bg-amber-200 text-amber-800 font-medium cursor-pointer">
                <RotateCcw className="w-3.5 h-3.5" /> 撤销 ({undoStack.length})
              </button>
            )}
            <button onClick={() => loadData(true)} className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Project-level review note */}
        <div className="px-4 py-1.5 border-b border-slate-100 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 flex items-center gap-2 text-xs">
          <span className="font-semibold text-slate-600 dark:text-slate-300 shrink-0">大任务总备注:</span>
          <input value={projectNote} onChange={(e) => setProjectNote(e.target.value)} placeholder="整体服色/构图返修要求..." className="flex-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900" />
          <button
            onClick={async () => {
              await api.aiReviewProjectNote(projectName, projectNote);
              pushToast('💾 已保存大任务总备注', 'success', 1400);
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 text-white font-medium cursor-pointer"
          >
            <Save className="w-3.5 h-3.5" /> 保存
          </button>
        </div>

        {/* Active Insert Slots Strip */}
        {inserts.length > 0 && (
          <div className="px-4 py-2 border-b border-violet-200 dark:border-violet-900 bg-violet-50/50 dark:bg-violet-950/20 flex gap-2 overflow-x-auto text-xs">
            {inserts.map((ins) => (
              <div key={ins.insert_id} className="shrink-0 w-64 p-2 rounded-xl border border-violet-300 dark:border-violet-800 bg-white dark:bg-slate-900 space-y-1">
                <div className="flex items-center justify-between gap-1">
                  <span className="font-bold text-violet-700 dark:text-violet-300">➕ 补插 {ins.slot_name}</span>
                  <button
                    onClick={async () => {
                      const r = await api.aiDeleteReviewInsert(ins.insert_id, projectName);
                      if (r.undo_token) setUndoStack((p) => [...p.slice(-15), r.undo_token]);
                      await loadData(true);
                    }}
                    className="text-rose-500 hover:bg-rose-50 rounded p-0.5 cursor-pointer"
                  >
                    <Trash2 className="w-3 h-3" />
                  </button>
                </div>
                <input
                  value={insertNotes[ins.insert_id] ?? ''}
                  onChange={(e) => setInsertNotes((p) => ({ ...p, [ins.insert_id]: e.target.value }))}
                  onBlur={() => api.aiUpdateReviewInsert(ins.insert_id, { project_name: projectName, note: insertNotes[ins.insert_id] || '' })}
                  placeholder="填写补插镜头要求..."
                  className="w-full px-1.5 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-[11px]"
                />
              </div>
            ))}
          </div>
        )}

        {/* Slot Grid (1 task = 1 card!) */}
        <div ref={scrollRef} className="flex-1 overflow-y-auto p-4 bg-slate-50/70 dark:bg-slate-950">
          {loading && slots.length === 0 ? (
            <div className="h-full flex items-center justify-center text-slate-400 gap-2">
              <Loader2 className="w-6 h-6 animate-spin text-blue-500" />
              <span>正在加载占位...</span>
            </div>
          ) : slots.length === 0 ? (
            <div className="h-full flex items-center justify-center text-slate-400 text-sm">当前筛选下暂无占位</div>
          ) : (
            <div className={`grid ${gridColsClass} gap-3.5`}>
              {slots.map((slot, sIdx) => {
                const curIdx = Math.min(slideIdxMap[slot.slotKey] || 0, Math.max(0, slot.allPaths.length - 1));
                const curPath = slot.allPaths[curIdx] || '';
                const count = slot.allPaths.length;

                return (
                  <div
                    key={slot.slotKey}
                    className={`relative rounded-xl border bg-white dark:bg-slate-900 overflow-hidden flex flex-col shadow-xs ${
                      slot.reviewStatus === 'rework'
                        ? 'border-rose-300 dark:border-rose-800'
                        : slot.isDuplicate
                        ? 'border-amber-300 dark:border-amber-800'
                        : 'border-slate-200 dark:border-slate-800'
                    }`}
                  >
                    {/* Media Area: 1 full / 2 side-by-side / 3+ carousel */}
                    <div className="relative aspect-[4/3] bg-slate-100 dark:bg-slate-950 flex items-center justify-center overflow-hidden">
                      {count === 0 ? (
                        <div className="text-xs text-slate-400">⬜ 缺图占位</div>
                      ) : count === 2 ? (
                        <div className="w-full h-full grid grid-cols-2 gap-0.5 bg-slate-300 dark:bg-slate-700">
                          {slot.allPaths.map((p, pi) => (
                            <div key={p} className="relative bg-slate-900 flex items-center justify-center overflow-hidden">
                              <img
                                src={mediaThumbUrl(p, '', 420)}
                                alt=""
                                loading="lazy"
                                onClick={() => setLightbox({ paths: slot.allPaths, idx: pi, zoom: 1 })}
                                className="w-full h-full object-contain cursor-zoom-in"
                              />
                              <button
                                onClick={() => handleKeepOnly(slot, p)}
                                title="仅保留这张"
                                className="absolute bottom-1 left-1 px-1.5 py-0.5 rounded bg-amber-500/90 text-white text-[10px] font-bold cursor-pointer"
                              >
                                ⭐ 留{pi + 1}
                              </button>
                            </div>
                          ))}
                        </div>
                      ) : (
                        <>
                          <img
                            src={mediaThumbUrl(curPath, '', 640)}
                            alt={slot.name}
                            loading="lazy"
                            onClick={() => setLightbox({ paths: slot.allPaths, idx: curIdx, zoom: 1 })}
                            className="w-full h-full object-contain cursor-zoom-in"
                          />
                          {count >= 3 && (
                            <>
                              <button
                                onClick={() => setSlideIdxMap((m) => ({ ...m, [slot.slotKey]: (curIdx - 1 + count) % count }))}
                                className="absolute left-1 top-1/2 -translate-y-1/2 p-1 rounded-full bg-black/60 text-white cursor-pointer"
                              >
                                <ChevronLeft className="w-4 h-4" />
                              </button>
                              <button
                                onClick={() => setSlideIdxMap((m) => ({ ...m, [slot.slotKey]: (curIdx + 1) % count }))}
                                className="absolute right-1 top-1/2 -translate-y-1/2 p-1 rounded-full bg-black/60 text-white cursor-pointer"
                              >
                                <ChevronRight className="w-4 h-4" />
                              </button>
                              <span className="absolute bottom-1.5 left-1/2 -translate-x-1/2 px-2 py-0.5 rounded-full bg-black/70 text-white text-[10px]">
                                {curIdx + 1} / {count}
                              </span>
                            </>
                          )}
                          <button
                            onClick={() => setLightbox({ paths: slot.allPaths, idx: curIdx, zoom: 1 })}
                            className="absolute top-1.5 right-1.5 p-1 rounded bg-black/55 text-white cursor-pointer"
                          >
                            <ZoomIn className="w-3.5 h-3.5" />
                          </button>
                        </>
                      )}
                      {slot.isDuplicate && (
                        <span className="absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded bg-amber-500 text-white text-[10px] font-bold">
                          {count} 张图
                        </span>
                      )}
                    </div>

                    {/* Footer Controls */}
                    <div className="p-2.5 space-y-1.5 text-xs">
                      <div className="flex items-center justify-between gap-1">
                        <span className="font-bold truncate" title={slot.name}>#{slot.slotLabel || sIdx + 1} {slot.name}</span>
                        <span className={`text-[10px] px-1.5 py-0.5 rounded font-semibold shrink-0 ${slot.reviewStatus === 'approved' ? 'bg-emerald-100 text-emerald-700' : slot.reviewStatus === 'rework' ? 'bg-rose-100 text-rose-700' : 'bg-slate-100 text-slate-500 dark:bg-slate-800'}`}>
                          {slot.reviewStatus === 'approved' ? '通过' : slot.reviewStatus === 'rework' ? '需返修' : '待审'}
                        </span>
                      </div>

                      <input
                        value={draftNotes[slot.slotKey] ?? slot.reviewNote}
                        onChange={(e) => setDraftNotes((p) => ({ ...p, [slot.slotKey]: e.target.value }))}
                        onBlur={() => {
                          if ((draftNotes[slot.slotKey] ?? '') !== (slot.reviewNote ?? '')) handleSaveSlotReview(slot);
                        }}
                        placeholder="填写返修备注..."
                        className="w-full px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-[11px]"
                      />

                      <div className="flex items-center gap-1 flex-wrap">
                        <button onClick={() => handleSaveSlotReview(slot, 'approved')} className="px-2 py-1 rounded bg-emerald-50 hover:bg-emerald-100 text-emerald-700 font-medium inline-flex items-center gap-0.5 cursor-pointer">
                          <Check className="w-3 h-3" /> 通过
                        </button>
                        <button onClick={() => handleSaveSlotReview(slot, 'rework')} className="px-2 py-1 rounded bg-rose-50 hover:bg-rose-100 text-rose-700 font-medium inline-flex items-center gap-0.5 cursor-pointer">
                          <Wrench className="w-3 h-3" /> 返修
                        </button>
                        {count >= 2 && curPath && (
                          <button onClick={() => handleKeepOnly(slot, curPath)} title="仅保留当前图" className="px-1.5 py-1 rounded bg-amber-50 hover:bg-amber-100 text-amber-700 inline-flex items-center gap-0.5 cursor-pointer">
                            <Star className="w-3 h-3" /> 留当前
                          </button>
                        )}
                        {curPath && (
                          <>
                            <button onClick={() => handleReworkImage(curPath)} title="归档返修并重生成" className="px-1.5 py-1 rounded bg-sky-50 hover:bg-sky-100 text-sky-700 cursor-pointer">
                              <RotateCcw className="w-3 h-3" />
                            </button>
                            <button onClick={() => handleDeleteCurrentImage(slot, curPath)} title="仅删当前图" className="px-1.5 py-1 rounded bg-slate-100 hover:bg-rose-100 text-slate-600 hover:text-rose-600 cursor-pointer text-[10px]">
                              删图
                            </button>
                          </>
                        )}
                        <button onClick={() => handleDeleteSlot(slot)} title="删除整个占位" className="px-1.5 py-1 rounded bg-rose-50 hover:bg-rose-200 text-rose-700 cursor-pointer text-[10px] ml-auto">
                          删占位
                        </button>
                        <button
                          onClick={() => handleInsertAfter(slot, slots[sIdx + 1])}
                          title="在此卡后补插一个新镜头占位（如 04-加）"
                          className="px-1.5 py-1 rounded bg-violet-100 hover:bg-violet-200 text-violet-700 inline-flex items-center gap-0.5 cursor-pointer text-[10px] font-semibold"
                        >
                          <Plus className="w-3 h-3" /> 补插
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* HD Lightbox with Zoom Slider & Arrow Navigation */}
      {lightbox && (
        <div
          className="fixed inset-0 z-[60] bg-black/92 flex flex-col items-center justify-center p-4"
          onClick={() => setLightbox(null)}
        >
          <div className="w-full max-w-5xl flex items-center justify-between text-white text-xs mb-2" onClick={(e) => e.stopPropagation()}>
            <span>{lightbox.idx + 1} / {lightbox.paths.length} · 快捷键 ← / → 切换，Esc 关闭</span>
            <div className="flex items-center gap-2">
              <span>缩放 {Math.round(lightbox.zoom * 100)}%</span>
              <input
                type="range"
                min={0.5}
                max={3}
                step={0.1}
                value={lightbox.zoom}
                onChange={(e) => setLightbox({ ...lightbox, zoom: Number(e.target.value) })}
                className="w-28"
              />
              <button onClick={() => setLightbox(null)} className="p-1 hover:bg-white/10 rounded cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
          </div>
          <div className="flex-1 w-full flex items-center justify-center overflow-auto relative" onClick={(e) => e.stopPropagation()}>
            {lightbox.paths.length > 1 && (
              <button
                onClick={() => setLightbox((lb) => (lb ? { ...lb, idx: (lb.idx - 1 + lb.paths.length) % lb.paths.length } : null))}
                className="absolute left-2 p-2 rounded-full bg-white/15 hover:bg-white/30 text-white cursor-pointer"
              >
                <ChevronLeft className="w-6 h-6" />
              </button>
            )}
            <img
              src={mediaStreamUrl(lightbox.paths[lightbox.idx])}
              alt=""
              style={{ transform: `scale(${lightbox.zoom})`, transformOrigin: 'center center' }}
              className="max-h-[82vh] max-w-[88vw] object-contain transition-transform"
            />
            {lightbox.paths.length > 1 && (
              <button
                onClick={() => setLightbox((lb) => (lb ? { ...lb, idx: (lb.idx + 1) % lb.paths.length } : null))}
                className="absolute right-2 p-2 rounded-full bg-white/15 hover:bg-white/30 text-white cursor-pointer"
              >
                <ChevronRight className="w-6 h-6" />
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
