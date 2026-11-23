import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { formatUpgradeResult, PluginConfigModal, PluginsPage } from './PluginsPage';

const fixture = vi.hoisted(() => ({ values: {} as Record<string, unknown> }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: (_: unknown, path: string) => ({ data: fixture.values[path], loading: false, error: '', reload: vi.fn() }),
}));
vi.mock('./OfficialPlugins', () => ({ OfficialPlugins: () => <section data-mock="official" /> }));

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

  it('renders market view cleanly alongside official plugins and offers in-place upgrade', () => {
    fixture.values['/resources/market'] = {
      items: [{
        id: 'text-utils', name: '文本小助手', version: '2.0.0', description: '统计文本',
        author: 'PersonAI', category: '文本工具', format: 'personai-python-stdio-v1',
        compatible: true, builtin: true, homepage: '', sha256: 'a'.repeat(64),
        permissions: ['仅处理文本'], runtime: { kind: 'python-stdio', entry: 'server.py' },
      }],
      revision: 'rev-market', source: '', updatedAt: null,
    };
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
    expect(html).toContain('插件市场');
    expect(html).toContain('导入 MCP JSON');
    expect(html).toContain('更新到 v2.0.0');
    expect(html).toContain('可原地更新到 v2.0.0');
  });

  it('formats structured upgrade diff summaries clearly', () => {
    const text = formatUpgradeResult({
      message: '插件已更新，请查看变更后重新确认启用。',
      previousVersion: '1.0.0',
      version: '2.0.0',
      changes: {
        permissionsChanged: true,
        skillsChanged: true,
        tools: { added: ['new_tool'], removed: [], changed: ['old_tool'] },
      },
    });
    expect(text).toContain('v1.0.0 → v2.0.0');
    expect(text).toContain('权限说明变更');
    expect(text).toContain('内嵌 Skill 变更');
    expect(text).toContain('新增工具 new_tool');
    expect(text).toContain('工具说明变更 old_tool');
  });
});
