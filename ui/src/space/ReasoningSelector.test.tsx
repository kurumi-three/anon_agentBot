// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { ReasoningSelector } from './ReasoningSelector';
import type { TaskBridgeClient } from '../bridge';
import type { NativeBridge } from '../bridge/types';
import type { ReasoningReply, ReasoningEffort } from '../lib/reasoning';
import { wrapBridge } from '../bridge/client';
import { createHttpBridge } from '../bridge/http';
import { AdminClient } from '../admin/api';
import { SettingsPage } from '../admin/SettingsPage';

const options = [{ value: 'default', label: '模型默认' }, { value: 'off', label: '关闭' },
  { value: 'low', label: '低' }, { value: 'high', label: '高' }] as const;
const reply = (sessionId = 'one', effort: ReasoningEffort = 'default', revision = 0): ReasoningReply => ({ ok: true,
  preference: { sessionId, effort, revision, effectiveEffort: effort, model: 'deepseek-v4-pro', editable: true,
    options: [...options], notice: '' } });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { promise, resolve }; }
const cleanup: Array<() => void> = [];
afterEach(() => { act(() => { cleanup.splice(0).forEach(fn => fn()); }); vi.restoreAllMocks(); });
async function mount(sessionId = 'one') {
  const mocks = { sessionReasoning: vi.fn(async (id: string) => reply(id)),
    setSessionReasoning: vi.fn(async (id: string, effort: ReasoningEffort, revision: number) => reply(id, effort, revision + 1)) };
  const bridge = mocks as unknown as TaskBridgeClient;
  const node = document.body.appendChild(document.createElement('div'));
  const root = createRoot(node);
  const onDraft = vi.fn(), onMessage = vi.fn();
  cleanup.push(() => { root.unmount(); node.remove(); });
  const render = (id = sessionId, modelRevision = 'a') => root.render(<ReasoningSelector bridge={bridge} sessionId={id}
    modelRevision={modelRevision} draft="default" onDraft={onDraft} onMessage={onMessage} />);
  await act(async () => render());
  const select = () => node.querySelector('select')!;
  const choose = (value: string) => { select().value = value; select().dispatchEvent(new Event('change', { bubbles: true })); };
  return { mocks, node, root, render, select, choose, onDraft, onMessage };
}

it('edits a new-chat draft without writing any existing session', async () => {
  const ui = await mount('');
  await act(async () => ui.choose('low'));
  expect(ui.onDraft).toHaveBeenCalledWith('low');
  expect(ui.mocks.setSessionReasoning).not.toHaveBeenCalled();
});

it('saves the current revision, blocks double submits and discards an old-session acknowledgement', async () => {
  const ui = await mount(); const pending = deferred<ReasoningReply>();
  ui.mocks.setSessionReasoning.mockReturnValueOnce(pending.promise);
  act(() => { ui.choose('low'); ui.choose('high'); });
  expect(ui.mocks.setSessionReasoning).toHaveBeenCalledExactlyOnceWith('one', 'low', 0);
  expect(ui.select().disabled).toBe(true);
  await act(async () => ui.render('two'));
  await act(async () => pending.resolve(reply('one', 'low', 1)));
  expect(ui.select().value).toBe('default');
  expect(ui.select().disabled).toBe(false);
  expect(ui.onMessage).not.toHaveBeenCalled();
});

it('rereads after a conflict and uses the fresh revision for the next save', async () => {
  const ui = await mount();
  ui.mocks.setSessionReasoning.mockResolvedValueOnce({ ...reply('one', 'high', 2), ok: false, error: '设置已改变' });
  await act(async () => ui.choose('low'));
  expect(ui.node.textContent).toContain('重新读取思考设置');
  ui.mocks.sessionReasoning.mockResolvedValueOnce(reply('one', 'high', 2));
  await act(async () => ui.node.querySelector('button')!.click());
  expect(ui.select().value).toBe('high');
  await act(async () => ui.choose('low'));
  expect(ui.mocks.setSessionReasoning).toHaveBeenLastCalledWith('one', 'low', 2);
});

it('lets users clear an incompatible saved effort even on a model with no adjustable levels', async () => {
  const ui = await mount();
  const unknown = reply('one', 'high', 1);
  unknown.preference!.options = [options[0]];
  ui.mocks.sessionReasoning.mockResolvedValueOnce(unknown);
  await act(async () => ui.render('one', 'unknown'));
  expect(ui.select()).not.toBeNull();
  expect(ui.node.textContent).toContain('原档位不适用');
  await act(async () => ui.choose('default'));
  expect(ui.mocks.setSessionReasoning).toHaveBeenLastCalledWith('one', 'default', 1);
});

it('does not replace a saved selection with a late focus refresh', async () => {
  const ui = await mount(); const read = deferred<ReasoningReply>();
  ui.mocks.sessionReasoning.mockReturnValueOnce(read.promise);
  act(() => ui.select().dispatchEvent(new FocusEvent('focusin', { bubbles: true })));
  await act(async () => ui.choose('high'));
  await act(async () => read.resolve(reply()));
  expect(ui.select().value).toBe('high');
});

it('native first-send and update calls carry effort and concurrency revision', async () => {
  const native = { sendChatWithOptions: vi.fn((_text, _root, _preset, _refs, _effort, callback) => callback(JSON.stringify({ result: { ok: true, taskId: 'one' } }))),
    setSessionReasoning: vi.fn((_id, _effort, _revision, callback) => callback(JSON.stringify(reply('one', 'high', 3)))) };
  const bridge = wrapBridge(native as unknown as NativeBridge, true);
  await bridge.startChat('Review', 'E:\example', 'read-only', [], 'low');
  expect(native.sendChatWithOptions).toHaveBeenCalledWith('Review', 'E:\example', 'read-only', '[]', 'low', expect.any(Function));
  await bridge.setSessionReasoning('one', 'high', 2);
  expect(native.setSessionReasoning).toHaveBeenCalledWith('one', 'high', 2, expect.any(Function));
});

it('HTTP first-send and update calls carry the same preferences', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, init) => {
    const method = JSON.parse(String(init?.body)).method;
    const data = method === 'startChat' ? { result: { ok: true, taskId: 'one' }, snapshot: {} } : reply();
    return new Response(JSON.stringify({ ok: true, data }), { status: 200 });
  });
  const bridge = createHttpBridge('fixture');
  await bridge.setSessionReasoning('one', 'high', 2);
  expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toMatchObject({ method: 'setSessionReasoning', params: { sessionId: 'one', effort: 'high', revision: 2 } });
  await bridge.startChat('Review', 'example', 'read-only', [], 'low');
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body))).toMatchObject({ method: 'startChat', params: { text: 'Review', reasoningEffort: 'low' } });
});

it('shows a legacy enabled mode accurately and explicitly resets it when choosing model default', async () => {
  const client = new AdminClient('fixture');
  const settings = { revision: 'r', selectedProviderId: 'one', providers: [{ id: 'one', name: 'Fixture',
    baseUrl: 'https://fixture.invalid/v1', model: 'deepseek-v4-pro', temperature: 0.7, enabled: true,
    thinkingMode: 'enabled', reasoningEffort: 'default', hasCredential: true }] };
  const request = vi.spyOn(client, 'request').mockImplementation(async path => {
    if (path === '/settings' || path === '/providers') return settings as never;
    if (path === '/fallback') return { revision: 'r', providers: [], rests: [], limit: 10 } as never;
    if (path.startsWith('/models/reasoning')) return { options: [...options, { value: 'enabled', label: '开启' }] } as never;
    throw new Error(path);
  });
  const node = document.body.appendChild(document.createElement('div')); const root = createRoot(node);
  cleanup.push(() => { root.unmount(); node.remove(); });
  await act(async () => root.render(<SettingsPage client={client} />));
  await act(async () => [...node.querySelectorAll('button')].find(button => button.textContent?.includes('编辑 / 测试'))!.click());
  const select = node.querySelector<HTMLSelectElement>('[aria-label="模型默认思考强度"]')!;
  expect(select.value).toBe('enabled');
  await act(async () => { select.value = 'default'; select.dispatchEvent(new Event('change', { bubbles: true })); });
  await act(async () => node.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
  expect(request).toHaveBeenCalledWith('/providers', 'PUT', expect.objectContaining({ thinkingMode: 'default', reasoningEffort: 'default' }));
});
