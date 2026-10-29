import type { AgentSessionDetail } from '../types';
import type { TaskBridgeClient } from '../bridge';
import { mergeSessionUpdates } from './session-sync';
import { sessionIsActive } from './derive';

// A legacy run cannot resume in place. Carry its objective, latest output and
// constraints into a new task; never mutate its records or reuse a plan approval.
export function buildFollowUpTask(detail: AgentSessionDetail, instruction: string) {
  const note = instruction.trim();
  if (!note) throw new Error('请先填写补充要求');
  const session = detail.session;
  const spec = detail.harnessSpec;
  const messages = [...detail.messages].sort((a, b) => a.version - b.version);
  const summary = [...messages].reverse().find(m => m.kind === 'summary' && m.session_id === session.id);
  const replies = summary ? [summary] : messages.filter(m =>
    m.role === 'assistant' && !['error', 'lifecycle', 'moderator'].includes(m.kind) && m.content,
  ).slice(-4);
  const previous = replies.map(m => {
    const author = m.agent_id && detail.participants.find(p => p.id === m.agent_id)?.name;
    return `${author ? `${author}：\n` : ''}${m.content}`;
  }).join('\n\n');
  const subsequentInputs = summary ? messages.filter(m =>
    m.version > summary.version && (m.role === 'user' || m.kind === 'instruction'),
  ).map(m => m.content).filter(Boolean).join('\n') : '';
  const parts = [
    `【来源任务】\n${session.title || session.topic || '历史任务'}（记录 ${session.id}）`,
    `【原要求】\n${spec?.objective || session.topic || session.title || '未记录'}`,
    ...(previous ? [`【已有结果（历史记录）】\n${previous}`] : []),
    ...(subsequentInputs ? [`【后续补充】\n${subsequentInputs}`] : []),
    `【本次要求】\n${note}`,
  ];
  return {
    title: `继续：${(session.title || session.topic || '历史任务').replace(/^继续：/, '')}`,
    desc: parts.join('\n\n'),
    contract: spec?.taskContract || {},
    planFirst: Boolean(spec?.approvedPlan),
    runtimeKind: String(session.runtime_kind || 'chat_api'),
    workspaceRoot: String((spec as { filePolicy?: { root?: string } } | null)?.filePolicy?.root || ''),
    filePreset: String((spec as { filePolicy?: { preset?: string } } | null)?.filePolicy?.preset || 'read-only'),
  };
}


export async function loadFollowUpSource(bridge: Pick<TaskBridgeClient, 'sessionDetail' | 'sessionUpdates'>, sessionId: string) {
  let detail = await bridge.sessionDetail(sessionId);
  if (!detail || detail.session.id !== sessionId) throw new Error('无法读取原任务记录，请刷新后重试。');
  if (sessionIsActive(detail.session.status)) return detail;
  while (detail.paging.hasMore || detail.paging.nextVersion < detail.paging.latestVersion) {
    const cursor = detail.paging.nextVersion;
    const page = await bridge.sessionUpdates(sessionId, cursor, 200);
    if (!page || page.sessionId !== sessionId || page.nextVersion <= cursor) {
      throw new Error('原任务记录未读取完整，请刷新后重试。');
    }
    detail = mergeSessionUpdates(detail, page);
    if (sessionIsActive(detail.session.status)) return detail;
  }
  return detail;
}
