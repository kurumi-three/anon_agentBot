import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { ConfigPage } from './ManagementPages';

// A plugin page (decision 0017): the core draws the plugin's settings section,
// then only the panels it knows by name.
const fixture = vi.hoisted(() => ({ values: {} as Record<string, unknown> }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: (_: unknown, path: string) => ({ data: fixture.values[path], loading: false, error: '', reload: vi.fn() }),
}));
vi.mock('./actions', () => ({
  useAdminAction: () => ({ busy: false, message: '', error: false, run: vi.fn(), report: vi.fn() }),
  ActionStatus: () => null,
}));
vi.mock('./QQEmojiLibrary', () => ({ QQEmojiLibrary: () => <section data-panel="qq-emoji">表情库面板</section> }));
const client = new AdminClient('test-only');

describe('plugin admin pages', () => {
  beforeEach(() => {
    fixture.values = {
      '/config/qq': { section: 'qq', revision: 'r', fields: [{ key: 'enabled', label: '启用 QQ 接入', default: false, kind: 'boolean' }],
        values: { enabled: false }, applyHint: '', status: { state: 'failed', error: 'unreachable' } },
    };
  });

  it('draws the declared core panels and the plugin\'s own status words', () => {
    const html = renderToStaticMarkup(<ConfigPage client={client} section="qq" title="外部连接 · QQ" panels={['qq-emoji']}
      statusText={{ unreachable: '连不上接入端' }} />);
    expect(html).toContain('启用 QQ 接入');
    expect(html).toContain('data-panel="qq-emoji"');
    expect(html).toContain('连不上接入端');
  });

  it('draws nothing for a panel it does not know, and no panel unless one is declared', () => {
    const unknown = renderToStaticMarkup(<ConfigPage client={client} section="qq" title="x" panels={['__proto__', 'constructor', 'evil']} />);
    expect(unknown).not.toContain('data-panel');
    expect(renderToStaticMarkup(<ConfigPage client={client} section="qq" title="x" />)).not.toContain('data-panel');
  });

  it('renders tool choices with quick presets and collapsible fine-tuning', () => {
    fixture.values['/config/qq'] = {
      section: 'qq', revision: 'r', applyHint: '',
      fields: [{
        key: 'friend_tools', label: '好友可用的工具', default: [], kind: 'tool-choices',
        choices: [
          { id: 'web_search', label: 'web_search' },
          { id: 'recall_memory', label: 'recall_memory' },
          { id: 'run_command', label: 'run_command', disabled: true },
        ],
      }],
      values: { friend_tools: [] },
    };
    const html = renderToStaticMarkup(<ConfigPage client={client} section="qq" title="外部连接 · QQ" />);
    expect(html).toContain('仅纯聊天');
    expect(html).toContain('全部安全工具');
    expect(html).toContain('tool-choice-advanced');
    expect(html).toContain('联网搜索');
    expect(html).toContain('回忆过往对话');
    expect(html).toContain('另有 1 个工具涉及本地文件、命令或屏幕');
  });

  it('embeds saved directory approval rules inside the execution settings page', () => {
    fixture.values['/config/execution'] = {
      section: 'execution', revision: 'r', applyHint: '',
      fields: [{ key: 'tools.maxRounds', label: '单轮最多工具步数', default: 8, kind: 'number' }],
      values: { 'tools.maxRounds': 8 },
    };
    fixture.values['/approval-rules'] = {
      items: [{ id: 1, revision: 1, session_id: null, session_title: null, root: 'demo', directory: 'E:/demo/docs', tool: 'write_file', effect: 'allow' }],
    };
    const html = renderToStaticMarkup(<ConfigPage client={client} section="execution" title="执行与权限" />);
    expect(html).toContain('已保存的目录授权');
    expect(html).toContain('写入文件（含覆盖）');
    expect(html).toContain('E:/demo/docs');
  });
});
