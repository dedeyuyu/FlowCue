import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Archive,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  FolderOpen,
  LayoutGrid,
  Pin,
  Plus,
  RefreshCw,
  Save,
  Search,
  Sparkles,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { api, mediaStreamUrl, mediaThumbUrl } from '../lib/api';
import type { AtlasCard, AtlasCategory, AtlasOverview } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

const ALL_STAGES = [
  { id: 'script', label: '剧本' },
  { id: 'assets', label: '资产' },
  { id: 'keyframes', label: '关键帧' },
  { id: 'video_prompt', label: '视频提示词' },
  { id: 'review', label: '审片' },
  { id: 'duet_reaction', label: '合拍反应' },
  { id: 'duet_layout', label: '合拍排版' },
  { id: 'duet_cards', label: '合拍卡片' },
];

const VIDEO_EXTS = ['.mp4', '.mov', '.mkv', '.webm', '.avi'];

function normCategory(raw: AtlasCategory | string): AtlasCategory {
  if (typeof raw === 'string') return { id: raw, name: raw, icon: '📌' };
  return {
    id: String(raw?.id || raw?.name || ''),
    name: String(raw?.name || raw?.id || '未命名板块'),
    icon: raw?.icon || '📌',
    group: raw?.group || '',
    description: raw?.description || '',
  };
}

export const CreativeAtlasPage: React.FC = () => {
  const { pushToast, lastMcpEvent } = useAppStore();

  const [overview, setOverview] = useState<AtlasOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [domain, setDomain] = useState<'all' | 'story' | 'duet'>('all');
  const [stageFilter, setStageFilter] = useState('');
  const [category, setCategory] = useState('');
  const [onlyPinned, setOnlyPinned] = useState(false);
  const [query, setQuery] = useState('');
  const [viewMode, setViewMode] = useState<'grid' | 'poster'>('grid');

  // Sticky CLI recipe basket
  const [basket, setBasket] = useState<AtlasCard[]>([]);

  // Card editor
  const [editingCard, setEditingCard] = useState<AtlasCard | null>(null);
  const [attachMedia, setAttachMedia] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [slideIdx, setSlideIdx] = useState<number | null>(null);

  // Add category modal
  const [newCatOpen, setNewCatOpen] = useState(false);
  const [newCatName, setNewCatName] = useState('');
  const [newCatIcon, setNewCatIcon] = useState('📌');

  // AI Distill modal
  const [distillOpen, setDistillOpen] = useState(false);
  const [distillText, setDistillText] = useState('');
  const [distillTitle, setDistillTitle] = useState('');
  const [distillCat, setDistillCat] = useState('auto');
  const [distillRefUrl, setDistillRefUrl] = useState('');
  const [distillMedia, setDistillMedia] = useState<string[]>([]);

  const categories = useMemo(
    () => (overview?.categories || []).map(normCategory).filter((c) => Boolean(c.id)),
    [overview?.categories],
  );
  const catLabelMap = useMemo(() => new Map(categories.map((c) => [c.id, c])), [categories]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const ov = await api.atlasOverview('', '', domain === 'all' ? '' : domain, stageFilter);
      setOverview(ov);
    } catch (e: any) {
      pushToast(`加载创作图鉴失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [domain, stageFilter, pushToast]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (lastMcpEvent && (lastMcpEvent.event === 'atlas_changed' || lastMcpEvent.event === 'refresh_all')) {
      load();
    }
  }, [lastMcpEvent, load]);

  const visibleCategories = useMemo(() => {
    if (domain === 'all') return categories;
    return categories.filter((c) => (domain === 'duet' ? c.group === 'duet' : c.group !== 'duet'));
  }, [categories, domain]);

  const filteredCards = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (overview?.cards || []).filter((c) => {
      if (category && c.category !== category) return false;
      if (onlyPinned && !c.pinned) return false;
      if (!q) return true;
      const hay = `${c.title} ${c.summary} ${c.category} ${c.cli_alias || ''} ${(c.tags || []).join(' ')} ${c.prompt_blueprint || ''} ${c.core_principles || ''}`.toLowerCase();
      return hay.includes(q);
    });
  }, [overview, category, onlyPinned, query]);

  const toggleBasket = (e: React.MouseEvent, card: AtlasCard) => {
    e.stopPropagation();
    setBasket((prev) => (prev.some((x) => x.id === card.id) ? prev.filter((x) => x.id !== card.id) : [...prev, card]));
  };

  const copyBasketRecipe = async () => {
    const recipe = basket.map((c) => (c.cli_alias ? `#${c.cli_alias}` : `#${c.id}`)).join(' ');
    await navigator.clipboard.writeText(recipe);
    pushToast(`已复制 CLI 配方篮：${recipe}`, 'success');
  };

  const handleOpenCard = async (card: AtlasCard) => {
    setAttachMedia([]);
    setSlideIdx(null);
    try {
      const res = await api.atlasGetCard(card.id);
      const loaded = res.card;
      setEditingCard({
        ...loaded,
        core_principles: Array.isArray(loaded.core_principles)
          ? (loaded.core_principles as any[]).join('\n')
          : String(loaded.core_principles || ''),
        pitfalls: Array.isArray(loaded.pitfalls) ? loaded.pitfalls : [],
        target_stages: Array.isArray(loaded.target_stages) ? loaded.target_stages : [],
      });
    } catch {
      setEditingCard({
        ...card,
        core_principles: Array.isArray(card.core_principles)
          ? (card.core_principles as any[]).join('\n')
          : String(card.core_principles || ''),
      });
    }
  };

  const handleNewCard = () => {
    setAttachMedia([]);
    setSlideIdx(null);
    setEditingCard({
      id: '',
      title: '',
      category: category || visibleCategories[0]?.id || '',
      tags: [],
      target_stages: domain === 'duet' ? ['duet_reaction'] : ['script', 'keyframes'],
      summary: '',
      core_principles: '',
      prompt_blueprint: '',
      pitfalls: [],
      cli_alias: '',
      source_url: '',
      pinned: false,
    });
  };

  const handleSaveCard = async () => {
    if (!editingCard || !editingCard.title.trim()) return pushToast('图鉴卡片标题不能为空', 'warn');
    setSaving(true);
    try {
      await api.atlasSaveCard(editingCard, attachMedia);
      pushToast(`已保存图鉴卡片「${editingCard.title}」`, 'success');
      setEditingCard(null);
      setAttachMedia([]);
      await load();
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteCard = async (cardId: string) => {
    if (!window.confirm('确认删除这张创作图鉴卡片？')) return;
    try {
      await api.atlasDeleteCard(cardId);
      pushToast('图鉴卡片已删除', 'info');
      setEditingCard(null);
      setBasket((prev) => prev.filter((x) => x.id !== cardId));
      await load();
    } catch (e: any) {
      pushToast(`删除失败: ${e.message}`, 'error');
    }
  };

  const handlePickRoot = async () => {
    const picked = window.flowcueNative?.pickFolder
      ? await window.flowcueNative.pickFolder({ title: '选择创作图鉴根目录', defaultPath: overview?.root_dir })
      : [];
    const dir = picked?.[0] || window.prompt('请输入创作图鉴目录:', overview?.root_dir || '') || '';
    if (!dir.trim()) return;
    try {
      await api.atlasSetRoot(dir.trim());
      pushToast('创作图鉴目录已切换', 'success');
      await load();
    } catch (e: any) {
      pushToast(`切换失败: ${e.message}`, 'error');
    }
  };

  const handleExportZip = async () => {
    const dest = window.prompt('请输入导出的 ZIP 完整路径:', `${overview?.root_dir || ''}\\atlas_backup.zip`) || '';
    if (!dest.trim()) return;
    try {
      const ids = basket.length > 0 ? basket.map((c) => c.id) : null;
      const r = await api.atlasExportZip(dest.trim(), ids);
      pushToast(`📦 已导出图鉴备份至 ${r.zip_path}`, 'success');
    } catch (e: any) {
      pushToast(`导出 ZIP 失败: ${e.message}`, 'error');
    }
  };

  const handleImportZip = async () => {
    const files = await window.flowcueNative?.pickFiles?.({
      title: '选择图鉴 ZIP 备份文件',
      filters: [{ name: 'ZIP', extensions: ['zip'] }],
    });
    if (!files?.[0]) return;
    try {
      const r = await api.atlasImportZip(files[0]);
      pushToast(`📥 已成功导入 ${r.imported_count} 张图鉴卡`, 'success');
      await load();
    } catch (e: any) {
      pushToast(`导入 ZIP 失败: ${e.message}`, 'error');
    }
  };

  const handleAddCategory = async () => {
    if (!newCatName.trim()) return;
    try {
      await api.atlasAddCategory({ name: newCatName.trim(), icon: newCatIcon.trim() || '📌' });
      pushToast(`已新增板块「${newCatName.trim()}」`, 'success');
      setNewCatOpen(false);
      setNewCatName('');
      await load();
    } catch (e: any) {
      pushToast(`新增分类失败: ${e.message}`, 'error');
    }
  };

  const handleDistillSubmit = async () => {
    if (!distillText.trim() && !distillRefUrl.trim() && distillMedia.length === 0) {
      return pushToast('请至少输入参考笔记、链接或选择本地媒体附件', 'warn');
    }
    try {
      await api.atlasAiDistill({
        category: distillCat || 'auto',
        title_hint: distillTitle.trim(),
        ref_url: distillRefUrl.trim(),
        notes: distillText.trim(),
        media_paths: distillMedia,
      });
      pushToast('已提交 AI 图鉴提炼任务至全局队列', 'success');
      setDistillOpen(false);
      setDistillText('');
      setDistillTitle('');
      setDistillRefUrl('');
      setDistillMedia([]);
    } catch (e: any) {
      pushToast(`提交失败: ${e.message}`, 'error');
    }
  };

  const editingMediaList = editingCard?.media_abs_paths || [];

  return (
    <div className="h-full flex flex-col overflow-hidden bg-slate-50 dark:bg-slate-950">
      {/* Toolbar */}
      <div className="shrink-0 px-3 py-2 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-1.5 text-xs">
        <div className="flex items-center gap-1.5 mr-1">
          <BookOpen className="w-4 h-4 text-amber-600" />
          <h1 className="text-sm font-bold">创作图鉴</h1>
          <span className="px-1.5 py-0.5 rounded-full bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300 text-[11px]">
            {filteredCards.length}/{overview?.cards.length || 0}
          </span>
        </div>

        {/* Domain Tabs */}
        <div className="inline-flex rounded-lg bg-slate-100 dark:bg-slate-800 p-0.5">
          {([['all', '全部'], ['story', '故事 8 板块'], ['duet', '合拍 4 板块']] as const).map(([id, label]) => (
            <button
              key={id}
              onClick={() => { setDomain(id); setCategory(''); }}
              className={`px-2 py-1 rounded font-semibold cursor-pointer ${domain === id ? 'bg-amber-500 text-white' : 'text-slate-500'}`}
            >
              {label}
            </button>
          ))}
        </div>

        <select value={stageFilter} onChange={(e) => setStageFilter(e.target.value)} className="px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
          <option value="">全部阶段</option>
          {ALL_STAGES.map((st) => <option key={st.id} value={st.id}>{st.label}</option>)}
        </select>

        <div className="relative flex-1 min-w-[160px] max-w-xs">
          <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2 top-2" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索标题、#别名、标签..." className="w-full pl-7 pr-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
        </div>

        <button onClick={handleNewCard} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-900 dark:bg-blue-600 text-white font-medium cursor-pointer">
          <Plus className="w-3.5 h-3.5" /> 新建
        </button>
        <button onClick={() => setDistillOpen(true)} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-violet-600 text-white font-medium cursor-pointer">
          <Sparkles className="w-3.5 h-3.5" /> AI 提炼
        </button>
        <button onClick={handleExportZip} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer" title="导出 ZIP 备份">
          <Download className="w-3.5 h-3.5" /> 导出ZIP
        </button>
        <button onClick={handleImportZip} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer" title="导入 ZIP">
          <Upload className="w-3.5 h-3.5" /> 导入ZIP
        </button>
        <button onClick={() => setViewMode((m) => (m === 'grid' ? 'poster' : 'grid'))} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer" title="切换网格/海报墙">
          <LayoutGrid className="w-3.5 h-3.5" /> {viewMode === 'grid' ? '网格' : '海报墙'}
        </button>
        <button onClick={handlePickRoot} className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer" title={overview?.root_dir || ''}>
          <FolderOpen className="w-3.5 h-3.5 text-amber-500" />
        </button>
        <button onClick={load} disabled={loading} className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      {/* Sticky CLI Recipe Basket Bar */}
      {basket.length > 0 && (
        <div className="shrink-0 px-4 py-1.5 bg-amber-50 dark:bg-amber-950/50 border-b border-amber-200 dark:border-amber-900 flex flex-wrap items-center gap-1.5 text-xs">
          <span className="font-bold text-amber-800 dark:text-amber-200">🧺 CLI 配方篮 ({basket.length}):</span>
          {basket.map((b) => (
            <span key={b.id} className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-white dark:bg-slate-900 border border-amber-300 dark:border-amber-800 font-mono text-[11px]">
              #{b.cli_alias || b.id}
              <button onClick={() => setBasket((prev) => prev.filter((x) => x.id !== b.id))} className="text-slate-400 hover:text-rose-500 cursor-pointer"><X className="w-3 h-3" /></button>
            </span>
          ))}
          <button onClick={copyBasketRecipe} className="ml-auto inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-600 text-white font-semibold cursor-pointer">
            <Copy className="w-3 h-3" /> 复制配方
          </button>
          <button onClick={() => setBasket([])} className="text-slate-500 hover:underline cursor-pointer">清空</button>
        </div>
      )}

      {/* Body */}
      <div className="flex-1 min-h-0 flex overflow-hidden">
        {/* Category sidebar */}
        <div className="w-56 shrink-0 border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 overflow-y-auto p-2 space-y-1 text-xs">
          <button onClick={() => { setCategory(''); setOnlyPinned(false); }} className={`w-full text-left px-2.5 py-1.5 rounded-lg cursor-pointer ${!category && !onlyPinned ? 'bg-slate-900 text-white dark:bg-blue-600 font-semibold' : 'hover:bg-slate-100 dark:hover:bg-slate-800'}`}>
            📚 全部分类 ({overview?.cards.length || 0})
          </button>
          <button onClick={() => { setCategory(''); setOnlyPinned(true); }} className={`w-full text-left px-2.5 py-1.5 rounded-lg cursor-pointer ${onlyPinned ? 'bg-amber-500 text-white font-semibold' : 'hover:bg-slate-100 dark:hover:bg-slate-800'}`}>
            📌 置顶精选 ({(overview?.cards || []).filter((c) => c.pinned).length})
          </button>
          <div className="pt-2 pb-1 px-2 flex items-center justify-between text-[10px] font-semibold text-slate-400">
            <span>图鉴板块</span>
            <button onClick={() => setNewCatOpen(true)} className="text-amber-600 hover:underline cursor-pointer">+ 新增</button>
          </div>
          {visibleCategories.map((cat) => {
            const cnt = (overview?.cards || []).filter((c) => c.category === cat.id).length;
            return (
              <button
                key={cat.id}
                onClick={() => { setCategory(cat.id); setOnlyPinned(false); }}
                title={cat.description || cat.name}
                className={`w-full flex items-center justify-between px-2.5 py-1.5 rounded-lg cursor-pointer ${category === cat.id ? 'bg-amber-50 text-amber-800 dark:bg-amber-950/70 dark:text-amber-200 font-semibold' : 'hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-300'}`}
              >
                <span className="truncate">{cat.icon ? `${cat.icon} ` : ''}{cat.name}</span>
                <span className="text-[10px] text-slate-400 ml-1 shrink-0">{cnt}</span>
              </button>
            );
          })}
        </div>

        {/* Cards Grid / Poster Wall */}
        <div className="flex-1 overflow-y-auto p-4">
          {!overview?.configured ? (
            <div className="max-w-md mx-auto mt-16 p-6 rounded-2xl border border-amber-200 dark:border-amber-900 bg-white dark:bg-slate-900 text-center space-y-3">
              <Archive className="w-10 h-10 text-amber-500 mx-auto" />
              <div className="text-base font-bold">欢迎使用创作图鉴</div>
              <div className="text-xs text-slate-500">请先选择一个本地文件夹作为图鉴知识库根目录，用于存放故事 8 板块与合拍 4 板块的爆款配方卡。</div>
              <button onClick={handlePickRoot} className="px-4 py-2 rounded-lg bg-amber-500 hover:bg-amber-600 text-white text-xs font-semibold cursor-pointer">
                选择图鉴存储目录
              </button>
            </div>
          ) : viewMode === 'poster' ? (
            <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-2.5">
              {filteredCards.map((c) => {
                const inBasket = basket.some((x) => x.id === c.id);
                return (
                  <div key={c.id} onClick={() => handleOpenCard(c)} className="relative aspect-[3/4] rounded-xl overflow-hidden bg-slate-900 border border-slate-700 cursor-pointer group">
                    {c.cover_abs_path ? (
                      <img src={mediaThumbUrl(c.cover_abs_path, undefined, 420)} alt="" loading="lazy" className="w-full h-full object-cover group-hover:scale-105 transition-transform" />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-slate-500 text-xs p-2 text-center">{c.title}</div>
                    )}
                    <div className="absolute inset-x-0 bottom-0 p-2 bg-gradient-to-t from-black/90 via-black/50 to-transparent text-white">
                      <div className="text-xs font-bold line-clamp-2">{c.title}</div>
                      {c.cli_alias && <div className="text-[10px] text-amber-300 font-mono">#{c.cli_alias}</div>}
                    </div>
                    <button
                      onClick={(e) => toggleBasket(e, c)}
                      className={`absolute top-1.5 right-1.5 px-1.5 py-0.5 rounded text-[10px] font-bold cursor-pointer ${inBasket ? 'bg-amber-500 text-white' : 'bg-black/55 text-white opacity-0 group-hover:opacity-100'}`}
                    >
                      {inBasket ? '已入篮' : '+ 配方'}
                    </button>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
              {filteredCards.map((c) => {
                const cMeta = catLabelMap.get(c.category);
                const inBasket = basket.some((x) => x.id === c.id);
                return (
                  <div key={c.id} onClick={() => handleOpenCard(c)} className="group rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 overflow-hidden hover:border-amber-400 hover:shadow-md transition-all cursor-pointer flex flex-col">
                    {c.cover_abs_path && (
                      <div className="h-32 bg-slate-100 dark:bg-slate-800 overflow-hidden relative">
                        <img src={mediaThumbUrl(c.cover_abs_path, undefined, 400)} alt="" loading="lazy" className="w-full h-full object-cover group-hover:scale-105 transition-transform" />
                        <button
                          onClick={(e) => toggleBasket(e, c)}
                          className={`absolute bottom-1.5 right-1.5 px-2 py-0.5 rounded-full text-[10px] font-bold cursor-pointer ${inBasket ? 'bg-amber-500 text-white' : 'bg-black/60 text-white'}`}
                        >
                          {inBasket ? '✓ 在配方篮' : '+ 加入配方篮'}
                        </button>
                      </div>
                    )}
                    <div className="p-3 flex-1 flex flex-col gap-1.5">
                      <div className="flex items-start justify-between gap-2">
                        <div className="text-xs font-bold leading-snug line-clamp-2">{c.title}</div>
                        <button onClick={(e) => { e.stopPropagation(); api.atlasPinCard(c.id, !c.pinned).then(load); }} className={`p-1 rounded shrink-0 cursor-pointer ${c.pinned ? 'text-amber-500' : 'text-slate-300'}`}>
                          <Pin className="w-3.5 h-3.5" />
                        </button>
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400 line-clamp-3 flex-1">{c.summary || '点击查看详细蓝图与规则...'}</div>
                      <div className="pt-1 flex items-center gap-1 flex-wrap text-[10px]">
                        <span className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300 font-medium">
                          {cMeta ? `${cMeta.icon || ''} ${cMeta.name}`.trim() : c.category}
                        </span>
                        {c.cli_alias && <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300 font-mono">#{c.cli_alias}</span>}
                        {!c.cover_abs_path && (
                          <button onClick={(e) => toggleBasket(e, c)} className={`ml-auto px-1.5 py-0.5 rounded cursor-pointer ${inBasket ? 'bg-amber-500 text-white' : 'bg-slate-100 dark:bg-slate-800 text-slate-600'}`}>
                            {inBasket ? '✓' : '+篮'}
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          {overview?.configured && filteredCards.length === 0 && (
            <div className="text-center text-sm text-slate-400 py-16">暂无匹配的创作图鉴卡片</div>
          )}
        </div>
      </div>

      {/* Card Editor Modal with Multi-Media Upload & Slideshow */}
      {editingCard && (
        <div onClick={() => setEditingCard(null)} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
          <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-700 w-full max-w-3xl max-h-[90vh] flex flex-col overflow-hidden shadow-2xl">
            <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
              <div className="font-bold text-sm">{editingCard.id ? `编辑图鉴卡 · ${editingCard.id}` : '新建图鉴卡'}</div>
              <button onClick={() => setEditingCard(null)} className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div className="flex-1 overflow-y-auto p-4 space-y-3 text-xs">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div className="md:col-span-2">
                  <label className="font-semibold text-slate-500 block mb-1">卡片标题</label>
                  <input value={editingCard.title} onChange={(e) => setEditingCard({ ...editingCard, title: e.target.value })} className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </div>
                <div>
                  <label className="font-semibold text-slate-500 block mb-1">所属板块</label>
                  <select value={editingCard.category} onChange={(e) => setEditingCard({ ...editingCard, category: e.target.value })} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                    {categories.map((cat) => <option key={cat.id} value={cat.id}>{cat.icon ? `${cat.icon} ` : ''}{cat.name}</option>)}
                  </select>
                </div>
              </div>

              {/* Attached Media Gallery + Upload */}
              <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-slate-600 dark:text-slate-300">多素材附件 ({editingMediaList.length} 已存 + {attachMedia.length} 待上传)</span>
                  <button
                    onClick={async () => {
                      const files = await window.flowcueNative?.pickFiles?.({
                        title: '选择图片/视频附件',
                        multi: true,
                        filters: [{ name: 'Media', extensions: ['png', 'jpg', 'jpeg', 'webp', 'mp4', 'mov', 'webm'] }],
                      });
                      if (files?.length) setAttachMedia((prev) => Array.from(new Set([...prev, ...files])));
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-500 text-white font-semibold cursor-pointer"
                  >
                    <Upload className="w-3 h-3" /> 上传素材
                  </button>
                </div>
                {(editingMediaList.length > 0 || attachMedia.length > 0) && (
                  <div className="flex gap-2 overflow-x-auto pb-1">
                    {editingMediaList.map((mp, idx) => {
                      const isVid = VIDEO_EXTS.some((ext) => mp.toLowerCase().endsWith(ext));
                      return (
                        <div key={mp} onClick={() => setSlideIdx(idx)} className="shrink-0 w-20 h-20 rounded-lg border overflow-hidden cursor-zoom-in bg-black flex items-center justify-center">
                          {isVid ? (
                            <span className="text-[10px] text-white font-bold">🎬 视频</span>
                          ) : (
                            <img src={mediaThumbUrl(mp, undefined, 200)} alt="" className="w-full h-full object-cover" />
                          )}
                        </div>
                      );
                    })}
                    {attachMedia.map((mp) => (
                      <div key={mp} className="shrink-0 w-20 h-20 rounded-lg border border-dashed border-amber-400 bg-amber-50/40 flex items-center justify-center text-[10px] text-amber-700 p-1 text-center">
                        待保存: {mp.split(/[\\/]/).pop()}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div>
                  <label className="font-semibold text-slate-500 block mb-1">CLI 短别名</label>
                  <input value={editingCard.cli_alias || ''} onChange={(e) => setEditingCard({ ...editingCard, cli_alias: e.target.value })} placeholder="如 hook_contrast" className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono" />
                </div>
                <div className="md:col-span-2">
                  <label className="font-semibold text-slate-500 block mb-1">标签（逗号分隔）</label>
                  <input value={(editingCard.tags || []).join(', ')} onChange={(e) => setEditingCard({ ...editingCard, tags: e.target.value.split(/[,，]/).map((s) => s.trim()).filter(Boolean) })} className="w-full px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2.5">
                <span className="font-semibold text-slate-500">适用阶段：</span>
                {ALL_STAGES.map((st) => {
                  const arr = editingCard.target_stages || [];
                  const on = arr.includes(st.id);
                  return (
                    <label key={st.id} className="inline-flex items-center gap-1 cursor-pointer">
                      <input type="checkbox" checked={on} onChange={(e) => setEditingCard({ ...editingCard, target_stages: e.target.checked ? [...arr, st.id] : arr.filter((x) => x !== st.id) })} className="accent-amber-500" />
                      {st.label}
                    </label>
                  );
                })}
              </div>
              <div>
                <label className="font-semibold text-slate-500 block mb-1">核心摘要</label>
                <textarea rows={2} value={editingCard.summary || ''} onChange={(e) => setEditingCard({ ...editingCard, summary: e.target.value })} className="w-full p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </div>
              <div>
                <label className="font-semibold text-slate-500 block mb-1">AI 核心执行原则</label>
                <textarea rows={3} value={editingCard.core_principles || ''} onChange={(e) => setEditingCard({ ...editingCard, core_principles: e.target.value })} className="w-full p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </div>
              <div>
                <label className="font-semibold text-slate-500 block mb-1">提示词蓝图</label>
                <textarea rows={5} value={editingCard.prompt_blueprint || ''} onChange={(e) => setEditingCard({ ...editingCard, prompt_blueprint: e.target.value })} className="w-full p-2 font-mono rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950" />
              </div>
              <div>
                <label className="font-semibold text-slate-500 block mb-1">避坑禁忌（每行一条）</label>
                <textarea rows={2} value={(editingCard.pitfalls || []).join('\n')} onChange={(e) => setEditingCard({ ...editingCard, pitfalls: e.target.value.split('\n').map((s) => s.trim()).filter(Boolean) })} className="w-full p-2 rounded-lg border border-rose-200 dark:border-rose-900 bg-rose-50/40 dark:bg-rose-950/20" />
              </div>
            </div>
            <div className="px-4 py-3 border-t border-slate-200 dark:border-slate-800 flex items-center justify-between">
              {editingCard.id ? (
                <button onClick={() => handleDeleteCard(editingCard.id)} className="px-3 py-1.5 text-xs rounded-lg text-rose-600 hover:bg-rose-50 flex items-center gap-1 cursor-pointer">
                  <Trash2 className="w-3.5 h-3.5" /> 删除卡片
                </button>
              ) : <div />}
              <div className="flex gap-2">
                <button onClick={() => setEditingCard(null)} className="px-3 py-1.5 text-xs rounded-lg border border-slate-200 cursor-pointer">取消</button>
                <button onClick={handleSaveCard} disabled={saving} className="px-4 py-1.5 text-xs rounded-lg bg-blue-600 text-white font-semibold flex items-center gap-1 cursor-pointer">
                  <Save className="w-3.5 h-3.5" /> {saving ? '保存中...' : '保存卡片'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Media Slideshow Lightbox */}
      {slideIdx !== null && editingMediaList[slideIdx] && (
        <div className="fixed inset-0 z-[70] bg-black/92 flex items-center justify-center p-6" onClick={() => setSlideIdx(null)}>
          <button
            onClick={(e) => { e.stopPropagation(); setSlideIdx((slideIdx - 1 + editingMediaList.length) % editingMediaList.length); }}
            className="absolute left-4 p-2 rounded-full bg-white/15 hover:bg-white/30 text-white cursor-pointer"
          >
            <ChevronLeft className="w-6 h-6" />
          </button>
          {VIDEO_EXTS.some((ext) => editingMediaList[slideIdx].toLowerCase().endsWith(ext)) ? (
            <video src={mediaStreamUrl(editingMediaList[slideIdx])} controls autoPlay onClick={(e) => e.stopPropagation()} className="max-h-[85vh] max-w-[85vw] rounded-xl" />
          ) : (
            <img src={mediaStreamUrl(editingMediaList[slideIdx])} alt="" onClick={(e) => e.stopPropagation()} className="max-h-[85vh] max-w-[85vw] object-contain rounded-xl" />
          )}
          <button
            onClick={(e) => { e.stopPropagation(); setSlideIdx((slideIdx + 1) % editingMediaList.length); }}
            className="absolute right-4 p-2 rounded-full bg-white/15 hover:bg-white/30 text-white cursor-pointer"
          >
            <ChevronRight className="w-6 h-6" />
          </button>
        </div>
      )}

      {/* Add Category Modal */}
      {newCatOpen && (
        <div onClick={() => setNewCatOpen(false)} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
          <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 rounded-2xl border p-4 w-80 space-y-3 text-xs">
            <div className="font-bold text-sm">新增自定义图鉴分类</div>
            <div className="flex gap-2">
              <input value={newCatIcon} onChange={(e) => setNewCatIcon(e.target.value)} className="w-12 text-center px-2 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
              <input value={newCatName} onChange={(e) => setNewCatName(e.target.value)} placeholder="分类名称..." className="flex-1 px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
            </div>
            <div className="flex justify-end gap-2">
              <button onClick={() => setNewCatOpen(false)} className="px-3 py-1.5 rounded border cursor-pointer">取消</button>
              <button onClick={handleAddCategory} className="px-3 py-1.5 rounded bg-amber-500 text-white font-semibold cursor-pointer">创建</button>
            </div>
          </div>
        </div>
      )}

      {/* AI Distill Modal */}
      {distillOpen && (
        <div onClick={() => setDistillOpen(false)} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
          <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-700 w-full max-w-xl p-4 space-y-3 text-xs">
            <div className="flex items-center justify-between">
              <div className="font-bold text-sm flex items-center gap-1.5"><Sparkles className="w-4 h-4 text-violet-600" /> AI 提炼爆款创作图鉴</div>
              <button onClick={() => setDistillOpen(false)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <input value={distillTitle} onChange={(e) => setDistillTitle(e.target.value)} placeholder="图鉴标题提示（可选）" className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              <select value={distillCat} onChange={(e) => setDistillCat(e.target.value)} className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                <option value="auto">🤖 自动跨板块拆解</option>
                {categories.map((cat) => <option key={cat.id} value={cat.id}>{cat.icon ? `${cat.icon} ` : ''}{cat.name}</option>)}
              </select>
            </div>
            <input value={distillRefUrl} onChange={(e) => setDistillRefUrl(e.target.value)} placeholder="参考视频/网页链接（可选）" className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
            <div className="flex items-center gap-2">
              <button
                onClick={async () => {
                  const files = await window.flowcueNative?.pickFiles?.({ title: '选择参考媒体', multi: true });
                  if (files?.length) setDistillMedia((p) => Array.from(new Set([...p, ...files])));
                }}
                className="px-2.5 py-1.5 rounded-lg border cursor-pointer"
              >
                📎 添加本地媒体 ({distillMedia.length})
              </button>
              {distillMedia.length > 0 && <button onClick={() => setDistillMedia([])} className="text-rose-500 cursor-pointer">清空</button>}
            </div>
            <textarea rows={6} value={distillText} onChange={(e) => setDistillText(e.target.value)} placeholder="粘贴参考说明、镜头笔记或爆款拆解思路..." className="w-full p-2.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950" />
            <div className="flex justify-end gap-2">
              <button onClick={() => setDistillOpen(false)} className="px-3 py-1.5 rounded-lg border cursor-pointer">取消</button>
              <button onClick={handleDistillSubmit} className="px-4 py-1.5 rounded-lg bg-violet-600 text-white font-semibold cursor-pointer">提交 AI 提炼</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
