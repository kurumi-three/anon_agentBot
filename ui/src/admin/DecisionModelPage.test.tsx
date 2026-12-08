// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AdminClient } from './api';
import { DecisionModelPage, type DecisionModelSnapshot } from './DecisionModelPage';

let host: HTMLDivElement;
let root: Root;
afterEach(async () => {
  await act(async () => root?.unmount());
  host?.remove();
  vi.restoreAllMocks();
});

async function renderPage(overrides: Partial<DecisionModelSnapshot> = {}) {
  const client = new AdminClient('fixture');
  let snapshot: DecisionModelSnapshot = {
    revision: 'd'.repeat(64), mode: 'off', baseUrl: '', model: '', protocol: 'decisions',
    hasCredential: false, localModel: 'multilingual', configurationHost: 'synthetic-server',
    localDecision: { available: false, loaded: false, error: '' }, ...overrides,
  };
  const request = vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
    if (path === '/decision-model' && (!method || method === 'GET')) return snapshot as never;
    if (path === '/decision-model/probe') return { ok: true, message: '连接正常 · 实测 92 ms' } as never;
    if (path === '/decision-model' && method === 'PUT') {
      const edit = body as Record<string, unknown>;
      snapshot = {
        ...snapshot, revision: 'e'.repeat(64), mode: edit.mode as DecisionModelSnapshot['mode'],
        baseUrl: String(edit.baseUrl), model: String(edit.model), protocol: edit.protocol as DecisionModelSnapshot['protocol'],
        hasCredential: !edit.clearCredential && (Boolean(edit.credential) || snapshot.hasCredential),
      };
      return snapshot as never;
    }
    throw new Error('Unexpected request');
  });
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
  await act(async () => root.render(<DecisionModelPage client={client} />));
  return { request, updateServer: (patch: Partial<DecisionModelSnapshot>) => { snapshot = { ...snapshot, ...patch }; } };
}
function button(text: string) {
  return [...host.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent === text)!;
}
async function choose(mode: string) {
  await act(async () => host.querySelector<HTMLInputElement>(`input[type="radio"][value="${mode}"]`)!.click());
}
async function type(suffix: string, value: string) {
  const input = host.querySelector<HTMLInputElement>(`input[id$="-${suffix}"]`)!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

const remote = { mode: 'remote' as const, baseUrl: 'https://api.example.com/v1', model: 'fixture-model' };

describe('DecisionModelPage', () => {
  it('shows compact modes, accepts custom parameters, probes and saves', async () => {
    const { request } = await renderPage();
    expect(host.textContent).toContain('synthetic-server');
    expect(host.querySelectorAll('input[type="radio"]')).toHaveLength(3);
    expect(host.textContent).not.toContain('一键填入');
    expect(host.querySelector('.dsh-preset-chip')).toBeNull();
    await choose('remote');
    expect(host.querySelector('details')!.open).toBe(false);
    await type('url', remote.baseUrl);
    await type('model', remote.model);
    await type('key', 'synthetic-key');
    await act(async () => button('测试连接').click());
    expect(request).toHaveBeenCalledWith('/decision-model/probe', 'POST', {
      ...remote, protocol: 'decisions', credential: 'synthetic-key', clearCredential: false, localModel: 'multilingual',
    }, 30_000, expect.any(AbortSignal));
    expect(host.textContent).toContain('92 ms');
    await act(async () => button('保存设置').click());
    expect(request).toHaveBeenCalledWith('/decision-model', 'PUT', expect.objectContaining({
      ...remote, protocol: 'decisions', credential: 'synthetic-key', revision: 'd'.repeat(64),
    }));
    expect(host.textContent).toContain('已保存');
    expect(host.textContent).toContain('92 ms');
    expect(host.querySelector<HTMLInputElement>('input[type="password"]')!.value).toBe('');
    await type('model', 'changed-model');
    expect(host.textContent).not.toContain('92 ms');
    expect(host.textContent).toContain('尚未测试');
  });

  it('preserves an existing chat protocol and tests clearing a saved credential', async () => {
    const { request } = await renderPage({ ...remote, protocol: 'anthropic', hasCredential: true });
    expect(host.querySelector('select')!.value).toBe('anthropic');
    expect(host.querySelector<HTMLInputElement>('input[type="password"]')!.placeholder).toContain('已保存');
    await act(async () => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click());
    await act(async () => button('测试连接').click());
    expect(request).toHaveBeenLastCalledWith('/decision-model/probe', 'POST', expect.objectContaining({
      protocol: 'anthropic', clearCredential: true, credential: null,
    }), 30_000, expect.any(AbortSignal));
    await act(async () => button('保存设置').click());
    expect(request).toHaveBeenLastCalledWith('/decision-model', 'PUT', expect.objectContaining({
      protocol: 'anthropic', clearCredential: true, credential: null,
    }));
    expect(host.querySelector('input[type="checkbox"]')).toBeNull();
  });

  it('cancels a pending test and ignores its late response', async () => {
    const { request } = await renderPage(remote);
    let resolve: (value: unknown) => void = () => undefined;
    request.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
    await act(async () => button('测试连接').click());
    const signal = request.mock.lastCall![4]!;
    await act(async () => button('取消测试').click());
    expect(signal.aborted).toBe(true);
    await type('model', 'another-model');
    await act(async () => resolve({ ok: true, message: 'stale response' }));
    expect(host.textContent).not.toContain('stale response');
    expect(button('测试连接').disabled).toBe(false);
    await act(async () => button('测试连接').click());
    expect(host.textContent).toContain('92 ms');
  });

  it('retains edits when a background refresh reports a conflicting revision', async () => {
    const { request, updateServer } = await renderPage(remote);
    await type('model', 'my-unsaved-model');
    updateServer({ revision: 'f'.repeat(64), model: 'other-window-model' });
    await act(async () => window.dispatchEvent(new Event('personai:admin-soft-refresh')));
    expect(host.querySelector<HTMLInputElement>('input[id$="-model"]')!.value).toBe('my-unsaved-model');
    expect(host.textContent).toContain('当前输入已保留');
    expect(button('保存设置').disabled).toBe(true);
    await act(async () => button('放弃修改并载入最新配置').click());
    expect(host.querySelector<HTMLInputElement>('input[id$="-model"]')!.value).toBe('other-window-model');
    await type('model', 'revised-model');
    await act(async () => button('保存设置').click());
    expect(request).toHaveBeenLastCalledWith('/decision-model', 'PUT', expect.objectContaining({ revision: 'f'.repeat(64) }));
  });

  it('requires saving a changed Laya checkpoint before testing', async () => {
    await renderPage({ ...remote, mode: 'local', localDecision: { available: true, loaded: false, error: '' } });
    expect(button('测试连接').disabled).toBe(false);
    const variant = host.querySelector<HTMLSelectElement>('select[id$="-variant"]')!;
    await act(async () => {
      variant.value = 'english';
      variant.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(button('测试连接').disabled).toBe(true);
    expect(host.textContent).toContain('模型规格已修改，请先保存');
    await act(async () => button('保存设置').click());
    expect(button('测试连接').disabled).toBe(false);
  });

  it('keeps a failed save editable and reports Laya dependency availability', async () => {
    const { request } = await renderPage(remote);
    await type('model', 'draft-model');
    request.mockRejectedValueOnce(new Error('保存失败'));
    await act(async () => button('保存设置').click());
    expect(host.querySelector<HTMLInputElement>('input[id$="-model"]')!.value).toBe('draft-model');
    expect(button('保存设置').disabled).toBe(false);
    await choose('local');
    expect(host.textContent).toContain('服务端尚未安装');
    expect(button('测试连接').disabled).toBe(true);
  });
});
