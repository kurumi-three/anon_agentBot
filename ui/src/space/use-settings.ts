import { useCallback, useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';

function buildSettingsTarget(baseHref: string, page: string, workspaceId?: string): { base: string; href: string } {
  const target = new URL(baseHref, window.location.href);
  if (page) target.searchParams.set('page', page);
  if (workspaceId) target.searchParams.set('workspaceId', workspaceId);
  else target.searchParams.delete('workspaceId');
  const cleanBase = new URL(target.href);
  cleanBase.searchParams.delete('page');
  cleanBase.searchParams.delete('workspaceId');
  return { base: cleanBase.href, href: target.href };
}

/** A later open or close invalidates every older settings response. */
export function useSettings(
  bridge: TaskBridgeClient | null,
  setMessage: (message: string) => void,
  options?: { idlePrewarmPage?: string },
) {
  const [settingsUrl, setSettingsUrl] = useState('');
  const [prewarmUrl, setPrewarmUrl] = useState('');
  const [settingsLoading, setSettingsLoading] = useState(false);
  const settingsRequest = useRef<AbortController | null>(null);
  const cachedBaseUrl = useRef('');
  const idlePrewarmPage = options?.idlePrewarmPage || '';

  const closeSettings = useCallback(() => {
    settingsRequest.current?.abort();
    settingsRequest.current = null;
    setSettingsLoading(false);
    setSettingsUrl('');
  }, []);

  const openSettings = useCallback(async (page: string, workspaceId?: string) => {
    if (!bridge) { setMessage('正在连接桌宠，请稍后重试。'); return; }
    settingsRequest.current?.abort();
    const request = new AbortController();
    settingsRequest.current = request;

    const warmBase = cachedBaseUrl.current;
    if (warmBase) {
      // Instant open: reuse the verified local admin base URL in 0ms while verifying in background.
      setSettingsLoading(false);
      setSettingsUrl(buildSettingsTarget(warmBase, page, workspaceId).href);
    } else {
      setSettingsLoading(true);
    }

    try {
      const result = await bridge.openSettings(page, request.signal);
      if (request.signal.aborted || settingsRequest.current !== request) return;
      if (result.ok && result.url) {
        const resolved = buildSettingsTarget(result.url, '', workspaceId);
        const targetUrl = new URL(result.url, window.location.href);
        if (workspaceId) targetUrl.searchParams.set('workspaceId', workspaceId);
        if (!warmBase || resolved.base !== warmBase) {
          cachedBaseUrl.current = resolved.base;
          setPrewarmUrl(result.url);
          setSettingsUrl(targetUrl.href);
        }
      } else {
        cachedBaseUrl.current = '';
        if (warmBase) setSettingsUrl('');
        setMessage(result.reason || '无法打开设置。');
      }
    } catch {
      if (!request.signal.aborted && settingsRequest.current === request) {
        cachedBaseUrl.current = '';
        if (warmBase) setSettingsUrl('');
        setMessage('无法打开设置，请重新启动桌宠后重试。');
      }
    } finally {
      if (!request.signal.aborted && settingsRequest.current === request) {
        settingsRequest.current = null;
        setSettingsLoading(false);
      }
    }
  }, [bridge, setMessage]);

  useEffect(() => {
    cachedBaseUrl.current = '';
    setPrewarmUrl('');
    closeSettings();
    return () => { settingsRequest.current?.abort(); settingsRequest.current = null; };
  }, [bridge, closeSettings]);

  useEffect(() => {
    if (!bridge || !idlePrewarmPage) return;
    if (typeof window !== 'undefined' && 'happyDOM' in window) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      if (cachedBaseUrl.current || settingsRequest.current) return;
      void bridge.openSettings(idlePrewarmPage, controller.signal).then(result => {
        if (controller.signal.aborted || !result.ok || !result.url) return;
        if (!cachedBaseUrl.current) {
          cachedBaseUrl.current = buildSettingsTarget(result.url, '').base;
          setPrewarmUrl(result.url);
        }
      }).catch(() => undefined);
    }, 900);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [bridge, idlePrewarmPage]);

  return { settingsUrl, prewarmUrl, settingsLoading, openSettings, closeSettings };
}
