import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  Box,
  ChevronDown,
  ChevronUp,
  Copy,
  Cpu,
  Link2,
  Plus,
  Power,
  RefreshCw,
  Rocket,
  Save,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import { coreWs } from '../lib/ws';
import type { ColabNode, ColabOverview } from '../lib/types';
import { useAppStore } from '../store/useAppStore';

export const ColabPoolPage: React.FC = () => {
  const { pushToast } = useAppStore();

  const [overview, setOverview] = useState<ColabOverview | null>(null);
  const [profiles, setProfiles] = useState<any[]>([]);
  const [queueState, setQueueState] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [probingId, setProbingId] = useState('');
  const [editing, setEditing] = useState<Partial<ColabNode> | null>(null);
  const [showPolicy, setShowPolicy] = useState(false);
  const [showQueue, setShowQueue] = useState(true);
  const [policyDraft, setPolicyDraft] = useState<Record<string, any>>({});

  // Engine Pack Manager modal
  const [showPacks, setShowPacks] = useState(false);
  const [packJsonText, setPackJsonText] = useState('');
  const [packName, setPackName] = useState('');
  const [analyzedPack, setAnalyzedPack] = useState<any>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [ov, q] = await Promise.all([api.colabOverview(), api.colabQueue()]);
      setOverview(ov);
      setPolicyDraft(ov.settings || {});
      setQueueState(q);
    } catch (e: any) {
      pushToast(`加载 Colab 算力池失败: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    load();
    api.bmOverview().then((b) => setProfiles(b.profiles || [])).catch(() => {});
  }, [load]);

  useEffect(() => {
    return coreWs.subscribe((ev) => {
      if (ev.type === 'colab_state' && ev.data) setQueueState(ev.data);
      else if (ev.type === 'colab_log' && ev.data?.entry) {
        setQueueState((prev: any) =>
          prev ? { ...prev, logs: [...(prev.logs || []).slice(-100), ev.data.entry] } : prev,
        );
      }
    });
  }, []);

  const handleCopyDeploy = async (prof: string, tok = '') => {
    try {
      const r = await api.colabDeployScript(prof, tok);
      await navigator.clipboard.writeText(r.cell_code || '');
      pushToast(`📋 已复制部署脚本（Token 已内嵌）`, 'success');
    } catch (e: any) {
      pushToast(`生成部署脚本失败: ${e.message}`, 'error');
    }
  };

  const handleManualConnect = async (node: ColabNode) => {
    const url = window.prompt('输入 Bridge URL:', node.bridge_url || '') || '';
    if (!url.trim()) return;
    const tok = window.prompt('输入 Bridge Token（留空沿用当前）:', node.bridge_token || '') ?? '';
    const r = await api.colabConnectManual(node.node_id, url.trim(), tok.trim());
    pushToast(r.online ? '🔗 手动连接成功！' : `连接失败: ${r.error || '离线'}`, r.online ? 'success' : 'warn');
    await load();
  };

  const handleDeploy = async (nodeId: string) => {
    try {
      const r = await api.colabDeployNode(nodeId);
      if (r.cell_code) await navigator.clipboard.writeText(r.cell_code).catch(() => {});
      pushToast(`🚀 已发起自动部署并复制脚本 (rpc=${r.rpc_sent}, browser=${r.browser_launched})`, 'success');
      await load();
    } catch (e: any) {
      pushToast(`部署失败: ${e.message}`, 'error');
    }
  };

  const handleShutdownNode = async (nodeId: string) => {
    if (!window.confirm('确认停机销毁该 Colab 算力节点以防扣费？')) return;
    const r = await api.colabShutdownNode(nodeId, true);
    pushToast(`🛑 已停机 (remote=${r.remote_shutdown}, browser=${r.closed_browser})`, 'info');
    await load();
  };

  const handleShutdownAll = async () => {
    if (!window.confirm('确认停止并销毁全部 Colab 节点以防止持续扣费？')) return;
    const r = await api.colabShutdownAll();
    pushToast(`🛑 已向全部 ${r.count} 个节点发出停机指令`, 'success');
    await load();
  };

  const handleProbe = async (nodeId: string) => {
    setProbingId(nodeId);
    try {
      const res = await api.colabProbeNode(nodeId);
      pushToast(res.online ? `节点在线 (${res.message})` : `节点离线: ${res.error || res.message}`, res.online ? 'success' : 'warn');
      await load();
    } finally {
      setProbingId('');
    }
  };

  const sum = overview?.summary || { total: 0, ready: 0, busy: 0, booting: 0, online: 0 };

  return (
    <div className="h-full flex flex-col overflow-hidden bg-slate-50 dark:bg-slate-950 text-xs">
      {/* Toolbar */}
      <div className="shrink-0 px-4 py-2 bg-white dark:bg-slate-900 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center gap-2">
        <Cpu className="w-4 h-4 text-cyan-600" />
        <h1 className="text-sm font-bold">Colab 算力池</h1>
        <span className="px-2 py-0.5 rounded-full bg-cyan-50 text-cyan-700 dark:bg-cyan-950 dark:text-cyan-300">
          接入标签 {overview?.online_colab_tabs || 0}
        </span>

        <button onClick={() => setShowPolicy((v) => !v)} className="px-2.5 py-1 rounded-lg border cursor-pointer">
          ⚙️ 算力策略
        </button>
        <button onClick={() => setShowPacks(true)} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-indigo-300 text-indigo-700 dark:text-indigo-300 cursor-pointer">
          <Box className="w-3.5 h-3.5" /> 引擎包管理器 ({overview?.engine_packs.length || 0})
        </button>
        <button onClick={handleShutdownAll} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold cursor-pointer">
          <Power className="w-3.5 h-3.5" /> 全部停机防扣费
        </button>

        <button
          onClick={() =>
            setEditing({
              name: `Colab节点_${(overview?.nodes.length || 0) + 1}`,
              account_tier: 'Pro',
              preferred_gpu: 'A100',
              deploy_profile: 'h3_pika_hybrid_int8',
              bridge_url: '',
              colab_notebook_url: 'https://colab.research.google.com/#create=true',
              enabled: true,
            })
          }
          className="ml-auto inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-700 text-white font-semibold cursor-pointer"
        >
          <Plus className="w-3.5 h-3.5" /> 添加算力节点
        </button>
        <button onClick={load} disabled={loading} className="p-1.5 rounded-lg border cursor-pointer">
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      {/* Collapsible Global Policy Panel */}
      {showPolicy && (
        <div className="shrink-0 px-4 py-2.5 bg-cyan-50/40 dark:bg-slate-900 border-b border-cyan-200 dark:border-slate-800 flex flex-wrap items-center gap-3">
          <label className="inline-flex items-center gap-1">
            空闲自动停机(分):
            <input type="number" min={0} max={240} value={policyDraft.auto_shutdown_idle_min ?? 15} onChange={(e) => setPolicyDraft({ ...policyDraft, auto_shutdown_idle_min: Number(e.target.value) })} className="w-14 px-1 py-0.5 rounded border bg-white dark:bg-slate-800 text-center" />
          </label>
          <label className="inline-flex items-center gap-1">
            最大并发节点:
            <input type="number" min={1} max={10} value={policyDraft.max_concurrent_nodes ?? 2} onChange={(e) => setPolicyDraft({ ...policyDraft, max_concurrent_nodes: Number(e.target.value) })} className="w-12 px-1 py-0.5 rounded border bg-white dark:bg-slate-800 text-center" />
          </label>
          <label className="inline-flex items-center gap-1">
            HF Token:
            <input type="password" value={policyDraft.hf_token || ''} onChange={(e) => setPolicyDraft({ ...policyDraft, hf_token: e.target.value })} placeholder="可选" className="w-36 px-2 py-0.5 rounded border bg-white dark:bg-slate-800" />
          </label>
          <button
            onClick={async () => {
              await api.colabUpdateSettings(policyDraft);
              pushToast('已保存算力池全局策略', 'success');
              setShowPolicy(false);
            }}
            className="inline-flex items-center gap-1 px-3 py-1 rounded bg-cyan-600 text-white font-semibold cursor-pointer"
          ><Save className="w-3 h-3" /> 保存策略</button>
        </div>
      )}

      <div className="flex-1 overflow-y-auto p-4 space-y-4">
        <div className="grid grid-cols-2 md:grid-cols-5 gap-2.5">
          {[
            { label: '节点总数', val: sum.total, cls: 'text-slate-900 dark:text-white' },
            { label: '在线就绪', val: sum.ready, cls: 'text-emerald-600' },
            { label: '渲染中', val: sum.busy, cls: 'text-blue-600' },
            { label: '启动中', val: sum.booting, cls: 'text-amber-600' },
            { label: '引擎包', val: overview?.engine_packs.length || 0, cls: 'text-indigo-600' },
          ].map((k) => (
            <div key={k.label} className="p-3 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800">
              <div className="text-[11px] text-slate-400">{k.label}</div>
              <div className={`text-xl font-bold mt-0.5 ${k.cls}`}>{k.val}</div>
            </div>
          ))}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
          {(overview?.nodes || []).map((n) => {
            const isOnline = n.state === 'ready' || n.state === 'online' || n.state === 'busy';
            return (
              <div key={n.node_id} className="p-3.5 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 space-y-2">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="text-sm font-bold flex items-center gap-1.5">
                      {n.name}
                      <span className={`text-[10px] px-1.5 py-0.5 rounded-full font-semibold ${isOnline ? 'bg-emerald-100 text-emerald-700' : n.state === 'booting' ? 'bg-amber-100 text-amber-700' : 'bg-slate-100 text-slate-500 dark:bg-slate-800'}`}>
                        {n.state || 'offline'}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-400 mt-0.5">
                      {n.account_tier || 'Free'} · {n.gpu_name || n.preferred_gpu || 'Auto'} · {n.deploy_profile || 'default'}
                    </div>
                  </div>
                  <div className="flex gap-1">
                    <button onClick={() => setEditing({ ...n })} className="px-2 py-0.5 rounded border cursor-pointer">编辑</button>
                    <button onClick={() => api.colabDeleteNode(n.node_id).then(load)} className="p-1 text-slate-400 hover:text-rose-600 cursor-pointer"><Trash2 className="w-3.5 h-3.5" /></button>
                  </div>
                </div>

                <div className="text-[11px] font-mono bg-slate-50 dark:bg-slate-950 px-2 py-1 rounded border truncate">
                  {n.bridge_url || '未配置 Bridge URL'}
                </div>
                {n.last_error && <div className="text-[11px] text-rose-500 truncate">{n.last_error}</div>}

                <div className="flex flex-wrap gap-1.5 pt-1">
                  <button onClick={() => handleDeploy(n.node_id)} className="inline-flex items-center gap-1 px-2 py-1 rounded bg-indigo-600 text-white font-semibold cursor-pointer">
                    <Rocket className="w-3 h-3" /> 自动部署
                  </button>
                  <button onClick={() => handleManualConnect(n)} className="inline-flex items-center gap-1 px-2 py-1 rounded border cursor-pointer">
                    <Link2 className="w-3 h-3" /> 手动连Token
                  </button>
                  <button onClick={() => handleCopyDeploy(n.deploy_profile || 'h3_pika_hybrid_int8', n.bridge_token || '')} className="inline-flex items-center gap-1 px-2 py-1 rounded border cursor-pointer">
                    <Copy className="w-3 h-3" /> 脚本
                  </button>
                  <button onClick={() => handleProbe(n.node_id)} disabled={probingId === n.node_id} className="inline-flex items-center gap-1 px-2 py-1 rounded bg-cyan-50 text-cyan-700 cursor-pointer">
                    <Activity className={`w-3 h-3 ${probingId === n.node_id ? 'animate-spin' : ''}`} /> 探测
                  </button>
                  <button onClick={() => handleShutdownNode(n.node_id)} className="ml-auto inline-flex items-center gap-1 px-2 py-1 rounded bg-rose-50 text-rose-700 border border-rose-200 cursor-pointer">
                    <Power className="w-3 h-3" /> 停机
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Live Queue & Logs Drawer */}
      <div className="shrink-0 border-t border-slate-200 dark:border-slate-800 bg-slate-900 text-slate-200">
        <div onClick={() => setShowQueue((v) => !v)} className="px-4 py-1.5 flex items-center justify-between cursor-pointer hover:bg-slate-800">
          <div className="flex items-center gap-2">
            {showQueue ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronUp className="w-3.5 h-3.5" />}
            <span className="font-semibold text-cyan-300">Colab 队列与实时日志</span>
            <span className="text-slate-400">
              待跑 {queueState?.queued_count || 0} · 运行 {queueState?.running_count || 0} · 完成 {queueState?.done_count || 0} · 失败 {queueState?.failed_count || 0}
            </span>
          </div>
          {(queueState?.queued_count > 0 || queueState?.running_count > 0) && (
            <button
              onClick={(e) => { e.stopPropagation(); api.colabQueueCancel().then(load); }}
              className="px-2 py-0.5 rounded bg-rose-600 text-white text-[11px] cursor-pointer"
            >取消队列</button>
          )}
        </div>
        {showQueue && (
          <div className="max-h-32 overflow-y-auto px-4 py-2 bg-slate-950 font-mono text-[11px] space-y-0.5">
            {(queueState?.logs || []).map((lg: any, i: number) => <div key={i}><span className="text-slate-500 mr-2">[{lg.ts}]</span>{lg.text}</div>)}
            {(!queueState?.logs || queueState.logs.length === 0) && <div className="text-slate-500">暂无日志</div>}
          </div>
        )}
      </div>

      {/* Node Upsert Modal */}
      {editing && (
        <div onClick={() => setEditing(null)} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
          <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 rounded-2xl border w-full max-w-lg p-4 space-y-3">
            <div className="flex items-center justify-between font-bold text-sm">
              <span>{editing.node_id ? '编辑 Colab 节点' : '新增 Colab 节点'}</span>
              <button onClick={() => setEditing(null)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <input value={editing.name || ''} onChange={(e) => setEditing({ ...editing, name: e.target.value })} placeholder="节点名" className="px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
              <select value={editing.account_tier || 'Pro'} onChange={(e) => setEditing({ ...editing, account_tier: e.target.value })} className="px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800">
                {['Free', 'Pro', 'Pro+', 'Ultra'].map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
              <select value={editing.profile_id || ''} onChange={(e) => setEditing({ ...editing, profile_id: e.target.value })} className="px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800">
                <option value="">（可选）绑定浏览器分身</option>
                {profiles.map((p) => <option key={p.id} value={p.id}>{p.display_name || p.id}</option>)}
              </select>
              <input value={editing.deploy_profile || ''} onChange={(e) => setEditing({ ...editing, deploy_profile: e.target.value })} placeholder="引擎包" className="px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
            </div>
            <input value={editing.bridge_url || ''} onChange={(e) => setEditing({ ...editing, bridge_url: e.target.value })} placeholder="Bridge URL" className="w-full px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
            <input value={editing.colab_notebook_url || ''} onChange={(e) => setEditing({ ...editing, colab_notebook_url: e.target.value })} placeholder="Colab Notebook URL" className="w-full px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
            <div className="flex justify-end gap-2">
              <button onClick={() => setEditing(null)} className="px-3 py-1.5 rounded border cursor-pointer">取消</button>
              <button onClick={async () => { await api.colabUpsertNode(editing); setEditing(null); await load(); }} className="px-4 py-1.5 rounded bg-cyan-600 text-white font-semibold cursor-pointer">保存节点</button>
            </div>
          </div>
        </div>
      )}

      {/* Engine Pack Manager Modal */}
      {showPacks && (
        <div onClick={() => setShowPacks(false)} className="fixed inset-0 z-50 bg-black/65 flex items-center justify-center p-4">
          <div onClick={(e) => e.stopPropagation()} className="bg-white dark:bg-slate-900 rounded-2xl border w-full max-w-3xl max-h-[85vh] flex flex-col overflow-hidden">
            <div className="px-4 py-3 border-b flex items-center justify-between font-bold text-sm">
              <span>🧰 Colab 引擎包管理器</span>
              <button onClick={() => setShowPacks(false)} className="cursor-pointer"><X className="w-4 h-4" /></button>
            </div>
            <div className="flex-1 overflow-y-auto p-4 space-y-3">
              <div className="space-y-1.5">
                <div className="font-bold">已注册引擎包 ({overview?.engine_packs.length || 0})</div>
                {(overview?.engine_packs || []).map((pk: any) => (
                  <div key={pk.id || pk.pack_id} className="px-3 py-2 rounded-lg border flex items-center justify-between">
                    <div>
                      <span className="font-bold">{pk.name || pk.id}</span>
                      <span className="ml-2 text-[10px] text-slate-400">{pk.id}</span>
                    </div>
                    {!pk.builtin && (
                      <button onClick={() => api.colabDeletePack(pk.id).then(load)} className="text-rose-500 cursor-pointer"><Trash2 className="w-3.5 h-3.5" /></button>
                    )}
                  </div>
                ))}
              </div>
              <div className="p-3 rounded-xl border space-y-2">
                <div className="font-bold">导入 ComfyUI 工作流 JSON 解析</div>
                <input value={packName} onChange={(e) => setPackName(e.target.value)} placeholder="自定义引擎包名称..." className="w-full px-2.5 py-1.5 rounded border bg-slate-50 dark:bg-slate-800" />
                <textarea rows={6} value={packJsonText} onChange={(e) => setPackJsonText(e.target.value)} placeholder="粘贴 ComfyUI UI/API JSON..." className="w-full p-2 rounded border bg-slate-50 dark:bg-slate-950 font-mono" />
                <div className="flex gap-2">
                  <button
                    onClick={async () => {
                      try {
                        const wf = JSON.parse(packJsonText);
                        const r = await api.colabAnalyzeJson(wf, packName.trim());
                        setAnalyzedPack(r.analysis);
                        pushToast('解析成功！', 'success');
                      } catch (e: any) {
                        pushToast(`解析失败: ${e.message}`, 'error');
                      }
                    }}
                    className="px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold cursor-pointer"
                  >解析 JSON</button>
                  {analyzedPack && (
                    <button
                      onClick={async () => {
                        await api.colabSavePack({ ...analyzedPack, name: packName.trim() || analyzedPack.name || 'Custom Pack' });
                        pushToast('已保存自定义引擎包！', 'success');
                        setAnalyzedPack(null);
                        setPackJsonText('');
                        await load();
                      }}
                      className="px-3 py-1.5 rounded bg-emerald-600 text-white font-semibold cursor-pointer"
                    >保存为引擎包</button>
                  )}
                </div>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
