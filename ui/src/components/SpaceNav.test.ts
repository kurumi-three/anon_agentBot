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
    for (const label of ['概览', '工作台', '任务计划', '全部记录', '用量统计']) {
      expect(html).toContain(`aria-label="${label}"`);
    }
    for (const label of ['模型与感知', '能力开关', 'QQ 连接', '数据管理', '资源管理', '长期记忆']) {
      expect(html).not.toContain(label);
    }
  });
});
