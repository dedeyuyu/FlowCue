import React, { useEffect, useState } from 'react';
import { api, initApiBaseUrl } from './lib/api';
import { coreWs } from './lib/ws';
import { useAppStore } from './store/useAppStore';
import type { TabId } from './lib/types';
import { Sidebar } from './components/Sidebar';
import { GlobalAiQueueBar } from './components/GlobalAiQueueBar';
import { ToastHost } from './components/ToastHost';
import { QuickReviewPage } from './pages/QuickReviewPage';
import { AutoImagePage } from './pages/AutoImagePage';
import { ProjectManagementPage } from './pages/ProjectManagementPage';
import { HostedModePage } from './pages/HostedModePage';
import { BrowserManagerPage } from './pages/BrowserManagerPage';
import { StoryVideoPage } from './pages/StoryVideoPage';
import { BatchReelsPage } from './pages/BatchReelsPage';
import { CreativeAtlasPage } from './pages/CreativeAtlasPage';
import { MusicLibraryPage } from './pages/MusicLibraryPage';
import { ComposerPage } from './pages/ComposerPage';
import { BatchGenPage } from './pages/BatchGenPage';
import { ColabPoolPage } from './pages/ColabPoolPage';
import { TutorialsPage } from './pages/TutorialsPage';
import { SkillPackPage } from './pages/SkillPackPage';
import { UnifiedSettingsModal } from './components/modals/UnifiedSettingsModal';
import { TemplateConfigModal } from './components/modals/TemplateConfigModal';
import { MCPConfigModal } from './components/modals/MCPConfigModal';
import { UpdateAndRuntimeModal } from './components/modals/UpdateAndRuntimeModal';
import { AiQueueDetailModal } from './components/modals/AiQueueDetailModal';

const PAGE_COMPONENTS: Record<TabId, React.ComponentType> = {
  quick_review: QuickReviewPage,
  auto_image: AutoImagePage,
  projects: ProjectManagementPage,
  hosted: HostedModePage,
  browser_manager: BrowserManagerPage,
  story_video: StoryVideoPage,
  batch_reels: BatchReelsPage,
  atlas: CreativeAtlasPage,
  music_library: MusicLibraryPage,
  composer: ComposerPage,
  batch_gen: BatchGenPage,
  colab: ColabPoolPage,
  tutorials: TutorialsPage,
  skill_pack: SkillPackPage,
};

export const App: React.FC = () => {
  const {
    activeTab,
    darkMode,
    activeModal,
    settingsInitialTab,
    closeModal,
    setDarkMode,
    setUiScale,
    setBackendOnline,
    setSystemStatus,
    setGateway,
    setMcpBridge,
    setAiQueue,
    setLastMcpEvent,
    pushToast,
  } = useAppStore();

  // Lazy-mount each tab on first visit and KEEP IT ALIVE thereafter so switching tabs never resets filters/scroll/drafts!
  const [mountedTabs, setMountedTabs] = useState<TabId[]>([activeTab]);

  useEffect(() => {
    setMountedTabs((prev) => (prev.includes(activeTab) ? prev : [...prev, activeTab]));
  }, [activeTab]);

  useEffect(() => {
    document.documentElement.classList.toggle('dark', darkMode);
  }, [darkMode]);

  // Global protection: prevent accidental scroll-wheel mutation of focused <input type="number"> values
  useEffect(() => {
    const onWheel = (e: WheelEvent) => {
      const target = e.target as HTMLElement | null;
      if (target && target.tagName === 'INPUT' && (target as HTMLInputElement).type === 'number') {
        if (document.activeElement === target) {
          (target as HTMLInputElement).blur();
        }
      }
    };
    window.addEventListener('wheel', onWheel, { capture: true, passive: true });
    return () => window.removeEventListener('wheel', onWheel, { capture: true });
  }, []);

  useEffect(() => {
    let active = true;
    let pollTimer: ReturnType<typeof setInterval> | null = null;

    const refreshStatus = async () => {
      try {
        const st = await api.getSystemStatus();
        if (active && st.ok) {
          setSystemStatus(st);
          if (st.mcp_bridge) setMcpBridge(st.mcp_bridge);
        }
      } catch {
        if (active) setBackendOnline(false);
      }
    };

    const unsub = coreWs.subscribe((ev) => {
      if (ev.type === '_ws_connected') {
        setBackendOnline(true);
      } else if (ev.type === '_ws_disconnected') {
        setBackendOnline(false);
      } else if (ev.type === 'hello') {
        if (ev.data?.gateway) setGateway(ev.data.gateway);
        if (ev.data?.ai_queue) setAiQueue(ev.data.ai_queue);
      } else if (ev.type === 'gateway_status') {
        setGateway(ev.data);
      } else if (ev.type === 'client_connected' || ev.type === 'client_updated' || ev.type === 'client_disconnected') {
        if (ev.data?.gateway) setGateway(ev.data.gateway);
      } else if (ev.type === 'ai_queue_update' || ev.type === 'ai_job_finished') {
        setAiQueue(ev.data);
      } else if (ev.type === 'mcp_event') {
        setLastMcpEvent({ event: ev.data?.event || 'refresh_all', payload: ev.data?.payload || {}, ts: Date.now() });
      } else if (ev.type === 'google_alarm') {
        pushToast(
          `🚨 Google 风控警报 [${ev.data?.email || ev.data?.client_id || ''}]: ${ev.data?.message || '检测到异常活动'}`,
          'error',
          12000,
        );
      }
    });

    (async () => {
      await initApiBaseUrl();
      await refreshStatus();
      try {
        const cfg = await api.getUnifiedSettings();
        if (active && cfg) {
          if (cfg.theme_mode === 'dark' || cfg.theme_mode === 'light') {
            setDarkMode(cfg.theme_mode === 'dark');
          }
          const scale = Number(cfg.ui_scale || 1.0);
          if (Number.isFinite(scale) && scale > 0 && Math.abs(scale - 1.0) > 0.01) {
            setUiScale(scale);
            await window.flowcueNative?.setZoomFactor?.(scale);
          }
        }
      } catch {
        // ignore
      }
      coreWs.start();
      pollTimer = setInterval(refreshStatus, 15000);
    })();

    return () => {
      active = false;
      unsub();
      coreWs.stop();
      if (pollTimer) clearInterval(pollTimer);
    };
  }, [pushToast, setAiQueue, setBackendOnline, setDarkMode, setGateway, setLastMcpEvent, setMcpBridge, setSystemStatus, setUiScale]);

  return (
    <div className="h-screen w-screen flex overflow-hidden bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100">
      <Sidebar />
      <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
        <GlobalAiQueueBar />
        <main className="flex-1 min-h-0 overflow-hidden relative">
          {mountedTabs.map((tabId) => {
            const Comp = PAGE_COMPONENTS[tabId];
            return (
              <div key={tabId} className={activeTab === tabId ? 'h-full w-full' : 'hidden'}>
                <Comp />
              </div>
            );
          })}
        </main>
      </div>

      {activeModal === 'unified_settings' && (
        <UnifiedSettingsModal initialTab={settingsInitialTab} onClose={closeModal} />
      )}
      {activeModal === 'presets' && <TemplateConfigModal onClose={closeModal} />}
      {activeModal === 'mcp_config' && <MCPConfigModal onClose={closeModal} />}
      {activeModal === 'update_runtime' && <UpdateAndRuntimeModal onClose={closeModal} />}
      {activeModal === 'ai_queue_detail' && <AiQueueDetailModal onClose={closeModal} />}

      <ToastHost />
    </div>
  );
};
