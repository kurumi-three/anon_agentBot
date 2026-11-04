import type { ComponentProps, ReactNode } from 'react';
import { SpaceIcon } from '../components/SpaceNav';
import { ThemeControl } from '../components/ThemeControl';

interface Props {
  title: string; description: string;
  navCollapsed: boolean; onToggleNav: () => void;
  theme: ComponentProps<typeof ThemeControl>['theme'];
  ready: boolean; onThemeChange: ComponentProps<typeof ThemeControl>['onChange'];
  message: string; children: ReactNode;
}

export function WorkspaceHeader({ title, description, navCollapsed, onToggleNav, theme, ready, onThemeChange, message, children }: Props) {
  return <>
    <header className="topbar">
      <button className="space-icon-button nav-toggle" type="button" onClick={onToggleNav}
        aria-label={navCollapsed ? '展开侧栏' : '收起侧栏'} aria-expanded={!navCollapsed}><SpaceIcon name="menu" /></button>
      <div className="brand-block"><h1 className="brand">{title}</h1><div className="brand-sub">{description}</div></div>
      <div className="topbar-spacer" />
      <ThemeControl theme={theme} disabled={!ready} onChange={onThemeChange} />
      {children}
    </header>
    <div className="space-status" role="status"><span className={`connection-dot${ready ? ' connected' : ''}`} />{message}</div>
  </>;
}
