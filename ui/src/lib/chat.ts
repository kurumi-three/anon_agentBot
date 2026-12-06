// 消息流构建：detail（持久真相）+ liveRuns（流式即时）→ 协作记录。
// 纯函数,配 vitest 单测。

import type {
  AgentSessionCard,
  DurationEstimate,
  AttachmentRefJson,
  AgentSessionDetail,
  AgentTarget,
  Helper,
} from '../types';
import {
  buildSessionMemberIndex,
  compact,
  friendlySessionError,
  memberIdForTarget,
  sessionStatusLabel,
  sessionTone,
  type LiveRun,
  type LiveRuns,
} from './derive';
import { parseSummary, type SummarySection } from './parse';

// Keep the legacy vocabulary in sync with personai/desktop/emotion.py.
const emotionTags = ['开心', '生气', '喜欢', '害羞', '难过', '惊讶', '无奈', '得意', '疲惫', '调皮', '平静']
  .flatMap((word) => [`[${word}]`, `【${word}】`]);

function assistantMessageText(text: string, streaming = false): string {
  const head = text.trimStart();
  if (streaming && emotionTags.some((tag) => tag.startsWith(head.trimEnd()))) return '';
  const tag = emotionTags.find((value) => head.startsWith(value));
  // A Markdown link/reference or ordinary bracketed text is still content.
  if (!tag || /^\s*[(\[:]/.test(head.slice(tag.length))) return text;
  return head.slice(tag.length).trimStart();
}

export type ChatMemberItem = {
  type: 'member';
  id: string;
  agentId: string;
  name: string;
  tint: string;
  text: string;
  time: string;
  streaming: boolean;
  thinking: boolean;
  failed: boolean;
  toolText: string;
  internal: boolean;
  turnId?: string;
  // A live reply: when its turn started, and what it is doing right now
  // ("思考中", "正在运行命令…", "等待你确认"), shown above the text.
  startedAt?: string;
  activity?: string;
  durationEstimate?: DurationEstimate;
};

export type ChatActivityItem = {
  type: 'activity';
  id: string;
  activityKind: 'subtask' | 'handoff' | 'command' | 'resource';
  title: string;
  detail: string;
  status: string;
  statusLabel: string;
  tone: 'pending' | 'running' | 'done' | 'error';
  time: string;
  uri?: string;
};

export type ChatItem =
  | { type: 'time'; id: string; label: string }
  | ChatMemberItem
  | { type: 'mine'; id: string; text: string; time: string; sessionId?: string; attachments?: AttachmentRefJson[]; turnId?: string }
  | { type: 'system'; id: string; text: string; time: string }
  | ChatActivityItem
  | { type: 'summary'; id: string; sections: SummarySection[]; raw: string; time: string; turnId?: string }
  | { type: 'error'; id: string; text: string; time: string; turnId?: string; raw?: string; budget?: boolean };

const TIME_GAP_MS = 5 * 60 * 1000;

const FALLBACK_TINTS = ['#8db8ff', '#e7a9c4', '#79c99e', '#e7bd70', '#9b8cff', '#7fc7d9'];

function fallbackTint(id: string): string {
  let h = 0;
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) | 0;
  return FALLBACK_TINTS[Math.abs(h) % FALLBACK_TINTS.length];
}

const timeFormatter = new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit', minute: '2-digit', hour12: false,
});
const dayFormatter = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit', day: '2-digit',
});

function timeLabel(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const now = new Date();
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  const hm = timeFormatter.format(date);
  if (sameDay) return hm;
  const md = dayFormatter.format(date);
  return `${md} ${hm}`;
}

function activityTone(status: string): ChatActivityItem['tone'] {
  if (status === 'running' || status === 'processing') return 'running';
  if (status === 'completed') return 'done';
  if (status === 'failed' || status === 'cancelled') return 'error';
  return sessionTone(status);
}

function activityStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    pending: '等待应用',
    processing: '处理中',
    running: '进行中',
    completed: '已完成',
    failed: '失败',
    cancelled: '已取消',
  };
  return labels[status] || sessionStatusLabel(status);
}

export function buildChatItems(args: {
  detail: AgentSessionDetail | null;
  card: AgentSessionCard | null;
  liveRuns: LiveRuns;
  agentTargets: AgentTarget[];
  helpers: Helper[];
}): ChatItem[] {
  const { detail, card, liveRuns, agentTargets, helpers } = args;
  if (!detail || !card || detail.session.id !== card.id) return [];

  const index = buildSessionMemberIndex(detail, card, agentTargets);
  const { rootSessionId, sessionById, targetById, participantIds, memberForSession } = index;

  const participantName = (agentId: string): string => {
    const participant =
      detail.participants.find((p) => p.id === agentId) ||
      card.participants.find((p) => p.id === agentId);
    if (participant?.name) return participant.name;
    const helper = helpers.find((h) => h.id === agentId);
    return helper?.name || agentId || '帮手';
  };
  const participantTint = (agentId: string): string => {
    const helper = helpers.find((h) => h.id === agentId);
    if (helper?.tint) return helper.tint;
    const target = agentTargets.find((t) => t.memberId === agentId);
    if (target?.tint) return target.tint;
    return fallbackTint(agentId);
  };

  const singleAgent = ['agent', 'task', 'chat'].includes(card.kind);
  const messages = [...detail.messages].sort((a, b) => a.version - b.version);
  type DurableItem = Exclude<ChatItem, { type: 'time' }>;
  const durableItems: DurableItem[] = [];
  const items: ChatItem[] = [];
  let lastStamp: number | null = null;

  const pushTimeIfNeeded = (iso: string, key: string) => {
    const stamp = new Date(iso).getTime();
    if (Number.isNaN(stamp)) return;
    if (lastStamp === null || stamp - lastStamp > TIME_GAP_MS) {
      items.push({ type: 'time', id: `time:${key}`, label: timeLabel(iso) });
    }
    lastStamp = stamp;
  };

  for (const m of messages) {
    const raw = m.content || '';
    const content = m.role === 'assistant' && m.kind !== 'instruction' && m.kind !== 'error'
      ? assistantMessageText(raw) : raw;
    if (m.kind === 'summary') {
      durableItems.push({
        type: 'summary',
        id: m.id,
        ...(m.turn_id ? { turnId: m.turn_id } : {}),
        sections: parseSummary(content),
        raw: content,
        time: m.created_at,
      });
    } else if (m.kind === 'error') {
      durableItems.push({
        type: 'error',
        id: m.id,
        turnId: m.turn_id || '',
        raw: content.slice(0, 1600),
        budget: ['tool_round_limit:', 'tool_context_limit:', 'tool_no_progress:'].some(prefix => content.startsWith(prefix)),
        text: friendlySessionError(content),
        time: m.created_at,
      });
    } else if (m.kind === 'instruction' || m.role === 'user') {
      durableItems.push({ type: 'mine', id: m.id, text: content, time: m.created_at,
        ...(m.kind === 'prompt' && m.turn_id ? { turnId: m.turn_id } : {}),
        ...(m.attachments?.length ? { sessionId: m.session_id, attachments: m.attachments } : {}) });
    } else if (m.kind === 'speaker' && m.agent_id) {
      durableItems.push({
        ...(m.turn_id ? { turnId: m.turn_id } : {}),
        type: 'member',
        id: m.id,
        agentId: m.agent_id,
        name: participantName(m.agent_id),
        tint: participantTint(m.agent_id),
        text: content,
        time: m.created_at,
        streaming: false,
        thinking: false,
        failed: m.status === 'failed',
        toolText: '',
        internal: !singleAgent || m.session_id !== detail.session.id,
      });
    } else if (m.kind === 'moderator' || m.role === 'moderator' || m.role === 'system') {
      durableItems.push({ type: 'system', id: m.id, text: content, time: m.created_at });
    } else if (m.agent_id) {
      durableItems.push({
        type: 'member',
        id: m.id,
        agentId: m.agent_id,
        name: participantName(m.agent_id),
        tint: participantTint(m.agent_id),
        text: content,
        time: m.created_at,
        streaming: false,
        thinking: false,
        failed: m.status === 'failed',
        toolText: '',
        internal: !singleAgent || m.session_id !== detail.session.id,
        ...(m.turn_id && m.kind === 'response' ? { turnId: m.turn_id } : {}),
      });
    } else if (content) {
      durableItems.push({ type: 'system', id: m.id, text: content, time: m.created_at });
    }
  }

  const activity = (
    item: Omit<ChatActivityItem, 'type' | 'tone' | 'statusLabel'>,
  ): void => {
    durableItems.push({
      ...item,
      type: 'activity',
      tone: activityTone(item.status),
      statusLabel: item.activityKind === 'command' && item.status === 'completed'
        ? '已应用' : item.activityKind === 'command' && item.status === 'pending'
          ? '已收到，等待处理' : activityStatusLabel(item.status),
    });
  };

  const handoffChildren = new Set(
    detail.handoffs.map((item) => item.target_session_id || '').filter(Boolean),
  );
  const related = (detail.relatedSessions || []).filter(
    (session) => session.id !== detail.session.id,
  );
  const subtaskSessions = related.length ? related : detail.children || [];
  const seenSubtasks = new Set<string>();
  for (const session of subtaskSessions) {
    if (
      session.id === rootSessionId ||
      seenSubtasks.has(session.id) ||
      handoffChildren.has(session.id) ||
      session.handoff_id
    ) {
      continue;
    }
    seenSubtasks.add(session.id);
    const memberId = memberForSession(session.id) || '';
    activity({
      id: `subtask:${session.id}`,
      activityKind: 'subtask',
      title: `${participantName(memberId)} 接到子任务`,
      detail: compact(session.title || session.topic || '未命名子任务', 120),
      status: session.status,
      time: session.created_at,
    });
  }

  for (const handoff of detail.handoffs) {
    const sourceMemberId =
      handoff.source_session_id === rootSessionId
        ? ''
        : memberForSession(handoff.source_session_id) || '';
    const targetMemberId =
      memberIdForTarget(handoff.target_id, targetById, participantIds) ||
      memberForSession(handoff.target_session_id || '') ||
      '';
    activity({
      id: `handoff:${handoff.id}`,
      activityKind: 'handoff',
      title: `${sourceMemberId ? participantName(sourceMemberId) : '主桌宠'} 交接给 ${participantName(targetMemberId)}`,
      detail:
        handoff.status === 'failed'
          ? friendlySessionError(handoff.error)
          : compact(handoff.instruction || '继续处理当前协作任务', 160),
      status: handoff.status,
      time: handoff.created_at,
    });
  }

  const commandLabels: Record<string, string> = {
    append_instruction: '追加要求',
    pause: '请求暂停',
    resume: '请求继续',
    retry_agent: '安排 Agent 补充一轮',
    reconverge: '请求重新整理交付',
  };
  const messageIds = new Set(messages.map((message) => message.id));
  for (const command of detail.commands) {
    if (
      command.command_type === 'append_instruction' &&
      !['agent', 'task', 'chat'].includes(card.kind) &&
      command.status === 'completed' &&
      typeof command.result?.messageId === 'string' &&
      messageIds.has(command.result.messageId)
    ) {
      continue;
    }
    activity({
      id: `command:${command.id}`,
      activityKind: 'command',
      title: commandLabels[command.command_type] || '任务控制指令',
      detail:
        command.status === 'failed'
          ? friendlySessionError(command.error)
          : compact(command.content || '已交给桌宠处理', 160),
      status: command.status,
      time: command.created_at,
    });
  }

  for (const resource of detail.resources) {
    const ownerMemberId = memberForSession(resource.owner_session_id) || '';
    activity({
      id: `resource:${resource.id}`,
      activityKind: 'resource',
      title: `${ownerMemberId ? participantName(ownerMemberId) : '主桌宠'} 共享了产物`,
      detail: compact(resource.label || resource.uri || '未命名资源', 160),
      status: 'completed',
      time: resource.created_at,
      uri: resource.uri,
    });
  }

  const activityPriority: Record<string, number> = {
    command: 0,
    handoff: 1,
    resource: 2,
    subtask: 3,
  };
  durableItems
    .map((item, index) => ({ item, index }))
    .sort((a, b) => {
      const aStamp = new Date(a.item.time).getTime();
      const bStamp = new Date(b.item.time).getTime();
      const safeA = Number.isNaN(aStamp) ? Number.MAX_SAFE_INTEGER : aStamp;
      const safeB = Number.isNaN(bStamp) ? Number.MAX_SAFE_INTEGER : bStamp;
      if (safeA !== safeB) return safeA - safeB;
      const aPriority =
        a.item.type === 'activity' ? activityPriority[a.item.activityKind] : 4;
      const bPriority =
        b.item.type === 'activity' ? activityPriority[b.item.activityKind] : 4;
      return aPriority - bPriority || a.index - b.index;
    })
    .forEach(({ item }) => {
      pushTimeIfNeeded(item.time, item.id);
      items.push(item);
    });

  // ── 流式追加:仅当会话仍在推进时把 live run 渲染成「正在输入」气泡 ──
  // 只看助手这边落库的消息：用户的提问一发出就带着同一个 turn id 落库，
  // 拿它判断会让「正在回复」在发出后立刻消失，界面毫无反馈。
  const persistedTurnIds = new Set(
    messages.filter((m) => m.role !== 'user').map((m) => m.turn_id || '').filter(Boolean),
  );

  const liveCandidates = Object.values(liveRuns.bySession)
    .filter(
      (run) =>
        sessionById.has(run.sessionId) ||
        run.rootSessionId === rootSessionId ||
        (Boolean(run.parentSessionId) && sessionById.has(run.parentSessionId)),
    )
    .filter((run) => run.status === 'running' || run.status === 'waiting')
    // 该轮已有持久消息落库 → 流式气泡退场,避免双份
    .filter((run) => !(run.turnId && persistedTurnIds.has(run.turnId)))
    // 持久会话已终局 → 丢弃迟到的流式残影(与 deriveStage 同规则)
    .filter((run) => {
      const persisted = sessionById.get(run.sessionId);
      return !(persisted && persisted.status !== 'running');
    })
    .map((run) => ({
      run,
      memberId:
        memberIdForTarget(run.targetId, targetById, participantIds) ||
        memberForSession(run.sessionId),
    }))
    .filter((item): item is { run: LiveRun; memberId: string } => Boolean(item.memberId));

  // 同一成员只保留最新一条流
  const byMember = new Map<string, LiveRun>();
  for (const { run, memberId } of liveCandidates) {
    const prev = byMember.get(memberId);
    if (!prev || run.revision > prev.revision) byMember.set(memberId, run);
  }

  const streams = Array.from(byMember.entries()).sort(
    (a, b) => a[1].revision - b[1].revision,
  );
  const turnStarts = new Map((detail.turns || []).map((turn) => [turn.id, turn.started_at]));
  const promptTimes = new Map(messages.filter((m) => m.kind === 'prompt' && m.turn_id)
    .map((m) => [m.turn_id as string, m.created_at]));
  for (const [memberId, run] of streams) {
    const text = run.status === 'running' ? assistantMessageText(run.text, true) : '';
    const activity = run.status === 'waiting' ? (run.interaction?.type === 'question' ? '等待你回答' : '等待你确认')
      : run.toolText ? run.toolText
      : run.fallbackTo ? `默认模型不可用，由 ${run.fallbackTo} 代答`
      : !text ? '思考中' : '';
    items.push({
      type: 'member',
      id: run.messageId,
      agentId: memberId,
      name: participantName(memberId),
      tint: participantTint(memberId),
      text,
      time: '',
      streaming: true,
      thinking: run.status === 'waiting' || run.thinking || !text,
      failed: false,
      toolText: run.toolText || '',
      internal: !singleAgent || run.sessionId !== detail.session.id,
      ...(run.turnId ? { turnId: run.turnId } : {}),
      startedAt: turnStarts.get(run.turnId) || promptTimes.get(run.turnId) || '',
      activity,
      durationEstimate: run.status === 'running' && run.turnId === detail.durationEstimate?.turnId
        ? detail.durationEstimate : undefined,
    });
  }

  return items;
}


export type ProcessRecord = Extract<ChatItem, { type: 'member' | 'system' | 'activity' }>;
export type ConversationItem = ChatItem | { type: 'process'; id: string; records: ProcessRecord[] };

// 每条消息自己那一轮的处理过程，紧跟在这条消息后面、它的回复前面
// （工具先跑，回复后写）。返回 conversation 下标 → 那一轮的 turn id；
// 只有带 turn id 的用户提问才有，补充要求与确认回答不单独成轮。
export function turnSlots(conversation: ConversationItem[]): Map<number, string> {
  const slots = new Map<number, string>();
  conversation.forEach((item, index) => {
    if (item.type === 'mine' && item.turnId) slots.set(index, item.turnId);
  });
  return slots;
}

// Keep source authors and ordering intact. Only the presentation is grouped.
// User instructions, final replies and errors always remain in the main thread.
export function groupConversationItems(items: ChatItem[]): ConversationItem[] {
  const result: ConversationItem[] = [];
  let process: Extract<ConversationItem, { type: 'process' }> | null = null;
  for (const item of items) {
    if (item.type === 'system' || item.type === 'activity' || (item.type === 'member' && item.internal)) {
      if (!process) {
        process = { type: 'process', id: `process:${item.id}`, records: [] };
        result.push(process);
      }
      process.records.push(item);
    } else if (item.type === 'time' && process) {
      // Each record retains its timestamp; a time separator does not split a group.
      continue;
    } else {
      process = null;
      result.push(item);
    }
  }
  return result;
}
