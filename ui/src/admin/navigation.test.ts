import { describe, expect, it } from 'vitest';
import { resolvePage, sectionFor, sections } from './navigation';

describe('management navigation', () => {
  it('keeps former desktop destinations reachable inside six sections', () => {
    expect(sections.map(section => section.label)).toEqual(['模型', '桌宠', '记忆', '插件市场', '工作区', '系统']);
    const destinations = { overview: 'models', logs: 'system', usage: 'models', memories: 'memory', settings: 'models', capabilities: 'system', vision: 'pet', speech: 'pet', appearance: 'pet', recall: 'memory', qq: 'system', projects: 'workspace', packs: 'memory', plugins: 'plugins', coding: 'workspace', data: 'system', diagnostics: 'system', models: 'models', memory: 'memory', workspaces: 'workspace' };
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
});
