import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { SpaceNav } from './SpaceNav';

describe('workspace navigation hierarchy', () => {
  it.each([false, true])('keeps one settings entry, collapsed=%s', collapsed => {
    const html = renderToStaticMarkup(React.createElement(SpaceNav, {
      page: 'workspace', collapsed, onNavigate: () => undefined, onSettings: () => undefined, onCreate: () => undefined,
      assistantName: '桌宠', connected: true, preview: false,
      counts: { running: 1, tasks: 2, archived: 3 },
    }));
    expect(html.match(/aria-label="设置"/g)).toHaveLength(1);
    for (const label of ['工作台', '定时委托', '观察日常', '全部记录']) {
      expect(html).toContain(`aria-label="${label}"`);
    }
    for (const label of ['概览', '用量统计', '模型与感知', '能力开关', 'QQ 连接', '数据管理', '资源管理', '长期记忆']) {
      expect(html).not.toContain(label);
    }
  });

  it('renders unified search bar above primary workbench navigation and offers memory jump when typing', () => {
    const html = renderToStaticMarkup(React.createElement(SpaceNav, {
      page: 'workspace',
      collapsed: false,
      onNavigate: () => undefined,
      onSettings: () => undefined,
      onCreate: () => undefined,
      searchQuery: 'B站观察',
      onSearchQuery: () => undefined,
      onSearchMemory: () => undefined,
      assistantName: 'anon',
      connected: true,
      preview: false,
      counts: { running: 0, tasks: 0, archived: 34 },
    }));
    const searchIdx = html.indexOf('aria-label="搜索任务或记录"');
    const workbenchIdx = html.indexOf('aria-label="工作台"');
    expect(searchIdx).toBeGreaterThan(0);
    expect(workbenchIdx).toBeGreaterThan(searchIdx);
    expect(html).toContain('去记忆库全文检索「B站观察」');
  });

  it('stacks core workbench pages and plugins cleanly above session history without duplicating settings', () => {
    const html = renderToStaticMarkup(React.createElement(SpaceNav, {
      page: 'workspace',
      collapsed: false,
      onNavigate: () => undefined,
      onSettings: () => undefined,
      onCreate: () => undefined,
      assistantName: 'anon',
      connected: true,
      preview: false,
      counts: { running: 0, tasks: 1, archived: 3 },
    }, React.createElement('div', { 'data-testid': 'history-slot' }, '历史会话')));
    const historyIdx = html.indexOf('data-testid="history-slot"');
    expect(historyIdx).toBeGreaterThan(0);
    for (const label of ['工作台', '观察日常', '定时委托', '插件与 MCP', '全部记录']) {
      const idx = html.indexOf(`aria-label="${label}"`);
      expect(idx).toBeGreaterThan(0);
      expect(idx).toBeLessThan(historyIdx);
    }
    for (const duplicate of ['记忆与资料', '桌宠形象', '用量与费用', 'aria-label="更多"']) {
      expect(html).not.toContain(duplicate);
    }
  });
});
