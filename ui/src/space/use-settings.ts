import { useCallback, useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';

/** A later open or close invalidates every older settings response. */
export function useSettings(bridge: TaskBridgeClient | null, setMessage: (message: string) => void) {
  const [settingsUrl, setSettingsUrl] = useState('');
  const [settingsLoading, setSettingsLoading] = useState(false);
  const settingsRequest = useRef<AbortController | null>(null);
  const closeSettings = useCallback(() => {
    settingsRequest.current?.abort();
    settingsRequest.current = null;
    setSettingsLoading(false);
    setSettingsUrl('');
  }, []);
  const openSettings = useCallback(async (page: string) => {
    if (!bridge) { setMessage('正在连接桌宠，请稍后重试。'); return; }
    settingsRequest.current?.abort();
    const request = new AbortController();
    settingsRequest.current = request;
    setSettingsLoading(true);
    try {
      const result = await bridge.openSettings(page, request.signal);
      if (request.signal.aborted || settingsRequest.current !== request) return;
      if (result.ok && result.url) setSettingsUrl(result.url);
      else setMessage(result.reason || '无法打开设置。');
    } catch {
      if (!request.signal.aborted && settingsRequest.current === request) setMessage('无法打开设置，请重新启动桌宠后重试。');
    } finally {
      if (!request.signal.aborted && settingsRequest.current === request) {
        settingsRequest.current = null;
        setSettingsLoading(false);
      }
    }
  }, [bridge, setMessage]);
  useEffect(() => {
    closeSettings();
    return () => { settingsRequest.current?.abort(); settingsRequest.current = null; };
  }, [bridge, closeSettings]);
  return { settingsUrl, settingsLoading, openSettings, closeSettings };
}
