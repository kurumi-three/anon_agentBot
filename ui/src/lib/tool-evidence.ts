import type { ToolExecution, ToolExecutionPage } from '../types';

const active = new Set(['pending', 'waiting', 'running']);
const order: Record<string, number> = { pending: 0, waiting: 1, running: 2 };

export function executionLabel(status: ToolExecution['status']): string {
  return { pending: '准备中', waiting: '等待确认', running: '执行中', completed: '已完成',
    failed: '执行失败', rejected: '已拒绝', skipped: '已跳过', cancelled: '未执行 · 已取消',
    interrupted: '结果未确认' }[status] || status;
}

export function emptyToolPage(sessionId: string): ToolExecutionPage {
  return { sessionId, items: [], total: 0, hasMore: false, nextBefore: 0 };
}

function mergeItems(current: ToolExecution[], incoming: ToolExecution[], sessionId: string): ToolExecution[] {
  const items = new Map(current.map((item) => [item.id, item]));
  for (const item of incoming) {
    if (item.session_id !== sessionId) continue;
    const previous = items.get(item.id);
    // A late query/event must not regress a final result or an active stage.
    if (previous && (!active.has(previous.status) || previous.updated_at > item.updated_at ||
      (active.has(item.status) && order[previous.status] > order[item.status]))) continue;
    items.set(item.id, item);
  }
  return [...items.values()].sort((a, b) => a.sequence - b.sequence);
}

export function mergeToolPage(current: ToolExecutionPage, incoming: ToolExecutionPage, older = false): ToolExecutionPage {
  if (current.sessionId !== incoming.sessionId) return current;
  const items = mergeItems(current.items, incoming.items, current.sessionId);
  const newest = Math.max(0, ...incoming.items.map((item) => item.sequence));
  const newerEvents = older ? 0 : current.items.filter((item) => item.sequence > newest).length;
  return { ...incoming, items, total: Math.max(current.total, incoming.total + newerEvents, items.length) };
}

export function mergeToolEvent(current: ToolExecutionPage, item: ToolExecution): ToolExecutionPage {
  if (item.session_id !== current.sessionId) return current;
  const exists = current.items.some((row) => row.id === item.id);
  return { ...current, items: mergeItems(current.items, [item], current.sessionId),
    total: current.total + (exists ? 0 : 1) };
}
