import { consumeInitialWebToken } from '../bridge/http';
import type { ActiveLive2DModel, PetChatModelsSelection, PetUploadedAttachment } from './types';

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

  async fetchChatModels(): Promise<PetChatModelsSelection | null> {
    try {
      const res = await fetch('/api/v1/workbench/rpc', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(true),
        body: JSON.stringify({ method: 'chatModels', params: {} }),
      });
      if (!res.ok) return null;
      const body = (await res.json().catch(() => null)) as {
        ok?: boolean;
        data?: {
          revision?: string;
          selectedProviderId?: string;
          current?: { id?: string; name?: string; model?: string } | null;
          choices?: Array<{ id?: string; name?: string; model?: string }>;
        };
      } | null;
      if (!body?.ok || !body.data) return null;
      const rawChoices = Array.isArray(body.data.choices) ? body.data.choices : [];
      const choices = rawChoices
        .map(item => ({
          id: String(item.id || '').trim(),
          name: String(item.name || item.id || '').trim(),
          model: String(item.model || item.id || '').trim(),
        }))
        .filter(item => item.id);
      const cur = body.data.current
        ? {
            id: String(body.data.current.id || '').trim(),
            name: String(body.data.current.name || '').trim(),
            model: String(body.data.current.model || '').trim(),
          }
        : null;
      return {
        revision: String(body.data.revision || ''),
        selectedProviderId: String(body.data.selectedProviderId || cur?.id || ''),
        current: cur,
        choices,
      };
    } catch {
      return null;
    }
  }

  async selectChatModel(providerId: string, revision: string): Promise<{ ok: boolean; error?: string }> {
    try {
      const res = await fetch('/api/v1/workbench/rpc', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(true),
        body: JSON.stringify({ method: 'selectChatModel', params: { providerId, revision } }),
      });
      const body = (await res.json().catch(() => null)) as {
        ok?: boolean;
        data?: { ok?: boolean; error?: string };
        error?: { message?: string };
      } | null;
      if (!res.ok || !body?.ok) {
        return { ok: false, error: body?.error?.message || `切换失败 (${res.status})` };
      }
      if (body.data && body.data.ok === false) {
        return { ok: false, error: body.data.error || '配置已变化，请重新选择' };
      }
      return { ok: true };
    } catch {
      return { ok: false, error: '无法连接本地后端服务' };
    }
  }

  async fetchCurrentChatModelLabel(): Promise<string> {
    const sel = await this.fetchChatModels();
    const cur = sel?.current;
    if (!cur) return '';
    return [cur.name, cur.model].map(s => s.trim()).filter(Boolean).join(' / ');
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

  async uploadImage(dataUrl: string, fallbackName = 'image.png'): Promise<{ ok: boolean; attachment?: PetUploadedAttachment; error?: string }> {
    try {
      const res = await fetch('/api/v1/workbench/upload-image', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: this.headers(true),
        body: JSON.stringify({ dataUrl }),
      });
      const body = (await res.json().catch(() => null)) as {
        ok?: boolean;
        data?: { ok?: boolean; id?: string; mimeType?: string; size?: number; error?: string };
        error?: { message?: string };
      } | null;
      if (!res.ok || !body?.ok) {
        return { ok: false, error: body?.error?.message || `图片上传失败 (${res.status})` };
      }
      const data = body.data;
      if (!data?.ok || !data.id) {
        return { ok: false, error: data?.error || '图片上传失败' };
      }
      return {
        ok: true,
        attachment: {
          id: data.id,
          name: fallbackName,
          mimeType: data.mimeType || 'image/png',
          size: Number(data.size || 0),
          previewUrl: dataUrl,
        },
      };
    } catch {
      return { ok: false, error: '无法连接本地后端服务' };
    }
  }

  async sendQuickMessage(
    text: string,
    sessionId: string | null,
    attachments: Array<{ id: string; kind?: string; name?: string; mimeType?: string }> = [],
  ): Promise<QuickChatReply> {
    const cleaned = text.trim();
    const wireAttachments = attachments.map(item => ({
      id: item.id,
      kind: item.kind || 'image',
      name: item.name || 'image.png',
      mimeType: item.mimeType || 'image/png',
    }));
    if (!cleaned && wireAttachments.length === 0) return { ok: false, error: '请输入内容' };
    const effectiveText = cleaned || '请帮我看看这张图';
    const method = sessionId ? 'continueSession' : 'startChat';
    const params = sessionId
      ? {
          sessionId,
          content: effectiveText,
          clientSubmitId: `pet-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
          attachments: wireAttachments,
          delivery: 'queue',
        }
      : {
          text: effectiveText,
          root: '',
          preset: 'read-only',
          attachments: wireAttachments,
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
