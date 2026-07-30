import { describe, expect, it } from 'vitest';
import { buildChatItems } from './chat';
import { emptyLiveRuns, runtimeEventReducer, type LiveRuns } from './derive';
import type {
  AgentSessionCard,
  AgentSessionDetail,
  AgentSessionMessage,
  AgentTarget,
  Helper,
} from '../types';

const helpers: Helper[] = [
  { id: 'h1', name: '通用帮手', persona: '统筹', tint: '#8db8ff' },
  { id: 'h2', name: '执行帮手', persona: '落地', tint: '#79c99e' },
];

const agentTargets: AgentTarget[] = [
  {
    id: 't1',
    memberId: 'h1',
    name: '通用帮手',
    runtimeKind: 'chat_api',
    providerId: 'mock',
    defaultModel: 'm',
    enabled: true,
    capabilities: { streaming: true, cancel: true, multiTurn: true, resume: true },
    persona: '',
    avatar: {},
    tint: '#8db8ff',
  },
  {
    id: 't2',
    memberId: 'h2',
    name: '执行帮手',
    runtimeKind: 'chat_api',
    providerId: 'mock',
    defaultModel: 'm',
    enabled: true,
    capabilities: { streaming: true, cancel: true, multiTurn: true, resume: true },
    persona: '',
    avatar: {},
    tint: '#79c99e',
  },
];

function msg(partial: Partial<AgentSessionMessage> & Pick<AgentSessionMessage, 'id' | 'kind' | 'content'>): AgentSessionMessage {
  return {
    session_id: 's1',
    version: 1,
    role: 'assistant',
    status: 'completed',
    created_at: '2026-07-16T08:00:00.000Z',
    ...partial,
  };
}

const baseCard: AgentSessionCard = {
  id: 's1',
  workspace_id: '',
  kind: 'discussion',
  title: '测试讨论',
  topic: '主题',
  agent_target_id: '',
  runtime_kind: '',
  provider_session_id: '',
  parent_session_id: '',
  parent_turn_id: '',
  root_session_id: 's1',
  handoff_id: '',
  status: 'running',
  created_at: '2026-07-16T08:00:00.000Z',
  updated_at: '2026-07-16T08:10:00.000Z',
  participants: [
    { id: 'h1', name: '通用帮手' },
    { id: 'h2', name: '执行帮手' },
  ],
  participantCount: 2,
  messageCount: 0,
  latestVersion: 0,
  childCount: 0,
  activeChildCount: 0,
  handoffCount: 0,
  activeHandoffCount: 0,
  resourceCount: 0,
  agentRunCount: 0,
  activeAgentCount: 0,
};

function detailOf(messages: AgentSessionMessage[]): AgentSessionDetail {
  return {
    session: {
      id: 's1',
      workspace_id: '',
      kind: 'discussion',
      title: '测试讨论',
      topic: '主题',
      agent_target_id: '',
      runtime_kind: '',
      provider_session_id: '',
      parent_session_id: '',
      parent_turn_id: '',
      root_session_id: 's1',
      handoff_id: '',
      status: 'running',
      created_at: '2026-07-16T08:00:00.000Z',
      updated_at: '2026-07-16T08:10:00.000Z',
    },
    participants: baseCard.participants,
    turns: [],
    commands: [],
    pendingInteractions: [],
    children: [],
    relatedSessions: [],
    handoffs: [],
    resources: [],
    messages,
    paging: { afterVersion: 0, nextVersion: 0, latestVersion: messages.length, hasMore: false },
    counts: {
      participants: 2,
      turns: 0,
      messages: messages.length,
      children: 0,
      relatedSessions: 0,
      handoffs: 0,
      resources: 0,
      commands: 0,
      pendingInteractions: 0,
    },
  };
}

const emptyLive: LiveRuns = { bySession: {}, revision: 0 };

describe('buildChatItems', () => {
  it('空 detail/card 返回空数组', () => {
    expect(
      buildChatItems({
        detail: null,
        card: null,
        liveRuns: emptyLive,
        agentTargets,
        helpers,
      }),
    ).toEqual([]);
  });

  it('消息按 kind 归类:speaker/moderator/instruction/summary/error', () => {
    const items = buildChatItems({
      detail: detailOf([
        msg({
          id: 'm1',
          version: 1,
          kind: 'moderator',
          role: 'moderator',
          content: '点名通用帮手',
          created_at: '2026-07-16T08:00:00.000Z',
        }),
        msg({
          id: 'm2',
          version: 2,
          kind: 'speaker',
          agent_id: 'h1',
          content: '我先拆边界。',
          created_at: '2026-07-16T08:01:00.000Z',
        }),
        msg({
          id: 'm3',
          version: 3,
          kind: 'instruction',
          role: 'user',
          content: '补充回滚方案',
          created_at: '2026-07-16T08:02:00.000Z',
        }),
        msg({
          id: 'm4',
          version: 4,
          kind: 'summary',
          role: 'moderator',
          content: '结论:本地优先。\n关键依据:改动最小。\n风险/取舍:耦合。\n下一步:封装。',
          created_at: '2026-07-16T08:03:00.000Z',
        }),
        msg({
          id: 'm5',
          version: 5,
          kind: 'error',
          content: '模型超时',
          created_at: '2026-07-16T08:04:00.000Z',
        }),
      ]),
      card: baseCard,
      liveRuns: emptyLive,
      agentTargets,
      helpers,
    });

    const types = items.map((i) => i.type);
    expect(types).toContain('system');
    expect(types).toContain('member');
    expect(types).toContain('mine');
    expect(types).toContain('summary');
    expect(types).toContain('error');

    const member = items.find((i) => i.type === 'member' && i.id === 'm2');
    expect(member).toMatchObject({
      type: 'member',
      agentId: 'h1',
      name: '通用帮手',
      tint: '#8db8ff',
      text: '我先拆边界。',
      streaming: false,
    });

    const summary = items.find((i) => i.type === 'summary');
    expect(summary?.type).toBe('summary');
    if (summary?.type === 'summary') {
      expect(summary.sections.map((s) => s.label)).toEqual(
        expect.arrayContaining(['结论', '关键依据', '风险 / 取舍', '下一步']),
      );
    }
  });

  it('相邻消息间隔 >5 分钟插入时间分隔条', () => {
    const items = buildChatItems({
      detail: detailOf([
        msg({
          id: 'a',
          version: 1,
          kind: 'speaker',
          agent_id: 'h1',
          content: '第一句',
          created_at: '2026-07-16T08:00:00.000Z',
        }),
        msg({
          id: 'b',
          version: 2,
          kind: 'speaker',
          agent_id: 'h2',
          content: '第二句',
          created_at: '2026-07-16T08:01:00.000Z',
        }),
        msg({
          id: 'c',
          version: 3,
          kind: 'speaker',
          agent_id: 'h1',
          content: '很久之后',
          created_at: '2026-07-16T08:10:00.000Z',
        }),
      ]),
      card: baseCard,
      liveRuns: emptyLive,
      agentTargets,
      helpers,
    });

    const timeItems = items.filter((i) => i.type === 'time');
    // 首条 + 跨 5 分钟的第三条 → 至少 2 条时间分隔
    expect(timeItems.length).toBeGreaterThanOrEqual(2);
  });

  it('liveRuns streaming 合并成成员气泡;无文本时 thinking', () => {
    const liveRuns: LiveRuns = {
      revision: 2,
      bySession: {
        'child-h2': {
          sessionId: 'child-h2',
          turnId: 'turn-x',
          targetId: 't2',
          parentSessionId: 's1',
          rootSessionId: 's1',
          status: 'running',
          thinking: false,
          text: '流式输出中',
          interactionText: '',
          interactionId: '',
          interactionTitle: '',
          interactionRisk: '',
          interactionAction: {},
          toolText: '',
          messageId: 'runtime:child-h2:turn-x',
          revision: 2,
        },
      },
    };

    // detail 里挂上 child 会话,buildChatItems 才能认出 root 树
    const d = detailOf([
      msg({
        id: 'm1',
        version: 1,
        kind: 'moderator',
        role: 'moderator',
        content: '请执行帮手发言',
      }),
    ]);
    d.children = [
      {
        id: 'child-h2',
        workspace_id: '',
        kind: 'agent',
        title: '',
        topic: '',
        agent_target_id: 't2',
        runtime_kind: 'chat_api',
        provider_session_id: '',
        parent_session_id: 's1',
        parent_turn_id: '',
        root_session_id: 's1',
        handoff_id: '',
        status: 'running',
        created_at: '2026-07-16T08:00:00.000Z',
        updated_at: '2026-07-16T08:05:00.000Z',
      },
    ];

    const items = buildChatItems({
      detail: d,
      card: baseCard,
      liveRuns,
      agentTargets,
      helpers,
    });

    const stream = items.find((i) => i.type === 'member' && i.streaming);
    expect(stream).toMatchObject({
      type: 'member',
      agentId: 'h2',
      text: '流式输出中',
      streaming: true,
      thinking: false,
    });
  });

  it('liveRuns 无文本时渲染 thinking 气泡', () => {
    const liveRuns: LiveRuns = {
      revision: 1,
      bySession: {
        'child-h1': {
          sessionId: 'child-h1',
          turnId: 'turn-y',
          targetId: 't1',
          parentSessionId: 's1',
          rootSessionId: 's1',
          status: 'running',
          thinking: true,
          text: '',
          interactionText: '',
          interactionId: '',
          interactionTitle: '',
          interactionRisk: '',
          interactionAction: {},
          toolText: '',
          messageId: 'runtime:child-h1:turn-y',
          revision: 1,
        },
      },
    };
    const d = detailOf([]);
    d.children = [
      {
        id: 'child-h1',
        workspace_id: '',
        kind: 'agent',
        title: '',
        topic: '',
        agent_target_id: 't1',
        runtime_kind: 'chat_api',
        provider_session_id: '',
        parent_session_id: 's1',
        parent_turn_id: '',
        root_session_id: 's1',
        handoff_id: '',
        status: 'running',
        created_at: '2026-07-16T08:00:00.000Z',
        updated_at: '2026-07-16T08:05:00.000Z',
      },
    ];

    const items = buildChatItems({
      detail: d,
      card: baseCard,
      liveRuns,
      agentTargets,
      helpers,
    });
    const stream = items.find((i) => i.type === 'member' && i.streaming);
    expect(stream).toMatchObject({ thinking: true, text: '', streaming: true });
  });

  it('turn 已落库后不再追加流式气泡(避免双份)', () => {
    const liveRuns: LiveRuns = {
      revision: 3,
      bySession: {
        'child-h1': {
          sessionId: 'child-h1',
          turnId: 'turn-done',
          targetId: 't1',
          parentSessionId: 's1',
          rootSessionId: 's1',
          status: 'running',
          thinking: false,
          text: '迟到的流式残影',
          interactionText: '',
          interactionId: '',
          interactionTitle: '',
          interactionRisk: '',
          interactionAction: {},
          toolText: '',
          messageId: 'runtime:child-h1:turn-done',
          revision: 3,
        },
      },
    };
    const d = detailOf([
      msg({
        id: 'm-done',
        version: 1,
        kind: 'speaker',
        agent_id: 'h1',
        turn_id: 'turn-done',
        content: '已落库正文',
      }),
    ]);
    d.children = [
      {
        id: 'child-h1',
        workspace_id: '',
        kind: 'agent',
        title: '',
        topic: '',
        agent_target_id: 't1',
        runtime_kind: 'chat_api',
        provider_session_id: '',
        parent_session_id: 's1',
        parent_turn_id: '',
        root_session_id: 's1',
        handoff_id: '',
        status: 'running',
        created_at: '2026-07-16T08:00:00.000Z',
        updated_at: '2026-07-16T08:05:00.000Z',
      },
    ];

    const items = buildChatItems({
      detail: d,
      card: baseCard,
      liveRuns,
      agentTargets,
      helpers,
    });
    expect(items.filter((i) => i.type === 'member' && i.streaming)).toHaveLength(0);
    expect(items.find((i) => i.type === 'member' && i.id === 'm-done')).toMatchObject({
      text: '已落库正文',
      streaming: false,
    });
  });

  it('单 Agent task 会话渲染为我的消息和帮手回复', () => {
    const baseDetail = detailOf([]);
    const card = {
      ...baseCard,
      kind: 'task',
      agent_target_id: 'target-h1',
      participantCount: 1,
      participants: [{ id: 'h1', name: '通用帮手' }],
      messageCount: 2,
      latestVersion: 2,
    };
    const detail = {
      ...baseDetail,
      session: { ...baseDetail.session, kind: 'task', agent_target_id: 'target-h1' },
      participants: [{ id: 'h1', name: '通用帮手' }],
      messages: [
        {
          id: 'task-prompt',
          session_id: card.id,
          version: 1,
          agent_id: 'h1',
          role: 'user',
          kind: 'prompt',
          content: '检查迁移风险',
          status: 'completed',
          created_at: '2026-07-24T10:00:00.000Z',
        },
        {
          id: 'task-answer',
          session_id: card.id,
          version: 2,
          agent_id: 'h1',
          role: 'assistant',
          kind: 'assistant',
          content: '需要准备回滚方案。',
          status: 'completed',
          created_at: '2026-07-24T10:00:10.000Z',
        },
      ],
    };

    const items = buildChatItems({
      detail,
      card,
      liveRuns: emptyLive,
      agentTargets,
      helpers,
    }).filter((item) => item.type !== 'time');

    expect(items).toEqual([
      {
        type: 'mine',
        id: 'task-prompt',
        text: '检查迁移风险',
        time: '2026-07-24T10:00:00.000Z',
      },
      expect.objectContaining({
        type: 'member',
        id: 'task-answer',
        agentId: 'h1',
        name: '通用帮手',
        text: '需要准备回滚方案。',
      }),
    ]);
  });

  it('按真实时间交错展示子任务、Handoff、命令、消息和产物', () => {
    const detail = detailOf([
      msg({
        id: 'speaker-1',
        kind: 'speaker',
        version: 1,
        agent_id: 'h1',
        content: '已经完成审查。',
        created_at: '2026-07-24T10:03:00.000Z',
      }),
    ]);
    detail.relatedSessions = [
      {
        ...detail.session,
        id: 'child-subtask',
        agent_target_id: 't1',
        parent_session_id: 's1',
        status: 'completed',
        created_at: '2026-07-24T10:01:00.000Z',
        title: '检查边界条件',
      },
      {
        ...detail.session,
        id: 'child-handoff',
        agent_target_id: 't2',
        parent_session_id: 's1',
        handoff_id: 'handoff-1',
        created_at: '2026-07-24T10:02:00.000Z',
      },
    ];
    detail.commands = [
      {
        id: 'command-1',
        session_id: 's1',
        command_type: 'pause',
        target_agent_id: '',
        content: '',
        status: 'completed',
        client_submit_id: 'pause-1',
        result: {},
        error: '',
        created_at: '2026-07-24T10:00:00.000Z',
        updated_at: '2026-07-24T10:00:01.000Z',
      },
    ];
    detail.handoffs = [
      {
        id: 'handoff-1',
        source_session_id: 's1',
        source_turn_id: '',
        target_id: 't2',
        target_session_id: 'child-handoff',
        target_turn_id: '',
        client_submit_id: 'handoff-submit-1',
        instruction: '复核实现风险',
        context: 'hidden context',
        status: 'completed',
        error: '',
        created_at: '2026-07-24T10:02:00.000Z',
        updated_at: '2026-07-24T10:02:01.000Z',
      },
    ];
    detail.resources = [
      {
        id: 'resource-1',
        root_session_id: 's1',
        owner_session_id: 'child-subtask',
        kind: 'file',
        uri: 'file:///result.md',
        label: '审查结果',
        metadata: {},
        created_at: '2026-07-24T10:04:00.000Z',
      },
    ];

    const items = buildChatItems({
      detail,
      card: baseCard,
      liveRuns: emptyLive,
      agentTargets,
      helpers,
    }).filter((item) => item.type !== 'time');

    expect(items.map((item) => item.id)).toEqual([
      'command:command-1',
      'subtask:child-subtask',
      'handoff:handoff-1',
      'speaker-1',
      'resource:resource-1',
    ]);
    expect(items.filter((item) => item.id === 'subtask:child-handoff')).toHaveLength(0);
  });

  it('tool_call 事件走 toolText 而非冻结成 waiting', () => {
    let runs = emptyLiveRuns;
    runs = runtimeEventReducer(runs, {
      type: 'agent.runtime.started',
      payload: { sessionId: 's1', turnId: 't', targetId: 't1' },
    } as never);
    runs = runtimeEventReducer(runs, {
      type: 'agent.runtime.interaction',
      payload: {
        sessionId: 's1',
        turnId: 't',
        interaction: { type: 'tool_call', status: 'running', name: 'read_file', callId: 'c1' },
      },
    } as never);

    const run = runs.bySession.s1;
    // 关键:不能被冻结成 waiting;应保持 running 并给出工具提示
    expect(run.status).toBe('running');
    expect(run.interactionText).toBe('');
    expect(run.toolText).toBe('正在读取文件…');

    // 工具结束(done)清空提示,回到普通 running
    runs = runtimeEventReducer(runs, {
      type: 'agent.runtime.interaction',
      payload: {
        sessionId: 's1',
        turnId: 't',
        interaction: { type: 'tool_call', status: 'done', name: 'read_file', callId: 'c1', ok: true },
      },
    } as never);
    expect(runs.bySession.s1.toolText).toBe('');
    expect(runs.bySession.s1.status).toBe('running');
  });

  it('只有显式 confirmation interaction 才冻结为 waiting', () => {
    let runs = emptyLiveRuns;
    runs = runtimeEventReducer(runs, {
      type: 'agent.runtime.interaction',
      payload: {
        sessionId: 's1',
        turnId: 't',
        interaction: {
          type: 'confirmation',
          status: 'waiting',
          interactionId: 'confirm-1',
          title: '需要确认',
          message: '要继续执行吗?',
          risk: 'high',
          action: { name: 'write_change' },
        },
      },
    } as never);
    expect(runs.bySession.s1.status).toBe('waiting');
    expect(runs.bySession.s1.interactionText).toBe('要继续执行吗?');
    expect(runs.bySession.s1.interactionId).toBe('confirm-1');
    expect(runs.bySession.s1.toolText).toBe('');

    const unchanged = runtimeEventReducer(runs, {
      type: 'agent.runtime.interaction',
      payload: {
        sessionId: 's1',
        turnId: 't',
        interaction: { type: 'notice', message: '普通运行通知' },
      },
    } as never);
    expect(unchanged).toBe(runs);

    runs = runtimeEventReducer(runs, {
      type: 'agent.runtime.interaction',
      payload: {
        sessionId: 's1',
        turnId: 't',
        interaction: {
          type: 'confirmation',
          status: 'approved',
          interactionId: 'confirm-1',
        },
      },
    } as never);
    expect(runs.bySession.s1.status).toBe('running');
    expect(runs.bySession.s1.interactionId).toBe('');
  });
});
