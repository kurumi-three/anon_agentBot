// @vitest-environment happy-dom
import { act, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { AdminClient } from './api';
import { CaptureStatusPanel, ExcludedApplications } from './PrivacyControls';

beforeEach(() => vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true));
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); delete document.documentElement.dataset.settingsVisible; });
const apps = { available: true, items: [{ process: 'NOTES.EXE', name: 'Notes' }, { process: 'calendar.exe', name: 'Calendar' }] };
async function mount(client: AdminClient) {
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  function View() {
    const [value, setValue] = useState(['notes']);
    return <><ExcludedApplications client={client} id="apps" value={value} onChange={setValue} /><output>{JSON.stringify(value)}</output></>;
  }
  await act(async () => root.render(<View />));
  const click = async (selector: string) => { await act(async () => host.querySelector<HTMLButtonElement>(selector)!.click()); };
  const button = async (text: string) => { await act(async () => Array.from(host.querySelectorAll('button')).find(item => item.textContent === text)!.click()); };
  return { host, click, button, dispose: async () => { await act(async () => root.unmount()); host.remove(); } };
}

it('preserves legacy names, prevents duplicate selection, searches and removes applications', async () => {
  const client = new AdminClient('fixture');
  vi.spyOn(client, 'request').mockResolvedValue(apps);
  const view = await mount(client);
  try {
    expect(view.host.querySelector('details')!.open).toBe(false);
    await view.click('#apps');
    expect(view.host.querySelector('.privacy-app-list button')!.hasAttribute('disabled')).toBe(true);
    await act(async () => {
      const search = view.host.querySelector<HTMLInputElement>('[type="search"]')!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(search, 'calendar');
      search.dispatchEvent(new Event('input', { bubbles: true }));
    });
    expect(view.host.querySelectorAll('.privacy-app-list .privacy-app-row')).toHaveLength(1);
    await view.click('.privacy-app-list button');
    expect(view.host.querySelector('dialog')).toBeNull();
    expect(view.host.querySelector('output')!.textContent).toBe('["notes","calendar.exe"]');
    await view.click('[aria-label="移除 notes"]');
    expect(view.host.querySelector('output')!.textContent).toBe('["calendar.exe"]');
  } finally { await view.dispose(); }
});

it('cancels foreground identification and ignores a result arriving after settings are hidden', async () => {
  vi.useFakeTimers();
  const client = new AdminClient('fixture');
  let finish!: (value: unknown) => void;
  const request = vi.spyOn(client, 'request').mockImplementation(async path => {
    if (path === '/privacy/applications') return apps as never;
    return await new Promise<unknown>(resolve => { finish = resolve; }) as never;
  });
  const view = await mount(client);
  try {
    await view.click('#apps');
    await view.button('识别当前应用');
    await view.button('取消识别');
    await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
    expect(request.mock.calls.filter(([path]) => path === '/privacy/foreground')).toHaveLength(0);
    await view.button('识别当前应用');
    for (let second = 0; second < 3; second++) await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(request.mock.calls.filter(([path]) => path === '/privacy/foreground')).toHaveLength(1);
    await act(async () => {
      document.documentElement.dataset.settingsVisible = 'false';
      window.dispatchEvent(new Event('personai:admin-visibility'));
    });
    await act(async () => finish({ process: 'calendar.exe', name: 'Calendar' }));
    expect(view.host.querySelector('dialog')).toBeNull();
    expect(view.host.querySelector('output')!.textContent).toBe('["notes"]');
  } finally { await view.dispose(); }
});

it('requires selecting an identified app before modifying the draft', async () => {
  vi.useFakeTimers();
  const client = new AdminClient('fixture');
  vi.spyOn(client, 'request').mockImplementation(async path => (path === '/privacy/applications' ? apps : { process: 'calendar.exe', name: 'Calendar' }) as never);
  const view = await mount(client);
  try {
    await view.click('#apps');
    await view.button('识别当前应用');
    for (let second = 0; second < 3; second++) await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(view.host.querySelector('.privacy-foreground')!.textContent).toContain('Calendar');
    expect(view.host.querySelector('output')!.textContent).toBe('["notes"]');
    await view.click('.privacy-foreground .privacy-app-row button');
    expect(view.host.querySelector('output')!.textContent).toBe('["notes","calendar.exe"]');
  } finally { await view.dispose(); }
});

it('refreshes capture state only while visible and clears polling on unmount', async () => {
  vi.useFakeTimers();
  const client = new AdminClient('fixture');
  const request = vi.spyOn(client, 'request').mockResolvedValue({ state: 'running', label: '正在运行', detail: '' });
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  try {
    await act(async () => root.render(<CaptureStatusPanel client={client} />));
    expect(host.textContent).toContain('正在运行');
    const initial = request.mock.calls.length;
    await act(async () => {
      document.documentElement.dataset.settingsVisible = 'false';
      window.dispatchEvent(new Event('personai:admin-visibility'));
      await vi.advanceTimersByTimeAsync(9000);
    });
    expect(request).toHaveBeenCalledTimes(initial);
    request.mockResolvedValue({ state: 'paused', label: '已暂停', detail: '前台应用已排除截图' });
    await act(async () => {
      document.documentElement.dataset.settingsVisible = 'true';
      window.dispatchEvent(new Event('personai:admin-visibility'));
    });
    expect(host.textContent).toContain('前台应用已排除截图');
    request.mockRejectedValue(new Error('offline'));
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(host.textContent).toContain('暂时无法读取感知状态');
  } finally { await act(async () => root.unmount()); host.remove(); }
  const calls = request.mock.calls.length;
  await act(async () => { await vi.advanceTimersByTimeAsync(9000); });
  expect(request).toHaveBeenCalledTimes(calls);
});
