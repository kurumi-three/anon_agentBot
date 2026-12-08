// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { createHttpBridge } from '../bridge/http';
import { useSessionDetail } from './use-session-detail';
import { useRuntimeEvents } from './use-runtime-events';
import { useTurnRecords } from '../components/ToolExecutionPanel';
import type { TaskBridgeClient } from '../bridge';
import type { AgentSessionCard } from '../types';

class Socket {
  static instances: Socket[] = [];
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() { Socket.instances.push(this); }
  close() { this.onclose?.(); }
  send(type: string, payload: Record<string, unknown> = {}) {
    this.onmessage?.({ data: JSON.stringify({ type: 'event', data: { id: 'fixture', type, payload } }) });
  }
}
const noop = () => undefined;
const cleanups: Array<() => void> = [];
afterEach(() => {
  act(() => cleanups.splice(0).forEach(cleanup => cleanup()));
  vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers();
});
function detail(id: string, status = 'running', waiting = false) {
  return { session: { id, status }, messages: [{ id: 'message', version: 1, content: `${id}-${status}` }],
    turns: [], participants: [], paging: { nextVersion: 1, latestVersion: 1, hasMore: false },
    pendingInteractions: waiting ? [{ interactionId: 'approval', title: '确认执行' }] : [] };
}
function Viewer({ bridge, sessionId }: { bridge: TaskBridgeClient; sessionId: string }) {
  const card = { id: sessionId, status: 'running', latestVersion: 1 } as AgentSessionCard;
  const { detail: current } = useSessionDetail(bridge, true, sessionId, card);
  const live = useRuntimeEvents(bridge, noop);
  const records = useTurnRecords({ bridge, sessionId, assistantName: 'Assistant' });
  return <><output>{JSON.stringify(current)}</output><aside>{Object.keys(live.bySession).join(',')}</aside>
    {records.render('turn')}</>;
}
async function mount() {
  vi.useFakeTimers(); Socket.instances = []; vi.stubGlobal('WebSocket', Socket);
  const state = { status: 'running', waiting: false, failDetail: false };
  const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    if (String(input).endsWith('/ws-ticket')) return new Response(JSON.stringify({ ok: true, data: { ticket: 'fixture' } }));
    const body = JSON.parse(String(init?.body));
    let data: unknown;
    if (body.method === 'sessionDetail') {
      if (state.failDetail) throw new TypeError('temporary network failure');
      data = detail(body.params.sessionId, state.status, state.waiting);
    } else if (body.method === 'toolExecutions') {
      data = { sessionId: body.params.sessionId, items: [], total: 0, hasMore: false, nextBefore: 0,
        jobs: [{ id: 'job', turnId: 'turn', status: state.status, output: `job-${state.status}` }] };
    } else throw new Error(`Unexpected RPC ${body.method}`);
    return new Response(JSON.stringify({ ok: true, data }));
  });
  const bridge = createHttpBridge('fixture');
  const node = document.body.appendChild(document.createElement('div'));
  const root = createRoot(node);
  cleanups.push(() => { root.unmount(); node.remove(); });
  const render = (id = 'one') => root.render(<Viewer key={id} bridge={bridge} sessionId={id} />);
  await act(async () => render());
  await act(async () => { Socket.instances[0].onopen?.(); await vi.advanceTimersByTimeAsync(150); });
  return { state, node, render, fetchMock };
}
it('restores offline completion, clears stale streaming state and refreshes command jobs', async () => {
  const ui = await mount();
  await act(async () => Socket.instances[0].send('agent.runtime.delta', { sessionId: 'one', turnId: 'turn', text: 'partial' }));
  expect(ui.node.querySelector('aside')?.textContent).toBe('one');
  Socket.instances[0].close();
  ui.state.status = 'completed';
  await act(async () => { await vi.advanceTimersByTimeAsync(800); Socket.instances[1].onopen?.(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(150); });
  expect(ui.node.querySelector('output')?.textContent).toContain('one-completed');
  expect(ui.node.querySelector('aside')?.textContent).toBe('');
  expect(ui.node.textContent).toContain('job-completed');
  expect(ui.node.textContent).not.toContain('job-running');
});
it('restores a confirmation even when the session card has the same status and message version', async () => {
  const ui = await mount();
  Socket.instances[0].close(); ui.state.waiting = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(800); Socket.instances[1].onopen?.(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(150); });
  expect(ui.node.querySelector('output')?.textContent).toContain('确认执行');
});
it('retains visible history during a failed detail refresh and retries', async () => {
  const ui = await mount();
  ui.state.failDetail = true;
  await act(async () => {
    Socket.instances[0].onmessage?.({ data: JSON.stringify({ type: 'resync_required' }) });
    await vi.advanceTimersByTimeAsync(150);
  });
  expect(ui.node.querySelector('output')?.textContent).toContain('one-running');
  ui.state.failDetail = false; ui.state.status = 'completed';
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(ui.node.querySelector('output')?.textContent).toContain('one-completed');
});
it('ignores a late detail response after switching sessions during recovery', async () => {
  const ui = await mount();
  const original = ui.fetchMock.getMockImplementation()!;
  let release!: (response: Response) => void;
  ui.fetchMock.mockImplementation((input, init) => {
    const body = JSON.parse(String(init?.body || '{}'));
    if (body.method === 'sessionDetail' && body.params.sessionId === 'one') {
      return new Promise<Response>(resolve => { release = resolve; });
    }
    return original(input, init);
  });
  await act(async () => {
    Socket.instances[0].onmessage?.({ data: JSON.stringify({ type: 'resync_required' }) });
    await vi.advanceTimersByTimeAsync(150);
  });
  await act(async () => ui.render('two'));
  await act(async () => release(new Response(JSON.stringify({ ok: true, data: detail('one', 'completed') }))));
  expect(ui.node.querySelector('output')?.textContent).toContain('two-running');
  expect(ui.node.querySelector('output')?.textContent).not.toContain('one-completed');
});
