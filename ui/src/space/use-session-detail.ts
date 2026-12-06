import { useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { AgentSessionCard, AgentSessionDetail } from '../types';
import { eventChangesSessionDetail, mergeSessionUpdates } from '../lib/session-sync';

/** Full detail, incremental messages and structural-event refresh share one scope. */
export function useSessionDetail(
  bridge: TaskBridgeClient | null, conversationVisible: boolean,
  selectedSessionId: string | null, focusedCard: AgentSessionCard | null,
) {
  const [detail, setDetail] = useState<AgentSessionDetail | null>(null);
  const [detailRevision, setDetailRevision] = useState(0);
  const [detailLoading, setDetailLoading] = useState(false);
  const detailScope = useRef({ sessionId: selectedSessionId, detail });
  detailScope.current = { sessionId: conversationVisible ? selectedSessionId : null, detail };
  useEffect(() => {
    if (!bridge) return;
    let refreshTimer: ReturnType<typeof setTimeout> | undefined;
    let refreshSessionId: string | null = null;
    const unsubscribe = bridge.subscribeAgentEvents((event) => {
      const scope = detailScope.current;
      if (refreshSessionId !== scope.sessionId) {
        clearTimeout(refreshTimer);
        refreshTimer = undefined;
        refreshSessionId = scope.sessionId;
      }
      if (eventChangesSessionDetail(event, scope.sessionId, scope.detail) && refreshTimer === undefined) {
        const sessionId = scope.sessionId;
        refreshTimer = setTimeout(() => {
          refreshTimer = undefined;
          if (detailScope.current.sessionId === sessionId) setDetailRevision(value => value + 1);
        }, 150);
      }
    });
    return () => { unsubscribe(); clearTimeout(refreshTimer); };
  }, [bridge]);

  // 首次进入、状态或会话树变化时重拉完整详情。
  useEffect(() => {
    if (!conversationVisible || !bridge || !selectedSessionId) {
      setDetail(null);
      setDetailLoading(false);
      return;
    }
    let disposed = false;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    setDetailLoading(true);
    void bridge
      .sessionDetail(selectedSessionId)
      .then((d) => {
        if (disposed) return;
        setDetail(current => d && current?.session.id === d.session.id &&
          (current.filePolicy?.revision || 0) > (d.filePolicy?.revision || 0)
          ? { ...d, filePolicy: current.filePolicy } : d);
        setDetailLoading(false);
      })
      .catch(() => {
        if (disposed) return;
        setDetail(current => current?.session.id === selectedSessionId ? current : null);
        setDetailLoading(false);
        retryTimer = setTimeout(() => setDetailRevision(value => value + 1), 1000);
      });
    return () => {
      disposed = true;
      clearTimeout(retryTimer);
    };
  }, [
    conversationVisible,
    bridge,
    selectedSessionId,
    focusedCard?.status,
    focusedCard?.childCount,
    focusedCard?.activeChildCount,
    focusedCard?.agentRunCount,
    focusedCard?.activeAgentCount,
    focusedCard?.handoffCount,
    focusedCard?.activeHandoffCount,
    focusedCard?.resourceCount,
    focusedCard?.commandCount,
    focusedCard?.pendingCommandCount,
    focusedCard?.pendingInteractionCount,
    focusedCard?.controllable,
    detailRevision,
  ]);

  // 普通新增消息按 version 增量读取，避免每条发言都重拉整场记录。
  useEffect(() => {
    if (!conversationVisible || !bridge || !focusedCard || !detail) return;
    if (detail.session.id !== focusedCard.id) return;
    const sessionId = focusedCard.id;
    const wantedVersion = Number(focusedCard.latestVersion || 0);
    const startingVersion = Number(detail.paging.nextVersion || 0);
    if (wantedVersion <= startingVersion) return;

    let disposed = false;
    void (async () => {
      let cursor = startingVersion;
      while (!disposed && cursor < wantedVersion) {
        const updates = await bridge.sessionUpdates(sessionId, cursor, 200);
        if (disposed || !updates) return;
        setDetail((current) =>
          current && current.session.id === sessionId
            ? mergeSessionUpdates(current, updates)
            : current,
        );
        if (updates.nextVersion <= cursor) break;
        cursor = updates.nextVersion;
        if (!updates.hasMore) break;
      }
    })().catch(() => {
      if (!disposed) setDetailRevision((value) => value + 1);
    });

    return () => {
      disposed = true;
    };
  }, [
    conversationVisible,
    bridge,
    detail?.paging.nextVersion,
    detail?.session.id,
    focusedCard?.id,
    focusedCard?.latestVersion,
  ]);

  return { detail, setDetail, detailLoading, setDetailRevision };
}
