import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { ThemeState } from '../types';
import { BRAND_CSS_VARS, brandVariables } from '../lib/theme';
import { useSettings } from './use-settings';

export interface SettingsHostHandle {
  openSettings: (page: string, workspaceId?: string) => void;
  closeSettings: () => void;
}

function withEmbedParam(rawUrl: string, dark?: boolean): string {
  if (!rawUrl) return '';
  const hashIdx = rawUrl.indexOf('#');
  let base = hashIdx >= 0 ? rawUrl.slice(0, hashIdx) : rawUrl;
  const hash = hashIdx >= 0 ? rawUrl.slice(hashIdx) : '';
  if (!/(?:^|[?&])embed=1(?:&|$)/.test(base)) {
    base = `${base}${base.includes('?') ? '&' : '?'}embed=1`;
  }
  if (dark === true && !/(?:^|[?&])theme=(?:dark|light)(?:&|$)/.test(base)) {
    base = `${base}${base.includes('?') ? '&' : '?'}theme=dark`;
  }
  return `${base}${hash}`;
}

function frameSessionKey(rawUrl: string): string {
  if (!rawUrl) return '';
  try {
    const parsed = new URL(rawUrl, typeof window !== 'undefined' ? window.location.href : 'http://127.0.0.1');
    parsed.searchParams.delete('page');
    parsed.searchParams.delete('workspaceId');
    parsed.searchParams.delete('theme');
    return `${parsed.origin}${parsed.pathname}?${parsed.searchParams.toString()}${parsed.hash}`;
  } catch {
    return rawUrl;
  }
}

export const SettingsHost = forwardRef<
  SettingsHostHandle,
  {
    bridge: TaskBridgeClient | null;
    setMessage: (message: string) => void;
    dark?: boolean;
    theme?: ThemeState | null;
    defaultPage?: string;
    onClosed?: () => void;
  }
>(function SettingsHost({ bridge, setMessage, dark, theme, defaultPage = 'general', onClosed }, ref) {
  const { settingsUrl, prewarmUrl, settingsLoading, openSettings, closeSettings } = useSettings(
    bridge,
    setMessage,
    { idlePrewarmPage: defaultPage },
  );

  const closedTimer = useRef<ReturnType<typeof setTimeout>>();
  useEffect(() => () => clearTimeout(closedTimer.current), []);
  const handleClose = useCallback(() => {
    const wasOpen = Boolean(settingsUrl) || settingsLoading;
    closeSettings();
    if (wasOpen && onClosed) {
      clearTimeout(closedTimer.current);
      closedTimer.current = setTimeout(onClosed, 60);
    }
  }, [settingsUrl, settingsLoading, closeSettings, onClosed]);

  useImperativeHandle(
    ref,
    () => ({
      openSettings: (page: string, workspaceId?: string) => {
        void openSettings(page, workspaceId);
      },
      closeSettings: handleClose,
    }),
    [openSettings, handleClose],
  );

  return (
    <SettingsOverlay
      settingsUrl={settingsUrl}
      prewarmUrl={prewarmUrl}
      settingsLoading={settingsLoading}
      closeSettings={handleClose}
      dark={dark}
      theme={theme}
    />
  );
});

export function SettingsOverlay({
  settingsUrl,
  prewarmUrl = '',
  settingsLoading,
  closeSettings,
  dark,
  theme,
}: {
  settingsUrl: string;
  prewarmUrl?: string;
  settingsLoading: boolean;
  closeSettings: () => void;
  dark?: boolean;
  theme?: ThemeState | null;
}) {
  const frameRef = useRef<HTMLIFrameElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const closeRef = useRef<HTMLButtonElement | null>(null);
  const restoreFocusRef = useRef<HTMLElement | null>(null);
  const closeCallback = useRef(closeSettings);
  closeCallback.current = closeSettings;
  const latestUrlRef = useRef(settingsUrl);
  latestUrlRef.current = settingsUrl;

  const [warmState, setWarmState] = useState<{ src: string; key: string; ready: boolean }>({
    src: '',
    key: '',
    ready: false,
  });

  const candidateUrl = settingsUrl || prewarmUrl;
  const embedUrl = withEmbedParam(candidateUrl, dark);
  const nextKey = frameSessionKey(embedUrl);
  let activeSrc = warmState.src;
  let activeReady = warmState.ready;
  if (embedUrl && nextKey !== warmState.key) {
    activeSrc = embedUrl;
    activeReady = false;
    setWarmState({ src: embedUrl, key: nextKey, ready: false });
  }

  const isOpen = Boolean(settingsUrl) || settingsLoading;

  const syncFrameVisibility = useCallback(() => {
    const frame = frameRef.current;
    if (frame?.src) frame.contentWindow?.postMessage({ type: 'personai:settings-visibility', visible: isOpen }, new URL(frame.src).origin);
  }, [isOpen]);
  useLayoutEffect(() => { syncFrameVisibility(); }, [syncFrameVisibility, warmState.ready]);

  const syncFrameTheme = useCallback(() => {
    const frame = frameRef.current;
    const win = frame?.contentWindow;
    if (!frame?.src || !win) return;
    const isDark =
      typeof theme?.dark === 'boolean'
        ? theme.dark
        : typeof dark === 'boolean'
          ? dark
          : typeof document !== 'undefined' &&
            document.documentElement.getAttribute('data-theme') === 'dark';
    // 直接按当前 ThemeState 计算品牌色阶，避免 useLayoutEffect 早于父级 applyTheme 读取到旧 DOM 行内值。
    let brand: Record<string, string>;
    if (theme) {
      brand = brandVariables(theme);
    } else {
      const root = typeof document !== 'undefined' ? document.documentElement : null;
      brand = {};
      for (const name of BRAND_CSS_VARS) {
        const value = root?.style.getPropertyValue(name).trim();
        if (value) brand[name] = value;
      }
    }
    try {
      const targetOrigin = new URL(frame.src, typeof window !== 'undefined' ? window.location.href : 'http://127.0.0.1').origin;
      win.postMessage(
        { type: 'personai:theme-sync', theme: isDark ? 'dark' : 'light', brand },
        targetOrigin,
      );
    } catch {
      // Ignore cross-frame postMessage errors before frame is ready.
    }
  }, [dark, theme]);

  const syncFrameNavigation = useCallback((reopen: boolean) => {
    const raw = latestUrlRef.current;
    const frame = frameRef.current;
    const win = frame?.contentWindow;
    if (!raw || !frame?.src || !win) return;
    try {
      const baseHref = typeof window !== 'undefined' ? window.location.href : 'http://127.0.0.1';
      const parsed = new URL(raw, baseHref);
      const page = parsed.searchParams.get('page') || '';
      const workspaceId = parsed.searchParams.get('workspaceId') || '';
      if (!page && !workspaceId && !reopen) return;
      const targetOrigin = new URL(frame.src, baseHref).origin;
      win.postMessage({ type: 'personai:navigate', page, workspaceId, reopen }, targetOrigin);
    } catch {
      // Ignore malformed URLs or cross-frame postMessage errors.
    }
  }, []);

  useLayoutEffect(() => {
    syncFrameTheme();
  }, [warmState.ready, syncFrameTheme]);

  useLayoutEffect(() => {
    if (settingsUrl && warmState.ready) syncFrameNavigation(true);
  }, [settingsUrl, warmState.ready, syncFrameNavigation]);

  useLayoutEffect(() => {
    if (overlayRef.current) overlayRef.current.inert = !isOpen;
  }, [isOpen, activeSrc]);

  useLayoutEffect(() => {
    const overlay = overlayRef.current;
    if (!isOpen) {
      // React may restore selection after cleanup on a retained iframe. Restore after that commit too.
      const target = restoreFocusRef.current;
      restoreFocusRef.current = null;
      if (target?.isConnected && !target.closest('[inert]')) target.focus({ preventScroll: true });
      return;
    }
    if (!overlay) return;
    window.getSelection?.()?.removeAllRanges?.();
    const previousFocus = document.activeElement;
    // Isolate siblings at each ancestor, leaving the overlay and its iframe active.
    const background = new Map<HTMLElement, boolean>();
    let branch: HTMLElement = overlay;
    while (branch.parentElement) {
      for (const sibling of Array.from(branch.parentElement.children)) {
        if (sibling !== branch && sibling instanceof HTMLElement) {
          background.set(sibling, sibling.inert);
          sibling.inert = true;
        }
      }
      branch = branch.parentElement;
      if (branch === document.body) break;
    }
    closeRef.current?.focus({ preventScroll: true });
    const focusFrame = (edge: 'first' | 'last') => {
      const frame = frameRef.current;
      if (!frame) return;
      frame.focus();
      frame.contentWindow?.postMessage({ type: 'personai:focus-settings', edge }, new URL(frame.src).origin);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Escape' && !event.repeat) {
        event.preventDefault();
        closeCallback.current();
      }
      if (event.key === 'Tab') {
        event.preventDefault();
        focusFrame(event.shiftKey ? 'last' : 'first');
      }
    };
    const onFocus = (event: FocusEvent) => {
      if (event.target instanceof Node && !overlay.contains(event.target)) {
        if (document.activeElement === frameRef.current) return;
        closeRef.current?.focus({ preventScroll: true });
      }
    };
    const onMessage = (event: MessageEvent) => {
      const frame = frameRef.current;
      if (!frame || event.source !== frame.contentWindow || event.origin !== new URL(frame.src).origin) return;
      if (event.data?.type === 'personai:close-settings') closeCallback.current();
      if (event.data?.type === 'personai:focus-settings-close') closeRef.current?.focus({ preventScroll: true });
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('message', onMessage);
    document.addEventListener('focusin', onFocus);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('message', onMessage);
      document.removeEventListener('focusin', onFocus);
      background.forEach((inert, element) => { element.inert = inert; });
      if (previousFocus instanceof HTMLElement && previousFocus.isConnected && !previousFocus.closest('[inert]')) {
        restoreFocusRef.current = previousFocus;
        previousFocus.focus({ preventScroll: true });
      }
    };
  }, [isOpen]);

  if (!isOpen && !activeSrc) return null;

  return (
    <div
      ref={overlayRef}
      className={'space-settings-overlay' + (isOpen ? '' : ' is-hidden')}
      role={isOpen ? 'dialog' : undefined}
      aria-modal={isOpen ? 'true' : undefined}
      aria-hidden={isOpen ? undefined : 'true'}
      aria-label={isOpen ? '设置' : undefined}
    >
      <div className="space-settings-mask" aria-hidden="true" onClick={closeSettings} />
      <div className={'space-settings-dialog is-fullview' + (activeReady ? ' is-ready' : '')}>
        <button
          ref={closeRef}
          className="space-settings-close"
          type="button"
          onClick={closeSettings}
          aria-label="关闭设置"
          title="返回工作台 (Esc)"
        >
          <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" aria-hidden="true">
            <path d="M4 4l8 8M12 4l-8 8" />
          </svg>
        </button>
        {!activeReady && (
          <div className="space-settings-boot" role="status">
            <span className="space-settings-spinner" aria-hidden="true" />
            <span>正在打开设置…</span>
          </div>
        )}
        {activeSrc && (
          <iframe
            ref={frameRef}
            className="space-settings-frame"
            src={activeSrc}
            aria-label="设置面板"
            referrerPolicy="no-referrer"
            tabIndex={isOpen ? 0 : -1}
            onLoad={() => {
              window.getSelection?.()?.removeAllRanges?.();
              setWarmState(prev => (prev.ready ? prev : { ...prev, ready: true }));
              syncFrameTheme();
              syncFrameVisibility();
              syncFrameNavigation(false);
            }}
          />
        )}
      </div>
    </div>
  );
}
