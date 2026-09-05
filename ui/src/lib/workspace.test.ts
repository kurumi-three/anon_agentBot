import { describe, expect, it } from 'vitest';
import type { AgentSessionCard, WorkspaceSnapshot } from '../types';
import { selectWorkspace } from './workspace';

const card = (id: string, status = 'running') => ({
  id, status, kind: 'discussion', latestVersion: 1,
  updated_at: '2026-09-05', cancellable: true, controllable: true,
} as AgentSessionCard);

describe('workspace projection', () => {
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
});
