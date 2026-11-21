import { afterEach, describe, expect, it, vi } from 'vitest';
import { AdminClient } from './api';

afterEach(() => vi.unstubAllGlobals());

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
