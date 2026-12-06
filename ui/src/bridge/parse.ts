import type {AgentSessionCounts, AgentSessionDetail, Snapshot} from '../types';



const emptySessionCounts: AgentSessionCounts = {
  total: 0,
  running: 0,
  completed: 0,
  failed: 0,
  cancelled: 0,
  byStatus: {},
  byKind: {},
};

export function parseSnapshot(payload: string): Snapshot {
  try {
    const parsed = JSON.parse(payload || '{}') as Snapshot;
    const agentSessions = parsed.agentSessions;
    return {
      schemaVersion:
        typeof parsed.schemaVersion === 'number' ? parsed.schemaVersion : 1,
      helpers: Array.isArray(parsed.helpers) ? parsed.helpers : [],
      assistant: parsed.assistant,
      agentTargets: Array.isArray(parsed.agentTargets) ? parsed.agentTargets : [],
      tasks: Array.isArray(parsed.tasks) ? parsed.tasks : [],
      agentSessions: {
        counts:
          agentSessions?.counts && typeof agentSessions.counts === 'object'
            ? agentSessions.counts
            : emptySessionCounts,
        sessions: Array.isArray(agentSessions?.sessions) ? agentSessions.sessions : [],
      },
      workspace: parsed.workspace,
      knowledge: Array.isArray(parsed.knowledge) ? parsed.knowledge : [],
      // 注意：这里逐字段重建，不在列出的键会被静默丢弃。
      // 新增快照字段时务必同时加到 ParseSnapshot 的白名单里，否则
      // 后端下发正常、前端却永远拿到 undefined。
      theme: parsed.theme,
      busySendMode: parsed.busySendMode === 'steer' ? 'steer' : 'queue',
    };
  } catch {
    return {
      schemaVersion: 1,
      helpers: [],
      agentTargets: [],
      tasks: [],
      agentSessions: { counts: emptySessionCounts, sessions: [] },
      knowledge: [],
      // 解析失败时保持主题为空（applyTheme 会退回 styles.css 的默认品牌色），
      // 而不是把界面闪成默认色——空值比错误值安全。
      theme: undefined,
    };
  }
}

export function parseJson<T>(payload: string, fallback: T): T {
  try {
    return JSON.parse(payload) as T;
  } catch {
    return fallback;
  }
}

export function parseSessionDetail(payload: string): AgentSessionDetail | null {
  const detail = parseJson<AgentSessionDetail | null>(payload, null);
  if (!detail) return null;
  const relatedSessions = Array.isArray(detail.relatedSessions)
    ? detail.relatedSessions
    : [detail.session];
  return {
    ...detail,
    commands: Array.isArray(detail.commands) ? detail.commands : [],
    pendingInteractions: Array.isArray(detail.pendingInteractions)
      ? detail.pendingInteractions
      : [],
    children: Array.isArray(detail.children) ? detail.children : [],
    relatedSessions,
    handoffs: Array.isArray(detail.handoffs) ? detail.handoffs : [],
    resources: Array.isArray(detail.resources) ? detail.resources : [],
    counts: {
      participants: Number(detail.counts?.participants || 0),
      turns: Number(detail.counts?.turns || 0),
      messages: Number(detail.counts?.messages || 0),
      children: Number(detail.counts?.children || 0),
      relatedSessions: Number(
        detail.counts?.relatedSessions ?? relatedSessions.length,
      ),
      handoffs: Number(detail.counts?.handoffs || 0),
      resources: Number(detail.counts?.resources || 0),
      commands: Number(
        detail.counts?.commands ??
          (Array.isArray(detail.commands) ? detail.commands.length : 0),
      ),
      pendingInteractions: Number(
        detail.counts?.pendingInteractions ??
          (Array.isArray(detail.pendingInteractions)
            ? detail.pendingInteractions.length
            : 0),
      ),
    },
  };
}

export function asJson(payload: unknown): string {
  return JSON.stringify(payload);
}
