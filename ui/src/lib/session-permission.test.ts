import { describe, expect, it, vi } from 'vitest';
import { mergeFilePolicy, submitSessionPermission } from './session-permission';
import type { AgentSessionDetail, FilePolicy } from '../types';
import type { TaskBridgeClient } from '../bridge';

const policy = (revision: number): FilePolicy => ({ revision } as FilePolicy);

function detail(id: string, revision?: number): AgentSessionDetail {
  return {
    session: { id } as AgentSessionDetail['session'],
    messages: [], commands: [], paging: { nextVersion: 0 },
    filePolicy: revision === undefined ? null : policy(revision),
  } as unknown as AgentSessionDetail;
}

describe('submitting a session permission change', () => {
  it('returns the saved policy and sends the expected revision', async () => {
    const setSessionPermissions = vi.fn().mockResolvedValue({ ok: true, policy: policy(4) });
    const bridge = { setSessionPermissions } as unknown as TaskBridgeClient;
    const result = await submitSessionPermission(bridge, 's1', 'workspace-write', policy(3));
    expect(result).toEqual({ ok: true, policy: policy(4) });
    // 预设名与乐观锁版本都要带上，否则并发保存会互相覆盖
    expect(setSessionPermissions).toHaveBeenCalledWith('s1', 'workspace-write', '', 3);
  });

  it('distinguishes a rejected save from an unconfirmed one', async () => {
    const rejected = await submitSessionPermission(
      { setSessionPermissions: vi.fn().mockResolvedValue({ ok: false, error: '预设不可用' }) } as unknown as TaskBridgeClient,
      's1', 'danger-full-access', policy(1),
    );
    expect(rejected).toEqual({ ok: false, reason: 'rejected', message: '预设不可用' });

    const unconfirmed = await submitSessionPermission(
      { setSessionPermissions: vi.fn().mockRejectedValue(new Error('timeout')) } as unknown as TaskBridgeClient,
      's1', 'read-only', policy(1),
    );
    // 抛异常不能当成成功，也不能当成「被拒绝」
    expect(unconfirmed).toMatchObject({ ok: false, reason: 'unconfirmed' });
  });

  it('falls back to a readable message when the bridge gives none', async () => {
    const result = await submitSessionPermission(
      { setSessionPermissions: vi.fn().mockResolvedValue({ ok: false }) } as unknown as TaskBridgeClient,
      's1', 'read-only', policy(1),
    );
    expect(result).toMatchObject({ ok: false, message: '权限保存失败，请刷新后重试' });
  });

  it('treats a success without a policy as a rejected save', async () => {
    // 没有回传 policy 就没法回写详情，按失败处理并重读
    const result = await submitSessionPermission(
      { setSessionPermissions: vi.fn().mockResolvedValue({ ok: true }) } as unknown as TaskBridgeClient,
      's1', 'read-only', policy(1),
    );
    expect(result).toMatchObject({ ok: false, reason: 'rejected' });
  });
});

describe('merging a saved policy into the open detail', () => {
  it('keeps the newer revision instead of overwriting it', () => {
    const current = detail('s1', 5);
    expect(mergeFilePolicy(current, 's1', policy(4))).toBe(current);
    expect(mergeFilePolicy(current, 's1', policy(6)).filePolicy?.revision).toBe(6);
  });

  it('ignores a policy saved for a different session', () => {
    const current = detail('s1', 1);
    expect(mergeFilePolicy(current, 's2', policy(9))).toBe(current);
  });

  it('clears a stale policy error when the save lands', () => {
    const current = { ...detail('s1', 1), filePolicyError: '上次保存失败' } as AgentSessionDetail;
    expect(mergeFilePolicy(current, 's1', policy(2)).filePolicyError).toBeUndefined();
  });
});