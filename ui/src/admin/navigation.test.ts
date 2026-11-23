import { describe, expect, it } from 'vitest';
import { resolvePage, sectionFor, sections, withPluginPages, type PluginPage } from './navigation';

describe('management navigation', () => {
  it('keeps former desktop destinations reachable inside six sections', () => {
    expect(sections.map(section => section.label)).toEqual(['模型', '自动化与工作区', '记忆', '扩展与连接', '桌宠与交互', '系统']);
    const destinations = {
      overview: 'models', logs: 'system', usage: 'models', memories: 'memory', settings: 'models',
      capabilities: 'system', vision: 'pet', speech: 'pet', appearance: 'pet', privacy: 'pet',
      recall: 'memory', 'conversation-memory': 'memory', 'memory-behavior': 'memory',
      projects: 'workspace', packs: 'plugins', plugins: 'plugins', coding: 'workspace',
      data: 'system', diagnostics: 'system', models: 'models', memory: 'memory',
      workspaces: 'workspace', learning: 'memory', deliveries: 'workspace',
      'approval-rules': 'workspace', behavior: 'workspace', execution: 'workspace',
    };
    for (const [old, group] of Object.entries(destinations)) expect(sectionFor(resolvePage(old)).id, old).toBe(group);
    expect(resolvePage('deliveries')).toBe('execution');
    expect(resolvePage('approval-rules')).toBe('execution');
    expect(resolvePage('behavior')).toBe('execution');
    expect(resolvePage('recall')).toBe('memory-behavior');
    expect(resolvePage('conversation-memory')).toBe('memory-behavior');
    expect(resolvePage('privacy')).toBe('vision');
  });
  it('resolves tabs, group defaults and invalid URLs', () => {
    const pages = sections.flatMap(section => section.pages.map(page => page.id));
    expect(new Set(pages).size).toBe(pages.length);
    for (const page of pages) expect(resolvePage(page)).toBe(page);
    for (const section of sections) expect(resolvePage(section.id)).toBe(section.pages[0].id);
    expect(resolvePage('__proto__')).toBe('settings');
    expect(resolvePage(null)).toBe('settings');
  });
  it('routes system-group plugin pages into plugins so system stays ops-only', () => {
    expect(resolvePage('qq')).toBe('settings');
    const qq: PluginPage = { id: 'qq', owner: 'builtin.qq', group: 'system', label: '外部连接', title: '外部连接 · QQ',
      description: '', settings: 'qq', panels: ['qq-emoji'], statusText: {} };
    const nav = withPluginPages([qq]);
    const plugins = nav.find(section => section.id === 'plugins')!.pages;
    const system = nav.find(section => section.id === 'system')!.pages;
    expect(plugins[plugins.length - 1]).toEqual({ id: 'qq', label: '外部连接' });
    expect(system.some(page => page.id === 'qq')).toBe(false);
    expect(resolvePage('qq', nav)).toBe('qq');
    expect(sectionFor('qq', nav).id).toBe('plugins');
  });
  it('drops a plugin page over a core page or in an unknown group', () => {
    const page = (over: Partial<PluginPage>): PluginPage => ({ id: 'x', owner: 'builtin.qq', group: 'system', label: 'x', title: 'x',
      description: '', settings: '', panels: [], statusText: {}, ...over });
    const nav = withPluginPages([page({ id: 'settings', label: '冒充' }), page({ id: 'y', group: 'nowhere' })]);
    expect(nav.flatMap(section => section.pages).filter(item => item.label === '冒充')).toEqual([]);
    expect(resolvePage('y', nav)).toBe('settings');
  });
});
