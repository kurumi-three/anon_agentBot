// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AdminClient } from './api';
import { prefetchResource, updateConfig, useResource } from './resources';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const first = { revision: 'r1', values: { a: false, b: false } };
async function mount(client: AdminClient) {
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  let value!: ReturnType<typeof useResource<typeof first>>;
  function Probe({ id }: { id: string }) {
    const resource = useResource<typeof first>(client, '/config/behavior');
    if (id === 'first') value = resource;
    return <span data-id={id}>{JSON.stringify(resource.data)}{resource.error}</span>;
  }
  await act(async () => { root.render(<><Probe id="first" /><Probe id="second" /></>); });
  return { host, get: () => value, dispose: async () => { await act(async () => root.unmount()); host.remove(); } };
}
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); });
afterEach(() => vi.unstubAllGlobals());

describe('shared admin resources', () => {
  it('shares prefetch and mounted reads, folds refresh bursts, and updates all consumers', async () => {
    const client = new AdminClient('fixture');
    const initial = deferred<typeof first>();
    const refresh = deferred<typeof first>();
    const request = vi.spyOn(client, 'request').mockReturnValueOnce(initial.promise as never).mockReturnValueOnce(refresh.promise as never);
    prefetchResource(client, '/config/behavior');
    prefetchResource(client, '/config/behavior');
    const view = await mount(client);
    try {
      expect(request).toHaveBeenCalledTimes(1);
      await act(async () => { window.dispatchEvent(new Event('personai:admin-soft-refresh')); view.get().reload(); view.get().reload(); });
      expect(request).toHaveBeenCalledTimes(1);
      await act(async () => initial.resolve(first));
      expect(request).toHaveBeenCalledTimes(2);
      expect(view.get().loading).toBe(false);
      await act(async () => refresh.resolve({ ...first, revision: 'r2' }));
      expect(view.host.querySelectorAll('span')[1].textContent).toContain('r2');
      await act(async () => view.get().setData({ ...first, revision: 'saved' }));
      expect(view.host.querySelectorAll('span')[1].textContent).toContain('saved');
    } finally { await view.dispose(); }
  });

  it.each(['success', 'failure'])('ignores a late read %s after a save and caches the saved revision', async outcome => {
    const client = new AdminClient('fixture');
    const late = deferred<typeof first>();
    vi.spyOn(client, 'request').mockResolvedValueOnce(first as never).mockReturnValueOnce(late.promise as never);
    const view = await mount(client);
    try {
      await act(async () => view.get().reload());
      await act(async () => view.get().setData({ ...first, revision: 'saved' }));
      await act(async () => { if (outcome === 'success') late.resolve(first); else late.reject(new Error('obsolete')); });
      expect(view.get().data?.revision).toBe('saved');
      expect(view.get().error).toBe('');
      expect(view.host.querySelectorAll('span')[1].textContent).toContain('saved');
    } finally { await view.dispose(); }
  });

  it('serializes patches using the preceding result and lets another section save concurrently', async () => {
    const client = new AdminClient('fixture');
    const save = deferred<typeof first>();
    const request = vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
      if (method !== 'PUT') return first as never;
      if (path === '/config/appearance') return { ...first, revision: 'appearance' } as never;
      const values = (body as typeof first).values;
      if (!values.b) return await save.promise as never;
      return { revision: 'r3', values } as never;
    });
    const view = await mount(client);
    try {
      let one!: Promise<typeof first>; let two!: Promise<typeof first>; let other!: Promise<typeof first>;
      await act(async () => {
        one = updateConfig(client, '/config/behavior', { a: true });
        two = updateConfig(client, '/config/behavior', { b: true });
        other = updateConfig(client, '/config/appearance', { a: true });
      });
      await expect(other).resolves.toMatchObject({ revision: 'appearance' });
      expect(request.mock.calls.filter(([path, method]) => path === '/config/behavior' && method === 'PUT')).toHaveLength(1);
      await act(async () => { save.resolve({ revision: 'r2', values: { a: true, b: false } }); await Promise.all([one, two]); });
      expect(request).toHaveBeenLastCalledWith('/config/behavior', 'PUT', { revision: 'r2', values: { a: true, b: true } });
      expect(view.get().data?.revision).toBe('r3');
    } finally { await view.dispose(); }
  });

  it('recovers the revision after a failed write before sending the next patch', async () => {
    const client = new AdminClient('fixture');
    const failed = deferred<typeof first>();
    const refreshed = { revision: 'external', values: { a: true, b: false } };
    const request = vi.spyOn(client, 'request').mockResolvedValueOnce(first as never)
      .mockReturnValueOnce(failed.promise as never).mockResolvedValueOnce(refreshed as never)
      .mockResolvedValueOnce({ revision: 'final', values: { a: true, b: true } } as never);
    const view = await mount(client);
    try {
      let one!: Promise<unknown>; let two!: Promise<unknown>;
      await act(async () => {
        one = updateConfig(client, '/config/behavior', { a: true }).catch(error => error);
        two = updateConfig(client, '/config/behavior', { b: true });
      });
      await act(async () => { failed.reject(new Error('conflict')); await Promise.all([one, two]); });
      expect(request.mock.calls[2]).toEqual(['/config/behavior']);
      expect(request.mock.calls[3]).toEqual(['/config/behavior', 'PUT', { revision: 'external', values: { a: true, b: true } }]);
    } finally { await view.dispose(); }
  });

  it('skips subscriber re-renders when a background reload returns identical data', async () => {
    const client = new AdminClient('fixture');
    vi.spyOn(client, 'request').mockImplementation(async () => ({ revision: 'r1', values: { a: false, b: false } }) as never);
    let renders = 0;
    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);
    let reload!: () => void;
    function Counter() {
      renders += 1;
      const res = useResource<typeof first>(client, '/config/behavior');
      reload = res.reload;
      return <span>{res.data?.revision || ''}</span>;
    }
    try {
      await act(async () => { root.render(<Counter />); });
      const settled = renders;
      await act(async () => { reload(); });
      expect(renders).toBe(settled);
    } finally { await act(async () => root.unmount()); host.remove(); }
  });
});
