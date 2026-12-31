import React, { useState } from 'react';
import { Bot, ChevronDown, ChevronUp, Loader2, Plug, Puzzle, Settings, Square, Terminal, XCircle } from 'lucide-react';
import { useAppStore } from '../store/useAppStore';
import { api } from '../lib/api';

export const GlobalAiQueueBar: React.FC = () => {
  const { aiQueue, setAiQueue, mcpBridge, openModal, pushToast } = useAppStore();
  const [expanded, setExpanded] = useState(false);

  const busy = aiQueue.running > 0 || aiQueue.queued > 0;

  const handleStopAll = async () => {
    try {
      const res = await api.stopAllAiJobs();
      setAiQueue(res.ai_queue);
      pushToast(`已停止 ${res.stopped} 个 AI 队列任务`, 'info');
    } catch (e: any) {
      pushToast(`停止失败: ${e.message}`, 'error');
    }
  };

  const handleCancel = async (jobId: string) => {
    try {
      const res = await api.cancelAiJob(jobId);
      setAiQueue(res.ai_queue);
    } catch (e: any) {
      pushToast(`取消失败: ${e.message}`, 'error');
    }
  };

  return (
    <div className="border-b border-slate-200 dark:border-slate-800 bg-slate-50/90 dark:bg-slate-900/90 px-4 py-1.5 text-xs shrink-0">
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5 min-w-0">
          <button
            onClick={() => setExpanded((v) => !v)}
            className={`flex items-center gap-1.5 px-2.5 py-1 rounded-full font-medium transition-colors cursor-pointer ${
              busy
                ? 'bg-indigo-600 text-white shadow-xs'
                : 'bg-white dark:bg-slate-800 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700'
            }`}
          >
            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Bot className="w-3.5 h-3.5 text-indigo-500" />}
            <span>{busy ? `AI 队列运行中 (${aiQueue.running} 跑 / ${aiQueue.queued} 等)` : 'AI 队列 (空闲)'}</span>
            {expanded ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
          </button>

          <span className="text-slate-500 dark:text-slate-400 truncate">
            并发 {aiQueue.max_concurrency} 路 · 模型: {aiQueue.model || '默认'} ·{' '}
            {aiQueue.timeout_sec > 0 ? `${aiQueue.timeout_sec}s` : '不限时'}
          </span>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <button
            onClick={() => openModal('mcp_config')}
            className={`inline-flex items-center gap-1 px-2 py-1 rounded-md border font-medium cursor-pointer ${
              mcpBridge.online
                ? 'border-cyan-200 dark:border-cyan-900 bg-cyan-50/70 dark:bg-cyan-950/40 text-cyan-700 dark:text-cyan-300'
                : 'border-slate-200 dark:border-slate-700 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800'
            }`}
          >
            <Plug className="w-3 h-3" />
            <span>MCP{mcpBridge.online ? ` :${mcpBridge.port}` : ''}</span>
          </button>
          <button
            onClick={() => openModal('unified_settings', 5)}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <Puzzle className="w-3 h-3 text-indigo-500" />
            <span>AI 技能</span>
          </button>
          <button
            onClick={() => openModal('unified_settings', 1)}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <Settings className="w-3 h-3" />
            <span>AI 配置</span>
          </button>
          <button
            onClick={() => openModal('ai_queue_detail')}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <Terminal className="w-3 h-3 text-emerald-500" />
            <span>队列日志</span>
          </button>
          {busy && (
            <button
              onClick={handleStopAll}
              className="flex items-center gap-1 px-2.5 py-1 rounded-md bg-rose-50 hover:bg-rose-100 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300 border border-rose-200 dark:border-rose-900 font-medium cursor-pointer"
            >
              <Square className="w-3 h-3" />
              <span>全部停止</span>
            </button>
          )}
        </div>
      </div>

      {expanded && (
        <div className="mt-2 max-h-48 overflow-y-auto rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-950 divide-y divide-slate-100 dark:divide-slate-800">
          {aiQueue.jobs.length === 0 ? (
            <div className="px-3 py-4 text-center text-slate-400">暂无 AI 调度任务记录</div>
          ) : (
            aiQueue.jobs.slice(0, 20).map((job) => (
              <div key={job.job_id} className="px-3 py-2 flex items-center justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                        job.status === 'running'
                          ? 'bg-indigo-100 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300'
                          : job.status === 'done'
                          ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
                          : job.status === 'failed'
                          ? 'bg-rose-100 text-rose-700 dark:bg-rose-950 dark:text-rose-300'
                          : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                      }`}
                    >
                      {job.status}
                    </span>
                    <span className="font-medium text-slate-800 dark:text-slate-100 truncate">
                      [{job.stage_label}] {job.project_name}
                    </span>
                    <span className="text-slate-400 shrink-0">{job.elapsed_sec.toFixed(1)}s</span>
                  </div>
                  <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate mt-0.5">
                    {job.error || job.progress_text || '—'}
                  </div>
                </div>
                {(job.status === 'running' || job.status === 'queued') && (
                  <button
                    onClick={() => handleCancel(job.job_id)}
                    className="text-rose-500 hover:text-rose-700 p-1 cursor-pointer"
                    title="取消此任务"
                  >
                    <XCircle className="w-4 h-4" />
                  </button>
                )}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
};
