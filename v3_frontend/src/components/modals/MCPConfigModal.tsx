import React, { useEffect, useState } from 'react';
import { CheckCircle2, Copy, Plug, RefreshCw, ShieldCheck, X } from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

export const MCPConfigModal: React.FC<{ onClose: () => void }> = ({ onClose }) => {
  const { pushToast, setMcpBridge } = useAppStore();
  const [info, setInfo] = useState<{
    bridge: { online: boolean; port: number; data_dir?: string; bridge_file?: string };
    mcp_json: string;
    codex_cmd: string;
    tools: { name: string; description: string }[];
    tool_count: number;
  } | null>(null);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<string>('');

  const load = async () => {
    try {
      const res = await api.mcpGetInfo();
      setInfo(res);
      setMcpBridge(res.bridge);
    } catch (e: any) {
      pushToast(`加载 MCP 配置失败: ${e.message}`, 'error');
    }
  };

  useEffect(() => {
    load();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const copyText = (text: string, label: string) => {
    navigator.clipboard?.writeText(text).then(
      () => pushToast(`已复制 ${label}`, 'success', 2000),
      () => pushToast('复制失败，请手动选中复制', 'warn'),
    );
  };

  const handleSelfTest = async () => {
    setTesting(true);
    setTestResult('');
    try {
      const res = await api.mcpSelfTest();
      if (res.ok) {
        setTestResult(`✅ 自检通过：${JSON.stringify(res.status || {}).slice(0, 260)}`);
      } else {
        setTestResult(`❌ 自检失败：${res.error}`);
      }
    } catch (e: any) {
      setTestResult(`❌ 自检异常：${e.message}`);
    } finally {
      setTesting(false);
    }
  };

  return (
    <div onClick={onClose} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
      <div
        onClick={(e) => e.stopPropagation()}
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-3xl max-h-[88vh] flex flex-col overflow-hidden shadow-2xl text-xs"
      >
        <div className="px-5 py-3.5 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2 font-bold text-sm">
            <Plug className="w-4 h-4 text-cyan-600" />
            <span>MCP 连接配置与本地桥接</span>
            <span
              className={`text-[11px] px-2 py-0.5 rounded-full font-semibold ${
                info?.bridge?.online
                  ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
                  : 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300'
              }`}
            >
              {info?.bridge?.online ? `桥接在线 :${info.bridge.port}` : '桥接离线'}
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            <button onClick={load} className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer" title="刷新">
              <RefreshCw className="w-3.5 h-3.5" />
            </button>
            <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          <div className="rounded-xl border border-cyan-200 dark:border-cyan-900/60 bg-cyan-50/50 dark:bg-cyan-950/20 p-3 flex items-start gap-2.5">
            <ShieldCheck className="w-4 h-4 text-cyan-600 shrink-0 mt-0.5" />
            <div className="space-y-0.5 text-slate-700 dark:text-slate-300">
              <div className="font-semibold">安全边界声明</div>
              <div className="text-[11px]">
                MCP 仅监听本地回环 (`127.0.0.1:{info?.bridge?.port || 18189}`) 并校验随机令牌，仅开放授权工作区内的读写/预设/审片/同步工具，不暴露扣费或越界删盘能力。
              </div>
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="font-semibold">Antigravity / Cursor / Muse 通用 MCP JSON</span>
              <button
                onClick={() => info && copyText(info.mcp_json, 'MCP JSON 配置')}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-900 dark:bg-blue-600 text-white cursor-pointer"
              >
                <Copy className="w-3 h-3" /> 一键复制 JSON
              </button>
            </div>
            <pre className="p-3 rounded-xl bg-slate-950 text-emerald-300 font-mono text-[11px] overflow-x-auto">{info?.mcp_json || '加载中...'}</pre>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="font-semibold">Codex CLI 一键接入命令</span>
              <button
                onClick={() => info && copyText(info.codex_cmd, 'Codex CLI 命令')}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
              >
                <Copy className="w-3 h-3" /> 复制命令
              </button>
            </div>
            <pre className="p-2.5 rounded-xl bg-slate-100 dark:bg-slate-800 font-mono text-[11px] overflow-x-auto">{info?.codex_cmd || '加载中...'}</pre>
          </div>

          <div className="flex items-center gap-3">
            <button
              onClick={handleSelfTest}
              disabled={testing}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-700 text-white font-semibold cursor-pointer disabled:opacity-60"
            >
              <CheckCircle2 className="w-3.5 h-3.5" />
              {testing ? '自检中...' : '🧪 自检 MCP 工具'}
            </button>
            {testResult && <span className="text-[11px] text-slate-600 dark:text-slate-300 truncate flex-1">{testResult}</span>}
          </div>

          <div className="space-y-1.5">
            <div className="font-semibold">已开放 MCP 工具清单 ({info?.tool_count || 0})</div>
            <div className="max-h-56 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-800 divide-y divide-slate-100 dark:divide-slate-800">
              {(info?.tools || []).map((t) => (
                <div key={t.name} className="px-3 py-1.5 flex items-start gap-3">
                  <code className="font-mono text-[11px] text-indigo-600 dark:text-indigo-300 shrink-0">{t.name}</code>
                  <span className="text-[11px] text-slate-500 dark:text-slate-400 truncate">{t.description}</span>
                </div>
              ))}
              {(!info?.tools || info.tools.length === 0) && (
                <div className="px-3 py-4 text-center text-slate-400">暂无工具列表</div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
