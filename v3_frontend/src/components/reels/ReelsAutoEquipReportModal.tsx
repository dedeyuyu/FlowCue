import React from 'react';
import { RotateCcw, Settings, X } from 'lucide-react';
import type { ReelsAutoEquipReport } from '../../lib/types';

interface ReelsAutoEquipReportModalProps {
  report: ReelsAutoEquipReport;
  onClose: () => void;
  onOpenCardSettings: () => void;
  onRestoreSubtitles: () => void;
}

export const ReelsAutoEquipReportModal: React.FC<ReelsAutoEquipReportModalProps> = ({
  report,
  onClose,
  onOpenCardSettings,
  onRestoreSubtitles,
}) => {
  const plans = report.plans || [];
  const stats = report.stats || {};
  const applyRes = report.apply_res || {};
  const detailsByIdx = new Map<number, any>();
  for (const d of applyRes.details || []) {
    if (d && typeof d === 'object' && d.taskIndex !== undefined) {
      detailsByIdx.set(Number(d.taskIndex), d);
    }
  }
  const subRemovedTotal = Number(applyRes.totalSubtitlesRemoved || 0) + Number(applyRes.totalSubtitlesTrimmed || 0);
  const srcMap: Record<string, string> = {
    merged_words: '逐词',
    segments_words: '逐词',
    srt_cue: 'SRT',
    manual: '手动',
    fallback: '默认',
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-[94vw] max-w-5xl max-h-[86vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <span className="text-sm font-bold">⚡ 批量 Reels 一键自动配装报告</span>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="px-4 py-2.5 bg-emerald-50 dark:bg-emerald-950/40 border-b border-emerald-200 dark:border-emerald-900 text-xs flex flex-wrap gap-3">
          <span>共处理 <b>{stats.total_tasks ?? plans.length}</b> 个任务</span>
          <span>🎨 字幕预设命中 <b>{applyRes.subtitlePresetsApplied ?? stats.subtitle_preset_matched ?? 0}</b></span>
          <span>🖼️ 标题卡命中 <b>{stats.title_card_matched ?? 0}</b></span>
          <span>✂️ 开头字幕清理 <b>{subRemovedTotal}</b> 处</span>
          <span>📞 电话卡命中 <b>{stats.phone_card_matched ?? 0}</b></span>
          {Number(stats.warnings_count || 0) > 0 && (
            <span className="text-amber-700 font-semibold">⚠️ 需留意 {stats.warnings_count} 项</span>
          )}
        </div>

        <div className="px-4 py-1.5 text-[11px] text-slate-500 border-b border-slate-100 dark:border-slate-800">
          📂 标题卡目录：{report.title_cards_dir || '（未设置）'} ｜ 📞 电话卡目录：{report.phone_cards_dir || '（未设置）'}
        </div>

        <div className="flex-1 overflow-auto p-3">
          <table className="w-full border-collapse text-[11px]">
            <thead className="bg-slate-100 dark:bg-slate-800 sticky top-0">
              <tr>
                <th className="p-2 text-left">任务名称</th>
                <th className="p-2 text-left w-32">🎨 字幕预设</th>
                <th className="p-2 text-left w-44">🖼️ 标题卡片 & 时间线</th>
                <th className="p-2 text-left w-28">✂️ 开头字幕清理</th>
                <th className="p-2 text-left w-36">📞 电话卡片</th>
                <th className="p-2 text-left">⚠️ 提示</th>
              </tr>
            </thead>
            <tbody>
              {plans.map((p, idx) => {
                const det = detailsByIdx.get(Number(p.taskIndex ?? idx)) || {};
                const rmN = Number(det.subtitlesRemoved || 0);
                const trN = Number(det.subtitlesTrimmed || 0);
                const cutS = Number(det.trimCutoffSec || p.trimSubtitleBeforeSec || 0);
                const warns: string[] = Array.isArray(p.warnings) ? p.warnings : [];
                const tEnd = Number(p.titleCardEndSec || 0);
                const tSrc = srcMap[String(p.titleCardAlignSource || '')] || '';

                return (
                  <tr key={idx} className="border-t border-slate-100 dark:border-slate-800">
                    <td className="p-2 font-semibold">{p.taskName || ''}</td>
                    <td className={`p-2 ${p.subtitlePreset ? '' : 'text-amber-600'}`}>
                      {p.subtitlePreset ? `✅ ${p.subtitlePreset}` : '— 未命中'}
                    </td>
                    <td className={`p-2 ${p.titleCardFileName ? '' : 'text-amber-600'}`}>
                      {p.titleCardFileName ? (
                        <div>
                          <div>✅ {p.titleCardFileName}</div>
                          <div className="text-[10px] text-slate-500">0.0s → {tEnd.toFixed(2)}s ({tSrc})</div>
                        </div>
                      ) : '— 未命中'}
                    </td>
                    <td className="p-2">
                      {rmN > 0 || trN > 0
                        ? `删 ${rmN} / 截 ${trN} (${cutS.toFixed(1)}s)`
                        : cutS > 0 ? `✓ 0~${cutS.toFixed(1)}s 无重叠` : '—'}
                    </td>
                    <td className={`p-2 ${p.phoneCardFileName ? '' : 'text-amber-600'}`}>
                      {p.phoneCardSkippedShort
                        ? `⏭️ ≤${Number(p.phoneCardStartSec || 30).toFixed(0)}s跳过`
                        : p.phoneCardFileName
                        ? `✅ ${p.phoneCardFileName}`
                        : '— 未命中'}
                    </td>
                    <td className={`p-2 ${warns.length ? 'text-rose-600' : 'text-emerald-600'}`}>
                      {warns.length ? warns.join('；') : '✅ 全部就绪'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex items-center gap-2">
          <button onClick={() => { onClose(); onOpenCardSettings(); }} className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">
            <Settings className="w-3.5 h-3.5" /> 设置卡片目录
          </button>
          <button onClick={() => { onRestoreSubtitles(); onClose(); }} className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-amber-100 dark:bg-amber-950 text-amber-800 dark:text-amber-200 cursor-pointer">
            <RotateCcw className="w-3.5 h-3.5" /> 还原本次开头字幕
          </button>
          <div className="flex-1" />
          <button onClick={onClose} className="px-5 py-1.5 rounded-lg bg-emerald-600 text-white font-semibold cursor-pointer">
            ✅ 完成
          </button>
        </div>
      </div>
    </div>
  );
};
