// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it } from 'vitest';
import { ConfirmHost, confirmAction } from './ConfirmDialog';

const cleanups: Array<() => void> = [];
afterEach(() => {
  act(() => cleanups.splice(0).forEach(fn => fn()));
});

function mountHost() {
  const hostEl = document.createElement('div');
  document.body.appendChild(hostEl);
  const root = createRoot(hostEl);
  act(() => root.render(<ConfirmHost />));
  cleanups.push(() => {
    root.unmount();
    hostEl.remove();
  });
}

it('renders custom modal via portal and resolves true on confirm', async () => {
  mountHost();
  let result: boolean | null = null;
  let pending!: Promise<boolean>;
  act(() => {
    pending = confirmAction({
      title: '删除会话记录',
      description: '完整讨论记录将一并删除，且无法恢复。',
      confirmLabel: '删除',
      tone: 'danger',
    });
    void pending.then(v => { result = v; });
  });
  const dialog = document.body.querySelector('[role="alertdialog"]');
  expect(dialog).toBeTruthy();
  expect(dialog!.textContent).toContain('删除会话记录');
  const confirmBtn = dialog!.querySelector<HTMLButtonElement>('.pai-modal-btn.danger');
  expect(confirmBtn).toBeTruthy();
  await act(async () => {
    confirmBtn!.click();
    await pending;
  });
  expect(result).toBe(true);
  expect(document.body.querySelector('[role="alertdialog"]')).toBeNull();
});

it('resolves false on Escape or backdrop click', async () => {
  mountHost();
  let pending!: Promise<boolean>;
  act(() => {
    pending = confirmAction({ title: '确认操作', confirmLabel: '继续' });
  });
  await act(async () => {
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
  });
  expect(await pending).toBe(false);

  act(() => {
    pending = confirmAction({ title: '再次确认' });
  });
  const mask = document.body.querySelector<HTMLElement>('.pai-modal-mask');
  expect(mask).toBeTruthy();
  await act(async () => {
    mask!.click();
  });
  expect(await pending).toBe(false);
});
