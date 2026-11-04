import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { createSpaceRegistry } from './registry';
import { registerBuiltinPages, type SpacePagesContext } from './builtin';
import { emptySnapshot } from '../lib/snapshot';

type Context = SpacePagesContext;

function registry() {
  const value = createSpaceRegistry<Context>();
  registerBuiltinPages(value);
  return value;
}

function context(overrides: Partial<Context> = {}): Context {
  return {
    conversation: null,
    bridge: null,
    snapshot: emptySnapshot,
    sessions: [],
    attentionCount: 0,
    reviewCount: 0,
    focusComposer: () => undefined,
    openSession: () => undefined,
    openAttention: () => undefined,
    openReview: () => undefined,
    navigate: () => undefined,
    startTask: () => undefined,
    stopTask: () => undefined,
    removeTask: () => undefined,
    openTaskDialog: () => undefined,
    openSettings: () => undefined,
    ...overrides,
  };
}

describe('space registry', () => {
  it('rejects duplicate page ids and unknown nav groups', () => {
    const value = registry();
    expect(() => value.registerPage({
      id: 'tasks', title: '重复', description: '', icon: 'tasks', group: 'primary', order: 99,
    })).toThrow(/重复/);
    expect(() => value.registerPage({
      id: 'broken', title: '坏分组', description: '', icon: 'tasks',
      group: 'nowhere' as never, order: 1,
    })).toThrow(/分组/);
    expect(() => value.registerPage({
      id: '  ', title: '空 id', description: '', icon: 'tasks', group: 'primary', order: 1,
    })).toThrow(/id/);
  });

  it('sorts pages by order inside each sidebar group', () => {
    const value = registry();
    value.registerPage({
      id: 'plugin-later', title: '插件页', description: '', icon: 'usage',
      group: 'primary', order: 30,
    });
    expect(value.pagesInGroup('primary').map(page => page.id)).toEqual(['workspace', 'tasks', 'plugin-later']);
    expect(value.pagesInGroup('more').map(page => page.id)).toEqual(['dashboard', 'usage']);
    expect(value.pagesInGroup('secondary').map(page => page.id)).toEqual(['archive']);
  });

  it('only accepts navigation targets that are actually registered', () => {
    const value = registry();
    expect(value.has('workspace')).toBe(true);
    expect(value.has('not-registered')).toBe(false);
    expect(value.page('not-registered')).toBeUndefined();
  });

  it('uses the first registered settings section as the sidebar landing page', () => {
    const value = registry();
    expect(value.defaultSettingsPage()).toBe('models');
    expect(value.settingsSections().map(section => section.adminPage)).toEqual(['models', 'speech', 'vision']);
  });

  it('renders registered page bodies through the registry, not id conditionals', () => {
    const value = registry();
    for (const id of ['workspace', 'archive']) {
      expect(value.page(id)?.layout).toBe('conversation');
      expect(value.page(id)?.render?.(context({ conversation: '会话主体' }))).toBe('会话主体');
    }

    const tasks = value.page('tasks')?.render?.(context());
    expect(renderToStaticMarkup(createElement('div', null, tasks)))
      .toContain('aria-label="任务计划"');

    const dashboard = value.page('dashboard')?.render?.(context());
    expect(renderToStaticMarkup(createElement('div', null, dashboard)))
      .toContain('概览');

    const usage = value.page('usage')?.render?.(context());
    expect(renderToStaticMarkup(createElement('div', null, usage)))
      .toContain('用量');
  });

  it('passes shell actions and readiness into pages without pages knowing the shell', () => {
    const value = registry();
    const offline = renderToStaticMarkup(createElement('div', null,
      value.page('tasks')?.render?.(context({ bridge: null }))));
    const online = renderToStaticMarkup(createElement('div', null,
      value.page('tasks')?.render?.(context({ bridge: {} as never }))));
    // 页面只拿到布尔式就绪语义，不自己判断连接对象
    expect(offline).toContain('disabled');
    expect(online).not.toContain('发起委托" disabled');
  });
});

describe('space registration lifecycle', () => {
  const page = (id: string, order = 10) => ({ id, title: id, description: '', icon: 'custom', group: 'primary' as const, order });

  it('notifies subscriptions on register and dispose and makes disposal idempotent', () => {
    const value = registry();
    let changes = 0;
    const off = value.subscribe(() => { changes += 1; });
    const revision = value.revision();
    const dispose = value.registerPage(page('module'));
    expect(value.revision()).toBe(revision + 1);
    expect(value.resolvePage('module')).toBe('module');
    dispose(); dispose();
    expect(changes).toBe(2);
    expect(value.resolvePage('module')).toBe('workspace');
    const removeAgain = value.registerPage(page('module'));
    dispose();
    expect(value.has('module')).toBe(true);
    off(); removeAgain();
    expect(changes).toBe(3);
  });

  it('falls back to the first registered page and tolerates an empty registry', () => {
    const value = createSpaceRegistry<Context>();
    expect(value.resolvePage('missing')).toBe('');
    const remove = value.registerPage(page('first'));
    expect(value.resolvePage('missing')).toBe('first');
    remove();
    expect(value.pages()).toEqual([]);
    expect(value.resolvePage('first')).toBe('');
  });

  it('updates the default settings landing page when its owner is disposed', () => {
    const value = createSpaceRegistry<Context>();
    const dispose = value.registerSettingsSection({ id: 'a', title: 'A', adminPage: 'models' });
    const second = value.registerSettingsSection({ id: 'b', title: 'B', adminPage: 'speech' });
    dispose();
    expect(value.defaultSettingsPage()).toBe('speech');
    value.registerSettingsSection({ id: 'a', title: 'A', adminPage: 'vision' });
    dispose(); second();
    expect(value.defaultSettingsPage()).toBe('vision');
  });

  it('rejects invalid ordering and settings destinations', () => {
    const value = registry();
    expect(() => value.registerPage(page('invalid', NaN))).toThrow(/排序/);
    expect(() => value.registerSettingsSection({ id: 'empty', title: '', adminPage: ' ' })).toThrow(/页面键/);
    expect(() => value.registerSettingsSection({ id: 'models', title: '', adminPage: 'models' })).toThrow(/重复/);
  });

  it('preserves an intentionally empty page body', () => {
    const value = registry();
    value.registerPage({ ...page('empty'), render: () => null });
    expect(value.page('empty')?.render?.(context({ conversation: '工作台' }))).toBeNull();
  });
});
