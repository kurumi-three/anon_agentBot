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
  id: 'builtin.gal', title: '游戏陪玩', version: '0.3.0', installed: true, onDisk: true, bundled: true,
  archive: 'personai-plugin-gal-0.3.0.zip', load: 'loaded', reason: '', source: 'installed', restartPending: false,
  lifecycle: { state: 'running', error: '' }, warnings: [], data: [],
};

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

  it('has no warning badge when the self-check is clean', () => {
    fixture.values['/resources/official-plugins'] = { items: [base] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).not.toContain('环境提示');
    expect(html).toContain('>卸载</button>');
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
    expect(html).toContain('本程序没有随附这个扩展包');
  });

  it('offers deleting kept data only after uninstall', () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, id: 'builtin.qq', title: 'QQ 连接', installed: false, onDisk: false, load: 'not-installed',
        lifecycle: { state: 'disabled', error: '' }, data: ['qq-channel.json', 'qq-channel.db'] }] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).toContain('删除插件数据'); expect(html).toContain('qq-channel.json');
  });

  it('shows why a rejected install is invalid, without a restart hint', () => {
    fixture.values['/resources/official-plugins'] = { items: [
      { ...base, id: 'builtin.qq', title: 'QQ 连接', load: 'rejected', reason: '文件与官方目录不符：plugin.py',
        lifecycle: { state: 'disabled', error: '' } }] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} />);
    expect(html).toContain('安装内容无效'); expect(html).toContain('文件与官方目录不符');
    expect(html).not.toContain('重启后生效');
    // Repair in place from the shipped package (same version, files replaced).
    expect(html).toContain('>重新安装</button>'); expect(html).toContain('>卸载</button>');
  });

  it('offers no repair without a shipped package or once a reinstall is pending', () => {
    const rejected = { ...base, id: 'builtin.qq', title: 'QQ 连接', load: 'rejected', reason: 'x',
      lifecycle: { state: 'disabled', error: '' } };
    fixture.values['/resources/official-plugins'] = { items: [{ ...rejected, bundled: false }] };
    expect(renderToStaticMarkup(<OfficialPlugins client={client} />)).not.toContain('>重新安装</button>');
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

  it('shows a direct configure button when a loaded official plugin declares a page', () => {
    fixture.values['/resources/official-plugins'] = { items: [
      base,
      { ...base, id: 'builtin.qq', title: 'QQ 连接', restartPending: true },
    ] };
    const html = renderToStaticMarkup(<OfficialPlugins client={client} pluginPages={[
      { id: 'gal', owner: 'builtin.gal', group: 'system', label: '游戏陪玩', title: '游戏陪玩', description: '', settings: 'gal', panels: [], statusText: {} },
      { id: 'qq', owner: 'builtin.qq', group: 'system', label: '外部连接', title: '外部连接 · QQ', description: '', settings: 'qq', panels: [], statusText: {} },
    ]} />);
    expect(html.match(/>配置<\/button>/g)).toHaveLength(1);
    expect(html).not.toContain('data-plugin-config');
  });
});
