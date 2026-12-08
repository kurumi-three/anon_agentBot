import type { AgentEvent, AgentSessionDetail, AgentSessionUpdates } from '../types';

// Only structural events in the viewed session tree warrant reloading history.
// Tokens, message versions, tool evidence and artifacts have their own channels.
export function eventChangesSessionDetail(
  event: AgentEvent,
  sessionId: string | null,
  detail: AgentSessionDetail | null,
): boolean {
  if (event.type === 'bridge.resync') return Boolean(sessionId);
  if (!sessionId || ['agent.runtime.delta', 'agent.message.created',
    'agent.tool.updated', 'agent.tool.output', 'agent.artifact.updated'].includes(event.type)) return false;
  if (event.type === 'agent.runtime.interaction' &&
    ['tool_call', 'model_fallback'].includes(
      (event.payload.interaction as { type?: string } | undefined)?.type || '')) return false;
  const payload = event.payload;
  const session = (payload.session || {}) as Record<string, unknown>;
  const eventId = String(payload.sessionId || session.id || '');
  const current = detail?.session.id === sessionId ? detail : null;
  const rootId = current?.session.root_session_id || sessionId;
  return eventId === sessionId || eventId === rootId ||
    payload.rootSessionId === rootId || session.root_session_id === rootId ||
    payload.parentSessionId === sessionId || session.parent_session_id === sessionId ||
    Boolean(current?.relatedSessions.some(item => item.id === eventId)) ||
    Boolean(current?.children.some(item => item.id === eventId));
}

// 把按 message version 返回的增量页合并进当前详情。
// 会话树、命令和资源仍由完整 detail 刷新负责；这里仅维护消息与轻量状态。
export function mergeSessionUpdates(
  detail: AgentSessionDetail,
  updates: AgentSessionUpdates,
): AgentSessionDetail {
  if (detail.session.id !== updates.sessionId) return detail;

  const messagesByVersion = new Map(
    detail.messages.map((message) => [message.version, message]),
  );
  for (const message of updates.messages) {
    messagesByVersion.set(message.version, message);
  }
  const messages = Array.from(messagesByVersion.values()).sort(
    (a, b) => a.version - b.version,
  );
  const nextVersion = Math.max(
    detail.paging.nextVersion,
    Number(updates.nextVersion || 0),
  );
  const latestVersion = Math.max(
    detail.paging.latestVersion,
    Number(updates.latestVersion || 0),
  );

  return {
    ...detail,
    session: {
      ...detail.session,
      status: updates.status || detail.session.status,
      updated_at: updates.updatedAt || detail.session.updated_at,
    },
    messages,
    paging: {
      ...detail.paging,
      nextVersion,
      latestVersion,
      hasMore: Boolean(updates.hasMore || nextVersion < latestVersion),
    },
    counts: {
      ...detail.counts,
      messages: Math.max(
        detail.counts.messages,
        messages.length,
        latestVersion,
      ),
    },
  };
}
