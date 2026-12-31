import React, { useEffect, useState } from 'react';
import { Bot, FolderOpen, RefreshCw, RotateCcw, Square, Terminal, Trash2, X, XCircle } from 'lucide-react';
import { api } from '../../lib/api';
import { coreWs } from '../../lib/ws';
import { useAppStore } from '../../store/useAppStore';

export const AiQueueDetailModal: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const { aiQueue, setAiQueue, pushToast } = useAppStore();
  const [selectedId, setSelectedId] = useState<string>(aiQueue.jobs[0]?.job_id || '');
  const [logText, setLogText] = useState<string>('');
  const [logPath, setLogPath] = useState<string>('');
  const [loadingLog, setLoadingLog] = useState(false);

  const loadLog = async (jobId: string) => {
    if (!jobId) {
      setLogText('');
      setLogPath('');
      return;
    }
    setLoadingLog(true);
    try {
      const res = await api.getAiJobLog(jobId);
      setLogText(res.log || '（暂无日志输出）');
      setLogPath(res.log_path || '');
    } catch {
      setLogText('读取日志失败');
    } finally {
      setLoadingLog(false);
    }
  };

  useEffect(() => {
    if (!selectedId && aiQueue.jobs.length > 0) setSelectedId(aiQueue.jobs[0].job_id);
  }, [aiQueue.jobs, selectedId]);

  useEffect(() => {
    loadLog(selectedId);
  }, [selectedId]);

  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'ai_job_log' && ev.data?.job_id === selectedId) {
        setLogText((prev) => `${prev}\n${ev.data.line}`);
      }
    });
  }, [selectedId]);

  const selectedJob = aiQueue.jobs.find((j) => j.job_id === selectedId) || null;

  return (
    <div onClick={onClose} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
      <div
        onClick={(e) => e.stopPropagation()}
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-5xl h-[84vh] flex flex-col overflow-hidden shadow-2xl text-xs"
      >
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 font-bold text-sm">
            <Bot className="w-4 h-4 text-indigo-500" />
            <span>AI 调度队列与实时终端日志</span>
            <span className="text-[11px] font-normal text-slate-400">
              运行 {aiQueue.running} · 排队 {aiQueue.queued} · 并发上限 {aiQueue.max_concurrency}
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              onClick={async () => {
                const res = await api.clearFinishedAiJobs();
                setAiQueue(res.ai_queue);
                pushToast(`已清理 ${res.removed} 条历史任务，去重 ${res.deduped} 条排队`, 'info');
              }}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
            >
              <Trash2 className="w-3.5 h-3.5" /> 清理/去重
            </button>
            <button
              onClick={async () => {
                const res = await api.stopAllAiJobs();
                setAiQueue(res.ai_queue);
                pushToast(`已停止 ${res.stopped} 个任务`, 'info');
              }}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold cursor-pointer"
            >
              <Square className="w-3 h-3" /> 全部停止
            </button>
            <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 min-h-0 flex overflow-hidden">
          <div className="w-80 shrink-0 border-r border-slate-200 dark:border-slate-800 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800">
            {aiQueue.jobs.length === 0 && (
              <div className="p-6 text-center text-slate-400">暂无任务记录</div>
            )}
            {aiQueue.jobs.map((job) => {
              const active = job.job_id === selectedId;
              return (
                <div
                  key={job.job_id}
                  onClick={() => setSelectedId(job.job_id)}
                  className={`p-3 cursor-pointer space-y-1 ${active ? 'bg-indigo-50 dark:bg-indigo-950/50' : 'hover:bg-slate-50 dark:hover:bg-slate-800/50'}`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                        job.status === 'running'
                          ? 'bg-indigo-100 text-indigo-700 dark:bg-indigo-900 dark:text-indigo-200'
                          : job.status === 'done'
                          ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900 dark:text-emerald-200'
                          : job.status === 'failed'
                          ? 'bg-rose-100 text-rose-700 dark:bg-rose-900 dark:text-rose-200'
                          : 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
                      }`}
                    >
                      {job.status}
                    </span>
                    <span className="text-[10px] text-slate-400">{job.elapsed_sec.toFixed(1)}s · {job.created_at}</span>
                  </div>
                  <div className="font-semibold truncate">[{job.stage_label}] {job.project_name}</div>
                  <div className="text-[11px] text-slate-500 truncate">{job.error || job.progress_text || '—'}</div>
                  <div className="flex items-center gap-1.5 pt-0.5">
                    {(job.status === 'running' || job.status === 'queued') ? (
                      <button
                        onClick={async (e) => {
                          e.stopPropagation();
                          const res = await api.cancelAiJob(job.job_id);
                          setAiQueue(res.ai_queue);
                        }}
                        className="inline-flex items-center gap-0.5 text-[10px] text-rose-500 hover:underline cursor-pointer"
                      >
                        <XCircle className="w-3 h-3" /> 取消
                      </button>
                    ) : (
                      <button
                        onClick={async (e) => {
                          e.stopPropagation();
                          const res = await api.retryAiJob(job.job_id);
                          setAiQueue(res.ai_queue);
                          setSelectedId(res.job.job_id);
                          pushToast('已重新提交至 AI 队列', 'success');
                        }}
                        className="inline-flex items-center gap-0.5 text-[10px] text-indigo-600 hover:underline cursor-pointer"
                      >
                        <RotateCcw className="w-3 h-3" /> 重试
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="flex-1 min-w-0 flex flex-col bg-[#090B10] text-slate-200">
            <div className="px-3.5 py-2 border-b border-slate-800 flex items-center justify-between gap-2 text-[11px]">
              <span className="flex items-center gap-1.5 font-mono text-cyan-300 truncate">
                <Terminal className="w-3.5 h-3.5 shrink-0" />
                {selectedJob ? `${selectedJob.job_id} · ${selectedJob.project_name}` : '未选择任务'}
              </span>
              <div className="flex items-center gap-1.5 shrink-0">
                <button onClick={() => loadLog(selectedId)} className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 cursor-pointer">
                  <RefreshCw className={`w-3 h-3 ${loadingLog ? 'animate-spin' : ''}`} /> 刷新
                </button>
                {logPath && (
                  <button
                    onClick={() => window.flowcueNative?.revealPath?.(logPath)}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 cursor-pointer"
                  >
                    <FolderOpen className="w-3 h-3" /> 打开日志文件
                  </button>
                )}
              </div>
            </div>
            <pre className="flex-1 overflow-auto p-3.5 font-mono text-[11px] leading-relaxed whitespace-pre-wrap text-slate-300">
              {logText || '（请选择左侧任务查看实时终端日志）'}
            </pre>
          </div>
        </div>
      </div>
    </div>
  );
};
