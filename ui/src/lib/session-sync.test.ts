import { describe, expect, it } from 'vitest';
import type {
  AgentSessionDetail,
  AgentSessionMessage,
  AgentSessionUpdates,
} from '../types';
import { eventChangesSessionDetail, mergeSessionUpdates } from './session-sync';

describe('detail event scope', () => {
  const event = (type: string, payload: Record<string, unknown>) => ({ type, payload, id: 'e', timestamp: '', source: 'test' });
  it('ignores other sessions and data with an incremental channel', () => {
    for (const type of ['agent.runtime.delta', 'agent.message.created', 'agent.tool.updated', 'agent.tool.output', 'agent.artifact.updated']) {
      expect(eventChangesSessionDetail(event(type, { sessionId: 'session-1' }), 'session-1', detail())).toBe(false);
    }
    expect(eventChangesSessionDetail(event('agent.turn.finished', { sessionId: 'other' }), 'session-1', detail())).toBe(false);
    expect(eventChangesSessionDetail(event('agent.turn.finished', {}), null, null)).toBe(false);
  });
  it('reloads the selected detail on bridge recovery even when its status did not change', () => {
    expect(eventChangesSessionDetail(event('bridge.resync', {}), 'session-1', detail())).toBe(true);
    expect(eventChangesSessionDetail(event('bridge.resync', {}), 'session-2', null)).toBe(true);
    expect(eventChangesSessionDetail(event('bridge.resync', {}), null, detail())).toBe(false);
  });
  it('refreshes confirmations, completion and child session changes', () => {
    expect(eventChangesSessionDetail(event('agent.runtime.interaction', {
      sessionId: 'session-1', interaction: { type: 'confirmation' },
    }), 'session-1', detail())).toBe(true);
    for (const type of ['tool_call', 'model_fallback']) {
      expect(eventChangesSessionDetail(event('agent.runtime.interaction', {
        sessionId: 'session-1', interaction: { type },
      }), 'session-1', detail())).toBe(false);
    }
    expect(eventChangesSessionDetail(event('agent.session.finished', { sessionId: 'session-1' }), 'session-1', null)).toBe(true);
    expect(eventChangesSessionDetail(event('agent.session.created', {
      session: { id: 'child', root_session_id: 'session-1' },
    }), 'session-1', detail())).toBe(true);
    const current = detail();
    current.children = [{ ...current.session, id: 'child' }];
    expect(eventChangesSessionDetail(event('agent.turn.finished', { sessionId: 'child' }), 'session-1', current)).toBe(true);
  });
});

function message(version: number, content: string): AgentSessionMessage {
  return {
    id: `message-${version}`,
    session_id: 'session-1',
    version,
    role: 'assistant',
    kind: 'speaker',
    content,
    status: 'completed',
    created_at: `2026-07-25T10:00:0${version}.000Z`,
  };
}

function detail(): AgentSessionDetail {
  return {
    session: {
      id: 'session-1',
      workspace_id: '',
      kind: 'discussion',
      title: '增量同步',
      topic: '增量同步',
      agent_target_id: '',
      runtime_kind: '',
      provider_session_id: '',
      parent_session_id: '',
      parent_turn_id: '',
      root_session_id: 'session-1',
      handoff_id: '',
      status: 'running',
      created_at: '2026-07-25T10:00:00.000Z',
      updated_at: '2026-07-25T10:00:01.000Z',
    },
    participants: [],
    turns: [],
    commands: [],
    pendingInteractions: [],
    children: [],
    relatedSessions: [],
    handoffs: [],
    resources: [],
    messages: [message(1, '第一条')],
    paging: {
      afterVersion: 0,
      nextVersion: 1,
      latestVersion: 1,
      hasMore: false,
    },
    counts: {
      participants: 0,
      turns: 0,
      messages: 1,
      children: 0,
      relatedSessions: 0,
      handoffs: 0,
      resources: 0,
      commands: 0,
      pendingInteractions: 0,
    },
  };
}

describe('mergeSessionUpdates', () => {
  it('按版本追加并覆盖重复消息，不破坏详情中的会话树数据', () => {
    const current = detail();
    current.children = [
      {
        ...current.session,
        id: 'child-1',
        parent_session_id: current.session.id,
      },
    ];
    const updates: AgentSessionUpdates = {
      sessionId: 'session-1',
      status: 'running',
      updatedAt: '2026-07-25T10:00:03.000Z',
      messages: [message(1, '第一条（修正）'), message(2, '第二条')],
      nextVersion: 2,
      latestVersion: 3,
      hasMore: true,
    };

    const merged = mergeSessionUpdates(current, updates);

    expect(merged.messages.map((item) => item.content)).toEqual([
      '第一条（修正）',
      '第二条',
    ]);
    expect(merged.children).toBe(current.children);
    expect(merged.paging).toMatchObject({
      nextVersion: 2,
      latestVersion: 3,
      hasMore: true,
    });
    expect(merged.counts.messages).toBe(3);
    expect(merged.session.updated_at).toBe(updates.updatedAt);
  });

  it('忽略其他会话的增量页', () => {
    const current = detail();
    const updates: AgentSessionUpdates = {
      sessionId: 'another-session',
      status: 'completed',
      messages: [message(2, '不应合并')],
      nextVersion: 2,
      latestVersion: 2,
      hasMore: false,
    };

    expect(mergeSessionUpdates(current, updates)).toBe(current);
  });
});
