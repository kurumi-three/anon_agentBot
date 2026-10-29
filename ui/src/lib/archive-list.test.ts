import { describe, expect, it } from 'vitest';
import { filterArchiveSessions } from './archive-list';
import type { AgentSessionCard } from '../types';

function session(id: string, fields: Partial<AgentSessionCard> = {}): AgentSessionCard {
  return {
    id, kind: 'chat', status: 'completed', title: id, topic: '',
    participants: [], updated_at: '2026-10-01T00:00:00Z',
    ...fields,
  } as AgentSessionCard;
}

const rows = [
  session('chat-1', { title: '整理会议纪要', kind: 'chat', status: 'completed' }),
  session('task-1', { title: '重构导出模块', kind: 'task', status: 'failed' }),
  session('collab-1', { title: '评估方案', kind: 'discussion', status: 'completed' }),
];

const all = { query: '', status: 'all', kind: 'all' };

describe('archive filtering', () => {
  it('returns everything when no filter is active', () => {
    expect(filterArchiveSessions(rows, all).map(s => s.id)).toEqual(['chat-1', 'task-1', 'collab-1']);
  });

  it('filters by execution status', () => {
    expect(filterArchiveSessions(rows, { ...all, status: 'failed' }).map(s => s.id)).toEqual(['task-1']);
  });

  it('filters by user-facing category rather than raw kind', () => {
    // discussion 归到 collaboration 分类
    expect(filterArchiveSessions(rows, { ...all, kind: 'collaboration' }).map(s => s.id)).toEqual(['collab-1']);
    // task 与 agent 同属 task 分类
    expect(filterArchiveSessions([...rows, session('agent-1', { kind: 'agent', status: 'running' })],
      { ...all, kind: 'task' }).map(s => s.id)).toEqual(['task-1', 'agent-1']);
  });

  it('matches the archive query against title, kind label and participants', () => {
    expect(filterArchiveSessions(rows, { ...all, query: '导出' }).map(s => s.id)).toEqual(['task-1']);
    // 机读 kind 与中文标签都可比对
    expect(filterArchiveSessions(rows, { ...all, query: 'discussion' }).map(s => s.id)).toEqual(['collab-1']);
    expect(filterArchiveSessions(rows, { ...all, query: '协作记录' }).map(s => s.id)).toEqual(['collab-1']);
    expect(filterArchiveSessions(
      [session('named', { participants: [{ id: 'p', name: '小柯', role: '' } as never] })],
      { ...all, query: '小柯' },
    ).map(s => s.id)).toEqual(['named']);
  });

  it('keeps the workspace search as an additional constraint', () => {
    // 全局搜索与档案柜搜索同时生效，不是二选一
    expect(filterArchiveSessions(rows, { ...all, query: '导出', globalQuery: '方案' })).toEqual([]);
    expect(filterArchiveSessions(rows, { ...all, query: '', globalQuery: '方案' }).map(s => s.id)).toEqual(['collab-1']);
  });

  it('treats a whitespace-only query as no query', () => {
    expect(filterArchiveSessions(rows, { ...all, query: '   ' })).toHaveLength(3);
    expect(filterArchiveSessions(rows, { ...all, globalQuery: '\t ' })).toHaveLength(3);
  });
});