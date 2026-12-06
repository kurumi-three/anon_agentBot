import type { AgentSessionCard, WorkspaceArtifact, WorkspaceFact, WorkspaceSnapshot } from '../types';
import { sessionIsActive } from './derive';

const attentionLabels: Record<string, string> = {
  failed: '执行失败',
  provider_error: 'Provider 或模型请求失败',
  network_error: '网络连接失败',
  agent_error: 'Agent 运行失败',
  tool_budget: '等待继续执行',
  question_timeout: '等待回答超时',
  tool_protocol: '模型工具调用未完成',
  execution_error: '执行异常',
  pending_interaction: '等待你处理',
  cancel_unavailable: '未找到运行连接',
  runtime_lost: '未找到运行连接',
  control_unavailable: '协作控制不可用',
};

export function workspaceAttentionLabel(reasons: string[]): string {
  return reasons.map((reason) => attentionLabels[reason] || reason).join(' · ');
}

const channelLabels: Record<string, string> = { qq: 'QQ' };
const LEGACY_DESKTOP_CHAT_PREFIX = /^桌面聊天\s*[·•:\-：]\s*/;

/** Chats from outside channels (QQ, …): listed apart from project work. The
 * host already leaves the pet chat out of the pet space. */
export function isChannelSession(session: AgentSessionCard): boolean {
  return Boolean(session.channel) && !['desktop', 'pet'].includes(session.channel || '');
}

/** Legacy `桌面聊天 · ...` sessions: grouped in their own collapsible drawer
 * so they stay separate from active workbench conversations and tasks. */
export function isLegacyDesktopChatSession(session: AgentSessionCard): boolean {
  if (isChannelSession(session) || isBackgroundAutoSession(session)) return false;
  const title = String(session.title || '').trim();
  return (
    (session.kind === 'chat' || session.channel === 'desktop') &&
    LEGACY_DESKTOP_CHAT_PREFIX.test(title)
  );
}

export function stripLegacyDesktopChatPrefix(title: string): string {
  const clean = String(title || '').replace(LEGACY_DESKTOP_CHAT_PREFIX, '').trim();
  return clean || title;
}

/** Background autonomous Companion Life sessions (e.g. Bilibili surfing):
 * belong to the `观察日常` page rather than cluttering Workbench chat/task lists. */
export function isCompanionSurfSession(session: AgentSessionCard): boolean {
  const ws = String(session.workspace_id || '');
  if (ws.startsWith('companion-life:')) return true;
  const title = String(session.title || session.topic || '');
  return session.kind === 'task' && title.includes('B站自主逛片观察与学习总结');
}

/** Background scheduled task sessions (daily / recurring automations):
 * run independently without cluttering the Workspace project session tree. */
export function isScheduledTaskSession(session: AgentSessionCard): boolean {
  const ws = String(session.workspace_id || '');
  if (ws.startsWith('scheduler:')) return true;
  return session.taskOrigin === 'scheduler';
}

export function isBackgroundAutoSession(session: AgentSessionCard): boolean {
  return isCompanionSurfSession(session) || isScheduledTaskSession(session);
}

export function channelLabel(channel?: string): string {
  return channelLabels[channel || ''] || channel || '外部';
}

/** "QQ 聊天" when every session comes from one channel, otherwise "外部聊天". */
export function channelGroupLabel(sessions: AgentSessionCard[]): string {
  const channels = new Set(sessions.map((session) => session.channel || ''));
  return channels.size === 1 ? `${channelLabel([...channels][0])} 聊天` : '外部聊天';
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
      terminal: ['completed', 'failed', 'cancelled', 'interrupted'].includes(session.status),
      location: active ? 'discussion_table' : 'archive',
      messageVersion: session.latestVersion, updatedAt: session.updated_at,
      needsAttention: reasons.length > 0, attentionReasons: reasons,
    });
    const artifact = artifacts.get(session.id);
    if (artifact && (artifact.status !== session.status ||
        artifact.latestVersion !== session.latestVersion)) artifacts.delete(session.id);
  }
  const local = sessions.filter(
    (session) => !isChannelSession(session) && !isBackgroundAutoSession(session),
  );
  return {
    facts, artifacts,
    running: local.filter((session) => facts.get(session.id)?.active),
    archive: local.filter((session) => !facts.get(session.id)?.active),
    // Outside chats keep their own group; one waiting for a confirmation still
    // shows under attention so it can be answered on this computer.
    channels: sessions.filter(isChannelSession),
    attention: sessions.filter(
      (session) => !isBackgroundAutoSession(session) && facts.get(session.id)?.needsAttention,
    ),
  };
}
