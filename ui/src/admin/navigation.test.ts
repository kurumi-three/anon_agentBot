import { describe, expect, it } from 'vitest';
import { resolvePage, sectionFor, sections, withPluginPages, type PluginPage } from './navigation';

describe('management navigation', () => {
  it('keeps former desktop destinations reachable inside six sections', () => {
    expect(sections.map(section => section.label)).toEqual(['模型', '桌宠', '记忆', '插件市场', '工作区', '系统']);
    const destinations = { overview: 'models', logs: 'system', usage: 'models', memories: 'memory', settings: 'models', capabilities: 'system', vision: 'pet', speech: 'pet', appearance: 'pet', recall: 'memory', projects: 'workspace', packs: 'plugins', plugins: 'plugins', coding: 'workspace', data: 'system', diagnostics: 'system', models: 'models', memory: 'memory', workspaces: 'workspace', learning: 'memory' };
    for (const [old, group] of Object.entries(destinations)) expect(sectionFor(resolvePage(old)).id, old).toBe(group);
  });
  it('resolves tabs, group defaults and invalid URLs', () => {
    const pages = sections.flatMap(section => section.pages.map(page => page.id));
    expect(new Set(pages).size).toBe(pages.length);
    for (const page of pages) expect(resolvePage(page)).toBe(page);
    for (const section of sections) expect(resolvePage(section.id)).toBe(section.pages[0].id);
    expect(resolvePage('__proto__')).toBe('settings');
    expect(resolvePage(null)).toBe('settings');
  });
  it('adds an installed plugin page to its group, and nothing without it', () => {
    expect(resolvePage('qq')).toBe('settings');
    const qq: PluginPage = { id: 'qq', owner: 'builtin.qq', group: 'system', label: '外部连接', title: '外部连接 · QQ',
      description: '', settings: 'qq', panels: ['qq-emoji'], statusText: {} };
    const nav = withPluginPages([qq]);
    const system = nav.find(section => section.id === 'system')!.pages;
    expect(system[system.length - 1]).toEqual({ id: 'qq', label: '外部连接' });
    expect(resolvePage('qq', nav)).toBe('qq');
    expect(sectionFor('qq', nav).id).toBe('system');
  });
  it('drops a plugin page over a core page or in an unknown group', () => {
    const page = (over: Partial<PluginPage>): PluginPage => ({ id: 'x', owner: 'builtin.qq', group: 'system', label: 'x', title: 'x',
      description: '', settings: '', panels: [], statusText: {}, ...over });
    const nav = withPluginPages([page({ id: 'settings', label: '冒充' }), page({ id: 'y', group: 'nowhere' })]);
    expect(nav.flatMap(section => section.pages).filter(item => item.label === '冒充')).toEqual([]);
    expect(resolvePage('y', nav)).toBe('settings');
  });
});
