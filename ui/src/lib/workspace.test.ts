import { describe, expect, it } from 'vitest';
import type { AgentSessionCard, WorkspaceSnapshot } from '../types';
import {
  channelGroupLabel,
  isLegacyDesktopChatSession,
  selectWorkspace,
  stripLegacyDesktopChatPrefix,
  workspaceAttentionLabel,
} from './workspace';

const card = (id: string, status = 'running') => ({
  id, status, kind: 'discussion', latestVersion: 1,
  updated_at: '2026-09-05', cancellable: true, controllable: true,
} as AgentSessionCard);

describe('workspace projection', () => {
  it('archives interrupted casual sessions without demanding user intervention', () => {
    const item = { ...card('casual', 'interrupted'), kind: 'casual', cancellable: false };
    const view = selectWorkspace([item]);
    expect(view.running).toHaveLength(0);
    expect(view.attention).toHaveLength(0);
    expect(view.archive.map((item) => item.id)).toEqual(['casual']);
    expect(view.facts.get('casual')?.terminal).toBe(true);
  });
  it('uses server error categories for archive cards without a projection', () => {
    const failed = { ...card('failed', 'failed'), errorReason: 'network_error' as const };
    expect(selectWorkspace([failed]).facts.get('failed')?.attentionReasons)
      .toEqual(['failed', 'network_error']);
    expect(workspaceAttentionLabel(['network_error'])).toBe('网络连接失败');
  });
  it('moves completed sessions into the archive and ignores stale live previews', () => {
    const snapshot: WorkspaceSnapshot = {
      schemaVersion: 1, version: 'before',
      facts: {
        sessionCount: 1, runningCount: 1, attentionCount: 0,
        hasRunning: true, hasAttention: false,
        sessions: [{
          sessionId: 'one', status: 'running', active: true, terminal: false,
          needsAttention: false, attentionReasons: [], location: 'discussion_table',
          messageVersion: 1,
        }],
      },
      artifacts: {
        discussionTable: [{
          id: 'discussion_table:one', type: 'discussion_card', location: 'discussion_table',
          sessionId: 'one', status: 'running', latestVersion: 1, latestPreview: 'old',
        }],
        archive: [], attention: [],
      },
    };
    expect(selectWorkspace([card('one')], snapshot).artifacts.get('one')?.latestPreview).toBe('old');
    const finished = selectWorkspace([card('one', 'completed')], snapshot);
    expect(finished.running).toHaveLength(0);
    expect(finished.archive.map((item) => item.id)).toEqual(['one']);
    expect(finished.artifacts.has('one')).toBe(false);
  });

  it('keeps historical failures and live confirmation requests in the same attention list', () => {
    const view = selectWorkspace(
      [card('old', 'failed'), card('waiting'), card('done', 'completed')],
      undefined, new Set(['waiting', 'done']),
    );
    expect(view.attention.map((item) => item.id)).toEqual(['old', 'waiting']);
    expect(view.facts.get('waiting')?.attentionReasons).toEqual(['pending_interaction']);
  });

  it('keeps QQ chats in their own group, apart from project work', () => {
    const view = selectWorkspace(
      [card('project'), { ...card('qq-live'), kind: 'chat', channel: 'qq' },
        { ...card('qq-old', 'completed'), kind: 'chat', channel: 'qq' },
        { ...card('desk', 'completed'), kind: 'chat', channel: 'desktop' }],
      undefined, new Set(['qq-live']),
    );
    expect(view.running.map((item) => item.id)).toEqual(['project']);
    expect(view.archive.map((item) => item.id)).toEqual(['desk']);
    expect(view.channels.map((item) => item.id)).toEqual(['qq-live', 'qq-old']);
    // A QQ chat waiting for a confirmation can still be answered here.
    expect(view.attention.map((item) => item.id)).toEqual(['qq-live']);
    expect(channelGroupLabel(view.channels)).toBe('QQ 聊天');
  });

  it('isolates autonomous Bilibili surf sessions out of Workbench running, archive, and attention', () => {
    const view = selectWorkspace([
      card('work-chat'),
      { ...card('bili-new', 'completed'), kind: 'task', workspace_id: 'companion-life:bili-surf', title: 'B站自主逛片观察与学习总结' },
      { ...card('bili-legacy', 'failed'), kind: 'task', title: 'B站自主逛片观察与学习总结' },
    ]);
    expect(view.running.map((item) => item.id)).toEqual(['work-chat']);
    expect(view.archive).toHaveLength(0);
    expect(view.attention).toHaveLength(0);
  });

  it('isolates daily scheduled task sessions out of Workbench running, archive, and attention', () => {
    const view = selectWorkspace([
      card('work-chat'),
      { ...card('sched-new', 'running'), kind: 'task', workspace_id: 'scheduler:job-1', taskOrigin: 'scheduler', title: '每日项目早报' },
      { ...card('sched-legacy', 'completed'), kind: 'task', workspace_id: 'task-old-1', taskOrigin: 'scheduler', title: '每日人格内化沉淀' },
      { ...card('sched-failed', 'failed'), kind: 'task', workspace_id: 'scheduler:job-2', taskOrigin: 'scheduler', title: '每日巡检' },
    ]);
    expect(view.running.map((item) => item.id)).toEqual(['work-chat']);
    expect(view.archive).toHaveLength(0);
    expect(view.attention).toHaveLength(0);
  });

  it('classifies legacy 桌面聊天 prefixed chats separately from workbench chats and tasks', () => {
    const legacy = { ...card('old-desk', 'completed'), kind: 'chat', channel: 'desktop', title: '桌面聊天 · 回顾一下今天' };
    const freshWorkbench = { ...card('new-wb', 'completed'), kind: 'chat', channel: 'desktop', title: '帮我看看这个仓库' };
    const task = { ...card('t1', 'completed'), kind: 'task', title: 'Add a settings export' };
    expect(isLegacyDesktopChatSession(legacy)).toBe(true);
    expect(isLegacyDesktopChatSession(freshWorkbench)).toBe(false);
    expect(isLegacyDesktopChatSession(task)).toBe(false);
    expect(stripLegacyDesktopChatPrefix('桌面聊天 · 回顾一下今天')).toBe('回顾一下今天');
    expect(stripLegacyDesktopChatPrefix('普通标题')).toBe('普通标题');
  });
});
