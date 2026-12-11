import { useEffect, useState, type ComponentProps, type ReactNode } from 'react';
import { SpaceIcon } from '../components/SpaceNav';
import { ThemeControl } from '../components/ThemeControl';

const QUIET_STATUS_MESSAGES = new Set([
  '',
  '已连接',
  '已连接 Python',
  '浏览器预览模式',
]);

interface Props {
  title: string;
  workspaceName?: string;
  description: string;
  subtitle?: string;
  statusBadge?: ReactNode;
  minimalTitle?: boolean;
  navCollapsed: boolean;
  onToggleNav: () => void;
  theme: ComponentProps<typeof ThemeControl>['theme'];
  ready: boolean;
  onThemeChange: ComponentProps<typeof ThemeControl>['onChange'];
  message: string;
  children: ReactNode;
}

export function WorkspaceHeader({
  title,
  workspaceName,
  description,
  subtitle,
  statusBadge,
  minimalTitle = false,
  navCollapsed,
  onToggleNav,
  theme,
  ready,
  onThemeChange,
  message,
  children,
}: Props) {
  const trimmed = message.trim();
  const quiet = ready && QUIET_STATUS_MESSAGES.has(trimmed);
  const [toastVisible, setToastVisible] = useState(!quiet);

  useEffect(() => {
    if (quiet) {
      setToastVisible(false);
      return;
    }
    setToastVisible(true);
    if (!ready) return;
    const timer = window.setTimeout(() => setToastVisible(false), 4200);
    return () => window.clearTimeout(timer);
  }, [trimmed, quiet, ready]);

  return <>
    <header className={`topbar space-topbar${minimalTitle ? ' is-minimal' : ''}`}>
      <button
        className="space-icon-button nav-toggle"
        type="button"
        onClick={onToggleNav}
        aria-label={navCollapsed ? '展开侧栏' : '收起侧栏'}
        aria-expanded={!navCollapsed}
      >
        <SpaceIcon name="menu" />
      </button>
      {!minimalTitle && (
        <div className="brand-block">
          <div className="brand-line">
            {workspaceName && (
              <>
                <span className="topbar-crumb" title={workspaceName}>{workspaceName}</span>
                <span className="topbar-crumb-sep" aria-hidden="true">/</span>
              </>
            )}
            <h1 className="brand" title={subtitle ? `${title} · ${subtitle}` : title}>{title}</h1>
            {statusBadge}
          </div>
          {!workspaceName && (subtitle || description) && (
            <div className="brand-sub" title={subtitle || description}>
              {subtitle || description}
            </div>
          )}
        </div>
      )}
      <div className="topbar-spacer" />
      <div className="topbar-actions">
        {children}
        <ThemeControl theme={theme} disabled={!ready} onChange={onThemeChange} />
      </div>
    </header>
    {toastVisible && trimmed && (
      <div className={`space-toast${ready ? '' : ' is-disconnected'}`} role="status" aria-live="polite">
        <span className={`connection-dot${ready ? ' connected' : ''}`} aria-hidden="true" />
        <span className="space-toast-text">{trimmed}</span>
        {ready && (
          <button
            type="button"
            className="space-toast-dismiss"
            aria-label="关闭提示"
            onClick={() => setToastVisible(false)}
          >
            ×
          </button>
        )}
      </div>
    )}
  </>;
}
