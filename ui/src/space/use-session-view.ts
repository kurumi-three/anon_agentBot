import { useMemo } from 'react';
import type { AgentPendingInteraction, AgentSessionCard, AgentSessionDetail, Selection, Snapshot } from '../types';
import { deriveStage, friendlySessionError, sessionIsActive, type LiveRuns } from '../lib/derive';
import { buildChatItems } from '../lib/chat';
import type { ComposerMode } from '../components/Composer';

interface SessionViewOptions {
  detail: AgentSessionDetail | null;
  focusedCard: AgentSessionCard | null;
  agentTargets: NonNullable<Snapshot['agentTargets']>;
  liveRuns: LiveRuns;
  snapshot: Snapshot;
  selection: Selection;
  sessions: AgentSessionCard[];
}

/** Derive presentation data; this module never sends a bridge command. */
export function useSessionView({ detail, focusedCard, agentTargets, liveRuns, snapshot, selection, sessions }: SessionViewOptions) {
  // ── 派生视图数据 ──
  const stageState = useMemo(
    () => deriveStage(detail, focusedCard, agentTargets, liveRuns),
    [agentTargets, detail, focusedCard, liveRuns],
  );

  const chatItems = useMemo(
    () =>
      buildChatItems({
        detail,
        card: focusedCard,
        liveRuns,
        agentTargets,
        helpers: snapshot.helpers,
      }),
    [agentTargets, detail, focusedCard, liveRuns, snapshot.helpers],
  );

  // 参与能力：聚焦会话参与者 + 会话树里被引用到的帮手。
  const members = useMemo(() => {
    const list: Array<{ id: string; name: string; tint?: string }> = [];
    const seen = new Set<string>();
    const push = (id: string, name: string, tint?: string) => {
      if (!id || seen.has(id)) return;
      seen.add(id);
      list.push({ id, name, tint });
    };
    if (focusedCard) {
      for (const p of focusedCard.participants) {
        const helper = snapshot.helpers.find((h) => h.id === p.id);
        push(p.id, p.name || p.id, helper?.tint);
      }
      if (detail?.session.id === focusedCard.id) {
        const referencedTargetIds = new Set([
          detail.session.agent_target_id,
          ...(detail.relatedSessions || []).map((session) => session.agent_target_id),
          ...(detail.children || []).map((session) => session.agent_target_id),
          ...(detail.handoffs || []).map((handoff) => handoff.target_id),
        ]);
        for (const targetId of referencedTargetIds) {
          const target = agentTargets.find((item) => item.id === targetId);
          if (!target?.memberId) continue;
          const helper = snapshot.helpers.find((item) => item.id === target.memberId);
          push(
            target.memberId,
            helper?.name || target.name || target.memberId,
            helper?.tint || target.tint,
          );
        }
      }
    }
    return list;
  }, [agentTargets, detail, focusedCard, snapshot.helpers]);

  const selectedHelper = useMemo(
    () => (selection?.type === 'helper' ? snapshot.helpers.find((h) => h.id === selection.id) || null : null),
    [selection, snapshot.helpers],
  );
  const selectedHelperSessions = useMemo(
    () =>
      selectedHelper
        ? sessions.filter((session) =>
            session.participants.some((participant) => participant.id === selectedHelper.id),
          )
        : [],
    [selectedHelper, sessions],
  );
  const latestErrorMessage = useMemo(
    () =>
      detail
        ? friendlySessionError(
            [...detail.messages].reverse().find((item) => item.kind === 'error')?.content,
          )
        : '',
    [detail],
  );
  const waitingInteraction = useMemo<AgentPendingInteraction | null>(() => {
    if (!focusedCard || !sessionIsActive(focusedCard.status)) return null;
    const rootSessionId = focusedCard.root_session_id || focusedCard.id;
    const live = Object.values(liveRuns.bySession)
      .filter(
        (run) =>
          run.status === 'waiting' &&
          Boolean(run.interactionId) &&
          (run.sessionId === focusedCard.id ||
            run.parentSessionId === focusedCard.id ||
            run.rootSessionId === rootSessionId),
      )
      .sort((a, b) => b.revision - a.revision)[0];
    if (live) {
      const notes = live.interaction?.notes;
      const question = live.interaction?.type === 'question';
      const maxLength = live.interaction?.maxLength;
      const scope = live.interaction?.approvalScope as AgentPendingInteraction['approvalScope'];
      const approvalScope = typeof scope?.tool === 'string' && typeof scope?.directory === 'string' ? scope : undefined;
      return {
        interactionId: live.interactionId,
        sessionId: live.sessionId,
        turnId: live.turnId,
        targetId: live.targetId,
        parentSessionId: live.parentSessionId,
        rootSessionId: live.rootSessionId || rootSessionId,
        type: question ? 'question' : 'confirmation',
        status: 'waiting',
        title: live.interactionTitle || '需要你的确认',
        message: live.interactionText || '当前操作需要确认后才能继续。',
        risk: live.interactionRisk || 'medium',
        action: live.interactionAction,
        ...(Array.isArray(notes) ? { notes: notes.map(String) } : {}),
        ...(question && typeof maxLength === 'number' ? { maxLength } : {}),
        ...(!question && approvalScope ? { approvalScope } : {}),
        createdAt: '',
      };
    }
    if (!detail || detail.session.id !== focusedCard.id) return null;
    return (
      [...(detail.pendingInteractions || [])]
        .filter((item) => item.status === 'waiting')
        .sort((a, b) => b.createdAt.localeCompare(a.createdAt))[0] || null
    );
  }, [detail, focusedCard, liveRuns.bySession]);
  const pendingInteractionKey = waitingInteraction
    ? JSON.stringify([waitingInteraction.sessionId, waitingInteraction.interactionId])
    : '';
  const canContinueFocusedSession = Boolean(
    focusedCard &&
      !sessionIsActive(focusedCard.status) &&
      focusedCard.agent_target_id &&
      ['agent', 'task', 'chat'].includes(focusedCard.kind),
  );
  const focusedMultiAgentActive = Boolean(
    focusedCard &&
      sessionIsActive(focusedCard.status) &&
      ['discussion', 'delegation'].includes(focusedCard.kind),
  );
  const focusedDetail =
    detail && detail.session.id === focusedCard?.id ? detail : null;
  // 验收看的是"当前产出"：卡片上的记录带 stale 标记，详情里带历史。
  const focusedEvaluation = focusedCard?.evaluation ?? focusedDetail?.evaluation ?? null;
  const focusedEvaluationHistory = focusedDetail?.evaluationHistory || [];
  const focusedDeliverable = useMemo(() => {
    if (!focusedDetail) return '';
    const sorted = [...focusedDetail.messages].sort((a, b) => b.version - a.version);
    const summary = sorted.find((item) => item.kind === 'summary');
    if (summary) return summary.content || '';
    const reply = sorted.find(
      (item) => item.role === 'assistant' && !['error', 'lifecycle'].includes(item.kind) && item.content,
    );
    return reply?.content || '';
  }, [focusedDetail]);
  const focusedControllerAvailable = Boolean(
    focusedCard && sessionIsActive(focusedCard.status) &&
      focusedCard?.controllable !== false &&
      focusedDetail?.controllable !== false,
  );
  const pendingControlCount =
    focusedCard?.pendingCommandCount ??
    (focusedDetail
      ? focusedDetail.commands.filter((command) =>
          ['pending', 'processing'].includes(command.status),
        ).length
      : 0);

  const composerMode: ComposerMode = useMemo(() => {
    if (!focusedCard) return 'none';
    if (focusedMultiAgentActive) {
      return focusedControllerAvailable ? 'discussion' : 'blocked';
    }
    if (
      sessionIsActive(focusedCard.status) &&
      ['agent', 'task', 'chat'].includes(focusedCard.kind)
    ) {
      return focusedControllerAvailable ? 'agent-live' : 'blocked';
    }
    if (canContinueFocusedSession) return 'continue';
    if (!sessionIsActive(focusedCard.status)) return 'archived';
    return 'none';
  }, [
    canContinueFocusedSession,
    focusedCard,
    focusedControllerAvailable,
    focusedMultiAgentActive,
  ]);

  return { stageState, chatItems, members, selectedHelper, selectedHelperSessions, latestErrorMessage, waitingInteraction, pendingInteractionKey, canContinueFocusedSession, focusedMultiAgentActive, focusedDetail, focusedEvaluation, focusedEvaluationHistory, focusedDeliverable, focusedControllerAvailable, pendingControlCount, composerMode };
}
