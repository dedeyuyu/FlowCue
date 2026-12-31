import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Copy,
  Dices,
  FileSpreadsheet,
  FolderInput,
  PackageCheck,
  Plus,
  RefreshCw,
  Rocket,
  Save,
  Send,
  Trash2,
  X,
} from 'lucide-react';
import { api, mediaStreamUrl, mediaThumbUrl } from '../lib/api';
import type { BatchOverview, BatchProjectItem } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

export const BatchGenPage: React.FC = () => {
  const { pushToast } = useAppStore();

  const [overview, setOverview] = useState<BatchOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [activeId, setActiveId] = useState('');
  const [draft, setDraft] = useState<BatchProjectItem | null>(null);
  const [saving, setSaving] = useState(false);

  // Batch generation config
  const [model, setModel] = useState('veo_3_1_lite_low_priority');
  const [aspectRatio, setAspectRatio] = useState('9:16');
  const [resolution, setResolution] = useState('720p');
  const [maxPts, setMaxPts] = useState(50);
  const [skipCompleted, setSkipCompleted] = useState(true);

  // Modals
  const [planModal, setPlanModal] = useState<any>(null);
  const [relocateModal, setRelocateModal] = useState<any>(null);
  const [pasteModal, setPasteModal] = useState(false);
  const [pasteText, setPasteText] = useState('');
  const [pasteHtml, setPasteHtml] = useState('');
  const [selectedTplId, setSelectedTplId] = useState('');
  const [selectedCategory, setSelectedCategory] = useState('');
  const [zoomImg, setZoomImg] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const ov = await api.batchOverview();
      setOverview(ov);
      if (ov.default_model) setModel(ov.default_model);
      if (ov.default_resolution) setResolution(ov.default_resolution);
      setActiveId((prev) => {
        if (prev && ov.projects.some((p) => p.id === prev)) return prev;
        return ov.projects[0]?.id || '';
      });
    } catch (e: any) {
      pushToast(`加载批量生成项目失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    load();
  }, [load]);

  const activeProject = useMemo(
    () => (overview?.projects || []).find((p) => p.id === activeId) || null,
    [overview, activeId],
  );

  useEffect(() => {
    setDraft(activeProject ? JSON.parse(JSON.stringify(activeProject)) : null);
  }, [activeProject]);

  const handleCreate = async () => {
    const name = window.prompt('请输入新批量生成项目名称:', `批量任务_${new Date().toISOString().slice(5, 10)}`);
    if (!name?.trim()) return;
    try {
      const res = await api.batchCreateProject(name.trim());
      pushToast(`已创建批量项目「${res.project.name}」`, 'success');
      setActiveId(res.project.id);
      await load();
    } catch (e: any) {
      pushToast(`创建失败: ${e.message}`, 'error');
    }
  };

  const handleImportFolder = async () => {
    const picked = await window.flowcueNative?.pickFolder?.({ title: '选择包含首帧图片的文件夹' });
    const dir = picked?.[0] || window.prompt('输入图片文件夹路径:') || '';
    if (!dir.trim()) return;
    try {
      const r = await api.batchImportFolder(dir.trim());
      pushToast(`📁 已导入 ${r.image_count} 张图片创建「${r.project.name}」`, 'success');
      setActiveId(r.project.id);
      await load();
    } catch (e: any) {
      pushToast(`导入失败: ${e.message}`, 'error');
    }
  };

  const handlePlanBatches = async (pushOnline = false) => {
    if (!draft) return pushToast('请先选择批量项目', 'warn');
    try {
      const r = await api.batchPlanBatches({
        project_id: draft.id,
        max_batch_points: maxPts,
        model,
        aspect_ratio: aspectRatio,
        resolution,
        skip_completed: skipCompleted,
        push_to_online: pushOnline,
      });
      setPlanModal(r);
      if (pushOnline) pushToast(`已向 ${r.pushed_count} 个在线 Flow 窗口推送批次`, 'success');
    } catch (e: any) {
      pushToast(`分批计算失败: ${e.message}`, 'error');
    }
  };

  const handleRelocateScan = async () => {
    try {
      const r = await api.batchRelocateScan();
      setRelocateModal(r);
    } catch (e: any) {
      pushToast(`扫描归位失败: ${e.message}`, 'error');
    }
  };

  const handleApplyPreset = async (mode: 'overall' | 'random_category') => {
    if (!draft) return;
    try {
      const r = await api.batchApplyPresets({
        project_id: draft.id,
        mode,
        template_id: selectedTplId,
        category: selectedCategory,
      });
      setDraft(r.project);
      pushToast(mode === 'random_category' ? '🎲 已按分类随机发放预设！' : '已应用整体预设！', 'success');
      await load();
    } catch (e: any) {
      pushToast(`应用预设失败: ${e.message}`, 'error');
    }
  };

  const handleSave = async () => {
    if (!draft) return;
    setSaving(true);
    try {
      await api.batchUpdateProject(draft.id, draft);
      pushToast('已保存批量项目（单任务锁已启用）', 'success');
      await load();
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const templates = overview?.batch_templates || [];
  const categories = overview?.batch_categories || [];
  const voices = overview?.voices || [];

  return (
    <div className="h-full flex flex-col overflow-hidden bg-slate-50 dark:bg-slate-950 text-xs">
      {/* Toolbar */}
      <div className="shrink-0 px-3 py-2 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 space-y-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <Rocket className="w-4 h-4 text-blue-600" />
          <h1 className="text-sm font-bold mr-1">批量生成</h1>
          <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300 text-[10px] font-medium">
            🔒 换行单任务锁
          </span>
          <button onClick={handleCreate} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-900 dark:bg-blue-600 text-white font-medium cursor-pointer">
            <Plus className="w-3.5 h-3.5" /> 新建项目
          </button>
          <button onClick={handleImportFolder} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            <FolderInput className="w-3.5 h-3.5 text-amber-500" /> 导入文件夹建项目
          </button>
          <button onClick={() => setPasteModal(true)} disabled={!draft} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer disabled:opacity-40">
            <FileSpreadsheet className="w-3.5 h-3.5 text-violet-500" /> 多行表格粘贴
          </button>
          <button onClick={() => handlePlanBatches(false)} disabled={!draft} className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-indigo-600 text-white font-semibold cursor-pointer disabled:opacity-40">
            <Send className="w-3.5 h-3.5" /> 一键多开分配生成
          </button>
          <button onClick={handleRelocateScan} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-50 text-emerald-700 border border-emerald-200 dark:bg-emerald-950/50 dark:text-emerald-300 cursor-pointer">
            <PackageCheck className="w-3.5 h-3.5" /> 视频归位
          </button>
          <button onClick={load} disabled={loading} className="ml-auto p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="模型" className="w-44 px-2 py-1 rounded border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700" />
          <select value={aspectRatio} onChange={(e) => setAspectRatio(e.target.value)} className="px-2 py-1 rounded border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700">
            <option value="9:16">9:16 竖屏</option>
            <option value="16:9">16:9 横屏</option>
          </select>
          <select value={resolution} onChange={(e) => setResolution(e.target.value)} className="px-2 py-1 rounded border bg-slate-50 dark:bg-slate-800 border-slate-200 dark:border-slate-700">
            <option value="720p">720P</option>
            <option value="360p">360P</option>
          </select>
          <label className="inline-flex items-center gap-1">
            单批积分上限:
            <input type="number" min={10} max={500} value={maxPts} onChange={(e) => setMaxPts(Number(e.target.value) || 50)} className="w-14 px-1 py-0.5 rounded border text-center bg-slate-50 dark:bg-slate-800" />
          </label>
          <label className="inline-flex items-center gap-1 cursor-pointer">
            <input type="checkbox" checked={skipCompleted} onChange={(e) => setSkipCompleted(e.target.checked)} className="accent-emerald-600" />
            跳过已完成
          </label>

          {draft && (
            <div className="ml-auto flex items-center gap-1.5">
              <select value={selectedTplId} onChange={(e) => setSelectedTplId(e.target.value)} className="px-2 py-1 rounded border bg-slate-50 dark:bg-slate-800 max-w-36">
                <option value="">（选整体预设）</option>
                {templates.map((t: any) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
              <button onClick={() => handleApplyPreset('overall')} disabled={!selectedTplId} className="px-2 py-1 rounded bg-slate-800 text-white cursor-pointer disabled:opacity-40">
                整体应用
              </button>
              <select value={selectedCategory} onChange={(e) => setSelectedCategory(e.target.value)} className="px-2 py-1 rounded border bg-slate-50 dark:bg-slate-800 max-w-28">
                <option value="">全部分类</option>
                {categories.map((c: string) => <option key={c} value={c}>{c}</option>)}
              </select>
              <button onClick={() => handleApplyPreset('random_category')} className="inline-flex items-center gap-1 px-2 py-1 rounded bg-violet-600 text-white cursor-pointer">
                <Dices className="w-3 h-3" /> 随机发放
              </button>
            </div>
          )}
        </div>
      </div>

      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Left project list */}
        <div className="w-60 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 overflow-y-auto p-2 space-y-1">
          {(overview?.projects || []).map((p) => (
            <div
              key={p.id}
              onClick={() => setActiveId(p.id)}
              className={`p-2 rounded-lg border cursor-pointer flex items-center justify-between gap-1.5 ${p.id === activeId ? 'bg-blue-50 border-blue-300 dark:bg-blue-950/60 dark:border-blue-700' : 'border-transparent hover:bg-slate-100 dark:hover:bg-slate-800'}`}
            >
              <div className="min-w-0 flex-1">
                <div className="font-semibold truncate">{p.name}</div>
                <div className="text-[10px] text-slate-400">{(p.images || []).length} 张</div>
              </div>
              <button
                onClick={async (e) => {
                  e.stopPropagation();
                  if (!window.confirm('确认删除？')) return;
                  await api.batchDeleteProject(p.id);
                  await load();
                }}
                className="p-1 text-slate-400 hover:text-rose-600 cursor-pointer"
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </div>
          ))}
        </div>

        {/* Right item editor */}
        <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
          {draft ? (
            <>
              <div className="shrink-0 px-4 py-2 bg-white/80 dark:bg-slate-900/80 border-b border-slate-200 dark:border-slate-800 flex items-center gap-2">
                <span className="font-bold text-sm">{draft.name}</span>
                <button
                  onClick={async () => {
                    const picked = await window.flowcueNative?.pickFiles?.({
                      title: '添加首帧参考图',
                      multi: true,
                      filters: [{ name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'webp'] }],
                    });
                    if (!picked?.length) return;
                    setDraft({
                      ...draft,
                      images: [
                        ...(draft.images || []),
                        ...picked.map((p) => ({ path: p, prompt: '', duration: draft.duration || 4, model, single_prompt: true })),
                      ],
                    });
                  }}
                  className="ml-auto inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border cursor-pointer"
                >
                  <Plus className="w-3.5 h-3.5" /> 添加图片
                </button>
                <button onClick={handleSave} disabled={saving} className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-blue-600 text-white font-semibold cursor-pointer">
                  <Save className="w-3.5 h-3.5" /> {saving ? '保存中...' : '保存项目'}
                </button>
              </div>
              <div className="flex-1 overflow-y-auto p-3 space-y-2">
                {(draft.images || []).map((img: any, idx: number) => (
                  <div key={`${img.path}-${idx}`} className="p-2.5 rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex gap-3">
                    <img
                      src={mediaThumbUrl(img.path, undefined, 220)}
                      alt=""
                      onClick={() => setZoomImg(img.path)}
                      className="w-20 h-28 rounded-lg object-cover shrink-0 bg-slate-100 dark:bg-slate-800 cursor-zoom-in"
                    />
                    <div className="flex-1 min-w-0 space-y-1.5">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-bold truncate">#{idx + 1} · {String(img.path || '').split(/[\\/]/).pop()}</span>
                        <input
                          type="number"
                          min={3}
                          max={15}
                          value={img.duration || 4}
                          onChange={(e) => {
                            const nxt = [...draft.images];
                            nxt[idx] = { ...img, duration: Number(e.target.value) || 4 };
                            setDraft({ ...draft, images: nxt });
                          }}
                          className="w-12 px-1 py-0.5 rounded border text-center bg-slate-50 dark:bg-slate-800"
                        />
                        <span className="text-slate-400">s</span>
                        {voices.length > 0 && (
                          <select
                            value={img.voice || ''}
                            onChange={(e) => {
                              const nxt = [...draft.images];
                              nxt[idx] = { ...img, voice: e.target.value };
                              setDraft({ ...draft, images: nxt });
                            }}
                            className="px-1.5 py-0.5 rounded border bg-slate-50 dark:bg-slate-800 max-w-32"
                          >
                            <option value="">默认语音</option>
                            {voices.map((v: any) => {
                              const vn = typeof v === 'string' ? v : v.name;
                              return <option key={vn} value={vn}>{vn}</option>;
                            })}
                          </select>
                        )}
                        <button
                          onClick={async () => {
                            await navigator.clipboard.writeText(JSON.stringify({ ...img, single_prompt: true }, null, 2));
                            pushToast('已复制单行 JSON', 'success', 1200);
                          }}
                          className="ml-auto inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border cursor-pointer"
                        >
                          <Copy className="w-3 h-3" /> JSON
                        </button>
                        <button onClick={() => setDraft({ ...draft, images: draft.images.filter((_, i) => i !== idx) })} className="text-rose-500 p-0.5 cursor-pointer">
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                      <textarea
                        rows={3}
                        value={img.prompt || ''}
                        onChange={(e) => {
                          const nxt = [...draft.images];
                          nxt[idx] = { ...img, prompt: e.target.value, single_prompt: true };
                          setDraft({ ...draft, images: nxt });
                        }}
                        placeholder="输入完整描述词（多行换行始终视为单个任务）..."
                        className="w-full p-2 rounded-lg border bg-slate-50 dark:bg-slate-950 border-slate-200 dark:border-slate-700"
                      />
                    </div>
                  </div>
                ))}
              </div>
            </>
          ) : (
            <div className="flex-1 flex items-center justify-center text-slate-400">请选择或新建批量生成项目</div>
          )}
        </div>
      </div>

      {/* Plan Batches Modal */}
      {planModal && (
        <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={() => setPlanModal(null)}>
          <div className="bg-white dark:bg-slate-900 rounded-2xl border w-full max-w-3xl max-h-[84vh] flex flex-col overflow-hidden" onClick={(e) => e.stopPropagation()}>
            <div className="px-4 py-3 border-b flex items-center justify-between font-bold text-sm">
              <span>📦 背包分批分配结果（共 {planModal.total_tasks} 任务 / {planModal.batch_count} 批 · 跳过已完成 {planModal.skipped_completed}）</span>
              <button onClick={() => setPlanModal(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div className="flex-1 overflow-y-auto p-4 space-y-2">
              {(planModal.batches || []).map((b: any) => (
                <div key={b.batch_id} className="p-3 rounded-xl border bg-slate-50 dark:bg-slate-950 flex items-center justify-between gap-2">
                  <div>
                    <div className="font-bold">第 {b.batch_index} 批 · {b.task_count} 条 · {b.total_points} 分</div>
                    <div className="text-[11px] text-slate-400 truncate max-w-md">{(b.tasks || []).map((t: any) => t.image_name).join(', ')}</div>
                  </div>
                  <button
                    onClick={async () => {
                      await navigator.clipboard.writeText(JSON.stringify(b.tasks, null, 2));
                      pushToast(`已复制第 ${b.batch_index} 批 JSON`, 'success');
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-800 text-white cursor-pointer"
                  ><Copy className="w-3 h-3" /> 复制本批 JSON</button>
                </div>
              ))}
            </div>
            <div className="px-4 py-3 border-t flex justify-between">
              <button
                onClick={async () => {
                  await navigator.clipboard.writeText(JSON.stringify(planModal.all_tasks_json || [], null, 2));
                  pushToast('已导出全部 JSON 至剪贴板', 'success');
                }}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border cursor-pointer"
              ><Copy className="w-3.5 h-3.5" /> 导出全部 JSON</button>
              <button onClick={() => handlePlanBatches(true)} className="inline-flex items-center gap-1 px-4 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer">
                <Send className="w-3.5 h-3.5" /> 推送至在线 Flow 浏览器
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Relocate Modal */}
      {relocateModal && (
        <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={() => setRelocateModal(null)}>
          <div className="bg-white dark:bg-slate-900 rounded-2xl border w-full max-w-2xl p-4 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between font-bold text-sm">
              <span>📦 批量生成视频归位</span>
              <button onClick={() => setRelocateModal(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div className="text-slate-600 dark:text-slate-300">
              总条目 {relocateModal.total_items} · 已归位 {relocateModal.already_count} · <strong>待归位 {relocateModal.pending_count}</strong> · 缺失 {relocateModal.missing_count}
            </div>
            <div className="max-h-56 overflow-y-auto border rounded-lg divide-y">
              {(relocateModal.projects_reports || []).map((pr: any) => (
                <div key={pr.project_id} className="px-3 py-2 flex items-center justify-between">
                  <span className="font-medium truncate">{pr.project_name}</span>
                  <span className="text-[11px] text-emerald-600">待移 {pr.pending_count} / 已归 {pr.already_count}</span>
                </div>
              ))}
            </div>
            <div className="flex justify-end gap-2">
              <button onClick={() => setRelocateModal(null)} className="px-3 py-1.5 rounded-lg border cursor-pointer">关闭</button>
              <button
                onClick={async () => {
                  const r = await api.batchRelocateExecute();
                  pushToast(`✅ 归位完成：移动 ${r.moved_count} 条，跳过 ${r.skipped_count} 条`, 'success');
                  setRelocateModal(null);
                }}
                className="px-4 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer"
              >立即执行归位</button>
            </div>
          </div>
        </div>
      )}

      {/* Paste Table Modal */}
      {pasteModal && (
        <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={() => setPasteModal(false)}>
          <div className="bg-white dark:bg-slate-900 rounded-2xl border w-full max-w-xl p-4 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between font-bold text-sm">
              <span>📋 多行表格粘贴导入（图片路径 TAB 提示词 TAB 时长）</span>
              <button onClick={() => setPasteModal(false)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <textarea
              rows={8}
              value={pasteText}
              onPaste={(e) => setPasteHtml(e.clipboardData.getData('text/html') || '')}
              onChange={(e) => setPasteText(e.target.value)}
              placeholder="D:\img1.png	多行提示词...	6"
              className="w-full p-2.5 rounded-xl border bg-slate-50 dark:bg-slate-950 font-mono"
            />
            <div className="flex justify-end gap-2">
              <button onClick={() => setPasteModal(false)} className="px-3 py-1.5 rounded border cursor-pointer">取消</button>
              <button
                onClick={async () => {
                  const r = await api.batchParseTable(pasteText, pasteHtml);
                  if (draft && r.items?.length) {
                    setDraft({ ...draft, images: [...(draft.images || []), ...r.items] });
                    pushToast(`已追加 ${r.items.length} 条任务（记得点保存项目）`, 'success');
                  }
                  setPasteModal(false);
                  setPasteText('');
                  setPasteHtml('');
                }}
                className="px-4 py-1.5 rounded bg-violet-600 text-white font-semibold cursor-pointer"
              >解析并追加</button>
            </div>
          </div>
        </div>
      )}

      {zoomImg && (
        <div className="fixed inset-0 z-[70] bg-black/90 flex items-center justify-center p-6" onClick={() => setZoomImg(null)}>
          <img src={mediaStreamUrl(zoomImg)} alt="" className="max-w-[90vw] max-h-[86vh] object-contain rounded-xl" />
        </div>
      )}
    </div>
  );
};
