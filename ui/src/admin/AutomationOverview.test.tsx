import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { AutomationOverview } from './AutomationOverview';

const fixture = vi.hoisted(() => ({ values: {} as Record<string, unknown> }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: (_: unknown, path: string) => ({
    data: fixture.values[path],
    loading: false,
    error: '',
    reload: vi.fn(),
  }),
}));

const client = new AdminClient('test-only');

describe('AutomationOverview control deck', () => {
  beforeEach(() => {
    fixture.values = {};
  });

  it('shows automation status tiles, daily preset CTA, and inline plugin trust selectors', () => {
    fixture.values['/resources/projects'] = {
      items: [
        { id: 'ws-1', name: 'DemoRepo', path: 'E:\\demo', is_active: true },
        { id: 'ws-2', name: 'OtherRepo', path: 'E:\\other', is_active: false },
      ],
    };
    fixture.values['/resources/plugins'] = {
      items: [
        {
          id: 'mcp-notes',
          enabled: true,
          generation: 'gen-1',
          trustPolicy: 'auto-read',
          manifest: { name: '笔记工具', version: '1.2.0' },
        },
        {
          id: 'mcp-off',
          enabled: false,
          generation: 'gen-2',
          trustPolicy: 'ask',
          manifest: { name: '未启用工具', version: '0.1.0' },
        },
      ],
    };
    fixture.values['/config/memory'] = {
      revision: 'rev-mem',
      values: { autoMemoryEnabled: true, conversationHabitsEnabled: false },
    };
    fixture.values['/config/conversation-memory'] = {
      revision: 'rev-compact',
      values: { summaryEnabled: true },
    };
    fixture.values['/config/behavior'] = {
      revision: 'rev-beh',
      values: { 'deskNotes.enabled': false, 'notifications.enabled': true },
    };

    const html = renderToStaticMarkup(<AutomationOverview client={client} />);
    expect(html).toContain('自动化与执行');
    expect(html).toContain('一键开启日常自动');
    expect(html).toContain('DemoRepo');
    expect(html).toContain('部分未开启');
    expect(html).toContain('1 / 1 自动');
    expect(html).toContain('已启用插件快捷授权');
    expect(html).toContain('笔记工具');
    expect(html).toContain('只读自动允许');
    expect(html).not.toContain('未启用工具');
  });

  it('shows ready state when all daily automation switches are already enabled', () => {
    fixture.values['/resources/projects'] = { items: [] };
    fixture.values['/resources/plugins'] = { items: [] };
    fixture.values['/config/memory'] = {
      revision: 'r1',
      values: { autoMemoryEnabled: true, conversationHabitsEnabled: true, autoCommitMemory: true },
    };
    fixture.values['/config/conversation-memory'] = {
      revision: 'r2',
      values: { summaryEnabled: true },
    };
    fixture.values['/config/behavior'] = {
      revision: 'r3',
      values: { 'deskNotes.enabled': true, 'notifications.enabled': true },
    };

    const html = renderToStaticMarkup(<AutomationOverview client={client} />);
    expect(html).toContain('日常自动已就绪');
    expect(html).toContain('自动运行中');
    expect(html).toContain('已开启');
    expect(html).toContain('暂无启用插件');
    expect(html).not.toContain('已启用插件快捷授权');
  });
});
