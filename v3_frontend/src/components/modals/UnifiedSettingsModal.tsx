import React, { useEffect, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  Bot,
  Clapperboard,
  FolderOpen,
  Image as ImageIcon,
  Plus,
  Puzzle,
  RefreshCw,
  RotateCcw,
  Save,
  Settings,
  Sliders,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../../lib/api';
import { useAppStore } from '../../store/useAppStore';

const TABS = [
  { id: 0, label: '目录路径', icon: <FolderOpen className="w-3.5 h-3.5" /> },
  { id: 1, label: 'AI 引擎与 MCP', icon: <Bot className="w-3.5 h-3.5" /> },
  { id: 2, label: '全自动生图', icon: <ImageIcon className="w-3.5 h-3.5" /> },
  { id: 3, label: '故事与剪辑规则', icon: <Clapperboard className="w-3.5 h-3.5" /> },
  { id: 4, label: '口播规则与外观', icon: <Sliders className="w-3.5 h-3.5" /> },
  { id: 5, label: 'AI 技能配置', icon: <Puzzle className="w-3.5 h-3.5" /> },
];

const DIR_FIELDS: [string, string][] = [
  ['base_path', '口播项目管理根目录'],
  ['story_root_dir', '故事视频根目录'],
  ['story_export_root_dir', '故事成片归位上传目录'],
  ['story_adopt_root_dir', '故事浏览器下载回收目录'],
  ['gpt_projects_root_dir', '全自动生图项目根目录'],
  ['batch_generate_dir', '批量生成输出目录'],
  ['batch_browser_download_dir', '批量浏览器下载目录'],
  ['atlas_root_dir', '创作图鉴存储根目录'],
  ['bgm_library_dir', '本地音乐库目录'],
  ['reels_title_cards_dir', 'Reels 标题卡目录'],
  ['reels_phone_cards_dir', 'Reels 电话卡目录'],
  ['duet_viral_library_dir', '合拍原视频库目录'],
  ['duet_workspace_dir', '合拍工作与导出目录'],
];

const SPEECH_LANGUAGES = [
  ['es', '西班牙语 (Spanish)'],
  ['en', '英语 (English)'],
  ['zh', '中文 (Chinese)'],
  ['pt', '葡萄牙语 (Portuguese)'],
  ['fr', '法语 (French)'],
  ['de', '德语 (German)'],
  ['it', '意大利语 (Italian)'],
  ['ro', '罗马尼亚语 (Romanian)'],
  ['el', '希腊语 (Greek)'],
  ['uk', '乌克兰语 (Ukrainian)'],
  ['ru', '俄语 (Russian)'],
  ['ja', '日语 (Japanese)'],
  ['ko', '韩语 (Korean)'],
  ['ar', '阿拉伯语 (Arabic)'],
  ['ne', '尼泊尔语 (Nepali)'],
  ['hi', '印地语 (Hindi)'],
  ['auto', '自动检测 (auto)'],
];

export const UnifiedSettingsModal: React.FC<{ initialTab?: number; onClose: () => void }> = ({
  initialTab = 0,
  onClose,
}) => {
  const { pushToast, setDarkMode, setUiScale, openModal } = useAppStore();
  const [tab, setTab] = useState(initialTab);
  const [cfg, setCfg] = useState<Record<string, any> | null>(null);
  const [saving, setSaving] = useState(false);

  // AGY probe / models
  const [probeMsg, setProbeMsg] = useState('');
  const [models, setModels] = useState<string[]>([]);
  const [agyInfo, setAgyInfo] = useState<{ installed: boolean; agy_path: string; install_cmd: string; login_cmd: string } | null>(null);

  // Skills tab state
  const [skillsData, setSkillsData] = useState<{
    skills_dir: string;
    available_skills: any[];
    stages: any[];
    external_skills: string[];
  } | null>(null);
  const [activeStage, setActiveStage] = useState('');
  const [skillFilter, setSkillFilter] = useState('');

  const loadSkills = async () => {
    try {
      const sk = await api.agyGetSkills();
      setSkillsData(sk);
      if (!activeStage && sk.stages?.length) setActiveStage(sk.stages[0].stage);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    api.getUnifiedSettings()
      .then((res) => setCfg(res))
      .catch((e) => pushToast(`读取设置失败: ${e.message}`, 'error'));
    api.agyInstallInfo()
      .then((info) => setAgyInfo(info))
      .catch(() => {});
    loadSkills();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const setField = (k: string, v: any) => setCfg((prev) => ({ ...(prev || {}), [k]: v }));
  const setNested = (group: string, k: string, v: any) =>
    setCfg((prev) => ({ ...(prev || {}), [group]: { ...(prev?.[group] || {}), [k]: v } }));

  const pickFolder = async (field: string, label: string) => {
    const picked = window.flowcueNative?.pickFolder
      ? await window.flowcueNative.pickFolder({ title: `选择${label}`, defaultPath: cfg?.[field] || undefined })
      : [];
    if (picked[0]) setField(field, picked[0]);
  };

  const handleSave = async () => {
    if (!cfg) return;
    setSaving(true);
    try {
      const res = await api.saveUnifiedSettings(cfg);
      setCfg(res.settings);
      if (res.settings.theme_mode === 'dark' || res.settings.theme_mode === 'light') {
        setDarkMode(res.settings.theme_mode === 'dark');
      }
      const scale = Number(res.settings.ui_scale || 1.0);
      if (Number.isFinite(scale) && scale > 0) {
        setUiScale(scale);
        await window.flowcueNative?.setZoomFactor?.(scale);
      }
      pushToast('✅ 统一设置已保存并与经典版同步', 'success');
    } catch (e: any) {
      pushToast(`保存失败: ${e.message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const currentStageObj = skillsData?.stages?.find((s) => s.stage === activeStage) || null;
  const boundSkills: string[] = currentStageObj?.skills || [];
  const filteredSkills = (skillsData?.available_skills || []).filter((sk) => {
    const q = skillFilter.trim().toLowerCase();
    if (!q) return true;
    return `${sk.name || ''} ${sk.id || ''} ${sk.description || ''}`.toLowerCase().includes(q);
  });

  const updateStageSkillList = async (nextList: string[]) => {
    if (!activeStage) return;
    await api.agySaveStageSkills({ stage: activeStage, skills: nextList });
    await loadSkills();
  };

  const renderRuleTable = (key: 'char_duration_rules' | 'duration_points_rules' | 'duration_points_rules_360p', col1: string, col2: string) => {
    const rows: any[] = Array.isArray(cfg?.[key]) ? cfg![key] : [];
    const getPair = (r: any): [any, any] => {
      if (Array.isArray(r)) return [r[0], r[1]];
      if (key === 'char_duration_rules') return [r.max_chars ?? r.chars ?? 0, r.duration ?? 0];
      return [r.duration ?? 0, r.points ?? 0];
    };
    const setPair = (idx: number, a: number, b: number) => {
      const next = rows.map((r, i) => {
        if (i !== idx) return r;
        if (Array.isArray(r)) return [a, b];
        if (key === 'char_duration_rules') return { ...r, max_chars: a, duration: b };
        return { ...r, duration: a, points: b };
      });
      setField(key, next);
    };
    const addRow = () => {
      const sample = rows[0];
      const nr = Array.isArray(sample) ? [0, 0] : key === 'char_duration_rules' ? { max_chars: 120, duration: 8 } : { duration: 8, points: 10 };
      setField(key, [...rows, nr]);
    };
    return (
      <div className="space-y-1.5 rounded-xl border border-slate-200 dark:border-slate-800 p-2.5">
        <div className="flex items-center justify-between">
          <span className="font-semibold text-[11px]">{col1} → {col2}</span>
          <button onClick={addRow} className="inline-flex items-center gap-0.5 text-[11px] text-blue-600 cursor-pointer"><Plus className="w-3 h-3" /> 添加档位</button>
        </div>
        <div className="space-y-1 max-h-40 overflow-y-auto">
          {rows.map((r, i) => {
            const [a, b] = getPair(r);
            return (
              <div key={i} className="flex items-center gap-1.5">
                <input type="number" value={a} onChange={(e) => setPair(i, Number(e.target.value), Number(b))} className="flex-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                <span>→</span>
                <input type="number" value={b} onChange={(e) => setPair(i, Number(a), Number(e.target.value))} className="flex-1 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                <button onClick={() => setField(key, rows.filter((_, j) => j !== i))} className="p-1 text-rose-500 cursor-pointer"><Trash2 className="w-3 h-3" /></button>
              </div>
            );
          })}
        </div>
      </div>
    );
  };

  return (
    <div onClick={onClose} className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4">
      <div
        onClick={(e) => e.stopPropagation()}
        className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-2xl w-full max-w-5xl h-[88vh] flex flex-col overflow-hidden shadow-2xl text-xs"
      >
        {/* Header */}
        <div className="px-5 py-3 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2 font-bold text-sm">
            <Settings className="w-4 h-4 text-blue-600" />
            <span>统一设置中心（与经典版 .app_config.json 100% 互通）</span>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Tabs */}
        <div className="px-4 py-2 border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 flex flex-wrap gap-1">
          {TABS.map((t) => (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-semibold cursor-pointer ${
                tab === t.id ? 'bg-slate-900 text-white dark:bg-blue-600' : 'text-slate-600 dark:text-slate-300 hover:bg-slate-200/70 dark:hover:bg-slate-800'
              }`}
            >
              {t.icon} {t.label}
            </button>
          ))}
        </div>

        {/* Content */}
        <div className="flex-1 min-h-0 overflow-y-auto p-5">
          {!cfg ? (
            <div className="text-center py-12 text-slate-400">正在加载配置...</div>
          ) : tab === 0 ? (
            <div className="space-y-2.5">
              {DIR_FIELDS.map(([key, label]) => (
                <div key={key} className="flex items-center gap-2">
                  <span className="w-44 shrink-0 font-semibold text-slate-600 dark:text-slate-300">{label}</span>
                  <input
                    value={String(cfg[key] || '')}
                    onChange={(e) => setField(key, e.target.value)}
                    className="flex-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono text-[11px]"
                  />
                  <button onClick={() => pickFolder(key, label)} className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer">
                    选择
                  </button>
                  <button
                    disabled={!cfg[key]}
                    onClick={() => cfg[key] && window.flowcueNative?.revealPath?.(String(cfg[key]))}
                    className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40 cursor-pointer"
                  >
                    打开
                  </button>
                </div>
              ))}
            </div>
          ) : tab === 1 ? (
            <div className="space-y-4">
              <div className="flex flex-wrap gap-2">
                <button
                  onClick={async () => {
                    const r = await api.agyProbe();
                    setProbeMsg(r.installed ? `✅ 已安装: ${r.version} (${r.binary}) · MCP: ${r.mcp_registered ? '已接入' : '未接入'}` : `❌ ${r.error}`);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-indigo-600 text-white font-semibold cursor-pointer"
                >
                  🩺 一键体检 agy
                </button>
                <button
                  onClick={async () => {
                    const r = await api.agyRegisterMcp();
                    setProbeMsg(r.ok ? `✅ 已接入 FlowCue MCP: ${r.output}` : `❌ ${r.output}`);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-cyan-600 text-white font-semibold cursor-pointer"
                >
                  🔌 一键接入 FlowCue MCP
                </button>
                <button
                  onClick={async () => {
                    const r = await api.agyListModels();
                    if (r.ok) {
                      setModels(r.models);
                      pushToast(`已刷新 ${r.models.length} 个可用模型`, 'success');
                    } else pushToast(r.error || '刷新模型失败', 'warn');
                  }}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  <RefreshCw className="w-3.5 h-3.5" /> 刷新模型列表
                </button>
                <button onClick={() => openModal('mcp_config')} className="px-3 py-1.5 rounded-lg border border-cyan-300 text-cyan-700 dark:text-cyan-300 cursor-pointer">
                  打开 MCP 详情配置
                </button>
                <button
                  onClick={async () => {
                    const info = agyInfo || (await api.agyInstallInfo());
                    setAgyInfo(info);
                    if (info.install_cmd) {
                      await navigator.clipboard.writeText(info.install_cmd);
                      pushToast('已复制 agy 安装命令，请在 PowerShell 中运行', 'success');
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg border border-emerald-300 text-emerald-700 dark:text-emerald-300 cursor-pointer"
                >
                  📋 复制 agy 安装指令
                </button>
                <button
                  onClick={async () => {
                    const info = agyInfo || (await api.agyInstallInfo());
                    setAgyInfo(info);
                    if (info.login_cmd) {
                      await navigator.clipboard.writeText(info.login_cmd);
                      pushToast('已复制 agy 登录终端指令，请在终端中运行', 'success');
                    }
                  }}
                  className="px-3 py-1.5 rounded-lg border border-amber-300 text-amber-700 dark:text-amber-300 cursor-pointer"
                >
                  🔑 复制 agy 登录指令
                </button>
              </div>
              {agyInfo && (
                <div className="p-2.5 rounded-xl bg-slate-50 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 text-[11px] font-mono space-y-1">
                  <div>状态：{agyInfo.installed ? `✅ 已安装 (${agyInfo.agy_path || 'PATH'})` : '⚠️ 未检测到 agy CLI'}</div>
                  <div className="text-slate-500 truncate">安装：{agyInfo.install_cmd}</div>
                  <div className="text-slate-500 truncate">登录：{agyInfo.login_cmd}</div>
                </div>
              )}
              {probeMsg && <div className="p-2.5 rounded-xl bg-slate-100 dark:bg-slate-800 font-mono text-[11px]">{probeMsg}</div>}

              <div className="grid grid-cols-2 gap-3">
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">agy CLI 路径（留空自动探测）</span>
                  <input value={cfg.agy?.agy_cli_path || ''} onChange={(e) => setNested('agy', 'agy_cli_path', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">默认模型</span>
                  <div className="flex gap-1.5">
                    <input value={cfg.agy?.model || ''} onChange={(e) => setNested('agy', 'model', e.target.value)} placeholder="留空使用默认" className="flex-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                    {models.length > 0 && (
                      <select onChange={(e) => e.target.value && setNested('agy', 'model', e.target.value)} className="px-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                        <option value="">选择</option>
                        {models.map((m) => <option key={m} value={m}>{m}</option>)}
                      </select>
                    )}
                  </div>
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">AI 队列并发数 (1~5)</span>
                  <input type="number" min={1} max={5} value={cfg.agy?.max_concurrency ?? 1} onChange={(e) => setNested('agy', 'max_concurrency', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">单阶段超时秒数 (0=不限时)</span>
                  <input type="number" min={0} max={14400} value={cfg.agy?.stage_timeout_sec ?? 0} onChange={(e) => setNested('agy', 'stage_timeout_sec', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </label>
              </div>
              <label className="inline-flex items-center gap-2 cursor-pointer">
                <input type="checkbox" checked={Boolean(cfg.agy?.auto_approve_permissions ?? true)} onChange={(e) => setNested('agy', 'auto_approve_permissions', e.target.checked)} className="accent-indigo-600" />
                自动放行工具权限（无人值守批量执行）
              </label>
              <div className="grid grid-cols-1 gap-2.5 pt-2 border-t border-slate-200 dark:border-slate-800">
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">Google Drive Cookies 文件路径</span>
                  <input value={cfg.gdrive_cookies_file || ''} onChange={(e) => setField('gdrive_cookies_file', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">社媒参考视频下载 Cookies 文件路径</span>
                  <input value={cfg.ref_download_cookies_file || ''} onChange={(e) => setField('ref_download_cookies_file', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">参考视频下载代理（可选）</span>
                  <input value={cfg.ref_download_proxy || ''} onChange={(e) => setField('ref_download_proxy', e.target.value)} placeholder="http://127.0.0.1:7890" className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono" />
                </label>
              </div>
            </div>
          ) : tab === 2 ? (
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="font-semibold text-slate-500">GPT 额度模式</span>
                <select value={cfg.gpt_settings?.gpt_quota_mode === 'fixed_cap' ? 'fixed' : (cfg.gpt_settings?.gpt_quota_mode || 'feedback')} onChange={(e) => setNested('gpt_settings', 'gpt_quota_mode', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                  <option value="feedback">反馈检测（推荐）</option>
                  <option value="fixed">固定上限</option>
                </select>
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-500">每账号固定上限</span>
                <input type="number" min={1} max={20} value={cfg.gpt_settings?.max_tasks_per_account ?? 3} onChange={(e) => setNested('gpt_settings', 'max_tasks_per_account', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-500">并行窗口数</span>
                <input type="number" min={1} max={20} value={cfg.gpt_settings?.batch_concurrency ?? 3} onChange={(e) => setNested('gpt_settings', 'batch_concurrency', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-500">单图超时 (秒)</span>
                <input type="number" min={60} max={900} value={cfg.gpt_settings?.task_timeout_sec ?? 300} onChange={(e) => setNested('gpt_settings', 'task_timeout_sec', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-500">参考图上传超时 (秒)</span>
                <input type="number" min={30} max={900} value={cfg.gpt_settings?.upload_timeout_sec ?? 180} onChange={(e) => setNested('gpt_settings', 'upload_timeout_sec', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-500">成图加载缓冲 (秒)</span>
                <input type="number" min={10} max={300} value={cfg.gpt_settings?.image_load_grace_sec ?? 45} onChange={(e) => setNested('gpt_settings', 'image_load_grace_sec', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-500">普通号连败冷却 / Pro 连败冷却</span>
                <div className="flex gap-2">
                  <input type="number" min={1} max={20} value={cfg.gpt_settings?.max_consecutive_fails ?? 3} onChange={(e) => setNested('gpt_settings', 'max_consecutive_fails', Number(e.target.value))} className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                  <input type="number" min={1} max={30} value={cfg.gpt_settings?.pro_max_consecutive_fails ?? 6} onChange={(e) => setNested('gpt_settings', 'pro_max_consecutive_fails', Number(e.target.value))} className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </div>
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-500">失败自动重试轮数</span>
                <input type="number" min={0} max={10} value={cfg.gpt_settings?.auto_retry_rounds ?? 1} onChange={(e) => setNested('gpt_settings', 'auto_retry_rounds', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
              </label>
              <label className="col-span-2 inline-flex items-center gap-2 cursor-pointer pt-1">
                <input type="checkbox" checked={Boolean(cfg.gpt_settings?.auto_collage_over_3 ?? true)} onChange={(e) => setNested('gpt_settings', 'auto_collage_over_3', e.target.checked)} className="accent-blue-600" />
                超 3 张参考图自动拼图上传
              </label>
            </div>
          ) : tab === 3 ? (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-3">
                <label className="space-y-1 col-span-2">
                  <span className="font-semibold text-slate-500">Muse Google 派单表格链接</span>
                  <input value={cfg.muse_sheet_url || ''} onChange={(e) => setField('muse_sheet_url', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">Muse 工作表分页名</span>
                  <input value={cfg.muse_sheet_tab || '故事视频'} onChange={(e) => setField('muse_sheet_tab', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">Muse 冷却小时数 / 轮询分钟</span>
                  <div className="flex gap-2">
                    <input type="number" min={1} max={168} value={cfg.muse_cooldown_hours ?? 24} onChange={(e) => setField('muse_cooldown_hours', Number(e.target.value))} className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                    <input type="number" min={1} max={120} value={cfg.muse_sheet_poll_minutes ?? 5} onChange={(e) => setField('muse_sheet_poll_minutes', Number(e.target.value))} className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                  </div>
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">故事 Flow 单号最大积分</span>
                  <input type="number" min={10} max={500} value={cfg.story_flow_max_points ?? 50} onChange={(e) => setField('story_flow_max_points', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">Dola 冷却天数</span>
                  <input type="number" min={1} max={30} value={cfg.dola_cooldown_days ?? 7} onChange={(e) => setField('dola_cooldown_days', Number(e.target.value))} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                </label>
              </div>
              <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-2.5">
                <div className="font-bold text-sm">全局 AI 极速剪辑通用要求</div>
                <div className="flex flex-wrap gap-4">
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={Boolean(cfg.global_edit_rules?.auto_lufs ?? true)} onChange={(e) => setNested('global_edit_rules', 'auto_lufs', e.target.checked)} className="accent-teal-600" />
                    自动响度均衡 Auto-LUFS
                  </label>
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={Boolean(cfg.global_edit_rules?.hw_accel ?? true)} onChange={(e) => setNested('global_edit_rules', 'hw_accel', e.target.checked)} className="accent-teal-600" />
                    启用 GPU 硬件加速编码
                  </label>
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input type="checkbox" checked={Boolean(cfg.global_edit_rules?.watermark_enabled ?? false)} onChange={(e) => setNested('global_edit_rules', 'watermark_enabled', e.target.checked)} className="accent-teal-600" />
                    启用顶层水印 PNG
                  </label>
                </div>
                <textarea
                  rows={5}
                  value={cfg.global_edit_rules?.general_instructions || ''}
                  onChange={(e) => setNested('global_edit_rules', 'general_instructions', e.target.value)}
                  placeholder="每行一条通用后期剪辑指令（会自动合并到 AI 精剪与合拼提示词中）..."
                  className="w-full p-2.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950"
                />
              </div>
            </div>
          ) : tab === 4 ? (
            <div className="space-y-4">
              <div className="grid grid-cols-3 gap-3">
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">界面主题</span>
                  <select value={cfg.theme_mode || 'light'} onChange={(e) => setField('theme_mode', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                    <option value="light">浅色柔光</option>
                    <option value="dark">深曜石暗黑</option>
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">界面整体缩放 ({Math.round(Number(cfg.ui_scale || 1) * 100)}%)</span>
                  <input type="range" min={0.75} max={1.5} step={0.05} value={Number(cfg.ui_scale || 1)} onChange={(e) => setField('ui_scale', Number(e.target.value))} className="w-full accent-blue-600" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">强制断句标记</span>
                  <input value={cfg.forced_split_marker || '///'} onChange={(e) => setField('forced_split_marker', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono" />
                </label>
                <label className="space-y-1 col-span-2">
                  <span className="font-semibold text-slate-500">默认视频模型</span>
                  <div className="flex gap-2">
                    <select value={cfg.default_video_model || ''} onChange={(e) => setField('default_video_model', e.target.value)} className="flex-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                      {(cfg.supported_video_models || []).map((m: string) => <option key={m} value={m}>{m}</option>)}
                    </select>
                    <button
                      onClick={async () => {
                        const r = await api.applyModelDefaults(cfg.default_video_model);
                        setCfg((p) => ({
                          ...(p || {}),
                          char_duration_rules: r.char_duration_rules,
                          duration_points_rules: r.duration_points_rules,
                          duration_points_rules_360p: r.duration_points_rules_360p,
                        }));
                        pushToast('已套用该模型默认分档/积分表', 'info');
                      }}
                      className="px-2.5 py-1 rounded-lg bg-amber-500 text-white font-semibold cursor-pointer shrink-0"
                    >
                      ⚡ 套用默认表
                    </button>
                  </div>
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">语音识别语言</span>
                  <select value={cfg.speech_language || 'es'} onChange={(e) => setField('speech_language', e.target.value)} className="w-full px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                    {SPEECH_LANGUAGES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">默认画幅 / 生成模式</span>
                  <div className="flex gap-2">
                    <select value={cfg.default_aspect_ratio || '9:16'} onChange={(e) => setField('default_aspect_ratio', e.target.value)} className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                      <option value="9:16">9:16</option>
                      <option value="16:9">16:9</option>
                    </select>
                    <select value={cfg.default_generation_mode || 'VIDEO_FRAMES'} onChange={(e) => setField('default_generation_mode', e.target.value)} className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800">
                      <option value="VIDEO_FRAMES">首尾帧</option>
                      <option value="VIDEO_REFERENCES">素材模式</option>
                    </select>
                  </div>
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">气口前/后默认留白 (秒)</span>
                  <div className="flex gap-2">
                    <input type="number" step={0.05} min={0} max={2} value={cfg.breath_pad_before ?? 0.15} onChange={(e) => setField('breath_pad_before', Number(e.target.value))} className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                    <input type="number" step={0.05} min={0} max={2} value={cfg.breath_pad_after ?? 0.15} onChange={(e) => setField('breath_pad_after', Number(e.target.value))} className="flex-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                  </div>
                </label>
                <label className="inline-flex items-center gap-2 cursor-pointer pt-5">
                  <input type="checkbox" checked={Boolean(cfg.enable_end_frame ?? false)} onChange={(e) => setField('enable_end_frame', e.target.checked)} className="accent-blue-600" />
                  默认启用尾帧联动
                </label>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                {renderRuleTable('char_duration_rules', '最大字符数', '秒数')}
                {renderRuleTable('duration_points_rules', '720P 秒数', '积分')}
                {renderRuleTable('duration_points_rules_360p', '360P 秒数', '积分')}
              </div>

              <div className="grid grid-cols-2 gap-3">
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">Gladia API Keys（每行一个）</span>
                  <textarea rows={3} value={Array.isArray(cfg.gladia_api_keys) ? cfg.gladia_api_keys.join('\n') : String(cfg.gladia_api_keys || '')} onChange={(e) => setField('gladia_api_keys', e.target.value)} className="w-full p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono" />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-500">ElevenLabs API Keys（每行一个）</span>
                  <textarea rows={3} value={Array.isArray(cfg.elevenlabs_api_keys) ? cfg.elevenlabs_api_keys.join('\n') : String(cfg.elevenlabs_api_keys || '')} onChange={(e) => setField('elevenlabs_api_keys', e.target.value)} className="w-full p-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 font-mono" />
                </label>
              </div>

              <div className="flex justify-start">
                <button
                  onClick={async () => {
                    const defs = await api.restoreOralDefaults();
                    setCfg((p) => ({ ...(p || {}), ...defs }));
                    pushToast('已填充口播默认规则（点击右下角保存生效）', 'info');
                  }}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  <RotateCcw className="w-3.5 h-3.5" /> 恢复口播默认规则
                </button>
              </div>
            </div>
          ) : (
            <div className="h-full flex flex-col gap-3">
              <div className="flex items-center gap-2">
                <span className="font-semibold text-slate-500 shrink-0">技能库目录：</span>
                <input value={skillsData?.skills_dir || ''} readOnly className="flex-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 font-mono text-[11px]" />
                <button
                  onClick={async () => {
                    const picked = window.flowcueNative?.pickFolder ? await window.flowcueNative.pickFolder({ title: '选择技能库目录' }) : [];
                    if (picked[0]) {
                      await api.agySetSkillsDir(picked[0]);
                      await loadSkills();
                      pushToast('已更新技能库目录', 'success');
                    }
                  }}
                  className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"
                >
                  更改目录
                </button>
                <button onClick={loadSkills} className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer"><RefreshCw className="w-3.5 h-3.5" /></button>
              </div>
              <div className="flex-1 min-h-0 flex gap-3 overflow-hidden">
                <div className="w-64 shrink-0 border border-slate-200 dark:border-slate-800 rounded-xl overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800">
                  {(skillsData?.stages || []).map((st) => (
                    <button
                      key={st.stage}
                      onClick={() => setActiveStage(st.stage)}
                      className={`w-full text-left px-3 py-2 flex items-center justify-between cursor-pointer ${activeStage === st.stage ? 'bg-indigo-50 dark:bg-indigo-950/60 font-semibold text-indigo-700 dark:text-indigo-200' : 'hover:bg-slate-50 dark:hover:bg-slate-800/40'}`}
                    >
                      <span className="truncate">{st.label}</span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-700">{(st.skills || []).length}</span>
                    </button>
                  ))}
                </div>
                <div className="flex-1 min-w-0 flex flex-col border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden">
                  <div className="p-2 border-b border-slate-100 dark:border-slate-800 flex items-center gap-2">
                    <input value={skillFilter} onChange={(e) => setSkillFilter(e.target.value)} placeholder="筛选可用技能..." className="flex-1 px-2.5 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800" />
                    <button
                      onClick={async () => {
                        await api.agySaveStageSkills({ stage: activeStage, reset_default: true });
                        await loadSkills();
                      }}
                      className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 cursor-pointer"
                    >
                      本环节默认
                    </button>
                    <button
                      onClick={async () => {
                        if (!window.confirm('重置全部环节技能绑定为默认？')) return;
                        await api.agySaveStageSkills({ stage: activeStage, reset_all: true });
                        await loadSkills();
                      }}
                      className="px-2 py-1 rounded border border-slate-200 dark:border-slate-700 cursor-pointer"
                    >
                      全部默认
                    </button>
                  </div>
                  <div className="flex-1 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800 p-2 space-y-1">
                    {filteredSkills.map((sk) => {
                      const key = String(sk.name || sk.id || '');
                      const idx = boundSkills.indexOf(key);
                      const checked = idx >= 0;
                      return (
                        <div key={key} className="py-1.5 px-2 rounded-lg flex items-center gap-2 hover:bg-slate-50 dark:hover:bg-slate-800/40">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(e) => {
                              const next = e.target.checked ? [...boundSkills, key] : boundSkills.filter((x) => x !== key);
                              updateStageSkillList(next);
                            }}
                            className="accent-indigo-600"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="font-semibold truncate">{key}</div>
                            {sk.description && <div className="text-[10px] text-slate-400 truncate">{sk.description}</div>}
                          </div>
                          {checked && (
                            <div className="flex items-center gap-0.5 shrink-0">
                              <button
                                disabled={idx <= 0}
                                onClick={() => {
                                  const next = [...boundSkills];
                                  [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
                                  updateStageSkillList(next);
                                }}
                                className="p-0.5 disabled:opacity-30 cursor-pointer"
                              >
                                <ArrowUp className="w-3.5 h-3.5" />
                              </button>
                              <button
                                disabled={idx >= boundSkills.length - 1}
                                onClick={() => {
                                  const next = [...boundSkills];
                                  [next[idx + 1], next[idx]] = [next[idx], next[idx + 1]];
                                  updateStageSkillList(next);
                                }}
                                className="p-0.5 disabled:opacity-30 cursor-pointer"
                              >
                                <ArrowDown className="w-3.5 h-3.5" />
                              </button>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-5 py-3 border-t border-slate-200 dark:border-slate-800 flex justify-end gap-2">
          <button onClick={onClose} className="px-4 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 cursor-pointer">关闭</button>
          <button
            onClick={handleSave}
            disabled={saving || !cfg}
            className="inline-flex items-center gap-1.5 px-5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white font-semibold cursor-pointer"
          >
            <Save className="w-3.5 h-3.5" /> {saving ? '保存中...' : '保存全部设置'}
          </button>
        </div>
      </div>
    </div>
  );
};
