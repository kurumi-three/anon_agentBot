// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { ComposerForm, type SlashCommandLookup } from './ComposerForm';
import type { SlashCommandsReply } from '../bridge/types';

const cleanup: Array<() => void> = [];
afterEach(() => act(() => { for (const fn of cleanup.splice(0)) fn(); }));

function mount(slashCommands: SlashCommandLookup) {
  const node = document.body.appendChild(document.createElement('div'));
  const root = createRoot(node);
  const onSend = vi.fn();
  const onChange = vi.fn();
  cleanup.push(() => { root.unmount(); node.remove(); });
  return {
    onSend, onChange,
    render: (value: string, key = 'one') => act(() => root.render(<ComposerForm key={key}
      value={value} onChange={onChange} onSend={onSend} slashCommands={slashCommands}
      disabled={false} hasImages={false} sendLabel="Send" inputLabel="Message" placeholder="" status="Running" />)),
    submit: () => act(() => {
      node.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    }),
    value: () => node.querySelector('textarea')!.value,
  };
}

it('retains an edited draft when a template read finishes late', async () => {
  let done!: (reply: SlashCommandsReply) => void;
  const ui = mount(() => new Promise(resolve => { done = resolve; }));
  ui.render('/review old');
  ui.submit();
  ui.render('new text I am still editing');
  await act(async () => done({ kind: 'template', body: 'This text is stale' }));
  expect(ui.value()).toBe('new text I am still editing');
  expect(ui.onChange).not.toHaveBeenCalled();
  expect(ui.onSend).not.toHaveBeenCalled();
});

it('does not send a late unknown command after the user switches to another composer', async () => {
  let done!: (reply: SlashCommandsReply) => void;
  const ui = mount(() => new Promise(resolve => { done = resolve; }));
  ui.render('/unregistered');
  ui.submit();
  ui.render('other session', 'two');
  await act(async () => done({ kind: 'unknown' }));
  expect(ui.value()).toBe('other session');
  expect(ui.onSend).not.toHaveBeenCalled();
});
