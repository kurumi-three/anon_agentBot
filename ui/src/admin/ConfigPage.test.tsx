// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AdminClient } from './api';
import { ConfigPage } from './ManagementPages';

const config = {
  section: 'privacy', revision: 'r1',
  fields: [
    { key: 'privacy.fullscreenDoNotDisturb', label: '全屏免打扰', kind: 'boolean', default: false },
    { key: 'privacy.excludedProcesses', label: '截图排除应用', kind: 'lines', default: [] },
  ],
  values: { 'privacy.fullscreenDoNotDisturb': false, 'privacy.excludedProcesses': [] as string[] },
};
const response = (data: unknown) => new Response(JSON.stringify({ ok: true, data }));
beforeEach(() => { vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true); });
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

async function mount(section = 'privacy', compactHeader = false) {
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  await act(async () => { root.render(<ConfigPage client={new AdminClient('test-only')} section={section} compactHeader={compactHeader} title="设置" />); });
  const toggle = () => host.querySelector<HTMLInputElement>('[role="switch"]')!;
  const submit = async () => { await act(async () => { host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); }); };
  const dispose = async () => { await act(async () => root.unmount()); host.remove(); };
  return { host, toggle, submit, dispose };
}

it.each([true, false])('locates a QQ field error and retains the edited group (compact=%s)', async compact => {
  const groups = { key: 'group_ids', label: '允许接入的群号', kind: 'lines', default: [],
    linePattern: '[1-9][0-9]{4,19}', lineHint: '请填写 5～20 位数字，首位不能为 0。' };
  const tools = { key: 'friend_tools', label: '好友可用的工具', kind: 'tool-choices', default: [],
    choices: [{ id: 'web_search', label: '联网搜索' }] };
  const fields = [...Array.from({ length: 5 }, (_, i) => ({ key: 'option' + i, label: '选项' + i, kind: 'text', default: '' })), groups, tools];
  const qq = { section: 'qq', revision: 'r1', fields, values: Object.fromEntries(fields.map(f => [f.key, f.default])) };
  const fetchMock = vi.fn().mockResolvedValueOnce(response(qq)).mockResolvedValueOnce(new Response(JSON.stringify({
    ok: false, error: { message: '好友可用的工具：所选工具已停用，请重新选择。', details: { field: 'friend_tools' } },
  }), { status: 422 })).mockResolvedValueOnce(response(qq));
  vi.stubGlobal('fetch', fetchMock);
  const view = await mount('qq', compact);
  try {
    const input = view.host.querySelector('textarea')!;
    const write = async (value: string) => act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(input, value);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await write('965872020\n\n0');
    expect(view.host.querySelector('.config-field-error')?.textContent).toContain('第 3 行');
    await view.submit();
    expect(input.closest('details')?.open).toBe(true);
    expect(document.activeElement).toBe(input);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await write('965872020\n1094190456');
    expect(input.hasAttribute('aria-invalid')).toBe(false);
    await view.submit();
    const toolField = view.host.querySelector('.tool-choice-control')!;
    expect(toolField.closest('details')?.open).toBe(true);
    expect(document.activeElement).toBe(toolField);
    expect(view.host.querySelector('[role="alert"]')?.nextElementSibling?.className).toBe('dsh-pcard-footer');
    expect(view.host.querySelector('[role="alert"]')?.textContent).toContain('所选工具已停用');
    expect(input.value).toBe('965872020\n1094190456');
  } finally { await view.dispose(); }
});

describe('privacy settings interactions', () => {
  it('allows repeated toggle clicks and uses normalized saved values without a follow-up read', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(response(config)).mockResolvedValueOnce(response({
      ...config, revision: 'r2', values: { ...config.values, 'privacy.fullscreenDoNotDisturb': true, 'privacy.excludedProcesses': ['notes'] },
    }));
    vi.stubGlobal('fetch', fetchMock);
    const view = await mount();
    try {
      for (let index = 0; index < 3; index++) {
        await act(async () => view.toggle().click());
        expect(view.toggle().checked).toBe(index % 2 === 0);
        expect(view.toggle().disabled).toBe(false);
      }
      await act(async () => {
        const textarea = view.host.querySelector('textarea')!;
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(textarea, ' notes.exe \n');
        textarea.dispatchEvent(new Event('input', { bubbles: true }));
      });
      await view.submit();
      expect(JSON.parse(fetchMock.mock.calls[1][1].body).values['privacy.excludedProcesses']).toEqual(['notes.exe']);
      expect(view.host.querySelector('textarea')!.value).toBe('notes');
      expect(view.host.textContent).toContain('已同步');
      expect(fetchMock).toHaveBeenCalledTimes(2);
      await act(async () => view.toggle().click());
      expect(view.toggle().checked).toBe(false);
      expect(view.host.textContent).toContain('有未保存的修改');
    } finally { await view.dispose(); }
  });

  it('unlocks after a stalled save, keeps edits, and allows another save', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn().mockResolvedValueOnce(response(config)).mockImplementationOnce((_url, init) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
    })).mockResolvedValueOnce(response(config)).mockResolvedValueOnce(response({ ...config, revision: 'r2', values: { ...config.values, 'privacy.fullscreenDoNotDisturb': true } }));
    vi.stubGlobal('fetch', fetchMock);
    const view = await mount();
    try {
      await act(async () => view.toggle().click());
      await view.submit();
      expect(view.toggle().disabled).toBe(false);
      expect(view.host.textContent).toContain('保存中');
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
      expect(view.toggle().disabled).toBe(false);
      expect(view.toggle().checked).toBe(true);
      expect(view.host.textContent).toContain('请求超时');
      await view.submit();
      expect(view.host.textContent).toContain('已同步');
      expect(view.toggle().disabled).toBe(false);
    } finally { await view.dispose(); }
  });
});


it('preserves edits made during a save and submits them with the new revision', async () => {
  let finish!: (value: Response) => void;
  const pending = new Promise<Response>(resolve => { finish = resolve; });
  const fetchMock = vi.fn().mockResolvedValueOnce(response(config)).mockReturnValueOnce(pending)
    .mockResolvedValueOnce(response({ ...config, revision: 'r3' }));
  vi.stubGlobal('fetch', fetchMock);
  const view = await mount();
  try {
    await act(async () => view.toggle().click());
    await view.submit();
    await view.submit();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await act(async () => view.toggle().click());
    expect(view.toggle().checked).toBe(false);
    await act(async () => finish(response({ ...config, revision: 'r2', values: { ...config.values, 'privacy.fullscreenDoNotDisturb': true } })));
    expect(view.toggle().checked).toBe(false);
    expect(view.host.textContent).toContain('有未保存的修改');
    await view.submit();
    expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toMatchObject({ revision: 'r2' });
    expect(JSON.parse(fetchMock.mock.calls[2][1].body).values['privacy.fullscreenDoNotDisturb']).toBe(false);
    expect(view.host.textContent).toContain('已同步');
  } finally { await view.dispose(); }
});

it('folds long hints in compact cards, anchors Save at the bottom below panels, and shows a floating Saved toast', async () => {
  const longHint = '只作用于你的 QQ 私聊，好友和群不变。完整档下：拿到你 QQ 号的人就能操作这台电脑；批准的命令无法撤销，请确认后再开启。';
  const qqConfig = {
    section: 'qq',
    revision: 'r1',
    applyHint: '保存后重新建立 QQ 连接。',
    fields: [
      { key: 'enabled', label: '启用 QQ 接入', kind: 'boolean', default: false },
      { key: 'owner_mode', label: 'QQ 主人权限', kind: 'text', default: 'limited', hint: longHint },
    ],
    values: { enabled: false, owner_mode: 'limited' },
  };
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(response(qqConfig))
    .mockResolvedValueOnce(response({ ...qqConfig, revision: 'r2', values: { enabled: true, owner_mode: 'limited' } }));
  vi.stubGlobal('fetch', fetchMock);
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(
        <ConfigPage
          client={new AdminClient('test-only')}
          section="qq"
          title="QQ 连接"
          compactHeader
          afterPanels={<div data-testid="after-panel">卸载扩展</div>}
        />,
      );
    });
    const lead = host.querySelector('.dsh-field-hint');
    const details = host.querySelector<HTMLDetailsElement>('.dsh-hint-more');
    expect(lead?.textContent).toBe('只作用于你的 QQ 私聊，好友和群不变。');
    expect(details?.open).toBe(false);
    expect(details?.querySelector('.dsh-hint-more-body')?.textContent).toContain('拿到你 QQ 号的人');

    const afterPanel = host.querySelector('[data-testid="after-panel"]')!;
    const footer = host.querySelector('.dsh-pcard-footer')!;
    expect(afterPanel.compareDocumentPosition(footer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await act(async () => host.querySelector<HTMLInputElement>('[role="switch"]')!.click());
    expect(footer.getAttribute('data-dirty')).toBe('true');
    await act(async () => {
      host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    const floatingToast = host.querySelector('.admin-floating-toast');
    expect(floatingToast?.textContent).toContain('已保存');
    expect(floatingToast?.textContent).toContain('保存后重新建立 QQ 连接');
    expect(footer.getAttribute('data-saved')).toBe('true');
    expect(host.querySelector('.dsh-saved-inline')?.textContent).toContain('已保存');
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
