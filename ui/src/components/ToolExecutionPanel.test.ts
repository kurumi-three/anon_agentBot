import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { ToolExecutionCard } from './ToolExecutionPanel';
import { emptyToolPage, mergeToolEvent, mergeToolPage } from '../lib/tool-evidence';
import type { ToolExecution } from '../types';

function row(sequence = 1, fields: Partial<ToolExecution> = {}): ToolExecution {
  return { id: `tool-${sequence}`, sequence, session_id: 's1', turn_id: 'turn-1', call_id: 'provider-call',
    tool_name: 'read_file', round_number: 0, status: 'completed', arguments: { path: 'notes.md' },
    result_summary: 'file excerpt', error: '', executed: true, duration_ms: 23,
    created_at: '2026-09-19T01:00:00.000Z', updated_at: '2026-09-19T01:00:00.023Z',
    completed_at: '2026-09-19T01:00:00.023Z', ...fields };
}

describe('persisted tool execution display', () => {
  it('is collapsed per step and includes real result and timing without claiming acceptance', () => {
    const html = renderToStaticMarkup(createElement(ToolExecutionCard, { item: row() }));
    expect(html).toContain('<details');
    expect(html).not.toContain(' open=');
    for (const text of ['已完成', 'notes.md', 'file excerpt', '23 ms', '不代表任务已通过验收', 'turn-1']) {
      expect(html).toContain(text);
    }
  });

  it('distinguishes unconfirmed in-flight actions from unexecuted cancellation', () => {
    const unknown = renderToStaticMarkup(createElement(ToolExecutionCard, {
      item: row(1, { status: 'interrupted', executed: null, duration_ms: null }),
    }));
    expect(unknown).toContain('结果未确认');
    expect(unknown).toContain('可能已产生实际操作');
    expect(unknown).not.toContain('没有调用工具处理器');
    const cancelled = renderToStaticMarkup(createElement(ToolExecutionCard, {
      item: row(1, { status: 'cancelled', executed: false }),
    }));
    expect(cancelled).toContain('没有调用工具处理器');
  });

  it('escapes tool-controlled output and never makes paths executable links', () => {
    const html = renderToStaticMarkup(createElement(ToolExecutionCard, {
      item: row(1, { result_summary: '<script>alert(1)</script>', error: 'javascript:evil()' }),
    }));
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('href=');
    expect(html).toContain('&lt;script&gt;');
  });

  it('merges an initial stale query with newer events without state regression', () => {
    let page = mergeToolEvent(emptyToolPage('s1'), row(101));
    page = mergeToolPage(page, { sessionId: 's1', items: [row(100)], total: 100, hasMore: true, nextBefore: 100 });
    expect(page.total).toBe(101);
    page = mergeToolEvent(page, row(101, { status: 'running', completed_at: null, executed: null }));
    expect(page.items.find((item) => item.sequence === 101)?.status).toBe('completed');
    expect(page.total).toBe(101);
    expect(page.nextBefore).toBe(100);
  });

  it('keeps loaded old pages and orders all steps while receiving live updates', () => {
    let page = mergeToolPage(emptyToolPage('s1'), {
      sessionId: 's1', items: [row(3), row(4)], total: 4, hasMore: true, nextBefore: 3,
    });
    page = mergeToolPage(page, { sessionId: 's1', items: [row(1), row(2)], total: 4, hasMore: false, nextBefore: 1 }, true);
    page = mergeToolEvent(page, row(5));
    expect(page.items.map((item) => item.sequence)).toEqual([1, 2, 3, 4, 5]);
    expect(page.hasMore).toBe(false);
    expect(page.total).toBe(5);
    expect(mergeToolEvent(page, row(6, { session_id: 'another' }))).toBe(page);
    expect(mergeToolPage(page, emptyToolPage('another'))).toBe(page);
  });

  it('does not invent evidence for old histories or normal chat', () => {
    expect(emptyToolPage('old').items).toEqual([]);
    expect(emptyToolPage('old').total).toBe(0);
  });
});
