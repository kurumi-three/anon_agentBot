// @vitest-environment happy-dom
// useResource：同路径刷新不清数据（防「正在读取…」闪烁回归）。
// 没有 @testing-library，用最小 React root 渲染。
import { describe, expect, it, vi } from 'vitest';
import { act } from 'react-dom/test-utils';
import React from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { useResource } from './common';


// 简化：直接构造 client 对象
function clientWith(responses: unknown[]) {
  return {
    request: vi.fn(() => {
      const next = responses.shift();
      return next instanceof Error ? Promise.reject(next) : Promise.resolve(next);
    }),
  } as never;
}

type Snapshot = { data?: { value: number }; loading: boolean; error: string; reload: () => void };

function trackHook() {
  const values: Snapshot[] = [];
  const push = (s: Snapshot) => { values.push({ ...s }); };
  return { values, push };
}

describe('useResource', () => {
  it('keeps data and skips loading on same-path reload', async () => {
    const client = clientWith([{ value: 1 }, { value: 2 }]);
    const tracker = trackHook();
    const host = document.createElement('div');
    let root: Root | null = createRoot(host);
    let reload: () => void = () => {};
    function Probe() {
      const r = useResource<{ value: number }>(client, '/config/qq');
      reload = r.reload;
      tracker.push(r);
      return null;
    }
    await act(async () => { root!.render(<Probe />); });
    await act(async () => { await Promise.resolve(); });
    const firstLoad = tracker.values;
    expect(firstLoad[firstLoad.length - 1].data?.value).toBe(1);

    // reload：同路径不应出现 loading=true 的渲染（防闪断言）
    const countBefore = tracker.values.length;
    await act(async () => { reload(); });
    const during = tracker.values.slice(countBefore);
    expect(during.some(v => v.loading)).toBe(false);
    expect(during.every(v => v.data?.value === 1 || v.data?.value === 2)).toBe(true);
    expect(tracker.values[tracker.values.length - 1].data?.value).toBe(2);

    await act(async () => { root!.unmount(); root = null; });
  });

  it('clears data and shows loading when the path changes', async () => {
    const client = clientWith([{ value: 1 }, { value: 2 }]);
    const tracker = trackHook();
    const host = document.createElement('div');
    let root: Root | null = createRoot(host);
    let currentPath = '/a';
    function Probe() {
      const r = useResource<{ value: number }>(client, currentPath);
      tracker.push(r);
      return null;
    }
    await act(async () => { root!.render(<Probe />); });
    await act(async () => { await Promise.resolve(); });
    expect(tracker.values[tracker.values.length - 1].data?.value).toBe(1);
    currentPath = '/b';
    const countBefore = tracker.values.length;
    await act(async () => { root!.render(<Probe />); });
    // 路径切换：新路径的 effect 立即清 data 进 loading（与同路径刷新区分）。
    // act 会 flush 后续 promise，所以看渲染历史：切路径后第一次渲染 data 为空。
    const after = tracker.values.slice(countBefore);
    expect(after.length).toBeGreaterThan(0);
    expect(after[0].data).toBeUndefined();
    await act(async () => { await Promise.resolve(); });
    expect(tracker.values[tracker.values.length - 1].data?.value).toBe(2);
    await act(async () => { root!.unmount(); root = null; });
  });

  it('keeps old data visible when a reload fails', async () => {
    const client = clientWith([{ value: 1 }, new Error('boom')]);
    const tracker = trackHook();
    const host = document.createElement('div');
    let root: Root | null = createRoot(host);
    function Probe() {
      const r = useResource<{ value: number }>(client, '/x');
      tracker.push(r);
      return null;
    }
    await act(async () => { root!.render(<Probe />); });
    await act(async () => { await Promise.resolve(); });
    const last = () => tracker.values[tracker.values.length - 1];
    await act(async () => { last().reload(); });
    await act(async () => { await Promise.resolve(); });
    expect(last().error).toBe('boom');
    // 失败时旧数据仍在页面上，而不是空白
    expect(last().data?.value).toBe(1);
    await act(async () => { root!.unmount(); root = null; });
  });
});
