import { memo, useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react';
import { planStatusLabel } from './PlanReviewDialog';
import type {
  AgentSessionCard,
  Task,
  WorkspaceArtifact,
  WorkspaceFact,
  WorkspaceItem,
} from '../types';
import {
  channelGroupLabel,
  isLegacyDesktopChatSession,
  stripLegacyDesktopChatPrefix,
  workspaceAttentionLabel,
} from '../lib/workspace';
import {
  compact,
  relativeShortTime,
  sessionIsActive,
  sessionStatusLabel,
  taskIsRunning,
} from '../lib/derive';

const PINNED_STORAGE_KEY = 'personai.pinnedSessions.v1';
const COLLAPSED_WS_KEY = 'personai.collapsedWorkspaceGroups.v1';
const DEFAULT_FOLDER_VISIBLE = 8;

function loadStringSet(key: string): Set<string> {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? new Set(parsed.filter((v): v is string => typeof v === 'string')) : new Set();
  } catch {
    return new Set();
  }
}

function saveStringSet(key: string, values: ReadonlySet<string>): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(Array.from(values)));
  } catch {
    // ignore storage quota errors
  }
}

function SessionIcon({ name, size = 15, filled = false }: { name: string; size?: number; filled?: boolean }) {
  const paths: Record<string, ReactNode> = {
    folder: (
      <path d="M3.5 6.5a2 2 0 0 1 2-2h3.9a1.5 1.5 0 0 1 1.15.54l1.1 1.32a1 1 0 0 0 .77.36h6.08a2 2 0 0 1 2 2v8.78a2 2 0 0 1-2 2H5.5a2 2 0 0 1-2-2V6.5Z" />
    ),
    chevronDown: <path d="m6 9 6 6 6-6" />,
    chevronRight: <path d="m9 6 6 6-6 6" />,
    dots: (
      <>
        <circle cx="5.5" cy="12" r="1.25" fill="currentColor" stroke="none" />
        <circle cx="12" cy="12" r="1.25" fill="currentColor" stroke="none" />
        <circle cx="18.5" cy="12" r="1.25" fill="currentColor" stroke="none" />
      </>
    ),
    archiveBox: (
      <>
        <rect x="3.5" y="4.5" width="17" height="4.5" rx="1.2" />
        <path d="M5 9v9.2a1.8 1.8 0 0 0 1.8 1.8h10.4A1.8 1.8 0 0 0 19 18.2V9" />
        <path d="M10 13h4" />
      </>
    ),
    pin: (
      <>
        <path
          d="m14.5 4.2 5.3 5.3-1.9 1.9-1.2-.5-3.1 3.1.5 3.3-1.6 1.6-3.4-3.4-4.1 4.1m4.1-4.1-3.4-3.4 1.6-1.6 3.3.5 3.1-3.1-.5-1.2 1.8-1.8Z"
          fill={filled ? 'currentColor' : 'none'}
        />
      </>
    ),
    batch: (
      <>
        <path d="m4 7 1.8 1.8L9 5.5" />
        <path d="M12 7h8" />
        <path d="m4 13 1.8 1.8L9 11.5" />
        <path d="M12 13h8" />
        <circle cx="5.5" cy="18.5" r="1.1" fill="currentColor" stroke="none" />
        <path d="M12 18.5h8" />
      </>
    ),
    edit: (
      <>
        <path d="M15.8 4.6a2.1 2.1 0 0 1 3 3L8.3 18.1 4 19.3l1.2-4.3L15.8 4.6Z" />
      </>
    ),
    share: (
      <>
        <path d="M14 5l6 5.5-6 5.5v-3.6c-4.8 0-8.1 1.5-10 5.1.8-5.2 3.8-8.8 10-9.3V5Z" />
      </>
    ),
    trash: (
      <>
        <path d="M4.5 6.5h15" />
        <path d="M9.5 6.5V4.8a1.3 1.3 0 0 1 1.3-1.3h2.4a1.3 1.3 0 0 1 1.3 1.3v1.7" />
        <path d="M6.8 6.5l.8 12a1.8 1.8 0 0 0 1.8 1.7h5.2a1.8 1.8 0 0 0 1.8-1.7l.8-12" />
        <path d="M10.2 10.5v5.5M13.8 10.5v5.5" />
      </>
    ),
    filter: <path d="M4 7h16M7 12h10M10 17h4" />,
    refresh: (
      <>
        <path d="M20 12a8 8 0 1 1-2.34-5.66" />
        <path d="M20 4v5h-5" />
      </>
    ),
  };
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {paths[name] ?? paths.folder}
    </svg>
  );
}

type WorkspaceGroup = {
  id: string;
  name: string;
  path: string;
  sessions: AgentSessionCard[];
};

function pathBasename(rawPath: string): string {
  const clean = rawPath.replace(/[\\/]+$/, '');
  const parts = clean.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || clean;
}

function normalizePathKey(rawPath: string): string {
  return rawPath.trim().replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

export const SessionList = memo(function SessionList(props: {
  scope?: 'workspace' | 'archive';
  embedded?: boolean;
  bridgeReady: boolean;
  workspaces?: WorkspaceItem[];
  query: string;
  onQuery: (value: string) => void;
  runningSessions: AgentSessionCard[];
  visibleArchivedSessions: AgentSessionCard[];
  /** Chats from outside channels (QQ), shown in their own group. */
  channelSessions?: AgentSessionCard[];
  selectedArchiveIds: ReadonlySet<string>;
  archiveBulkMode: boolean;
  onToggleArchiveSelection: (id: string) => void;
  onSelectAllArchived: (visibleIds?: string[]) => void;
  onEnterBulkDelete: (id: string) => void;
  onStartBulkMode?: () => void;
  onExitBulkDelete: () => void;
  onDeleteSelected: () => void;
  onArchiveSelected?: () => void;
  bulkDeleteBusy: boolean;
  archivedTotal: number;
  filteredTotal: number;
  focusedSessionId: string | null;
  unreadBySession: Record<string, number>;
  workspaceArtifacts: ReadonlyMap<string, WorkspaceArtifact>;
  workspaceFacts: ReadonlyMap<string, WorkspaceFact>;
  attentionSessions: AgentSessionCard[];
  onPickSession: (id: string) => void;
  onDeleteSession: (id: string) => void;
  onRenameSession?: (id: string, title: string) => void;
  onArchiveSession?: (id: string) => void;
  onOpenFolder?: (path: string) => void;
  onNotify?: (message: string) => void;
  archiveOpen: boolean;
  onToggleArchive: () => void;
  archiveQuery: string;
  onArchiveQuery: (value: string) => void;
  onSearchConversations?: () => void;
  archiveStatus: string;
  onArchiveStatus: (value: string) => void;
  archiveKind: string;
  onArchiveKind: (value: string) => void;
  archiveLoading: boolean;
  onRefreshArchive: () => void;
  tasks: Task[];
  onStartTask: (id: string) => void;
  onStopTask: (id: string) => void;
  onRemoveTask: (id: string) => void;
  assistantName: string;
  onOpenComposer: () => void;
}) {
  const {
    bridgeReady,
    workspaces = [],
    query,
    onQuery,
    runningSessions,
    visibleArchivedSessions,
    selectedArchiveIds,
    archiveBulkMode,
    onToggleArchiveSelection,
    onSelectAllArchived,
    onEnterBulkDelete,
    onExitBulkDelete,
    onDeleteSelected,
    onArchiveSelected,
    bulkDeleteBusy,
    archivedTotal,
    filteredTotal,
    focusedSessionId,
    unreadBySession,
    workspaceArtifacts,
    workspaceFacts,
    attentionSessions,
    onPickSession,
    onDeleteSession,
    onRenameSession,
    onArchiveSession,
    onOpenFolder,
    onNotify,
    archiveOpen,
    onToggleArchive,
    archiveStatus,
    onArchiveStatus,
    archiveKind,
    onArchiveKind,
    archiveLoading,
    onRefreshArchive,
    tasks,
    onStartTask,
    onStopTask,
    onRemoveTask,
    assistantName,
    onOpenComposer,
  } = props;

  const [spaceOpen, setSpaceOpen] = useState(true);
  const [pinnedIds, setPinnedIds] = useState<ReadonlySet<string>>(() =>
    typeof window !== 'undefined' ? loadStringSet(PINNED_STORAGE_KEY) : new Set(),
  );
  const [collapsedFolders, setCollapsedFolders] = useState<ReadonlySet<string>>(() =>
    typeof window !== 'undefined' ? loadStringSet(COLLAPSED_WS_KEY) : new Set(),
  );
  const [expandedAllFolders, setExpandedAllFolders] = useState<Record<string, boolean>>({});
  const [menuState, setMenuState] = useState<{
    session: AgentSessionCard;
    folderPath: string;
    x: number;
    y: number;
    channel?: boolean;
  } | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const [filterDrawerOpen, setFilterDrawerOpen] = useState(false);
  const [desktopChatsOpen, setDesktopChatsOpen] = useState(false);
  const [desktopChatsShowAll, setDesktopChatsShowAll] = useState(false);
  const [channelsOpen, setChannelsOpen] = useState(false);
  const lastClickedIdRef = useRef<string | null>(null);
  const selectAllCheckRef = useRef<HTMLInputElement | null>(null);

  const hasActiveArchiveFilter = Boolean(
    (archiveStatus && archiveStatus !== 'all') || (archiveKind && archiveKind !== 'all'),
  );
  const showArchiveDrawer = filterDrawerOpen || hasActiveArchiveFilter;

  useEffect(() => {
    if (!menuState) return undefined;
    const close = () => setMenuState(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuState(null);
    };
    document.addEventListener('click', close);
    document.addEventListener('scroll', close, true);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('click', close);
      document.removeEventListener('scroll', close, true);
      document.removeEventListener('keydown', onKey);
    };
  }, [menuState]);

  const togglePin = (id: string) => {
    setPinnedIds((prev) => {
      const next = new Set(prev);
      const willPin = !next.has(id);
      if (willPin) next.add(id);
      else next.delete(id);
      saveStringSet(PINNED_STORAGE_KEY, next);
      onNotify?.(willPin ? '已置顶该会话' : '已取消置顶');
      return next;
    });
  };

  const toggleFolder = (folderId: string) => {
    setCollapsedFolders((prev) => {
      const next = new Set(prev);
      if (next.has(folderId)) next.delete(folderId);
      else next.add(folderId);
      saveStringSet(COLLAPSED_WS_KEY, next);
      return next;
    });
  };

  const sessionPreview = (session: AgentSessionCard) =>
    session.errorReason === 'tool_budget'
      ? '进度已保存，可以继续执行'
      : workspaceArtifacts.get(session.id)?.latestPreview;

  const q = query.trim().toLowerCase();
  const matchSession = (s: AgentSessionCard) =>
    !q ||
    [s.title, s.topic, ...s.participants.map((p) => p.name)].some((v) =>
      (v || '').toLowerCase().includes(q),
    );

  const shownRunning = runningSessions.filter(matchSession);
  const shownArchived = visibleArchivedSessions.filter(matchSession);
  const channelSessions = props.channelSessions || [];
  const shownChannels = channelSessions.filter(matchSession);

  // Merge active + recent sessions, splitting historical `桌面聊天 · ...` sessions
  // into their own collapsible drawer so workbench conversations & tasks stay clean.
  const mergedSessions = useMemo(() => {
    const map = new Map<string, AgentSessionCard>();
    if (props.scope !== 'archive') {
      for (const s of shownRunning) map.set(s.id, s);
    }
    for (const s of shownArchived) {
      if (!map.has(s.id)) map.set(s.id, s);
    }
    return Array.from(map.values());
  }, [props.scope, shownArchived, shownRunning]);

  const { workspaceSessions, legacyDesktopChats } = useMemo(() => {
    const wsList: AgentSessionCard[] = [];
    const legacyList: AgentSessionCard[] = [];
    for (const s of mergedSessions) {
      if (isLegacyDesktopChatSession(s)) legacyList.push(s);
      else wsList.push(s);
    }
    legacyList.sort((a, b) => {
      const aPin = pinnedIds.has(a.id) ? 1 : 0;
      const bPin = pinnedIds.has(b.id) ? 1 : 0;
      if (aPin !== bPin) return bPin - aPin;
      const aLive = sessionIsActive(a.status) ? 1 : 0;
      const bLive = sessionIsActive(b.status) ? 1 : 0;
      if (aLive !== bLive) return bLive - aLive;
      return (b.updated_at || '').localeCompare(a.updated_at || '');
    });
    return { workspaceSessions: wsList, legacyDesktopChats: legacyList };
  }, [mergedSessions, pinnedIds]);

  const workspaceGroups = useMemo<WorkspaceGroup[]>(() => {
    const wsById = new Map<string, WorkspaceItem>();
    const wsByPath = new Map<string, WorkspaceItem>();
    let activeWs: WorkspaceItem | undefined;
    for (const w of workspaces) {
      wsById.set(w.id, w);
      if (w.path) wsByPath.set(normalizePathKey(w.path), w);
      if (w.isActive) activeWs = w;
    }
    if (!activeWs && workspaces.length === 1) activeWs = workspaces[0];

    const taskById = new Map<string, Task>();
    for (const t of tasks) taskById.set(t.id, t);

    const groupsMap = new Map<string, WorkspaceGroup>();
    const ensureGroup = (id: string, name: string, path: string): WorkspaceGroup => {
      let existing = groupsMap.get(id);
      if (!existing) {
        existing = { id, name, path, sessions: [] };
        groupsMap.set(id, existing);
      }
      return existing;
    };

    // Seed active workspace when there are sessions or an active workspace exists
    if (activeWs && workspaceSessions.length === 0 && !q && props.scope !== 'archive') {
      ensureGroup(activeWs.id, activeWs.name, activeWs.path || '');
    }

    for (const s of workspaceSessions) {
      const rawWs = String(s.workspace_id || '').trim();
      let resolved: { id: string; name: string; path: string } | null = null;

      if (rawWs && wsById.has(rawWs)) {
        const hit = wsById.get(rawWs)!;
        resolved = { id: hit.id, name: hit.name, path: hit.path || '' };
      } else if (rawWs && taskById.has(rawWs)) {
        const task = taskById.get(rawWs)!;
        const root = String(task.workspaceRoot || '').trim();
        if (root) {
          const hit = wsByPath.get(normalizePathKey(root));
          resolved = hit
            ? { id: hit.id, name: hit.name, path: hit.path || root }
            : { id: `path:${normalizePathKey(root)}`, name: pathBasename(root), path: root };
        }
      } else if (rawWs && (rawWs.includes('/') || rawWs.includes('\\'))) {
        const hit = wsByPath.get(normalizePathKey(rawWs));
        resolved = hit
          ? { id: hit.id, name: hit.name, path: hit.path || rawWs }
          : { id: `path:${normalizePathKey(rawWs)}`, name: pathBasename(rawWs), path: rawWs };
      } else if (rawWs) {
        resolved = { id: rawWs, name: rawWs, path: '' };
      }
      if (!resolved) {
        if (activeWs && workspaces.length === 1) {
          resolved = { id: activeWs.id, name: activeWs.name, path: activeWs.path || '' };
        } else {
          resolved = { id: '__default__', name: workspaces.length > 0 ? '日常对话' : '默认空间', path: activeWs?.path || '' };
        }
      }

      ensureGroup(resolved.id, resolved.name, resolved.path).sessions.push(s);
    }

    const sortSessions = (list: AgentSessionCard[]) =>
      [...list].sort((a, b) => {
        const aPin = pinnedIds.has(a.id) ? 1 : 0;
        const bPin = pinnedIds.has(b.id) ? 1 : 0;
        if (aPin !== bPin) return bPin - aPin;
        const aLive = sessionIsActive(a.status) ? 1 : 0;
        const bLive = sessionIsActive(b.status) ? 1 : 0;
        if (aLive !== bLive) return bLive - aLive;
        return (b.updated_at || '').localeCompare(a.updated_at || '');
      });

    const orderedGroups = Array.from(groupsMap.values()).map((g) => ({
      ...g,
      sessions: sortSessions(g.sessions),
    }));

    orderedGroups.sort((a, b) => {
      if (a.id === '__default__' && b.id !== '__default__') return 1;
      if (b.id === '__default__' && a.id !== '__default__') return -1;
      if (activeWs) {
        if (a.id === activeWs.id && b.id !== activeWs.id) return -1;
        if (b.id === activeWs.id && a.id !== activeWs.id) return 1;
      }
      const aTop = a.sessions[0]?.updated_at || '';
      const bTop = b.sessions[0]?.updated_at || '';
      return bTop.localeCompare(aTop);
    });

    return orderedGroups;
  }, [workspaceSessions, pinnedIds, props.scope, q, tasks, workspaces]);

  const effectiveDesktopChatsOpen =
    desktopChatsOpen ||
    Boolean(q) ||
    legacyDesktopChats.some((s) => s.id === focusedSessionId);
  const showAllDesktopChats =
    props.scope === 'archive' || Boolean(q) || desktopChatsShowAll || archiveBulkMode;
  const displayedDesktopChats = showAllDesktopChats
    ? legacyDesktopChats
    : legacyDesktopChats.slice(0, DEFAULT_FOLDER_VISIBLE);
  const hiddenDesktopChatCount = Math.max(0, legacyDesktopChats.length - displayedDesktopChats.length);

  const orderedSelectableIds = useMemo(() => {
    const ids: string[] = [];
    for (const group of workspaceGroups) {
      if (collapsedFolders.has(group.id) && !q) continue;
      const showAll = props.scope === 'archive' || Boolean(q) || Boolean(expandedAllFolders[group.id]) || archiveBulkMode;
      const slice = showAll ? group.sessions : group.sessions.slice(0, DEFAULT_FOLDER_VISIBLE);
      for (const s of slice) {
        if (!sessionIsActive(s.status)) ids.push(s.id);
      }
    }
    if (effectiveDesktopChatsOpen) {
      for (const s of displayedDesktopChats) {
        if (!sessionIsActive(s.status)) ids.push(s.id);
      }
    }
    return ids;
  }, [
    archiveBulkMode,
    collapsedFolders,
    displayedDesktopChats,
    effectiveDesktopChatsOpen,
    expandedAllFolders,
    props.scope,
    q,
    workspaceGroups,
  ]);

  const selectedVisibleCount = useMemo(
    () => orderedSelectableIds.filter((id) => selectedArchiveIds.has(id)).length,
    [orderedSelectableIds, selectedArchiveIds],
  );
  const allVisibleSelected =
    orderedSelectableIds.length > 0 && selectedVisibleCount === orderedSelectableIds.length;
  const partiallySelected = selectedVisibleCount > 0 && !allVisibleSelected;

  useEffect(() => {
    if (selectAllCheckRef.current) {
      selectAllCheckRef.current.indeterminate = partiallySelected;
    }
  }, [partiallySelected]);

  const handleBulkRowToggle = (id: string, shiftKey: boolean) => {
    if (shiftKey && lastClickedIdRef.current && lastClickedIdRef.current !== id) {
      const a = orderedSelectableIds.indexOf(lastClickedIdRef.current);
      const b = orderedSelectableIds.indexOf(id);
      if (a !== -1 && b !== -1) {
        const [start, end] = a < b ? [a, b] : [b, a];
        const shouldSelect = !selectedArchiveIds.has(id);
        for (let i = start; i <= end; i += 1) {
          const targetId = orderedSelectableIds[i]!;
          const has = selectedArchiveIds.has(targetId);
          if (shouldSelect && !has) onToggleArchiveSelection(targetId);
          else if (!shouldSelect && has) onToggleArchiveSelection(targetId);
        }
        lastClickedIdRef.current = id;
        return;
      }
    }
    lastClickedIdRef.current = id;
    onToggleArchiveSelection(id);
  };

  const openPopoverAt = (
    event: ReactMouseEvent<HTMLElement>,
    session: AgentSessionCard,
    folderPath: string,
    channel = false,
  ) => {
    event.preventDefault();
    event.stopPropagation();
    const rect = event.currentTarget.getBoundingClientRect();
    const menuWidth = 176;
    const menuHeight = 208;
    const rawX = event.type === 'contextmenu' ? event.clientX : rect.left;
    const rawY = event.type === 'contextmenu' ? event.clientY : rect.bottom + 4;
    const x = Math.max(8, Math.min(rawX, window.innerWidth - menuWidth - 10));
    const y =
      rawY + menuHeight > window.innerHeight - 10
        ? Math.max(8, (event.type === 'contextmenu' ? event.clientY : rect.top) - menuHeight - 4)
        : rawY;
    setMenuState({ session, folderPath, x, y, channel });
  };

  const startInlineRename = (session: AgentSessionCard) => {
    setMenuState(null);
    setRenamingId(session.id);
    const raw = session.title || session.topic || '未命名会话';
    setRenameDraft(isLegacyDesktopChatSession(session) ? stripLegacyDesktopChatPrefix(raw) : raw);
  };

  const commitInlineRename = (session: AgentSessionCard) => {
    const id = session.id;
    const clean = renameDraft.trim();
    setRenamingId(null);
    if (!clean || clean === (session.title || session.topic || '').trim()) return;
    onRenameSession?.(id, clean);
  };

  const handleShareSession = async (session: AgentSessionCard) => {
    setMenuState(null);
    const title = (session.title || session.topic || '未命名会话').trim();
    const preview = sessionPreview(session);
    const text = preview ? `【${title}】\n${preview}` : title;
    try {
      await navigator.clipboard.writeText(text);
      onNotify?.('已复制会话摘要到剪贴板');
    } catch {
      onNotify?.(title);
    }
  };

  const visibleTasks = tasks.filter(
    (t) =>
      t.origin !== 'scheduler' &&
      (t.title || '').trim() !== 'B站自主逛片观察与学习总结',
  );
  const pendingTasks = visibleTasks.filter((t) => !taskIsRunning(t) && t.status !== 'done');
  const runningTasks = visibleTasks.filter((t) => taskIsRunning(t));
  const channelUnreadTotal = shownChannels.reduce((sum, s) => sum + (unreadBySession[s.id] || 0), 0);
  const effectiveChannelsOpen =
    channelsOpen || Boolean(q) || shownChannels.some((s) => s.id === focusedSessionId);
  const attentionWaiting = attentionSessions.filter(
    (s) => matchSession(s) && (sessionIsActive(s.status) || Number(s.pendingInteractionCount || 0) > 0),
  );

  const renderSessionRow = (
    s: AgentSessionCard,
    folderPath: string,
    isChannel = false,
    stripDesktopPrefix = false,
  ) => {
    const isLive = sessionIsActive(s.status);
    const isPinned = pinnedIds.has(s.id);
    const isSelected = selectedArchiveIds.has(s.id);
    const isMenuOpen = menuState?.session.id === s.id;
    const isRenaming = renamingId === s.id;
    const reasons = workspaceFacts.get(s.id)?.attentionReasons || [];
    const isWaiting = reasons.includes('pending_interaction') || s.errorReason === 'tool_budget';
    const isFailed = s.status === 'failed';
    const rawTitle = s.title || s.topic || '未命名对话';
    const displayTitle = stripDesktopPrefix ? stripLegacyDesktopChatPrefix(rawTitle) : rawTitle;
    const unread = unreadBySession[s.id] || 0;
    const relTime = !isLive && !isRenaming && !archiveBulkMode ? relativeShortTime(s.updated_at) : '';

    return (
      <div
        key={s.id}
        className={[
          'convo-row',
          'ws-session-row',
          isLive ? 'live' : '',
          isFailed ? 'failed' : '',
          isPinned ? 'is-pinned' : '',
          isMenuOpen ? 'menu-open' : '',
          isSelected && archiveBulkMode ? 'bulk-selected' : '',
          focusedSessionId === s.id && !archiveBulkMode ? 'active' : '',
        ]
          .filter(Boolean)
          .join(' ')}
        onContextMenu={(e) => openPopoverAt(e, s, folderPath, isChannel)}
      >
        {archiveBulkMode && !isChannel && (
          <input
            className="archive-check ws-row-check"
            type="checkbox"
            disabled={isLive || bulkDeleteBusy}
            checked={isSelected}
            onChange={(e) => {
              const nativeEvt = e.nativeEvent as MouseEvent;
              handleBulkRowToggle(s.id, Boolean(nativeEvt.shiftKey));
            }}
            onClick={(e) => e.stopPropagation()}
            aria-label={`选择会话：${displayTitle}`}
            title={isLive ? '运行中的会话暂不可批量删除' : '勾选会话（按住 Shift 可连选）'}
          />
        )}

        {isRenaming ? (
          <input
            className="ws-rename-input"
            value={renameDraft}
            autoFocus
            aria-label="重命名会话"
            onChange={(e) => setRenameDraft(e.target.value)}
            onClick={(e) => e.stopPropagation()}
            onBlur={() => commitInlineRename(s)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing) return;
              if (e.key === 'Enter') {
                e.preventDefault();
                commitInlineRename(s);
              } else if (e.key === 'Escape') {
                e.preventDefault();
                setRenamingId(null);
              }
            }}
          />
        ) : (
          <button
            type="button"
            className="convo-pick ws-row-pick"
            title={displayTitle}
            onClick={(e) => {
              if (archiveBulkMode && !isChannel) {
                if (!isLive && !bulkDeleteBusy) handleBulkRowToggle(s.id, e.shiftKey);
                return;
              }
              onPickSession(s.id);
            }}
          >
            {(isWaiting || isLive || isFailed) && (
              <span
                className={`ws-status-dot ${isWaiting ? 'waiting' : isLive ? 'live' : 'failed'}`}
                title={
                  isWaiting
                    ? workspaceAttentionLabel(reasons) || '等待处理'
                    : isLive
                      ? sessionStatusLabel(s.status, s.kind)
                      : '执行失败'
                }
              />
            )}
            <span className="convo-title">{compact(displayTitle, 38)}</span>
            {relTime && unread === 0 && (
              <span className="ws-row-time" aria-hidden="true">{relTime}</span>
            )}
            {unread > 0 && (
              <span className="unread-badge">{unread > 99 ? '99+' : unread}</span>
            )}
          </button>
        )}

        {!archiveBulkMode && !isRenaming && (
          <div className="ws-row-actions">
            <button
              type="button"
              className={`ws-icon-btn${isMenuOpen ? ' active' : ''}`}
              aria-label={`更多操作：${displayTitle}`}
              title="更多操作"
              onClick={(e) => openPopoverAt(e, s, folderPath, isChannel)}
            >
              <SessionIcon name="dots" size={14} />
            </button>
            {!isChannel && !isLive && onArchiveSession && (
              <button
                type="button"
                className="ws-icon-btn"
                aria-label={`归档会话：${displayTitle}`}
                title="归档会话"
                disabled={!bridgeReady || bulkDeleteBusy}
                onClick={(e) => {
                  e.stopPropagation();
                  onArchiveSession(s.id);
                }}
              >
                <SessionIcon name="archiveBox" size={13.5} />
              </button>
            )}
            {!isChannel && (
              <button
                type="button"
                className={`ws-icon-btn pin-btn${isPinned ? ' pinned' : ''}`}
                aria-label={`${isPinned ? '取消置顶' : '置顶'}：${displayTitle}`}
                title={isPinned ? '取消置顶' : '置顶'}
                onClick={(e) => {
                  e.stopPropagation();
                  togglePin(s.id);
                }}
              >
                <SessionIcon name="pin" size={13.5} filled={isPinned} />
              </button>
            )}
          </div>
        )}
      </div>
    );
  };

  const groupCount = workspaceGroups.length;

  return (
    <aside className={`session-pane${props.embedded ? ' embedded' : ''}`} aria-label="任务列表">
      {!props.embedded && props.scope !== 'archive' && (
        <div className="pane-search">
          <input
            value={query}
            onChange={(e) => onQuery(e.target.value)}
            placeholder="搜索对话与记录…"
            aria-label="搜索任务或记录"
          />
        </div>
      )}

      <div className="pane-scroll">
        {props.scope !== 'archive' && attentionWaiting.length > 0 && (
          <div className="pane-group ws-attention-group">
            <div className="pane-group-head">待你确认 · {attentionWaiting.length}</div>
            {attentionWaiting.map((session) => (
              <div
                key={`attn-${session.id}`}
                className={`convo-row ws-session-row waiting ${focusedSessionId === session.id ? 'active' : ''}`.trim()}
              >
                <button
                  type="button"
                  className="convo-pick ws-row-pick"
                  onClick={() => onPickSession(session.id)}
                >
                  <span className="ws-status-dot waiting" />
                  <span className="convo-title">{compact(session.title || session.topic, 34)}</span>
                </button>
              </div>
            ))}
          </div>
        )}

        {/* ── 空间 / 文件夹分组会话树（对标截图与 DSH ui-workspace） ── */}
        <div className="pane-group ws-tree-group">
          <div className="ws-space-head">
            <button
              type="button"
              className="ws-space-toggle"
              aria-expanded={spaceOpen}
              onClick={() => (props.scope === 'archive' ? onToggleArchive() : setSpaceOpen((v) => !v))}
            >
              <span>
                {props.scope === 'archive'
                  ? `全部记录 (${filteredTotal !== archivedTotal ? `${filteredTotal}/${archivedTotal}` : archivedTotal})`
                  : `空间 (${groupCount})`}
              </span>
              <span className="ws-chevron" aria-hidden="true">
                <SessionIcon
                  name={(props.scope === 'archive' ? archiveOpen : spaceOpen) ? 'chevronDown' : 'chevronRight'}
                  size={13}
                />
              </span>
            </button>

            <div className="ws-space-actions">
              {props.scope === 'archive' && (
                <button
                  type="button"
                  className={`ws-head-icon-btn${showArchiveDrawer ? ' active' : ''}`}
                  onClick={() => setFilterDrawerOpen((open) => !open)}
                  title="按状态或类型筛选"
                  aria-label="按状态或类型筛选"
                >
                  <SessionIcon name="filter" size={13.5} />
                </button>
              )}
              {(props.onStartBulkMode || archiveBulkMode) && mergedSessions.length > 0 && (
                <button
                  type="button"
                  className={`ws-head-icon-btn${archiveBulkMode ? ' active' : ''}`}
                  onClick={() => (archiveBulkMode ? onExitBulkDelete() : props.onStartBulkMode?.())}
                  title={archiveBulkMode ? '退出批量操作' : '批量操作'}
                  aria-label={archiveBulkMode ? '退出批量操作' : '批量操作'}
                >
                  <SessionIcon name="batch" size={14} />
                </button>
              )}
              {props.scope === 'archive' && (
                <button
                  type="button"
                  className="ws-head-icon-btn"
                  onClick={onRefreshArchive}
                  disabled={archiveLoading || !bridgeReady}
                  title="刷新记录"
                  aria-label="刷新记录"
                >
                  <SessionIcon name="refresh" size={13.5} />
                </button>
              )}
            </div>
          </div>

          {props.scope === 'archive' && archiveOpen && showArchiveDrawer && (
            <div className="archive-tools">
              <div className="archive-filter-row">
                <select
                  value={archiveStatus}
                  onChange={(e) => onArchiveStatus(e.target.value)}
                  aria-label="按会话状态筛选"
                >
                  <option value="all">全部状态</option>
                  <option value="completed">已完成</option>
                  <option value="failed">失败</option>
                  <option value="cancelled">已取消</option>
                  <option value="interrupted">已中断</option>
                </select>
                <select
                  value={archiveKind}
                  onChange={(e) => onArchiveKind(e.target.value)}
                  aria-label="按会话类型筛选"
                >
                  <option value="all">全部类型</option>
                  <option value="chat">日常对话</option>
                  <option value="task">任务</option>
                  <option value="collaboration">协作记录</option>
                </select>
                {hasActiveArchiveFilter && (
                  <button
                    type="button"
                    className="archive-chip-btn"
                    onClick={() => {
                      onArchiveStatus('all');
                      onArchiveKind('all');
                    }}
                  >
                    重置
                  </button>
                )}
              </div>
              {props.onSearchConversations && (
                <button
                  type="button"
                  className="archive-memory-link"
                  onClick={props.onSearchConversations}
                >
                  去记忆库全文检索过往对话 →
                </button>
              )}
            </div>
          )}

          {(props.scope === 'archive' ? archiveOpen || true : spaceOpen) && (
            <div className="ws-folder-list">
              {workspaceGroups.map((group) => {
                const folderOpen = Boolean(q) || !collapsedFolders.has(group.id);
                const showAll =
                  props.scope === 'archive' ||
                  Boolean(q) ||
                  Boolean(expandedAllFolders[group.id]) ||
                  archiveBulkMode;
                const displayed = showAll
                  ? group.sessions
                  : group.sessions.slice(0, DEFAULT_FOLDER_VISIBLE);
                const hiddenCount = Math.max(0, group.sessions.length - displayed.length);

                return (
                  <div key={group.id} className="ws-folder-section">
                    <button
                      type="button"
                      className={`ws-folder-row${folderOpen ? ' open' : ''}`}
                      aria-expanded={folderOpen}
                      title={group.path || group.name}
                      onClick={() => toggleFolder(group.id)}
                    >
                      <span className="ws-folder-icon">
                        <SessionIcon name="folder" size={15} />
                      </span>
                      <span className="ws-folder-name">{group.name}</span>
                      <span className="ws-folder-chevron" aria-hidden="true">
                        <SessionIcon name={folderOpen ? 'chevronDown' : 'chevronRight'} size={13} />
                      </span>
                    </button>

                    {folderOpen && (
                      <div className="ws-folder-children">
                        {displayed.map((s) => renderSessionRow(s, group.path, false))}
                        {hiddenCount > 0 && (
                          <button
                            type="button"
                            className="ws-folder-more"
                            onClick={() =>
                              setExpandedAllFolders((prev) => ({ ...prev, [group.id]: true }))
                            }
                          >
                            展开其余 {hiddenCount} 条会话
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}

              {workspaceSessions.length === 0 && (
                <div className="empty-copy compact-empty">
                  {archiveLoading
                    ? '正在读取会话…'
                    : q
                      ? '没有匹配的工作台对话。'
                      : legacyDesktopChats.length > 0
                        ? '暂无工作台对话，点击上方「新对话」开始；历史记录在下方「桌面聊天」。'
                        : archivedTotal > 0
                          ? '没有符合筛选条件的记录。'
                          : '暂无历史会话，点击上方「新对话」开始。'}
                </div>
              )}
            </div>
          )}
        </div>

        {/* ── 历史桌面聊天：单独折叠收纳，不混入工作台空间 ── */}
        {legacyDesktopChats.length > 0 && (
          <div className="pane-group channel-group desktop-chat-group">
            <button
              type="button"
              className={`archive-toggle channel-toggle ${effectiveDesktopChatsOpen ? 'open' : ''}`.trim()}
              aria-expanded={effectiveDesktopChatsOpen}
              onClick={() => setDesktopChatsOpen((open) => !open)}
            >
              <span>桌面聊天 · {legacyDesktopChats.length}</span>
              <span className="archive-count">
                <span className="archive-chevron" aria-hidden="true">
                  {effectiveDesktopChatsOpen ? '▾' : '▸'}
                </span>
              </span>
            </button>
            <div className="channel-drawer-body" hidden={!effectiveDesktopChatsOpen}>
              {displayedDesktopChats.map((s) => renderSessionRow(s, '', false, true))}
              {hiddenDesktopChatCount > 0 && (
                <button
                  type="button"
                  className="ws-folder-more"
                  onClick={() => setDesktopChatsShowAll(true)}
                >
                  展开其余 {hiddenDesktopChatCount} 条会话
                </button>
              )}
            </div>
          </div>
        )}

        {/* ── 外部渠道（QQ）：默认折叠收纳 ── */}
        {shownChannels.length > 0 && (
          <div className="pane-group channel-group">
            <button
              type="button"
              className={`archive-toggle channel-toggle ${effectiveChannelsOpen ? 'open' : ''}`.trim()}
              aria-expanded={effectiveChannelsOpen}
              onClick={() => setChannelsOpen((open) => !open)}
            >
              <span>
                {channelGroupLabel(channelSessions)} · {shownChannels.length}
              </span>
              <span className="archive-count">
                {channelUnreadTotal > 0 && (
                  <span className="unread-badge">
                    {channelUnreadTotal > 99 ? '99+' : channelUnreadTotal}
                  </span>
                )}
                <span className="archive-chevron" aria-hidden="true">
                  {effectiveChannelsOpen ? '▾' : '▸'}
                </span>
              </span>
            </button>
            <div className="channel-drawer-body" hidden={!effectiveChannelsOpen}>
              {shownChannels.map((s) => renderSessionRow(s, '', true))}
            </div>
          </div>
        )}

        {/* ── 待审方案与委托 ── */}
        {props.scope !== 'archive' && (pendingTasks.length > 0 || runningTasks.length > 0) && (
          <div className="pane-group">
            <div className="pane-group-head">待审方案与委托</div>
            {[...runningTasks, ...pendingTasks].map((task) => {
              const running = taskIsRunning(task);
              return (
                <div key={task.id} className="task-row">
                  <span className="convo-main">
                    <span className="convo-title">{compact(task.title || '未命名委托', 18)}</span>
                    <span className="convo-sub">
                      {task.planReview
                        ? planStatusLabel(task.planReview.status)
                        : task.assistantName || assistantName}
                    </span>
                  </span>
                  <button
                    type="button"
                    className={`row-action ${running ? '' : 'primary'}`.trim()}
                    disabled={!bridgeReady}
                    onClick={() => (running ? onStopTask(task.id) : onStartTask(task.id))}
                  >
                    {running ? '停止' : task.planReview ? '查看计划' : '开始'}
                  </button>
                  <button
                    type="button"
                    className="row-action"
                    disabled={!bridgeReady || running}
                    title={running ? '先停止再删除' : '删除这个委托'}
                    onClick={() => onRemoveTask(task.id)}
                  >
                    ✕
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* ── 圆角悬浮菜单卡片（··· 或右键弹出，完全对标截图） ── */}
      {menuState && (
        <div
          className="ws-popover-menu"
          role="menu"
          style={{ left: menuState.x, top: menuState.y }}
          onClick={(event) => event.stopPropagation()}
        >
          {!menuState.channel && (
            <button
              type="button"
              role="menuitem"
              disabled={!bridgeReady || bulkDeleteBusy || sessionIsActive(menuState.session.status)}
              onClick={() => {
                const targetId = menuState.session.id;
                setMenuState(null);
                onEnterBulkDelete(targetId);
              }}
            >
              <SessionIcon name="batch" size={15} />
              <span>批量操作</span>
            </button>
          )}
          {menuState.folderPath && onOpenFolder && (
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                const folder = menuState.folderPath;
                setMenuState(null);
                onOpenFolder(folder);
              }}
            >
              <SessionIcon name="folder" size={15} />
              <span>打开文件夹</span>
            </button>
          )}
          {onRenameSession && (
            <button
              type="button"
              role="menuitem"
              disabled={!bridgeReady}
              onClick={() => startInlineRename(menuState.session)}
            >
              <SessionIcon name="edit" size={15} />
              <span>重命名</span>
            </button>
          )}
          <button
            type="button"
            role="menuitem"
            onClick={() => void handleShareSession(menuState.session)}
          >
            <SessionIcon name="share" size={15} />
            <span>分享任务</span>
          </button>
          <div className="ws-popover-divider" />
          <button
            type="button"
            role="menuitem"
            className="danger"
            disabled={!bridgeReady || bulkDeleteBusy}
            onClick={() => {
              const targetId = menuState.session.id;
              setMenuState(null);
              onDeleteSession(targetId);
            }}
          >
            <SessionIcon name="trash" size={15} />
            <span>删除任务</span>
          </button>
        </div>
      )}

      {/* ── 底部固定批量操作栏（全选 + 归档 + 删除） ── */}
      {archiveBulkMode ? (
        <div className="ws-bulk-dock" role="toolbar" aria-label="批量管理会话">
          <label className="ws-bulk-select-all">
            <input
              ref={selectAllCheckRef}
              type="checkbox"
              checked={allVisibleSelected}
              disabled={!orderedSelectableIds.length || bulkDeleteBusy}
              onChange={() => onSelectAllArchived(orderedSelectableIds)}
            />
            <span>全选</span>
            <small>{selectedArchiveIds.size}</small>
          </label>
          <div className="ws-bulk-actions">
            {onArchiveSelected && (
              <button
                type="button"
                className="ws-bulk-btn"
                disabled={!selectedArchiveIds.size || bulkDeleteBusy || !bridgeReady}
                onClick={onArchiveSelected}
                title="归档所选会话"
              >
                归档
              </button>
            )}
            <button
              type="button"
              className="ws-bulk-btn danger"
              disabled={!selectedArchiveIds.size || bulkDeleteBusy || !bridgeReady}
              onClick={onDeleteSelected}
            >
              <SessionIcon name="trash" size={13.5} />
              <span>{bulkDeleteBusy ? '删除中…' : `删除${selectedArchiveIds.size ? ` (${selectedArchiveIds.size})` : ''}`}</span>
            </button>
            <button
              type="button"
              className="ws-bulk-btn ghost"
              disabled={bulkDeleteBusy}
              onClick={onExitBulkDelete}
            >
              取消
            </button>
          </div>
        </div>
      ) : (
        !props.embedded && (
          <div className="pane-footer">
            <button className="composer-launch" onClick={onOpenComposer} disabled={!bridgeReady}>
              ＋ 新对话
            </button>
          </div>
        )
      )}
    </aside>
  );
});
