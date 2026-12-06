import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { connectTaskBridge } from './index';
import { wrapBridge } from './client';
import type { NativeBridge, NativeCallback } from './types';

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

function settingsHarness() {
  const ready = new Set<NativeCallback>(), failed = new Set<NativeCallback>();
  const requests: { page: string; id: string; callback: NativeCallback }[] = [];
  const native = {
    settingsReady: { connect: (fn: NativeCallback) => ready.add(fn), disconnect: (fn: NativeCallback) => ready.delete(fn) },
    settingsError: { connect: (fn: NativeCallback) => failed.add(fn), disconnect: (fn: NativeCallback) => failed.delete(fn) },
    openSettings: (page: string, id: string, callback: NativeCallback) => { requests.push({ page, id, callback }); },
  } as unknown as NativeBridge;
  const emit = (set: Set<NativeCallback>, value: object) => [...set].forEach(fn => fn(JSON.stringify(value)));
  return { client: wrapBridge(native, true), ready, failed, requests,
    success: (index: number, url: string) => emit(ready, { ok: true, requestId: requests[index].id, url }),
    error: (index: number, reason: string) => emit(failed, { ok: false, requestId: requests[index].id, reason }),
  };
}

describe('settings requests', () => {
  beforeEach(() => { vi.useFakeTimers(); vi.stubGlobal('window', globalThis); });
  it('correlates out-of-order success and error replies with their requests', async () => {
    const h = settingsHarness();
    const first = h.client.openSettings('models');
    const second = h.client.openSettings('speech');
    expect(h.requests[0].id).not.toBe(h.requests[1].id);
    h.success(1, 'http://127.0.0.1/admin/embed?page=speech');
    h.error(0, 'earlier failure');
    expect(await second).toEqual({ ok: true, url: 'http://127.0.0.1/admin/embed?page=speech' });
    expect(await first).toEqual({ ok: false, reason: 'earlier failure' });
    expect(h.ready.size + h.failed.size).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });
  it('discards cancelled late replies and acknowledgements while a newer request is pending', async () => {
    const h = settingsHarness(), controller = new AbortController();
    const first = h.client.openSettings('models', controller.signal);
    controller.abort();
    expect(await first).toEqual({ ok: false, reason: 'cancelled' });
    const second = h.client.openSettings('speech');
    const seen = vi.fn();
    void second.then(seen);
    h.success(0, 'old-url'); h.error(0, 'old-error');
    h.requests[0].callback(JSON.stringify({ ok: false, reason: 'late-ack' }));
    await Promise.resolve();
    expect(seen).not.toHaveBeenCalled();
    h.success(1, 'new-url');
    expect(await second).toEqual({ ok: true, url: 'new-url' });
    expect(h.ready.size + h.failed.size).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });
  it('times out, cleans up, and accepts a retry after an immediate rejection', async () => {
    const h = settingsHarness();
    const first = h.client.openSettings('models');
    await vi.advanceTimersByTimeAsync(15000);
    expect((await first).ok).toBe(false);
    expect(h.ready.size + h.failed.size).toBe(0);
    const second = h.client.openSettings('speech');
    h.requests[1].callback(JSON.stringify({ ok: false, reason: 'cannot start' }));
    expect(await second).toEqual({ ok: false, reason: 'cannot start' });
    const third = h.client.openSettings('models');
    h.success(2, 'retry-url');
    expect(await third).toEqual({ ok: true, url: 'retry-url' });
    expect(vi.getTimerCount()).toBe(0);
  });
  it('handles results arriving before acknowledgement and already-aborted requests', async () => {
    const h = settingsHarness();
    const first = h.client.openSettings('models');
    h.success(0, 'ready-url');
    h.requests[0].callback(JSON.stringify({ ok: false, reason: 'late failure' }));
    expect(await first).toEqual({ ok: true, url: 'ready-url' });
    const controller = new AbortController(); controller.abort();
    expect((await h.client.openSettings('speech', controller.signal)).ok).toBe(false);
    expect(h.requests).toHaveLength(1);
  });
  it('resolves immediately when openSettings returns a warm synchronous url in its callback', async () => {
    const h = settingsHarness();
    const pending = h.client.openSettings('models');
    h.requests[0].callback(JSON.stringify({
      ok: true,
      requestId: h.requests[0].id,
      url: 'http://127.0.0.1:18790/admin/embed?page=settings#token=warm',
    }));
    expect(await pending).toEqual({
      ok: true,
      url: 'http://127.0.0.1:18790/admin/embed?page=settings#token=warm',
    });
    expect(h.ready.size + h.failed.size).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('task bridge connection', () => {
  it('uses the Qt transport and preserves native snapshots', async () => {
    const transport = {};
    const native = {
      snapshot: (callback: NativeCallback) => callback(JSON.stringify({
        schemaVersion: 1, helpers: [], tasks: [], knowledge: [],
        workspace: { version: 'native-workspace' },
      })),
    } as unknown as NativeBridge;
    class Channel {
      constructor(actual: unknown, ready: (channel: { objects: { taskBridge: NativeBridge } }) => void) {
        expect(actual).toBe(transport);
        ready({ objects: { taskBridge: native } });
      }
    }
    vi.stubGlobal('window', { qt: { webChannelTransport: transport }, QWebChannel: Channel });
    const client = await connectTaskBridge();
    expect(client.native).toBe(true);
    const snapshot = await client.snapshot();
    expect(snapshot.workspace?.version).toBe('native-workspace');
    expect(snapshot.helpers).toEqual([]);
  });

  it('loads a working preview client without Qt', async () => {
    vi.stubGlobal('window', {});
    const client = await connectTaskBridge();
    expect(client.native).toBe(false);
    const snapshot = await client.snapshot();
    expect(snapshot.schemaVersion).toBe(2);
    expect(Array.isArray(snapshot.tasks)).toBe(true);
    expect(Array.isArray(snapshot.helpers)).toBe(true);
  });
});
