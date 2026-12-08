// @vitest-environment happy-dom
import React from 'react';
import { act } from 'react-dom/test-utils';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ModelSwitcher } from './ModelSwitcher';
import type { TaskBridgeClient } from '../bridge';
import type { ChatModelsReply } from '../bridge/types';

const choices = [{ id: 'a', name: 'Alpha', model: 'chat-a' }, { id: 'b', name: 'Beta', model: 'chat-b' }];
const reply = (id = 'a', version = '1'): ChatModelsReply => ({ ok: true, selection: {
  revision: version, selectedProviderId: id, current: choices.find(p => p.id === id)!, choices,
} });
function pending<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { promise, resolve }; }
function harness() {
  let listener: ((value: ChatModelsReply) => void) | undefined;
  const unsubscribe = vi.fn(() => { listener = undefined; });
  const client = {
    chatModels: vi.fn(async () => reply()),
    selectChatModel: vi.fn(async () => reply('b', '2')),
    subscribeChatModels: vi.fn((callback: typeof listener) => { listener = callback; return unsubscribe; }),
  };
  return { client: client as unknown as TaskBridgeClient, mocks: client, unsubscribe, emit: (value: ChatModelsReply) => listener?.(value) };
}
const cleanups: Array<() => void> = [];
afterEach(() => { act(() => { for (const fn of cleanups.splice(0)) fn(); }); });
async function mount(h: ReturnType<typeof harness>) {
  const node = document.createElement('div'); document.body.appendChild(node);
  const root = createRoot(node); const onMessage = vi.fn(); const onSettings = vi.fn();
  cleanups.push(() => { root.unmount(); node.remove(); });
  await act(async () => root.render(<ModelSwitcher bridge={h.client} onMessage={onMessage} onSettings={onSettings} />));
  return { node, root, onMessage, onSettings, select: () => node.querySelector('select')! };
}
describe('quick default model picker', () => {
  it('keeps a settings event over a late initial read and unsubscribes on unmount', async () => {
    const h = harness(); const read = pending<ChatModelsReply>(); h.mocks.chatModels.mockReturnValueOnce(read.promise);
    const ui = await mount(h);
    await act(async () => { h.emit(reply('b', '2')); read.resolve(reply()); });
    expect(ui.select().value).toBe('b');
    act(() => cleanups.pop()!()); expect(h.unsubscribe).toHaveBeenCalledOnce();
  });
  it('sends the current revision, blocks duplicate changes, and preserves a newer event before acknowledgement', async () => {
    const h = harness(); const save = pending<ChatModelsReply>(); h.mocks.selectChatModel.mockReturnValueOnce(save.promise);
    const ui = await mount(h);
    act(() => {
      ui.select().value = 'b'; ui.select().dispatchEvent(new Event('change', { bubbles: true }));
      ui.select().dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(ui.select().disabled).toBe(true);
    expect(h.mocks.selectChatModel).toHaveBeenCalledExactlyOnceWith('b', '1');
    await act(async () => { h.emit(reply('a', '3')); save.resolve(reply('b', '2')); });
    expect(ui.select().value).toBe('a'); expect(ui.select().disabled).toBe(false);
  });
  it('refreshes conflict state and reports an error without claiming success', async () => {
    const h = harness(); h.mocks.selectChatModel.mockResolvedValueOnce({ ...reply('a', '2'), ok: false, conflict: true, error: '配置已变化，请重新选择。' });
    const ui = await mount(h);
    await act(async () => { ui.select().value = 'b'; ui.select().dispatchEvent(new Event('change', { bubbles: true })); });
    expect(ui.select().value).toBe('a'); expect(ui.select().disabled).toBe(false);
    expect(ui.node.querySelector('[role="alert"]')?.textContent).toContain('配置已变化');
    expect(ui.onMessage).toHaveBeenLastCalledWith('配置已变化，请重新选择。');
  });
  it('ignores a save from an old bridge after reconnecting', async () => {
    const old = harness(); const save = pending<ChatModelsReply>(); old.mocks.selectChatModel.mockReturnValueOnce(save.promise);
    const ui = await mount(old);
    act(() => { ui.select().value = 'b'; ui.select().dispatchEvent(new Event('change', { bubbles: true })); });
    const current = harness();
    await act(async () => ui.root.render(<ModelSwitcher bridge={current.client} onMessage={ui.onMessage} onSettings={ui.onSettings} />));
    await act(async () => save.resolve({ ok: false, error: 'old failure' }));
    expect(ui.select().value).toBe('a'); expect(ui.onMessage).not.toHaveBeenCalled();
    expect(ui.node.querySelector('[role="alert"]')).toBeNull(); expect(old.unsubscribe).toHaveBeenCalledOnce();
  });
  it('offers settings when there are no available chat models', async () => {
    const h = harness(); h.mocks.chatModels.mockResolvedValueOnce({ ok: true, selection: { revision: '1', selectedProviderId: '', current: null, choices: [] } });
    const ui = await mount(h); expect(ui.select().disabled).toBe(true);
    act(() => ui.node.querySelector('button')!.click()); expect(ui.onSettings).toHaveBeenCalledOnce();
  });
});
