// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { OfficialPlugins, officialState, type OfficialPlugin } from './OfficialPlugins';

const fixture = vi.hoisted(() => ({ values: {} as Record<string, unknown> }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: (_: unknown, path: string) => ({ data: fixture.values[path], loading: false, error: '', reload: vi.fn() }),
}));
const client = new AdminClient('test-only');

const base: OfficialPlugin = {
  id: 'builtin.gal', title: '游戏陪玩', version: '0.3.0', installed: true, onDisk: true, bundled: true, installable: true,
  archive: 'personai-plugin-gal-0.3.0.zip', load: 'loaded', reason: '', source: 'installed', restartPending: false,
  lifecycle: { state: 'running', error: '' }, warnings: [], data: [],
};

const mount = async (node: React.ReactNode) => {
  const host = document.createElement('div');
  const root = createRoot(host);
  await act(async () => root.render(node));
  return { host, root };
};
const click = async (host: HTMLElement, find: (b: HTMLButtonElement) => boolean) => {
  const button = Array.from(host.querySelectorAll('button')).find(find);
  if (!button) throw new Error('button not found');
  await act(async () => button.click());
};
const openDetail = (host: HTMLElement, title: string) =>
  click(host, b => b.getAttribute('aria-label') === `${title} 详情`);

describe('official plugin cards', () => {
  beforeEach(() => { fixture.values = {}; });

  it('shows a yellow environment badge and the self-check message', () => {
    fixture.values['/resources/official-plugins'] = { items: [{ ...base, warnings: [
      { code: 'printwindow_unavailable', message: '缺少 Microsoft Visual C++ 运行库（MFC），后台窗口截图不可用。' }] }] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).toContain('status-badge warn'); expect(html).toContain('环境提示');
    expect(html).toContain('data-warning="printwindow_unavailable"');
    expect(html).toContain('缺少 Microsoft Visual C++ 运行库');
    expect(html).toContain('运行中');
  });

  it('places uninstall beside the config toggle on installed cards instead of inside the form', async () => {
    fixture.values['/resources/official-plugins'] = { items: [base] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).not.toContain('环境提示');
    expect(html).toContain('>卸载</button>');
    expect(html).not.toContain('卸载这个扩展');
    const { host, root } = await mount(<OfficialPlugins client={client} />);
    try {
      const trailingButtons = Array.from(host.querySelectorAll('.dsh-pcard-trailing button')).map(b => b.textContent);
      expect(trailingButtons).toEqual(['卸载', '详情']);
      await openDetail(host, '游戏陪玩');
      expect(host.textContent).not.toContain('卸载这个扩展');
    } finally {
      await act(async () => root.unmount());
    }
  });

  it('collapses uninstalled extensions under available details with install and local-file options', () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, id: 'builtin.qq', title: 'QQ 连接', installed: false, onDisk: false, load: 'not-installed', lifecycle: { state: 'disabled', error: '' } },
      { ...base, installed: false, onDisk: false, bundled: false, load: 'not-installed', lifecycle: { state: 'disabled', error: '' } }] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).toContain('当前没有已安装的功能扩展');
    expect(html).toContain('可安装的功能扩展（2 个）');
    expect(html).toContain('>安装</button>');
    expect(html).toContain('从本地文件安装');
    expect(html).toContain('>下载安装</button>');
  });

  it('explains a download install inside the expanded card, not when collapsed', async () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, installed: false, onDisk: false, bundled: false, load: 'not-installed' }] };
    expect(renderToStaticMarkup(<OfficialPlugins client={client} />)).not.toContain('自动下载与当前版本匹配');
    const { host, root } = await mount(<OfficialPlugins client={client} />);
    try {
      await openDetail(host, '游戏陪玩');
      expect(host.textContent).toContain('自动下载与当前版本匹配的官方扩展包');
    } finally {
      await act(async () => root.unmount());
    }
  });

  it('disables installation when this build cannot run the extension', async () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, installed: false, onDisk: false, bundled: false, installable: false,
        load: 'unavailable', reason: '当前程序构建缺少扩展依赖' }] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).toContain('disabled="">下载安装</button>');
    expect(html).not.toContain('自动下载与当前版本匹配');
    const { host, root } = await mount(<OfficialPlugins client={client} />);
    try {
      await openDetail(host, '游戏陪玩');
      expect(host.textContent).toContain('当前程序构建缺少扩展依赖');
    } finally {
      await act(async () => root.unmount());
    }
  });

  it('downloads from the install button, reports failure and allows retry', async () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, installed: false, onDisk: false, bundled: false, load: 'not-installed' }] };
    const request = vi.spyOn(client, 'request')
      .mockResolvedValueOnce({ state: 'failed', error: '网络暂时不可用' })
      .mockResolvedValueOnce({ state: 'completed', result: { message: '已安装，重启 PersonAI 后生效。' } });
    const { host, root } = await mount(<OfficialPlugins client={client} />);
    try {
      const installButton = () => Array.from(host.querySelectorAll('button')).find(b => b.textContent === '下载安装')!;
      await act(async () => installButton().click());
      expect(request).toHaveBeenCalledWith('/actions', 'POST', { action: 'official.install', id: base.id });
      expect(host.textContent).toContain('网络暂时不可用');
      expect(installButton().disabled).toBe(false);
      await act(async () => installButton().click());
      expect(host.textContent).toContain('已安装，重启 PersonAI 后生效。');
      expect(host.textContent).not.toContain('网络暂时不可用');
    } finally {
      await act(async () => root.unmount());
      request.mockRestore();
    }
  });

  it('offers deleting kept data only after uninstall, on the detail page', async () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, id: 'builtin.qq', title: 'QQ 连接', installed: false, onDisk: false, load: 'not-installed',
        lifecycle: { state: 'disabled', error: '' }, data: ['qq-channel.json', 'qq-channel.db'] }] };
    expect(renderToStaticMarkup(<OfficialPlugins client={client} />)).not.toContain('删除插件数据');
    const { host, root } = await mount(<OfficialPlugins client={client} />);
    try {
      await openDetail(host, 'QQ 连接');
      expect(host.textContent).toContain('删除插件数据');
      expect(host.textContent).toContain('qq-channel.json');
    } finally {
      await act(async () => root.unmount());
    }
  });

  it('puts a rejected install in the attention bar with its reason and a repair', () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, id: 'builtin.qq', title: 'QQ 连接', load: 'rejected', reason: '文件与官方目录不符：plugin.py',
        lifecycle: { state: 'disabled', error: '' } }] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).toContain('dsh-attention');
    expect(html).toContain('安装内容无效'); expect(html).toContain('文件与官方目录不符');
    expect(html).not.toContain('重启后生效');
    // Repair in place from the shipped package (same version, files replaced), with uninstall next to it.
    expect(html).toContain('>重新安装</button>');
    expect(html).toContain('>卸载</button>');
  });

  it('collapses several broken extensions into one summary that opens the list', async () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, id: 'builtin.qq', title: 'QQ 连接', load: 'rejected', reason: '缺少文件：bursts.py' },
      { ...base, id: 'builtin.bilibili', title: 'B站深度互动', load: 'rejected', reason: '文件与官方目录不符：package.py' }] };
    const { host, root } = await mount(<OfficialPlugins client={client} />);
    try {
      expect(host.textContent).toContain('2 项需要处理');
      expect(host.textContent).toContain('影响：QQ 连接、B站深度互动');
      expect(host.textContent).not.toContain('缺少文件：bursts.py');
      await click(host, b => b.className === 'dsh-attention-summary');
      expect(host.textContent).toContain('缺少文件：bursts.py');
      expect(host.textContent).toContain('文件与官方目录不符：package.py');
    } finally {
      await act(async () => root.unmount());
    }
  });

  it('allows downloading a repair and hides repair once a reinstall is pending', () => {
    const rejected = { ...base, id: 'builtin.qq', title: 'QQ 连接', load: 'rejected', reason: 'x',
      lifecycle: { state: 'disabled', error: '' } };
    fixture.values['/resources/official-plugins'] = { items: [{ ...rejected, bundled: false }] };
    expect(renderToStaticMarkup(<OfficialPlugins client={client} />)).toContain('>重新安装</button>');
    fixture.values['/resources/official-plugins'] = { items: [{ ...rejected, restartPending: true }] };
    expect(renderToStaticMarkup(<OfficialPlugins client={client} />)).not.toContain('>重新安装</button>');
  });

  it('hides the old verdict once a reinstall waits for the restart', () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, id: 'builtin.qq', title: 'QQ 连接', load: 'rejected', reason: '文件与官方目录不符：plugin.py',
        restartPending: true, lifecycle: { state: 'disabled', error: '' } }] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).toContain('已安装，重启后生效'); expect(html).not.toContain('文件与官方目录不符');
  });

  it('names each state, restart pending first', () => {
    expect(officialState({ ...base, restartPending: true, onDisk: true, load: 'not-installed' }).label).toBe('已安装，重启后生效');
    expect(officialState({ ...base, restartPending: true, onDisk: false }).label).toBe('已卸载，重启后生效');
    expect(officialState({ ...base, load: 'outdated' }).label).toBe('需要更新');
    expect(officialState({ ...base, load: 'rejected' }).tone).toBe('bad');
    expect(officialState({ ...base, lifecycle: { state: 'disabled', error: '' } }).label).toBe('已安装，未启用');
  });

  it('expands the declared config in place inside a loaded PluginCard without leaving the list', async () => {
    fixture.values['/resources/official-plugins'] = { items: [
      base,
      { ...base, id: 'builtin.qq', title: 'QQ 连接', restartPending: true },
    ] };
    const pages = [
      { id: 'gal', owner: 'builtin.gal', group: 'system', label: '游戏陪玩', title: '游戏陪玩', description: '', settings: 'gal', panels: [], statusText: {} },
      { id: 'qq', owner: 'builtin.qq', group: 'system', label: '外部连接', title: '外部连接 · QQ', description: '', settings: 'qq', panels: [], statusText: {} },
    ];
    const listHtml = renderToStaticMarkup(<OfficialPlugins client={client} pluginPages={pages} />);
    expect(listHtml).not.toContain('data-plugin-config');
    const { host, root } = await mount(<OfficialPlugins client={client} pluginPages={pages} />);
    try {
      await openDetail(host, '游戏陪玩');
      expect(host.querySelector('[data-plugin-config="gal"]')).not.toBeNull();
      expect(host.textContent).not.toContain('运行信息与管理');
      // Sibling cards remain visible right below in the same accordion list (no back button needed).
      expect(host.querySelector('[data-plugin="builtin.qq"]')).not.toBeNull();
      await openDetail(host, 'QQ 连接');
      expect(host.querySelector('[data-plugin-config]')).toBeNull();
      expect(host.textContent).toContain('重启桌宠后即可展开配置');
    } finally {
      await act(async () => root.unmount());
    }
  });
});
