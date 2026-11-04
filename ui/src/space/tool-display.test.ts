import { describe, expect, it } from 'vitest';
import { ToolDisplayRegistry, registerToolDisplay } from './tool-display';
import { registerBuiltinToolDisplays } from './builtin-tools';
import { toolActivityLabel, toolActivitySubject, toolActivitySummary } from '../lib/tool-evidence';
import type { ToolExecution } from '../types';

function row(fields: Partial<ToolExecution> = {}): ToolExecution {
  return {
    id: 'tool-1', sequence: 1, session_id: 's1', turn_id: 't1', call_id: 'c1',
    tool_name: 'read_file', round_number: 0, status: 'completed',
    arguments: { path: 'notes.md' }, result_summary: '', error: '',
    executed: true, duration_ms: 10, created_at: '', updated_at: '', completed_at: '',
    ...fields,
  };
}

describe('tool display registry', () => {
  it('rejects specs without a tool name or a label', () => {
    const registry = new ToolDisplayRegistry();
    expect(() => registry.register({ name: '', label: '空' })).toThrow(/tool_name/);
    expect(() => registry.register({ name: 'x', label: '  ' })).toThrow(/显示名/);
  });

  it('lets a later registration override an earlier one', () => {
    const registry = new ToolDisplayRegistry();
    registry.register({ name: 'x', label: '旧名' });
    registry.register({ name: 'x', label: '新名' });
    expect(registry.label('x')).toBe('新名');
    expect(registry.names()).toEqual(['x']);
  });

  it('falls back to the raw tool name for unregistered tools', () => {
    const registry = new ToolDisplayRegistry();
    // 后端先上、前端没注册时不能变成空白
    expect(registry.label('brand_new_tool')).toBe('brand_new_tool');
    expect(registry.label('')).toBe('使用工具');
  });

  it('picks the subject from subjectKeys in order, ignoring non-strings', () => {
    const registry = new ToolDisplayRegistry();
    registry.register({ name: 'x', label: 'X', subjectKeys: ['target', 'query'] });
    expect(registry.subject(row({ tool_name: 'x', arguments: { query: 'q', target: 42 } }))).toBe('q');
    expect(registry.subject(row({ tool_name: 'x', arguments: { query: '  ' } }))).toBe('');
    expect(registry.subject(row({ tool_name: 'x', arguments: null }))).toBe('');
    expect(registry.subject(row({ tool_name: 'x', arguments: ['untrusted'] as never }))).toBe('');
  });

  it('uses the custom extractor when one is provided', () => {
    const registry = new ToolDisplayRegistry();
    registry.register({
      name: 'x', label: 'X', subjectKeys: ['path'],
      subject: (item) => String((item.arguments as Record<string, unknown>)?.path ?? '').toUpperCase(),
    });
    expect(registry.subject(row({ tool_name: 'x', arguments: { path: 'a.md' } }))).toBe('A.MD');
  });

  it('registers built-in tools idempotently', () => {
    registerBuiltinToolDisplays();
    registerBuiltinToolDisplays();
    expect(toolActivityLabel('read_file')).toBe('读取文件');
    expect(toolActivityLabel('external_file_change')).toBe('修改项目文件');
  });

  it('counts the summary by registered kind instead of matching the tool name', () => {
    // 插件工具叫 lookup_pdf，注册成 search 后也要计入「检索」
    registerToolDisplay({ name: 'lookup_pdf', label: '检索 PDF', kind: 'search' });
    const items = [
      row({ tool_name: 'read_file', arguments: { path: 'a.md' } }),
      row({ tool_name: 'read_file', arguments: { path: 'a.md' } }),
      row({ tool_name: 'lookup_pdf', arguments: { query: 'budget' } }),
    ];
    expect(toolActivitySummary(items)).toBe('已读取 1 个文件 · 检索 1 次');
    expect(toolActivitySubject(items[2])).toBe('budget');
  });
});