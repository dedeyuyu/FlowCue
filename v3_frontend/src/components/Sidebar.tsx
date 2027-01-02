import React from 'react';
import {
  BookOpen,
  Clapperboard,
  Cpu,
  Download,
  ExternalLink,
  Eye,
  Film,
  FolderKanban,
  Globe,
  Image as ImageIcon,
  Layers,
  Moon,
  Music,
  Package,
  Palette,
  PanelLeftClose,
  PanelLeftOpen,
  PlayCircle,
  Plug,
  Radio,
  RefreshCw,
  Rocket,
  Settings,
  Sparkles,
  Sun,
} from 'lucide-react';
import { useAppStore } from '../store/useAppStore';
import type { TabId } from '../lib/types';
import { api } from '../lib/api';

interface NavItem {
  id: TabId;
  label: string;
  icon: React.ReactNode;
  ready?: boolean;
}

const NAV_SECTIONS: { title: string; items: NavItem[] }[] = [
  {
    title: '工作区与审核',
    items: [
      { id: 'projects', label: '项目管理', icon: <FolderKanban className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'quick_review', label: '快速审核', icon: <Eye className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'batch_reels', label: '批量 Reels', icon: <Layers className="w-4 h-4 shrink-0" />, ready: true },
    ],
  },
  {
    title: 'AI 创作工厂',
    items: [
      { id: 'story_video', label: '故事视频', icon: <Clapperboard className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'auto_image', label: '全自动生图', icon: <ImageIcon className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'composer', label: '极速拼接', icon: <Film className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'atlas', label: '创作图鉴', icon: <BookOpen className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'music_library', label: '音乐与配乐库', icon: <Music className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'batch_gen', label: '批量生成', icon: <Rocket className="w-4 h-4 shrink-0" />, ready: true },
    ],
  },
  {
    title: '算力与全局托管',
    items: [
      { id: 'hosted', label: '全局托管', icon: <Radio className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'browser_manager', label: '浏览器管理', icon: <Globe className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'colab', label: 'Colab 算力', icon: <Cpu className="w-4 h-4 shrink-0" />, ready: true },
    ],
  },
  {
    title: '帮助与教程',
    items: [
      { id: 'tutorials', label: '使用教程', icon: <PlayCircle className="w-4 h-4 shrink-0" />, ready: true },
      { id: 'skill_pack', label: '技能包', icon: <Package className="w-4 h-4 shrink-0" />, ready: true },
    ],
  },
];

export const Sidebar: React.FC = () => {
  const {
    activeTab,
    setActiveTab,
    darkMode,
    toggleDarkMode,
    sidebarCollapsed,
    toggleSidebarCollapsed,
    openModal,
    coreVersion,
    backendOnline,
    gateway,
    mcpBridge,
    setGateway,
    pushToast,
  } = useAppStore();

  const handleToggleDark = () => {
    const nextDark = !darkMode;
    toggleDarkMode();
    api.saveUnifiedSettings({ theme_mode: nextDark ? 'dark' : 'light' }).catch(() => {});
  };

  const handleRetryGateway = async () => {
    try {
      const res = await api.retryPluginGateway();
      setGateway(res.gateway);
      if (res.ok) {
        pushToast('插件网关 ws://127.0.0.1:18188 已接管成功', 'success');
      } else {
        pushToast(res.gateway.last_error || '端口 18188 仍被旧版 FlowCue 占用', 'warn');
      }
    } catch (e: any) {
      pushToast(`重试失败: ${e.message}`, 'error');
    }
  };

  const handleOpenLegacy = async () => {
    try {
      const res = await api.launchLegacyApp();
      if (res.ok) {
        pushToast('已启动经典版 FlowCue，双版本数据完全互通', 'info');
      } else {
        pushToast(res.error || '未找到经典版程序', 'error');
      }
    } catch (e: any) {
      pushToast(`启动失败: ${e.message}`, 'error');
    }
  };

  const gwOk = gateway.status === 'listening';

  return (
    <aside
      className={`${sidebarCollapsed ? 'w-16' : 'w-56'} shrink-0 h-full flex flex-col border-r border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 select-none transition-all duration-150`}
    >
      {/* Brand header */}
      <div className="px-3 py-3 flex items-center justify-between border-b border-slate-100 dark:border-slate-800">
        {!sidebarCollapsed && (
          <div className="flex items-center gap-2 min-w-0">
            <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-blue-600 to-indigo-600 text-white flex items-center justify-center shadow-sm shrink-0">
              <Sparkles className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <div className="text-sm font-bold text-slate-900 dark:text-white leading-tight flex items-center gap-1">
                FlowCue
                <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded-md bg-blue-50 text-blue-600 dark:bg-blue-950 dark:text-blue-300">
                  v3.0
                </span>
              </div>
              <div className="text-[10px] text-slate-400 leading-tight truncate">{coreVersion}</div>
            </div>
          </div>
        )}
        <button
          onClick={toggleSidebarCollapsed}
          title={sidebarCollapsed ? '展开侧栏' : '折叠侧栏'}
          className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer mx-auto"
        >
          {sidebarCollapsed ? <PanelLeftOpen className="w-4 h-4" /> : <PanelLeftClose className="w-4 h-4" />}
        </button>
      </div>

      {/* Navigation */}
      <nav className="flex-1 overflow-y-auto px-2 py-2.5 space-y-3">
        {NAV_SECTIONS.map((sec) => (
          <div key={sec.title}>
            {!sidebarCollapsed && (
              <div className="px-2.5 mb-1 text-[10px] font-semibold text-slate-400 dark:text-slate-500 tracking-wide">
                {sec.title}
              </div>
            )}
            <div className="space-y-0.5">
              {sec.items.map((item) => {
                const active = activeTab === item.id;
                return (
                  <button
                    key={item.id}
                    onClick={() => setActiveTab(item.id)}
                    title={sidebarCollapsed ? item.label : undefined}
                    className={`w-full flex items-center ${sidebarCollapsed ? 'justify-center px-1' : 'justify-between px-2.5'} py-2 rounded-lg text-[13px] transition-colors cursor-pointer ${
                      active
                        ? 'bg-slate-900 text-white dark:bg-blue-600 dark:text-white font-semibold shadow-xs'
                        : 'text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800'
                    }`}
                  >
                    <span className="flex items-center gap-2.5 truncate">
                      {item.icon}
                      {!sidebarCollapsed && <span className="truncate">{item.label}</span>}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </nav>

      {/* Bottom status & global controls */}
      <div className="p-2 border-t border-slate-100 dark:border-slate-800 space-y-1.5 text-xs">
        {!sidebarCollapsed && (
          <div className="rounded-lg bg-slate-50 dark:bg-slate-800/70 p-2 space-y-1">
            <div className="flex items-center justify-between">
              <span className="text-slate-500 dark:text-slate-400">Core 引擎</span>
              <span className={`font-medium flex items-center gap-1 ${backendOnline ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'}`}>
                <span className={`w-2 h-2 rounded-full ${backendOnline ? 'bg-emerald-500' : 'bg-rose-500 animate-pulse'}`} />
                {backendOnline ? '在线' : '重连中'}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-500 dark:text-slate-400">插件网关</span>
              {gwOk ? (
                <span className="font-medium text-emerald-600 dark:text-emerald-400">
                  :18188 ({gateway.online_total})
                </span>
              ) : (
                <button
                  onClick={handleRetryGateway}
                  title={gateway.last_error || '点击尝试接管 18188 端口'}
                  className="flex items-center gap-1 text-amber-600 dark:text-amber-400 hover:underline font-medium cursor-pointer"
                >
                  <RefreshCw className="w-3 h-3" />
                  旧版占用
                </button>
              )}
            </div>
            <button
              onClick={() => openModal('mcp_config')}
              className="w-full flex items-center justify-between hover:opacity-80 cursor-pointer pt-0.5"
            >
              <span className="text-slate-500 dark:text-slate-400 flex items-center gap-1">
                <Plug className="w-3 h-3 text-cyan-600" /> MCP 桥接
              </span>
              <span className={`font-medium ${mcpBridge.online ? 'text-cyan-600 dark:text-cyan-400' : 'text-slate-400'}`}>
                {mcpBridge.online ? `:${mcpBridge.port}` : '待命'}
              </span>
            </button>
          </div>
        )}

        <div className={`grid ${sidebarCollapsed ? 'grid-cols-1' : 'grid-cols-3'} gap-1`}>
          <button
            onClick={() => openModal('unified_settings', 0)}
            title="统一设置中心"
            className="flex items-center justify-center gap-1 py-1.5 px-1 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <Settings className="w-3.5 h-3.5" />
            {!sidebarCollapsed && <span>设置</span>}
          </button>
          <button
            onClick={() => openModal('presets')}
            title="模板与运镜预设管理"
            className="flex items-center justify-center gap-1 py-1.5 px-1 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <Palette className="w-3.5 h-3.5 text-amber-500" />
            {!sidebarCollapsed && <span>预设</span>}
          </button>
          <button
            onClick={() => openModal('update_runtime')}
            title="检查更新 / 插件同步 / 运行环境体检"
            className="flex items-center justify-center gap-1 py-1.5 px-1 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <Download className="w-3.5 h-3.5 text-blue-500" />
            {!sidebarCollapsed && <span>更新</span>}
          </button>
        </div>

        <div className={`flex items-center gap-1 ${sidebarCollapsed ? 'flex-col' : ''}`}>
          <button
            onClick={handleOpenLegacy}
            title="并行打开经典 PyQt6 版（全部模块可用，数据目录 100% 共享）"
            className="flex-1 w-full flex items-center justify-center gap-1 py-1.5 px-2 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer"
          >
            <ExternalLink className="w-3.5 h-3.5" />
            {!sidebarCollapsed && <span>经典版</span>}
          </button>
          <button
            onClick={handleToggleDark}
            title="切换浅色 / 暗色主题（与经典版互通）"
            className={`${sidebarCollapsed ? 'w-full flex justify-center' : ''} p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer`}
          >
            {darkMode ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
          </button>
        </div>
      </div>
    </aside>
  );
};
