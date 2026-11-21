import { describe, expect, it } from 'vitest';
import type { AgentSessionCard, WorkspaceSnapshot } from '../types';
import { channelGroupLabel, selectWorkspace, workspaceAttentionLabel } from './workspace';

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

  it('lists completed sessions awaiting acceptance, including stale verdicts', () => {
    const verdict = (status: string, stale: boolean) => ({
      id: 'e', session_id: 's', status, criteria: [], results: [], summary: '',
      evaluator_id: '', execution_version: 1, execution_completed_at: '',
      created_at: '', updated_at: '', stale,
    });
    const view = selectWorkspace([
      card('fresh', 'completed'),
      { ...card('judged', 'completed'), evaluation: verdict('accepted', false) },
      { ...card('rerun', 'completed'), evaluation: verdict('accepted', true) },
      { ...card('failed', 'failed'), evaluation: verdict('rejected', false) },
      card('live'),
    ]);
    expect(view.awaitingAcceptance.map((item) => item.id)).toEqual(['fresh', 'rerun']);
    expect(view.facts.get('judged')?.acceptance).toBe('accepted');
    expect(view.facts.get('rerun')?.acceptance).toBe('stale');
    expect(view.facts.get('failed')?.acceptance).toBe('');
    expect(view.facts.get('live')?.acceptance).toBe('');
    // 验收不改变归档/运行归属，也不算「需要处理」的告警。
    expect(view.archive.map((item) => item.id)).toEqual(['fresh', 'judged', 'rerun', 'failed']);
    expect(view.attention.map((item) => item.id)).toEqual(['failed']);
  });
});
