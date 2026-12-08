import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { SessionList } from './SessionList';
import { NewConversationComposer } from './NewConversationComposer';
import { sessionKindLabel } from '../lib/derive';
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
    expect(render({ embedded: true })).not.toContain('pane-search');
    expect(render({ embedded: true, scope: 'archive', archiveOpen: true })).not.toContain('搜索档案');
    expect(render()).not.toContain('<textarea');
    expect(renderComposer()).toContain('aria-label="新对话内容"');
    expect(renderComposer()).not.toContain('创建任务计划');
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
});

describe('workspace grouped session tree and bottom batch delete dock', () => {
  it('groups sessions under workspace folders with hover quick actions', () => {
    const s1 = {
      id: 's1',
      workspace_id: 'ws-demo',
      status: 'completed',
      kind: 'chat',
      title: '对比 Deepseek harness 结构',
      topic: '',
      participants: [],
      updated_at: '2026-11-30T20:00:00Z',
    } as unknown as AgentSessionCard;
    const html = render({
      embedded: true,
      workspaces: [{ id: 'ws-demo', name: 'demo-workspace', path: '/workspace/demo-workspace', isActive: true }],
      visibleArchivedSessions: [s1],
      focusedSessionId: 's1',
    });
    expect(html).toContain('空间 (1)');
    expect(html).toContain('demo-workspace');
    expect(html).toContain('对比 Deepseek harness 结构');
    expect(html).toContain('更多操作：对比 Deepseek harness 结构');
    expect(html).toContain('置顶：对比 Deepseek harness 结构');
  });

  it('renders sticky bottom select-all and batch delete dock when bulk mode is active', () => {
    const s1 = {
      id: 's1',
      workspace_id: 'ws-1',
      status: 'completed',
      kind: 'chat',
      title: '测试会话一',
      topic: '',
      participants: [],
      updated_at: '2026-11-30T20:00:00Z',
    } as unknown as AgentSessionCard;
    const s2 = {
      id: 's2',
      workspace_id: 'ws-1',
      status: 'completed',
      kind: 'chat',
      title: '测试会话二',
      topic: '',
      participants: [],
      updated_at: '2026-11-30T19:00:00Z',
    } as unknown as AgentSessionCard;
    const html = render({
      embedded: true,
      archiveBulkMode: true,
      visibleArchivedSessions: [s1, s2],
      selectedArchiveIds: new Set(['s1']),
      onArchiveSelected: noop,
    });
    expect(html).toContain('ws-bulk-dock');
    expect(html).toContain('全选');
    expect(html).toContain('删除 (1)');
    expect(html).toContain('归档');
    expect(html).toContain('选择会话：测试会话一');
  });

  it('separates legacy 桌面聊天 sessions into a dedicated collapsible drawer apart from workspace sessions', () => {
    const wb = {
      id: 'wb-1',
      workspace_id: 'ws-demo',
      status: 'completed',
      kind: 'chat',
      channel: 'desktop',
      title: '工作台新对话',
      topic: '',
      participants: [],
      updated_at: '2026-12-05T19:00:00Z',
    } as unknown as AgentSessionCard;
    const legacy = {
      id: 'desk-1',
      workspace_id: 'ws-demo',
      status: 'completed',
      kind: 'chat',
      channel: 'desktop',
      title: '桌面聊天 · 回顾一下历史',
      topic: '',
      participants: [],
      updated_at: '2026-12-05T18:00:00Z',
    } as unknown as AgentSessionCard;
    const html = render({
      embedded: true,
      workspaces: [{ id: 'ws-demo', name: 'demo-workspace', path: '/workspace/demo-workspace', isActive: true }],
      visibleArchivedSessions: [wb, legacy],
      focusedSessionId: 'wb-1',
    });
    expect(html).toContain('demo-workspace');
    expect(html).toContain('工作台新对话');
    expect(html).toContain('桌面聊天 · 1');
    expect(html).toContain('回顾一下历史');
    expect(html).not.toContain('>桌面聊天 · 回顾一下历史<');
  });
});
