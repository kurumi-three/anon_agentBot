import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { BackupPage, DiagnosticsPage, PacksPage, ProjectsPage } from './ResourcePages';

const fixture = vi.hoisted(() => ({ values: {} as Record<string, unknown> }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: (_: unknown, path: string) => ({ data: fixture.values[path], loading: false, error: '', reload: vi.fn() }),
}));
vi.mock('./actions', () => ({
  useAdminAction: () => ({ busy: false, message: '', error: false, run: vi.fn(), report: vi.fn() }),
  ActionStatus: () => null,
}));
const client = new AdminClient('test-only');

describe('resource pages present human-readable controls', () => {
  beforeEach(() => { fixture.values = {}; });

  it('shows project name, current status and actions without dumping records', () => {
    fixture.values['/resources/projects'] = { revision: 'secret-revision', items: [{ id: 'p1', name: '项目甲', path: 'E:/project', createdAt: '', is_active: true }] };
    const html = renderToStaticMarkup(<ProjectsPage client={client} />);
    expect(html).toContain('项目甲'); expect(html).toContain('当前项目'); expect(html).toContain('移除登记');
    expect(html).not.toContain('secret-revision'); expect(html).not.toContain('json-view');
  });

  it('shows pack counts and enable controls', () => {
    fixture.values['/resources/packs'] = { revision: 'secret-revision', items: [{ id: 'p', name: '资料包', description: '用途说明', version: '1', enabled: false, keywords: ['写作'], directory: 'writing', knowledge_count: 3, skill_count: 2 }] };
    const html = renderToStaticMarkup(<PacksPage client={client} />);
    expect(html).toContain('3 份资料'); expect(html).toContain('2 个工作步骤'); expect(html).toContain('已停用'); expect(html).toContain('>启用</button>');
    expect(html).not.toContain('knowledge_count');
  });

  it('offers manual backup without storage scans or data reset', () => {
    const html = renderToStaticMarkup(<BackupPage client={client} />);
    expect(html).toContain('下载备份');
    expect(html).not.toContain('总占用'); expect(html).not.toContain('清空');
  });

  it('shows disabled services and retry errors without object text', () => {
    fixture.values['/resources/diagnostics'] = {
      data_dir: 'E:/data', active_workspace: { configured: false },
      agentApi: { state: 'running', running: true, host: '127.0.0.1', port: 8765 },
      pluginCards: [{ owner: 'builtin.qq', title: 'QQ', page: 'qq', status: { state: 'disabled', running: false }, statusText: {} },
        { owner: 'builtin.demo', title: '演示连接', page: 'demo', status: { state: 'failed', error: 'unreachable' },
          statusText: { unreachable: '演示插件自己的说明' } }],
      memory: { state: 'running', running: true, accepting: true, activeJobs: 0, recentFailures: 2, lastFailure: 'ReadTimeout' },
      code_watcher: { enabled: true, runtime: { running: true }, context: { exists: true, changed_files_count: 2 } },
      vision_watcher: { enabled: true, interval_seconds: 30, runtime: { lastError: '模型配置缺失', consecutiveFailures: 3, retryDelaySeconds: 60 }, context: { exists: false } },
    };
    let html = renderToStaticMarkup(<DiagnosticsPage client={client} />);
    expect(html).toContain('记忆服务'); expect(html).toContain('2 次（ReadTimeout）'); expect(html).not.toContain('启停异常');
    (fixture.values['/resources/diagnostics'] as { memory: unknown }).memory = { state: 'failed', running: false, error: 'memory_lifecycle', accepting: false, activeJobs: 0, recentFailures: 0, lastFailure: '' };
    html = renderToStaticMarkup(<DiagnosticsPage client={client} />);
    expect(html).toContain('记忆服务启停异常'); expect(html).not.toContain('memory_lifecycle');
    expect(html).toContain('本机管理服务'); expect(html).toContain('未启用'); expect(html).toContain('模型配置缺失'); expect(html).toContain('连续失败'); expect(html).toContain('重试等待');
    expect(html).not.toContain('[object Object]'); expect(html).not.toContain('consecutiveFailures');
    // A plugin's card uses the plugin's own words for its codes (decision 0017)
    expect(html).toContain('演示连接'); expect(html).toContain('演示插件自己的说明'); expect(html).not.toContain('>unreachable<');
    // Without plugins there is no plugin card, and no QQ card in particular
    (fixture.values['/resources/diagnostics'] as { pluginCards: unknown }).pluginCards = [];
    html = renderToStaticMarkup(<DiagnosticsPage client={client} />);
    expect(html).not.toContain('data-plugin-card'); expect(html).not.toContain('QQ');
  });

  it('gives useful empty states', () => {
    fixture.values['/resources/projects'] = { items: [], revision: '' };
    fixture.values['/resources/packs'] = { items: [], revision: '' };
    expect(renderToStaticMarkup(<ProjectsPage client={client} />)).toContain('还没有项目');
    expect(renderToStaticMarkup(<PacksPage client={client} />)).toContain('还没有本地知识包');

  });
});
