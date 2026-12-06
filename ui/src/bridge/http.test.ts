// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  WEB_TOKEN_STORAGE_KEY,
  consumeInitialWebToken,
  createHttpBridge,
  normalizeWebTokenInput,
} from './http';
import { connectTaskBridge } from './index';

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.replaceState({}, '', '/app/');
});

describe('browser HTTP/WS task bridge', () => {
  it('normalizes wrapped SSH tokens, Bearer prefixes, and full #token URLs', () => {
    expect(normalizeWebTokenInput('http://127.0.0.1:18765/app/#token=abc-123\r\ndef_456')).toBe('abc-123def_456');
    expect(normalizeWebTokenInput('Bearer   tok_789 \n xyz ')).toBe('tok_789xyz');
  });
  it('consumes #token=... from location.hash into sessionStorage and strips the hash', () => {
    window.history.replaceState({}, '', '/app/#token=secret%2Btoken');
    const token = consumeInitialWebToken();
    expect(token).toBe('secret+token');
    expect(window.sessionStorage.getItem(WEB_TOKEN_STORAGE_KEY)).toBe('secret+token');
    expect(window.location.hash).toBe('');
  });

  it('connectTaskBridge returns HTTP bridge when token is present on http: origin', async () => {
    window.history.replaceState({}, '', '/app/#token=test-token-123');
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
      const body = JSON.parse(String(init?.body || '{}')) as { method?: string };
      expect((init?.headers as Record<string, string>).Authorization).toBe('Bearer test-token-123');
      if (body.method === 'snapshot') {
        return new Response(
          JSON.stringify({
            ok: true,
            data: { schemaVersion: 2, helpers: [], tasks: [], workspace: { version: 'web-live' } },
          }),
          { status: 200 },
        );
      }
      if (body.method === 'openSettings') {
        return new Response(
          JSON.stringify({ ok: true, data: { ok: true, url: '/admin/web-embed?page=settings' } }),
          { status: 200 },
        );
      }
      throw new Error(`Unexpected RPC: ${body.method}`);
    });

    const client = await connectTaskBridge();
    expect(client.native).toBe(true);
    const snap = await client.snapshot();
    expect(snap.workspace?.version).toBe('web-live');
    const settings = await client.openSettings('models');
    expect(settings).toEqual({ ok: true, url: '/admin/web-embed?page=settings' });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('clears stored token and dispatches personai:web-unauthorized on 401', async () => {
    window.sessionStorage.setItem(WEB_TOKEN_STORAGE_KEY, 'expired-token');
    const onUnauthorized = vi.fn();
    const eventSeen = vi.fn();
    window.addEventListener('personai:web-unauthorized', eventSeen);
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ ok: false, error: { code: 'invalid_token' } }), { status: 401 }),
    );
    try {
      const client = createHttpBridge('expired-token', { onUnauthorized });
      const res = await client.openSettings('general');
      expect(res.ok).toBe(false);
      expect(onUnauthorized).toHaveBeenCalledTimes(1);
      expect(eventSeen).toHaveBeenCalledTimes(1);
      expect(window.sessionStorage.getItem(WEB_TOKEN_STORAGE_KEY)).toBeNull();
    } finally {
      window.removeEventListener('personai:web-unauthorized', eventSeen);
    }
  });
});


class TestSocket {
  static instances: TestSocket[] = [];
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((message: { data: string }) => void) | null = null;
  constructor(readonly url: string) { TestSocket.instances.push(this); }
  open() { this.onopen?.(); }
  close() { this.onclose?.(); }
  message(value: unknown) { this.onmessage?.({ data: JSON.stringify(value) }); }
}

function setupLiveBridge() {
  vi.useFakeTimers();
  TestSocket.instances = [];
  vi.stubGlobal('WebSocket', TestSocket);
  const state = { version: 'running', failSnapshot: false, ticketStatus: 200 };
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    if (String(input).endsWith('/ws-ticket')) {
      return new Response(JSON.stringify({ ok: true, data: { ticket: 'fixture' } }), { status: state.ticketStatus });
    }
    const body = JSON.parse(String(init?.body || '{}'));
    if (body.method === 'snapshot') {
      if (state.failSnapshot) throw new TypeError('network unavailable');
      return new Response(JSON.stringify({ ok: true, data: { workspace: { version: state.version } } }));
    }
    if (body.method === 'chatModels') return new Response(JSON.stringify({ ok: true, data: { ok: true, revision: state.version } }));
    throw new Error(`Unexpected RPC ${body.method}`);
  });
  const client = createHttpBridge('fixture-token');
  return { client, state, fetchMock };
}

async function flushConnection() { await vi.advanceTimersByTimeAsync(0); }

describe('Web connection recovery', () => {
  it('refreshes snapshots, models and detail subscribers after offline completion', async () => {
    const { client, state } = setupLiveBridge();
    const snapshots = vi.fn(), events = vi.fn(), models = vi.fn();
    const cleanup = [client.subscribe(snapshots), client.subscribeAgentEvents(events), client.subscribeChatModels(models)];
    try {
      await flushConnection();
      TestSocket.instances[0].open();
      await vi.advanceTimersByTimeAsync(150);
      expect(snapshots.mock.lastCall?.[0].workspace.version).toBe('running');
      TestSocket.instances[0].close();
      state.version = 'completed-offline';
      await vi.advanceTimersByTimeAsync(800);
      expect(TestSocket.instances).toHaveLength(2);
      TestSocket.instances[1].open();
      await vi.advanceTimersByTimeAsync(150);
      expect(snapshots.mock.lastCall?.[0].workspace.version).toBe('completed-offline');
      expect(events.mock.calls.map(([event]) => event.type)).toEqual(['bridge.resync', 'bridge.resync']);
      expect(models.mock.lastCall?.[0].revision).toBe('completed-offline');
      TestSocket.instances[1].message({ type: 'resync_required' });
      expect(events).toHaveBeenCalledTimes(3);
    } finally { cleanup.forEach(stop => stop()); }
  });

  it('keeps the previous snapshot on failure and retries even without another server event', async () => {
    const { client, state } = setupLiveBridge();
    const snapshots = vi.fn();
    const stop = client.subscribe(snapshots);
    try {
      await flushConnection();
      TestSocket.instances[0].open();
      await vi.advanceTimersByTimeAsync(150);
      state.failSnapshot = true;
      TestSocket.instances[0].message({ type: 'resync_required' });
      await vi.advanceTimersByTimeAsync(150);
      expect(snapshots).toHaveBeenCalledTimes(1);
      state.failSnapshot = false;
      state.version = 'recovered';
      await vi.advanceTimersByTimeAsync(1000);
      expect(snapshots.mock.lastCall?.[0].workspace.version).toBe('recovered');
    } finally { stop(); }
  });

  it('discards an old connection snapshot and fetches the newest state', async () => {
    const { client, state, fetchMock } = setupLiveBridge();
    const original = fetchMock.getMockImplementation()!;
    let release!: (response: Response) => void;
    let held = true;
    fetchMock.mockImplementation((input, init) => {
      if (held && JSON.parse(String(init?.body || '{}')).method === 'snapshot') {
        held = false;
        return new Promise<Response>(resolve => { release = resolve; });
      }
      return original(input, init);
    });
    const snapshots = vi.fn();
    const stop = client.subscribe(snapshots);
    try {
      await flushConnection();
      TestSocket.instances[0].open();
      await vi.advanceTimersByTimeAsync(150);
      TestSocket.instances[0].close();
      await vi.advanceTimersByTimeAsync(800);
      TestSocket.instances[1].open();
      state.version = 'new';
      release(new Response(JSON.stringify({ ok: true, data: { workspace: { version: 'stale' } } })));
      await vi.advanceTimersByTimeAsync(150);
      expect(snapshots).toHaveBeenCalledTimes(1);
      expect(snapshots.mock.lastCall?.[0].workspace.version).toBe('new');
      TestSocket.instances[0].message({ type: 'resync_required' });
      await vi.advanceTimersByTimeAsync(150);
      expect(snapshots).toHaveBeenCalledTimes(1);
    } finally { stop(); }
  });

  it('stops retries when the token expires', async () => {
    const { client, state, fetchMock } = setupLiveBridge();
    state.ticketStatus = 401;
    const stop = client.subscribe(vi.fn());
    try {
      await vi.advanceTimersByTimeAsync(20000);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(TestSocket.instances).toHaveLength(0);
    } finally { stop(); }
  });

  it('does not reopen a connection after its last subscriber leaves', async () => {
    const { client, fetchMock } = setupLiveBridge();
    let release!: (response: Response) => void;
    fetchMock.mockReturnValueOnce(new Promise<Response>(resolve => { release = resolve; }));
    const stop = client.subscribeAgentEvents(vi.fn());
    stop();
    release(new Response(JSON.stringify({ ok: true, data: { ticket: 'late' } })));
    await vi.advanceTimersByTimeAsync(20000);
    expect(TestSocket.instances).toHaveLength(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
