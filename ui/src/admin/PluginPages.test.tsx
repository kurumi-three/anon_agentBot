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
});
