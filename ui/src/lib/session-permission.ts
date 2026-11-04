/**
 * 单场会话的文件权限（读写预设）编辑状态。
 *
 * 从外壳抽出来的原因：这个流程只有三段（保存 → 回写详情 / 报错重读），
 * 但要同时动 4 个状态。收敛后外壳只拿 `sessionPermission` 一个对象。
 *
 * 语义保持不变：
 * - 保存期间用锁防重复提交（不是用 busy 判断，锁在 await 中立即生效）；
 * - 保存成功把新 policy 直接写进当前详情，不等重拉；
 * - 失败时给出提示并要求重读（onReload 由外壳递增详情代次）。
 */
import { useCallback, useRef, useState } from 'react';
import type { AgentSessionDetail, FilePolicy } from '../types';
import type { TaskBridgeClient } from '../bridge';

/** 一次权限保存的结果，与 React 无关，便于单独验证。 */
export type PermissionSaveResult =
  | { ok: true; policy: FilePolicy }
  | { ok: false; message: string; reason: 'rejected' | 'unconfirmed' };

/**
 * 提交一次预设变更。
 *
 * 分三种结局：成功、被拒绝（桥接给了明确错误）、结果未确认（抛异常或没回 policy）。
 * 后两种都要让外壳重读，不能当成功处理。
 */
export async function submitSessionPermission(
  bridge: TaskBridgeClient,
  sessionId: string,
  preset: string,
  policy: FilePolicy,
): Promise<PermissionSaveResult> {
  try {
    const response = await bridge.setSessionPermissions(sessionId, preset, '', policy.revision);
    if (!response.ok || !response.policy) {
      return {
        ok: false, reason: 'rejected',
        message: response.error || '权限保存失败，请刷新后重试',
      };
    }
    return { ok: true, policy: response.policy };
  } catch {
    return { ok: false, reason: 'unconfirmed', message: '权限保存结果未确认，已重新读取会话设置' };
  }
}

export interface SessionPermission {
  busy: boolean;
  error: { sessionId: string; message: string } | null;
  /** 保存某场会话的预设；成功返回 true，失败已把错误写进 state。 */
  save: (sessionId: string, preset: string, policy: FilePolicy | null | undefined) => Promise<boolean>;
}

export function useSessionPermission(
  bridge: TaskBridgeClient | null,
  options: {
    /** 保存成功后回写当前详情（外壳持有 detail state）。 */
    applyPolicy: (sessionId: string, policy: FilePolicy) => void;
    /** 保存失败后请求重读详情（外壳递增详情代次）。 */
    requestReload: () => void;
    onNotice: (message: string) => void;
  },
): SessionPermission {
  const { applyPolicy, requestReload, onNotice } = options;
  const lock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ sessionId: string; message: string } | null>(null);

  const save = useCallback(async (
    sessionId: string, preset: string, policy: FilePolicy | null | undefined,
  ) => {
    if (!bridge || !policy || lock.current) return false;
    lock.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await submitSessionPermission(bridge, sessionId, preset, policy);
      if (!result.ok) {
        setError({ sessionId, message: result.message });
        requestReload();
        return false;
      }
      applyPolicy(sessionId, result.policy);
      onNotice('会话文件权限已保存，后续文件操作使用此设置');
      return true;
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }, [applyPolicy, bridge, onNotice, requestReload]);

  return { busy, error, save };
}

/** 详情合并辅助：把保存成功的 policy 写回详情，保留更高 revision。 */
export function mergeFilePolicy(
  detail: AgentSessionDetail, sessionId: string, policy: FilePolicy,
): AgentSessionDetail {
  if (detail.session.id !== sessionId) return detail;
  if ((detail.filePolicy?.revision || 0) > (policy.revision || 0)) return detail;
  return { ...detail, filePolicy: policy, filePolicyError: undefined };
}