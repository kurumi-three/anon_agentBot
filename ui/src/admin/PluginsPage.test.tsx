import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { CommunityPluginPage, PluginConfigModal, PluginInventoryTab, PluginsPage } from './PluginsPage';

const fixture = vi.hoisted(() => ({ values: {} as Record<string, unknown> }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: (_: unknown, path: string) => ({ data: fixture.values[path], loading: false, error: '', reload: vi.fn() }),
}));
vi.mock('./OfficialPlugins', async importOriginal => ({
  ...await importOriginal<typeof import('./OfficialPlugins')>(),
  OfficialPlugins: () => <section data-mock="official" />,
}));

const client = new AdminClient('test-only');

describe('plugin config modal and schema UI', () => {
  beforeEach(() => {
    fixture.values = {};
  });

  it('renders declarative configSchema fields with secret masking and clear option', () => {
    fixture.values['/plugins/github-helper/config'] = {
      id: 'github-helper',
      name: 'GitHub 助手',
      revision: 'rev-1',
      generation: 'gen-1',
      trustPolicy: 'ask',
      storedSecrets: ['token'],
      missingRequired: [],
      values: { token: '', region: 'us', debug: true, limit: 10 },
      fields: [
        { key: 'token', label: 'API Token', type: 'secret', required: true, env: 'GITHUB_TOKEN', hint: '仅授予只读权限' },
        { key: 'region', label: '区域', type: 'select', choices: [{ id: 'cn', label: '国内' }, { id: 'us', label: '海外' }], env: 'DEMO_REGION' },
        { key: 'debug', label: '启用调试日志', type: 'boolean', env: 'DEMO_DEBUG' },
        { key: 'limit', label: '单次上限', type: 'number', env: 'DEMO_LIMIT' },
      ],
    };

    const html = renderToStaticMarkup(
      <PluginConfigModal client={client} pluginId="github-helper" pluginName="GitHub 助手" onClose={() => undefined} onSaved={() => undefined} />,
    );
    expect(html).toContain('配置 · GitHub 助手');
    expect(html).toContain('API Token');
    expect(html).toContain('type="password"');
    expect(html).toContain('已加密保存');
    expect(html).toContain('清除已保存的凭据');
    expect(html).toContain('环境变量 GITHUB_TOKEN');
    expect(html).toContain('国内');
    expect(html).toContain('海外');
    expect(html).toContain('启用调试日志');
    expect(html).toContain('type="number"');
  });

  it('renders empty hint when plugin declares no configSchema', () => {
    fixture.values['/plugins/text-utils/config'] = {
      id: 'text-utils', name: '文本小助手', revision: 'r', generation: 'g',
      trustPolicy: 'ask', storedSecrets: [], missingRequired: [], values: {}, fields: [],
    };
    const html = renderToStaticMarkup(
      <PluginConfigModal client={client} pluginId="text-utils" pluginName="文本小助手" onClose={() => undefined} onSaved={() => undefined} />,
    );
    expect(html).toContain('该插件未声明可配置项');
  });

  it('renders the community page from its own status and configuration', () => {
    fixture.values['/plugins/task-status/page'] = {
      enabled: true, version: '1', hasConfigSchema: true,
      eventSubscriptions: ['agent.runtime.finished'], eventStatus: { text: '<b>最新回执</b>' },
    };
    const html = renderToStaticMarkup(<CommunityPluginPage client={client} page={{
      id: 'community-task-status', owner: 'task-status', group: 'plugins', kind: 'community',
      label: '任务动态', title: '任务动态', description: '后台事件',
    }} />);
    expect(html).toContain('任务结束');
    expect(html).toContain('&lt;b&gt;最新回执&lt;/b&gt;');
    expect(html).toContain('配置</button>');
  });

  it('renders an event-only service receipt as text and shows discarded deliveries', () => {
    fixture.values['/resources/plugins'] = {
      items: [{
        id: 'task-status', enabled: true, tools: [], manifest: {
          id: 'task-status', name: '任务示例', version: '1', permissions: [],
          runtime: { kind: 'http' }, eventSubscriptions: ['agent.runtime.finished'],
        }, eventStatus: { text: '<b>收到任务结果</b>', ok: true, dropped: 2 },
      }],
    };
    const html = renderToStaticMarkup(<PluginsPage client={client} />);
    expect(html).toContain('任务结束');
    expect(html).toContain('&lt;b&gt;收到任务结果&lt;/b&gt;');
    expect(html).toContain('跳过 2 次');
    expect(html).not.toContain('信任策略</button>');
  });

  it('renders DSH-style MCP configuration view with one-click delete and no market shell', () => {
    fixture.values['/resources/plugins'] = {
      items: [{
        id: 'text-utils', enabled: true, digest: 'b'.repeat(64), error: '', busy: false,
        python: 'python', generation: 'c'.repeat(32), trustPolicy: 'auto-read',
        hasConfigSchema: false, missingRequiredConfig: [], skillCount: 1, skillFiles: ['SKILL.md'],
        tools: [],
        manifest: {
          id: 'text-utils', name: '文本小助手', version: '1.0.0', description: '统计文本',
          permissions: ['仅处理文本'], runtime: { kind: 'python-stdio', entry: 'server.py' },
        },
      }],
      defaultPython: '', isolation: { mode: 'trusted', runtime: '', available: true, reason: '' },
    };
    const html = renderToStaticMarkup(<PluginsPage client={client} />);
    expect(html).toContain('插件与 MCP');
    expect(html).toContain('MCP 服务与社区插件');
    expect(html).toContain('插件配置');
    expect(html).toContain('插件列表');
    expect(html).not.toContain('aria-label="插件只读清单"');
    expect(html).toContain('导入 MCP JSON');
    expect(html).toContain('>删除</button>');
    expect(html).not.toContain('发现插件');
    expect(html).not.toContain('插件源');
  });

  it('renders read-only plugin inventory grouped by MCP, official extensions and core services', () => {
    const html = renderToStaticMarkup(<PluginInventoryTab
      loading={false}
      error=""
      query=""
      onReload={() => undefined}
      data={{
        core: [{ id: 'builtin.memory', name: '记忆与对话召回', description: '管理 Markdown 长期记忆与过往对话检索。', state: 'running', running: true, error: '' }],
        official: [{
          id: 'builtin.gal', title: '游戏陪玩', version: '0.3.0', installed: false, onDisk: false, bundled: true, installable: true,
          archive: 'personai-plugin-gal-0.3.0.zip', load: 'not-installed', reason: '', source: '', restartPending: false,
          lifecycle: { state: 'disabled', error: '' }, warnings: [], data: [],
        }],
        mcp: [{
          id: 'demo-mcp', name: 'Demo MCP', version: '1.0.0', description: '测试服务',
          runtimeKind: 'command-stdio', transport: '', enabled: true, connected: true, devLink: false,
          trustPolicy: 'auto-read', toolCount: 2, tools: ['read_doc', 'list_docs'], skillCount: 1, error: '',
        }],
      }}
    />);
    expect(html).toContain('Demo MCP');
    expect(html).toContain('read_doc, list_docs');
    expect(html).toContain('游戏陪玩');
    expect(html).toContain('内置核心宿主服务（1 项 · 只读）');
    expect(html).toContain('记忆与对话召回');
  });
});
