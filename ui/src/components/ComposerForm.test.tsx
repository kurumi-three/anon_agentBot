// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { ComposerForm, type SlashCommandLookup } from './ComposerForm';
import type { SlashCommandsReply } from '../bridge/types';

const cleanup: Array<() => void> = [];
afterEach(() => act(() => { for (const fn of cleanup.splice(0)) fn(); }));

function mount(slashCommands: SlashCommandLookup, onCompact?: (focus: string) => Promise<{ ok: boolean; message?: string; error?: string }>,
  onPlan?: (text: string, runtimeKind?: string) => Promise<boolean>, hasImages = false) {
  const node = document.body.appendChild(document.createElement('div'));
  const root = createRoot(node);
  const onSend = vi.fn();
  const onChange = vi.fn();
  cleanup.push(() => { root.unmount(); node.remove(); });
  return {
    onSend, onChange,
    render: (value: string, key = 'one') => act(() => root.render(<ComposerForm key={key}
      value={value} onChange={onChange} onSend={onSend} slashCommands={slashCommands} onCompact={onCompact}
      disabled={false} onPlan={onPlan} hasImages={hasImages} sendLabel="Send" inputLabel="Message" placeholder="" status="Running" />)),
    submit: () => act(() => {
      node.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    }),
    node,
    value: () => node.querySelector('textarea')!.value,
  };
}

it('creates a reviewed text delegation from the plus menu or /plan and never sends it as chat', async () => {
  const create = vi.fn(async () => true);
  const ui = mount(async () => ({ kind: 'catalog', names: ['plan'], directory: '' }), undefined, create);
  ui.render('整理读我');
  await act(async () => ui.node.querySelector<HTMLButtonElement>('.slash-help')!.click());
  const items = [...ui.node.querySelectorAll<HTMLButtonElement>('[role=option]')].filter(b => b.textContent?.includes('/plan'));
  expect(items).toHaveLength(1);
  act(() => items[0].click());
  expect(ui.onChange).toHaveBeenCalledWith('/plan 整理读我');
  ui.render('/plan 整理读我\n保留示例');
  expect(ui.value()).toBe('整理读我\n保留示例');
  await ui.submit();
  expect(create).toHaveBeenCalledWith('整理读我\n保留示例');
  expect(ui.onChange).toHaveBeenLastCalledWith('');
  expect(ui.onSend).not.toHaveBeenCalled();
});

it('keeps attachments and instructions when planning cannot accept images', async () => {
  const create = vi.fn(async () => true);
  const ui = mount(async () => ({ kind: 'catalog', names: [], directory: '' }), undefined, create, true);
  ui.render('/plan 整理图片');
  await ui.submit();
  expect(ui.node.querySelector('[role=alert]')?.textContent).toContain('附件');
  expect(create).not.toHaveBeenCalled();
  expect(ui.onChange).not.toHaveBeenCalled();
});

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

it('opens interactive command palette from button, supports click selection and status execution', async () => {
  const ui = mount(async () => ({
    kind: 'catalog',
    names: ['review', 'commit'],
    directory: 'E:/demo/.personai/slash-commands',
  }));
  ui.render('');
  await act(async () => {
    ui.node.querySelector<HTMLButtonElement>('.slash-help')!.click();
  });
  const palette = ui.node.querySelector('.slash-palette');
  expect(palette).not.toBeNull();
  expect(palette!.textContent).toContain('/status');
  expect(palette!.textContent).toContain('/review');
  expect(palette!.textContent).toContain('/commit');
  expect(palette!.textContent).toContain('复制模板目录');

  // Clicking template inserts "/review " for typing $ARGUMENTS.
  const reviewBtn = Array.from(ui.node.querySelectorAll<HTMLButtonElement>('.slash-palette-item'))
    .find(el => el.textContent?.includes('/review'))!;
  await act(async () => { reviewBtn.click(); });
  expect(ui.onChange).toHaveBeenCalledWith('/review ');
  expect(ui.node.querySelector('.slash-palette')).toBeNull();

  // Re-open and click /status -> displays status feedback immediately without onSend.
  await act(async () => {
    ui.node.querySelector<HTMLButtonElement>('.slash-help')!.click();
  });
  const statusBtn = Array.from(ui.node.querySelectorAll<HTMLButtonElement>('.slash-palette-item'))
    .find(el => el.textContent?.includes('/status'))!;
  await act(async () => { statusBtn.click(); });
  expect(ui.node.querySelector('.slash-feedback')?.textContent).toContain('Running');
  expect(ui.onSend).not.toHaveBeenCalled();
});

it('navigates command palette with keyboard arrows, Tab and Escape', async () => {
  const ui = mount(async () => ({
    kind: 'catalog',
    names: ['review'],
    directory: 'E:/demo/.personai/slash-commands',
  }));
  ui.render('');
  await act(async () => {
    ui.node.querySelector<HTMLButtonElement>('.slash-help')!.click();
  });
  const textarea = ui.node.querySelector('textarea')!;
  // Default active is index 0 (/status); ArrowDown twice moves to /review (index 2).
  await act(async () => {
    textarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true }));
    textarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true }));
  });
  const activeOption = ui.node.querySelector('.slash-palette-item.active');
  expect(activeOption?.textContent).toContain('/review');

  await act(async () => {
    textarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }));
  });
  expect(ui.onChange).toHaveBeenCalledWith('/review ');
  expect(ui.node.querySelector('.slash-palette')).toBeNull();

  // Re-open and close with Escape.
  await act(async () => {
    ui.node.querySelector<HTMLButtonElement>('.slash-help')!.click();
  });
  expect(ui.node.querySelector('.slash-palette')).not.toBeNull();
  await act(async () => {
    textarea.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
  });
  expect(ui.node.querySelector('.slash-palette')).toBeNull();
});

it('exposes /compact in palette and runs manual compaction with optional focus', async () => {
  const onCompact = vi.fn().mockResolvedValue({
    ok: true,
    message: '已压缩较早的 4 条消息（估算上下文 3200 → 900 tokens），完整记录仍保留。',
  });
  const ui = mount(async () => ({ kind: 'catalog', names: ['review'], directory: '' }), onCompact);
  ui.render('');
  await act(async () => {
    ui.node.querySelector<HTMLButtonElement>('.slash-help')!.click();
  });
  expect(ui.node.querySelector('.slash-palette')?.textContent).toContain('/compact');

  ui.render('/compact 保留接口改动');
  await act(async () => { ui.submit(); });
  expect(onCompact).toHaveBeenCalledWith('保留接口改动');
  expect(ui.onSend).not.toHaveBeenCalled();
  expect(ui.node.querySelector('.slash-feedback')?.textContent).toContain('已压缩较早的 4 条消息');
});

it('toggles plan mode from the bottom bar pill and switches segmented runner to codex_cli', async () => {
  const create = vi.fn(async () => true);
  const ui = mount(async () => ({ kind: 'catalog', names: [], directory: '' }), undefined, create);
  ui.render('重构登录模块');
  const toggleBtn = ui.node.querySelector<HTMLButtonElement>('.plan-toggle')!;
  expect(toggleBtn).not.toBeNull();
  act(() => toggleBtn.click());
  expect(ui.onChange).toHaveBeenCalledWith('/plan 重构登录模块');

  ui.render('/plan 重构登录模块');
  expect(ui.node.querySelector('form.composer-form')?.classList.contains('is-planning')).toBe(true);
  const tabs = [...ui.node.querySelectorAll<HTMLButtonElement>('.plan-runner-tab')];
  expect(tabs.map(b => b.textContent)).toEqual(['内置', 'Codex']);
  act(() => tabs[1].click());
  await ui.submit();
  expect(create).toHaveBeenCalledWith('重构登录模块', 'codex_cli');
});
