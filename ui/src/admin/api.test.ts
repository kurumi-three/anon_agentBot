import { afterEach, describe, expect, it, vi } from 'vitest';
import { AdminClient } from './api';

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('backup upload', () => {
  it('sends raw ZIP bytes with authentication and reads the preview', async () => {
    const preview = { state: 'preview', id: 'test-preview', fileCount: 2 };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true, data: preview })));
    vi.stubGlobal('fetch', fetchMock);
    const file = new Blob(['test ZIP'], { type: 'application/zip' });
    expect(await new AdminClient('test-only').upload('/restore/preview', file)).toEqual(preview);
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/admin/restore/preview', expect.objectContaining({
      method: 'POST', body: file, credentials: 'omit', cache: 'no-store',
      headers: { Authorization: 'Bearer test-only', 'Content-Type': 'application/zip' },
    }));
  });

  it('expires the session when an upload is unauthorized', async () => {
    const expired = vi.fn();
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('', { status: 401 })));
    await expect(new AdminClient('test-only', expired).upload('/restore/preview', new Blob())).rejects.toMatchObject({ status: 401 });
    expect(expired).toHaveBeenCalledOnce();
  });

  it('shows validation and upload-size failures returned by the server', async () => {
    for (const status of [413, 422]) {
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: false, error: { message: '备份不可恢复' } }), { status })));
      await expect(new AdminClient('test-only').upload('/restore/preview', new Blob())).rejects.toMatchObject({ status, message: '备份不可恢复' });
    }
  });
});


describe('admin request recovery', () => {
  it.each(['headers', 'body'])('aborts a stalled %s response and permits the next request', async stage => {
    vi.useFakeTimers();
    let signal: AbortSignal | undefined;
    vi.stubGlobal('fetch', vi.fn((_url, init) => {
      signal = init.signal;
      const stalled = () => new Promise((_resolve, reject) => {
        signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
      });
      return stage === 'headers' ? stalled() : Promise.resolve({ status: 200, ok: true, json: stalled });
    }));
    const client = new AdminClient('test-only');
    let failure: unknown;
    const pending = client.request('/config/privacy', 'PUT', {}).catch(error => { failure = error; });
    await vi.advanceTimersByTimeAsync(30_000);
    expect(failure).toMatchObject({ status: 408, message: expect.stringContaining('请求超时') });
    await pending;
    expect(signal?.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true, data: { revision: 'next' } }))));
    await expect(client.request('/config/privacy')).resolves.toEqual({ revision: 'next' });
    expect(vi.getTimerCount()).toBe(0);
  });
});


describe('caller cancellation', () => {
  it('aborts a pending request when its caller cancels', async () => {
    const controller = new AbortController();
    const original = globalThis.fetch;
    let requestSignal: AbortSignal | null = null;
    globalThis.fetch = vi.fn((_url, init) => new Promise<Response>((_resolve, reject) => {
      const signal = init!.signal!;
      requestSignal = signal;
      signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
    }));
    try {
      const request = new AdminClient('synthetic-token').request('/decision-model/probe', 'POST', {}, 30_000, controller.signal);
      controller.abort();
      await expect(request).rejects.toMatchObject({ name: 'AbortError' });
      expect(requestSignal!.aborted).toBe(true);
    } finally {
      globalThis.fetch = original;
    }
  });
});
