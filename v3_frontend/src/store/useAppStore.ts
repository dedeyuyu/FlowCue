import { create } from 'zustand';
import type { AiQueueSnapshot, GatewayStatus, GlobalModalId, McpBridgeStatus, TabId } from '../lib/types';

export interface ToastItem {
  id: string;
  level: 'info' | 'success' | 'warn' | 'error';
  message: string;
}

interface AppState {
  activeTab: TabId;
  darkMode: boolean;
  uiScale: number;
  sidebarCollapsed: boolean;
  backendOnline: boolean;
  coreVersion: string;
  legacyVersion: string;
  gateway: GatewayStatus;
  mcpBridge: McpBridgeStatus;
  aiQueue: AiQueueSnapshot;
  toasts: ToastItem[];
  activeModal: GlobalModalId;
  settingsInitialTab: number;
  lastMcpEvent: { event: string; payload: any; ts: number } | null;
  // Persistent checked project paths across tab switches (NEVER auto-resets to all-checked!)
  checkedProjectPaths: string[];

  setActiveTab: (tab: TabId) => void;
  setCheckedProjectPaths: (paths: string[]) => void;
  setDarkMode: (dark: boolean) => void;
  toggleDarkMode: () => void;
  setUiScale: (scale: number) => void;
  toggleSidebarCollapsed: () => void;
  openModal: (modal: GlobalModalId, settingsTab?: number) => void;
  closeModal: () => void;
  setBackendOnline: (online: boolean) => void;
  setSystemStatus: (payload: {
    version: string;
    legacy_version: string;
    gateway: GatewayStatus;
    mcp_bridge?: McpBridgeStatus;
    ai_queue: AiQueueSnapshot;
  }) => void;
  setGateway: (gw: GatewayStatus) => void;
  setMcpBridge: (mb: McpBridgeStatus) => void;
  setAiQueue: (q: AiQueueSnapshot) => void;
  setLastMcpEvent: (ev: { event: string; payload: any; ts: number }) => void;
  pushToast: (message: string, level?: ToastItem['level'], ttlMs?: number) => void;
  dismissToast: (id: string) => void;
}

const initialDark = (() => {
  try {
    return localStorage.getItem('flowcue_v3_dark') === '1';
  } catch {
    return false;
  }
})();

export const useAppStore = create<AppState>((set) => ({
  activeTab: 'quick_review',
  darkMode: initialDark,
  uiScale: 1.0,
  sidebarCollapsed: (() => {
    try {
      return localStorage.getItem('flowcue_v3_sidebar_collapsed') === '1';
    } catch {
      return false;
    }
  })(),
  backendOnline: false,
  coreVersion: '3.0.0-alpha.1',
  legacyVersion: '2.1.47',
  gateway: {
    status: 'connecting',
    ports: [],
    target_ports: [18188],
    last_error: '',
    online_total: 0,
    by_platform: {},
  },
  mcpBridge: {
    online: false,
    port: 0,
  },
  aiQueue: {
    running: 0,
    queued: 0,
    max_concurrency: 1,
    model: '',
    timeout_sec: 0,
    agy_binary: '',
    jobs: [],
  },
  toasts: [],
  activeModal: null,
  settingsInitialTab: 0,
  lastMcpEvent: null,
  checkedProjectPaths: [],

  setActiveTab: (activeTab) => set({ activeTab }),
  setCheckedProjectPaths: (checkedProjectPaths) => set({ checkedProjectPaths }),
  setDarkMode: (dark) => {
    try {
      localStorage.setItem('flowcue_v3_dark', dark ? '1' : '0');
    } catch {
      // ignore
    }
    set({ darkMode: dark });
  },
  toggleDarkMode: () =>
    set((s) => {
      const next = !s.darkMode;
      try {
        localStorage.setItem('flowcue_v3_dark', next ? '1' : '0');
      } catch {
        // ignore
      }
      return { darkMode: next };
    }),
  setUiScale: (uiScale) => set({ uiScale }),
  toggleSidebarCollapsed: () =>
    set((s) => {
      const next = !s.sidebarCollapsed;
      try {
        localStorage.setItem('flowcue_v3_sidebar_collapsed', next ? '1' : '0');
      } catch {
        // ignore
      }
      return { sidebarCollapsed: next };
    }),
  openModal: (activeModal, settingsTab = 0) => set({ activeModal, settingsInitialTab: settingsTab }),
  closeModal: () => set({ activeModal: null }),
  setBackendOnline: (backendOnline) => set({ backendOnline }),
  setSystemStatus: (p) =>
    set((s) => ({
      backendOnline: true,
      coreVersion: p.version,
      legacyVersion: p.legacy_version,
      gateway: p.gateway,
      mcpBridge: p.mcp_bridge || s.mcpBridge,
      aiQueue: p.ai_queue,
    })),
  setGateway: (gateway) => set({ gateway }),
  setMcpBridge: (mcpBridge) => set({ mcpBridge }),
  setAiQueue: (aiQueue) => set({ aiQueue }),
  setLastMcpEvent: (lastMcpEvent) => set({ lastMcpEvent }),
  pushToast: (message, level = 'info', ttlMs = 3600) => {
    const id = `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    set((s) => ({ toasts: [...s.toasts.slice(-4), { id, level, message }] }));
    if (ttlMs > 0) {
      setTimeout(() => {
        set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) }));
      }, ttlMs);
    }
  },
  dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}));
