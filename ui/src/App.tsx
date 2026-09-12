import { useCallback, useEffect, useMemo, useReducer, useState } from 'react';
import { connectTaskBridge, TaskBridgeClient } from './bridge';
import type {
  AgentPendingInteraction,
  AgentSessionCard,
  AgentSessionDetail,
  InteractionDecision,
  Selection,
  Snapshot,
} from './types';
import {
  clientSubmitId,
  deriveStage,
  discussionControlMessage,
  friendlySessionError,
  emptyLiveRuns,
  runtimeEventReducer,
  sessionActionMessage,
  sessionIsActive,
} from './lib/derive';
import { buildChatItems } from './lib/chat';
import { mergeSessionUpdates } from './lib/session-sync';
import { selectWorkspace } from './lib/workspace';
import {
  initializeSessionReadState,
  loadSessionReadState,
  markSessionSeen,
  saveSessionReadState,
  sessionUnreadCount,
} from './lib/session-read-state';
import { SessionList } from './components/SessionList';
import { ChatView } from './components/ChatView';
import { Composer, type ComposerMode } from './components/Composer';
import { MemberRail } from './components/MemberRail';
import { TaskComposerDialog } from './components/TaskComposerDialog';

const emptySnapshot: Snapshot = {
  helpers: [],
  tasks: [],
  agentSessions: {
    counts: {
      total: 0,
      running: 0,
      completed: 0,
      failed: 0,
      cancelled: 0,
      byStatus: {},
      byKind: {},
    },
    sessions: [],
  },
};

export function App() {
  const [bridge, setBridge] = useState<TaskBridgeClient | null>(null);
  const [snapshot, setSnapshot] = useState<Snapshot>(emptySnapshot);
  const [selection, setSelection] = useState<Selection>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [pinnedSessionId, setPinnedSessionId] = useState<string | null>(null);
  const [followLatest, setFollowLatest] = useState(true);
  const [autoFocusId, setAutoFocusId] = useState<string | null>(null);
  const [detail, setDetail] = useState<AgentSessionDetail | null>(null);
  const [detailRevision, setDetailRevision] = useState(0);
  const [liveRuns, dispatchLiveRun] = useReducer(runtimeEventReducer, emptyLiveRuns);
  const [detailLoading, setDetailLoading] = useState(false);
  const [message, setMessage] = useState('连接中…');
  const [query, setQuery] = useState('');
  const [archiveCatalog, setArchiveCatalog] = useState<AgentSessionCard[]>([]);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [archiveLoading, setArchiveLoading] = useState(false);
  const [archiveRequestRevision, setArchiveRequestRevision] = useState(0);
  const [archiveQuery, setArchiveQuery] = useState('');
  const [archiveStatus, setArchiveStatus] = useState('all');
  const [archiveKind, setArchiveKind] = useState('all');
  const [continueDraft, setContinueDraft] = useState('');
  const [continueBusy, setContinueBusy] = useState(false);
  const [discussionDraft, setDiscussionDraft] = useState('');
  const [discussionTarget, setDiscussionTarget] = useState('coordinator');
  const [controlBusy, setControlBusy] = useState<string | null>(null);
  const [cancelBusyId, setCancelBusyId] = useState<string | null>(null);
  const [deleteBusyId, setDeleteBusyId] = useState<string | null>(null);
  const [retryBusyId, setRetryBusyId] = useState<string | null>(null);
  const [openKnowledgeId, setOpenKnowledgeId] = useState<string | null>(null);
  const [knowledgeBusyId, setKnowledgeBusyId] = useState<string | null>(null);
  const [taskDialogOpen, setTaskDialogOpen] = useState(false);
  const [taskDialogBusy, setTaskDialogBusy] = useState(false);
  const [taskDialogInitialMemberIds, setTaskDialogInitialMemberIds] = useState<string[]>([]);
  const [readState, setReadState] = useState(loadSessionReadState);
  const [interactionBusy, setInteractionBusy] = useState<InteractionDecision | null>(null);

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

  // 连接 bridge
  useEffect(() => {
    let disposed = false;
    let unsubscribe: () => void = () => undefined;
    connectTaskBridge().then(async (client) => {
      if (disposed) return;
      setBridge(client);
      setMessage(client.native ? '已连接 Python' : '浏览器预览模式');
      unsubscribe = client.subscribe((next) => {
        if (!disposed) applySnapshot(next);
      });
      const next = await client.snapshot();
      if (!disposed) applySnapshot(next);
    });
    return () => {
      disposed = true;
      unsubscribe();
    };
  }, [applySnapshot]);

  // runtime 事件负责即时动画；新增持久消息走 version 增量，其它结构事件重拉 detail。
  useEffect(() => {
    if (!bridge) return;
    return bridge.subscribeAgentEvents((event) => {
      if (event.type.startsWith('agent.runtime.')) dispatchLiveRun(event);
      const controlMessages: Record<string, string> = {
        'discussion.paused': '协作已在安全检查点暂停',
        'discussion.resumed': '协作已继续',
        'discussion.instruction.applied': '新要求已进入当前协作',
        'discussion.agent.retrying': '正在让指定能力帮手补充一轮',
        'discussion.reconverging': '主桌宠正在重新整理交付',
      };
      if (controlMessages[event.type]) setMessage(controlMessages[event.type]);
      if (
        event.type !== 'agent.runtime.delta' &&
        event.type !== 'agent.message.created'
      ) {
        setDetailRevision((value) => value + 1);
      }
    });
  }, [bridge]);

  const sessions = useMemo(() => {
    const merged = new Map<string, AgentSessionCard>();
    for (const session of archiveCatalog) merged.set(session.id, session);
    for (const session of snapshot.agentSessions.sessions) merged.set(session.id, session);
    return Array.from(merged.values()).sort((a, b) =>
      b.updated_at.localeCompare(a.updated_at),
    );
  }, [archiveCatalog, snapshot.agentSessions.sessions]);
  useEffect(() => {
    setReadState((current) => initializeSessionReadState(current, sessions));
  }, [sessions]);
  useEffect(() => {
    saveSessionReadState(readState);
  }, [readState]);
  const unreadBySession = useMemo(
    () =>
      Object.fromEntries(
        sessions.map((session) => [
          session.id,
          sessionUnreadCount(readState, session),
        ]),
      ),
    [readState, sessions],
  );
  const agentTargets = useMemo(
    () => snapshot.agentTargets || [],
    [snapshot.agentTargets],
  );
  const waitingSessionIds = useMemo(() => {
    const ids = new Set<string>();
    for (const session of sessions) {
      if (Number(session.pendingInteractionCount || 0) > 0) ids.add(session.id);
    }
    for (const run of Object.values(liveRuns.bySession)) {
      if (run.status !== 'waiting') continue;
      for (const id of [run.sessionId, run.parentSessionId, run.rootSessionId]) {
        if (id) ids.add(id);
      }
    }
    return ids;
  }, [liveRuns.bySession, sessions]);
  const workspace = useMemo(
    () => selectWorkspace(sessions, snapshot.workspace, waitingSessionIds),
    [sessions, snapshot.workspace, waitingSessionIds],
  );
  const runningSessions = workspace.running;
  const archivedSessions = workspace.archive;
  const attentionSessions = workspace.attention;
  const waitingAttentionSession = attentionSessions.find(
    (session) => sessionIsActive(session.status),
  ) || null;
  const filteredArchivedSessions = useMemo(() => {
    const q = archiveQuery.trim().toLowerCase();
    const globalQuery = query.trim().toLowerCase();
    return archivedSessions.filter((session) => {
      if (archiveStatus !== 'all' && session.status !== archiveStatus) return false;
      if (archiveKind !== 'all' && session.kind !== archiveKind) return false;
      if (
        globalQuery &&
        ![
          session.title,
          session.topic,
          ...session.participants.map((participant) => participant.name),
        ].some((value) => (value || '').toLowerCase().includes(globalQuery))
      ) {
        return false;
      }
      if (!q) return true;
      return [
        session.title,
        session.topic,
        session.kind,
        ...session.participants.map((participant) => participant.name),
      ].some((value) => (value || '').toLowerCase().includes(q));
    });
  }, [archiveKind, archiveQuery, archiveStatus, archivedSessions, query]);
  const visibleArchivedSessions = archiveOpen
    ? filteredArchivedSessions
    : filteredArchivedSessions.slice(0, 5);

  // 有进行中的会话时，自动把焦点切到最新一场；结束后保留当前记录。
  useEffect(() => {
    if (!followLatest) return;
    const newestRunning = runningSessions[0]?.id;
    if (newestRunning && newestRunning !== autoFocusId) {
      setAutoFocusId(newestRunning);
    }
  }, [runningSessions, autoFocusId, followLatest]);

  const focusedSessionId = useMemo(() => {
    if (
      !followLatest &&
      pinnedSessionId &&
      sessions.some((s) => s.id === pinnedSessionId)
    ) {
      return pinnedSessionId;
    }
    if (autoFocusId && sessions.some((s) => s.id === autoFocusId)) {
      return autoFocusId;
    }
    return sessions[0]?.id || null;
  }, [pinnedSessionId, autoFocusId, followLatest, sessions]);

  const focusedCard = useMemo(
    () => sessions.find((s) => s.id === focusedSessionId) || null,
    [focusedSessionId, sessions],
  );

  useEffect(() => {
    setSelectedSessionId(focusedSessionId);
    setContinueDraft('');
    setDiscussionDraft('');
    setDiscussionTarget('coordinator');
  }, [focusedSessionId]);

  // 档案柜按需全量拉取
  useEffect(() => {
    if (!bridge || archiveRequestRevision === 0) return;
    let disposed = false;
    setArchiveLoading(true);
    void bridge
      .listSessions('', '', false, 200)
      .then((items) => {
        if (!disposed) setArchiveCatalog(items);
      })
      .catch(() => {
        if (!disposed) setMessage('档案柜读取失败，请稍后重试');
      })
      .finally(() => {
        if (!disposed) setArchiveLoading(false);
      });
    return () => {
      disposed = true;
    };
  }, [archiveRequestRevision, bridge]);

  // 首次进入、状态或会话树变化时重拉完整详情。
  useEffect(() => {
    if (!bridge || !selectedSessionId) {
      setDetail(null);
      setDetailLoading(false);
      return;
    }
    let disposed = false;
    setDetailLoading(true);
    void bridge
      .sessionDetail(selectedSessionId)
      .then((d) => {
        if (disposed) return;
        setDetail(d);
        setDetailLoading(false);
      })
      .catch(() => {
        if (disposed) return;
        setDetail(null);
        setDetailLoading(false);
      });
    return () => {
      disposed = true;
    };
  }, [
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
    if (!bridge || !focusedCard || !detail) return;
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
    bridge,
    detail?.paging.nextVersion,
    detail?.session.id,
    focusedCard?.id,
    focusedCard?.latestVersion,
  ]);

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
      return {
        interactionId: live.interactionId,
        sessionId: live.sessionId,
        turnId: live.turnId,
        targetId: live.targetId,
        parentSessionId: live.parentSessionId,
        rootSessionId: live.rootSessionId || rootSessionId,
        type: 'confirmation',
        status: 'waiting',
        title: live.interactionTitle || '需要你的确认',
        message: live.interactionText || '当前操作需要确认后才能继续。',
        risk: live.interactionRisk || 'medium',
        action: live.interactionAction,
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

  const canContinueFocusedSession = Boolean(
    focusedCard &&
      !sessionIsActive(focusedCard.status) &&
      focusedCard.agent_target_id &&
      ['agent', 'task'].includes(focusedCard.kind),
  );
  const focusedMultiAgentActive = Boolean(
    focusedCard &&
      sessionIsActive(focusedCard.status) &&
      ['discussion', 'delegation'].includes(focusedCard.kind),
  );
  const focusedDetail =
    detail && detail.session.id === focusedCard?.id ? detail : null;
  const focusedControllerAvailable = Boolean(
    focusedMultiAgentActive &&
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
      focusedCard.status === 'running' &&
      ['agent', 'task'].includes(focusedCard.kind)
    ) {
      return 'agent-live';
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

  // ── 动作 ──
  const addHelper = useCallback(async () => {
    if (!bridge) return;
    await runAction(() => bridge.addHelper());
    setMessage('帮手名单已更新');
  }, [bridge, runAction]);

  const editHelper = useCallback(
    async (id: string) => {
      if (!bridge) return;
      await runAction(() => bridge.editHelper(id));
      setMessage('帮手配置已更新');
    },
    [bridge, runAction],
  );

  const startTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      const task = snapshot.tasks.find((t) => t.id === taskId);
      if (!task?.linkedMembers?.length) {
        setMessage('先选择至少一个能力帮手处理这个委托');
        return;
      }
      await runAction(() => bridge.startTask(taskId));
      setFollowLatest(true);
      setPinnedSessionId(null); // 回到自动锁定，聚焦新会话。
      setSelection(null);
      setMessage(
        task.linkedMembers.length === 1
          ? '委托已开始执行'
          : '多 Agent 协作已开始',
      );
    },
    [bridge, runAction, snapshot.tasks],
  );

  const stopTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      await runAction(() => bridge.stopTask(taskId));
      setMessage('已请求停止');
    },
    [bridge, runAction],
  );

  const removeTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      await runAction(() => bridge.removeTask(taskId));
      setMessage('已删除该委托');
    },
    [bridge, runAction],
  );
  const deleteSession = useCallback(async (sessionId: string) => {
    if (!bridge || deleteBusyId) return;
    const confirmed = window.confirm('确定删除这条会话记录吗？\n\n完整讨论记录、消息和轮次将一并删除，且无法恢复。');
    if (!confirmed) return;
    setDeleteBusyId(sessionId);
    try {
      const result = await bridge.deleteSession(sessionId);
      applySnapshot(result.snapshot);
      if (!result.ok) {
        setMessage(result.error || '删除失败');
        return;
      }
      setArchiveCatalog((items) => items.filter((item) => item.id !== sessionId));
      setArchiveRequestRevision((value) => value + 1);
      setPinnedSessionId((id) => id === sessionId ? null : id);
      setDetail((current) => current?.session.id === sessionId ? null : current);
      setMessage('已删除该会话');
    } catch {
      setMessage('删除请求失败，请检查桌宠空间连接后重试。');
    } finally {
      setDeleteBusyId(null);
    }
  }, [applySnapshot, bridge, deleteBusyId]);




  const removeKnowledgeCard = useCallback(
    async (cardId: string) => {
      if (!bridge) return;
      setKnowledgeBusyId(cardId);
      try {
        await runAction(() => bridge.removeKnowledge(cardId));
        setOpenKnowledgeId((current) => (current === cardId ? null : current));
        setMessage('已删除该决策卡');
      } finally {
        setKnowledgeBusyId(null);
      }
    },
    [bridge, runAction],
  );

  const cancelSession = useCallback(
    async (sessionId: string) => {
      if (!bridge || cancelBusyId) return;
      setCancelBusyId(sessionId);
      try {
        const response = await bridge.cancelSession(sessionId);
        applySnapshot(response.snapshot);
        const target = sessions.find((session) => session.id === sessionId);
        const singleAgent = Boolean(
          target && ['agent', 'task'].includes(target.kind),
        );
        const reasons: Record<string, string> = {
          cancel_requested: singleAgent
            ? '已请求停止这次执行'
            : '已请求停止这场协作',
          not_running: '这场会话已经结束',
          controller_unavailable: '会话仍在运行，但实时控制器已经不可用',
          cancel_failed: '停止失败，请检查模型运行状态',
        };
        setMessage(
          response.result.ok
            ? reasons.cancel_requested
            : reasons[response.result.reason] || '无法停止这场会话',
        );
      } catch {
        setMessage('停止请求失败，请稍后重试');
      } finally {
        setCancelBusyId(null);
      }
    },
    [applySnapshot, bridge, cancelBusyId, sessions],
  );

  const pinSession = useCallback((id: string) => {
    setFollowLatest(false);
    setPinnedSessionId(id);
    setSelectedSessionId(id);
    setSelection(null);
  }, []);

  const toggleFollowLatest = useCallback(() => {
    setFollowLatest((current) => {
      const next = !current;
      setPinnedSessionId(next ? null : focusedSessionId);
      return next;
    });
  }, [focusedSessionId]);

  const markFocusedSessionSeen = useCallback(
    (readThroughVersion: number) => {
      if (!focusedSessionId) return;
      setReadState((current) =>
        markSessionSeen(current, focusedSessionId, readThroughVersion),
      );
    },
    [focusedSessionId],
  );

  const toggleArchive = useCallback(() => {
    setArchiveOpen((open) => {
      if (!open) setArchiveRequestRevision((value) => value + 1);
      return !open;
    });
  }, []);

  const refreshArchive = useCallback(() => {
    setArchiveRequestRevision((value) => value + 1);
  }, []);

  const openAttention = useCallback(() => {
    if (waitingAttentionSession) {
      setFollowLatest(false);
      setPinnedSessionId(waitingAttentionSession.id);
      setSelectedSessionId(waitingAttentionSession.id);
      setSelection(null);
      setMessage(
        waitingSessionIds.has(waitingAttentionSession.id)
          ? '已打开等待你确认的会话'
          : '已打开实时控制不可用的会话',
      );
      return;
    }
    setArchiveOpen(true);
    setArchiveRequestRevision((value) => value + 1);
    setArchiveStatus('failed');
    setMessage('已按「失败」筛选档案柜');
  }, [waitingAttentionSession, waitingSessionIds]);

  const respondInteraction = useCallback(
    async (decision: InteractionDecision, content: string) => {
      if (!bridge || !waitingInteraction || interactionBusy) return;
      setInteractionBusy(decision);
      try {
        const response = await bridge.respondInteraction(
          waitingInteraction.sessionId,
          waitingInteraction.interactionId,
          decision,
          content,
          clientSubmitId(),
        );
        applySnapshot(response.snapshot);
        const labels: Record<string, string> = {
          accepted:
            decision === 'approve'
              ? '已允许 Agent 继续执行'
              : decision === 'reject'
                ? '已拒绝这次操作'
                : '已要求 Agent 修改方案后重新确认',
          duplicate: '这项确认已经处理过了',
          interaction_not_found: '这项确认已经失效或被其他操作处理',
          interaction_stale: '这项确认已经不是当前等待项',
          runtime_unavailable: 'Agent 运行环境已断开，无法提交确认',
          invalid_decision: '确认选项无效，请重新选择',
        };
        setMessage(labels[response.result.reason] || '确认没有成功，请稍后重试');
        if (response.result.ok) setDetailRevision((value) => value + 1);
      } catch {
        setMessage('确认提交失败，请稍后重试');
      } finally {
        setInteractionBusy(null);
      }
    },
    [applySnapshot, bridge, interactionBusy, waitingInteraction],
  );

  const continueSession = useCallback(async () => {
    if (!bridge || !focusedCard || continueBusy) return;
    const content = continueDraft.trim();
    if (!content) {
      setMessage('先写下要追加给这位能力帮手的要求');
      return;
    }
    setContinueBusy(true);
    try {
      const response = await bridge.continueSession(
        focusedCard.id,
        content,
        clientSubmitId(),
      );
      applySnapshot(response.snapshot);
      setMessage(sessionActionMessage(response.result.reason));
      if (response.result.ok) {
        setContinueDraft('');
        setPinnedSessionId(focusedCard.id);
        setDetailRevision((value) => value + 1);
      }
    } catch {
      setMessage('续问失败，请稍后重试');
    } finally {
      setContinueBusy(false);
    }
  }, [applySnapshot, bridge, continueBusy, continueDraft, focusedCard]);

  const appendDiscussionInstruction = useCallback(async () => {
    if (!bridge || !focusedCard || controlBusy) return;
    const content = discussionDraft.trim();
    if (!content) {
      setMessage('先写下要追加到当前协作中的要求');
      return;
    }
    setControlBusy('append');
    try {
      const response = await bridge.appendDiscussionInstruction(
        focusedCard.id,
        content,
        discussionTarget,
        clientSubmitId(),
      );
      applySnapshot(response.snapshot);
      setMessage(discussionControlMessage(response.result.reason));
      if (response.result.ok) {
        setDiscussionDraft('');
        setPinnedSessionId(focusedCard.id);
        setDetailRevision((value) => value + 1);
      }
    } catch {
      setMessage('追加协作要求失败，请稍后重试');
    } finally {
      setControlBusy(null);
    }
  }, [
    applySnapshot,
    bridge,
    controlBusy,
    discussionDraft,
    discussionTarget,
    focusedCard,
  ]);

  const toggleDiscussionPause = useCallback(async () => {
    if (!bridge || !focusedCard || controlBusy) return;
    const resume = ['pausing', 'paused'].includes(focusedCard.status);
    setControlBusy(resume ? 'resume' : 'pause');
    try {
      const response = resume
        ? await bridge.resumeDiscussion(focusedCard.id, clientSubmitId())
        : await bridge.pauseDiscussion(focusedCard.id, clientSubmitId());
      applySnapshot(response.snapshot);
      setMessage(discussionControlMessage(response.result.reason));
      if (response.result.ok) {
        setPinnedSessionId(focusedCard.id);
        setDetailRevision((value) => value + 1);
      }
    } catch {
      setMessage(resume ? '继续协作失败，请稍后重试' : '暂停协作失败，请稍后重试');
    } finally {
      setControlBusy(null);
    }
  }, [applySnapshot, bridge, controlBusy, focusedCard]);

  const retryDiscussionAgent = useCallback(
    async (agentId: string) => {
      if (!bridge || !focusedCard || controlBusy) return;
      setControlBusy(`retry:${agentId}`);
      try {
        const response = await bridge.retryDiscussionAgent(
          focusedCard.id,
          agentId,
          clientSubmitId(),
        );
        applySnapshot(response.snapshot);
        setMessage(discussionControlMessage(response.result.reason));
        if (response.result.ok) {
          setPinnedSessionId(focusedCard.id);
          setDetailRevision((value) => value + 1);
        }
      } catch {
        setMessage('安排能力帮手补充失败，请稍后重试');
      } finally {
        setControlBusy(null);
      }
    },
    [applySnapshot, bridge, controlBusy, focusedCard],
  );

  const reconvergeDiscussion = useCallback(async () => {
    if (!bridge || !focusedCard || controlBusy) return;
    setControlBusy('reconverge');
    try {
      const response = await bridge.reconvergeDiscussion(
        focusedCard.id,
        clientSubmitId(),
      );
      applySnapshot(response.snapshot);
      setMessage(discussionControlMessage(response.result.reason));
      if (response.result.ok) {
        setPinnedSessionId(focusedCard.id);
        setDetailRevision((value) => value + 1);
      }
    } catch {
      setMessage('重新整理交付请求失败，请稍后重试');
    } finally {
      setControlBusy(null);
    }
  }, [applySnapshot, bridge, controlBusy, focusedCard]);

  const retryAsTask = useCallback(async () => {
    if (!bridge || !focusedCard || retryBusyId) return;
    setRetryBusyId(focusedCard.id);
    try {
      const before = new Set(snapshot.tasks.map((task) => task.id));
      let next = await bridge.createTask(
        `重试：${(focusedCard.title || focusedCard.topic || '未命名讨论').replace(/^重试：/, '')}`,
        focusedCard.topic || '基于历史讨论重新执行，并优先处理上次失败或取消的位置。',
      );
      const created = next.tasks.find((task) => !before.has(task.id));
      if (!created) {
        setMessage('没有找到新建的重试委托，请稍后重试');
        return;
      }
      for (const participant of focusedCard.participants) {
        if (!snapshot.helpers.some((helper) => helper.id === participant.id)) continue;
        next = await bridge.attachHelperToTask(participant.id, created.id);
      }
      applySnapshot(next);
      setMessage('已把这场记录放回委托箱，确认后即可重新开始');
    } catch {
      setMessage('重新创建委托失败，请稍后重试');
    } finally {
      setRetryBusyId(null);
    }
  }, [applySnapshot, bridge, focusedCard, retryBusyId, snapshot.helpers, snapshot.tasks]);

  // 发起委托:createTask → attach×n → startTask(顺序复用现有 bridge)
  const submitTaskDialog = useCallback(
    async (title: string, desc: string, memberIds: string[]) => {
      if (!bridge || taskDialogBusy) return;
      setTaskDialogBusy(true);
      try {
        const before = new Set(snapshot.tasks.map((task) => task.id));
        let next = await bridge.createTask(title, desc);
        const created = next.tasks.find((task) => !before.has(task.id));
        if (!created) {
          applySnapshot(next);
          setMessage('委托创建失败，请稍后重试');
          return;
        }
        for (const memberId of memberIds) {
          next = await bridge.attachHelperToTask(memberId, created.id);
        }
        next = await bridge.startTask(created.id);
        applySnapshot(next);
        setTaskDialogOpen(false);
        setTaskDialogInitialMemberIds([]);
        setFollowLatest(true);
        setPinnedSessionId(null); // 聚焦新会话。
        setSelection(null);
        setMessage(
          memberIds.length === 1
            ? '委托已下达，能力帮手开始执行'
            : '委托已下达，多 Agent 协作开始',
        );
      } catch {
        setMessage('发起委托失败，请稍后重试');
      } finally {
        setTaskDialogBusy(false);
      }
    },
    [applySnapshot, bridge, snapshot.tasks, taskDialogBusy],
  );

  const pickHelper = useCallback((id: string) => {
    setSelection((current) =>
      current?.type === 'helper' && current.id === id ? null : { type: 'helper', id },
    );
  }, []);

  const openTaskDialog = useCallback((memberIds: string[] = []) => {
    setTaskDialogInitialMemberIds(memberIds);
    setTaskDialogOpen(true);
  }, []);

  const focusedActive = Boolean(focusedCard && sessionIsActive(focusedCard.status));
  const canStop = Boolean(
    focusedCard && focusedActive && focusedCard.cancellable !== false,
  );

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand-block">
          <div className="brand">桌宠空间</div>
          <div className="brand-sub">一位主桌宠 · 多能力协作</div>
        </div>
        <div className="summary">{message}</div>
        <div className="topbar-spacer" />
        <span className="topbar-stat">{runningSessions.length} 场进行中</span>
        {attentionSessions.length > 0 && (
          <button className="topbar-stat attention" onClick={openAttention}>
            ⚠ {attentionSessions.length} 场需处理
          </button>
        )}
        <button className="toolbar-btn" onClick={addHelper} disabled={!bridge}>
          新增帮手
        </button>
        <button
          className="toolbar-btn primary"
          onClick={() => openTaskDialog()}
          disabled={!bridge}
        >
          ＋ 发起委托
        </button>
      </header>

      <div className="im-layout">
        <SessionList
          bridgeReady={Boolean(bridge)}
          query={query}
          onQuery={setQuery}
          runningSessions={runningSessions}
          visibleArchivedSessions={visibleArchivedSessions}
          archivedTotal={archivedSessions.length}
          filteredTotal={filteredArchivedSessions.length}
          focusedSessionId={focusedSessionId}
          unreadBySession={unreadBySession}
          workspaceArtifacts={workspace.artifacts}
          workspaceFacts={workspace.facts}
          attentionSessions={attentionSessions}
          onPickSession={pinSession}
          onDeleteSession={(id) => void deleteSession(id)}
          archiveOpen={archiveOpen}
          onToggleArchive={toggleArchive}
          archiveQuery={archiveQuery}
          onArchiveQuery={setArchiveQuery}
          archiveStatus={archiveStatus}
          onArchiveStatus={setArchiveStatus}
          archiveKind={archiveKind}
          onArchiveKind={setArchiveKind}
          archiveLoading={archiveLoading}
          onRefreshArchive={refreshArchive}
          tasks={snapshot.tasks}
          onStartTask={(id) => void startTask(id)}
          onStopTask={(id) => void stopTask(id)}
          onRemoveTask={(id) => void removeTask(id)}
          helpers={snapshot.helpers}
          selection={selection}
          onPickHelper={pickHelper}
          onOpenComposer={() => openTaskDialog()}
        />

        <div className="chat-column">
          <ChatView
            card={focusedCard}
            items={chatItems}
            stage={stageState}
            helpers={snapshot.helpers}
            detailLoading={detailLoading}
            pinned={!followLatest && Boolean(pinnedSessionId)}
            followLatest={followLatest}
            onToggleFollow={toggleFollowLatest}
            hasRunningElsewhere={runningSessions.some((s) => s.id !== focusedSessionId)}
            onBackToLive={() => {
              setFollowLatest(true);
              setPinnedSessionId(null);
            }}
            onStop={() => focusedCard && void cancelSession(focusedCard.id)}
            stopBusy={cancelBusyId === focusedCard?.id}
            cancellable={canStop}
            onRetryAsTask={() => void retryAsTask()}
            retryBusy={retryBusyId === focusedCard?.id}
            onOpenComposer={() => openTaskDialog()}
            onAddHelper={() => void addHelper()}
            bridgeReady={Boolean(bridge)}
            unreadCount={
              focusedSessionId ? Number(unreadBySession[focusedSessionId] || 0) : 0
            }
            readThroughVersion={Number(focusedDetail?.paging.nextVersion || 0)}
            onMarkSeen={markFocusedSessionSeen}
          />
          <Composer
            mode={composerMode}
            card={focusedCard}
            discussionDraft={discussionDraft}
            onDiscussionDraft={setDiscussionDraft}
            discussionTarget={discussionTarget}
            onDiscussionTarget={setDiscussionTarget}
            onSendInstruction={() => void appendDiscussionInstruction()}
            onTogglePause={() => void toggleDiscussionPause()}
            onReconverge={() => void reconvergeDiscussion()}
            controlBusy={controlBusy}
            pendingControlCount={pendingControlCount}
            continueDraft={continueDraft}
            onContinueDraft={setContinueDraft}
            onContinue={() => void continueSession()}
            continueBusy={continueBusy}
            onRetryAsTask={() => void retryAsTask()}
            retryBusy={retryBusyId === focusedCard?.id}
          />
        </div>

        <MemberRail
          card={focusedCard}
          stage={stageState}
          coordinator={{
            id: '__coordinator__',
            name: '主桌宠',
            tint: '#d9a94b',
            isCoordinator: true,
          }}
          members={members}
          helpers={snapshot.helpers}
          agentTargets={agentTargets}
          resources={focusedDetail?.resources || []}
          knowledge={snapshot.knowledge ?? []}
          openKnowledgeId={openKnowledgeId}
          onToggleKnowledge={(id) =>
            setOpenKnowledgeId((current) => (current === id ? null : id))
          }
          onRemoveKnowledge={(id) => void removeKnowledgeCard(id)}
          knowledgeBusyId={knowledgeBusyId}
          latestErrorMessage={latestErrorMessage}
          rawError={focusedCard?.error || (focusedDetail
            ? [...focusedDetail.messages].reverse().find((item) => item.kind === 'error')?.content || ''
            : '')}
          onDeleteSession={(id) => void deleteSession(id)}
          deleteBusy={deleteBusyId !== null}
          controllerUnavailable={Boolean(focusedMultiAgentActive && !focusedControllerAvailable)}
          waitingInteraction={waitingInteraction}
          interactionBusy={interactionBusy}
          onRespondInteraction={(decision, content) =>
            void respondInteraction(decision, content)
          }
          onRetryAsTask={() => void retryAsTask()}
          retryBusy={retryBusyId === focusedCard?.id}
          canControl={focusedControllerAvailable}
          controlBusy={controlBusy}
          onRetryAgent={(agentId) => void retryDiscussionAgent(agentId)}
          onPickMember={pickHelper}
          profileHelper={selectedHelper}
          profileSessions={selectedHelperSessions}
          onEditHelper={(id) => void editHelper(id)}
          onStartSoloTask={(id) => openTaskDialog([id])}
          onCloseProfile={() => setSelection(null)}
          onPickSession={pinSession}

          bridgeReady={Boolean(bridge)}
        />
      </div>

      <TaskComposerDialog
        open={taskDialogOpen}
        helpers={snapshot.helpers}
        initialMemberIds={taskDialogInitialMemberIds}
        busy={taskDialogBusy}
        onClose={() => setTaskDialogOpen(false)}
        onSubmit={(title, desc, memberIds) => void submitTaskDialog(title, desc, memberIds)}
      />
    </div>
  );
}
