import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { QueueDock } from './QueueDock';
import type { AgentSessionCommand } from '../types';

function makeCmd(id: string, content: string, extra: Partial<AgentSessionCommand> = {}): AgentSessionCommand {
  return {
    id,
    session_id: 's1',
    command_type: 'append_instruction',
    target_agent_id: 'coordinator',
    content,
    status: 'pending',
    delivery: 'queue',
    client_submit_id: `sub-${id}`,
    result: {},
    error: '',
    created_at: '2026-11-24T00:00:00Z',
    updated_at: '2026-11-24T00:00:00Z',
    ...extra,
  };
}

describe('QueueDock', () => {
  it('renders nothing when queue is empty', () => {
    const html = renderToStaticMarkup(<QueueDock commands={[]} running onAction={vi.fn(async () => true)} />);
    expect(html).toBe('');
  });

  it('renders a single queued item directly with edit, remove, and steer controls', () => {
    const html = renderToStaticMarkup(
      <QueueDock commands={[makeCmd('c1', '记得先跑测试')]} running onAction={vi.fn(async () => true)} />,
    );
    expect(html).toContain('记得先跑测试');
    expect(html).not.toContain('1 条排队消息');
    expect(html).toContain('aria-label="编辑排队消息"');
    expect(html).toContain('aria-label="删除排队消息"');
    expect(html).toContain('aria-label="插话发送"');
  });

  it('renders a collapsible count header for multiple queued items', () => {
    const html = renderToStaticMarkup(
      <QueueDock
        commands={[makeCmd('c1', '第一条'), makeCmd('c2', '第二条')]}
        running
        onAction={vi.fn(async () => true)}
      />,
    );
    expect(html).toContain('2 条排队消息');
    expect(html).toContain('aria-expanded="false"');
  });

  it('shows steer badge and hides steer action when already steering, and disables steer when paused', () => {
    const steered = renderToStaticMarkup(
      <QueueDock
        commands={[makeCmd('c1', '立即调整', { delivery: 'steer' })]}
        running
        onAction={vi.fn(async () => true)}
      />,
    );
    expect(steered).toContain('插话');
    expect(steered).not.toContain('aria-label="插话发送"');

    const paused = renderToStaticMarkup(
      <QueueDock commands={[makeCmd('c2', '等继续')]} running={false} onAction={vi.fn(async () => true)} />,
    );
    expect(paused).toContain('仅运行中可插话发送');
  });
});
