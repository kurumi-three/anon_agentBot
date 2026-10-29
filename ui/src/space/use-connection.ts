import { useCallback, useEffect, useState } from 'react';
import { connectTaskBridge, type TaskBridgeClient } from '../bridge';
import type { Snapshot } from '../types';
import { applyTheme } from '../lib/theme';
import { emptySnapshot } from '../lib/snapshot';

/** Own the connection subscription, snapshot and persisted theme together. */
export function useSpaceConnection(setMessage: (message: string) => void) {
  const [bridge, setBridge] = useState<TaskBridgeClient | null>(null);
  const [snapshot, setSnapshot] = useState<Snapshot>(emptySnapshot);
  const applySnapshot = useCallback((next: Snapshot) => {
    setSnapshot(next);
    return next;
  }, []);

  const runAction = useCallback(
    async (action: () => Promise<Snapshot>) => {
      const next = await action();
      applySnapshot(next);
      return next;
    },
    [applySnapshot],
  );

  // 外观主题：把 Python 下发的结果写进 DOM（品牌色变量 + data-theme）。
  // 判断逻辑全在纯函数里（lib/theme.ts），这里只负责在快照变化时调用。
  useEffect(() => {
    applyTheme(snapshot.theme);
  }, [snapshot.theme]);

  const onThemeChange = useCallback(
    async (presetId: string, mode: string) => {
      if (!bridge) return;
      // 走桥接而不是本地 state：让设置页与顶栏共用 Python 侧那一份持久化，
      // 返回值就是新快照，applySnapshot 会顺带把 data-theme 一起更新。
      const next = await bridge.setTheme(presetId, mode);
      applySnapshot(next);
    },
    [applySnapshot, bridge],
  );

  // 连接 bridge
  useEffect(() => {
    let disposed = false;
    let unsubscribe: () => void = () => undefined;
    let receivedSnapshot = false;
    connectTaskBridge().then(async (client) => {
      if (disposed) return;
      setBridge(client);
      setMessage(client.native ? '已连接 Python' : '浏览器预览模式');
      unsubscribe = client.subscribe((next) => {
        if (!disposed) { receivedSnapshot = true; applySnapshot(next); }
      });
      const next = await client.snapshot();
      if (!disposed && !receivedSnapshot) applySnapshot(next);
    }).catch(() => {
      if (!disposed) setMessage('连接桌宠空间失败，请重新打开空间后重试。');
    });
    return () => {
      disposed = true;
      unsubscribe();
    };
  }, [applySnapshot, setMessage]);

  return { bridge, snapshot, applySnapshot, runAction, onThemeChange };
}
