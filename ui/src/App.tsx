import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import { connectTaskBridge, TaskBridgeClient } from './bridge';
import type {
  AgentPendingInteraction,
  AgentSessionCard,
  AgentSessionDetail,
  InteractionDecision,
  Selection,
  Snapshot,
  TaskContract,
} from './types';
import {
  acceptanceState,
  clientSubmitId,
  deriveStage,
  discussionControlMessage,
  evaluationActionMessage,
  friendlySessionError,
  emptyLiveRuns,
  runtimeEventReducer,
  sessionActionMessage,
  sessionIsActive,
} from './lib/derive';
import { buildChatItems } from './lib/chat';
import { applyTheme } from './lib/theme';
import { ThemeControl } from './components/ThemeControl';
import { Dashboard } from './components/Dashboard';
import { UsagePage } from './components/UsagePage';
import { SpaceIcon, SpaceNav, spacePages, type SpacePage } from './components/SpaceNav';
import { TasksPage } from './components/TasksPage';
import { eventChangesSessionDetail, mergeSessionUpdates } from './lib/session-sync';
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
import { ToolExecutionPanel } from './components/ToolExecutionPanel';
import { Composer, type ComposerMode } from './components/Composer';
import { MemberRail } from './components/MemberRail';
import { TaskComposerDialog } from './components/TaskComposerDialog';
import { ApprovedPlanPanel, PlanReviewDialog } from './components/PlanReviewDialog';
import { TaskContractPanel } from './components/TaskContractPanel';
import { ArtifactPanel } from './components/ArtifactPanel';
import { useArtifacts } from './lib/artifacts';
import type { EvaluationVerdict } from './components/EvaluationPanel';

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
  const [view, setView] = useState<SpacePage>('dashboard');
  const [navCollapsed, setNavCollapsed] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(() => window.innerWidth >= 1380);
  const conversationVisible = view === 'workspace' || view === 'archive';
  useEffect(() => {
    if (!detailsOpen) return;
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') setDetailsOpen(false); };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, [detailsOpen]);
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
  const [deletedSessionIds, setDeletedSessionIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [selectedArchiveIds, setSelectedArchiveIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [archiveBulkMode, setArchiveBulkMode] = useState(false);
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
  const [taskDialogError, setTaskDialogError] = useState('');
  const [planTaskId, setPlanTaskId] = useState<string | null>(null);
  const [planBusy, setPlanBusy] = useState(false);
  const [planError, setPlanError] = useState('');
  const planTask = snapshot.tasks.find((task) => task.id === planTaskId && task.planReview);
  const assistant = snapshot.assistant || {
    id: 'pet', name: '桌宠', tint: '#d9a94b',
  };
  const [readState, setReadState] = useState(loadSessionReadState);
  const [interactionBusy, setInteractionBusy] = useState<InteractionDecision | null>(null);
  const [evaluationBusy, setEvaluationBusy] = useState<string | null>(null);
  const detailScope = useRef({ sessionId: selectedSessionId, detail });
  detailScope.current = { sessionId: conversationVisible ? selectedSessionId : null, detail };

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
    let refreshTimer: ReturnType<typeof setTimeout> | undefined;
    let refreshSessionId: string | null = null;
    const unsubscribe = bridge.subscribeAgentEvents((event) => {
      if (event.type.startsWith('agent.runtime.')) dispatchLiveRun(event);
      const controlMessages: Record<string, string> = {
        'discussion.paused': '协作已在安全检查点暂停',
        'discussion.resumed': '协作已继续',
        'discussion.instruction.applied': '新要求已进入当前协作',
        'discussion.agent.retrying': '正在让指定能力帮手补充一轮',
        'discussion.reconverging': '主桌宠正在重新整理交付',
        'agent.evaluation.started': '已开始验收',
        'agent.evaluation.updated': '验收结论已更新',
      };
      if (controlMessages[event.type]) setMessage(controlMessages[event.type]);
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

  const sessions = useMemo(() => {
    const merged = new Map<string, AgentSessionCard>();
    for (const session of archiveCatalog) merged.set(session.id, session);
    for (const session of snapshot.agentSessions.sessions) merged.set(session.id, session);
    return Array.from(merged.values()).filter((session) => !deletedSessionIds.has(session.id)).sort((a, b) =>
      b.updated_at.localeCompare(a.updated_at),
    );
  }, [archiveCatalog, deletedSessionIds, snapshot.agentSessions.sessions]);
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
  const awaitingAcceptance = workspace.awaitingAcceptance;
  const waitingAttentionSession = attentionSessions.find(
    (session) => sessionIsActive(session.status),
  ) || null;
  const filteredArchivedSessions = useMemo(() => {
    const q = archiveQuery.trim().toLowerCase();
    const globalQuery = query.trim().toLowerCase();
    // "acceptance:xxx" 按验收状态筛，其余按执行状态筛。
    const acceptanceFilter = archiveStatus.startsWith('acceptance:')
      ? archiveStatus.slice('acceptance:'.length)
      : '';
    return archivedSessions.filter((session) => {
      if (acceptanceFilter) {
        if (acceptanceState(session) !== acceptanceFilter) return false;
      } else if (archiveStatus !== 'all' && session.status !== archiveStatus) {
        return false;
      }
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
  const artifacts = useArtifacts(bridge, conversationVisible ? focusedSessionId || '' : '');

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
        if (!disposed) {
          setArchiveCatalog(items.filter((item) => !deletedSessionIds.has(item.id)));
        }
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
  }, [archiveRequestRevision, bridge, deletedSessionIds]);

  // 首次进入、状态或会话树变化时重拉完整详情。
  useEffect(() => {
    if (!conversationVisible || !bridge || !selectedSessionId) {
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
    focusedCard?.evaluation?.id,
    focusedCard?.evaluation?.status,
    focusedCard?.evaluation?.stale,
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

  // ── 动作 ──
  const startTask = useCallback(
    async (taskId: string) => {
      if (!bridge) return;
      const task = snapshot.tasks.find((t) => t.id === taskId);
      if (!task) return;
      if (task.planReview) {
        setPlanError(''); setPlanTaskId(taskId); return;
      }
      await runAction(() => bridge.startTask(taskId));
      setFollowLatest(true);
      setPinnedSessionId(null); // 回到自动锁定，聚焦新会话。
      setSelection(null);
      setView('workspace');
      setMessage('桌宠已开始执行委托');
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
      setDeletedSessionIds((ids) => {
        const next = new Set(ids);
        next.add(sessionId);
        return next;
      });
      setSelectedArchiveIds((ids) => {
        const next = new Set(ids);
        next.delete(sessionId);
        return next;
      });
      setArchiveBulkMode(false);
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

  const deleteSelectedSessions = useCallback(async (sessionIds: string[]) => {
    if (!bridge || deleteBusyId || !sessionIds.length) return;
    const ids = Array.from(new Set(sessionIds));
    const confirmed = window.confirm(
      `确定删除选中的 ${ids.length} 条会话记录吗？\n\n完整讨论记录、消息和轮次将一并删除，且无法恢复。运行中的会话不会被删除。`,
    );
    if (!confirmed) return;
    setDeleteBusyId('__bulk__');
    const deleted: string[] = [];
    let failed = 0;
    let lastSnapshot: Snapshot | null = null;
    try {
      for (const id of ids) {
        try {
          const result = await bridge.deleteSession(id);
          lastSnapshot = result.snapshot;
          if (result.ok) deleted.push(id);
          else failed += 1;
        } catch {
          failed += 1;
        }
      }
      if (lastSnapshot) applySnapshot(lastSnapshot);
      if (deleted.length) {
        setArchiveCatalog((items) => items.filter((item) => !deleted.includes(item.id)));
        setDeletedSessionIds((current) => {
          const next = new Set(current);
          deleted.forEach((id) => next.add(id));
          return next;
        });
        setPinnedSessionId((id) => (id && deleted.includes(id) ? null : id));
        setDetail((current) =>
          current && deleted.includes(current.session.id) ? null : current,
        );
      }
      setSelectedArchiveIds((current) => {
        const next = new Set(current);
        deleted.forEach((id) => next.delete(id));
        return next;
      });
      if (deleted.length || failed === 0) setArchiveBulkMode(false);
      setArchiveRequestRevision((value) => value + 1);
      setMessage(
        failed
          ? `已删除 ${deleted.length} 条，${failed} 条未删除（可能仍在运行）`
          : `已删除 ${deleted.length} 条会话记录`,
      );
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
          target && ['agent', 'task', 'chat'].includes(target.kind),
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

  const navigate = useCallback((page: SpacePage) => {
    setView(page);
    if (page === 'archive') {
      setArchiveOpen(true);
      setQuery('');
      setArchiveRequestRevision(value => value + 1);
    }
  }, []);
  useEffect(() => bridge?.subscribeWorkspaceNavigation(page => {
    if (Object.prototype.hasOwnProperty.call(spacePages, page)) navigate(page as SpacePage);
  }), [bridge, navigate]);
  const openSettings = useCallback(async (page: string) => {
    if (!bridge) { setMessage('正在连接桌宠，请稍后重试。'); return; }
    try {
      const result = await bridge.openSettings(page);
      if (!result.ok) setMessage(result.reason || '无法打开设置。');
    } catch { setMessage('无法打开设置，请重新启动桌宠后重试。'); }
  }, [bridge]);
  const toggleArchive = useCallback(() => {
    if (view !== 'archive') navigate('archive');
    else setArchiveOpen(open => !open);
  }, [navigate, view]);

  const refreshArchive = useCallback(() => {
    setArchiveRequestRevision((value) => value + 1);
  }, []);

  const openAttention = useCallback(() => {
    setDetailsOpen(true);
    if (waitingAttentionSession) {
      setView('workspace');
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
    setView('archive');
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
      setMessage('先写下要追加的要求');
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
      setMessage('先写下要追加到当前任务中的要求');
      return;
    }
    setControlBusy('append');
    try {
      const response = await bridge.appendDiscussionInstruction(
        focusedCard.id,
        content,
        ['agent', 'task', 'chat'].includes(focusedCard.kind) ? 'coordinator' : discussionTarget,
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
      setMessage('追加要求失败，请稍后重试');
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
      setMessage(resume ? '继续执行失败，请稍后重试' : '暂停执行失败，请稍后重试');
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
      const sourceDetail = await bridge.sessionDetail(focusedCard.id);
      if (!sourceDetail) { setMessage('无法读取原任务约定，请稍后重试'); return; }
      const createRetry = sourceDetail.harnessSpec?.approvedPlan ? bridge.createPlannedTask : bridge.createConfirmedTask;
      const response = await createRetry(
        `重试：${(focusedCard.title || focusedCard.topic || '未命名讨论').replace(/^重试：/, '')}`,
        focusedCard.topic || '基于历史讨论重新执行，并优先处理上次失败或取消的位置。',
        sourceDetail.harnessSpec?.taskContract || {},
      );
      if (!response.result.ok) {
        setMessage(response.result.error || '没有找到新建的重试委托，请稍后重试');
        return;
      }
      applySnapshot(response.snapshot);
      setMessage('已把这场记录放回委托箱，确认后即可重新开始');
    } catch {
      setMessage('创建结果未确认，请先查看委托箱，避免重复创建。');
    } finally {
      setRetryBusyId(null);
    }
  }, [applySnapshot, bridge, focusedCard, retryBusyId, snapshot.helpers, snapshot.tasks]);

  // ── 验收：开始 → 逐条核对 → 通过/未通过/受阻 → (未通过时)带意见返工 ──
  const beginEvaluation = useCallback(
    async (criteria: string[]) => {
      if (!bridge || !focusedCard || evaluationBusy) return;
      setEvaluationBusy('begin');
      try {
        const response = await bridge.beginEvaluation(focusedCard.id, criteria);
        applySnapshot(response.snapshot);
        setMessage(evaluationActionMessage(response.result.reason));
        if (response.result.ok) {
          setPinnedSessionId(focusedCard.id);
          setDetailRevision((value) => value + 1);
        }
      } catch {
        setMessage('开始验收失败，请稍后重试');
      } finally {
        setEvaluationBusy(null);
      }
    },
    [applySnapshot, bridge, evaluationBusy, focusedCard],
  );

  const submitEvaluation = useCallback(
    async (
      verdict: EvaluationVerdict,
      results: Array<Record<string, unknown>>,
      summary: string,
    ) => {
      if (!bridge || !focusedCard || evaluationBusy) return;
      setEvaluationBusy(verdict);
      try {
        const response = await bridge.submitEvaluation(
          focusedCard.id,
          verdict,
          results,
          summary,
        );
        applySnapshot(response.snapshot);
        setMessage(evaluationActionMessage(response.result.reason));
        if (response.result.ok || response.result.reason === 'evaluation_stale') {
          setDetailRevision((value) => value + 1);
        }
      } catch {
        setMessage('记录验收结论失败，请稍后重试');
      } finally {
        setEvaluationBusy(null);
      }
    },
    [applySnapshot, bridge, evaluationBusy, focusedCard],
  );

  const reworkFromEvaluation = useCallback(
    async (note: string) => {
      if (!bridge || !focusedCard || evaluationBusy) return;
      setEvaluationBusy('rework');
      try {
        const response = await bridge.createReworkTask(focusedCard.id, note);
        applySnapshot(response.snapshot);
        setMessage(evaluationActionMessage(response.result.reason));
      } catch {
        setMessage('生成返工委托失败，请稍后重试');
      } finally {
        setEvaluationBusy(null);
      }
    },
    [applySnapshot, bridge, evaluationBusy, focusedCard],
  );

  const autoReview = useCallback(async () => {
    if (!bridge || !focusedCard || evaluationBusy) return;
    setEvaluationBusy('auto');
    try {
      const response = await bridge.autoReview(focusedCard.id);
      applySnapshot(response.snapshot);
      setMessage(evaluationActionMessage(response.result.reason));
      if (response.result.ok) {
        setPinnedSessionId(focusedCard.id);
        setDetailRevision((value) => value + 1);
      }
    } catch {
      setMessage('提交自动验收失败，请稍后重试');
    } finally {
      setEvaluationBusy(null);
    }
  }, [applySnapshot, bridge, evaluationBusy, focusedCard]);

  const openAwaitingAcceptance = useCallback(() => {
    setView('archive');
    setDetailsOpen(true);
    const target = awaitingAcceptance[0];
    if (target) {
      setFollowLatest(false);
      setPinnedSessionId(target.id);
      setSelectedSessionId(target.id);
      setSelection(null);
    }
    setArchiveOpen(true);
    setArchiveRequestRevision((value) => value + 1);
    setArchiveStatus('acceptance:pending');
    setMessage('已按「待验收」筛选档案柜');
  }, [awaitingAcceptance]);

  // New delegations start directly with the pet, without a helper binding.
  const submitTaskDialog = useCallback(
    async (title: string, desc: string, contract: TaskContract, planFirst: boolean) => {
      if (!bridge || taskDialogBusy) return;
      setTaskDialogBusy(true);
      setTaskDialogError('');
      try {
        const response = await (planFirst ? bridge.createPlannedTask(title, desc, contract) : bridge.createConfirmedTask(title, desc, contract));
        applySnapshot(response.snapshot);
        if (!response.result.ok || !response.result.taskId) {
          setTaskDialogError(response.result.error || '委托创建失败，请稍后重试');
          return;
        }
        if (planFirst) {
          setView('tasks');
          setTaskDialogOpen(false); setPlanTaskId(response.result.taskId); setPlanError('');
          const planned = await bridge.reviewTaskPlan(response.result.taskId, 0, 'generate', '');
          applySnapshot(planned.snapshot);
          if (!planned.result.ok) setPlanError(planned.result.error || '生成结果未确认，请核实委托箱');
          setMessage('委托进入规划阶段，批准前不会执行任务');
          return;
        }
        const next = await bridge.startTask(response.result.taskId);
        applySnapshot(next);
        setTaskDialogOpen(false);
        setFollowLatest(true);
        setPinnedSessionId(null); // 聚焦新会话。
        setSelection(null);
        setView('workspace');
        setMessage('委托已交给桌宠，执行进度会在这里更新');
      } catch {
        setMessage('发起结果未确认，请先查看委托箱和工作动态。');
        setTaskDialogError('发起结果未确认，请先查看委托箱和工作动态，避免重复创建。');
      } finally {
        setTaskDialogBusy(false);
      }
    },
    [applySnapshot, bridge, taskDialogBusy],
  );

  const pickHelper = useCallback((id: string) => {
    setSelection((current) =>
      current?.type === 'helper' && current.id === id ? null : { type: 'helper', id },
    );
  }, []);

  const openTaskDialog = useCallback(() => {
    setTaskDialogError('');
    setTaskDialogOpen(true);
  }, []);

  const focusedActive = Boolean(focusedCard && sessionIsActive(focusedCard.status));
  const reviewPlan = async (action: 'generate' | 'approve' | 'cancel', feedback: string) => {
    if (!bridge || !planTask?.planReview || planBusy) return;
    setPlanBusy(true); setPlanError('');
    try {
      const response = await bridge.reviewTaskPlan(planTask.id, planTask.planReview.revision, action, feedback);
      applySnapshot(response.snapshot);
      if (!response.result.ok) { setPlanError(response.result.error || '操作失败'); return; }
      if (action === 'approve') {
        setView('workspace');
        setPlanTaskId(null); setFollowLatest(true); setPinnedSessionId(null); setSelection(null);
        setMessage('计划已批准，执行结果请查看工作动态；工具授权仍单独确认');
      }
    } catch {
      setPlanError('操作结果未确认，请关闭并重新打开计划核实，不要重复批准。');
    } finally { setPlanBusy(false); }
  };
  const canStop = Boolean(
    focusedCard && focusedActive && focusedCard.cancellable !== false,
  );

  return (
    <div className={`app-shell space-shell${navCollapsed ? ' nav-collapsed' : ''}`}>
      <SpaceNav page={view} collapsed={navCollapsed} onNavigate={navigate} onSettings={openSettings}
        assistantName={assistant.name} connected={Boolean(bridge?.native)} preview={Boolean(bridge && !bridge.native)}
        counts={{ running: runningSessions.length, tasks: snapshot.tasks.filter(task => task.status !== 'done').length,
          archived: Math.max(0, snapshot.agentSessions.counts.total - snapshot.agentSessions.counts.running) }} />
      <div className="space-main">
      <header className="topbar">
        <button className="space-icon-button nav-toggle" type="button" onClick={() => setNavCollapsed(value => !value)}
          aria-label={navCollapsed ? '展开侧栏' : '收起侧栏'} aria-expanded={!navCollapsed}><SpaceIcon name="menu" /></button>
        <div className="brand-block">
          <h1 className="brand">{spacePages[view].title}</h1>
          <div className="brand-sub">{spacePages[view].description}</div>
        </div>
        <div className="topbar-spacer" />
        <ThemeControl
          theme={snapshot.theme}
          disabled={!bridge}
          onChange={onThemeChange}
        />
        {awaitingAcceptance.length > 0 && (
          <button className="topbar-stat review" onClick={openAwaitingAcceptance}>
            ☑ {awaitingAcceptance.length} 场待验收
          </button>
        )}
        {attentionSessions.length > 0 && (
          <button className="topbar-stat attention" onClick={openAttention}>
            ⚠ {attentionSessions.length} 场需处理
          </button>
        )}
        {conversationVisible && <button className={`toolbar-btn details-toggle${detailsOpen ? ' active' : ''}`}
          aria-expanded={detailsOpen} aria-controls="session-inspector" onClick={() => setDetailsOpen(open => !open)}>
          <SpaceIcon name="panel" size={16} />执行详情{waitingInteraction ? ' · 待确认' : ''}
        </button>}
        <button
          className="toolbar-btn primary"
          onClick={() => openTaskDialog()}
          disabled={!bridge}
        >
          <SpaceIcon name="plus" size={16} /> 发起委托
        </button>
      </header>
      <div className="space-status" role="status"><span className="connection-dot connected" />{message}</div>

      {view === 'dashboard' ? (
        <Dashboard bridge={bridge} snapshot={snapshot} sessions={sessions} attentionCount={attentionSessions.length}
          reviewCount={awaitingAcceptance.length} onCreate={openTaskDialog}
          onSession={id => { pinSession(id); setView('workspace'); }} onAttention={openAttention}
          onReview={openAwaitingAcceptance} onTasks={() => navigate('tasks')} onArchive={() => navigate('archive')} />
      ) : view === 'tasks' ? (
        <TasksPage tasks={snapshot.tasks} ready={Boolean(bridge)} onStart={id => void startTask(id)}
          onStop={id => void stopTask(id)} onRemove={id => void removeTask(id)} onCreate={openTaskDialog} />
      ) : view === 'usage' ? (
        <UsagePage bridge={bridge} onOpenSettings={() => void openSettings('models')} />
      ) : (
      <div className={`im-layout space-conversation${detailsOpen ? ' inspector-open' : ''}`}>
        <SessionList
          scope={view}
          bridgeReady={Boolean(bridge)}
          query={query}
          onQuery={setQuery}
          runningSessions={runningSessions}
          visibleArchivedSessions={view === 'workspace' ? archivedSessions.slice(0, 5) : visibleArchivedSessions}
          selectedArchiveIds={selectedArchiveIds}
          archiveBulkMode={archiveBulkMode}
          onToggleArchiveSelection={(id) => setSelectedArchiveIds((current) => {
            const next = new Set(current);
            if (next.has(id)) next.delete(id); else next.add(id);
            return next;
          })}
          onSelectAllArchived={() => setSelectedArchiveIds((current) => {
            const visibleIds = filteredArchivedSessions.map((session) => session.id);
            const allSelected = visibleIds.length > 0 && visibleIds.every((id) => current.has(id));
            return allSelected ? new Set() : new Set(visibleIds);
          })}
          onEnterBulkDelete={(id) => {
            navigate('archive');
            setArchiveBulkMode(true);
            setArchiveOpen(true);
            setSelectedArchiveIds((current) => {
              const next = new Set(current);
              next.add(id);
              return next;
            });
          }}
          onExitBulkDelete={() => {
            setArchiveBulkMode(false);
            setSelectedArchiveIds(new Set());
          }}
          onDeleteSelected={() => void deleteSelectedSessions(Array.from(selectedArchiveIds))}
          bulkDeleteBusy={deleteBusyId === '__bulk__'}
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
          assistantName={assistant.name}
          onOpenComposer={() => openTaskDialog()}
        />

        <div className="chat-column">
          <ChatView
            executionPanel={focusedCard && <>
              <TaskContractPanel key={`contract-${focusedCard.id}`} contract={focusedDetail?.harnessSpec?.taskContract} />
              <ApprovedPlanPanel plan={focusedDetail?.harnessSpec?.approvedPlan} />
              <ArtifactPanel key={`artifacts-${focusedCard.id}`} bridge={bridge} {...artifacts} />
              <ToolExecutionPanel key={focusedCard.id} sessionId={focusedCard.id} bridge={bridge} />
            </>}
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
            onRetryAsTask={retryAsTask}
            retryBusy={retryBusyId === focusedCard?.id}
            onOpenComposer={() => openTaskDialog()}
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

        {detailsOpen && <>
        <button className="inspector-backdrop" aria-label="关闭执行详情" onClick={() => setDetailsOpen(false)} />
        <section className="session-inspector" id="session-inspector" aria-label="执行详情">
        <div className="inspector-heading"><strong>执行详情</strong><button className="space-icon-button" aria-label="关闭执行详情" onClick={() => setDetailsOpen(false)}>×</button></div>
        <MemberRail
          card={focusedCard}
          stage={stageState}
          coordinator={{
            id: assistant.id,
            name: assistant.name,
            tint: assistant.tint,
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
          evaluation={focusedEvaluation}
          taskContract={focusedDetail?.harnessSpec?.taskContract}
          artifacts={artifacts.page.items}
          evaluationHistory={focusedEvaluationHistory}
          deliverable={focusedDeliverable}
          evaluationBusy={evaluationBusy}
          onBeginEvaluation={(criteria) => void beginEvaluation(criteria)}
          onSubmitEvaluation={(verdict, results, summary) =>
            void submitEvaluation(verdict, results, summary)
          }
          onRework={(note) => void reworkFromEvaluation(note)}
          onAutoReview={() => void autoReview()}
          canControl={focusedControllerAvailable}
          controlBusy={controlBusy}
          onRetryAgent={(agentId) => void retryDiscussionAgent(agentId)}
          onPickMember={pickHelper}
          profileHelper={selectedHelper}
          profileSessions={selectedHelperSessions}
          onCloseProfile={() => setSelection(null)}
          onPickSession={pinSession}

          bridgeReady={Boolean(bridge)}
        />
        </section></>}
      </div>
      )}
      </div>

      {planTask && <PlanReviewDialog key={`${planTask.id}-${planTask.planReview?.revision}`} task={planTask}
        busy={planBusy} error={planError} onClose={() => setPlanTaskId(null)} onAction={(action, feedback) => void reviewPlan(action, feedback)} />}
      <TaskComposerDialog
        open={taskDialogOpen}
        assistantName={assistant.name}
        busy={taskDialogBusy}
        error={taskDialogError}
        onClose={() => setTaskDialogOpen(false)}
        onSubmit={(title, desc, contract, planFirst) => void submitTaskDialog(title, desc, contract, planFirst)}
      />
    </div>
  );
}
