import type {
  AgentEvent,
  AgentSessionCard,
  AgentSessionCommand,
  AgentSessionCounts,
  AgentSessionDetail,
  AgentSessionMessage,
  AgentSessionUpdates,
  AgentSessionTurn,
  AgentTarget,
  DiscussionControlResponse,
  Helper,
  InteractionResponse,
  KnowledgeCard,
  SessionCancelResponse,
  SessionInputResponse,
  Snapshot,
  Task,
} from './types';

type NativeCallback = (payload: string) => void;
type NativeSignal = {
  connect(callback: NativeCallback): void;
  disconnect?(callback: NativeCallback): void;
};

type NativeBridge = {
  snapshotChanged?: NativeSignal;
  agentEvent?: NativeSignal;
  snapshot(callback: NativeCallback): void;
  createTask(title: string, desc: string, callback: NativeCallback): void;
  startTask(taskId: string, callback: NativeCallback): void;
  stopTask(taskId: string, callback: NativeCallback): void;
  removeTask(taskId: string, callback: NativeCallback): void;
  deleteSession(sessionId: string, callback: NativeCallback): void;
  sessionDetail(sessionId: string, callback: NativeCallback): void;
  sessionUpdates(
    sessionId: string,
    afterVersion: number,
    limit: number,
    callback: NativeCallback,
  ): void;
  listSessions(
    status: string,
    kind: string,
    includeChildren: boolean,
    limit: number,
    callback: NativeCallback,
  ): void;
  cancelSession(sessionId: string, callback: NativeCallback): void;
  continueSession(
    sessionId: string,
    content: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  respondInteraction(
    sessionId: string,
    interactionId: string,
    decision: string,
    content: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  appendDiscussionInstruction(
    sessionId: string,
    content: string,
    target: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  pauseDiscussion(
    sessionId: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  resumeDiscussion(
    sessionId: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  retryDiscussionAgent(
    sessionId: string,
    agentId: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  reconvergeDiscussion(
    sessionId: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  attachHelperToTask(memberId: string, taskId: string, callback: NativeCallback): void;
  addHelper(callback: NativeCallback): void;
  editHelper(memberId: string, callback: NativeCallback): void;
  removeKnowledge(cardId: string, callback: NativeCallback): void;
};

declare global {
  interface Window {
    qt?: { webChannelTransport: unknown };
    QWebChannel?: new (
      transport: unknown,
      callback: (channel: { objects: { taskBridge: NativeBridge } }) => void,
    ) => void;
  }
}

const emptySessionCounts: AgentSessionCounts = {
  total: 0,
  running: 0,
  completed: 0,
  failed: 0,
  cancelled: 0,
  byStatus: {},
  byKind: {},
};

function parseSnapshot(payload: string): Snapshot {
  try {
    const parsed = JSON.parse(payload || '{}') as Snapshot;
    const agentSessions = parsed.agentSessions;
    return {
      schemaVersion:
        typeof parsed.schemaVersion === 'number' ? parsed.schemaVersion : 1,
      helpers: Array.isArray(parsed.helpers) ? parsed.helpers : [],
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
    };
  } catch {
    return {
      schemaVersion: 1,
      helpers: [],
      agentTargets: [],
      tasks: [],
      agentSessions: { counts: emptySessionCounts, sessions: [] },
      knowledge: [],
    };
  }
}

function parseJson<T>(payload: string, fallback: T): T {
  try {
    return JSON.parse(payload) as T;
  } catch {
    return fallback;
  }
}

function parseSessionDetail(payload: string): AgentSessionDetail | null {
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

function asJson(payload: unknown): string {
  return JSON.stringify(payload);
}

// ══════════════════════════════════════════════
//  Mock bridge:浏览器预览。带一个「讨论逐轮推进模拟器」,
//  让编排舞台在没有 Python 后端时也能演出完整节奏。
// ══════════════════════════════════════════════

const sampleHelpers: Helper[] = [
  {
    id: 'helper-general',
    name: '通用帮手',
    description: '处理没有明确专业归属的委托，负责统筹目标和边界。',
    instructions: '先确认目标、约束和期望产出，再拆出最小可执行步骤。',
    callConditions: ['任务没有明确专业归属时', '需要统筹最终结果时'],
    profilePresetId: 'general',
    profileRevision: 1,
    persona: '处理没有明确专业归属的委托，负责统筹目标和边界。',
    tint: '#8db8ff',
  },
  {
    id: 'helper-research',
    name: '资料帮手',
    description: '负责查找、整理和对比资料，说明来源与限制。',
    instructions: '区分事实、假设和待验证信息，无法验证的内容不能当作事实。',
    callConditions: ['需要查找或核对资料时', '结论需要来源和证据时'],
    profilePresetId: 'research',
    profileRevision: 1,
    persona: '负责查找、整理和对比资料，说明来源与限制。',
    tint: '#e7bd70',
  },
  {
    id: 'helper-execute',
    name: '执行帮手',
    description: '负责把明确委托推进成具体、可验证的产出。',
    instructions: '优先交付可直接使用的结果，完成后说明验证结果和遗留风险。',
    callConditions: ['目标和边界已经明确时', '方案需要实施和验证时'],
    profilePresetId: 'execution',
    profileRevision: 1,
    persona: '负责把明确委托推进成具体、可验证的产出。',
    tint: '#79c99e',
  },
];

const sampleAgentTargets: AgentTarget[] = sampleHelpers.map((helper) => ({
  id: `mock-target-${helper.id}`,
  memberId: helper.id,
  name: helper.name,
  runtimeKind: 'chat_api',
  providerId: helper.providerId || 'mock',
  defaultModel: 'mock-preview',
  enabled: true,
  capabilities: {
    streaming: true,
    cancel: true,
    multiTurn: true,
    resume: true,
  },
  description: helper.description || helper.persona || '',
  instructions: helper.instructions || '',
  callConditions: helper.callConditions || [],
  profilePresetId: helper.profilePresetId || 'custom',
  profileRevision: helper.profileRevision || 1,
  persona: helper.persona || '',
  avatar: helper.avatar || {},
  tint: helper.tint || '',
}));

let sampleTasks: Task[] = [
  {
    id: 'task-preview',
    title: '整理本地模型接入方案',
    desc: '比较可用方案,整理风险和下一步实施顺序。',
    status: 'pending',
    linkedCount: 3,
    linkedMembers: sampleHelpers.map((h) => ({ id: h.id, name: h.name, tint: h.tint })),
    running: false,
  },
];

type MockSession = AgentSessionCard & {
  _messages: AgentSessionMessage[];
  _turns: AgentSessionTurn[];
  _commands?: AgentSessionCommand[];
  _retryQueue?: Array<{ agentId: string; commandId: string }>;
  _reconvergeCommandIds?: string[];
};

function nowIso(): string {
  return new Date().toISOString();
}

const seededSummary =
  '结论:桌宠空间只保留一个主桌宠身份,能力帮手按任务参与并由主桌宠统一交付。\n' +
  '关键依据:Agent Session 已统一提供快照、增量消息与运行状态,界面不需要再维护模式或独立人格。\n' +
  '风险/取舍:如果继续把帮手包装成私聊对象,用户会误以为它们拥有独立长期关系。\n' +
  '下一步:让会话列表、消息流和档案柜统一使用任务状态与能力帮手语义。';

// 知识库种子卡：模拟主桌宠整理一场 mock 协作后沉淀的决策。
let mockKnowledge: KnowledgeCard[] = [
  {
    id: 'dec-seed-arch',
    title: '统一主桌宠会话适配',
    topic: '确认主桌宠、能力帮手与任务状态的产品边界。',
    conclusion: '主桌宠保持一套长期人设，能力帮手只提供结构化工作结果。',
    evidence: '会话快照、版本增量和运行状态已经由统一服务提供。',
    risks: '把能力帮手包装成私聊对象会重新引入多人格误解。',
    next: '继续统一会话列表、消息流和档案柜的用户语义。',
    raw: '结论:主桌宠保持统一身份…(种子示例)',
    sessionId: 'session-seed-done',
    participants: ['通用帮手', '执行帮手'],
    status: 'adopted',
    createdAt: '2026-07-16T08:08:00.000Z',
    usedCount: 1,
    lastUsedAt: '2026-07-18T10:00:00.000Z',
  },
  {
    id: 'dec-seed-art',
    title: '房间美术方向',
    topic: '像素 tileset 还是 3D。',
    conclusion: '保持 2D 像素,用本地 pixel-office 素材升级质感。',
    evidence: '素材本地已有且与角色同风格;3D 需重写渲染层。',
    risks: 'LimeZu 高档素材授权灰色,不随仓库分发。',
    next: '需要更高质感时由用户自行下载 LimeZu 后接入。',
    raw: '结论:保持 2D 像素…(种子示例)',
    sessionId: 'session-seed-art',
    participants: ['资料帮手'],
    status: 'adopted',
    createdAt: '2026-07-18T09:00:00.000Z',
    usedCount: 0,
    lastUsedAt: null,
  },
];

let mockSessions: MockSession[] = [
  {
    id: 'session-seed-done',
    workspace_id: '',
    kind: 'discussion',
    title: '统一主桌宠会话适配',
    topic: '确认主桌宠、能力帮手与任务状态的产品边界。',
    agent_target_id: '',
    runtime_kind: '',
    provider_session_id: '',
    parent_session_id: '',
    parent_turn_id: '',
    root_session_id: 'session-seed-done',
    handoff_id: '',
    status: 'completed',
    created_at: '2026-07-16T08:00:00.000Z',
    updated_at: '2026-07-16T08:08:00.000Z',
    completed_at: '2026-07-16T08:08:00.000Z',
    participants: [
      { id: 'helper-general', name: '通用帮手', providerId: 'default', position: 0 },
      { id: 'helper-execute', name: '执行帮手', providerId: 'local', position: 1 },
    ],
    participantCount: 2,
    messageCount: 3,
    latestVersion: 3,
    childCount: 2,
    activeChildCount: 0,
    handoffCount: 0,
    activeHandoffCount: 0,
    resourceCount: 0,
    agentRunCount: 2,
    activeAgentCount: 0,
    cancellable: false,
    _turns: [],
    _messages: [
      {
        id: 'seed-m1', session_id: 'session-seed-done', version: 1, agent_id: 'helper-execute',
        role: 'assistant', kind: 'speaker', status: 'completed',
        content: '会话服务负责运行状态与增量消息，界面只消费统一契约。', created_at: '2026-07-16T08:04:00.000Z',
      },
      {
        id: 'seed-m2', session_id: 'session-seed-done', version: 2, agent_id: 'helper-general',
        role: 'assistant', kind: 'speaker', status: 'completed',
        content: '能力帮手不维护独立人格，结果应由主桌宠整理后统一交付。', created_at: '2026-07-16T08:06:00.000Z',
      },
      {
        id: 'seed-m3', session_id: 'session-seed-done', version: 3, agent_id: '',
        role: 'moderator', kind: 'summary', status: 'completed',
        content: seededSummary, created_at: '2026-07-16T08:08:00.000Z',
      },
    ],
  },
  {
    id: 'session-seed-agent',
    workspace_id: '',
    kind: 'agent',
    title: '单 Agent 方案复核',
    topic: '复核讨论方案中的边界与遗漏。',
    agent_target_id: 'mock-target-helper-general',
    runtime_kind: 'chat_api',
    provider_session_id: '',
    parent_session_id: '',
    parent_turn_id: '',
    root_session_id: 'session-seed-agent',
    handoff_id: '',
    status: 'completed',
    created_at: '2026-07-16T09:00:00.000Z',
    updated_at: '2026-07-16T09:03:00.000Z',
    completed_at: '2026-07-16T09:03:00.000Z',
    participants: [
      { id: 'helper-general', name: '通用帮手', providerId: 'default', position: 0 },
    ],
    participantCount: 1,
    messageCount: 2,
    latestVersion: 2,
    childCount: 0,
    activeChildCount: 0,
    handoffCount: 0,
    activeHandoffCount: 0,
    resourceCount: 0,
    agentRunCount: 0,
    activeAgentCount: 0,
    cancellable: false,
    _turns: [],
    _messages: [
      {
        id: 'seed-agent-m1',
        session_id: 'session-seed-agent',
        version: 1,
        agent_id: 'helper-general',
        role: 'user',
        kind: 'prompt',
        status: 'completed',
        content: '检查当前方案是否遗漏关键边界。',
        created_at: '2026-07-16T09:00:00.000Z',
      },
      {
        id: 'seed-agent-m2',
        session_id: 'session-seed-agent',
        version: 2,
        agent_id: 'helper-general',
        role: 'assistant',
        kind: 'assistant',
        status: 'completed',
        content: '当前主要遗漏是失败恢复和用户干预入口。',
        created_at: '2026-07-16T09:03:00.000Z',
      },
    ],
  },
];

// ── 一个极简事件发射器,冒充 QWebChannel 的 snapshotChanged ──
class MockSignal {
  private listeners = new Set<NativeCallback>();
  connect(cb: NativeCallback) {
    this.listeners.add(cb);
  }
  disconnect(cb: NativeCallback) {
    this.listeners.delete(cb);
  }
  emit(payload: string) {
    for (const cb of this.listeners) cb(payload);
  }
}

function speakerLine(helper: { id: string; name: string }, round: number): string {
  const lines: Record<string, string[]> = {
    'helper-research': [
      '已梳理本地服务、命令行、内嵌三种接入路径,正在核对部署差异。',
      '补充:内嵌方案在离线场景更稳,但升级要连带发版。',
    ],
    'helper-general': [
      '建议把模型调用收敛到服务层,房间只消费统一的任务与会话状态。',
      '边界上,provider 配置应与房间解耦,便于以后接入更多帮手。',
    ],
    'helper-execute': [
      '可落地顺序:先服务层封装 → 再补接入契约测试 → 最后灰度切换。',
      '风险点是并发会话的取消传播,需要一个统一的 cancel 通道。',
    ],
  };
  const arr = lines[helper.id] || [`从${helper.name}的角度补充了一个推进点。`];
  return arr[Math.min(round, arr.length - 1)];
}

function createMockBridge(): NativeBridge {
  const signal = new MockSignal();
  const eventSignal = new MockSignal();
  let simTimers: ReturnType<typeof setTimeout>[] = [];
  let eventSequence = 0;

  const currentSnapshot = (): Snapshot => ({
    schemaVersion: 2,
    helpers: sampleHelpers,
    agentTargets: sampleAgentTargets,
    tasks: sampleTasks,
    agentSessions: { counts: computeCounts(), sessions: mockSessions.map(stripInternal) },
    knowledge: mockKnowledge,
  });
  const snapshotStr = () => asJson(currentSnapshot());
  const publish = () => signal.emit(snapshotStr());
  const targetIdForMember = (memberId: string): string =>
    sampleAgentTargets.find((target) => target.memberId === memberId)?.id || '';
  const publishAgentEvent = (
    type: string,
    payload: Record<string, unknown>,
  ): void => {
    eventSequence += 1;
    const event: AgentEvent = {
      id: `mock-event-${eventSequence}`,
      type,
      source: 'mock_bridge',
      timestamp: nowIso(),
      payload,
    };
    eventSignal.emit(asJson(event));
  };

  const sessionIsActive = (status: string): boolean =>
    ['running', 'pausing', 'paused'].includes(status);

  function commandsFor(session: MockSession): AgentSessionCommand[] {
    if (!session._commands) session._commands = [];
    return session._commands;
  }

  function createMockCommand(
    session: MockSession,
    commandType: string,
    clientSubmitId: string,
    targetAgentId = '',
    content = '',
  ): { command: AgentSessionCommand; duplicate: boolean } {
    const existing = commandsFor(session).find(
      (command) => command.client_submit_id === clientSubmitId,
    );
    if (existing) return { command: existing, duplicate: true };
    const now = nowIso();
    const command: AgentSessionCommand = {
      id: `mock-command-${session.id}-${commandsFor(session).length + 1}`,
      session_id: session.id,
      command_type: commandType,
      target_agent_id: targetAgentId,
      content,
      status: 'pending',
      client_submit_id: clientSubmitId,
      result: {},
      error: '',
      created_at: now,
      updated_at: now,
      applied_at: null,
    };
    commandsFor(session).push(command);
    bump(session);
    return { command, duplicate: false };
  }

  function finishMockCommand(
    session: MockSession,
    commandId: string,
    status = 'completed',
    result: Record<string, unknown> = {},
    error = '',
  ): void {
    if (!commandId) return;
    const command = commandsFor(session).find((item) => item.id === commandId);
    if (!command) return;
    command.status = status;
    command.result = result;
    command.error = error;
    command.updated_at = nowIso();
    command.applied_at = command.updated_at;
    bump(session);
  }

  function computeCounts(): AgentSessionCounts {
    const byStatus: Record<string, number> = {};
    const byKind: Record<string, number> = {};
    mockSessions.forEach((s) => {
      byStatus[s.status] = (byStatus[s.status] || 0) + 1;
      byKind[s.kind] = (byKind[s.kind] || 0) + 1;
    });
    return {
      total: mockSessions.length,
      running: byStatus.running || 0,
      completed: byStatus.completed || 0,
      failed: byStatus.failed || 0,
      cancelled: byStatus.cancelled || 0,
      byStatus,
      byKind,
    };
  }

  function stripInternal(s: MockSession): AgentSessionCard {
    const {
      _messages,
      _turns,
      _commands,
      _retryQueue,
      _reconvergeCommandIds,
      ...card
    } = s;
    void _messages;
    void _turns;
    void _commands;
    void _retryQueue;
    void _reconvergeCommandIds;
    return card;
  }

  function bump(s: MockSession) {
    s.messageCount = s._messages.length;
    s.latestVersion = s._messages.length;
    s.commandCount = commandsFor(s).length;
    s.pendingCommandCount = commandsFor(s).filter((command) =>
      ['pending', 'processing'].includes(command.status),
    ).length;
    s.updated_at = nowIso();
  }

  function updateRunCounts(s: MockSession) {
    s.childCount = s._turns.length;
    s.agentRunCount = s._turns.length;
    s.activeChildCount = s._turns.filter((turn) => turn.status === 'running').length;
    s.activeAgentCount = s.activeChildCount;
  }

  function runSingleAgentSimulation(session: MockSession, prompt: string) {
    simTimers.forEach(clearTimeout);
    simTimers = [];
    const participant = session.participants[0];
    if (!participant) return;
    const now = nowIso();
    const turn: AgentSessionTurn = {
      id: `turn-${session.id}-initial`,
      session_id: session.id,
      agent_id: participant.id,
      status: 'running',
      started_at: now,
    };
    session._turns.push(turn);
    session._messages.push({
      id: `msg-${session.id}-1`,
      session_id: session.id,
      turn_id: turn.id,
      version: 1,
      agent_id: participant.id,
      role: 'user',
      kind: 'prompt',
      status: 'completed',
      content: prompt || '请根据你的能力完成这项委托。',
      created_at: now,
    });
    updateRunCounts(session);
    bump(session);
    publishAgentEvent('agent.runtime.started', {
      sessionId: session.id,
      turnId: turn.id,
      targetId: session.agent_target_id,
      runtimeKind: 'chat_api',
      parentSessionId: '',
      rootSessionId: session.id,
    });
    publish();

    const timer = setTimeout(() => {
      const text = speakerLine(participant, 0);
      session._messages.push({
        id: `msg-${session.id}-2`,
        session_id: session.id,
        turn_id: turn.id,
        version: 2,
        agent_id: participant.id,
        role: 'assistant',
        kind: 'assistant',
        status: 'completed',
        content: text,
        created_at: nowIso(),
      });
      turn.status = 'completed';
      turn.completed_at = nowIso();
      session.status = 'completed';
      session.cancellable = false;
      session.completed_at = turn.completed_at;
      updateRunCounts(session);
      bump(session);
      sampleTasks = sampleTasks.map((task) =>
        task.id === session.workspace_id
          ? { ...task, running: false, status: 'done', result: text }
          : task,
      );
      const runtimePayload = {
        sessionId: session.id,
        turnId: turn.id,
        targetId: session.agent_target_id,
        parentSessionId: '',
        rootSessionId: session.id,
      };
      publishAgentEvent('agent.runtime.delta', { ...runtimePayload, text });
      publishAgentEvent('agent.runtime.finished', {
        ...runtimePayload,
        status: 'completed',
        persistenceError: '',
      });
      publish();
    }, 900);
    simTimers.push(timer);
  }

  // 模拟一场讨论逐轮推进
  function runSimulation(session: MockSession) {
    simTimers.forEach(clearTimeout);
    simTimers = [];
    const parts = session.participants;
    const steps: Array<() => void> = [];

    // 快速首轮:每个帮手 思考(running turn) → 发言(message)
    parts.forEach((p, i) => {
      steps.push(() => {
        const turn: AgentSessionTurn = {
          id: `turn-${session.id}-${i}`,
          session_id: session.id,
          agent_id: p.id,
          status: 'running',
          started_at: nowIso(),
        };
        session._turns.push(turn);
        updateRunCounts(session);
        session.updated_at = nowIso();
        publishAgentEvent('agent.runtime.started', {
          sessionId: session.id,
          turnId: turn.id,
          targetId: targetIdForMember(p.id),
          runtimeKind: 'chat_api',
          parentSessionId: '',
          rootSessionId: session.root_session_id || session.id,
        });
        publish();
      });
      steps.push(() => {
        const turn = session._turns.find((t) => t.agent_id === p.id && t.status === 'running');
        if (turn) {
          turn.status = 'completed';
          turn.completed_at = nowIso();
        }
        updateRunCounts(session);
        const text = speakerLine(p, 0);
        session._messages.push({
          id: `msg-${session.id}-${session._messages.length + 1}`,
          session_id: session.id,
          version: session._messages.length + 1,
          agent_id: p.id,
          role: 'assistant',
          kind: 'speaker',
          status: 'completed',
          content: text,
          created_at: nowIso(),
        });
        bump(session);
        const runtimePayload = {
          sessionId: session.id,
          turnId: turn?.id || '',
          targetId: targetIdForMember(p.id),
          parentSessionId: '',
          rootSessionId: session.root_session_id || session.id,
        };
        publishAgentEvent('agent.runtime.delta', { ...runtimePayload, text });
        publishAgentEvent('agent.runtime.finished', {
          ...runtimePayload,
          status: 'completed',
          persistenceError: '',
        });
        publish();
      });
    });

    // 主桌宠调度决策 → 再安排一位能力帮手补充。
    steps.push(() => {
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        version: session._messages.length + 1,
        agent_id: '',
        role: 'moderator',
        kind: 'moderator',
        status: 'completed',
        content: '让执行帮手补充落地顺序',
        created_at: nowIso(),
      });
      bump(session);
      publish();
    });
    const chosen = parts[parts.length - 1];
    steps.push(() => {
      const turn: AgentSessionTurn = {
        id: `turn-${session.id}-extra`,
        session_id: session.id,
        agent_id: chosen.id,
        status: 'running',
        started_at: nowIso(),
      };
      session._turns.push(turn);
      updateRunCounts(session);
      session.updated_at = nowIso();
      publishAgentEvent('agent.runtime.started', {
        sessionId: session.id,
        turnId: turn.id,
        targetId: targetIdForMember(chosen.id),
        runtimeKind: 'chat_api',
        parentSessionId: '',
        rootSessionId: session.root_session_id || session.id,
      });
      publish();
    });
    steps.push(() => {
      const turn = session._turns.find((t) => t.id === `turn-${session.id}-extra`);
      if (turn) {
        turn.status = 'completed';
        turn.completed_at = nowIso();
      }
      updateRunCounts(session);
      const text = speakerLine(chosen, 1);
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        version: session._messages.length + 1,
        agent_id: chosen.id,
        role: 'assistant',
        kind: 'speaker',
        status: 'completed',
        content: text,
        created_at: nowIso(),
      });
      bump(session);
      const runtimePayload = {
        sessionId: session.id,
        turnId: turn?.id || '',
        targetId: targetIdForMember(chosen.id),
        parentSessionId: '',
        rootSessionId: session.root_session_id || session.id,
      };
      publishAgentEvent('agent.runtime.delta', { ...runtimePayload, text });
      publishAgentEvent('agent.runtime.finished', {
        ...runtimePayload,
        status: 'completed',
        persistenceError: '',
      });
      publish();
    });

    // 收敛
    const finishSummary = () => {
      if (!sessionIsActive(session.status)) return;
      const reconvergeCommandIds = [
        ...(session._reconvergeCommandIds || []),
      ];
      session._reconvergeCommandIds = [];
      if (reconvergeCommandIds.length) {
        publishAgentEvent('discussion.reconverging', {
          sessionId: session.id,
          commandIds: reconvergeCommandIds,
        });
      }
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        version: session._messages.length + 1,
        agent_id: '',
        role: 'moderator',
        kind: 'summary',
        status: 'completed',
        content: seededSummary,
        created_at: nowIso(),
      });
      session.status = 'completed';
      session.completed_at = nowIso();
      session.cancellable = false;
      session.controllable = false;
      bump(session);
      reconvergeCommandIds.forEach((commandId) =>
        finishMockCommand(session, commandId, 'completed', {
          status: 'completed',
          latestVersion: session.latestVersion,
        }),
      );
      // 同步把关联委托标记完成
      sampleTasks = sampleTasks.map((t) =>
        t.id === session.workspace_id ? { ...t, running: false, status: 'done' } : t,
      );
      // 知识闭环:收敛沉淀一张决策卡(镜像 Python 侧 on_summary 的行为)
      mockKnowledge = [
        {
          id: `dec-${session.id}`,
          title: (session.title || session.topic || '未命名委托').slice(0, 40),
          topic: session.topic || session.title || '',
          conclusion: '优先采用本地服务层统一接入,房间只消费任务与会话状态。',
          evidence: '三种接入路径中,服务层对上层改动最小、可复用现有快照通道。',
          risks: '内嵌运行启动快但耦合高;命令行隔离好但延迟高。',
          next: '先在服务层封装 provider 调用,再补一版接入契约测试。',
          raw: seededSummary,
          sessionId: session.id,
          participants: session.participants.map((p) => p.name || p.id),
          status: 'adopted',
          createdAt: nowIso(),
          usedCount: 0,
          lastUsedAt: null,
        },
        ...mockKnowledge.filter((c) => c.sessionId !== session.id),
      ];
      publish();
    };
    steps.push(finishSummary);

    const performRetry = (agentId: string, commandId: string): void => {
      const participant = parts.find((item) => item.id === agentId);
      if (!participant) {
        finishMockCommand(
          session,
          commandId,
          'failed',
          { agentId, status: 'failed' },
          'agent_not_found',
        );
        return;
      }
      if (commandId) {
        publishAgentEvent('discussion.agent.retrying', {
          sessionId: session.id,
          commandId,
          agentId,
        });
      }
      const now = nowIso();
      const turn: AgentSessionTurn = {
        id: `turn-${session.id}-retry-${session._turns.length + 1}`,
        session_id: session.id,
        agent_id: agentId,
        status: 'completed',
        started_at: now,
        completed_at: now,
      };
      session._turns.push(turn);
      const text = `补充：${speakerLine(participant, 1)}`;
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        turn_id: turn.id,
        version: session._messages.length + 1,
        agent_id: agentId,
        role: 'assistant',
        kind: 'speaker',
        status: 'completed',
        content: text,
        created_at: now,
      });
      updateRunCounts(session);
      bump(session);
      finishMockCommand(session, commandId, 'completed', {
        agentId,
        status: 'completed',
      });
      const runtimePayload = {
        sessionId: session.id,
        turnId: turn.id,
        targetId: targetIdForMember(agentId),
        parentSessionId: '',
        rootSessionId: session.root_session_id || session.id,
      };
      publishAgentEvent('agent.runtime.started', {
        ...runtimePayload,
        runtimeKind: 'chat_api',
      });
      publishAgentEvent('agent.runtime.delta', { ...runtimePayload, text });
      publishAgentEvent('agent.runtime.finished', {
        ...runtimePayload,
        status: 'completed',
        persistenceError: '',
      });
      publish();
    };

    // 串行推进让暂停真正停在 Agent 安全检查点；暂停期间旧 timer 不会跑完会话。
    const scheduleAdvance = (delay: number): void => {
      const timer = setTimeout(advance, delay);
      simTimers.push(timer);
    };
    const advance = (): void => {
      const hasActiveTurn = session._turns.some(
        (turn) => turn.status === 'running',
      );
      if (session.status === 'pausing' && !hasActiveTurn) {
        session.status = 'paused';
        session.updated_at = nowIso();
        commandsFor(session)
          .filter(
            (command) =>
              command.command_type === 'pause' &&
              ['pending', 'processing'].includes(command.status),
          )
          .forEach((command) =>
            finishMockCommand(session, command.id, 'completed', {
              status: 'paused',
            }),
          );
        publishAgentEvent('discussion.paused', {
          sessionId: session.id,
          status: 'paused',
        });
        publish();
        scheduleAdvance(250);
        return;
      }
      if (session.status === 'paused') {
        scheduleAdvance(250);
        return;
      }
      if (
        session.status !== 'running' &&
        !(session.status === 'pausing' && hasActiveTurn)
      ) {
        return;
      }
      if (!hasActiveTurn && session._retryQueue?.length) {
        const retry = session._retryQueue.shift();
        if (retry) performRetry(retry.agentId, retry.commandId);
        scheduleAdvance(1300);
        return;
      }
      if (!hasActiveTurn && session._reconvergeCommandIds?.length) {
        steps.length = 0;
        finishSummary();
        return;
      }
      const step = steps.shift();
      if (!step) return;
      step();
      scheduleAdvance(1300);
    };
    scheduleAdvance(600);
  }

  const acceptedControlReasons: Record<string, string> = {
    append_instruction: 'instruction_queued',
    pause: 'pause_requested',
    resume: 'resume_requested',
    retry_agent: 'retry_queued',
    reconverge: 'reconverge_queued',
  };

  const duplicateControlResult = (
    session: MockSession,
    command: AgentSessionCommand,
  ): DiscussionControlResponse['result'] => ({
    ok: !['failed', 'cancelled'].includes(command.status),
    reason:
      command.status === 'failed'
        ? command.error || 'command_failed'
        : command.status === 'cancelled'
          ? 'command_cancelled'
          : acceptedControlReasons[command.command_type] || 'command_accepted',
    sessionId: session.id,
    duplicate: true,
    commandId: command.id,
    command,
  });

  const respondControl = (
    callback: NativeCallback,
    result: DiscussionControlResponse['result'],
  ): void => {
    const response: DiscussionControlResponse = {
      result,
      snapshot: currentSnapshot(),
    };
    callback(asJson(response));
    publish();
  };

  return {
    snapshotChanged: signal,
    agentEvent: eventSignal,
    snapshot(callback) {
      callback(snapshotStr());
    },
    createTask(title, desc, callback) {
      const id = `task-${Date.now()}`;
      sampleTasks = [
        ...sampleTasks,
        {
          id,
          title: title || '未命名委托',
          desc,
          status: 'pending',
          linkedCount: 0,
          linkedMembers: [],
          running: false,
        },
      ];
      callback(snapshotStr());
    },
    startTask(taskId, callback) {
      const task = sampleTasks.find((t) => t.id === taskId);
      const linked = task?.linkedMembers?.length ? task.linkedMembers : sampleHelpers;
      const singleAgent = linked.length === 1;
      const singleTargetId = singleAgent ? targetIdForMember(linked[0].id) : '';
      sampleTasks = sampleTasks.map((t) =>
        t.id === taskId ? { ...t, running: true, status: 'running' } : t,
      );
      const session: MockSession = {
        id: `session-${Date.now()}`,
        workspace_id: taskId,
        agent_target_id: singleTargetId,
        runtime_kind: singleAgent ? 'chat_api' : '',
        provider_session_id: '',
        parent_session_id: '',
        parent_turn_id: '',
        root_session_id: '',
        handoff_id: '',
        kind: singleAgent ? 'task' : 'delegation',
        title: task?.title || '新讨论',
        topic: task?.desc || '',
        status: 'running',
        created_at: nowIso(),
        updated_at: nowIso(),
        completed_at: null,
        participants: linked.map((m, i) => ({
          id: m.id,
          name: m.name,
          providerId: i === 0 ? 'default' : 'local',
          position: i,
        })),
        participantCount: linked.length,
        messageCount: 0,
        latestVersion: 0,
        childCount: 0,
        activeChildCount: 0,
        handoffCount: 0,
        activeHandoffCount: 0,
        resourceCount: 0,
        agentRunCount: 0,
        activeAgentCount: 0,
        cancellable: true,
        commandCount: 0,
        pendingCommandCount: 0,
        controllable: !singleAgent,
        _turns: [],
        _messages: [],
        _commands: [],
        _retryQueue: [],
        _reconvergeCommandIds: [],
      };
      session.root_session_id = session.id;
      mockSessions = [session, ...mockSessions];
      callback(snapshotStr());
      if (singleAgent) {
        runSingleAgentSimulation(
          session,
          [task?.title, task?.desc].filter(Boolean).join('\n\n'),
        );
      } else {
        runSimulation(session);
      }
    },
    stopTask(taskId, callback) {
      simTimers.forEach(clearTimeout);
      simTimers = [];
      mockSessions
        .filter(
          (session) =>
            session.workspace_id === taskId && sessionIsActive(session.status),
        )
        .forEach((session) => {
          commandsFor(session)
            .filter((command) =>
              ['pending', 'processing'].includes(command.status),
            )
            .forEach((command) =>
              finishMockCommand(
                session,
                command.id,
                'cancelled',
                {},
                'session_cancelled',
              ),
            );
          session._retryQueue = [];
          session._reconvergeCommandIds = [];
        });
      sampleTasks = sampleTasks.map((t) =>
        t.id === taskId ? { ...t, running: false, status: 'pending' } : t,
      );
      mockSessions = mockSessions.map((s) =>
        s.workspace_id === taskId && sessionIsActive(s.status)
          ? {
              ...s,
              status: 'cancelled',
              cancellable: false,
              controllable: false,
              updated_at: nowIso(),
            }
          : s,
      );
      callback(snapshotStr());
      publish();
    },
    deleteSession(sessionId, callback) {
      const target = mockSessions.find((session) => session.id === sessionId);
      const busy = target && sessionIsActive(target.status) && target.cancellable !== false;
      const ok = Boolean(target && !busy);
      if (ok) mockSessions = mockSessions.filter((session) => session.id !== sessionId);
      callback(asJson({ ok, error: busy ? '会话仍在运行，请先停止后再删除。'
        : target ? '' : '未找到该会话记录', snapshot: JSON.parse(snapshotStr()) }));
      publish();
    },
    removeTask(taskId, callback) {
      sampleTasks = sampleTasks.filter((t) => t.id !== taskId);
      callback(snapshotStr());
      publish();
    },
    sessionDetail(sessionId, callback) {
      const s = mockSessions.find((x) => x.id === sessionId);
      if (!s) {
        callback(asJson(null));
        return;
      }
      const {
        _messages,
        _turns,
        _commands,
        _retryQueue,
        _reconvergeCommandIds,
        participants,
        participantCount,
        messageCount,
        latestVersion,
        ...session
      } = s;
      void participantCount;
      void messageCount;
      void latestVersion;
      void _retryQueue;
      void _reconvergeCommandIds;
      const detail: AgentSessionDetail = {
        session,
        cancellable: s.cancellable,
        controllable: s.controllable,
        participants,
        turns: _turns,
        commands: _commands || [],
        pendingInteractions: [],
        children: [],
        relatedSessions: [session],
        handoffs: [],
        resources: [],
        messages: _messages,
        paging: { afterVersion: 0, nextVersion: _messages.length, latestVersion: _messages.length, hasMore: false },
        counts: {
          participants: participants.length,
          turns: _turns.length,
          messages: _messages.length,
          children: 0,
          relatedSessions: 1,
          handoffs: 0,
          resources: 0,
          commands: (_commands || []).length,
          pendingInteractions: 0,
        },
      };
      callback(asJson(detail));
    },
    sessionUpdates(sessionId, afterVersion, limit, callback) {
      const s = mockSessions.find((item) => item.id === sessionId);
      if (!s) {
        callback(asJson(null));
        return;
      }
      const safeAfter = Math.max(0, afterVersion);
      const safeLimit = Math.max(1, limit);
      const messages = s._messages
        .filter((message) => message.version > safeAfter)
        .slice(0, safeLimit);
      const nextVersion = messages.length
        ? messages[messages.length - 1].version
        : safeAfter;
      const updates: AgentSessionUpdates = {
        sessionId,
        status: s.status,
        updatedAt: s.updated_at,
        messages,
        nextVersion,
        latestVersion: s.latestVersion,
        hasMore: nextVersion < s.latestVersion,
      };
      callback(asJson(updates));
    },
    listSessions(status, kind, includeChildren, limit, callback) {
      const sessions = mockSessions
        .filter((session) => !status || session.status === status)
        .filter((session) => !kind || session.kind === kind)
        .filter((session) => includeChildren || !session.parent_session_id)
        .slice(0, Math.max(1, limit))
        .map(stripInternal);
      callback(asJson(sessions));
    },
    cancelSession(sessionId, callback) {
      simTimers.forEach(clearTimeout);
      simTimers = [];
      const found = mockSessions.find((s) => s.id === sessionId);
      const ok = Boolean(
        found && sessionIsActive(found.status) && found.cancellable,
      );
      if (ok && found) {
        commandsFor(found)
          .filter((command) =>
            ['pending', 'processing'].includes(command.status),
          )
          .forEach((command) =>
            finishMockCommand(
              found,
              command.id,
              'cancelled',
              {},
              'session_cancelled',
            ),
          );
        found._retryQueue = [];
        found._reconvergeCommandIds = [];
        found.status = 'cancelled';
        found.cancellable = false;
        found.controllable = false;
        found.completed_at = nowIso();
        found.updated_at = nowIso();
        sampleTasks = sampleTasks.map((t) =>
          t.id === found.workspace_id ? { ...t, running: false, status: 'pending' } : t,
        );
      }
      const response: SessionCancelResponse = {
        result: {
          ok,
          reason: ok ? 'cancel_requested' : 'not_running',
          sessionId,
          status: found?.status,
          turnIds: found?._turns
            .filter((turn) => turn.status === 'running')
            .map((turn) => turn.id),
        },
        snapshot: currentSnapshot(),
      };
      callback(asJson(response));
      publish();
    },
    respondInteraction(
      sessionId,
      interactionId,
      decision,
      _content,
      _clientSubmitId,
      callback,
    ) {
      const response: InteractionResponse = {
        result: {
          ok: false,
          reason: 'interaction_not_found',
          sessionId,
          interactionId,
          decision:
            decision === 'approve' || decision === 'reject' || decision === 'revise'
              ? decision
              : undefined,
        },
        snapshot: currentSnapshot(),
      };
      callback(asJson(response));
    },
    continueSession(sessionId, content, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      let result: SessionInputResponse['result'];
      if (!found) {
        result = { ok: false, reason: 'session_not_found', sessionId };
      } else if (!found.agent_target_id) {
        result = { ok: false, reason: 'unsupported_session_type', sessionId };
      } else if (found.status === 'running') {
        result = { ok: false, reason: 'session_busy', sessionId };
      } else if (!content.trim()) {
        result = { ok: false, reason: 'input_empty', sessionId };
      } else {
        const duplicate = found._turns.find(
          (turn) => turn.client_submit_id === clientSubmitId,
        );
        const turnId = duplicate?.id || `turn-${Date.now()}`;
        if (!duplicate) {
          const now = nowIso();
          found.status = 'running';
          found.cancellable = true;
          found.updated_at = now;
          found.completed_at = null;
          found._turns.push({
            id: turnId,
            session_id: sessionId,
            agent_id: found.participants[0]?.id || '',
            client_submit_id: clientSubmitId,
            status: 'running',
            started_at: now,
          });
          found._messages.push({
            id: `message-${Date.now()}-user`,
            session_id: sessionId,
            turn_id: turnId,
            version: found.latestVersion + 1,
            agent_id: found.participants[0]?.id || '',
            role: 'user',
            kind: 'prompt',
            content: content.trim(),
            status: 'completed',
            created_at: now,
          });
          found.latestVersion += 1;
          found.messageCount = found._messages.length;
          eventSignal.emit(asJson({
            id: `mock-event-${++eventSequence}`,
            type: 'agent.runtime.started',
            source: 'mock',
            timestamp: now,
            payload: {
              sessionId,
              turnId,
              targetId: found.agent_target_id,
            },
          }));
          const timer = setTimeout(() => {
            const text = '已根据追加要求继续处理，并把新的结论补充到这场会话中。';
            found._messages.push({
              id: `message-${Date.now()}-assistant`,
              session_id: sessionId,
              turn_id: turnId,
              version: found.latestVersion + 1,
              agent_id: found.participants[0]?.id || '',
              role: 'assistant',
              kind: 'assistant',
              content: text,
              status: 'completed',
              created_at: nowIso(),
            });
            found.latestVersion += 1;
            found.messageCount = found._messages.length;
            found.status = 'completed';
            found.cancellable = false;
            found.completed_at = nowIso();
            found.updated_at = found.completed_at;
            const turn = found._turns.find((item) => item.id === turnId);
            if (turn) {
              turn.status = 'completed';
              turn.completed_at = found.completed_at;
            }
            eventSignal.emit(asJson({
              id: `mock-event-${++eventSequence}`,
              type: 'agent.runtime.finished',
              source: 'mock',
              timestamp: nowIso(),
              payload: {
                sessionId,
                turnId,
                targetId: found.agent_target_id,
                status: 'completed',
              },
            }));
            publish();
          }, 700);
          simTimers.push(timer);
        }
        result = {
          ok: true,
          reason: 'accepted',
          sessionId,
          execution: {
            sessionId,
            turnId,
            targetId: found.agent_target_id,
            runtimeKind: found.runtime_kind,
            duplicate: Boolean(duplicate),
            runtimeStarted: !duplicate,
          },
        };
      }
      const response: SessionInputResponse = {
        result,
        snapshot: currentSnapshot(),
      };
      callback(asJson(response));
      publish();
    },
    appendDiscussionInstruction(
      sessionId,
      content,
      target,
      clientSubmitId,
      callback,
    ) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (!clientSubmitId.trim()) {
        respondControl(callback, {
          ok: false,
          reason: 'client_submit_id_required',
          sessionId,
        });
        return;
      }
      if (
        !['discussion', 'delegation'].includes(found.kind) ||
        Boolean(found.parent_session_id)
      ) {
        respondControl(callback, {
          ok: false,
          reason: 'unsupported_session_type',
          sessionId,
        });
        return;
      }
      if (!sessionIsActive(found.status) || found.controllable === false) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_active',
          sessionId,
        });
        return;
      }
      const instruction = content.trim();
      if (!instruction) {
        respondControl(callback, {
          ok: false,
          reason: 'input_empty',
          sessionId,
        });
        return;
      }
      const targetAliases: Record<string, string> = {
        '': 'coordinator',
        moderator: 'coordinator',
        '*': 'all',
      };
      const normalizedTarget = targetAliases[target.trim()] || target.trim();
      if (
        !['coordinator', 'all'].includes(normalizedTarget) &&
        !found.participants.some((participant) => participant.id === normalizedTarget)
      ) {
        respondControl(callback, {
          ok: false,
          reason: 'target_not_found',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'append_instruction',
        clientSubmitId,
        normalizedTarget,
        instruction,
      );
      publishAgentEvent('discussion.instruction.requested', {
        sessionId,
        command,
      });
      const message: AgentSessionMessage = {
        id: `msg-${found.id}-${found._messages.length + 1}`,
        session_id: found.id,
        version: found._messages.length + 1,
        agent_id: normalizedTarget,
        role: 'user',
        kind: 'instruction',
        status: 'completed',
        content: instruction,
        created_at: nowIso(),
      };
      found._messages.push(message);
      if (normalizedTarget === 'all') {
        found._retryQueue = [
          ...(found._retryQueue || []),
          ...found.participants.map((participant) => ({
            agentId: participant.id,
            commandId: '',
          })),
        ];
      } else if (
        found.participants.some((participant) => participant.id === normalizedTarget)
      ) {
        found._retryQueue = [
          ...(found._retryQueue || []),
          { agentId: normalizedTarget, commandId: '' },
        ];
      }
      bump(found);
      finishMockCommand(found, command.id, 'completed', {
        target: normalizedTarget,
        messageId: message.id,
        messageVersion: message.version,
      });
      publishAgentEvent('discussion.instruction.applied', {
        sessionId,
        commandId: command.id,
        target: normalizedTarget,
        message,
      });
      respondControl(callback, {
        ok: true,
        reason: 'instruction_queued',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    pauseDiscussion(sessionId, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (['pausing', 'paused'].includes(found.status)) {
        respondControl(callback, {
          ok: true,
          reason: 'already_paused',
          sessionId,
        });
        return;
      }
      if (found.status !== 'running' || found.controllable === false) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_active',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'pause',
        clientSubmitId,
      );
      found.status = 'pausing';
      found.updated_at = nowIso();
      publishAgentEvent('discussion.pause.requested', { sessionId, command });
      respondControl(callback, {
        ok: true,
        reason: 'pause_requested',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    resumeDiscussion(sessionId, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (!['pausing', 'paused'].includes(found.status)) {
        respondControl(callback, {
          ok: false,
          reason: 'not_paused',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'resume',
        clientSubmitId,
      );
      commandsFor(found)
        .filter(
          (item) =>
            item.command_type === 'pause' &&
            ['pending', 'processing'].includes(item.status),
        )
        .forEach((item) =>
          finishMockCommand(found, item.id, 'completed', {
            status: 'superseded_by_resume',
          }),
        );
      found.status = 'running';
      found.updated_at = nowIso();
      finishMockCommand(found, command.id, 'completed', { status: 'running' });
      publishAgentEvent('discussion.resume.requested', { sessionId, command });
      publishAgentEvent('discussion.resumed', {
        sessionId,
        status: 'running',
      });
      respondControl(callback, {
        ok: true,
        reason: 'resume_requested',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    retryDiscussionAgent(sessionId, agentId, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (!sessionIsActive(found.status) || found.controllable === false) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_active',
          sessionId,
        });
        return;
      }
      if (!found.participants.some((participant) => participant.id === agentId)) {
        respondControl(callback, {
          ok: false,
          reason: 'agent_not_found',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'retry_agent',
        clientSubmitId,
        agentId,
      );
      found._retryQueue = [
        ...(found._retryQueue || []),
        { agentId, commandId: command.id },
      ];
      publishAgentEvent('discussion.agent.retry_requested', {
        sessionId,
        command,
      });
      respondControl(callback, {
        ok: true,
        reason: 'retry_queued',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    reconvergeDiscussion(sessionId, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (!sessionIsActive(found.status) || found.controllable === false) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_active',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'reconverge',
        clientSubmitId,
      );
      found._reconvergeCommandIds = [
        ...(found._reconvergeCommandIds || []),
        command.id,
      ];
      publishAgentEvent('discussion.reconverge.requested', {
        sessionId,
        command,
      });
      respondControl(callback, {
        ok: true,
        reason: 'reconverge_queued',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    attachHelperToTask(memberId, taskId, callback) {
      const helper = sampleHelpers.find((h) => h.id === memberId);
      if (helper) {
        sampleTasks = sampleTasks.map((task) => {
          if (task.id !== taskId) return task;
          const existing = task.linkedMembers ?? [];
          if (existing.some((m) => m.id === memberId)) return task;
          const linkedMembers = [...existing, { id: helper.id, name: helper.name, tint: helper.tint }];
          return { ...task, linkedMembers, linkedCount: linkedMembers.length };
        });
      }
      callback(snapshotStr());
    },
    addHelper(callback) {
      callback(snapshotStr());
    },
    editHelper(_memberId, callback) {
      callback(snapshotStr());
    },
    removeKnowledge(cardId, callback) {
      mockKnowledge = mockKnowledge.filter((c) => c.id !== cardId);
      callback(snapshotStr());
      publish();
    },
  };
}

export type SessionDeleteResult = {
  ok: boolean;
  error?: string;
  snapshot: Snapshot;
};

export type TaskBridgeClient = {
  native: boolean;
  subscribe(listener: (snapshot: Snapshot) => void): () => void;
  subscribeAgentEvents(listener: (event: AgentEvent) => void): () => void;
  snapshot(): Promise<Snapshot>;
  sessionDetail(sessionId: string): Promise<AgentSessionDetail | null>;
  sessionUpdates(
    sessionId: string,
    afterVersion: number,
    limit?: number,
  ): Promise<AgentSessionUpdates | null>;
  listSessions(
    status?: string,
    kind?: string,
    includeChildren?: boolean,
    limit?: number,
  ): Promise<AgentSessionCard[]>;
  cancelSession(sessionId: string): Promise<SessionCancelResponse>;
  continueSession(
    sessionId: string,
    content: string,
    clientSubmitId: string,
  ): Promise<SessionInputResponse>;
  respondInteraction(
    sessionId: string,
    interactionId: string,
    decision: string,
    content: string,
    clientSubmitId: string,
  ): Promise<InteractionResponse>;
  appendDiscussionInstruction(
    sessionId: string,
    content: string,
    target: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  pauseDiscussion(
    sessionId: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  resumeDiscussion(
    sessionId: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  retryDiscussionAgent(
    sessionId: string,
    agentId: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  reconvergeDiscussion(
    sessionId: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  createTask(title: string, desc: string): Promise<Snapshot>;
  startTask(taskId: string): Promise<Snapshot>;
  stopTask(taskId: string): Promise<Snapshot>;
  removeTask(taskId: string): Promise<Snapshot>;
  deleteSession(sessionId: string): Promise<SessionDeleteResult>;
  attachHelperToTask(memberId: string, taskId: string): Promise<Snapshot>;
  addHelper(): Promise<Snapshot>;
  editHelper(memberId: string): Promise<Snapshot>;
  removeKnowledge(cardId: string): Promise<Snapshot>;
};

function wrapBridge(nativeBridge: NativeBridge, native: boolean): TaskBridgeClient {
  type NativeArgument = string | number | boolean;
  const call = (method: keyof NativeBridge, ...args: NativeArgument[]): Promise<Snapshot> =>
    new Promise((resolve) => {
      const callback = (payload: string) => resolve(parseSnapshot(payload));
      (nativeBridge[method] as (...values: Array<NativeArgument | NativeCallback>) => void)(...args, callback);
    });

  const callJson = <T>(method: keyof NativeBridge, fallback: T, ...args: NativeArgument[]): Promise<T> =>
    new Promise((resolve) => {
      const callback = (payload: string) => resolve(parseJson(payload, fallback));
      (nativeBridge[method] as (...values: Array<NativeArgument | NativeCallback>) => void)(...args, callback);
    });

  const subscribe = (listener: (snapshot: Snapshot) => void): (() => void) => {
    const sig = nativeBridge.snapshotChanged;
    if (!sig) return () => undefined;
    const handler: NativeCallback = (payload) => listener(parseSnapshot(payload));
    sig.connect(handler);
    return () => sig.disconnect?.(handler);
  };

  const subscribeAgentEvents = (
    listener: (event: AgentEvent) => void,
  ): (() => void) => {
    const sig = nativeBridge.agentEvent;
    if (!sig) return () => undefined;
    const handler: NativeCallback = (payload) => {
      const event = parseJson<AgentEvent | null>(payload, null);
      if (event) listener(event);
    };
    sig.connect(handler);
    return () => sig.disconnect?.(handler);
  };

  return {
    native,
    snapshot: () => call('snapshot'),
    subscribe,
    subscribeAgentEvents,
    sessionDetail: (sessionId) =>
      new Promise((resolve) => {
        nativeBridge.sessionDetail(sessionId, (payload) =>
          resolve(parseSessionDetail(payload)),
        );
      }),
    sessionUpdates: (sessionId, afterVersion, limit = 100) =>
      callJson('sessionUpdates', null, sessionId, afterVersion, limit),
    listSessions: (
      status = '',
      kind = '',
      includeChildren = false,
      limit = 50,
    ) =>
      callJson(
        'listSessions',
        [],
        status,
        kind,
        includeChildren,
        limit,
      ),
    cancelSession: (sessionId) =>
      callJson(
        'cancelSession',
        { result: { ok: false, reason: 'invalid_response', sessionId }, snapshot: parseSnapshot('{}') },
        sessionId,
      ),
    continueSession: (sessionId, content, clientSubmitId) =>
      callJson(
        'continueSession',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        content,
        clientSubmitId,
      ),
    respondInteraction: (
      sessionId,
      interactionId,
      decision,
      content,
      clientSubmitId,
    ) =>
      callJson(
        'respondInteraction',
        {
          result: {
            ok: false,
            reason: 'invalid_response',
            sessionId,
            interactionId,
          },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        interactionId,
        decision,
        content,
        clientSubmitId,
      ),
    appendDiscussionInstruction: (
      sessionId,
      content,
      target,
      clientSubmitId,
    ) =>
      callJson(
        'appendDiscussionInstruction',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        content,
        target,
        clientSubmitId,
      ),
    pauseDiscussion: (sessionId, clientSubmitId) =>
      callJson(
        'pauseDiscussion',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        clientSubmitId,
      ),
    resumeDiscussion: (sessionId, clientSubmitId) =>
      callJson(
        'resumeDiscussion',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        clientSubmitId,
      ),
    retryDiscussionAgent: (sessionId, agentId, clientSubmitId) =>
      callJson(
        'retryDiscussionAgent',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        agentId,
        clientSubmitId,
      ),
    reconvergeDiscussion: (sessionId, clientSubmitId) =>
      callJson(
        'reconvergeDiscussion',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        clientSubmitId,
      ),
    createTask: (title, desc) => call('createTask', title, desc),
    startTask: (taskId) => call('startTask', taskId),
    stopTask: (taskId) => call('stopTask', taskId),
    removeTask: (taskId) => call('removeTask', taskId),
    deleteSession: (sessionId) => callJson('deleteSession', { ok: false, error: '未知错误', snapshot: parseSnapshot('{}') }, sessionId),
    attachHelperToTask: (memberId, taskId) => call('attachHelperToTask', memberId, taskId),
    addHelper: () => call('addHelper'),
    editHelper: (memberId) => call('editHelper', memberId),
    removeKnowledge: (cardId) => call('removeKnowledge', cardId),
  };
}

export function connectTaskBridge(): Promise<TaskBridgeClient> {
  return new Promise((resolve) => {
    if (window.qt?.webChannelTransport && window.QWebChannel) {
      new window.QWebChannel(window.qt.webChannelTransport, (channel) => {
        resolve(wrapBridge(channel.objects.taskBridge, true));
      });
      return;
    }
    resolve(wrapBridge(createMockBridge(), false));
  });
}
