import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { ArchivedSessionsPage } from './ArchivedSessionsPage';

const fixture = vi.hoisted(() => ({ data: undefined as unknown }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: () => ({
    data: fixture.data,
    loading: false,
    error: '',
    reload: vi.fn(),
    setData: vi.fn(),
  }),
}));

const client = new AdminClient('test-only');

describe('ArchivedSessionsPage', () => {
  beforeEach(() => {
    fixture.data = undefined;
  });

  it('renders archived sessions with workspace pills and unarchive actions', () => {
    fixture.data = {
      items: [
        {
          id: 'sess-1',
          title: '整理发布清单',
          kind: 'chat',
          status: 'completed',
          workspaceRoot: 'E:\\projects\\DemoApp',
          workspaceName: 'DemoApp',
          archivedAt: '2026-11-23T08:30:00Z',
          updatedAt: '2026-11-23T08:00:00Z',
        },
        {
          id: 'sess-2',
          title: '历史无工作区对话',
          kind: 'task',
          status: 'completed',
          workspaceRoot: '',
          workspaceName: '',
          archivedAt: '2026-11-22T10:00:00Z',
          updatedAt: '2026-11-22T09:00:00Z',
        },
      ],
    };

    const html = renderToStaticMarkup(<ArchivedSessionsPage client={client} />);
    expect(html).toContain('已归档会话');
    expect(html).toContain('整理发布清单');
    expect(html).toContain('DemoApp');
    expect(html).toContain('未绑定工作区');
    expect(html.match(/>取消归档</g)).toHaveLength(2);
  });

  it('renders empty state when archive is empty', () => {
    fixture.data = { items: [] };
    const html = renderToStaticMarkup(<ArchivedSessionsPage client={client} />);
    expect(html).toContain('暂无已归档会话');
    expect(html).not.toContain('>取消归档<');
  });
});
