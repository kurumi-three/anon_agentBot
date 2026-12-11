import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { WorkspaceHeader } from './WorkspaceHeader';

const noop = () => {};

describe('WorkspaceHeader', () => {
  it('renders a single light topbar without a permanent status ribbon on quiet messages', () => {
    const html = renderToStaticMarkup(
      <WorkspaceHeader
        title="整理本周周报"
        description=""
        subtitle="已完成"
        statusBadge={<span className="state-pill done">已完成</span>}
        navCollapsed={false}
        onToggleNav={noop}
        theme={undefined}
        ready={true}
        onThemeChange={noop}
        message="已连接 Python"
      >
        <button type="button">执行详情</button>
      </WorkspaceHeader>,
    );
    expect(html).toContain('space-topbar');
    expect(html).toContain('整理本周周报');
    expect(html).toContain('state-pill done');
    expect(html).not.toContain('space-status');
    expect(html).not.toContain('space-toast');
  });

  it('shows transient floating toast for real notices and omits heading in minimal new-chat mode', () => {
    const html = renderToStaticMarkup(
      <WorkspaceHeader
        title="桌宠空间"
        description=""
        minimalTitle
        navCollapsed={false}
        onToggleNav={noop}
        theme={undefined}
        ready={true}
        onThemeChange={noop}
        message="已将当前会话工作空间切换为「demo」"
      >
        <span />
      </WorkspaceHeader>,
    );
    expect(html).toContain('space-topbar is-minimal');
    expect(html).not.toContain('<h1');
    expect(html).toContain('space-toast');
    expect(html).toContain('已将当前会话工作空间切换为「demo」');
  });

  it('renders single-line workspace breadcrumb before session title', () => {
    const html = renderToStaticMarkup(
      <WorkspaceHeader
        title="排查启动问题"
        workspaceName="personAi_Assistant_py"
        description=""
        subtitle="已完成"
        navCollapsed={false}
        onToggleNav={noop}
        theme={undefined}
        ready={true}
        onThemeChange={noop}
        message="已连接"
      >
        <span />
      </WorkspaceHeader>,
    );
    expect(html).toContain('topbar-crumb');
    expect(html).toContain('personAi_Assistant_py');
    expect(html).toContain('排查启动问题');
    expect(html).not.toContain('brand-sub');
  });
});
