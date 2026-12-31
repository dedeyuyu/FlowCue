import React, { useState } from 'react';
import { RefreshCw, Settings, Sparkles, Wand2 } from 'lucide-react';
import { api } from '../../lib/api';
import type { ReelsMergedProject } from '../../lib/types';
import { useAppStore } from '../../store/useAppStore';

interface ReelsCardsDrawerProps {
  items: ReelsMergedProject[];
  onRefresh: () => void;
  onPushCards: () => void;
  onOpenCardSettings: () => void;
}

export const ReelsCardsDrawer: React.FC<ReelsCardsDrawerProps> = ({
  items,
  onRefresh,
  onPushCards,
  onOpenCardSettings,
}) => {
  const { pushToast } = useAppStore();
  const [checked, setChecked] = useState<Set<string>>(() => new Set(items.map((i) => i.project_dir)));
  const [editing, setEditing] = useState<{ dir: string; field: 'title_brief' | 'phone_card_name'; value: string } | null>(null);

  const toggle = (dir: string) => {
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(dir)) next.delete(dir);
      else next.add(dir);
      return next;
    });
  };

  const commitEdit = async () => {
    if (!editing) return;
    const { dir, field, value } = editing;
    setEditing(null);
    try {
      await api.reelsUpdateCardMeta(
        field === 'title_brief' ? { project_dir: dir, title_brief: value } : { project_dir: dir, phone_card_name: value },
      );
      pushToast('💾 已保存卡片信息并自动重新匹配', 'success', 1400);
      onRefresh();
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    }
  };

  const handleAiDesignCards = async () => {
    const dirs = Array.from(checked).filter((d) => items.some((it) => it.project_dir === d));
    const targets = dirs.length > 0 ? dirs : items.map((i) => i.project_dir);
    if (!targets.length) return pushToast('当前没有可设计的合并项目', 'warn');
    try {
      const r = await api.reelsAiTitleCards(targets);
      pushToast(`🎨 已将 ${r.queued_count} 张标题卡打包为 1 个 AI 任务入队`, 'success');
    } catch (e: any) {
      pushToast(`入队失败: ${e.message}`, 'error');
    }
  };

  const readyCount = items.filter((it) => Boolean(it.cards_info?.title_card_path)).length;

  return (
    <div className="shrink-0 mx-3 mt-2 rounded-xl border border-amber-400/80 dark:border-amber-700 bg-amber-50/60 dark:bg-slate-900 overflow-hidden text-xs">
      <div className="px-3 py-1.5 bg-amber-100/80 dark:bg-amber-950/50 border-b border-amber-200 dark:border-amber-800 flex flex-wrap items-center gap-2">
        <span className="font-bold text-amber-900 dark:text-amber-200">
          🎴 原生卡片台（透明 PNG 标题卡 0→标题结束秒 ｜ 电话卡 30s→片尾 · 已就绪 {readyCount}/{items.length}）
        </span>
        <div className="flex-1" />
        <button
          onClick={handleAiDesignCards}
          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-700 text-white font-semibold cursor-pointer"
        >
          <Sparkles className="w-3 h-3" /> AI设计选中标题卡
        </button>
        <button
          onClick={onPushCards}
          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-teal-600 hover:bg-teal-700 text-white font-semibold cursor-pointer"
        >
          <Wand2 className="w-3 h-3" /> 推送卡片到队列
        </button>
        <button
          onClick={onRefresh}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-amber-300 dark:border-amber-700 bg-white dark:bg-slate-800 cursor-pointer"
        >
          <RefreshCw className="w-3 h-3" /> 刷新匹配
        </button>
        <button
          onClick={onOpenCardSettings}
          className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-slate-700 text-white cursor-pointer"
        >
          <Settings className="w-3 h-3" /> 卡片目录
        </button>
      </div>

      <div className="max-h-44 overflow-auto bg-white dark:bg-slate-950">
        <table className="w-full border-collapse text-[11px]">
          <thead className="bg-slate-100 dark:bg-slate-900 sticky top-0">
            <tr>
              <th className="p-1.5 text-left w-48 border-b border-slate-200 dark:border-slate-800">
                <label className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={items.length > 0 && items.every((i) => checked.has(i.project_dir))}
                    onChange={(e) => setChecked(e.target.checked ? new Set(items.map((i) => i.project_dir)) : new Set())}
                    className="accent-amber-600"
                  />
                  项目 / 时长
                </label>
              </th>
              <th className="p-1.5 text-left border-b border-slate-200 dark:border-slate-800">🏷️ 标题与备注（双击可改）</th>
              <th className="p-1.5 text-left w-40 border-b border-slate-200 dark:border-slate-800">🖼️ 标题卡片 (自动时长)</th>
              <th className="p-1.5 text-left w-36 border-b border-slate-200 dark:border-slate-800">📞 电话卡名（双击可改）</th>
              <th className="p-1.5 text-left w-36 border-b border-slate-200 dark:border-slate-800">📞 电话卡状态</th>
            </tr>
          </thead>
          <tbody>
            {items.length === 0 ? (
              <tr><td colSpan={5} className="p-4 text-center text-slate-400">暂无已合并成片项目</td></tr>
            ) : (
              items.map((it) => {
                const ci = it.cards_info || {};
                const dur = Number(it.duration || 0);
                const durStr = dur > 0 ? `${dur.toFixed(1)}s` : '—';
                const tEnd = Number(ci.title_card_end_sec || 0);
                const srcLbl = { merged_words: '逐词', srt_cue: 'SRT', manual: '手动', fallback: '默认' }[String(ci.title_card_align_source || '')] || '';
                const pStart = Number(ci.phone_card_start_sec || 30);

                return (
                  <tr key={it.video_path} className="border-t border-slate-100 dark:border-slate-800 hover:bg-amber-50/30 dark:hover:bg-slate-900">
                    <td className="p-1.5">
                      <label className="inline-flex items-center gap-1.5 cursor-pointer max-w-[180px]">
                        <input
                          type="checkbox"
                          checked={checked.has(it.project_dir)}
                          onChange={() => toggle(it.project_dir)}
                          className="accent-amber-600 shrink-0"
                        />
                        <span className="truncate font-semibold" title={it.project_name}>
                          {it.project_name} ({durStr})
                        </span>
                      </label>
                    </td>
                    <td
                      className="p-1.5 cursor-text"
                      onDoubleClick={() => setEditing({ dir: it.project_dir, field: 'title_brief', value: String(ci.title_brief || '') })}
                    >
                      {editing?.dir === it.project_dir && editing.field === 'title_brief' ? (
                        <input
                          autoFocus
                          value={editing.value}
                          onChange={(e) => setEditing({ ...editing, value: e.target.value })}
                          onBlur={commitEdit}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') commitEdit();
                            if (e.key === 'Escape') setEditing(null);
                          }}
                          className="w-full px-1.5 py-0.5 rounded border border-amber-500 bg-white dark:bg-slate-800"
                        />
                      ) : (
                        <span className="block truncate max-w-[300px]" title={String(ci.title_spoken_text || ci.title_brief || '')}>
                          {String(ci.title_brief || '（双击填入）')}
                        </span>
                      )}
                    </td>
                    <td className="p-1.5" title={String(ci.title_card_path || '')}>
                      {ci.title_card_path
                        ? `✅ 0.0~${tEnd.toFixed(1)}s (${srcLbl})`
                        : ci.title_brief
                        ? `⏳ 待AI (0~${tEnd.toFixed(1)}s)`
                        : '— 无标题'}
                    </td>
                    <td
                      className="p-1.5 cursor-text"
                      onDoubleClick={() => setEditing({ dir: it.project_dir, field: 'phone_card_name', value: String(ci.phone_card_name || '') })}
                    >
                      {editing?.dir === it.project_dir && editing.field === 'phone_card_name' ? (
                        <input
                          autoFocus
                          value={editing.value}
                          onChange={(e) => setEditing({ ...editing, value: e.target.value })}
                          onBlur={commitEdit}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') commitEdit();
                            if (e.key === 'Escape') setEditing(null);
                          }}
                          className="w-full px-1.5 py-0.5 rounded border border-amber-500 bg-white dark:bg-slate-800"
                        />
                      ) : (
                        <span className="block truncate max-w-[130px]">{String(ci.phone_card_name || '（双击填入）')}</span>
                      )}
                    </td>
                    <td className="p-1.5" title={String(ci.phone_card_path || '')}>
                      {ci.phone_card_skipped_short
                        ? `⏭️ ≤${pStart.toFixed(0)}s跳过`
                        : ci.phone_card_path
                        ? `✅ ${pStart.toFixed(0)}s→${durStr}`
                        : ci.phone_card_name
                        ? '⚠️ 未匹配PNG'
                        : '— 无电话卡'}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
};
