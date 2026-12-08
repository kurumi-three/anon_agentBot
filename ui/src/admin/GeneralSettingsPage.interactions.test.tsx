// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { AdminClient } from './api';
import { GeneralSettingsPage } from './GeneralSettingsPage';

beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); });
afterEach(() => vi.unstubAllGlobals());
it('keeps unrelated controls usable while another section saves slowly', async () => {
  const client = new AdminClient('fixture');
  const values = { 'uiTheme.mode': 'Auto', 'uiTheme.presetId': 'personai', 'notifications.enabled': true, 'deskNotes.enabled': true, 'composer.busySendMode': 'queue' };
  let finishTheme!: (data: unknown) => void;
  const theme = new Promise(resolve => { finishTheme = resolve; });
  const request = vi.spyOn(client, 'request').mockImplementation(async (path, method, body) => {
    if (method !== 'PUT') return { revision: 'r1', values, fields: [] } as never;
    if (path === '/config/appearance') return await theme as never;
    return { revision: 'r2', values: (body as { values: unknown }).values, fields: [] } as never;
  });
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  const input = (id: string) => host.querySelector<HTMLInputElement>('#general-' + id)!;
  try {
    await act(async () => root.render(<GeneralSettingsPage client={client} />));
    const feedback = host.querySelector('.general-settings-feedback')!;
    expect(feedback).not.toBeNull();
    await act(async () => {
      const mode = input('theme-mode'); mode.value = 'Dark'; mode.dispatchEvent(new Event('change', { bubbles: true }));
    });
    expect(input('theme-mode').disabled).toBe(true);
    expect(host.querySelector('.general-settings-feedback')).toBe(feedback);
    expect(feedback.textContent).toContain('正在保存设置');
    expect(input('theme-mode').value).toBe('Dark');
    expect(input('notifications').disabled).toBe(false);
    expect(input('permission-preset').disabled).toBe(false);
    await act(async () => input('notifications').click());
    expect(request.mock.calls.some(([path, method]) => path === '/config/behavior' && method === 'PUT')).toBe(true);
    expect(input('notifications').checked).toBe(false);
    expect(input('theme-mode').disabled).toBe(true);
    await act(async () => finishTheme({ revision: 'r2', fields: [], values: { ...values, 'uiTheme.mode': 'Dark' } }));
    expect(input('theme-mode').disabled).toBe(false);
    expect(host.querySelector('.general-settings-feedback')).toBe(feedback);
    expect(feedback.querySelectorAll('.notice')).toHaveLength(1);
    expect(feedback.textContent).toContain('外观模式已更新');
  } finally { await act(async () => root.unmount()); host.remove(); }
});
