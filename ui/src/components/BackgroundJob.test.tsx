// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, vi } from 'vitest';
import type { TaskBridgeClient } from '../bridge';
import type { AgentSessionTurn } from '../types';
import { WithTurnRecords } from './ToolExecutionPanel';

it('stops an owned job and keeps its terminal output across late running events', async () => {
  const stopCommandJob = vi.fn(async () => true);
  const subscribeAgentEvents = vi.fn(() => () => {});
  const bridge = { stopCommandJob, subscribeAgentEvents,
    toolExecutions: async () => ({ sessionId: 'session', items: [], jobs: [] }),
  } as unknown as TaskBridgeClient;
  const element = document.createElement('div');
  const root = createRoot(element);
  try {
    await act(async () => root.render(<WithTurnRecords sessionId="session" bridge={bridge}
      assistantName="Helper" turns={[{ id: 'turn' } as AgentSessionTurn]}>
      {records => records.render('turn')}
    </WithTurnRecords>));
    const emit = vi.mocked(bridge.subscribeAgentEvents).mock.calls[0][0];
    function update(sessionId: string, status: string, output: string) {
      const job = { id: 'job-1', turnId: 'turn', status, output };
      act(() => emit({ id: 'event', source: 'command_jobs', timestamp: '', type: 'agent.job.updated',
        payload: { sessionId, job } }));
    }
    update('other', 'running', 'other output');
    expect(element.textContent).toBe('');
    update('session', 'running', 'build started');
    expect(element.textContent).toContain('build started');
    await act(async () => element.querySelector('button')!.click());
    expect(stopCommandJob).toHaveBeenCalledWith('session', 'job-1');
    expect(element.querySelector('button')!.disabled).toBe(true);
    update('session', 'cancelled', 'child process exited');
    update('session', 'running', 'stale');
    expect(element.textContent).toContain('已停止');
    expect(element.textContent).toContain('child process exited');
    expect(element.querySelector('button')).toBeNull();
  } finally {
    act(() => root.unmount());
  }
});
