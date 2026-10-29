import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { spacePages, type SpacePage } from '../space/pages';
import type { SpaceCountSource, SpaceNavEntry } from '../space/registry';

export { spacePages, type SpacePage };

export type SpaceIconName = SpacePage | 'menu' | 'plus' | 'arrow' | 'check' | 'alert' | 'panel' | 'settings' | 'resources' | 'more' | 'chevron';

/** 未显式传 pages 时的内置导航；与 `space/builtin.tsx` 的注册保持一致的默认形态。 */
const fallbackEntries: SpaceNavEntry[] = [
  { id: 'workspace', title: spacePages.workspace.title, icon: 'workspace', group: 'primary', order: 10, badge: 'running' },
  { id: 'tasks', title: spacePages.tasks.title, icon: 'tasks', group: 'primary', order: 20, badge: 'tasks' },
  { id: 'archive', title: spacePages.archive.title, icon: 'archive', group: 'secondary', order: 10 },
  { id: 'dashboard', title: spacePages.dashboard.title, icon: 'dashboard', group: 'more', order: 10 },
  { id: 'usage', title: spacePages.usage.title, icon: 'usage', group: 'more', order: 20 },
];

export function SpaceIcon({ name, size = 20 }: { name: string; size?: number }) {
  const paths: Record<string, ReactNode> = {
    more: <><circle cx="5" cy="12" r="1" /><circle cx="12" cy="12" r="1" /><circle cx="19" cy="12" r="1" /></>,
    chevron: <path d="m9 5 7 7-7 7" />,
    dashboard: <><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
    workspace: <><path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-1 1v-9a9 9 0 0 1 18 0Z" /><path d="M7 9h10M7 13h7" /></>,
    tasks: <><rect x="5" y="5" width="14" height="16" rx="2" /><rect x="9" y="3" width="6" height="4" rx="1" /><path d="m8 12 1 1 2-2m2 1h3m-8 5h8" /></>,
    archive: <><rect x="3" y="4" width="18" height="5" rx="1" /><path d="M5 9v11h14V9M10 13h4" /></>,
    usage: <><path d="M3 21h18" /><rect x="5" y="11" width="3.5" height="7" rx="1" /><rect x="10.5" y="5" width="3.5" height="13" rx="1" /><rect x="16" y="14" width="3.5" height="4" rx="1" /></>,
    menu: <path d="M4 6h16M4 12h16M4 18h16" />,
    plus: <path d="M12 5v14M5 12h14" />,
    arrow: <path d="M5 12h14m-5-5 5 5-5 5" />,
    check: <><circle cx="12" cy="12" r="9" /><path d="m8 12 3 3 5-6" /></>,
    alert: <><path d="m12 3 10 18H2L12 3Z" /><path d="M12 9v5m0 3v.1" /></>,
    panel: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M15 4v16" /></>,
    settings: <><path d="M4 6h16M4 12h16M4 18h16" /><circle cx="8" cy="6" r="2" /><circle cx="16" cy="12" r="2" /><circle cx="10" cy="18" r="2" /></>,
    resources: <><path d="M3 7V5h7l2 2h9v13H3Z" /></>,
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name] ?? paths.resources}</svg>;
}

export function SpaceNav({ page, collapsed, onNavigate, onSettings, onCreate, children, assistantName, connected, preview, counts, pages, settingsPage }: {
  page: string; collapsed: boolean; onNavigate: (page: string) => void;
  onSettings: (page: string) => void; onCreate: () => void; children?: ReactNode;
  assistantName: string; connected: boolean; preview: boolean;
  counts: Record<SpaceCountSource, number>;
  /** 已注册的页面；省略时用内置默认列表。 */
  pages?: SpaceNavEntry[];
  /** 侧栏「设置」的落点（默认分区）。 */
  settingsPage?: string;
}) {
  const entries = pages ?? fallbackEntries;
  const inGroup = (group: SpaceNavEntry['group']) => entries.filter((entry) => entry.group === group);
  const primary = inGroup('primary');
  const secondary = inGroup('secondary');
  const more = inGroup('more');
  const isMorePage = more.some((entry) => entry.id === page);
  const [moreOpen, setMoreOpen] = useState(!collapsed && isMorePage);
  const moreRef = useRef<HTMLDivElement>(null);
  const moreButton = useRef<HTMLButtonElement>(null);
  const submenuId = useId();
  useEffect(() => { setMoreOpen(!collapsed && isMorePage); }, [page, collapsed, isMorePage]);
  useEffect(() => {
    if (!moreOpen) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && moreRef.current?.contains(document.activeElement)) { setMoreOpen(false); moreButton.current?.focus(); }
    };
    const outside = (event: PointerEvent) => {
      if (collapsed && !moreRef.current?.contains(event.target as Node)) setMoreOpen(false);
    };
    document.addEventListener('keydown', close);
    document.addEventListener('pointerdown', outside);
    return () => { document.removeEventListener('keydown', close); document.removeEventListener('pointerdown', outside); };
  }, [collapsed, moreOpen]);
  const entry = (item: SpaceNavEntry) => {
    const count = item.badge ? counts[item.badge] : undefined;
    return <button key={item.id} type="button" className={`space-nav-item${page === item.id ? ' active' : ''}`}
      aria-current={page === item.id ? 'page' : undefined} aria-label={item.title}
      title={item.title} onClick={() => { onNavigate(item.id); if (collapsed) setMoreOpen(false); }}>
      <SpaceIcon name={item.icon} /><span className="space-nav-label">{item.title}</span>
      {count !== undefined && count > 0 && <span className="space-nav-count">{count > 99 ? '99+' : count}</span>}
    </button>;
  };
  return <aside className={`space-nav${collapsed ? ' collapsed' : ''}`} aria-label="任务侧栏">
    <button className="space-brand" onClick={() => onNavigate('workspace')} aria-label="PersonAI 工作台">
      <span className="space-brand-mark"><SpaceIcon name="workspace" size={22} /></span>
      <span className="space-brand-text"><strong>PersonAI</strong><small>个人工作助手</small></span>
    </button>
    <button type="button" className="space-nav-create" aria-label="新对话" title="新对话" onClick={onCreate} disabled={!connected && !preview}>
      <SpaceIcon name="plus" size={18} /><span className="space-nav-label">新对话</span>
    </button>
    <nav aria-label="工作台导航">
      <div className="space-nav-primary">{primary.map(entry)}</div>
      <div className="space-nav-history">{children}</div>
      <div className="space-nav-secondary">{secondary.map(entry)}
        {more.length > 0 && <div className={`space-nav-more${moreOpen ? ' open' : ''}`} ref={moreRef}
          onBlur={event => { if (collapsed && !event.currentTarget.contains(event.relatedTarget as Node | null)) setMoreOpen(false); }}>
          <button type="button" ref={moreButton} className={`space-nav-item space-nav-more-toggle${isMorePage && (!moreOpen || collapsed) ? ' active' : ''}`}
            aria-label="更多" title="更多页面" aria-expanded={moreOpen} aria-controls={submenuId}
            onClick={() => setMoreOpen(open => !open)}>
            <SpaceIcon name="more" /><span className="space-nav-label">更多</span>
            <span className="space-nav-chevron"><SpaceIcon name="chevron" size={14} /></span>
          </button>
          <div id={submenuId} className="space-nav-submenu" role="group" aria-label="更多页面" hidden={!moreOpen}>
            <span className="space-nav-submenu-title">更多页面</span>
            {more.map(entry)}
          </div>
        </div>}
      </div>
    </nav>
    <div className="space-nav-settings"><button type="button" className="space-nav-item" title="设置" aria-label="设置"
      onClick={() => onSettings(settingsPage || 'models')}>
      <SpaceIcon name="settings" /><span className="space-nav-label">设置</span>
    </button></div>
    <div className="space-nav-footer"><span className={`connection-dot${connected ? ' connected' : ''}`} aria-hidden="true" />
      <div className="space-assistant-info"><strong>{assistantName}</strong><span>{preview ? '浏览器预览' : connected ? '已连接' : '正在连接'}</span></div>
    </div>
  </aside>;
}