// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, vi } from 'vitest';
import type { TaskBridgeClient } from '../bridge';
import type { ScheduledJob } from '../types';
import { TasksPage } from './TasksPage';

const sampleJob: ScheduledJob = {
  id: 'job-1',
  name: '每日项目早报',
  enabled: true,
  schedule: { kind: 'daily', at: '09:00' },
  action: { kind: 'task', title: '每日项目早报', desc: '检查 git 状态与今日待办' },
  lastRunAt: '',
  nextRunAt: '2026-11-27T09:00:00',
  createdAt: '2026-11-26T08:00:00',
};

describe('TasksPage (定时委托 Automations)', () => {
  it('loads scheduled jobs, creates from quick template, toggles, and jumps to session on run-now', async () => {
    let jobs: ScheduledJob[] = [sampleJob];
    const bridge = {
      scheduledJobs: vi.fn(async () => ({ ok: true, jobs })),
      saveScheduledJob: vi.fn(async draft => {
        const created: ScheduledJob = {
          id: 'job-2',
          name: draft.name,
          enabled: true,
          schedule: draft.schedule,
          action: draft.action,
          lastRunAt: '',
          nextRunAt: '2026-11-26T12:00:00',
          createdAt: '2026-11-26T11:00:00',
        };
        jobs = [...jobs, created];
        return { ok: true, job: created, jobs };
      }),
      toggleScheduledJob: vi.fn(async (jobId: string, enabled: boolean) => {
        jobs = jobs.map(item => (item.id === jobId ? { ...item, enabled } : item));
        return { ok: true, jobs };
      }),
      removeScheduledJob: vi.fn(async (jobId: string) => {
        jobs = jobs.filter(item => item.id !== jobId);
        return { ok: true, jobs };
      }),
      runScheduledJobNow: vi.fn(async () => ({
        ok: true,
        kind: 'task' as const,
        jobs,
        sessionId: 'session-auto-1',
        message: '已启动任务',
      })),
    } as unknown as TaskBridgeClient;

    const onOpenSession = vi.fn();
    const onNotice = vi.fn();
    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);

    try {
      await act(async () => {
        root.render(
          <TasksPage
            bridge={bridge}
            tasks={[]}
            ready={true}
            onStart={vi.fn()}
            onStop={vi.fn()}
            onRemove={vi.fn()}
            onOpenSession={onOpenSession}
            onNotice={onNotice}
          />,
        );
      });

      expect(host.textContent).toContain('每日项目早报');
      expect(host.textContent).toContain('每天 09:00');

      // Clicking a card description opens the editor with full content
      const firstDesc = host.querySelector<HTMLParagraphElement>('.automation-card-desc')!;
      await act(async () => {
        firstDesc.click();
      });
      const editorTextarea = host.querySelector<HTMLTextAreaElement>('.automation-editor textarea');
      expect(editorTextarea?.value).toBe('检查 git 状态与今日待办');
      const cancelBtn = Array.from(host.querySelectorAll<HTMLButtonElement>('.automation-editor-actions button')).find(
        btn => btn.textContent?.includes('取消'),
      )!;
      await act(async () => {
        cancelBtn.click();
      });

      // Click quick template "久坐喝水提醒" and save it
      const waterTpl = Array.from(host.querySelectorAll<HTMLButtonElement>('.automation-tpl-chip')).find(btn =>
        btn.textContent?.includes('久坐喝水提醒'),
      )!;
      await act(async () => {
        waterTpl.click();
      });
      const saveBtn = Array.from(host.querySelectorAll<HTMLButtonElement>('.automation-editor-actions button')).find(
        btn => btn.textContent?.includes('保存定时委托'),
      )!;
      await act(async () => {
        saveBtn.click();
      });
      expect(bridge.saveScheduledJob).toHaveBeenCalledTimes(1);
      expect(host.textContent).toContain('久坐喝水提醒');

      // Toggle first job off
      const switches = host.querySelectorAll<HTMLButtonElement>('button[role="switch"]');
      await act(async () => {
        switches[0].click();
      });
      expect(bridge.toggleScheduledJob).toHaveBeenCalledWith('job-1', false);

      // Run first job immediately -> navigates to spawned session
      const runNowBtn = Array.from(host.querySelectorAll<HTMLButtonElement>('.space-task-actions button')).find(btn =>
        btn.textContent?.includes('立即运行'),
      )!;
      await act(async () => {
        runNowBtn.click();
      });
      expect(bridge.runScheduledJobNow).toHaveBeenCalledWith('job-1');
      expect(onOpenSession).toHaveBeenCalledWith('session-auto-1');
    } finally {
      await act(async () => {
        root.unmount();
      });
      host.remove();
    }
  });
});
