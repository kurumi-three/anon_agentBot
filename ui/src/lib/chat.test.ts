import { describe, expect, it } from 'vitest';
import { buildChatItems, groupConversationItems, turnSlots } from './chat';
import { buildFollowUpTask, loadFollowUpSource } from './follow-up';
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
  it('把工具输出超预算显示为可继续的进度', () => {
    const detail = detailOf([msg({id:'budget', role:'system', kind:'error', content:'tool_context_limit: synthetic'})]);
    const items = buildChatItems({card:{...baseCard, kind:'chat'}, detail, liveRuns:emptyLive, helpers, agentTargets});
    expect(items).toContainEqual(expect.objectContaining({id:'budget', type:'error', budget:true,
      text:expect.stringContaining('已保存工具执行记录')}));
  });
  it('保留只含图片的用户消息以及历史图片引用', () => {
    const attachments = [{attachmentId:'sha256:test', mediaType:'image/png', bytes:100, width:40, height:20}];
    const detail = detailOf([msg({id:'image-only', role:'user', kind:'prompt', content:'', attachments})]);
    const items = buildChatItems({card:{...baseCard, kind:'chat'}, detail, liveRuns:emptyLive, helpers, agentTargets});
    expect(items).toContainEqual(expect.objectContaining({type:'mine', id:'image-only', sessionId:'s1', text:'', attachments}));
    expect(JSON.stringify(groupConversationItems(items))).toContain('sha256:test');
  });

  it('旧情绪前缀只影响助手正文，用户消息、链接和普通方括号保持原样', () => {
    for (const [content, expected] of [
      ['[平静]你好', '你好'],
      ['  【开心】 hello', 'hello'],
      ['[说明]正文', '[说明]正文'],
      ['[平静](https://example.test)', '[平静](https://example.test)'],
      ['[开心][ref]', '[开心][ref]'],
      ['[开心]: /guide', '[开心]: /guide'],
      ['`[平静]` 是示例', '`[平静]` 是示例'],
      ['正文中的[开心]保持原样', '正文中的[开心]保持原样'],
    ]) {
      const items = buildChatItems({
        detail: detailOf([
          msg({ id: 'reply', kind: 'speaker', agent_id: 'h1', content }),
          msg({ id: 'input', kind: 'instruction', role: 'user', content }),
        ]),
        card: baseCard, liveRuns: emptyLive, agentTargets, helpers,
      });
      expect(items.find((item) => item.id === 'reply')).toMatchObject({ text: expected });
      expect(items.find((item) => item.id === 'input')).toMatchObject({ text: content });
    }
  });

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
    for (const [text, expected] of [
      ['[', ''], ['[平', ''], ['[平静]', ''],
      ['[平静]你好', '你好'], ['[说明]正文', '[说明]正文'],
      ['[开心](url)', '[开心](url)'],
    ]) {
      liveRuns.bySession['child-h2'].text = text;
      const streamed = buildChatItems({ detail: d, card: baseCard, liveRuns, agentTargets, helpers })
        .find((item) => item.type === 'member' && item.streaming);
      expect(streamed).toMatchObject({ text: expected, thinking: !expected });
    }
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


describe('a reply in progress says so right away', () => {
  function live(fields: Partial<LiveRuns['bySession'][string]> = {}): LiveRuns {
    return { revision: 1, bySession: { s1: {
      sessionId: 's1', turnId: 'turn-1', targetId: 't1', parentSessionId: '', rootSessionId: 's1',
      status: 'running', thinking: true, text: '', interactionText: '', interactionId: '', interactionTitle: '',
      interactionRisk: '', interactionAction: {}, toolText: '', messageId: 'runtime:s1:turn-1', revision: 1, ...fields,
    } } };
  }
  function chatDetail() {
    const d = detailOf([msg({ id: 'ask', role: 'user', kind: 'prompt', turn_id: 'turn-1', content: '11',
      created_at: '2026-11-12T10:15:00.000Z' })]);
    d.session = { ...d.session, kind: 'chat', agent_target_id: 't1' };
    d.turns = [{ id: 'turn-1', session_id: 's1', status: 'running', started_at: '2026-11-12T10:15:00.500Z' }];
    return d;
  }
  const card = { ...baseCard, kind: 'chat', agent_target_id: 't1' };
  const reply = (runs: LiveRuns) => buildChatItems({ detail: chatDetail(), card, liveRuns: runs, agentTargets, helpers })
    .find((item) => item.type === 'member' && item.streaming);

  it('shows a working reply as soon as the message is sent, with its start time', () => {
    // The saved prompt carries the same turn id: that must not hide the reply in progress.
    expect(reply(live())).toMatchObject({ activity: '思考中', startedAt: '2026-11-12T10:15:00.500Z' });
  });

  it('says what it is doing: a tool, a confirmation, or nothing once text streams', () => {
    expect(reply(live({ toolText: '正在运行命令…' }))).toMatchObject({ activity: '正在运行命令…' });
    expect(reply(live({ status: 'waiting' }))).toMatchObject({ activity: '等待你确认' });
    expect(reply(live({ text: '好的', thinking: false }))).toMatchObject({ activity: '', text: '好的' });
  });

  it('goes away once the reply is saved', () => {
    const d = chatDetail();
    d.messages.push(msg({ id: 'answer', kind: 'response', agent_id: 'h1', turn_id: 'turn-1', content: '完成', version: 2 }));
    expect(buildChatItems({ detail: d, card, liveRuns: live({ text: '完成' }), agentTargets, helpers })
      .filter((item) => item.type === 'member' && item.streaming)).toHaveLength(0);
  });
});

describe('tool execution records placement', () => {
  const ask = (id: string, turnId?: string) => ({ type: 'mine' as const, id, text: '读一下项目',
    time: '2026-10-22T05:41:14.105Z', ...(turnId ? { turnId } : {}) });
  const answer = { type: 'summary' as const, id: 's1', sections: [], raw: '汇总结果', time: '2026-10-22T05:41:36.000Z' };
  const time = { type: 'time' as const, id: 't1', label: '15:59' };

  it('puts each turn right under the message that started it', () => {
    const slots = turnSlots([ask('m1', 'turn-1'), answer, time, ask('m2', 'turn-2'), ask('m3', 'turn-3')]);
    expect([...slots.entries()]).toEqual([[0, 'turn-1'], [3, 'turn-2'], [4, 'turn-3']]);
  });

  it('gives no slot to input that did not start a turn', () => {
    // added requests and confirmation answers carry no turn of their own
    expect(turnSlots([ask('m1'), answer]).size).toBe(0);
    expect(turnSlots([]).size).toBe(0);
  });

  it('marks only prompts with their turn', () => {
    const detail = {
      session: { id: 'sess' }, participants: [], children: [], relatedSessions: [], handoffs: [], resources: [], commands: [],
      messages: [
        { id: 'p1', session_id: 'sess', turn_id: 'turn-1', version: 1, role: 'user', kind: 'prompt', content: '问题', status: 'completed', created_at: '2026-10-22T05:41:14Z' },
        { id: 'r1', session_id: 'sess', turn_id: null, version: 2, role: 'user', kind: 'interaction_response', content: '已允许', status: 'completed', created_at: '2026-10-22T05:41:20Z' },
      ],
    } as unknown as AgentSessionDetail;
    const card = { id: 'sess', kind: 'chat', status: 'completed', participants: [] } as unknown as AgentSessionCard;
    const mineItems = buildChatItems({ detail, card, liveRuns: emptyLiveRuns, agentTargets: [], helpers: [] })
      .filter(item => item.type === 'mine');
    expect(mineItems.map(item => item.type === 'mine' ? item.turnId : 'x')).toEqual(['turn-1', undefined]);
  });
});

describe('task conversation presentation', () => {
  it('keeps user input, final result and errors visible while retaining source authors inside execution records', () => {
    const detail = detailOf([
      msg({ id: 'ask', version: 1, kind: 'instruction', role: 'user', content: '整理资料' }),
      msg({ id: 'work', version: 2, kind: 'speaker', agent_id: 'h1', content: '检索结果' }),
      msg({ id: 'work2', version: 3, kind: 'speaker', agent_id: 'h2', content: '整理结果' }),
      msg({ id: 'final', version: 4, kind: 'summary', content: '统一结果' }),
      msg({ id: 'error', version: 5, kind: 'error', content: '工具失败' }),
    ]);
    const result = groupConversationItems(buildChatItems({ detail, card: baseCard, liveRuns: emptyLive, helpers, agentTargets }));
    expect(result.filter(item => item.type !== 'time').map(item => item.type)).toEqual(['mine', 'process', 'summary', 'error']);
    const trace = result.find(item => item.type === 'process');
    expect(trace?.type === 'process' && trace.records.map(item => item.type === 'member' && item.name)).toEqual(['通用帮手', '执行帮手']);
    expect(detail.messages[1].content).toBe('检索结果');
  });

  it('keeps a root reply visible even when the same agent also handled an internal child', () => {
    const detail = detailOf([
      msg({ id: 'root', kind: 'speaker', agent_id: 'h1', content: '最终答复' }),
      msg({ id: 'child', version: 2, session_id: 'child-s', kind: 'speaker', agent_id: 'h1', content: '子任务记录' }),
    ]);
    detail.session.kind = 'task';
    const items = buildChatItems({ detail, card: { ...baseCard, kind: 'task' }, liveRuns: emptyLive, helpers, agentTargets });
    expect(items.find(item => item.type === 'member' && item.id === 'root')).toMatchObject({ internal: false });
    expect(items.find(item => item.type === 'member' && item.id === 'child')).toMatchObject({ internal: true });
  });

  it('carries the latest result, subsequent input and original constraints into a follow-up without carrying approval', () => {
    const detail = detailOf([
      msg({ id: 'old', version: 1, kind: 'summary', content: '旧结果' }),
      msg({ id: 'new', version: 2, kind: 'summary', content: '当前结果' }),
      msg({ id: 'later', version: 3, kind: 'instruction', role: 'user', content: '只处理文档' }),
    ]);
    detail.harnessSpec = { objective: '整理文档',
      taskContract: { constraints: '不删除文件' }, approvedPlan: { revision: 2, content: '计划', fingerprint: 'old-approval', approvedAt: '2026-10-20' } };
    const before = JSON.stringify(detail);
    const task = buildFollowUpTask(detail, '  补充示例  ');
    expect(task.desc).toContain('当前结果'); expect(task.desc).not.toContain('旧结果');
    expect(task.desc).toContain('只处理文档'); expect(task.desc).toContain('补充示例');
    expect(task.contract.constraints).toBe('不删除文件'); expect(task.planFirst).toBe(true);
    expect(JSON.stringify(task)).not.toContain('old-approval'); expect(JSON.stringify(detail)).toBe(before);
    expect(() => buildFollowUpTask(detail, '  ')).toThrow();
  });
});


describe('history continuation paging', () => {
  it('loads the final page and refuses truncated or mismatched history', async () => {
    const first = detailOf([msg({ id: 'early', kind: 'summary', content: '较早结果' })]);
    first.session.status = 'completed';
    first.paging = { afterVersion: 0, nextVersion: 1, latestVersion: 2, hasMore: true };
    const page = { sessionId: 's1', status: 'completed' as const, messages: [msg({ id: 'latest', version: 2, kind: 'summary', content: '最新结果' })], nextVersion: 2, latestVersion: 2, hasMore: false };
    const bridge = { sessionDetail: async () => first, sessionUpdates: async () => page };
    const loaded = await loadFollowUpSource(bridge, 's1');
    expect(buildFollowUpTask(loaded, '继续').desc).toContain('最新结果');
    expect(buildFollowUpTask(loaded, '继续').desc).not.toContain('较早结果');
    await expect(loadFollowUpSource({ ...bridge, sessionUpdates: async () => null }, 's1')).rejects.toThrow('未读取完整');
    await expect(loadFollowUpSource({ ...bridge, sessionUpdates: async () => ({ ...page, sessionId: 'other' }) }, 's1')).rejects.toThrow('未读取完整');
  });
});


it('passes estimates only to the matching running turn and hides them during approval', () => {
  const detail = detailOf([]);
  detail.durationEstimate = { turnId: 'estimate-turn', lowerMs: 20000, upperMs: 40000, sampleCount: 5 };
  const liveRuns: LiveRuns = { revision: 1, bySession: { s1: {
    sessionId: 's1', turnId: 'estimate-turn', targetId: 't1', parentSessionId: '', rootSessionId: 's1',
    status: 'running', thinking: true, text: '', interactionText: '', interactionId: '',
    interactionTitle: '', interactionRisk: '', interactionAction: {}, toolText: '', messageId: 'live', revision: 1,
  } } };
  const stream = () => buildChatItems({ detail, card: baseCard, liveRuns, agentTargets, helpers })
    .find(item => item.type === 'member' && item.streaming);
  expect(stream()).toMatchObject({ durationEstimate: detail.durationEstimate });
  liveRuns.bySession.s1.status = 'waiting';
  expect(stream()).toMatchObject({ activity: '等待你确认', durationEstimate: undefined });
  liveRuns.bySession.s1.status = 'running';
  liveRuns.bySession.s1.turnId = 'different-turn';
  expect(stream()).toMatchObject({ durationEstimate: undefined });
});
