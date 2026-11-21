// 会话状态推导层:全部纯函数,从 App.tsx 原样抽出。
// 原则不变:runtime 事件只做即时动画,detail 重拉才是持久真相。

import type {
  AcceptanceState,
  AgentEvent,
  AgentSessionCard,
  AgentSessionDetail,
  AgentSessionMessage,
  AgentTarget,
  Helper,
  Task,
} from '../types';
import type { StagePhase, StageSync } from './stage';

// ── 小工具 ──

export function compact(text: string | undefined, limit: number): string {
  const value = (text || '').replace(/\s+/g, ' ').trim();
  if (value.length <= limit) return value;
  return value.slice(0, Math.max(0, limit - 1)) + '…';
}

export function taskIsRunning(task: Task): boolean {
  return Boolean(task.running || task.status === 'running');
}

export function sessionIsActive(status: string): boolean {
  return ['running', 'pausing', 'paused'].includes(status);
}

export function sessionTone(status: string): 'pending' | 'running' | 'done' | 'error' {
  if (sessionIsActive(status)) return 'running';
  if (status === 'completed') return 'done';
  if (status === 'failed' || status === 'cancelled' || status === 'interrupted') return 'error';
  return 'pending';
}

export function sessionStatusLabel(status: string, kind = ''): string {
  if (status === 'running') {
    if (kind === 'chat') return '回复中';
    if (kind === 'agent' || kind === 'task') return '执行中';
    if (kind === 'delegation') return '协作中';
    if (kind === 'discussion') return '讨论中';
    return '运行中';
  }
  if (status === 'pausing') return '准备暂停';
  if (status === 'paused') return '已暂停';
  if (status === 'completed') return '已完成';
  if (status === 'failed') return '失败';
  if (status === 'cancelled') return '已取消';
  if (status === 'interrupted') return '已中断';
  return status || '未知';
}

// Group persisted runtime kinds into user-facing record categories.
export function sessionCategory(kind: string): string {
  if (kind === 'agent' || kind === 'task') return 'task';
  if (kind === 'discussion' || kind === 'delegation') return 'collaboration';
  return kind;
}

export function sessionKindLabel(kind: string): string {
  const category = sessionCategory(kind);
  if (category === 'chat') return '日常对话';
  if (category === 'task') return '任务';
  if (category === 'collaboration') return '协作记录';
  return kind || '会话';
}

// ── 验收状态（与执行状态分开显示）──

export function acceptanceState(card: Pick<AgentSessionCard, 'status' | 'evaluation'> & { kind?: string }): AcceptanceState {
  if (card.status !== 'completed' || card.kind === 'chat') return '';
  const evaluation = card.evaluation;
  if (!evaluation) return 'pending';
  if (evaluation.stale) return 'stale';
  const status = evaluation.status;
  if (status === 'evaluating' || status === 'accepted' || status === 'rejected' || status === 'blocked') {
    return status;
  }
  return 'pending';
}

export function acceptanceLabel(state: AcceptanceState): string {
  const labels: Record<string, string> = {
    pending: '待验收',
    evaluating: '验收中',
    accepted: '已通过',
    rejected: '未通过',
    blocked: '受阻',
    stale: '待重新验收',
  };
  return labels[state] || '';
}

export function acceptanceTone(state: AcceptanceState): 'pending' | 'running' | 'done' | 'error' | 'review' {
  if (state === 'accepted') return 'done';
  if (state === 'rejected' || state === 'blocked') return 'error';
  if (state === 'evaluating') return 'running';
  if (state === 'pending' || state === 'stale') return 'review';
  return 'pending';
}

export function evaluationActionMessage(reason: string): string {
  const labels: Record<string, string> = {
    artifact_not_found: '关联成果已不存在或不属于当前任务，请重新核对',
    invalid_artifact_links: '成果关联无效，每条条件最多关联 20 项',
    criterion_not_found: '原验收条件已变化，请重新打开验收记录',
    evaluation_started: '已开始验收，请逐条核对后给出结论',
    already_started: '这份产出已经在验收中',
    evaluation_updated: '验收结论已记录',
    evaluation_stale: '这份产出已经更新，旧的验收不再有效，请重新开始验收',
    evaluation_not_started: '还没有开始验收',
    execution_not_completed: '执行还没有完成，暂时不能验收',
    session_not_found: '这场会话已经不存在',
    invalid_evaluation_status: '验收结论无效',
    rework_task_created: '已按验收意见生成返工委托，确认后即可开始',
    session_active: '会话还在运行，先等它结束',
    review_started: '已交给独立评审节点，结论稍后写入验收记录',
    review_in_flight: '这份产出正在自动验收中',
    already_judged_by_user: '你已经给出结论，自动验收不会覆盖；需要时可重新开始验收',
    auto_reviewed: '自动验收已给出结论',
    not_root_session: '只对根会话做自动验收',
    invalid_response: '验收请求没有收到有效响应',
  };
  return labels[reason] || '这次验收操作没有成功，请稍后重试';
}

// Creating Intl formatters per row dominates rendering long histories.
const sessionTimeFormatter = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
});
const clockTimeFormatter = new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit', minute: '2-digit', hour12: false,
});

export function sessionTime(value?: string | null): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return sessionTimeFormatter.format(date);
}

export function clockTime(value?: string | null): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return clockTimeFormatter.format(date);
}

export function friendlySessionError(text?: string | null): string {
  const value = (text || '').trim().toLowerCase();
  if (!value) return '本轮没有正常完成，执行记录已保留，可以在此会话重试。';
  if (value.includes('tool_context_limit:')) return '下一次模型请求超出上下文预算，已保存工具执行记录。点击继续，沿用已有进度。';
  if (value.includes('tool_round_limit:')) return '本轮工具请求已达到上限，已保留读取记录。点击继续执行，处理剩余部分。';
  if (value.includes('question_timeout:')) return '等待回答超时，本轮已经停止。你可以在原对话补充要求后继续。';
  if (value.includes('工具指令写进了正文') || value.includes('工具调用兼容性')) {
    return '模型未能生成有效答复，执行记录已保留。可以在此会话重试，或检查模型的工具调用兼容性。';
  }
  if (value.includes('context_length') || value.includes('context window') || value.includes('maximum context') || value.includes('上下文过长')) {
    return '本轮内容超过模型上下文容量，执行记录已保留。可以缩小读取范围或切换更大上下文的模型后重试。';
  }
  if (
    value.includes('no model') ||
    value.includes('model config') ||
    value.includes('provider') ||
    value.includes('没有可用的模型') ||
    value.includes('未配置')
  ) {
    return '还没有可用的模型配置，请先在模型设置中完成配置。';
  }
  if (value.includes('runtime') || value.includes('运行环境')) {
    return 'Agent 运行环境当前不可用，请检查运行目标后重试。';
  }
  if (
    value.includes('timeout') ||
    value.includes('timed out') ||
    value.includes('超时')
  ) {
    return '模型响应超时，可以稍后重试或换一个模型。';
  }
  if (
    value.includes('connection') ||
    value.includes('refused') ||
    value.includes('network') ||
    value.includes('连接失败')
  ) {
    return '暂时无法连接模型服务，请检查服务是否正在运行。';
  }
  if (value.includes('disabled') || value.includes('已停用')) {
    return '对应的 Agent 当前已停用，请启用后重新发起。';
  }
  return '本轮处理已中断，执行记录已保留，可以在此会话重试。';
}

export function messageSpeaker(message: AgentSessionMessage, detail: AgentSessionDetail): string {
  if (message.kind === 'summary') return '主桌宠交付';
  if (message.role === 'moderator') return '主桌宠';
  if (message.role === 'system') return '系统';
  const participant = detail.participants.find((item) => item.id === message.agent_id);
  return participant?.name || message.agent_id || '帮手';
}

export function hashString(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return h;
}

// 稳定的形象序号:按 helper 在名单里的位置分配,保证同一 helper 每次同一形象。
export function charIndexFor(id: string, helpers: Helper[]): number {
  const idx = helpers.findIndex((h) => h.id === id);
  return idx >= 0 ? idx : Math.abs(hashString(id)) % 6;
}

export function clientSubmitId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `desktop-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function sessionActionMessage(reason: string): string {
  const labels: Record<string, string> = {
    retry_started: '已在原会话继续处理，之前的执行记录已保留',
    retry_turn_changed: '会话已有新的回合，请刷新后重试',
    retry_not_needed: '本轮已完成，可直接发送后续要求',
    accepted: '已收到补充要求，正在继续处理',
    instruction_queued: '已收到消息，等待当前步骤结束后处理',
    invalid_attachments: '图片已丢失、损坏或引用无效，请重新粘贴后发送',
    attachments_unsupported: '这类历史记录暂不支持图片，请新建对话发送',
    session_busy: '上一轮仍在处理中，请稍后补充要求',
    unsupported_session_type: '这类记录不支持原地继续，请创建后续任务',
    session_not_found: '这场会话已经不存在',
    input_empty: '先写下要追加的要求',
    target_not_found: '对应的 Agent 已不存在',
    target_disabled: '对应的 Agent 当前已停用',
    runtime_unavailable: '对应的运行环境当前不可用',
    runtime_launch_failed: 'Agent 启动失败，可检查模型设置后重试',
  };
  return labels[reason] || '这次操作没有成功，请稍后重试';
}

export function discussionControlMessage(reason: string): string {
  const labels: Record<string, string> = {
    instruction_queued: '已收到新要求，等待当前步骤结束后应用',
    accepted: '已收到消息，正在继续处理',
    invalid_attachments: '图片已丢失、损坏或引用无效，请重新粘贴后发送',
    attachments_unsupported: '这类历史记录暂不支持图片，请新建对话发送',
    pause_requested: '已请求暂停，等待当前步骤结束',
    already_paused: '已暂停或正在准备暂停',
    resume_requested: '已收到继续指令',
    retry_queued: '已安排指定 Agent 补充一轮',
    reconverge_queued: '主桌宠将在安全检查点重新整理交付',
    session_not_active: '任务已结束，新要求未接收，请在输入区继续提问',
    not_paused: '当前任务没有暂停',
    target_not_found: '指定的参与 Agent 已不存在',
    agent_not_found: '指定的参与 Agent 已不存在',
    input_empty: '先写下要追加的要求',
    controller_unavailable: '当前任务控制暂时不可用',
    unsupported_session_type: '这类会话不支持执行中控制',
    unsupported_command: '当前任务不支持这项操作',
    invalid_response: '控制请求没有收到有效响应',
  };
  return labels[reason] || '这次操作没有成功，请稍后重试';
}

// ── 运行时事件 → 流式状态 ──

export type LiveRun = {
  sessionId: string;
  turnId: string;
  targetId: string;
  parentSessionId: string;
  rootSessionId: string;
  status: string;
  thinking: boolean;
  text: string;
  interactionText: string;
  interactionId: string;
  interactionTitle: string;
  interactionRisk: string;
  interactionAction: Record<string, unknown>;
  // The waiting confirmation as received (message with notes, action label),
  // for a card that shows it in full; null when nothing is waiting.
  interaction?: Record<string, unknown> | null;
  toolText: string;
  // Decision 0018: the fallback model answering this turn, '' when the default does.
  fallbackTo?: string;
  messageId: string;
  revision: number;
};

export type LiveRuns = {
  bySession: Record<string, LiveRun>;
  revision: number;
};

export const emptyLiveRuns: LiveRuns = { bySession: {}, revision: 0 };

function eventText(payload: Record<string, unknown>, key: string): string {
  const value = payload[key];
  return typeof value === 'string' ? value : '';
}

function pendingInteraction(
  payload: Record<string, unknown>,
): Record<string, unknown> | null {
  const interaction = payload.interaction;
  if (!interaction || typeof interaction !== 'object') return null;
  const record = interaction as Record<string, unknown>;
  return record.type === 'confirmation' || record.type === 'question' ? record : null;
}

export function interactionText(payload: Record<string, unknown>): string {
  const interaction = payload.interaction;
  if (typeof interaction === 'string') return interaction;
  if (!interaction || typeof interaction !== 'object') return '等待你的确认';
  const record = interaction as Record<string, unknown>;
  for (const key of ['message', 'prompt', 'title', 'reason', 'type']) {
    const value = record[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '等待你的确认';
}

// 工具调用名 → 友好中文短语，落到「🔧 正在调用 xx」气泡
const TOOL_LABELS: Record<string, string> = {
  get_screen_summary: '看屏幕',
  get_code_context: '看最近改动',
  search_workspace: '搜索工作区',
  read_file: '读取文件',
  list_files: '列出文件',
  search_knowledge: '查本地知识',
  ask_user: '澄清要求',
  run_shell: '运行命令',
  run_command: '沙箱命令',
  write_file: '写入文件',
  edit_file: '修改文件',
};

// tool_call 事件是「进行中的动作」而非「等待你确认」。返回 running 提示串；
// 非工具事件返回 null，交回原有确认流程。
export function toolCallText(payload: Record<string, unknown>): string | null {
  const interaction = payload.interaction;
  if (!interaction || typeof interaction !== 'object') return null;
  const record = interaction as Record<string, unknown>;
  if (record.type !== 'tool_call') return null;
  const name = typeof record.name === 'string' ? record.name : '';
  const status = typeof record.status === 'string' ? record.status : 'running';
  if (status === 'done' || status === 'error') return '';
  const label = TOOL_LABELS[name] || name || '工具';
  return `正在${label}…`;
}

export function runtimeEventReducer(state: LiveRuns, event: AgentEvent): LiveRuns {
  if (!event.type.startsWith('agent.runtime.')) return state;
  const payload = event.payload || {};
  const sessionId = eventText(payload, 'sessionId');
  if (!sessionId) return state;

  const previous = state.bySession[sessionId];
  const turnId = eventText(payload, 'turnId') || previous?.turnId || '';
  const sameRuntime = Boolean(
    previous && (!turnId || !previous.turnId || previous.turnId === turnId),
  );
  const prior = sameRuntime ? previous : undefined;
  const revision = state.revision + 1;
  const base: LiveRun = {
    sessionId,
    turnId,
    targetId: eventText(payload, 'targetId') || prior?.targetId || '',
    parentSessionId:
      eventText(payload, 'parentSessionId') || prior?.parentSessionId || '',
    rootSessionId: eventText(payload, 'rootSessionId') || prior?.rootSessionId || '',
    status: prior?.status || 'running',
    thinking: prior?.thinking ?? true,
    text: prior?.text || '',
    interactionText: prior?.interactionText || '',
    interactionId: prior?.interactionId || '',
    interactionTitle: prior?.interactionTitle || '',
    interactionRisk: prior?.interactionRisk || '',
    interactionAction: prior?.interactionAction || {},
    interaction: prior?.interaction || null,
    toolText: prior?.toolText || '',
    fallbackTo: prior?.fallbackTo || '',
    messageId: `runtime:${sessionId}:${turnId || sessionId}`,
    revision,
  };

  if (event.type === 'agent.runtime.started') {
    base.status = 'running';
    base.thinking = true;
    base.text = '';
    base.interactionText = '';
    base.interactionId = '';
    base.interactionTitle = '';
    base.interactionRisk = '';
    base.interactionAction = {};
    base.interaction = null;
    base.toolText = '';
    base.fallbackTo = '';
  } else if (event.type === 'agent.runtime.delta') {
    const chunk = eventText(payload, 'text');
    if (!chunk) return state;
    base.status = 'running';
    base.thinking = false;
    base.text = `${prior?.text || ''}${chunk}`;
    base.interactionText = '';
    base.interactionId = '';
    base.interactionTitle = '';
    base.interactionRisk = '';
    base.interactionAction = {};
    base.interaction = null;
    base.toolText = '';
  } else if (event.type === 'agent.runtime.interaction') {
    const kind = (payload.interaction as Record<string, unknown> | undefined)?.type;
    if (kind === 'response_reset') {
      base.text = '';
      base.thinking = true;
      base.toolText = '';
      return { bySession: { ...state.bySession, [sessionId]: base }, revision };
    }
    if (kind === 'model_fallback') {
      const to = (payload.interaction as Record<string, unknown>).to;
      base.fallbackTo = typeof to === 'string' ? to : '';
      return { bySession: { ...state.bySession, [sessionId]: base }, revision };
    }
    // tool_call 是进行中的动作，走独立的 toolText 提示；不冻结为「等待确认」
    const tool = toolCallText(payload);
    if (tool !== null) {
      base.status = 'running';
      base.thinking = false;
      base.toolText = tool;
    } else {
      const interaction = pendingInteraction(payload);
      if (!interaction) return state;
      const status = String(interaction.status || '').toLowerCase();
      const interactionId = String(interaction.interactionId || '');
      if (status === 'waiting') {
        base.status = 'waiting';
        base.thinking = false;
        base.interactionText = interactionText(payload);
        base.interactionId = interactionId;
        base.interactionTitle = String(interaction.title || (interaction.type === 'question' ? '桌宠有个问题' : '需要你的确认'));
        base.interactionRisk = String(interaction.risk || 'medium');
        base.interactionAction =
          interaction.action && typeof interaction.action === 'object'
            ? (interaction.action as Record<string, unknown>)
            : {};
        base.interaction = { ...interaction };
        base.toolText = '';
      } else if (prior?.interactionId === interactionId) {
        base.status = 'running';
        base.thinking = true;
        base.interactionText = '';
        base.interactionId = '';
        base.interactionTitle = '';
        base.interactionRisk = '';
        base.interactionAction = {};
        base.interaction = null;
        base.toolText = '';
      } else {
        return state;
      }
    }
  } else if (event.type === 'agent.runtime.error') {
    base.status = 'failed';
    base.thinking = false;
    base.toolText = '';
  } else if (event.type === 'agent.runtime.finished') {
    base.status = eventText(payload, 'status') || 'completed';
    base.thinking = false;
    base.interactionText = '';
    base.interactionId = '';
    base.interactionTitle = '';
    base.interactionRisk = '';
    base.interactionAction = {};
    base.interaction = null;
    base.toolText = '';
  } else {
    return state;
  }

  return {
    bySession: { ...state.bySession, [sessionId]: base },
    revision,
  };
}

// ── 会话树成员索引(deriveStage 与 buildChatItems 共用) ──

export function memberIdForTarget(
  targetId: string,
  targetById: Map<string, AgentTarget>,
  participantIds: Set<string>,
): string | null {
  if (!targetId) return null;
  const mapped = targetById.get(targetId)?.memberId;
  if (mapped) return mapped;
  return participantIds.has(targetId) ? targetId : null;
}

export type SessionMemberIndex = {
  rootSessionId: string;
  sessionById: Map<string, AgentSessionDetail['session']>;
  targetById: Map<string, AgentTarget>;
  participantIds: Set<string>;
  memberForSession: (sessionId: string) => string | null;
};

export function buildSessionMemberIndex(
  detail: AgentSessionDetail,
  card: AgentSessionCard,
  agentTargets: AgentTarget[],
): SessionMemberIndex {
  const participantIds = new Set([
    ...card.participants.map((item) => item.id),
    ...detail.participants.map((item) => item.id),
  ]);
  const targetById = new Map(agentTargets.map((target) => [target.id, target]));
  const rootSessionId =
    detail.session.root_session_id || card.root_session_id || card.id;

  // Prefer the complete collaboration tree; fall back to direct children for old bridges.
  const relatedWithoutCurrent = (detail.relatedSessions || []).filter(
    (session) => session.id !== detail.session.id,
  );
  const relatedSessions = relatedWithoutCurrent.length
    ? relatedWithoutCurrent
    : detail.children || [];
  const sessionById = new Map(
    [detail.session, ...relatedSessions, ...(detail.children || [])].map((session) => [
      session.id,
      session,
    ]),
  );

  const memberForSession = (sessionId: string): string | null => {
    const session = sessionById.get(sessionId);
    if (!session) return null;
    const direct = memberIdForTarget(
      session.agent_target_id,
      targetById,
      participantIds,
    );
    if (direct) return direct;
    const handoff = detail.handoffs.find(
      (item) => item.target_session_id === sessionId,
    );
    return memberIdForTarget(
      handoff?.target_id || '',
      targetById,
      participantIds,
    );
  };

  return { rootSessionId, sessionById, targetById, participantIds, memberForSession };
}

// ── 从会话详情推导舞台状态(核心,逻辑原样保留) ──

export function deriveStage(
  detail: AgentSessionDetail | null,
  card: AgentSessionCard | null,
  agentTargets: AgentTarget[],
  liveRuns: LiveRuns,
): StageSync {
  const idle: StageSync = {
    phase: 'idle',
    round: 0,
    maxRound: 0,
    moderatorReason: null,
    activeSpeakerId: null,
    activeThinking: false,
    speakerMessageId: null,
    speakerText: '',
    spokenIds: [],
    summaryReady: false,
    agentStates: {},
    handoffs: [],
    resources: [],
  };
  if (!detail || !card || detail.session.id !== card.id) return idle;

  const status = card.status;
  const messages = [...detail.messages].sort((a, b) => a.version - b.version);
  const speakerMsgs = messages.filter((m) => m.kind === 'speaker');
  const summaryMsg = [...messages].reverse().find((m) => m.kind === 'summary') || null;
  const lastMsg = messages[messages.length - 1] || null;
  const runningTurn = detail.turns.find((t) => t.status === 'running') || null;

  const spokenIds = Array.from(new Set(speakerMsgs.map((m) => m.agent_id || '').filter(Boolean)));

  const index = buildSessionMemberIndex(detail, card, agentTargets);
  const { rootSessionId, sessionById, targetById, participantIds, memberForSession } = index;

  const agentSessions = Array.from(sessionById.values()).filter(
    (session) =>
      session.id !== rootSessionId || Boolean(session.agent_target_id),
  );

  const normalizeAgentStatus = (
    value: string,
  ): StageSync['agentStates'][string]['status'] => {
    if (value === 'running') return 'running';
    if (value === 'waiting') return 'waiting';
    if (value === 'completed') return 'completed';
    if (value === 'failed') return 'failed';
    if (value === 'cancelled') return 'cancelled';
    return 'idle';
  };

  const selectedSessionByMember = new Map<string, (typeof agentSessions)[number]>();
  for (const session of agentSessions) {
    const memberId = memberForSession(session.id);
    if (!memberId) continue;
    const previous = selectedSessionByMember.get(memberId);
    const isActive = session.status === 'running';
    const previousActive = previous?.status === 'running';
    if (
      !previous ||
      (isActive && !previousActive) ||
      (isActive === previousActive && session.updated_at >= previous.updated_at)
    ) {
      selectedSessionByMember.set(memberId, session);
    }
  }

  const agentStates: StageSync['agentStates'] = {};
  for (const [memberId, session] of selectedSessionByMember) {
    agentStates[memberId] = {
      status: normalizeAgentStatus(session.status),
      childSessionId: session.id,
      targetId: session.agent_target_id || undefined,
    };
  }

  const liveWithMember = Object.values(liveRuns.bySession)
    .filter(
      (run) =>
        (sessionById.has(run.sessionId) ||
          run.rootSessionId === rootSessionId ||
          (Boolean(run.parentSessionId) && sessionById.has(run.parentSessionId))),
    )
    .map((run) => ({
      run,
      memberId:
        memberIdForTarget(run.targetId, targetById, participantIds) ||
        memberForSession(run.sessionId),
    }))
    .filter(
      (item): item is { run: LiveRun; memberId: string } => Boolean(item.memberId),
    )
    .filter(({ run, memberId }) => {
      const persisted = sessionById.get(run.sessionId);
      if (
        persisted &&
        persisted.status !== 'running' &&
        (run.status === 'running' || run.status === 'waiting')
      ) {
        return false;
      }
      const selected = selectedSessionByMember.get(memberId);
      return !(
        selected?.status === 'running' && selected.id !== run.sessionId
      );
    })
    .sort((a, b) => a.run.revision - b.run.revision);

  // Runtime events only provide animation immediacy; detail reloads settle durable truth.
  for (const { run, memberId } of liveWithMember) {
    agentStates[memberId] = {
      status: normalizeAgentStatus(run.status),
      childSessionId: run.sessionId,
      targetId: run.targetId || undefined,
    };
  }

  const mappedHandoffs: StageSync['handoffs'] = detail.handoffs.map((handoff) => {
    const sourceMemberId =
      handoff.source_session_id === rootSessionId
        ? null
        : memberForSession(handoff.source_session_id);
    const targetMemberId =
      memberIdForTarget(handoff.target_id, targetById, participantIds) ||
      memberForSession(handoff.target_session_id || '');
    return {
      id: handoff.id,
      sourceMemberId,
      targetMemberId,
      status: handoff.status,
    };
  });
  const stageData = {
    agentStates,
    handoffs: mappedHandoffs,
    resources: detail.resources || [],
  };

  if (status === 'paused') {
    return {
      phase: 'paused',
      round: speakerMsgs.length,
      maxRound: 0,
      moderatorReason: '已暂停，等待继续',
      activeSpeakerId: null,
      activeThinking: false,
      speakerMessageId: null,
      speakerText: '',
      spokenIds,
      summaryReady: Boolean(summaryMsg),
      ...stageData,
    };
  }

  // 历史会话:静态终局
  if (!sessionIsActive(status)) {
    return {
      phase: status === 'completed' ? 'done' : 'failed',
      round: speakerMsgs.length,
      maxRound: 0,
      moderatorReason: null,
      activeSpeakerId: null,
      activeThinking: false,
      speakerMessageId: null,
      speakerText: '',
      spokenIds,
      summaryReady: Boolean(summaryMsg),
      ...stageData,
    };
  }

  const activePhase = (phase: StagePhase): StagePhase =>
    status === 'pausing' ? 'pausing' : phase;
  const activeModeratorReason = (reason: string | null): string | null =>
    status === 'pausing' ? '等待当前步骤结束后暂停…' : reason;

  const activeLive = [...liveWithMember]
    .reverse()
    .find(({ run }) => run.status === 'running' || run.status === 'waiting');
  if (activeLive) {
    const streamText = activeLive.run.status === 'running' ? activeLive.run.text : '';
    const modReason =
      activeLive.run.interactionText ||
      (lastMsg && lastMsg.kind === 'moderator' ? lastMsg.content : null);
    return {
      phase: activePhase('speaking'),
      round: speakerMsgs.length + (streamText ? 1 : 0),
      maxRound: 0,
      moderatorReason: activeModeratorReason(modReason),
      activeSpeakerId: activeLive.memberId,
      activeThinking:
        activeLive.run.status === 'waiting' ||
        activeLive.run.thinking ||
        !streamText,
      speakerMessageId: streamText ? activeLive.run.messageId : null,
      speakerText: streamText,
      spokenIds: spokenIds.filter((id) => id !== activeLive.memberId),
      summaryReady: false,
      ...stageData,
    };
  }

  const persistentActive = [...agentSessions]
    .filter((session) => session.status === 'running')
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
    .map((session) => ({ session, memberId: memberForSession(session.id) }))
    .find(
      (item): item is {
        session: (typeof agentSessions)[number];
        memberId: string;
      } => Boolean(item.memberId),
    );
  if (persistentActive) {
    const modReason =
      lastMsg && lastMsg.kind === 'moderator' ? lastMsg.content : null;
    return {
      phase: activePhase('speaking'),
      round: speakerMsgs.length + 1,
      maxRound: 0,
      moderatorReason: activeModeratorReason(modReason),
      activeSpeakerId: persistentActive.memberId,
      activeThinking: true,
      speakerMessageId: null,
      speakerText: '',
      spokenIds: spokenIds.filter((id) => id !== persistentActive.memberId),
      summaryReady: false,
      ...stageData,
    };
  }

  if (runningTurn && runningTurn.agent_id) {
    const modReason =
      lastMsg && lastMsg.kind === 'moderator' ? lastMsg.content : null;
    return {
      phase: activePhase('speaking'),
      round: speakerMsgs.length + 1,
      maxRound: 0,
      moderatorReason: activeModeratorReason(modReason),
      activeSpeakerId: runningTurn.agent_id,
      activeThinking: true,
      speakerMessageId: null,
      speakerText: '',
      spokenIds: spokenIds.filter((id) => id !== runningTurn.agent_id),
      summaryReady: false,
      ...stageData,
    };
  }

  // 2) 最新消息是发言 → 该帮手「发言中」(打字机演出时长)
  if (lastMsg && lastMsg.kind === 'speaker' && lastMsg.agent_id) {
    return {
      phase: activePhase('speaking'),
      round: speakerMsgs.length,
      maxRound: 0,
      moderatorReason: activeModeratorReason(null),
      activeSpeakerId: lastMsg.agent_id,
      activeThinking: false,
      speakerMessageId: lastMsg.id,
      speakerText: lastMsg.content || '',
      spokenIds: spokenIds.filter((id) => id !== lastMsg.agent_id),
      summaryReady: false,
      ...stageData,
    };
  }

  // 3) 最新消息是主桌宠的调度决策 → 等待下一位能力帮手处理。
  if (lastMsg && lastMsg.kind === 'moderator') {
    return {
      phase: activePhase('moderating'),
      round: speakerMsgs.length,
      maxRound: 0,
      moderatorReason: activeModeratorReason(lastMsg.content),
      activeSpeakerId: null,
      activeThinking: false,
      speakerMessageId: null,
      speakerText: '',
      spokenIds,
      summaryReady: false,
      ...stageData,
    };
  }

  // 4) 刚开场,还没有任何消息
  return {
    phase: activePhase('warmup'),
    round: 0,
    maxRound: 0,
    moderatorReason: activeModeratorReason('快速首轮:帮手依次各处理一轮'),
    activeSpeakerId: null,
    activeThinking: false,
    speakerMessageId: null,
    speakerText: '',
    spokenIds,
    summaryReady: false,
    ...stageData,
  };
}
