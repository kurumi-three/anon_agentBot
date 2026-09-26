import type { ReactNode } from 'react';

export type SpacePage = 'dashboard' | 'workspace' | 'tasks' | 'archive' | 'usage';
export const spacePages: Record<SpacePage, { title: string; description: string }> = {
  dashboard: { title: '空间概览', description: '看看最近的工作，也给桌宠一个新委托。' },
  workspace: { title: '工作会话', description: '跟进执行过程，继续讨论与交付。' },
  tasks: { title: '委托箱', description: '安排新工作，查看计划与待办。' },
  archive: { title: '档案柜', description: '查找历史会话、交付与验收记录。' },
  usage: { title: '用量统计', description: '看模型调用的 token 消耗与估算花费。' },
};

export function SpaceIcon({ name, size = 20 }: { name: SpacePage | 'menu' | 'plus' | 'arrow' | 'check' | 'alert' | 'panel' | 'settings' | 'resources'; size?: number }) {
  const paths: Record<string, ReactNode> = {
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
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>;
}

export function SpaceNav({ page, collapsed, onNavigate, onSettings, assistantName, connected, preview, counts }: {
  page: SpacePage; collapsed: boolean; onNavigate: (page: SpacePage) => void;
  onSettings: (page: string) => void;
  assistantName: string; connected: boolean; preview: boolean;
  counts: { running: number; tasks: number; archived: number };
}) {
  const entry = (id: SpacePage, count?: number) => (
    <button key={id} type="button" className={`space-nav-item${page === id ? ' active' : ''}`}
      aria-current={page === id ? 'page' : undefined} aria-label={spacePages[id].title}
      title={collapsed ? spacePages[id].title : undefined} onClick={() => onNavigate(id)}>
      <SpaceIcon name={id} /><span className="space-nav-label">{spacePages[id].title}</span>
      {count !== undefined && count > 0 && <span className="space-nav-count">{count > 99 ? '99+' : count}</span>}
    </button>
  );
  return <aside className={`space-nav${collapsed ? ' collapsed' : ''}`}>
    <button className="space-brand" onClick={() => onNavigate('dashboard')} aria-label="PersonAI 空间概览">
      <span className="space-brand-mark"><SpaceIcon name="dashboard" size={23} /></span>
      <span className="space-brand-text"><strong>PersonAI</strong><small>桌宠空间</small></span>
    </button>
    <nav aria-label="桌宠空间导航">
      <div className="space-nav-group"><p>日常工作</p>
        {entry('dashboard')}{entry('workspace', counts.running)}{entry('tasks', counts.tasks)}
      </div>
      <div className="space-nav-group"><p>工作记录</p>{entry('archive', counts.archived)}{entry('usage')}</div>
    </nav>
    <div className="space-nav-settings">
      <button type="button" className="space-nav-item" title="设置" aria-label="设置"
        onClick={() => onSettings('models')}>
        <SpaceIcon name="settings" /><span className="space-nav-label">设置</span>
      </button>
    </div>
    <div className="space-nav-footer">
      <span className="space-assistant-avatar" aria-hidden="true">{assistantName.slice(0, 1)}</span>
      <div className="space-assistant-info"><strong>{assistantName}</strong><span><i className={`connection-dot${connected ? ' connected' : ''}`} />{preview ? '浏览器预览' : connected ? '已连接桌宠' : '正在连接'}</span></div>
    </div>
  </aside>;
}
