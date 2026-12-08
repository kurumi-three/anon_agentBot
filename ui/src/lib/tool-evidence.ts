import type { ToolExecution, ToolExecutionPage, TurnThought } from '../types';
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
  const widgets = completed.filter(item => item.tool_name === 'show_widget').length;
  return [read ? '已读取 ' + read + ' 个文件' : '', searches ? '检索 ' + searches + ' 次' : '',
    commands ? '运行命令 ' + commands + ' 次' : '', changes ? '修改文件 ' + changes + ' 次' : '',
    widgets ? '生成卡片 ' + widgets + ' 张' : ''].filter(Boolean).join(' · ');
}

export function turnProcessOverview(items: ToolExecution[], thoughts: TurnThought[]): string {
  const toolSummary = toolActivitySummary(items);
  const hasThoughts = thoughts.some(item => Boolean(item.content.trim()));
  if (hasThoughts && toolSummary) return `深度思考 · ${toolSummary}`;
  if (hasThoughts) return items.length ? `深度思考 · ${items.length} 步` : '深度思考';
  return toolSummary || (items.length ? `${items.length} 步` : '');
}

export function thoughtSummaryLine(text: string, streaming = false): string {
  const cleaned = text.replace(/\*\*/g, '').replace(/^#+\s*/gm, '');
  const lines = cleaned.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (!lines.length) return '';
  return streaming ? lines[lines.length - 1] : lines[0];
}

export function safeHttpUrl(raw: string): string {
  try {
    const parsed = new URL(raw.trim());
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.toString() : '';
  } catch {
    return '';
  }
}

export function urlHostLabel(raw: string): string {
  try {
    return new URL(raw.trim()).hostname.replace(/^www\./i, '') || raw.trim();
  } catch {
    return raw.trim();
  }
}

export function siteBadgeGlyph(title: string, host: string): string {
  const cjk = /[\u4e00-\u9fff]/.exec(title);
  if (cjk) return cjk[0];
  const segment = host.split('.')[0] || title.trim();
  return (segment.slice(0, 2) || '网').toUpperCase();
}

export function siteBadgeHue(host: string): number {
  let hash = 0;
  for (let i = 0; i < host.length; i++) hash = ((hash << 5) - hash + host.charCodeAt(i)) | 0;
  return Math.abs(hash) % 360;
}

export type WebSearchHit = {
  index: number;
  title: string;
  url: string;
  host: string;
  snippet: string;
};

export function parseWebSearchResults(summary: string): WebSearchHit[] {
  if (!summary) return [];
  const text = summary.replace(/…\[truncated\]\s*$/, '');
  const lines = text.split(/\r?\n/);
  const hits: WebSearchHit[] = [];
  let current: { index: number; title: string; url: string; snippetLines: string[] } | null = null;

  const flush = () => {
    if (!current) return;
    const safeUrl = safeHttpUrl(current.url);
    if (safeUrl) {
      hits.push({
        index: current.index,
        title: current.title || urlHostLabel(safeUrl),
        url: safeUrl,
        host: urlHostLabel(safeUrl),
        snippet: current.snippetLines.join(' ').trim(),
      });
    }
    current = null;
  };

  for (const rawLine of lines) {
    const headerMatch = /^\[(\d+)\]\s+(.+)$/.exec(rawLine.trim());
    if (headerMatch) {
      flush();
      current = { index: Number(headerMatch[1]), title: headerMatch[2].trim(), url: '', snippetLines: [] };
      continue;
    }
    if (!current) continue;
    const trimmed = rawLine.trim();
    if (!trimmed) continue;
    if (trimmed.startsWith('提示：需要细节时用') || trimmed.startsWith('以上仅为搜索摘要')) {
      flush();
      break;
    }
    if (!current.url && /^https?:\/\//i.test(trimmed)) {
      current.url = trimmed;
      continue;
    }
    if (current.url && rawLine.startsWith('  ')) {
      current.snippetLines.push(trimmed);
    }
  }
  flush();
  return hits;
}

export type WebFetchSummary = {
  url: string;
  host: string;
  excerpt: string;
};

export function parseWebFetchSummary(item: ToolExecution): WebFetchSummary {
  const argUrl = typeof (item.arguments as Record<string, unknown> | null)?.url === 'string'
    ? String((item.arguments as Record<string, unknown>).url) : '';
  const summary = (item.result_summary || '').replace(/…\[truncated\]\s*$/, '');
  const sourceMatch = /^来源：(https?:\/\/\S+?)(?:（|$)/m.exec(summary);
  const candidate = sourceMatch ? sourceMatch[1] : argUrl;
  const url = safeHttpUrl(candidate);
  const host = url ? urlHostLabel(url) : urlHostLabel(argUrl);
  const cleaned = summary
    .replace(/^来源：.*$/gm, '')
    .replace(/^（.*数据接口.*）$/gm, '')
    .replace(/^注意：正文按.*$/gm, '')
    .replace(/【以下是网页原文[^】]*】/g, '')
    .trim();
  return { url, host, excerpt: cleaned.slice(0, 320) };
}

export type TurnTimelineStep =
  | { kind: 'thought'; id: string; thought: TurnThought }
  | { kind: 'web-search'; id: string; item: ToolExecution; hits: WebSearchHit[] }
  | { kind: 'web-fetch'; id: string; item: ToolExecution; fetch: WebFetchSummary }
  | { kind: 'group'; id: string; group: ToolActivityGroup };

export function interleaveTurnSteps(items: ToolExecution[], thoughts: TurnThought[]): TurnTimelineStep[] {
  const orderedItems = [...items].sort((a, b) => a.sequence - b.sequence);
  const rounds = new Set<number>();
  for (const t of thoughts) if (t.content.trim()) rounds.add(t.round_number);
  for (const item of orderedItems) rounds.add(item.round_number);
  const sortedRounds = [...rounds].sort((a, b) => a - b);

  const steps: TurnTimelineStep[] = [];
  for (const round of sortedRounds) {
    const thought = thoughts.find(t => t.round_number === round && t.content.trim());
    if (thought) {
      steps.push({ kind: 'thought', id: `thought:${thought.turn_id}:${round}`, thought });
    }
    const roundItems = orderedItems.filter(item => item.round_number === round);
    let pendingRegular: ToolExecution[] = [];
    const flushRegular = () => {
      if (!pendingRegular.length) return;
      for (const group of groupToolActivities(pendingRegular)) {
        steps.push({ kind: 'group', id: group.id, group });
      }
      pendingRegular = [];
    };
    for (const item of roundItems) {
      if (item.tool_name === 'web_search' || item.tool_name === 'external_web_search') {
        flushRegular();
        steps.push({
          kind: 'web-search',
          id: item.id,
          item,
          hits: item.status === 'completed' ? parseWebSearchResults(item.result_summary) : [],
        });
      } else if (item.tool_name === 'web_fetch') {
        flushRegular();
        steps.push({
          kind: 'web-fetch',
          id: item.id,
          item,
          fetch: parseWebFetchSummary(item),
        });
      } else {
        pendingRegular.push(item);
      }
    }
    flushRegular();
  }
  return steps;
}
