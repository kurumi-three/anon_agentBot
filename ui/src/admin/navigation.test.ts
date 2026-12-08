import { describe, expect, it } from 'vitest';
import { resolvePage, sectionFor, sections, withPluginPages, type PluginPage } from './navigation';

describe('management navigation', () => {
  it('keeps former desktop destinations reachable inside five sections', () => {
    expect(sections.map(section => section.label)).toEqual(['通用设置', '模型', '扩展', '桌宠', '高级与系统']);
    const destinations = {
      general: 'general', execution: 'general', deliveries: 'general',
      'approval-rules': 'general', behavior: 'general',
      projects: 'general', workspace: 'general', workspaces: 'general', coding: 'general',
      overview: 'models', usage: 'models', settings: 'models', models: 'models',
      plugins: 'plugins', packs: 'plugins',
      memories: 'general', memory: 'general', learning: 'general',
      recall: 'general', 'conversation-memory': 'general', 'memory-behavior': 'general',
      pet: 'pet', appearance: 'pet', speech: 'pet', vision: 'pet', privacy: 'pet',
      system: 'system',
      'archived-sessions': 'system', diagnostics: 'system', logs: 'system', data: 'system',
      capabilities: 'system', permissions: 'system',
    };
    for (const [old, group] of Object.entries(destinations)) {
      expect(sectionFor(resolvePage(old)).id, old).toBe(group);
    }
    expect(resolvePage('execution')).toBe('execution');
    expect(resolvePage('deliveries')).toBe('execution');
    expect(resolvePage('approval-rules')).toBe('execution');
    expect(resolvePage('behavior')).toBe('general');
    expect(resolvePage('projects')).toBe('general');
    expect(resolvePage('workspace')).toBe('general');
    expect(resolvePage('workspaces')).toBe('general');
    expect(resolvePage('archived-sessions')).toBe('diagnostics');
    expect(resolvePage('recall')).toBe('recall');
    expect(resolvePage('conversation-memory')).toBe('conversation-memory');
    expect(resolvePage('privacy')).toBe('vision');
  });

  it('resolves tabs, group defaults, parent links and invalid URLs', () => {
    const pages = sections.flatMap(section => section.pages.map(page => page.id));
    expect(new Set(pages).size).toBe(pages.length);
    for (const page of pages) expect(resolvePage(page)).toBe(page);
    for (const section of sections) {
      expect(resolvePage(section.id)).toBe(section.pages[0].id);
      const topTabs = new Set(section.pages.filter(page => !page.parent).map(page => page.id));
      for (const page of section.pages) {
        if (page.parent) expect(topTabs.has(page.parent), `${page.id} -> ${page.parent}`).toBe(true);
      }
    }
    expect(resolvePage('__proto__')).toBe('general');
    expect(resolvePage(null)).toBe('general');
    // General settings stays single-tab (DSH style: MEMORY.md is file-driven, not a top settings tab)
    const generalTopTabs = sections.find(section => section.id === 'general')!.pages.filter(page => !page.parent);
    expect(generalTopTabs.map(page => page.id)).toEqual(['general']);
    const modelTopTabs = sections.find(section => section.id === 'models')!.pages.filter(page => !page.parent);
    expect(modelTopTabs.map(page => page.id)).toEqual(['settings', 'usage']);
    const petTopTabs = sections.find(section => section.id === 'pet')!.pages.filter(page => !page.parent);
    expect(petTopTabs.map(page => page.id)).toEqual(['appearance', 'speech', 'vision']);
  });

  it('routes system-group plugin pages into plugins as top tabs right after skills', () => {
    expect(resolvePage('qq')).toBe('general');
    const qq: PluginPage = { id: 'qq', owner: 'builtin.qq', group: 'system', label: '外部连接', title: '外部连接 · QQ',
      description: '', settings: 'qq', panels: ['qq-emoji'], statusText: {} };
    const bili: PluginPage = { id: 'bilibili', owner: 'builtin.bilibili', group: 'system', label: 'B站深度互动',
      title: 'B站深度互动', description: '管理B站互动', settings: 'bilibili', panels: [], statusText: {} };
    const nav = withPluginPages([qq, bili, { ...qq, id: 'addon-memory', group: 'memory' }]);
    expect(sectionFor('addon-memory', nav).id).toBe('plugins');
    const plugins = nav.find(section => section.id === 'plugins')!.pages;
    const system = nav.find(section => section.id === 'system')!.pages;
    expect(plugins).toContainEqual({ id: 'qq', label: '外部连接', keywords: '外部连接 · QQ' });
    // Installed official plugin pages appear directly to the right of Skills in top tabs
    expect(plugins.filter(page => !page.parent).map(page => page.id)).toEqual(['plugins', 'skills', 'qq', 'bilibili', 'addon-memory']);
    expect(system.some(page => page.id === 'qq')).toBe(false);
    expect(resolvePage('qq', nav)).toBe('qq');
    expect(resolvePage('bilibili', nav)).toBe('bilibili');
    expect(sectionFor('qq', nav).id).toBe('plugins');
  });

  it('drops a plugin page over a core page or in an unknown group', () => {
    const page = (over: Partial<PluginPage>): PluginPage => ({ id: 'x', owner: 'builtin.qq', group: 'system', label: 'x', title: 'x',
      description: '', settings: '', panels: [], statusText: {}, ...over });
    const nav = withPluginPages([page({ id: 'settings', label: '冒充' }), page({ id: 'y', group: 'nowhere' })]);
    expect(nav.flatMap(section => section.pages).filter(item => item.label === '冒充')).toEqual([]);
    expect(resolvePage('y', nav)).toBe('general');
  });
});
