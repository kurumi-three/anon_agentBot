import type { AgentSessionCard, WorkspaceArtifact, WorkspaceFact, WorkspaceSnapshot } from '../types';
import { acceptanceState, sessionIsActive } from './derive';

const attentionLabels: Record<string, string> = {
  failed: '执行失败',
  provider_error: 'Provider 或模型请求失败',
  network_error: '网络连接失败',
  agent_error: 'Agent 运行失败',
  tool_budget: '等待继续执行',
  tool_protocol: '模型工具调用未完成',
  execution_error: '执行异常',
  pending_interaction: '等待你的确认',
  cancel_unavailable: '未找到运行连接',
  runtime_lost: '未找到运行连接',
  control_unavailable: '协作控制不可用',
};

export function workspaceAttentionLabel(reasons: string[]): string {
  return reasons.map((reason) => attentionLabels[reason] || reason).join(' · ');
}

export function selectWorkspace(
  sessions: AgentSessionCard[],
  workspace?: WorkspaceSnapshot,
  waitingIds: ReadonlySet<string> = new Set(),
) {
  const projectedFacts = new Map(
    (workspace?.facts.sessions || []).map((fact) => [fact.sessionId, fact]),
  );
  const artifacts = new Map<string, WorkspaceArtifact>();
  for (const item of [
    ...(workspace?.artifacts.discussionTable || []),
    ...(workspace?.artifacts.archive || []),
  ]) artifacts.set(item.sessionId, item);
  const facts = new Map<string, WorkspaceFact>();
  for (const session of sessions) {
    const projected = projectedFacts.get(session.id);
    const active = sessionIsActive(session.status);
    const reasons: string[] = [];
    // Historical catalog entries and browser previews may have no projection.
    if (projected && projected.status === session.status &&
        projected.messageVersion === session.latestVersion) {
      reasons.push(...projected.attentionReasons);
    } else {
      if (session.status === 'failed') {
        reasons.push('failed');
        if (session.errorReason) reasons.push(session.errorReason);
      }
      if (Number(session.pendingInteractionCount || 0) > 0) reasons.push('pending_interaction');
      if (active && session.cancellable === false) reasons.push('cancel_unavailable');
      if (active && ['discussion', 'delegation'].includes(session.kind) &&
          session.controllable === false) reasons.push('control_unavailable');
    }
    if (active && waitingIds.has(session.id) && !reasons.includes('pending_interaction')) {
      reasons.push('pending_interaction');
    }
    facts.set(session.id, {
      sessionId: session.id, status: session.status, active,
      // 验收由卡片自带的记录推导；投影里的值可能落后于最新一轮产出。
      acceptance: acceptanceState(session),
      terminal: ['completed', 'failed', 'cancelled', 'interrupted'].includes(session.status),
      location: active ? 'discussion_table' : 'archive',
      messageVersion: session.latestVersion, updatedAt: session.updated_at,
      needsAttention: reasons.length > 0, attentionReasons: reasons,
    });
    const artifact = artifacts.get(session.id);
    if (artifact && (artifact.status !== session.status ||
        artifact.latestVersion !== session.latestVersion)) artifacts.delete(session.id);
  }
  return {
    facts, artifacts,
    running: sessions.filter((session) => facts.get(session.id)?.active),
    archive: sessions.filter((session) => !facts.get(session.id)?.active),
    attention: sessions.filter((session) => facts.get(session.id)?.needsAttention),
    // 执行已结束但还没有人确认交付的会话（含旧结论已过期的）。
    awaitingAcceptance: sessions.filter((session) =>
      ['pending', 'stale'].includes(facts.get(session.id)?.acceptance || ''),
    ),
  };
}
