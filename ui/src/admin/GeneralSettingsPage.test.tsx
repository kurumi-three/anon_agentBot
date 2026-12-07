import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { AdminClient } from './api';
import { GeneralSettingsPage, isLoopbackHost } from './GeneralSettingsPage';

const fixture = vi.hoisted(() => ({ values: {} as Record<string, unknown> }));
vi.mock('./common', async importOriginal => ({
  ...await importOriginal<typeof import('./common')>(),
  useResource: (_: unknown, path: string) => ({
    data: fixture.values[path],
    loading: false,
    error: '',
    reload: vi.fn(),
    setData: vi.fn(),
  }),
}));

const client = new AdminClient('test-only');

describe('GeneralSettingsPage', () => {
  beforeEach(() => {
    fixture.values = {
      '/config/appearance': {
        revision: 'rev-app',
        fields: [
          {
            key: 'uiTheme.presetId',
            label: '主题配色',
            choices: [
              { id: 'personai', label: '原色' },
              { id: 'sakura', label: '樱粉' },
            ],
          },
          {
            key: 'uiTheme.mode',
            label: '明暗模式',
            choices: [
              { id: 'Auto', label: '跟随系统' },
              { id: 'Light', label: '浅色' },
              { id: 'Dark', label: '深色' },
            ],
          },
        ],
        values: { 'uiTheme.presetId': 'sakura', 'uiTheme.mode': 'Dark' },
      },
      '/config/execution': {
        revision: 'rev-exec',
        fields: [
          { key: 'tools.workspaceRoot', label: '工具工作区根目录', default: '', kind: 'text' },
          { key: 'tools.defaultPermissionPreset', label: '新会话默认权限', default: 'workspace-write', kind: 'text' },
          { key: 'tools.allowFullAccess', label: '允许会话选择完全文件访问', default: false, kind: 'boolean', advanced: true },
        ],
        values: {
          'tools.workspaceRoot': '',
          'tools.defaultPermissionPreset': 'workspace-write',
          'tools.allowFullAccess': false,
        },
      },
      '/config/behavior': {
        revision: 'rev-beh',
        fields: [
          {
            key: 'composer.busySendMode',
            label: '繁忙时的发送行为',
            default: 'queue',
            kind: 'text',
            choices: [
              { id: 'queue', label: '排队发送（等当前回复完成后继续，默认）' },
              { id: 'steer', label: '插话发送（在下一个检查点立即打断并改道）' },
            ],
          },
          { key: 'deskNotes.enabled', label: '书桌笺巡检', default: true, kind: 'boolean' },
          { key: 'notifications.enabled', label: '系统通知', default: true, kind: 'boolean' },
        ],
        values: {
          'composer.busySendMode': 'queue',
          'deskNotes.enabled': true,
          'notifications.enabled': false,
        },
      },
    };
  });

  it('shows new-session preferences first and keeps companion controls in a disclosure', () => {
    const html = renderToStaticMarkup(<GeneralSettingsPage client={client} />);
    expect(html).toContain('日常偏好');
    expect(html.indexOf('general-permission-preset')).toBeLessThan(html.indexOf('general-theme-mode'));
    expect(html).toContain('外观');
    expect(html).toContain('樱粉');
    expect(html).toContain('工作区内修改（默认）');
    expect(html).toContain('完全访问');
    expect(html).toContain('繁忙时的发送行为');
    expect(html).toContain('排队发送');
    expect(html).toContain('插话发送');
    expect(html).toContain('书桌笺巡检');
    expect(html).toContain('系统通知');
    expect(html).toContain('<summary>桌宠配色、便签与通知</summary>');
    expect(html).toContain('应用版本');
    expect(html).toContain('检查更新');
    expect(html).toContain('自动检查新版本');
    expect(html).not.toContain('已保存的目录授权');
    expect(html).not.toContain('工具工作区根目录');
  });

  it('renders lightweight update banner and download button when a newer release exists', () => {
    fixture.values['/version'] = {
      currentVersion: '0.3.0',
      latestVersion: '0.3.1',
      hasUpdate: true,
      status: 'update_available',
      message: '发现新版本 v0.3.1（当前 v0.3.0）。',
      releaseUrl: 'https://github.com/kurumi-three/anon_agentBot/releases/tag/v0.3.1',
      releasesPageUrl: 'https://github.com/kurumi-three/anon_agentBot/releases',
      releaseName: 'PersonAI v0.3.1',
      publishedAt: '2026-12-07T08:00:00Z',
      notesPreview: '合并工作台顶栏，新增版本提示。',
      checkedAt: '2026-12-07T08:05:00Z',
      autoCheckEnabled: true,
      repo: 'kurumi-three/anon_agentBot',
    };
    const html = renderToStaticMarkup(<GeneralSettingsPage client={client} />);
    expect(html).toContain('v0.3.0');
    expect(html).toContain('新版本 v0.3.1');
    expect(html).toContain('打开下载页');
    expect(html).toContain('发布于 2026-12-07');
    expect(html).toContain('合并工作台顶栏，新增版本提示。');
  });

  it('detects loopback hostnames for native config file opening', () => {
    expect(isLoopbackHost('127.0.0.1')).toBe(true);
    expect(isLoopbackHost('localhost')).toBe(true);
    expect(isLoopbackHost('::1')).toBe(true);
    expect(isLoopbackHost('[::1]')).toBe(true);
    expect(isLoopbackHost('192.168.1.20')).toBe(false);
    expect(isLoopbackHost('example.com')).toBe(false);
  });
});
