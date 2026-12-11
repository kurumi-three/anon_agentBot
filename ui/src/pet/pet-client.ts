import { consumeInitialWebToken } from '../bridge/http';
import type { ActiveLive2DModel } from './types';

export type PetWsEvent = {
  type: string;
  payload?: Record<string, unknown>;
  data?: Record<string, unknown>;
};

export type QuickChatReply = {
  ok: boolean;
  sessionId?: string;
  error?: string;
};

export class PetApiClient {
  private token: string;
  private ws: WebSocket | null = null;
  private reconnectTimer: number | null = null;
  private stopped = false;
  private readonly listeners = new Set<(event: PetWsEvent) => void>();

  constructor(initialToken?: string) {
    this.token = (initialToken ?? consumeInitialWebToken()).trim();
  }

  hasToken(): boolean {
    return this.token.length > 0;
  }

  private headers(withJson = false): Record<string, string> {
    const out: Record<string, string> = {};
    if (this.token) out.Authorization = `Bearer ${this.token}`;
    if (withJson) out['Content-Type'] = 'application/json';
    return out;
  }

  async fetchActiveModel(): Promise<ActiveLive2DModel | null> {
    try {
      const res = await fetch('/api/v1/admin/appearance/live2d/active', {
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(false),
      });
      if (!res.ok) return null;
      const body = (await res.json().catch(() => null)) as { ok?: boolean; data?: ActiveLive2DModel } | null;
      return body?.ok && body.data ? body.data : null;
    } catch {
      return null;
    }
  }

  async fetchCurrentChatModelLabel(): Promise<string> {
    try {
      const res = await fetch('/api/v1/workbench/rpc', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(true),
        body: JSON.stringify({ method: 'chatModels', params: {} }),
      });
      if (!res.ok) return '';
      const body = (await res.json().catch(() => null)) as {
        ok?: boolean;
        data?: { current?: { name?: string; model?: string } | null };
      } | null;
      const cur = body?.data?.current;
      if (!cur) return '';
      const parts = [cur.name, cur.model].map(s => String(s || '').trim()).filter(Boolean);
      return parts.join(' / ');
    } catch {
      return '';
    }
  }

  async dispatchControl(payload: Record<string, unknown>): Promise<void> {
    try {
      await fetch('/api/v1/admin/appearance/live2d/control', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(true),
        body: JSON.stringify(payload),
      });
    } catch {
      // Non-fatal.
    }
  }

  async reportCapabilities(payload: Record<string, unknown>): Promise<void> {
    try {
      await fetch('/api/v1/admin/appearance/live2d/capabilities', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(true),
        body: JSON.stringify(payload),
      });
    } catch {
      // Non-fatal: companion still renders cleanly.
    }
  }

  async sendQuickMessage(text: string, sessionId: string | null): Promise<QuickChatReply> {
    const cleaned = text.trim();
    if (!cleaned) return { ok: false, error: '请输入内容' };
    const method = sessionId ? 'continueSession' : 'startChat';
    const params = sessionId
      ? {
          sessionId,
          content: cleaned,
          clientSubmitId: `pet-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
          attachments: [],
          delivery: 'queue',
        }
      : {
          text: cleaned,
          root: '',
          preset: 'read-only',
          attachments: [],
          reasoningEffort: 'default',
        };
    try {
      const res = await fetch('/api/v1/workbench/rpc', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(true),
        body: JSON.stringify({ method, params }),
      });
      const body = (await res.json().catch(() => null)) as {
        ok?: boolean;
        data?: {
          ok?: boolean;
          sessionId?: string;
          session?: { id?: string };
          error?: string;
          reason?: string;
        };
        error?: { message?: string };
      } | null;
      if (!res.ok || !body?.ok) {
        return { ok: false, error: body?.error?.message || `发送失败 (${res.status})` };
      }
      const data = body.data;
      if (data && data.ok === false) {
        return { ok: false, error: data.error || data.reason || '发送失败' };
      }
      const nextSessionId = data?.sessionId || data?.session?.id || sessionId || undefined;
      return { ok: true, sessionId: nextSessionId };
    } catch {
      return { ok: false, error: '无法连接本地后端服务' };
    }
  }

  onEvent(listener: (event: PetWsEvent) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  startEvents(): void {
    this.stopped = false;
    void this.connectWs();
  }

  stopEvents(): void {
    this.stopped = true;
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    try {
      this.ws?.close();
    } catch {
      // Ignore close errors.
    }
    this.ws = null;
  }

  private scheduleReconnect(): void {
    if (this.stopped || this.reconnectTimer !== null) return;
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      void this.connectWs();
    }, 2200);
  }

  private async connectWs(): Promise<void> {
    if (this.stopped || !this.token) return;
    try {
      const ticketRes = await fetch('/api/v1/ws-ticket', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(false),
      });
      if (!ticketRes.ok) {
        this.scheduleReconnect();
        return;
      }
      const ticketBody = (await ticketRes.json().catch(() => null)) as {
        ok?: boolean;
        data?: { ticket?: string };
      } | null;
      const ticket = ticketBody?.data?.ticket;
      if (!ticket) {
        this.scheduleReconnect();
        return;
      }
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const url = `${proto}//${window.location.host}/api/v1/events?ticket=${encodeURIComponent(ticket)}`;
      const socket = new WebSocket(url);
      this.ws = socket;

      socket.onmessage = (msg) => {
        try {
          const parsed = JSON.parse(String(msg.data || '{}')) as {
            type?: string;
            event?: { type?: string; payload?: Record<string, unknown> };
            payload?: Record<string, unknown>;
            data?: Record<string, unknown>;
          };
          if (parsed.type === 'event' && parsed.event?.type) {
            const evt: PetWsEvent = {
              type: parsed.event.type,
              payload: parsed.event.payload || {},
            };
            this.listeners.forEach(fn => fn(evt));
          } else if (parsed.type && parsed.type !== 'hello' && parsed.type !== 'heartbeat' && parsed.type !== 'pong') {
            const evt: PetWsEvent = {
              type: parsed.type,
              payload: parsed.payload || parsed.data || {},
            };
            this.listeners.forEach(fn => fn(evt));
          }
        } catch {
          // Ignore malformed frames.
        }
      };

      socket.onclose = () => {
        if (this.ws === socket) this.ws = null;
        this.scheduleReconnect();
      };
      socket.onerror = () => {
        try {
          socket.close();
        } catch {
          // Ignore.
        }
      };
    } catch {
      this.scheduleReconnect();
    }
  }
}
