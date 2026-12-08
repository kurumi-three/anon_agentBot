// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, vi } from 'vitest';
import { AdminClient } from './api';
import { contextWindowValue, formatTokenCapacity, maxTokensValue, SettingsPage } from './SettingsPage';

describe('context window and max output capacity fields', () => {
  it('blank means no manual override', () => {
    expect(contextWindowValue('')).toBeNull();
    expect(contextWindowValue('   ')).toBeNull();
    expect(maxTokensValue('')).toBeNull();
  });

  it('accepts plain integers, separators, and K/M shorthand like 400k or 1M', () => {
    expect(contextWindowValue('128000')).toBe(128000);
    expect(contextWindowValue('128,000')).toBe(128000);
    expect(contextWindowValue('128，000')).toBe(128000);
    expect(contextWindowValue(' 1_000_000 ')).toBe(1000000);
    expect(contextWindowValue('400k')).toBe(400_000);
    expect(contextWindowValue('256K')).toBe(256_000);
    expect(contextWindowValue('1M')).toBe(1_000_000);
    expect(contextWindowValue('1.5m')).toBe(1_500_000);
    expect(maxTokensValue('32K')).toBe(32_000);
    expect(maxTokensValue('64k')).toBe(64_000);
    expect(formatTokenCapacity(400_000)).toBe('400K');
    expect(formatTokenCapacity(1_000_000)).toBe('1M');
    expect(formatTokenCapacity(1_048_576)).toBe('1M');
    expect(formatTokenCapacity(131_072)).toBe('128K');
  });

  it('refuses values that are not a valid window', () => {
    for (const bad of ['1.5', '-1', '999', '0k', '10000001', 'abc', '1e6']) {
      expect(contextWindowValue(bad)).toBeUndefined();
    }
    expect(maxTokensValue('100')).toBeUndefined();
    expect(maxTokensValue('2M')).toBeUndefined();
  });

  it('keeps the range the server enforces', () => {
    expect(contextWindowValue('1000')).toBe(1000);
    expect(contextWindowValue('10000000')).toBe(10000000);
    expect(maxTokensValue('256')).toBe(256);
    expect(maxTokensValue('1M')).toBe(1_000_000);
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
    await act(async () => { click('32K'); });
    await act(async () => {
      const outBtn = [...host.querySelectorAll<HTMLButtonElement>('[aria-label="最大输出快捷容量"] button')].find(b => b.textContent === '16K')!;
      outBtn.click();
    });
    await act(async () => { host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); });
    expect(request).toHaveBeenCalledWith('/providers', 'PUT', expect.objectContaining({
      model: 'target', contextWindow: 32_000, maxTokens: 16_000, detectedContextWindow: 256_000,
    }));
  } finally {
    await act(async () => { root.unmount(); });
    host.remove();
  }
});

it('renders compact single-row provider cards and omits empty feedback gap when idle', async () => {
  const client = new AdminClient('fixture');
  const settings = { revision: 'r1', selectedProviderId: 'p1', providers: [
    { id: 'p1', name: 'DeepSeek', baseUrl: 'https://api.deepseek.com/v1', model: 'deepseek-chat', enabled: true, hasCredential: true, supportsImages: true },
    { id: 'p2', name: 'MissingKey', baseUrl: 'https://openrouter.ai/api/v1', model: 'claude-sonnet', enabled: true, hasCredential: false },
  ] };
  vi.spyOn(client, 'request').mockImplementation(async path => {
    if (path === '/settings') return settings as never;
    if (path === '/fallback') return { revision: 'r1', providers: [], rests: [], limit: 10 } as never;
    throw new Error(`Unexpected request: ${path}`);
  });
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  try {
    await act(async () => { root.render(<SettingsPage client={client} />); });
    expect(host.querySelector('.settings-feedback')).toBeNull();
    const rows = host.querySelectorAll('.model-provider .model-provider-row');
    expect(rows.length).toBe(2);
    expect(rows[0]!.querySelector('.provider-dot.ready')).not.toBeNull();
    expect(rows[0]!.textContent).toContain('api.deepseek.com');
    expect(rows[1]!.querySelector('.provider-dot.missing')).not.toBeNull();
    expect(rows[1]!.textContent).toContain('未配密钥');
  } finally {
    await act(async () => { root.unmount(); });
    host.remove();
  }
});

it('opens DSH-style PopoverSelect on first click, guards embedding-only models, and supports 1-click set-default', async () => {
  const client = new AdminClient('fixture');
  let selectedId = 'p1';
  const makeSettings = () => ({
    revision: 'r1',
    selectedProviderId: selectedId,
    providers: [
      { id: 'p1', name: 'dp', baseUrl: 'https://api.deepseek.com/v1', model: 'deepseek-v4-pro', enabled: true, hasCredential: true, supportsImages: true, contextWindow: 1_048_576 },
      { id: 'p2', name: 'ultr', baseUrl: 'https://relay.example.com/v1', model: 'deepseek-v4.1-flash', enabled: true, hasCredential: true },
      { id: 'p3', name: '本地向量 BGE-small（仅记忆）', baseUrl: 'http://127.0.0.1:11434/v1', model: 'bge-small-zh-v1.5-chunked-v1', enabled: true, hasCredential: true },
      { id: 'p4', name: '硅基向量', baseUrl: 'https://api.siliconflow.cn/v1', model: 'BAAI/bge-m3', enabled: true, hasCredential: true },
    ],
  });
  const request = vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
    if (path === '/settings' && method === 'PUT') {
      selectedId = (body as { selectedProviderId: string }).selectedProviderId;
      return makeSettings() as never;
    }
    if (path === '/settings') return makeSettings() as never;
    if (path === '/fallback') return { revision: 'r1', providers: [], rests: [], limit: 10 } as never;
    throw new Error(`Unexpected request: ${path}`);
  });

  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  try {
    await act(async () => { root.render(<SettingsPage client={client} />); });

    // Binary 1048576 renders cleanly as 1M
    expect(host.textContent).toContain('1M');
    expect(host.textContent).not.toContain('1048576');

    // Single click on PopoverSelect trigger opens portaled listbox immediately
    const trigger = host.querySelector<HTMLElement>('.default-model-select .p-select-trigger')!;
    await act(async () => { trigger.click(); });
    const listbox = document.body.querySelector('[role="listbox"]')!;
    expect(listbox).not.toBeNull();

    // Managed local BGE-small is hidden completely; remote embedding-only provider is guarded (disabled)
    expect(host.textContent).not.toContain('本地向量 BGE-small');
    const options = [...listbox.querySelectorAll<HTMLButtonElement>('[role="option"]')];
    expect(options.some(b => b.textContent?.includes('BGE-small'))).toBe(false);
    const embedOpt = options.find(b => b.textContent?.includes('硅基向量'))!;
    expect(embedOpt.disabled).toBe(true);
    expect(embedOpt.textContent).toContain('仅记忆');

    // Clicking another chat model option selects & closes cleanly
    const targetOpt = options.find(b => b.textContent?.includes('ultr'))!;
    await act(async () => { targetOpt.click(); });
    expect(request).toHaveBeenCalledWith('/settings', 'PUT', expect.objectContaining({ selectedProviderId: 'p2' }));

    // 1-click "设为默认" button on non-default chat provider row also switches directly
    const setDefaultBtn = host.querySelector<HTMLButtonElement>('.provider-set-default-btn')!;
    expect(setDefaultBtn).not.toBeNull();
    await act(async () => { setDefaultBtn.click(); });
    expect(request).toHaveBeenLastCalledWith('/settings', 'PUT', expect.objectContaining({ selectedProviderId: 'p1' }));
  } finally {
    await act(async () => { root.unmount(); });
    host.remove();
  }
});

it('starts Add Service with empty Base URL placeholder, guards IME composition Escape, and navigates to vector recall settings', async () => {
  const client = new AdminClient('fixture');
  const onNavigate = vi.fn();
  const settings = {
    revision: 'r1',
    selectedProviderId: 'p1',
    providers: [
      { id: 'p1', name: 'dp', baseUrl: 'https://api.deepseek.com/v1', model: 'deepseek-v4-pro', enabled: true, hasCredential: true },
      { id: 'p3', name: '本地向量 BGE-small（仅记忆）', baseUrl: 'http://127.0.0.1:11434/v1', model: 'bge-small-zh-v1.5-chunked-v1', enabled: true, hasCredential: true },
      { id: 'p4', name: '硅基向量', baseUrl: 'https://api.siliconflow.cn/v1', model: 'BAAI/bge-m3', enabled: true, hasCredential: true },
    ],
  };
  const request = vi.spyOn(client, 'request').mockImplementation(async (path, method) => {
    if (path === '/settings') return settings as never;
    if (path === '/fallback') return { revision: 'r1', providers: [], rests: [], limit: 10 } as never;
    if (path.startsWith('/models/reasoning')) return { options: [{ value: 'default', label: '模型默认' }] } as never;
    if (path === '/providers' && method === 'PUT') return settings as never;
    throw new Error(`Unexpected request: ${path}`);
  });

  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  try {
    await act(async () => { root.render(<SettingsPage client={client} onNavigate={onNavigate} />); });

    // Vector model shortcut jumps directly to standalone vector-model tab
    const vectorBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.includes('向量模型设置'))!;
    expect(vectorBtn).not.toBeNull();
    await act(async () => { vectorBtn.click(); });
    expect(onNavigate).toHaveBeenCalledWith('vector-model');

    // Open "+ 添加服务" modal
    const addBtn = [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.includes('添加服务'))!;
    await act(async () => { addBtn.click(); });

    const dialog = host.querySelector<HTMLDialogElement>('dialog.editor')!;
    expect(dialog).not.toBeNull();
    const inputs = [...dialog.querySelectorAll<HTMLInputElement>('.dsh-form-grid-2 input')];
    const [nameInput, urlInput] = inputs;
    expect(nameInput).toBeDefined();
    expect(urlInput).toBeDefined();

    // Display name auto-focused; Base URL starts empty with example placeholder only
    expect(document.activeElement).toBe(nameInput);
    expect(urlInput!.value).toBe('');
    expect(urlInput!.placeholder).toContain('https://');

    // Simulate Chinese IME composition: cancel event during composition must NOT close modal
    await act(async () => {
      nameInput!.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
      const cancelEvt = new Event('cancel', { bubbles: false, cancelable: true });
      dialog.dispatchEvent(cancelEvt);
      expect(cancelEvt.defaultPrevented).toBe(true);
    });
    expect(host.querySelector('dialog.editor')).not.toBeNull();

    // Finish Chinese IME input and save provider with Chinese display name
    const setNativeValue = (el: HTMLInputElement, val: string) => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(el, val);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };
    await act(async () => {
      setNativeValue(nameInput!, '硅基流动');
      nameInput!.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '硅基流动' }));
      setNativeValue(urlInput!, 'https://api.siliconflow.cn/v1');
      const modelInput = dialog.querySelector<HTMLInputElement>('.dsh-model-input-row input')!;
      setNativeValue(modelInput, 'deepseek-ai/DeepSeek-V3');
    });
    await act(async () => {
      dialog.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    expect(request).toHaveBeenCalledWith('/providers', 'PUT', expect.objectContaining({
      name: '硅基流动',
      baseUrl: 'https://api.siliconflow.cn/v1',
      model: 'deepseek-ai/DeepSeek-V3',
    }));
  } finally {
    await act(async () => { root.unmount(); });
    host.remove();
  }
});
