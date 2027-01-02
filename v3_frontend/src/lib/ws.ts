import { getApiBaseUrl, getCoreToken } from './api';

export interface CoreWsEvent {
  type: string;
  seq?: number;
  ts?: number;
  data: any;
}

type Listener = (ev: CoreWsEvent) => void;

class CoreWsClient {
  private ws: WebSocket | null = null;
  private listeners = new Set<Listener>();
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private stopped = false;

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => {
      this.listeners.delete(fn);
    };
  }

  start(): void {
    this.stopped = false;
    this.connect();
  }

  stop(): void {
    this.stopped = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.pingTimer) clearInterval(this.pingTimer);
    try {
      this.ws?.close();
    } catch {
      // ignore
    }
    this.ws = null;
  }

  private emit(ev: CoreWsEvent): void {
    for (const fn of this.listeners) {
      try {
        fn(ev);
      } catch {
        // isolate subscriber errors
      }
    }
  }

  private connect(): void {
    if (this.stopped) return;
    const tok = getCoreToken();
    const qs = tok ? `?token=${encodeURIComponent(tok)}` : '';
    const wsUrl = getApiBaseUrl().replace(/^http/, 'ws') + '/ws/ui' + qs;
    try {
      const ws = new WebSocket(wsUrl);
      this.ws = ws;

      ws.onopen = () => {
        this.emit({ type: '_ws_connected', data: {} });
        if (this.pingTimer) clearInterval(this.pingTimer);
        this.pingTimer = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send('ping');
          }
        }, 20000);
      };

      ws.onmessage = (msg) => {
        try {
          const parsed = JSON.parse(String(msg.data || '{}'));
          if (parsed && parsed.type && parsed.type !== 'pong') {
            this.emit(parsed);
          }
        } catch {
          // ignore
        }
      };

      ws.onclose = () => {
        if (this.pingTimer) clearInterval(this.pingTimer);
        this.emit({ type: '_ws_disconnected', data: {} });
        if (!this.stopped) {
          this.reconnectTimer = setTimeout(() => this.connect(), 1800);
        }
      };

      ws.onerror = () => {
        // handled by onclose
      };
    } catch {
      if (!this.stopped) {
        this.reconnectTimer = setTimeout(() => this.connect(), 2000);
      }
    }
  }
}

export const coreWs = new CoreWsClient();
