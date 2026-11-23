// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { disambiguateWorkspaces, PermissionPopover, WorkspacePopover } from './ComposerControls';
import type { FilePolicy } from '../types';

const cleanup: Array<() => void> = [];
afterEach(() => act(() => { for (const fn of cleanup.splice(0)) fn(); }));

function mountNode() {
  const node = document.body.appendChild(document.createElement('div'));
  const root = createRoot(node);
  cleanup.push(() => { root.unmount(); node.remove(); });
  return { node, root };
}

function makePolicy(overrides: Partial<FilePolicy> = {}): FilePolicy {
  return {
    root: 'E:/demo/repo',
    mode: 'workspace-write',
    approval: 'ask',
    preset: 'workspace-write',
    revision: 1,
    enforcement: 'partial',
    enforcementKind: 'application',
    limitation: '软件层校验',
    fullAccessAvailable: true,
    ...overrides,
  };
}

describe('ComposerControls', () => {
  it('adds shortest parent suffix only when workspace names collide', () => {
    const items = disambiguateWorkspaces([
      { id: '1', name: 'app', path: 'E:/work/app' },
      { id: '2', name: 'app', path: 'E:/personal/app' },
      { id: '3', name: 'notes', path: 'E:/docs/notes' },
    ]);
    expect(items.map(i => i.disambiguator)).toEqual(['work', 'personal', '']);
  });

  it('switches, searches, creates, and opens folders via WorkspacePopover', async () => {
    const { node, root } = mountNode();
    const onSelect = vi.fn();
    const onChoose = vi.fn();
    const onCreate = vi.fn().mockResolvedValue({ ok: true });
    const onPureChat = vi.fn();

    act(() => root.render(<WorkspacePopover
      workspace={{ name: 'alpha', root: 'E:/ws/alpha' }}
      workspaces={[
        { id: 'a', name: 'alpha', path: 'E:/ws/alpha', exists: true, isActive: true },
        { id: 'b', name: 'beta', path: 'E:/ws/beta', exists: true, isActive: false },
      ]}
      defaultParent="E:/ws"
      onSelectWorkspace={onSelect}
      onChooseWorkspace={onChoose}
      onCreateWorkspace={onCreate}
      onUseReadOnlyChat={onPureChat}
    />));

    // Open popover
    act(() => { node.querySelector<HTMLButtonElement>('.composer-workspace')!.click(); });
    expect(node.querySelector('.workspace-popover')).not.toBeNull();
    expect(node.textContent).toContain('alpha');
    expect(node.textContent).toContain('beta');

    // Click another workspace -> switches & closes
    const betaBtn = Array.from(node.querySelectorAll<HTMLButtonElement>('.workspace-popover-item'))
      .find(el => el.textContent?.includes('beta'))!;
    act(() => { betaBtn.click(); });
    expect(onSelect).toHaveBeenCalledWith('E:/ws/beta');
    expect(node.querySelector('.workspace-popover')).toBeNull();

    // Re-open -> click "+ 新建工作空间" -> enter name -> submit
    act(() => { node.querySelector<HTMLButtonElement>('.composer-workspace')!.click(); });
    const createTrigger = Array.from(node.querySelectorAll<HTMLButtonElement>('.workspace-popover-action'))
      .find(el => el.textContent?.includes('新建工作空间'))!;
    act(() => { createTrigger.click(); });

    const nameInput = node.querySelector<HTMLInputElement>('.workspace-create-field input')!;
    expect(nameInput).not.toBeNull();
    act(() => {
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')!.set!;
      setter.call(nameInput, '周报整理');
      nameInput.dispatchEvent(new Event('input', { bubbles: true }));
    });
    const submitBtn = node.querySelector<HTMLButtonElement>('.workspace-create-actions .primary')!;
    await act(async () => { submitBtn.click(); });
    expect(onCreate).toHaveBeenCalledWith('周报整理', 'E:/ws');

    // Re-open -> open local folder & pure chat
    act(() => { node.querySelector<HTMLButtonElement>('.composer-workspace')!.click(); });
    const openLocal = Array.from(node.querySelectorAll<HTMLButtonElement>('.workspace-popover-action'))
      .find(el => el.textContent?.includes('打开本地文件夹'))!;
    act(() => { openLocal.click(); });
    expect(onChoose).toHaveBeenCalledTimes(1);

    act(() => { node.querySelector<HTMLButtonElement>('.composer-workspace')!.click(); });
    const pureChat = Array.from(node.querySelectorAll<HTMLButtonElement>('.workspace-popover-action'))
      .find(el => el.textContent?.includes('仅纯聊天'))!;
    act(() => { pureChat.click(); });
    expect(onPureChat).toHaveBeenCalledTimes(1);
  });

  it('toggles default, full-access, and read-only modes via PermissionPopover', async () => {
    const { node, root } = mountNode();
    const onChangePreset = vi.fn();

    act(() => root.render(<PermissionPopover policy={makePolicy()} onChangePreset={onChangePreset} />));
    const pill = node.querySelector<HTMLButtonElement>('.composer-permission-pill')!;
    expect(pill.textContent).toContain('默认权限');

    act(() => { pill.click(); });
    expect(node.querySelector('.permission-popover')).not.toBeNull();
    expect(node.textContent).toContain('工作区内可读可写');

    const fullSwitch = node.querySelector<HTMLInputElement>('input[aria-label="允许完全访问"]')!;
    expect(fullSwitch.disabled).toBe(false);
    act(() => { fullSwitch.click(); });
    expect(onChangePreset).toHaveBeenCalledWith('danger-full-access');

    const roSwitch = node.querySelector<HTMLInputElement>('input[aria-label="仅只读模式"]')!;
    act(() => { roSwitch.click(); });
    expect(onChangePreset).toHaveBeenCalledWith('read-only');

    // When deployment disables fullAccessAvailable, switch stays disabled with guidance.
    const onSaveAsDefault = vi.fn();
    act(() => root.render(<PermissionPopover
      policy={makePolicy({ mode: 'read-only', fullAccessAvailable: false })}
      defaultPreset="workspace-write"
      onSaveAsDefault={onSaveAsDefault}
      onChangePreset={onChangePreset}
    />));
    const disabledFull = node.querySelector<HTMLInputElement>('input[aria-label="允许完全访问"]')!;
    expect(disabledFull.disabled).toBe(true);
    expect(node.textContent).toContain('自动化与执行');

    const defaultBtn = node.querySelector<HTMLButtonElement>('.permission-default-btn')!;
    expect(defaultBtn.textContent).toContain('设为新对话默认权限');
    await act(async () => { defaultBtn.click(); });
    expect(onSaveAsDefault).toHaveBeenCalledWith('read-only');
  });
});
