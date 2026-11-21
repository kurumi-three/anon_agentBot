// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, vi } from 'vitest';
import { AdminClient } from './api';
import { contextWindowValue, SettingsPage } from './SettingsPage';

describe('context window field', () => {
  it('blank means no manual override', () => {
    expect(contextWindowValue('')).toBeNull();
    expect(contextWindowValue('   ')).toBeNull();
  });

  it('accepts a plain integer and common separators', () => {
    expect(contextWindowValue('128000')).toBe(128000);
    expect(contextWindowValue('128,000')).toBe(128000);
    expect(contextWindowValue('128，000')).toBe(128000);
    expect(contextWindowValue(' 1_000_000 ')).toBe(1000000);
  });

  it('refuses values that are not a window', () => {
    for (const bad of ['128k', '1.5', '-1', '999', '10000001', 'abc', '1e6']) {
      expect(contextWindowValue(bad)).toBeUndefined();
    }
  });

  it('keeps the range the server enforces', () => {
    expect(contextWindowValue('1000')).toBe(1000);
    expect(contextWindowValue('10000000')).toBe(10000000);
  });
});

it('shows the selected model window and saves it without carrying over the previous model override', async () => {
  const client = new AdminClient('fixture');
  const settings = { revision: 'revision', selectedProviderId: 'p1', providers: [{
    id: 'p1', name: 'Fixture', baseUrl: 'https://fixture.invalid/v1', model: 'old', enabled: true,
    contextWindow: 64_000, detectedContextWindow: 128_000,
  }] };
  const request = vi.spyOn(client, 'request').mockImplementation(async path => {
    if (path === '/settings' || path === '/providers') return settings as never;
    if (path === '/fallback') return { revision: 'revision', providers: [], rests: [], limit: 10 } as never;
    if (path === '/providers/check') return {
      ok: true, models: ['old', 'target', 'unknown'], contextWindows: { old: 128_000, target: 256_000, unknown: null },
    } as never;
    throw new Error(`Unexpected request: ${path}`);
  });
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  const click = (text: string) => [...host.querySelectorAll('button')].find(b => b.textContent?.includes(text))!.click();
  try {
    await act(async () => { root.render(<SettingsPage client={client} />); });
    await act(async () => { click('编辑 / 测试'); });
    expect(host.textContent).toContain('手动填写：');
    await act(async () => { click('读取模型列表'); });
    const select = host.querySelector('option[value="target"]')!.closest('select')!;
    const choose = async (value: string) => act(async () => {
      select.value = value;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await choose('unknown');
    expect(host.textContent).toContain('上下文窗口未知。');
    await choose('target');
    expect(host.textContent).toContain(`自动识别：${(256_000).toLocaleString()} token。`);
    await act(async () => { host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
    expect(request).toHaveBeenCalledWith('/providers', 'PUT', expect.objectContaining({
      model: 'target', contextWindow: null, detectedContextWindow: 256_000,
    }));
  } finally {
    await act(async () => { root.unmount(); });
    host.remove();
  }
});
