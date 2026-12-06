// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import { TurnDiagnostics } from './TurnDiagnostics';
import type { TurnDiagnostics as Report } from '../lib/diagnostics';
import type { TaskBridgeClient } from '../bridge';

const cleanup: Array<() => void> = [];
afterEach(() => {
  act(() => cleanup.splice(0).forEach(fn => fn()));
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const report: Report = {
  schemaVersion: 1,
  sessionId: 's',
  turnId: 't',
  status: 'completed',
  collectedAt: 'now',
  startedAt: null,
  completedAt: null,
  durationMs: 5000,
  firstOutputMs: 3200,
  modelSteps: 2,
  hasTiming: true,
  phases: {
    model: { durationMs: 2000, completed: 1, unfinished: 1 },
    tools: { durationMs: 3000, completed: 1, unfinished: 0 },
  },
  tools: [{ name: 'web_search', status: 'completed', calls: 2, durationMs: 4000, unknownDurations: 0 }],
  timingSemantics: 'overlap',
};

async function mount(read: () => Promise<Report | null>, running = false) {
  const listeners = new Set<(event: { type: string }) => void>();
  const exportReport = vi.fn().mockResolvedValue({ ok: true });
  const bridge = {
    turnDiagnostics: read,
    exportTurnDiagnostics: exportReport,
    subscribeAgentEvents: (fn: (event: { type: string }) => void) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  } as unknown as TaskBridgeClient;
  const element = document.createElement('div');
  document.body.appendChild(element);
  const root = createRoot(element);
  const render = async (turnId = 't', isRunning = running) => {
    await act(async () =>
      root.render(<TurnDiagnostics bridge={bridge} sessionId="s" turnId={turnId} running={isRunning} label="5s" />),
    );
  };
  await render();
  const openPopover = async () => {
    const trigger = element.querySelector<HTMLButtonElement>('button.turn-diag-trigger');
    expect(trigger).toBeTruthy();
    await act(async () => trigger!.click());
  };
  cleanup.push(() => {
    root.unmount();
    element.remove();
  });
  return { element, exportReport, listeners, render, root, openPopover };
}

it('stays collapsed as a compact pill until clicked, then shows measurements and exports', async () => {
  const read = vi.fn(async () => report);
  const view = await mount(read);
  // Lazy-load: no diagnostic IPC until user clicks the pill.
  expect(read).not.toHaveBeenCalled();
  expect(document.body.querySelector('.turn-diag-popover')).toBeNull();

  await view.openPopover();
  const dialog = document.body.querySelector('.turn-diag-popover');
  expect(dialog).toBeTruthy();
  expect(dialog!.textContent).toContain('总耗时 5.00 秒');
  expect(dialog!.textContent).toContain('首次答复 3.20 秒');
  expect(dialog!.textContent).toContain('1 段尚无结束记录');

  const exportBtn = Array.from(dialog!.querySelectorAll('button')).find(b => b.textContent?.includes('导出诊断'));
  expect(exportBtn).toBeTruthy();
  await act(async () => exportBtn!.click());
  expect(view.exportReport).toHaveBeenCalledWith('s', 't');
});

it('keeps saved data through a failed resync and supports retry', async () => {
  const read = vi.fn().mockResolvedValueOnce(report).mockRejectedValueOnce(new Error()).mockResolvedValue(report);
  const view = await mount(read);
  await view.openPopover();
  await act(async () => view.listeners.forEach(fn => fn({ type: 'bridge.resync' })));
  const dialog = document.body.querySelector('.turn-diag-popover')!;
  expect(dialog.textContent).toContain('总耗时 5.00 秒');
  expect(dialog.textContent).toContain('耗时记录读取失败');
  await act(async () =>
    Array.from(dialog.querySelectorAll('button')).find(button => button.textContent === '重试')?.click(),
  );
  expect(dialog.textContent).not.toContain('读取失败');
});

it('cleans polling and ignores a late response from a replaced turn', async () => {
  vi.useFakeTimers();
  let late: (value: Report) => void = () => undefined;
  const read = vi
    .fn()
    .mockImplementationOnce(() => new Promise<Report>(resolve => { late = resolve; }))
    .mockResolvedValue({ ...report, turnId: 'new', durationMs: 7000 });
  const view = await mount(read, true);
  await view.openPopover();
  await view.render('new', false);
  await act(async () => late(report));
  const dialog = document.body.querySelector('.turn-diag-popover')!;
  expect(dialog.textContent).toContain('总耗时 7.00 秒');
  await act(async () => vi.advanceTimersByTimeAsync(5000));
  expect(read).toHaveBeenCalledTimes(2);
});
