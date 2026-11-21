import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { SessionList } from './SessionList';
import { NewConversationComposer } from './NewConversationComposer';
import { acceptanceState, sessionKindLabel } from '../lib/derive';
import type { AgentSessionCard } from '../types';

const noop = () => undefined;

function baseProps(overrides: Record<string, unknown> = {}) {
  return {
    bridgeReady: true,
    query: '',
    onQuery: noop,
    runningSessions: [] as AgentSessionCard[],
    visibleArchivedSessions: [] as AgentSessionCard[],
    selectedArchiveIds: new Set<string>(),
    archiveBulkMode: false,
    onToggleArchiveSelection: noop,
    onSelectAllArchived: noop,
    onEnterBulkDelete: noop,
    onExitBulkDelete: noop,
    onDeleteSelected: noop,
    bulkDeleteBusy: false,
    archivedTotal: 0,
    filteredTotal: 0,
    focusedSessionId: null,
    unreadBySession: {},
    workspaceArtifacts: new Map(),
    workspaceFacts: new Map(),
    attentionSessions: [] as AgentSessionCard[],
    onPickSession: noop,
    onDeleteSession: noop,
    archiveOpen: false,
    onToggleArchive: noop,
    archiveQuery: '',
    onArchiveQuery: noop,
    archiveStatus: '',
    onArchiveStatus: noop,
    archiveKind: '',
    onArchiveKind: noop,
    archiveLoading: false,
    onRefreshArchive: noop,
    tasks: [],
    onStartTask: noop,
    onStopTask: noop,
    onRemoveTask: noop,
    assistantName: '桌宠',
    onOpenComposer: noop,
    ...overrides,
  };
}

function render(overrides: Record<string, unknown> = {}) {
  return renderToStaticMarkup(createElement(SessionList, baseProps(overrides) as never));
}

describe('new conversation composer', () => {
  const renderComposer = (overrides: Record<string, unknown> = {}) => renderToStaticMarkup(
    createElement(NewConversationComposer, {
      draft: '', onDraft: noop, onSend: noop, busy: false, error: '', bridgeReady: true,
      focusKey: 0, onChooseWorkspace: noop, onCreateTask: noop, ...overrides,
    } as never),
  );

  it('keeps navigation and search in the sidebar, with the message form in the main area', () => {
    expect(render()).toContain('搜索任务或记录');
    expect(render()).not.toContain('<textarea');
    expect(renderComposer()).toContain('aria-label="新对话内容"');
    expect(renderComposer()).toContain('创建任务计划');
  });

  it('preserves a draft and displays send failures next to the input', () => {
    const html = renderComposer({ draft: '检查项目说明', error: '发送失败，请稍后重试' });
    expect(html).toContain('检查项目说明');
    expect(html).toContain('role="alert"');
    expect(html).toContain('发送失败，请稍后重试');
  });

  it('blocks empty, disconnected and in-flight submissions', () => {
    expect(renderComposer()).toMatch(/type="submit" disabled/);
    expect(renderComposer({ draft: '检查项目说明' })).not.toMatch(/type="submit" disabled/);
    expect(renderComposer({ bridgeReady: false, draft: '检查项目说明' })).toMatch(/type="submit" disabled/);
    expect(renderComposer({ busy: true, draft: '检查项目说明' })).toContain('发送中…');
  });

  it('shows the session workspace without inheriting legacy global read scope', () => {
    const workspace = { name: '示例项目', root: 'E:/sample', readScope: 'workspace' };
    const html = renderComposer({ workspace });
    expect(html).toContain('示例项目');
    expect(html).toContain('E:/sample');
    expect(html).not.toContain('可读其他目录');
    const legacy = renderComposer({ workspace: { ...workspace, readScope: 'anywhere' } });
    expect(legacy).not.toContain('可读其他目录');
    expect(legacy).toContain('普通文件读取限于所选工作区');
    expect(renderComposer()).not.toContain('composer-workspace');
  });
});

describe('outside channels', () => {
  it('lists QQ chats under their own heading, not under recent tasks', () => {
    const qq = { id: 'q1', status: 'completed', kind: 'chat', channel: 'qq', title: '主人私聊',
      topic: '', participants: [], updated_at: '2026-11-17' } as unknown as AgentSessionCard;
    const html = render({ channelSessions: [qq] });
    expect(html).toContain('QQ 聊天 · 1');
    expect(html).toContain('主人私聊');
    expect(render()).not.toContain('QQ 聊天');
  });
});

describe('chat sessions are not delegations', () => {
  it('labels a chat session as conversation, not a task', () => {
    expect(sessionKindLabel('chat')).toBe('日常对话');
    expect(sessionKindLabel('task')).toBe('任务');
  });

  it('never asks for acceptance on a chat session', () => {
    expect(acceptanceState({ status: 'completed', kind: 'chat' } as never)).toBe('');
    expect(acceptanceState({ status: 'completed', kind: 'task' } as never)).toBe('pending');
  });
});
