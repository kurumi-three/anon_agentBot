import type { ToolExecution, ToolExecutionPage } from '../types';
import { toolDisplays } from '../space/tool-display';
import { registerBuiltinToolDisplays } from '../space/builtin-tools';

// 内置工具的展示规则与插件走同一个注册表；模块加载时先注册一遍。
registerBuiltinToolDisplays();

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

export type ToolActivityGroup = { id: string; turnId: string; label: string; items: ToolExecution[] };

export function toolActivityLabel(name: string): string {
  return toolDisplays.label(name);
}

export function toolActivitySubject(item: ToolExecution): string {
  return toolDisplays.subject(item);
}

// Merge only adjacent actions in the same attempt; failures and ordering stay intact.
export function groupToolActivities(items: ToolExecution[]): ToolActivityGroup[] {
  const groups: ToolActivityGroup[] = [];
  for (const item of [...items].sort((a,b) => a.sequence - b.sequence)) {
    const label = toolActivityLabel(item.tool_name);
    const last = groups[groups.length - 1];
    if (last && last.turnId === (item.turn_id || '') && last.label === label) last.items.push(item);
    else groups.push({id: item.id, turnId: item.turn_id || '', label, items: [item]});
  }
  return groups;
}

export function toolActivitySummary(items: ToolExecution[]): string {
  const completed = items.filter((item) => item.status === 'completed');
  const read = new Set(completed.filter(item => toolDisplays.kind(item.tool_name) === 'read')
    .map(toolActivitySubject).filter(Boolean)).size;
  const searches = completed.filter(item => toolDisplays.kind(item.tool_name) === 'search').length;
  const commands = completed.filter(item => toolDisplays.kind(item.tool_name) === 'command').length;
  const changes = completed.filter(item => toolDisplays.kind(item.tool_name) === 'change').length;
  return [read ? '已读取 ' + read + ' 个文件' : '', searches ? '检索 ' + searches + ' 次' : '',
    commands ? '运行命令 ' + commands + ' 次' : '', changes ? '修改文件 ' + changes + ' 次' : ''].filter(Boolean).join(' · ');
}
