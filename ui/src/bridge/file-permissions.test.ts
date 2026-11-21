import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMockBridge } from './mock';
import { wrapBridge } from './client';
import type { NativeBridge } from './types';

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); });

describe('session file permissions', () => {
  it('preserves a session workspace and preset when another workspace is selected', async () => {
    const native = createMockBridge();
    const client = wrapBridge(native, false);
    const root = 'E:\\preview-project\\original';
    const created = await client.startChat('整理项目说明', root, 'workspace-write');
    expect(created.result.ok).toBe(true);
    const id = created.result.taskId!;
    const saved = await client.sessionPermissions(id);
    expect(saved.policy).toMatchObject({ root, mode: 'workspace-write', revision: 1 });
    const selected = await client.chooseWorkspace();
    expect(selected.ok).toBe(true);
    expect(selected.root).not.toBe(root);
    const reopened = wrapBridge(createMockBridge(), false);
    expect((await reopened.sessionDetail(id))?.filePolicy).toEqual(saved.policy);
    vi.advanceTimersByTime(1);
    const second = await client.startChat('另一个项目', selected.root!, 'read-only');
    expect((await client.sessionPermissions(second.result.taskId!)).policy).toMatchObject({
      root: selected.root, mode: 'read-only',
    });
    expect((await client.sessionPermissions(id)).policy).toEqual(saved.policy);
  });

  it('persists a changed preset, avoids net-zero revisions and rejects stale writes', async () => {
    const client = wrapBridge(createMockBridge(), false);
    const created = await client.startChat('检查权限保存', 'E:\\preview-project', 'read-only');
    const id = created.result.taskId!;
    const original = (await client.sessionPermissions(id)).policy!;
    const unchanged = await client.setSessionPermissions(id, 'read-only', '', original.revision);
    expect(unchanged.policy?.revision).toBe(original.revision);
    const changed = await client.setSessionPermissions(id, 'workspace-write', '', original.revision);
    expect(changed.policy).toMatchObject({ mode: 'workspace-write', revision: original.revision + 1 });
    const stale = await client.setSessionPermissions(id, 'read-only', '', original.revision);
    expect(stale.ok).toBe(false);
    expect((await client.sessionDetail(id))?.filePolicy).toEqual(changed.policy);
    const unavailable = await client.setSessionPermissions(id, 'danger-full-access', '', changed.policy!.revision);
    expect(unavailable.ok).toBe(false);
    expect((await client.sessionPermissions(id)).policy).toEqual(changed.policy);
  });

  it('refuses to create a conversation when the native bridge cannot preserve policy', async () => {
    const legacy = { sendChat: vi.fn() } as unknown as NativeBridge;
    const client = wrapBridge(legacy, true);
    await expect(client.startChat('写说明', 'E:\\preview-project', 'workspace-write'))
      .rejects.toThrow('不支持会话权限预设');
    expect(legacy.sendChat).not.toHaveBeenCalled();
  });
});
