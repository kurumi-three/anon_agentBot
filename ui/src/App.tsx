import { useSpaceConnection } from './space/use-connection';
import { useSpacePages } from './space/use-pages';
import { useRuntimeEvents } from './space/use-runtime-events';
import { useSessionDetail } from './space/use-session-detail';
import { useSessionView } from './space/use-session-view';
import { useTaskActions } from './space/use-task-actions';
import { ConversationLayout } from './space/ConversationLayout';
import { WorkspaceHeader } from './space/WorkspaceHeader';
import type { ReasoningEffort } from './lib/reasoning';
import { ModelSwitcher } from './space/ModelSwitcher';
import { SettingsHost, type SettingsHostHandle } from './space/SettingsOverlay';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type {
  InteractionDecision,
  Selection,
  FilePolicy,
  WorkspaceInfo,
  WorkspaceItem,
} from './types';
import {
  clientSubmitId,
  discussionControlMessage,
  sessionActionMessage,
  sessionIsActive,
  sessionStatusLabel,
  sessionTone,
} from './lib/derive';
import { stageActivityLabel } from './lib/stage';
import { buildFollowUpTask, loadFollowUpSource } from './lib/follow-up';
import { SpaceIcon, SpaceNav } from './components/SpaceNav';
import type { SpaceRegistry } from './space/registry';
import { createBuiltinSpaceRegistry, type SpacePagesContext } from './space/builtin';
import { selectWorkspace } from './lib/workspace';
import { filterArchiveSessions, useArchiveList } from './lib/archive-list';
import { mergeFilePolicy, useSessionPermission } from './lib/session-permission';
import {
  initializeSessionReadState,
  loadSessionReadState,
  markSessionSeen,
  saveSessionReadState,
  sessionUnreadCount,
} from './lib/session-read-state';
import { computeContextMeter } from './lib/context-meter';
import { SessionList } from './components/SessionList';
import { ChatView } from './components/ChatView';
import { WithTurnRecords } from './components/ToolExecutionPanel';
import { Composer } from './components/Composer';
import { NewConversationComposer } from './components/NewConversationComposer';
import { useImagePaste } from './lib/image-paste';
import { MemberRail } from './components/MemberRail';
import { ApprovedPlanPanel, PlanReviewDialog } from './components/PlanReviewDialog';
import { ConfirmHost, confirmAction } from './components/ConfirmDialog';
import { TaskContractPanel } from './components/TaskContractPanel';
import { ArtifactPanel } from './components/ArtifactPanel';
import { useArtifacts } from './lib/artifacts';

export function App({ registry }: { registry?: SpaceRegistry<SpacePagesContext> } = {}) {
  const [message, setMessage] = useState('连接中…');
  const { bridge, snapshot, applySnapshot, runAction, onThemeChange } = useSpaceConnection(setMessage);
  const settingsRef = useRef<SettingsHostHandle | null>(null);
  const openSettings = useCallback((page: string, workspaceId?: string) => {
    settingsRef.current?.openSettings(page, workspaceId);
  }, []);
  const [builtinRegistry] = useState(createBuiltinSpaceRegistry);
  const spaceRegistry = registry ?? builtinRegistry;
  const { view, setView, currentPage, pages: spacePageList } = useSpacePages(spaceRegistry);
  const liveRuns = useRuntimeEvents(bridge, setMessage);
  const [navCollapsed, setNavCollapsed] = useState(() => window.innerWidth < 800);
  const [detailsState, setDetailsState] = useState(() => ({
    open: false, automatic: false,
  }));
  const detailsOpen = detailsState.open;
  const setDetailsOpen = useCallback((next: boolean | ((open: boolean) => boolean)) => {
    setDetailsState(current => ({
      open: typeof next === 'function' ? next(current.open) : next,
      automatic: false,
    }));
  }, []);
  const conversationVisible = currentPage?.layout === 'conversation';
  useEffect(() => {
    if (!detailsOpen) return;
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') setDetailsOpen(false); };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, [detailsOpen, setDetailsOpen]);
  const [selection, setSelection] = useState<Selection>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(() => {
    if (typeof window === 'undefined') return null;
    const fromQuery = new URLSearchParams(window.location.search).get('session');
    return fromQuery && fromQuery.trim() ? fromQuery.trim() : null;
  });
  const [pinnedSessionId, setPinnedSessionId] = useState<string | null>(() => {
    if (typeof window === 'undefined') return null;
    const fromQuery = new URLSearchParams(window.location.search).get('session');
    return fromQuery && fromQuery.trim() ? fromQuery.trim() : null;
  });
  const [followLatest, setFollowLatest] = useState(() => {
    if (typeof window === 'undefined') return true;
    return !new URLSearchParams(window.location.search).get('session');
  });
  useEffect(() => {
    const desktop = (window as Window & {
      personaiDesktop?: { onOpenSession?: (cb: (sessionId: string) => void) => () => void };
    }).personaiDesktop;
    if (!desktop?.onOpenSession) return;
    return desktop.onOpenSession((sessionId: string) => {
      const cleaned = String(sessionId || '').trim();
      if (!cleaned) return;
      setView('conversation');
      setNewConversation(false);
      setFollowLatest(false);
      setPinnedSessionId(cleaned);
      setSelectedSessionId(cleaned);
    });
  }, [setView]);
  const [newConversation, setNewConversation] = useState(false);
  const chatSendLock = useRef(false);
  const chatNavigationRevision = useRef(0);
  const [autoFocusId, setAutoFocusId] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const archiveList = useArchiveList(bridge, {
    onNotice: setMessage,
    liveSessions: snapshot.agentSessions.sessions,
  });
  const [continueDraft, setContinueDraft] = useState('');
  const [continueBusy, setContinueBusy] = useState(false);
  const continueLock = useRef(false);
  const [continueError, setContinueError] = useState('');
  // One draft survives the transition from an active reply to an idle turn.
  const discussionDraft = continueDraft;
  const setDiscussionDraft = setContinueDraft;
  const [controlBusy, setControlBusy] = useState<string | null>(null);
  const [cancelBusyId, setCancelBusyId] = useState<string | null>(null);
  const [deleteBusyId, setDeleteBusyId] = useState<string | null>(null);
  const retryLock = useRef(false);
  const retryRequest = useRef<{key: string; id: string} | null>(null);
  const [retryBusyId, setRetryBusyId] = useState<string | null>(null);
  const [openKnowledgeId, setOpenKnowledgeId] = useState<string | null>(null);
  const [knowledgeBusyId, setKnowledgeBusyId] = useState<string | null>(null);
  // 粘贴的图片走附件层：先落盘再发引用，前端永不把 base64 塞进消息。
  const imagePaste = useImagePaste(bridge);
  // 新对话保留独立草稿，首次发送时创建 chat 会话。
  const [chatDraft, setChatDraft] = useState('');
  const [reasoningDraft, setReasoningDraft] = useState<ReasoningEffort>('default');
  const [chatBusy, setChatBusy] = useState(false);
  const [chatError, setChatError] = useState('');
  const [composerFocusKey, setComposerFocusKey] = useState(0);
  const [newFilePreset, setNewFilePreset] = useState('workspace-write');
  const [defaultFilePreset, setDefaultFilePreset] = useState<FilePolicy['mode']>('workspace-write');
  const [newFilePolicy, setNewFilePolicy] = useState<FilePolicy | null>(null);
  const [toolWorkspace, setToolWorkspace] = useState<{ name: string; root: string; readScope?: string; fullAccessAvailable?: boolean } | null>(null);
  const [workspaces, setWorkspaces] = useState<WorkspaceItem[]>([]);
  const [defaultWorkspaceParent, setDefaultWorkspaceParent] = useState('');
  const [sessionWorkspaceBusy, setSessionWorkspaceBusy] = useState(false);
  const [sessionWorkspaceError, setSessionWorkspaceError] = useState<{ sessionId: string; message: string } | null>(null);
  const assistant = snapshot.assistant || {
    id: 'pet', name: '桌宠', tint: '#d9a94b',
  };
  const [readState, setReadState] = useState(loadSessionReadState);
  const [interactionBusy, setInteractionBusy] = useState<InteractionDecision | null>(null);

  const sessions = archiveList.catalog;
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
  const filteredArchivedSessions = useMemo(
    () => filterArchiveSessions(archivedSessions, {
      query: archiveList.query,
      status: archiveList.status,
      kind: archiveList.kind,
      globalQuery: query,
    }),
    [archiveList.kind, archiveList.query, archiveList.status, archivedSessions, query],
  );
  const visibleArchivedSessions = archiveList.open
    ? filteredArchivedSessions
    : filteredArchivedSessions.slice(0, 5);

  // 有进行中的会话时，自动把焦点切到最新一场；结束后保留当前记录。
  useEffect(() => {
    if (!followLatest || newConversation) return;
    const newestRunning = runningSessions[0]?.id;
    if (newestRunning && newestRunning !== autoFocusId) {
      setAutoFocusId(newestRunning);
    }
  }, [runningSessions, autoFocusId, followLatest, newConversation]);

  const focusedSessionId = useMemo(() => {
    if (newConversation) return null;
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
    return runningSessions[0]?.id || archivedSessions[0]?.id || workspace.channels[0]?.id || null;
  }, [pinnedSessionId, autoFocusId, followLatest, sessions, newConversation, runningSessions, archivedSessions, workspace.channels]);

  const focusedCard = useMemo(
    () => sessions.find((s) => s.id === focusedSessionId) || null,
    [focusedSessionId, sessions],
  );
  const { detail, setDetail, detailLoading, setDetailRevision } = useSessionDetail(
    bridge, conversationVisible, selectedSessionId, focusedCard,
  );
  // 会话文件权限的保存流程（锁、回写、失败重读）独立成 hook。
  const sessionPermission = useSessionPermission(bridge, {
    applyPolicy: (sessionId, policy) => {
      setDetail(current => current ? mergeFilePolicy(current, sessionId, policy) : current);
    },
    requestReload: () => setDetailRevision(value => value + 1),
    onNotice: setMessage,
  });
  const artifacts = useArtifacts(bridge, conversationVisible ? focusedSessionId || '' : '');

  useEffect(() => {
    setSelectedSessionId(focusedSessionId);
    setContinueDraft('');
    setContinueError('');
    setDiscussionDraft('');
  }, [focusedSessionId]);

  const { stageState, chatItems, members, selectedHelper, selectedHelperSessions, latestErrorMessage, waitingInteraction, pendingInteractionKey, canContinueFocusedSession, focusedMultiAgentActive, focusedDetail, focusedControllerAvailable, pendingControlCount, queuedCommands, composerMode } = useSessionView({
    detail, focusedCard, agentTargets, liveRuns, snapshot, selection, sessions,
  });
  const [activeContextWindow, setActiveContextWindow] = useState<number | undefined>(undefined);
  useEffect(() => {
    if (!bridge) { setActiveContextWindow(undefined); return; }
    let mounted = true;
    const applyWin = (reply: { selection?: { current?: { contextWindow?: number } | null } }) => {
      if (!mounted) return;
      const win = reply.selection?.current?.contextWindow;
      setActiveContextWindow(typeof win === 'number' && win > 0 ? win : undefined);
    };
    const unsubscribe = bridge.subscribeChatModels(applyWin);
    void bridge.chatModels().then(applyWin).catch(() => {});
    return () => { mounted = false; unsubscribe?.(); };
  }, [bridge]);
  const contextMeter = useMemo(() => {
    if (!focusedCard) return null;
    const texts = chatItems.map(item =>
      item.type === 'mine' || item.type === 'member' || item.type === 'error'
        ? item.text
        : item.type === 'summary'
          ? item.raw
          : undefined,
    );
    return computeContextMeter(texts, activeContextWindow);
  }, [focusedCard, chatItems, activeContextWindow]);
  const newChatWorkspaceRoot = newFilePolicy?.root || toolWorkspace?.root || '';
  const sessionWorkspaceRoot = focusedDetail?.filePolicy?.root || toolWorkspace?.root || '';
  const newChatWorkspaceFiles = useMemo(
    () => bridge?.workspaceFiles ? (query: string) => bridge.workspaceFiles!(newChatWorkspaceRoot, query) : undefined,
    [bridge, newChatWorkspaceRoot],
  );
  const sessionWorkspaceFiles = useMemo(
    () => bridge?.workspaceFiles ? (query: string) => bridge.workspaceFiles!(sessionWorkspaceRoot, query) : undefined,
    [bridge, sessionWorkspaceRoot],
  );
  // The confirmation card is in the chat itself (InteractionCard), so the
  // details panel no longer opens for it. A panel opened for one by an older
  // build state still closes once nothing is waiting.
  useEffect(() => {
    if (pendingInteractionKey) return;
    setDetailsState(current => current.automatic ? { open: false, automatic: false } : current);
  }, [pendingInteractionKey]);

  const focusStartedTask = useCallback(() => {
    setNewConversation(false); setFollowLatest(true); setPinnedSessionId(null);
    setSelection(null); setView('workspace');
  }, [setView]);
  const { startTask, stopTask, removeTask, openTaskDialog, submitTaskDialog, reviewPlan,
    taskDialogOpen, taskDialogBusy, taskDialogError, setTaskDialogOpen,
    planTask, planBusy, planError, setPlanTaskId, setPlanError } = useTaskActions({
      bridge, snapshot, applySnapshot, runAction, setMessage, setView, onStarted: focusStartedTask,
    });

  // ── 会话动作 ──
  const deleteSession = useCallback(async (sessionId: string) => {
    if (!bridge || deleteBusyId) return;
    const confirmed = await confirmAction({
      title: '删除这条会话记录？',
      description: '完整讨论记录、消息和轮次将一并删除，且无法恢复。',
      confirmLabel: '删除',
      tone: 'danger',
    });
    if (!confirmed) return;
    setDeleteBusyId(sessionId);
    try {
      const result = await bridge.deleteSession(sessionId);
      applySnapshot(result.snapshot);
      if (!result.ok) {
        setMessage(result.error || '删除失败');
        return;
      }
      archiveList.markDeleted(sessionId);
      setPinnedSessionId((id) => id === sessionId ? null : id);
      setDetail((current) => current?.session.id === sessionId ? null : current);
      setMessage('已删除该会话');
    } catch {
      setMessage('删除请求失败，请检查桌宠空间连接后重试。');
    } finally {
      setDeleteBusyId(null);
    }
  }, [applySnapshot, archiveList, bridge, deleteBusyId]);

  const deleteSelectedSessions = useCallback(async (sessionIds: string[]) => {
    if (!bridge || deleteBusyId || !sessionIds.length) return;
    const ids = Array.from(new Set(sessionIds));
    const confirmed = await confirmAction({
      title: `删除选中的 ${ids.length} 条会话记录？`,
      description: '完整讨论记录、消息和轮次将一并删除，且无法恢复。运行中的会话不会被删除。',
      confirmLabel: `删除 ${ids.length} 条`,
      tone: 'danger',
    });
    if (!confirmed) return;
    setDeleteBusyId('__bulk__');
    try {
      const { deleted, snapshot } = await archiveList.deleteSelected(ids);
      if (snapshot) applySnapshot(snapshot);
      if (deleted.length) {
        setPinnedSessionId((id) => (id && deleted.includes(id) ? null : id));
        setDetail((current) =>
          current && deleted.includes(current.session.id) ? null : current,
        );
      }
    } finally {
      setDeleteBusyId(null);
    }
  }, [applySnapshot, archiveList, bridge, deleteBusyId]);

  const renameSession = useCallback(async (sessionId: string, title: string) => {
    const clean = title.trim();
    if (!bridge?.renameSession || !clean) return;
    try {
      const result = await bridge.renameSession(sessionId, clean);
      applySnapshot(result.snapshot);
      if (!result.ok) {
        setMessage(result.error || '重命名失败');
        return;
      }
      setDetail((current) =>
        current?.session.id === sessionId
          ? { ...current, session: { ...current.session, title: clean } }
          : current,
      );
      archiveList.refresh();
      setMessage('会话已重命名');
    } catch {
      setMessage('重命名请求失败，请稍后重试。');
    }
  }, [applySnapshot, archiveList, bridge]);

  const archiveSession = useCallback(async (sessionId: string) => {
    if (!bridge?.archiveSession || deleteBusyId) return;
    try {
      const result = await bridge.archiveSession(sessionId, true);
      applySnapshot(result.snapshot);
      if (!result.ok) {
        setMessage(result.error || '归档失败');
        return;
      }
      archiveList.markDeleted(sessionId);
      setPinnedSessionId((id) => (id === sessionId ? null : id));
      setDetail((current) => (current?.session.id === sessionId ? null : current));
      setMessage('会话已归档（可在设置中查看或恢复）');
    } catch {
      setMessage('归档请求失败，请稍后重试。');
    }
  }, [applySnapshot, archiveList, bridge, deleteBusyId]);

  const archiveSelectedSessions = useCallback(async (sessionIds: string[]) => {
    if (!bridge?.archiveSession || deleteBusyId || !sessionIds.length) return;
    const ids = Array.from(new Set(sessionIds));
    setDeleteBusyId('__bulk__');
    let archivedCount = 0;
    let lastSnap: typeof snapshot | null = null;
    try {
      for (const id of ids) {
        try {
          const res = await bridge.archiveSession(id, true);
          lastSnap = res.snapshot;
          if (res.ok) {
            archivedCount += 1;
            archiveList.markDeleted(id);
          }
        } catch {
          // continue
        }
      }
      if (lastSnap) applySnapshot(lastSnap);
      if (archivedCount) {
        setPinnedSessionId((id) => (id && ids.includes(id) ? null : id));
        setDetail((current) => (current && ids.includes(current.session.id) ? null : current));
      }
      archiveList.clearSelected();
      archiveList.setBulkMode(false);
      setMessage(archivedCount ? `已归档 ${archivedCount} 条会话` : '未归档任何会话');
    } finally {
      setDeleteBusyId(null);
    }
  }, [applySnapshot, archiveList, bridge, deleteBusyId]);

  const openSessionFolder = useCallback(async (folderPath: string) => {
    const clean = folderPath.trim();
    if (!clean) return;
    if (bridge?.native && bridge.openWorkspaceFolder) {
      const res = await bridge.openWorkspaceFolder(clean);
      if (res.ok) return;
    }
    try {
      await navigator.clipboard.writeText(clean);
      setMessage(`已复制工作区路径：${clean}`);
    } catch {
      setMessage(`工作区目录：${clean}`);
    }
  }, [bridge]);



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
    chatNavigationRevision.current += 1;
    setNewConversation(false);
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

  const navigate = useCallback((page: string) => {
    // 未注册的页面键直接忽略：桌面端与插件都可能发来不认识的目标。
    if (!spaceRegistry.has(page)) return;
    setView(page);
    if (page === 'archive') {
      archiveList.setOpen(true);
      archiveList.setQuery('');
      archiveList.refresh();
    }
  }, [archiveList, spaceRegistry, setView]);
  // Subscribing consumes a pending desktop navigation request. Keep the subscription
  // stable across workspace refreshes so closing settings cannot replay that request.
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;
  useEffect(() => bridge?.subscribeWorkspaceNavigation(page => {
    if (page.startsWith('settings:')) {
      void openSettings(page.slice(9) || 'general');
      return;
    }
    navigateRef.current(page);
  }), [bridge, openSettings]);
  const toggleArchive = useCallback(() => {
    if (view !== 'archive') navigate('archive');
    else archiveList.setOpen(open => !open);
  }, [archiveList, navigate, view]);

  const openAttention = useCallback(() => {
    setDetailsOpen(true);
    if (waitingAttentionSession) {
      setView('workspace');
      setFollowLatest(false);
      setNewConversation(false);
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
    archiveList.setOpen(true);
    archiveList.refresh();
    archiveList.setStatus('failed');
    setMessage('已按「失败」筛选全部记录');
  }, [archiveList, setDetailsOpen, waitingAttentionSession, waitingSessionIds]);

  const respondInteraction = useCallback(
    async (decision: InteractionDecision, content: string) => {
      if (!bridge || !waitingInteraction || interactionBusy) return;
      const question = waitingInteraction.type === 'question';
      const cardLabel = question ? '提问' : '确认';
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
            ({
              approve: '已允许 Agent 继续执行',
              approve_session: '已提交本会话授权',
              approve_workspace: '已提交工作区授权',
              reject: '已拒绝这次操作',
              answer: '已回答，桌宠将继续本轮',
              revise: '已要求 Agent 修改方案后重新确认',
            })[decision],
          duplicate: `这项${cardLabel}已经处理过了`,
          interaction_not_found: `这项${cardLabel}已失效或已处理`,
          interaction_stale: `这项${cardLabel}已经不是当前等待项`,
          runtime_unavailable: `Agent 运行环境已断开，无法提交${question ? '回答' : '确认'}`,
          invalid_decision: '这张卡不接受这种回复',
          invalid_answer: '请填写有效长度的回答',
        };
        setMessage(labels[response.result.reason] || `${question ? '回答' : '确认'}未提交，请稍后重试`);
        setDetailRevision((value) => value + 1);
      } catch {
        setMessage(`${question ? '回答' : '确认'}提交失败，请稍后重试`);
      } finally {
        setInteractionBusy(null);
      }
    },
    [applySnapshot, bridge, interactionBusy, waitingInteraction],
  );

  const continueSession = useCallback(async () => {
    if (!bridge || !focusedCard || continueLock.current || sessionIsActive(focusedCard.status)) return;
    const content = continueDraft.trim();
    const attachments = imagePaste.refs;
    if (!content && !attachments.length) return;
    continueLock.current = true;
    setContinueBusy(true);
    setContinueError('');
    let created = false;
    try {
      if (canContinueFocusedSession) {
        const response = await bridge.continueSessionWithAttachments(
          focusedCard.id, content, clientSubmitId(), attachments,
        );
        applySnapshot(response.snapshot);
        setMessage(sessionActionMessage(response.result.reason));
        if (response.result.ok) {
          setContinueDraft('');
          imagePaste.clear();
          setPinnedSessionId(focusedCard.id);
          setDetailRevision(value => value + 1);
        } else setContinueError(sessionActionMessage(response.result.reason));
        return;
      }
      const source = await loadFollowUpSource(bridge, focusedCard.id);
      if (sessionIsActive(source.session.status)) {
        setContinueError('原任务仍在执行，请刷新后追加要求。');
        return;
      }
      if (attachments.length) {
        setContinueError('这条历史协作记录暂不支持图片续接，请新建对话发送；图片已保留。');
        return;
      }
      const followUp = buildFollowUpTask(source, content);
      const response = await (followUp.planFirst ? bridge.createPlannedTask : bridge.createConfirmedTask)(
        followUp.title, followUp.desc, followUp.contract, followUp.runtimeKind,
        followUp.workspaceRoot, followUp.filePreset,
      );
      applySnapshot(response.snapshot);
      if (!response.result.ok || !response.result.taskId) {
        setContinueError(response.result.error || '后续任务创建失败，请重试。');
        return;
      }
      created = true;
      setContinueDraft('');
      if (followUp.planFirst) {
        setView('tasks'); setPlanTaskId(response.result.taskId); setPlanError('');
        const planned = await bridge.reviewTaskPlan(response.result.taskId, 0, 'generate', '');
        applySnapshot(planned.snapshot);
        if (!planned.result.ok) setPlanError(planned.result.error || '计划生成结果未确认，请重新打开任务核实。');
        setMessage('已带上原记录创建后续任务，请确认新计划后执行');
      } else {
        const next = await bridge.startTask(response.result.taskId);
        applySnapshot(next);
        const task = next.tasks.find(item => item.id === response.result.taskId);
        if (task?.status === 'error') {
          setView('tasks'); setMessage('后续任务已保存，但启动失败，请在委托列表中查看。');
          return;
        }
        setView('workspace'); setNewConversation(false); setFollowLatest(true); setPinnedSessionId(null); setSelection(null);
        setMessage('已带上原要求和已有结果开始后续任务，原记录保留');
      }
    } catch {
      const error = created
        ? '后续任务已保存，启动结果未确认。请在委托列表中核实，避免重复创建。'
        : '提交结果未确认，请查看委托列表后再重试；补充要求已保留。';
      setContinueError(error); setMessage(error);
      if (created) setView('tasks');
    } finally {
      continueLock.current = false;
      setContinueBusy(false);
    }
  }, [applySnapshot, bridge, canContinueFocusedSession, continueDraft, focusedCard, imagePaste]);

  const appendDiscussionInstruction = useCallback(async (delivery: 'queue' | 'steer' = 'queue') => {
    if (!bridge || !focusedCard || controlBusy) return;
    const content = discussionDraft.trim();
    const attachments = imagePaste.refs;
    if (!content && !attachments.length) {
      setMessage('先写下要追加到当前任务中的要求');
      return;
    }
    setControlBusy('append');
    try {
      if (attachments.length && !['chat', 'agent', 'task'].includes(focusedCard.kind)) {
        setContinueError('历史协作暂不支持追加图片，请新建对话发送；图片已保留。');
        return;
      }
      setContinueError('');
      const response = ['chat', 'agent', 'task'].includes(focusedCard.kind)
        ? await bridge.continueSessionWithAttachments(focusedCard.id, content, clientSubmitId(), attachments, delivery)
        : await bridge.appendDiscussionInstruction(focusedCard.id, content, 'coordinator', clientSubmitId());
      applySnapshot(response.snapshot);
      if (response.result.ok) {
        setMessage(delivery === 'steer' ? '已插话发送，将在下一检查点立即应用' : discussionControlMessage(response.result.reason));
        setDiscussionDraft('');
        imagePaste.clear();
        setPinnedSessionId(focusedCard.id);
        setDetailRevision((value) => value + 1);
      } else {
        const text = discussionControlMessage(response.result.reason);
        setMessage(text);
        setContinueError(text);
      }
    } catch {
      setContinueError('发送失败，文字与图片已保留，请重试');
      setMessage('追加要求失败，请稍后重试');
    } finally {
      setControlBusy(null);
    }
  }, [
    applySnapshot,
    bridge,
    controlBusy,
    discussionDraft,
    focusedCard,
    imagePaste,
  ]);

  const updateQueuedInstruction = useCallback(async (
    commandId: string,
    action: 'edit' | 'remove' | 'steer',
    content = '',
  ): Promise<boolean> => {
    if (!bridge || !focusedCard) return false;
    try {
      const response = await bridge.updateQueuedInstruction(focusedCard.id, commandId, action, content);
      applySnapshot(response.snapshot);
      setMessage(discussionControlMessage(response.result.reason));
      if (response.result.ok) {
        setDetailRevision((value) => value + 1);
        return true;
      }
      setContinueError(discussionControlMessage(response.result.reason));
      return false;
    } catch {
      const fallback = action === 'edit'
        ? '编辑失败：这条消息可能已经开始发送。'
        : action === 'remove'
          ? '删除失败：这条消息可能已经开始发送。'
          : '插话发送失败，请重试。';
      setContinueError(fallback);
      setMessage(fallback);
      return false;
    }
  }, [applySnapshot, bridge, focusedCard]);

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

  const retryInSession = useCallback(async (turnId: string) => {
    if (!bridge || !focusedCard || retryLock.current) return;
    const sessionId = focusedCard.id;
    const key = sessionId + ':' + turnId;
    if (retryRequest.current?.key !== key) retryRequest.current = { key, id: clientSubmitId() };
    retryLock.current = true;
    setRetryBusyId(sessionId);
    setNewConversation(false); setFollowLatest(false); setPinnedSessionId(sessionId);
    try {
      const response = await bridge.retrySession(sessionId, turnId, retryRequest.current.id);
      applySnapshot(response.snapshot);
      setMessage(sessionActionMessage(response.result.reason));
      if (response.result.ok) setDetailRevision(value => value + 1);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : '重试结果尚未确认，请先查看本会话记录。再次点击会核对同一次请求。');
    } finally {
      retryLock.current = false; setRetryBusyId(null);
    }
  }, [bridge, focusedCard, applySnapshot]);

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
        String(sourceDetail.session.runtime_kind || 'chat_api'),
        String((sourceDetail.harnessSpec as { filePolicy?: { root?: string } } | null)?.filePolicy?.root || ''),
        String((sourceDetail.harnessSpec as { filePolicy?: { preset?: string } } | null)?.filePolicy?.preset || 'read-only'),
      );
      if (!response.result.ok) {
        setMessage(response.result.error || '没有找到新建的重试委托，请稍后重试');
        return;
      }
      applySnapshot(response.snapshot);
      setMessage('已把这场记录放回委托列表，确认后即可重新开始');
    } catch {
      setMessage('创建结果未确认，请先查看委托列表，避免重复创建。');
    } finally {
      setRetryBusyId(null);
    }
  }, [applySnapshot, bridge, focusedCard, retryBusyId, snapshot.helpers, snapshot.tasks]);

  const pickHelper = useCallback((id: string) => {
    setSelection((current) =>
      current?.type === 'helper' && current.id === id ? null : { type: 'helper', id },
    );
  }, []);

  const changeNewFilePreset = useCallback((preset: string) => {
    if (!['read-only', 'workspace-write', 'danger-full-access'].includes(preset)) return;
    if (preset === 'danger-full-access' && !newFilePolicy?.fullAccessAvailable) return;
    setNewFilePreset(preset);
    setNewFilePolicy(current => current ? { ...current,
      preset, mode: preset as FilePolicy['mode'],
      approval: preset === 'danger-full-access' ? 'never' : 'ask',
    } : null);
  }, [newFilePolicy?.fullAccessAvailable]);

  const changeSessionFilePreset = useCallback(async (preset: string) => {
    const sessionId = focusedCard?.id;
    if (!sessionId) return;
    await sessionPermission.save(sessionId, preset, focusedDetail?.filePolicy);
  }, [focusedCard?.id, focusedDetail?.filePolicy, sessionPermission]);

  const buildDraftPolicy = useCallback((root: string, preset: string, fullAccessAvailable?: boolean): FilePolicy => {
    const mode: FilePolicy['mode'] = preset === 'danger-full-access' && fullAccessAvailable
      ? 'danger-full-access'
      : preset === 'read-only' ? 'read-only' : 'workspace-write';
    return {
      root,
      mode,
      approval: mode === 'danger-full-access' ? 'never' : 'ask',
      preset: mode,
      revision: 1,
      enforcement: 'partial',
      enforcementKind: 'application',
      limitation: '仅注册文件工具的软件层校验；没有操作系统隔离，不控制网络或进程可见性。',
      fullAccessAvailable: Boolean(fullAccessAvailable),
    };
  }, []);

  const applyWorkspaceInfo = useCallback((info: WorkspaceInfo, preset?: string) => {
    if (!info.ok || !info.root) return;
    setToolWorkspace({
      name: info.name || info.root,
      root: info.root,
      readScope: info.readScope,
      fullAccessAvailable: info.fullAccessAvailable,
    });
    if (Array.isArray(info.workspaces)) setWorkspaces(info.workspaces);
    if (typeof info.defaultParent === 'string') setDefaultWorkspaceParent(info.defaultParent);
    if (info.defaultPreset === 'read-only' || info.defaultPreset === 'workspace-write' || info.defaultPreset === 'danger-full-access') {
      setDefaultFilePreset(info.defaultPreset);
    }
    const chosenPreset = preset || info.defaultPreset || 'workspace-write';
    const nextPolicy = buildDraftPolicy(info.root, chosenPreset, info.fullAccessAvailable);
    setNewFilePreset(nextPolicy.mode);
    setNewFilePolicy(nextPolicy);
  }, [buildDraftPolicy]);

  // 新对话是独立的草稿视图；首次发送才创建持久会话。
  const focusComposer = useCallback(() => {
    chatNavigationRevision.current += 1;
    setNewConversation(true);
    setReasoningDraft('default');
    const nextPolicy = toolWorkspace
      ? buildDraftPolicy(toolWorkspace.root, defaultFilePreset, toolWorkspace.fullAccessAvailable)
      : null;
    setNewFilePreset(nextPolicy?.mode || defaultFilePreset);
    setNewFilePolicy(nextPolicy);
    setFollowLatest(false);
    setPinnedSessionId(null);
    setSelectedSessionId(null);
    setDetail(null);
    setSelection(null);
    setDetailsOpen(false);
    setView('workspace');
    if (window.innerWidth < 800) setNavCollapsed(true);
    setChatError('');
    setComposerFocusKey(key => key + 1);
  }, [buildDraftPolicy, defaultFilePreset, setDetailsOpen, toolWorkspace]);

  const sendChat = useCallback(async () => {
    const text = chatDraft.trim();
    const attachments = imagePaste.refs;
    // 只有图片没有文字也算一次有效发送。
    if (!bridge || chatSendLock.current || (!text && !attachments.length)) return;
    chatSendLock.current = true;
    const navigationRevision = chatNavigationRevision.current;
    setChatBusy(true);
    setChatError('');
    try {
      const response = await bridge.startChat(
        text, newFilePolicy?.root || toolWorkspace?.root || '', newFilePreset, attachments, reasoningDraft,
      );
      applySnapshot(response.snapshot);
      if (!response.result.ok || !response.result.taskId) {
        setChatError(response.result.error || '发送失败，请稍后重试');
        return;
      }
      imagePaste.clear();
      if (navigationRevision === chatNavigationRevision.current) {
        setChatDraft('');
        setNewConversation(false);
        setFollowLatest(false);
        setPinnedSessionId(response.result.taskId);
        setSelectedSessionId(response.result.taskId);
        setSelection(null);
        setView('workspace');
      }
    } catch {
      setChatError('发送结果未确认，请查看会话列表，避免重复发送。');
    } finally {
      chatSendLock.current = false;
      setChatBusy(false);
    }
  }, [applySnapshot, bridge, chatDraft, reasoningDraft, imagePaste, newFilePolicy?.root, newFilePreset, toolWorkspace?.root]);

  // 工作区（工具读文件的边界）：进会话前就该看得见，否则用户会把越界报错理解成「文件不存在」。
  const newFilePresetRef = useRef(newFilePreset);
  newFilePresetRef.current = newFilePreset;
  const refreshWorkspaceInfo = useCallback((useServerDefault = false) => {
    if (!bridge) return;
    bridge.workspaceInfo()
      .then((info) => applyWorkspaceInfo(info, useServerDefault ? undefined : newFilePresetRef.current))
      .catch(() => undefined);
  }, [applyWorkspaceInfo, bridge]);

  useEffect(() => {
    refreshWorkspaceInfo(true);
  }, [refreshWorkspaceInfo]);

  const chooseWorkspace = useCallback(async () => {
    if (!bridge) return;
    try {
      const info = await bridge.chooseWorkspace();
      if (info.cancelled) return;
      if (!info.ok || !info.root) {
        setChatError(info.error || '更换工作区失败');
        return;
      }
      setChatError('');
      applyWorkspaceInfo(info, newFilePreset === 'read-only' ? 'workspace-write' : newFilePreset);
      return info.root;
    } catch {
      setChatError('更换工作区失败，请重试');
    }
  }, [applyWorkspaceInfo, bridge, newFilePreset]);

  const selectWorkspacePath = useCallback(async (path: string) => {
    if (!bridge) return;
    try {
      const info = await bridge.selectWorkspace(path);
      if (!info.ok || !info.root) {
        setChatError(info.error || '切换工作空间失败');
        return;
      }
      setChatError('');
      applyWorkspaceInfo(info, newFilePreset === 'read-only' ? 'workspace-write' : newFilePreset);
    } catch {
      setChatError('切换工作空间失败，请重试');
    }
  }, [applyWorkspaceInfo, bridge, newFilePreset]);

  const createNewWorkspace = useCallback(async (name: string, parentDir?: string) => {
    if (!bridge) return { ok: false, error: '桌面连接尚未就绪' };
    try {
      const info = await bridge.createWorkspace(name, parentDir);
      if (!info.ok || !info.root) {
        return { ok: false, error: info.error || '新建工作空间失败' };
      }
      setChatError('');
      applyWorkspaceInfo(info, 'workspace-write');
      setMessage(`已新建并切换到工作空间「${info.name || name}」`);
      return { ok: true };
    } catch {
      return { ok: false, error: '新建工作空间失败，请重试' };
    }
  }, [applyWorkspaceInfo, bridge]);

  const pickWorkspaceParent = useCallback(async () => {
    if (!bridge) return undefined;
    try {
      const reply = await bridge.pickWorkspaceParent();
      if (reply.ok && reply.path) return reply.path;
    } catch {
      return undefined;
    }
    return undefined;
  }, [bridge]);

  const changeSessionWorkspacePath = useCallback(async (path: string) => {
    const sessionId = focusedCard?.id;
    const policy = focusedDetail?.filePolicy;
    if (!bridge || !sessionId || !policy || sessionWorkspaceBusy) return false;
    setSessionWorkspaceBusy(true);
    setSessionWorkspaceError(null);
    try {
      const reply = await bridge.setSessionWorkspace(sessionId, path, policy.revision);
      if (!reply.ok || !reply.policy) {
        setSessionWorkspaceError({ sessionId, message: reply.error || '切换会话工作空间失败' });
        setDetailRevision(v => v + 1);
        return false;
      }
      setDetail(current => current ? mergeFilePolicy(current, sessionId, reply.policy!) : current);
      if (reply.workspace?.ok && reply.workspace.root) {
        applyWorkspaceInfo(reply.workspace, newFilePresetRef.current);
      }
      const nextName = reply.policy.root.split(/[\\/]/).filter(Boolean).pop() || reply.policy.root;
      setMessage(`已将当前会话工作空间切换为「${nextName}」`);
      return true;
    } catch {
      setSessionWorkspaceError({ sessionId, message: '切换工作空间结果未确认，请刷新后重试' });
      setDetailRevision(v => v + 1);
      return false;
    } finally {
      setSessionWorkspaceBusy(false);
    }
  }, [applyWorkspaceInfo, bridge, focusedCard?.id, focusedDetail?.filePolicy, sessionWorkspaceBusy, setDetail, setDetailRevision]);

  const chooseSessionWorkspace = useCallback(async () => {
    if (!bridge || sessionWorkspaceBusy) return;
    try {
      const info = await bridge.chooseWorkspace();
      if (info.cancelled) return;
      if (!info.ok || !info.root) {
        if (focusedCard?.id) {
          setSessionWorkspaceError({ sessionId: focusedCard.id, message: info.error || '选择工作空间失败' });
        }
        return;
      }
      await changeSessionWorkspacePath(info.root);
    } catch {
      if (focusedCard?.id) {
        setSessionWorkspaceError({ sessionId: focusedCard.id, message: '选择工作空间失败，请重试' });
      }
    }
  }, [bridge, changeSessionWorkspacePath, focusedCard?.id, sessionWorkspaceBusy]);

  const createSessionWorkspace = useCallback(async (name: string, parentDir?: string) => {
    if (!bridge) return { ok: false, error: '桌面连接尚未就绪' };
    try {
      const info = await bridge.createWorkspace(name, parentDir);
      if (!info.ok || !info.root) {
        return { ok: false, error: info.error || '新建工作空间失败' };
      }
      const switched = await changeSessionWorkspacePath(info.root);
      if (!switched) {
        return { ok: false, error: '工作空间已创建，但切换当前会话失败，请稍后重试' };
      }
      return { ok: true };
    } catch {
      return { ok: false, error: '新建工作空间失败，请重试' };
    }
  }, [bridge, changeSessionWorkspacePath]);

  const saveDefaultFilePreset = useCallback(async (preset: FilePolicy['mode']) => {
    if (!bridge) return;
    try {
      const info = await bridge.setDefaultPermissionPreset(preset);
      if (!info.ok) {
        setChatError(info.error || '保存默认权限失败');
        return;
      }
      applyWorkspaceInfo(info, preset);
      const label = preset === 'danger-full-access' ? '完全访问' : preset === 'read-only' ? '仅只读' : '默认权限（工作区可写）';
      setMessage(`已将「${label}」设为新对话默认权限`);
    } catch {
      setChatError('保存默认权限失败，请重试');
    }
  }, [applyWorkspaceInfo, bridge]);

  const compactFocusedSession = useCallback(async (focus: string) => {
    const sessionId = focusedCard?.id;
    if (!bridge || !sessionId) {
      return { ok: false, error: '当前没有可压缩的对话。' };
    }
    const reply = await bridge.compactSession(sessionId, focus);
    if (reply.ok && reply.compacted) {
      setDetailRevision(v => v + 1);
    }
    return reply;
  }, [bridge, focusedCard?.id, setDetailRevision]);

  const focusedActive = Boolean(focusedCard && sessionIsActive(focusedCard.status));
  const canStop = Boolean(
    focusedCard && focusedActive && focusedCard.cancellable !== false,
  );
  const canContinueBudget = Boolean(
    focusedCard
    && focusedCard.errorReason === 'tool_budget'
    && ['failed', 'interrupted', 'cancelled'].includes(focusedCard.status)
    && focusedCard.agent_target_id
    && ['agent', 'task', 'chat'].includes(focusedCard.kind),
  );

  const tasksNeedingAttention = snapshot.tasks.filter(task => task.status === 'error' ||
    ['review', 'interrupted', 'stale', 'error'].includes(task.planReview?.status || ''));

  const composerModelSwitcher = (
    <ModelSwitcher
      variant="composer"
      bridge={bridge}
      onMessage={setMessage}
      onSettings={() => void openSettings('models')}
      sessionId={focusedCard?.id || ''}
      reasoningDraft={reasoningDraft}
      onReasoningDraft={setReasoningDraft}
      reasoningDisabled={chatBusy}
    />
  );

  const focusedWorkspaceName = (() => {
    if (!focusedCard) return undefined;
    const policyRoot = focusedDetail?.filePolicy?.root?.trim();
    if (policyRoot) return policyRoot.split(/[\\/]/).filter(Boolean).pop() || policyRoot;
    const rawWs = String(focusedCard.workspace_id || '').trim();
    if (!rawWs) return undefined;
    const matched = workspaces.find(w => w.id === rawWs);
    if (matched?.name) return matched.name;
    if (rawWs.includes('/') || rawWs.includes('\\')) return rawWs.split(/[\\/]/).filter(Boolean).pop() || rawWs;
    return undefined;
  })();

  const conversationBody = <ConversationLayout
    empty={!focusedCard} detailsOpen={detailsOpen} onCloseDetails={() => setDetailsOpen(false)}
    chat={<WithTurnRecords key={focusedCard?.id || 'none'} sessionId={focusedCard?.id || ''} bridge={focusedCard ? bridge : null}
          sessionStatus={focusedCard?.status || ''} turns={focusedDetail?.turns || []} assistantName={assistant.name}>
          {turnRecords => <ChatView
              loadImage={bridge?.messageImage}
              bridge={bridge}
              artifacts={artifacts.page}
              turnRecords={turnRecords}
              fileChangeCounts={focusedDetail?.fileChangeCounts}
              compactionSummary={focusedCard && focusedDetail?.session.id === focusedCard.id ? focusedDetail.compactionSummary : undefined}
              deliveryPanel={focusedCard ? (anchoredTurnIds => <ArtifactPanel key={`artifacts-${focusedCard.id}`} bridge={bridge} {...artifacts} excludeTurnIds={anchoredTurnIds} />) : null}
              card={focusedCard}
              items={chatItems}
              waitingInteraction={waitingInteraction}
              interactionBusy={interactionBusy}
              onRespondInteraction={(decision, content) => void respondInteraction(decision, content)}
              stage={stageState}
              assistantName={assistant.name}
              detailLoading={detailLoading}
              pinned={!followLatest && Boolean(pinnedSessionId)}
              followLatest={followLatest}
              onToggleFollow={toggleFollowLatest}
              hasRunningElsewhere={runningSessions.some((s) => s.id !== focusedSessionId)}
              onBackToLive={() => {
                setNewConversation(false); setFollowLatest(true);
                setPinnedSessionId(null);
              }}
              onStop={() => focusedCard && void cancelSession(focusedCard.id)}
              stopBusy={cancelBusyId === focusedCard?.id}
              cancellable={canStop}
              onRetryAsTask={retryAsTask}
              onRetryTurn={turnId => void retryInSession(turnId)}
              retryBusy={retryBusyId === focusedCard?.id}
              onOpenComposer={() => focusComposer()}
              onPickPrompt={prompt => {
                setChatDraft(prompt);
                setComposerFocusKey(key => key + 1);
              }}
              onEditPrompt={prompt => {
                if (composerMode === 'discussion' || composerMode === 'agent-live') {
                  setDiscussionDraft(prompt);
                } else {
                  setContinueDraft(prompt);
                }
                focusComposer();
              }}
              onQuickFix={kind => {
                const page = kind === 'models' ? 'models' : kind === 'plugins' ? 'plugins' : 'execution';
                void openSettings(page);
              }}
              hideHeader
              bridgeReady={Boolean(bridge)}
              unreadCount={
                focusedSessionId ? Number(unreadBySession[focusedSessionId] || 0) : 0
              }
              readThroughVersion={Number(focusedDetail?.paging.nextVersion || 0)}
              onMarkSeen={markFocusedSessionSeen}
            />}
        </WithTurnRecords>}
    composer={!focusedCard ? <NewConversationComposer
            draft={chatDraft} onDraft={setChatDraft} onSend={() => void sendChat()}
            busy={chatBusy} error={chatError} bridgeReady={Boolean(bridge)}
            focusKey={composerFocusKey} workspace={toolWorkspace}
            workspaces={workspaces} defaultWorkspaceParent={defaultWorkspaceParent}
            slashCommands={bridge?.slashCommands}
            workspaceFiles={newChatWorkspaceFiles}
            permission={newFilePolicy} defaultPreset={defaultFilePreset}
            onPreset={changeNewFilePreset}
            onSaveDefaultPreset={saveDefaultFilePreset}
            onSelectWorkspace={path => void selectWorkspacePath(path)}
            onChooseWorkspace={() => void chooseWorkspace()}
            onWorkspaceInstructions={id => void openSettings('workspace-instructions', id)}
            onCreateWorkspace={createNewWorkspace}
            onPickWorkspaceParent={pickWorkspaceParent}
            onPlan={(instruction, runtimeKind) => submitTaskDialog(instruction.split('\n')[0].slice(0, 60), instruction, {}, true,
              runtimeKind || 'chat_api', newFilePolicy?.root || toolWorkspace?.root || '', newFilePreset)}
            images={imagePaste.images} imageError={imagePaste.error}
            onPasteImage={imagePaste.paste} onDropFiles={imagePaste.dropFiles} onRemoveImage={imagePaste.remove}
            modelSwitcher={composerModelSwitcher}
          /> : <Composer
            mode={composerMode}
            card={focusedCard} slashCommands={bridge?.slashCommands} workspaceFiles={sessionWorkspaceFiles}
            contextMeter={contextMeter} waitingFor={waitingInteraction?.type}
            discussionDraft={discussionDraft}
            onDiscussionDraft={setDiscussionDraft}
            onSendInstruction={delivery => void appendDiscussionInstruction(delivery)}
            onTogglePause={() => void toggleDiscussionPause()}
            onStop={canStop ? () => void cancelSession(focusedCard.id) : undefined}
            stopBusy={cancelBusyId === focusedCard.id}
            controlBusy={controlBusy}
            pendingControlCount={pendingControlCount}
            queuedCommands={queuedCommands}
            busySendMode={snapshot.busySendMode || 'queue'}
            onUpdateQueue={updateQueuedInstruction}
            continueDraft={continueDraft}
            onContinueDraft={setContinueDraft}
            onContinue={() => void continueSession()}
            onContinueBudget={canContinueBudget ? () => void retryInSession(focusedCard.latestTurnId || '') : undefined}
            retryBusy={retryBusyId === focusedCard.id}
            continueBusy={continueBusy}
            error={continueError}
            filePolicy={focusedDetail?.filePolicy}
            policyLoading={!focusedDetail && detailLoading}
            policyBusy={sessionPermission.busy || sessionWorkspaceBusy}
            policyError={
              (sessionWorkspaceError?.sessionId === focusedCard.id ? sessionWorkspaceError.message : '')
              || (sessionPermission.error?.sessionId === focusedCard.id ? sessionPermission.error.message : '')
              || focusedDetail?.filePolicyError
            }
            onFilePreset={preset => void changeSessionFilePreset(preset)}
            workspaces={workspaces}
            defaultWorkspaceParent={defaultWorkspaceParent}
            onSelectWorkspace={path => void changeSessionWorkspacePath(path)}
            onChooseWorkspace={() => void chooseSessionWorkspace()}
            onWorkspaceInstructions={id => void openSettings('workspace-instructions', id)}
            onCreateWorkspace={createSessionWorkspace}
            onPickWorkspaceParent={pickWorkspaceParent}
            onPlan={focusedDetail && focusedDetail.session.id === focusedCard.id && focusedDetail.filePolicy
              ? (instruction, runtimeKind) => {
                const followUp = buildFollowUpTask(focusedDetail, instruction);
                return submitTaskDialog(instruction.split('\n')[0].slice(0, 60), followUp.desc, followUp.contract, true,
                  runtimeKind || 'chat_api', focusedDetail.filePolicy!.root, focusedDetail.filePolicy!.mode);
              } : undefined}
            onCompact={compactFocusedSession}
            bridgeReady={Boolean(bridge)}
            images={imagePaste.images} imageError={imagePaste.error}
            onPasteImage={imagePaste.paste} onDropFiles={imagePaste.dropFiles} onRemoveImage={imagePaste.remove}
            modelSwitcher={composerModelSwitcher}
          />}
    inspector={<MemberRail key={focusedCard?.id || 'empty'}
          context={<>

          {focusedMultiAgentActive && focusedControllerAvailable && <button className="toolbar-btn tiny" disabled={Boolean(controlBusy)} onClick={() => void reconvergeDiscussion()}>{controlBusy === 'reconverge' ? '请求中…' : '重新整理结果'}</button>}
          <TaskContractPanel key={`contract-${focusedCard?.id}`} contract={focusedDetail?.harnessSpec?.taskContract} />
          <ApprovedPlanPanel plan={focusedDetail?.harnessSpec?.approvedPlan} />
          </>}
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
          onRetryAsTask={() => void retryAsTask()}
          retryBusy={retryBusyId === focusedCard?.id}
          canControl={focusedControllerAvailable}
          controlBusy={controlBusy}
          onRetryAgent={(agentId) => void retryDiscussionAgent(agentId)}
          onPickMember={pickHelper}
          profileHelper={selectedHelper}
          profileSessions={selectedHelperSessions}
          onCloseProfile={() => setSelection(null)}
          onPickSession={pinSession}

          bridgeReady={Boolean(bridge)}
        />}
  />;

  const pageContext: SpacePagesContext = {
    conversation: conversationBody,
    bridge, snapshot, sessions,
    attentionCount: attentionSessions.length,
    focusComposer,
    openSession: id => { pinSession(id); setView('workspace'); },
    openAttention,
    navigate,
    startTask: id => void startTask(id),
    stopTask: id => void stopTask(id),
    removeTask: id => void removeTask(id),
    openTaskDialog: focusComposer,
    applySnapshot,
    setMessage,
    openSettings: (targetPage?: string) => void openSettings(targetPage || 'models'),
  };
  // 每个内置页面都经过同一注册入口；空主体不会落回会话。
  const currentPageBody = currentPage?.render?.(pageContext) ?? null;

  const sessionNavigation = (
    <SessionList
      onSearchConversations={() => void openSettings('memory-behavior')}
      scope={view === 'archive' ? 'archive' : 'workspace'}
      embedded
      bridgeReady={Boolean(bridge)}
      workspaces={workspaces}
      query={query}
      onQuery={setQuery}
      runningSessions={runningSessions}
      channelSessions={workspace.channels}
      visibleArchivedSessions={view === 'archive' ? visibleArchivedSessions : query.trim() ? archivedSessions : archivedSessions.slice(0, 40)}
      selectedArchiveIds={archiveList.selectedIds}
      archiveBulkMode={archiveList.bulkMode}
      onToggleArchiveSelection={archiveList.toggleSelected}
      onSelectAllArchived={(ids) =>
        archiveList.selectVisible(ids && ids.length ? ids : filteredArchivedSessions.map((session) => session.id))
      }
      onEnterBulkDelete={(id) => {
        archiveList.setBulkMode(true);
        archiveList.setOpen(true);
        if (!archiveList.selectedIds.has(id)) archiveList.toggleSelected(id);
      }}
      onStartBulkMode={() => {
        archiveList.setBulkMode(true);
        archiveList.setOpen(true);
      }}
      onExitBulkDelete={() => {
        archiveList.setBulkMode(false);
        archiveList.clearSelected();
      }}
      onDeleteSelected={() => void deleteSelectedSessions(Array.from(archiveList.selectedIds))}
      onArchiveSelected={() => void archiveSelectedSessions(Array.from(archiveList.selectedIds))}
      bulkDeleteBusy={deleteBusyId === '__bulk__'}
      archivedTotal={archivedSessions.length}
      filteredTotal={filteredArchivedSessions.length}
      focusedSessionId={focusedSessionId}
      unreadBySession={unreadBySession}
      workspaceArtifacts={workspace.artifacts}
      workspaceFacts={workspace.facts}
      attentionSessions={attentionSessions}
      onPickSession={id => { pinSession(id); if (!conversationVisible) setView('workspace'); if (window.innerWidth < 800) setNavCollapsed(true); }}
      onDeleteSession={(id) => void deleteSession(id)}
      onRenameSession={(id, title) => void renameSession(id, title)}
      onArchiveSession={(id) => void archiveSession(id)}
      onOpenFolder={(folderPath) => void openSessionFolder(folderPath)}
      onNotify={setMessage}
      archiveOpen={archiveList.open}
      onToggleArchive={toggleArchive}
      archiveQuery={archiveList.query}
      onArchiveQuery={archiveList.setQuery}
      archiveStatus={archiveList.status}
      onArchiveStatus={archiveList.setStatus}
      archiveKind={archiveList.kind}
      onArchiveKind={archiveList.setKind}
      archiveLoading={archiveList.loading}
      onRefreshArchive={archiveList.refresh}
      tasks={snapshot.tasks}
      onStartTask={(id) => void startTask(id)}
      onStopTask={(id) => void stopTask(id)}
      onRemoveTask={(id) => void removeTask(id)}
      assistantName={assistant.name}
      onOpenComposer={() => focusComposer()}
    />
  );

  return (
    <div className={`app-shell space-shell${navCollapsed ? ' nav-collapsed' : ''}`}>
      <SpaceNav
        pages={spacePageList}
        settingsPage={spaceRegistry.defaultSettingsPage()}
        page={view}
        collapsed={navCollapsed}
        onNavigate={page => { navigate(page); if (page === 'archive' || page === 'workspace') setNavCollapsed(false); }}
        onSettings={openSettings}
        onCreate={focusComposer}
        searchQuery={query}
        onSearchQuery={setQuery}
        onSearchMemory={() => void openSettings('memory-behavior')}
        onExpandNav={() => setNavCollapsed(false)}
        assistantName={assistant.name}
        connected={Boolean(bridge?.native)}
        preview={Boolean(bridge && !bridge.native)}
        counts={{
          running: runningSessions.length,
          tasks: snapshot.tasks.filter(task => task.status !== 'done').length,
          archived: Math.max(0, snapshot.agentSessions.counts.total - snapshot.agentSessions.counts.running),
        }}
      >
        {sessionNavigation}
      </SpaceNav>
      <div className="space-main">
      <SettingsHost
        ref={settingsRef}
        bridge={bridge}
        setMessage={setMessage}
        dark={Boolean(snapshot.theme?.dark)}
        theme={snapshot.theme}
        defaultPage={spaceRegistry.defaultSettingsPage()}
        onClosed={() => refreshWorkspaceInfo(true)}
      />
      <WorkspaceHeader
        title={
          conversationVisible && focusedCard
            ? (focusedCard.title || focusedCard.topic || '未命名任务')
            : (currentPage?.title ?? '桌宠空间')
        }
        workspaceName={conversationVisible && focusedCard ? focusedWorkspaceName : undefined}
        description={conversationVisible ? '' : (currentPage?.description ?? '')}
        subtitle={
          conversationVisible && focusedCard
            ? `${focusedCard.errorReason === 'tool_budget' ? '等待继续' : stageActivityLabel(focusedCard.kind, stageState)}${detailLoading ? ' · 同步中…' : ''}`
            : undefined
        }
        statusBadge={
          conversationVisible && focusedCard && (focusedCard.status !== 'completed' || focusedCard.errorReason === 'tool_budget') ? (
            <span className={`state-pill ${focusedCard.errorReason === 'tool_budget' ? 'pending' : sessionTone(focusedCard.status)}`}>
              {focusedCard.errorReason === 'tool_budget' ? '等待继续' : sessionStatusLabel(focusedCard.status, focusedCard.kind)}
            </span>
          ) : undefined
        }
        minimalTitle={conversationVisible && !focusedCard}
        navCollapsed={navCollapsed}
        onToggleNav={() => setNavCollapsed(value => !value)}
        theme={snapshot.theme}
        ready={Boolean(bridge)}
        onThemeChange={onThemeChange}
        message={message}
      >
        {conversationVisible && focusedCard && !followLatest && Boolean(pinnedSessionId) && runningSessions.some(s => s.id !== focusedSessionId) && (
          <button className="toolbar-btn tiny" onClick={() => {
            setNewConversation(false); setFollowLatest(true); setPinnedSessionId(null);
          }}>回到进行中</button>
        )}
        {conversationVisible && focusedCard && canStop && (
          <button className="toolbar-btn tiny danger" onClick={() => void cancelSession(focusedCard.id)} disabled={cancelBusyId === focusedCard.id}>
            {cancelBusyId === focusedCard.id ? '停止中…' : '停止执行'}
          </button>
        )}
        {conversationVisible && focusedCard && (
          <button
            className={`toolbar-btn tiny follow-toggle${followLatest ? ' active' : ''}`}
            onClick={toggleFollowLatest}
            aria-pressed={followLatest}
            title="是否自动切换到最新运行的任务"
          >
            {followLatest ? '跟随最新' : '已固定'}
          </button>
        )}
        {tasksNeedingAttention.length > 0 && <button className="topbar-stat attention" onClick={() => {
          const planned = tasksNeedingAttention.find(item => item.planReview);
          if (planned) void startTask(planned.id);
          else { setView('workspace'); setNavCollapsed(false); }
        }}>{tasksNeedingAttention.length} 项方案待处理</button>}
        {attentionSessions.length > 0 && (
          <button className="topbar-stat attention" onClick={openAttention}>
            ⚠ {attentionSessions.length} 场需处理
          </button>
        )}
        {conversationVisible && focusedCard && <button className={`toolbar-btn details-toggle${detailsOpen ? ' active' : ''}`}
          aria-expanded={detailsOpen} aria-controls="session-inspector" title="切换右侧执行详情栏" onClick={() => setDetailsOpen(open => !open)}>
          <SpaceIcon name="panel" size={16} /><span className="details-toggle-label">详情</span>{waitingInteraction ? (waitingInteraction.type === 'question' ? ' · 待回答' : ' · 待确认') : ''}
        </button>}
      </WorkspaceHeader>
      {currentPageBody}
      </div>

      {planTask && <PlanReviewDialog key={`${planTask.id}-${planTask.planReview?.revision}`} task={planTask}
        busy={planBusy} error={planError} onClose={() => setPlanTaskId(null)} onAction={(action, feedback) => void reviewPlan(action, feedback)} />}
      <ConfirmHost />
    </div>
  );
}
