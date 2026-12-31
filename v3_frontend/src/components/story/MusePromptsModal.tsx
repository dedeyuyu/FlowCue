import React, { useEffect, useState } from 'react';
import { Check, Copy, FileCode2, Send, X } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

interface MusePromptsModalProps {
  projectDirs: string[];
  activeProjectDir: string;
  activeSegmentNames?: string[];
  defaultSheetUrl: string;
  defaultDriveUrl: string;
  onClose: () => void;
  onSubmitted?: () => void;
}

const SUBMIT_MODES = [
  { id: 'all_pending', label: '仅待生成分镜 (all_pending)' },
  { id: 'only_rework', label: '仅需返修分镜 (only_rework)' },
  { id: 'selected_segments', label: '仅当前选定分镜 (selected_segments)' },
  { id: 'force_all', label: '强制全量提交 (force_all)' },
] as const;

export const MusePromptsModal: React.FC<MusePromptsModalProps> = ({
  projectDirs,
  activeProjectDir,
  activeSegmentNames = [],
  defaultSheetUrl,
  defaultDriveUrl,
  onClose,
  onSubmitted,
}) => {
  const { pushToast } = useAppStore();
  const [templates, setTemplates] = useState<{ id: string; title: string; prompt: string }[]>([]);
  const [copiedId, setCopiedId] = useState('');

  // Combined 4-mode Muse submit state
  const [mode, setMode] = useState<string>('all_pending');
  const [tabName, setTabName] = useState('故事视频');
  const [sheetUrl, setSheetUrl] = useState(defaultSheetUrl || '');
  const [driveUrl, setDriveUrl] = useState(defaultDriveUrl || '');
  const [submitToAi, setSubmitToAi] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [submitResult, setSubmitResult] = useState<{
    manifest_path?: string;
    ps1_path?: string;
    row_count?: number;
    skipped_count?: number;
  } | null>(null);

  useEffect(() => {
    api
      .storyMusePrompts(activeProjectDir)
      .then((r) => setTemplates(r.templates || []))
      .catch((e) => pushToast(`加载 Muse 指令模板失败: ${e.message}`, 'error'));
  }, [activeProjectDir, pushToast]);

  const handleCopy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      pushToast('已复制 Muse 指令', 'success', 1200);
      setTimeout(() => setCopiedId((cur) => (cur === id ? '' : cur)), 1800);
    } catch {
      pushToast('复制失败，请手动选取复制', 'warn');
    }
  };

  const handleSubmit = async () => {
    if (!projectDirs.length) return pushToast('请先选择或勾选至少一个故事项目', 'warn');
    if (mode === 'selected_segments' && activeSegmentNames.length === 0) {
      return pushToast('当前没有选定分镜，请切换模式或先选择分镜', 'warn');
    }
    setSubmitting(true);
    try {
      const res = await api.storyMuseSubmitPacked(projectDirs, sheetUrl.trim(), driveUrl.trim(), {
        mode,
        tab_name: tabName.trim() || '故事视频',
        only_segment_names: mode === 'selected_segments' ? activeSegmentNames : [],
        submit_to_ai: submitToAi,
      });
      setSubmitResult({
        manifest_path: res.manifest_path,
        ps1_path: res.ps1_path,
        row_count: res.row_count,
        skipped_count: res.skipped_count,
      });
      pushToast(
        `已生成 Muse 合并批次 (${res.row_count ?? 0} 行${res.skipped_count ? `，跳过 ${res.skipped_count}` : ''})${submitToAi ? ' 并已提交 AI 队列' : ''}`,
        'success',
      );
      onSubmitted?.();
    } catch (e: any) {
      pushToast(`生成提交批次失败: ${e.message}`, 'error');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4" onClick={onClose}>
      <div
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl w-full max-w-4xl max-h-[88vh] flex flex-col overflow-hidden shadow-2xl text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <FileCode2 className="w-4 h-4 text-blue-600" />
            <span className="text-sm font-bold">5 套 Muse 指令库 & 4 模式合并派单生成器</span>
            <span className="px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300 text-[11px]">
              目标 {projectDirs.length} 个项目
            </span>
          </div>
          <button onClick={onClose} className="cursor-pointer"><X className="w-4 h-4" /></button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {/* Combined 4-Mode Muse Submit Builder */}
          <div className="p-4 rounded-xl border border-blue-200 dark:border-blue-900 bg-blue-50/40 dark:bg-blue-950/20 space-y-3">
            <div className="font-bold text-blue-800 dark:text-blue-300">
              📦 4 模式合并提交（生成 Manifest + 上传脚本 PS1，绝不并发抢行）
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
              <div>
                <label className="text-[11px] text-slate-500 block mb-1">提交模式</label>
                <select
                  value={mode}
                  onChange={(e) => setMode(e.target.value)}
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900"
                >
                  {SUBMIT_MODES.map((m) => (
                    <option key={m.id} value={m.id}>{m.label}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="text-[11px] text-slate-500 block mb-1">Google 表格工作表名 (Tab)</label>
                <input
                  value={tabName}
                  onChange={(e) => setTabName(e.target.value)}
                  placeholder="故事视频"
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900"
                />
              </div>
              <div>
                <label className="text-[11px] text-slate-500 block mb-1">Muse 派单表格链接</label>
                <input
                  value={sheetUrl}
                  onChange={(e) => setSheetUrl(e.target.value)}
                  placeholder="https://docs.google.com/spreadsheets/d/..."
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900"
                />
              </div>
              <div>
                <label className="text-[11px] text-slate-500 block mb-1">Google Drive 参考图目录（可选）</label>
                <input
                  value={driveUrl}
                  onChange={(e) => setDriveUrl(e.target.value)}
                  placeholder="https://drive.google.com/drive/folders/..."
                  className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={submitToAi}
                  onChange={(e) => setSubmitToAi(e.target.checked)}
                  className="accent-blue-600"
                />
                <span>同时将合并批次推入 AI 执行队列</span>
              </label>
              <button
                onClick={handleSubmit}
                disabled={submitting}
                className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white font-semibold cursor-pointer disabled:opacity-50"
              >
                <Send className="w-3.5 h-3.5" /> {submitting ? '生成提交中...' : '生成批次并提交 Muse'}
              </button>
            </div>

            {submitResult && (
              <div className="p-2.5 rounded-lg bg-white dark:bg-slate-950 border border-emerald-200 dark:border-emerald-900 space-y-1 text-[11px]">
                <div className="font-semibold text-emerald-700 dark:text-emerald-400">
                  ✅ 已生成 {submitResult.row_count ?? 0} 行待写任务（跳过 {submitResult.skipped_count ?? 0} 行）
                </div>
                {submitResult.manifest_path && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono truncate text-slate-600 dark:text-slate-300" title={submitResult.manifest_path}>
                      Manifest: {submitResult.manifest_path}
                    </span>
                    <button onClick={() => handleCopy('manifest', submitResult.manifest_path || '')} className="text-blue-600 hover:underline shrink-0 cursor-pointer">
                      复制路径
                    </button>
                  </div>
                )}
                {submitResult.ps1_path && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono truncate text-slate-600 dark:text-slate-300" title={submitResult.ps1_path}>
                      PS1 脚本: {submitResult.ps1_path}
                    </span>
                    <button onClick={() => handleCopy('ps1', submitResult.ps1_path || '')} className="text-blue-600 hover:underline shrink-0 cursor-pointer">
                      复制路径
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 5 Dynamic Prompt Templates */}
          <div className="space-y-2.5">
            <div className="font-bold text-slate-700 dark:text-slate-200">📝 5 套动态 Muse 指令模板（点击一键复制）</div>
            {templates.map((t) => (
              <div key={t.id} className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-bold text-slate-800 dark:text-slate-100">{t.title}</span>
                  <button
                    onClick={() => handleCopy(t.id, t.prompt)}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 hover:border-blue-400 text-[11px] font-medium cursor-pointer"
                  >
                    {copiedId === t.id ? <Check className="w-3 h-3 text-emerald-600" /> : <Copy className="w-3 h-3" />}
                    {copiedId === t.id ? '已复制' : '复制'}
                  </button>
                </div>
                <pre className="whitespace-pre-wrap break-words text-[11px] text-slate-600 dark:text-slate-300 font-sans leading-relaxed">
                  {t.prompt}
                </pre>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
};
