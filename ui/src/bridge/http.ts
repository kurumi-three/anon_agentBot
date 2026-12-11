import type { TurnChangeResult } from '../types';
import { downloadDiagnostics, type TurnDiagnostics } from '../lib/diagnostics';
import type {
  AgentEvent,
  ArtifactCheck,
  ArtifactContent,
  ArtifactPage,
  BalancesReply,
  CompactSessionReply,
  ConfirmedTaskResponse,
  DashboardStatsReply,
  DiscussionControlResponse,
  FilePolicyReply,
  InteractionResponse,
  ReworkRequest,
  ReworkResponse,
  SessionCancelResponse,
  SessionInputResponse,
  Snapshot,
  ToolExecution,
  ToolExecutionPage,
  UsageStatsReply,
  WorkspaceInfo,
  WorkspaceParentReply,
  ScheduledJobsReply,
  RunScheduledJobReply,
  CompanionLifeReply,
  CompanionActionReply,
  CompanionStoryboardReply,
} from '../types';
import type { ReasoningReply } from '../lib/reasoning';
import { parseSessionDetail, parseSnapshot } from './parse';
import type {
  ChatModelsReply,
  MessageImageReply,
  SessionDeleteResult,
  SettingsReply,
  SlashCommandsReply,
  WorkspaceFilesReply,
  TaskBridgeClient,
  UploadImageReply,
} from './types';

export const WEB_TOKEN_STORAGE_KEY = 'personai-admin-token';

type ElectronDesktopBridge = {
  isElectron?: boolean;
  pickDirectory?: (options?: { title?: string; defaultPath?: string }) => Promise<string | null>;
  openPath?: (targetPath: string) => Promise<{ ok: boolean; error?: string }>;
  togglePet?: () => Promise<boolean>;
};

function electronDesktop(): ElectronDesktopBridge | null {
  if (typeof window === 'undefined') return null;
  const bridge = (window as Window & { personaiDesktop?: ElectronDesktopBridge }).personaiDesktop;
  return bridge && bridge.isElectron ? bridge : null;
}

const STREAM_ONLY_EVENTS = new Set([
  'agent.tool.updated',
  'agent.tool.output',
  'agent.job.updated',
  'agent.artifact.updated',
  'agent.thought.updated',
  'agent.widget.updated',
]);

export function isHttpBrowserSurface(): boolean {
  if (typeof window === 'undefined' || !window.location) return false;
  return window.location.protocol === 'http:' || window.location.protocol === 'https:';
}

export function normalizeWebTokenInput(raw: string): string {
  let text = (raw || '').trim();
  if (!text) return '';
  const hashIdx = text.indexOf('#token=');
  if (hashIdx >= 0) {
    try {
      text = decodeURIComponent(text.slice(hashIdx + 7));
    } catch {
      text = text.slice(hashIdx + 7);
    }
  } else if (/^bearer\s+/i.test(text)) {
    text = text.replace(/^bearer\s+/i, '');
  }
  // Remove accidental line wraps / spaces when copying 64-char tokens from SSH terminals.
  return text.replace(/\s+/g, '');
}

export function consumeInitialWebToken(): string {
  if (!isHttpBrowserSurface()) return '';
  try {
    const hash = window.location.hash || '';
    if (hash.startsWith('#token=')) {
      const token = normalizeWebTokenInput(hash);
      window.history.replaceState({}, '', window.location.pathname + window.location.search);
      if (token) {
        saveWebToken(token);
        return token;
      }
    }
    const stored =
      window.sessionStorage.getItem(WEB_TOKEN_STORAGE_KEY) ||
      window.localStorage.getItem(WEB_TOKEN_STORAGE_KEY) ||
      '';
    const cleaned = normalizeWebTokenInput(stored);
    if (cleaned) window.sessionStorage.setItem(WEB_TOKEN_STORAGE_KEY, cleaned);
    return cleaned;
  } catch {
    return '';
  }
}

export function saveWebToken(token: string): void {
  const cleaned = normalizeWebTokenInput(token);
  for (const store of [
    () => window.sessionStorage,
    () => window.localStorage,
  ]) {
    try {
      if (cleaned) store().setItem(WEB_TOKEN_STORAGE_KEY, cleaned);
      else store().removeItem(WEB_TOKEN_STORAGE_KEY);
    } catch {
      // Ignore storage quota / private mode failures.
    }
  }
}

export async function probeWebBackend(): Promise<boolean> {
  if (!isHttpBrowserSurface() || typeof fetch !== 'function') return false;
  try {
    const res = await fetch('/api/v1/health', { cache: 'no-store', credentials: 'omit' });
    if (!res.ok) return false;
    const body = (await res.json().catch(() => null)) as { ok?: boolean } | null;
    return Boolean(body?.ok);
  } catch {
    return false;
  }
}

export async function verifyWebToken(token: string): Promise<{ ok: boolean; error?: string }> {
  const trimmed = normalizeWebTokenInput(token);
  if (!trimmed) return { ok: false, error: '请输入访问令牌' };
  try {
    const res = await fetch('/api/v1/me', {
      cache: 'no-store',
      credentials: 'omit',
      headers: { Authorization: `Bearer ${trimmed}` },
    });
    if (res.status === 401) return { ok: false, error: '访问令牌无效或已过期' };
    if (!res.ok) return { ok: false, error: `验证失败（HTTP ${res.status}）` };
    return { ok: true };
  } catch {
    return { ok: false, error: '无法连接后端服务，请确认 personai serve 正在运行' };
  }
}

function normalizeSnapshotEnvelope<T extends { snapshot?: unknown }>(raw: T): T {
  if (raw && typeof raw === 'object' && 'snapshot' in raw) {
    return {
      ...raw,
      snapshot: parseSnapshot(JSON.stringify(raw.snapshot ?? {})),
    };
  }
  return raw;
}

export function createHttpBridge(
  token: string,
  options: { onUnauthorized?: () => void } = {},
): TaskBridgeClient {
  const snapshotListeners = new Set<(snapshot: Snapshot) => void>();
  const eventListeners = new Set<(event: AgentEvent) => void>();
  const modelListeners = new Set<(reply: ChatModelsReply) => void>();

  let ws: WebSocket | null = null;
  let reconnectTimer: number | null = null;
  let snapshotDebounceTimer: number | null = null;
  let reconnectAttempt = 0;
  let connecting = false;
  let connectionGeneration = 0;
  let unauthorized = false;
  let snapshotRevision = 0;
  let snapshotInFlight = false;

  const headers = (json = true): Record<string, string> => ({
    Authorization: `Bearer ${token}`,
    ...(json ? { 'Content-Type': 'application/json' } : {}),
  });

  const handleUnauthorized = () => {
    if (unauthorized) return;
    unauthorized = true;
    stopSocket();
    saveWebToken('');
    window.dispatchEvent(new CustomEvent('personai:web-unauthorized'));
    options.onUnauthorized?.();
  };

  async function rpc<T>(method: string, params: Record<string, unknown> = {}, fallback?: T): Promise<T> {
    try {
      const response = await fetch('/api/v1/workbench/rpc', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: headers(true),
        body: JSON.stringify({ method, params }),
      });
      if (response.status === 401) {
        handleUnauthorized();
        if (fallback !== undefined) return fallback;
        throw new Error('访问令牌已失效，请重新验证');
      }
      const payload = (await response.json().catch(() => null)) as
        | { ok?: boolean; data?: T; error?: { message?: string } }
        | null;
      if (!response.ok || !payload?.ok) {
        if (fallback !== undefined) return fallback;
        throw new Error(payload?.error?.message || `请求失败（${response.status}）`);
      }
      return payload.data as T;
    } catch (err) {
      if (fallback !== undefined) return fallback;
      throw err;
    }
  }

  const fetchSnapshot = async (): Promise<Snapshot> => {
    const raw = await rpc<unknown>('snapshot');
    return parseSnapshot(JSON.stringify(raw ?? {}));
  };

  const scheduleSnapshotRefresh = (delay = 150) => {
    snapshotRevision += 1;
    if (unauthorized || !snapshotListeners.size || snapshotDebounceTimer !== null || snapshotInFlight) return;
    snapshotDebounceTimer = window.setTimeout(async () => {
      snapshotDebounceTimer = null;
      if (unauthorized || !snapshotListeners.size) return;
      const revision = snapshotRevision;
      const generation = connectionGeneration;
      snapshotInFlight = true;
      let failed = false;
      try {
        const next = await fetchSnapshot();
        if (!unauthorized && generation === connectionGeneration && revision === snapshotRevision) {
          snapshotListeners.forEach(fn => fn(next));
        }
      } catch {
        failed = true;
      } finally {
        snapshotInFlight = false;
        if (failed || revision !== snapshotRevision) scheduleSnapshotRefresh(failed ? 1000 : 150);
      }
    }, delay);
  };

  const refreshModels = async () => {
    if (!modelListeners.size) return;
    const generation = connectionGeneration;
    const reply = await rpc<ChatModelsReply>('chatModels', {}, { ok: false });
    if (!unauthorized && generation === connectionGeneration) modelListeners.forEach(fn => fn(reply));
  };

  const hasLiveSubscribers = () =>
    snapshotListeners.size > 0 || eventListeners.size > 0 || modelListeners.size > 0;

  const stopSocket = () => {
    connectionGeneration += 1;
    connecting = false;
    snapshotRevision += 1;
    if (snapshotDebounceTimer !== null) {
      window.clearTimeout(snapshotDebounceTimer);
      snapshotDebounceTimer = null;
    }
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (ws) {
      const current = ws;
      ws = null;
      try {
        current.close();
      } catch {
        // Ignore close errors.
      }
    }
  };

  const scheduleReconnect = () => {
    if (unauthorized || !hasLiveSubscribers() || reconnectTimer !== null || typeof window === 'undefined') return;
    const delay = Math.min(5000, 800 * Math.pow(1.8, reconnectAttempt));
    reconnectAttempt += 1;
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null;
      void ensureSocket();
    }, delay);
  };

  const handleServerEvent = (rawEvent: Record<string, unknown>) => {
    const eventType = String(rawEvent.type || '');
    const payload = (rawEvent.payload && typeof rawEvent.payload === 'object'
      ? rawEvent.payload
      : {}) as Record<string, unknown>;

    if (eventType === 'admin.settings_changed') {
      if (payload.section === 'models') void refreshModels();
      scheduleSnapshotRefresh();
      return;
    }
    if (eventType === 'knowledge.updated' || eventType.startsWith('task.')) {
      scheduleSnapshotRefresh();
      return;
    }

    eventListeners.forEach(fn => fn(rawEvent as unknown as AgentEvent));

    if (STREAM_ONLY_EVENTS.has(eventType)) return;
    if (eventType === 'agent.runtime.interaction') {
      const interaction = (payload.interaction && typeof payload.interaction === 'object'
        ? payload.interaction
        : {}) as Record<string, unknown>;
      if (interaction.type === 'tool_call' || interaction.type === 'model_fallback') return;
    }
    if (!eventType.startsWith('agent.runtime.') || eventType === 'agent.runtime.interaction') {
      scheduleSnapshotRefresh();
    }
  };

  const resynchronize = () => {
    scheduleSnapshotRefresh();
    void refreshModels();
    const event: AgentEvent = { id: `resync-${connectionGeneration}-${snapshotRevision}`,
      type: 'bridge.resync', source: 'http_bridge', timestamp: new Date().toISOString(), payload: {} };
    eventListeners.forEach(fn => fn(event));
  };

  const ensureSocket = async () => {
    if (unauthorized || !hasLiveSubscribers() || ws || connecting || typeof WebSocket === 'undefined') return;
    connecting = true;
    const generation = connectionGeneration;
    try {
      const res = await fetch('/api/v1/auth/ws-ticket', {
        method: 'POST',
        cache: 'no-store',
        credentials: 'omit',
        headers: headers(false),
      });
      if (generation !== connectionGeneration || unauthorized) return;
      if (res.status === 401) {
        connecting = false;
        handleUnauthorized();
        return;
      }
      const body = (await res.json().catch(() => null)) as
        | { ok?: boolean; data?: { ticket?: string } }
        | null;
      if (generation !== connectionGeneration || unauthorized) return;
      const ticket = body?.data?.ticket;
      if (!res.ok || !ticket) {
        connecting = false;
        scheduleReconnect();
        return;
      }
      if (!hasLiveSubscribers()) {
        connecting = false;
        return;
      }
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const socket = new WebSocket(
        `${proto}//${window.location.host}/api/v1/events?ticket=${encodeURIComponent(ticket)}`,
      );
      ws = socket;
      connecting = false;

      socket.onopen = () => {
        if (ws !== socket || unauthorized) return;
        reconnectAttempt = 0;
        resynchronize();
      };
      socket.onmessage = message => {
        if (ws !== socket || unauthorized) return;
        try {
          const parsed = JSON.parse(String(message.data || '{}')) as {
            type?: string;
            data?: Record<string, unknown>;
          };
          if (parsed.type === 'event' && parsed.data) {
            handleServerEvent(parsed.data);
          } else if (parsed.type === 'resync_required') {
            resynchronize();
          }
        } catch {
          // Ignore malformed frames.
        }
      };
      socket.onclose = () => {
        if (ws !== socket) return;
        ws = null;
        connectionGeneration += 1;
        snapshotRevision += 1;
        if (hasLiveSubscribers()) scheduleReconnect();
      };
      socket.onerror = () => {
        try {
          socket.close();
        } catch {
          // Ignore close errors.
        }
      };
    } catch {
      if (generation !== connectionGeneration || unauthorized) return;
      connecting = false;
      scheduleReconnect();
    }
  };

  const maybeCloseSocket = () => {
    if (!hasLiveSubscribers()) stopSocket();
  };

  const emptyEnvelope = <T>(result: T) => ({ result, snapshot: parseSnapshot('{}') });

  const client: TaskBridgeClient = {
    native: true,
    chatModels: () => rpc<ChatModelsReply>('chatModels', {}, { ok: false, error: '无法读取模型配置。' }),
    sessionReasoning: sessionId => rpc<ReasoningReply>('sessionReasoning', { sessionId }, { ok: false, error: '读取思考设置失败' }),
    setSessionReasoning: (sessionId, effort, revision) => rpc<ReasoningReply>('setSessionReasoning', { sessionId, effort, revision }, { ok: false, error: '保存思考设置失败' }),
    selectChatModel: (providerId, revision) =>
      rpc<ChatModelsReply>('selectChatModel', { providerId, revision }, { ok: false, error: '切换模型失败。' }),
    subscribeChatModels: listener => {
      modelListeners.add(listener);
      void ensureSocket();
      return () => {
        modelListeners.delete(listener);
        maybeCloseSocket();
      };
    },
    openSettings: async (page, signal) => {
      if (signal?.aborted) return { ok: false, reason: 'cancelled' };
      return rpc<SettingsReply>('openSettings', { page }, { ok: false, reason: '无法打开设置。' });
    },
    subscribeWorkspaceNavigation: () => () => undefined,
    subscribe: listener => {
      snapshotListeners.add(listener);
      void ensureSocket();
      return () => {
        snapshotListeners.delete(listener);
        maybeCloseSocket();
      };
    },
    subscribeAgentEvents: listener => {
      eventListeners.add(listener);
      void ensureSocket();
      return () => {
        eventListeners.delete(listener);
        maybeCloseSocket();
      };
    },
    snapshot: fetchSnapshot,
    sessionDetail: async sessionId => {
      const raw = await rpc<unknown>('sessionDetail', { sessionId });
      return raw ? parseSessionDetail(JSON.stringify(raw)) : null;
    },
    stopCommandJob: (sessionId, jobId) => rpc<boolean>('stopCommandJob', { sessionId, jobId }, false),
    turnFileChanges: (sessionId, turnId, fileId = 0) =>
      rpc<TurnChangeResult>('turnFileChanges', { sessionId, turnId, fileId }, { ok: false }),
    undoTurnFiles: (sessionId, turnId) =>
      rpc<TurnChangeResult>('undoTurnFiles', { sessionId, turnId }, { ok: false }),
    turnDiagnostics: (sessionId, turnId) =>
      rpc<TurnDiagnostics | null>('turnDiagnostics', { sessionId, turnId }, null),
    exportTurnDiagnostics: async (sessionId, turnId) => {
      const data = await rpc<TurnDiagnostics | null>('turnDiagnostics', { sessionId, turnId }, null);
      return data ? downloadDiagnostics(data) : { ok: false, error: '诊断读取失败，请重试' };
    },
    toolExecutions: (sessionId, before = 0, limit = 100) =>
      rpc<ToolExecutionPage | null>('toolExecutions', { sessionId, before, limit }, null),
    artifacts: (sessionId, before = 0, limit = 50) =>
      rpc<ArtifactPage | null>('artifacts', { sessionId, before, limit }, null),
    artifactEvidence: (sessionId, artifactId) =>
      rpc<ToolExecution | null>('artifactEvidence', { sessionId, artifactId }, null),
    verifyArtifact: (sessionId, artifactId) =>
      rpc<ArtifactCheck>('verifyArtifact', { sessionId, artifactId }, { ok: false, reason: 'check_failed' }),
    artifactContent: (sessionId, artifactId) =>
      rpc<ArtifactContent>('artifactContent', { sessionId, artifactId }, { ok: false, reason: 'check_failed' }),
    openArtifact: (sessionId, artifactId, mode) =>
      rpc<ArtifactCheck>('openArtifact', { sessionId, artifactId, mode }, { ok: false, reason: 'open_failed' }),
    sessionUpdates: (sessionId, afterVersion, limit = 100) =>
      rpc('sessionUpdates', { sessionId, afterVersion, limit }, null),
    listSessions: (status = '', kind = '', includeChildren = false, limit = 50) =>
      rpc('listSessions', { status, kind, includeChildren, limit }, []),
    cancelSession: async sessionId =>
      normalizeSnapshotEnvelope(
        await rpc<SessionCancelResponse>(
          'cancelSession',
          { sessionId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    retrySession: async (sessionId, turnId, clientSubmitId) =>
      normalizeSnapshotEnvelope(
        await rpc<SessionInputResponse>(
          'retrySession',
          { sessionId, turnId, clientSubmitId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    continueSession: async (sessionId, content, clientSubmitId) =>
      normalizeSnapshotEnvelope(
        await rpc<SessionInputResponse>(
          'continueSession',
          { sessionId, content, clientSubmitId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    continueSessionWithAttachments: async (
      sessionId,
      content,
      clientSubmitId,
      attachments,
      delivery = 'queue',
    ) =>
      normalizeSnapshotEnvelope(
        await rpc<SessionInputResponse>(
          'continueSession',
          { sessionId, content, clientSubmitId, attachments: attachments || [], delivery },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    updateQueuedInstruction: async (sessionId, commandId, action, content = '') =>
      normalizeSnapshotEnvelope(
        await rpc<DiscussionControlResponse>(
          'updateQueuedInstruction',
          { sessionId, commandId, action, content },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId, commandId }),
        ),
      ),
    respondInteraction: async (sessionId, interactionId, decision, content, clientSubmitId) =>
      normalizeSnapshotEnvelope(
        await rpc<InteractionResponse>(
          'respondInteraction',
          { sessionId, interactionId, decision, content, clientSubmitId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId, interactionId }),
        ),
      ),
    appendDiscussionInstruction: async (sessionId, content, target, clientSubmitId) =>
      normalizeSnapshotEnvelope(
        await rpc<DiscussionControlResponse>(
          'appendDiscussionInstruction',
          { sessionId, content, target, clientSubmitId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    pauseDiscussion: async (sessionId, clientSubmitId) =>
      normalizeSnapshotEnvelope(
        await rpc<DiscussionControlResponse>(
          'pauseDiscussion',
          { sessionId, clientSubmitId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    resumeDiscussion: async (sessionId, clientSubmitId) =>
      normalizeSnapshotEnvelope(
        await rpc<DiscussionControlResponse>(
          'resumeDiscussion',
          { sessionId, clientSubmitId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    retryDiscussionAgent: async (sessionId, agentId, clientSubmitId) =>
      normalizeSnapshotEnvelope(
        await rpc<DiscussionControlResponse>(
          'retryDiscussionAgent',
          { sessionId, agentId, clientSubmitId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    reconvergeDiscussion: async (sessionId, clientSubmitId) =>
      normalizeSnapshotEnvelope(
        await rpc<DiscussionControlResponse>(
          'reconvergeDiscussion',
          { sessionId, clientSubmitId },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    createTask: async (title, desc) => {
      const raw = await rpc<unknown>('createTask', { title, desc }, {});
      return parseSnapshot(JSON.stringify(raw ?? {}));
    },
    sendChat: text => client.startChat(text, '', 'read-only'),
    slashCommands: name =>
      rpc<SlashCommandsReply>('slashCommands', { name }, { kind: 'error', error: '无法读取命令模板。' }),
    workspaceFiles: (root, query) =>
      rpc<WorkspaceFilesReply>('workspaceFiles', { root, query, limit: 30 }, { ok: false, files: [] }),
    compactSession: (sessionId, focus = '') =>
      rpc<CompactSessionReply>('compactSession', { sessionId, focus }, { ok: false, error: '上下文压缩失败。' }),
    setDefaultPermissionPreset: preset =>
      rpc<WorkspaceInfo>('setDefaultPermissionPreset', { preset }, { ok: false, error: '保存默认权限失败' }),
    workspaceInfo: () => rpc<WorkspaceInfo>('workspaceInfo', {}, { ok: false, error: '读取工作区失败' }),
    chooseWorkspace: async () => {
      const info = await client.workspaceInfo();
      const desktop = electronDesktop();
      if (desktop?.pickDirectory) {
        const picked = await desktop.pickDirectory({
          title: '选择工作空间目录',
          defaultPath: info.root || info.defaultParent || '',
        });
        if (!picked || !picked.trim()) return { ok: false, cancelled: true };
        return client.selectWorkspace(picked.trim());
      }
      const typed = typeof window !== 'undefined' && typeof window.prompt === 'function'
        ? window.prompt('输入服务器上的工作空间目录路径：', info.root || '')
        : null;
      if (!typed || !typed.trim()) return { ok: false, cancelled: true };
      return client.selectWorkspace(typed.trim());
    },
    selectWorkspace: path =>
      rpc<WorkspaceInfo>('selectWorkspace', { path }, { ok: false, error: '切换工作空间失败' }),
    createWorkspace: (name, parentDir = '') =>
      rpc<WorkspaceInfo>('createWorkspace', { name, parentDir }, { ok: false, error: '新建工作空间失败' }),
    pickWorkspaceParent: async () => {
      const info = await client.workspaceInfo();
      const desktop = electronDesktop();
      if (desktop?.pickDirectory) {
        const picked = await desktop.pickDirectory({
          title: '选择新建工作空间的父目录',
          defaultPath: info.defaultParent || info.root || '',
        });
        if (!picked || !picked.trim()) return { ok: false, cancelled: true };
        return { ok: true, path: picked.trim() };
      }
      const typed = typeof window !== 'undefined' && typeof window.prompt === 'function'
        ? window.prompt('输入新建工作空间的存放父目录：', info.defaultParent || info.root || '')
        : null;
      if (!typed || !typed.trim()) return { ok: false, cancelled: true };
      return { ok: true, path: typed.trim() };
    },
    startChat: async (text, root, preset, attachments, reasoningEffort = 'default') =>
      normalizeSnapshotEnvelope(
        await rpc<ConfirmedTaskResponse>(
          'startChat',
          { text, root, preset, attachments: attachments || [], reasoningEffort },
          emptyEnvelope({ ok: false, error: '发送失败' }),
        ),
      ),
    uploadImage: async dataUrl => {
      try {
        const res = await fetch('/api/v1/workbench/upload-image', {
          method: 'POST',
          cache: 'no-store',
          credentials: 'omit',
          headers: headers(true),
          body: JSON.stringify({ dataUrl }),
        });
        if (res.status === 401) {
          handleUnauthorized();
          return { ok: false, error: '访问令牌已失效，请重新登录' };
        }
        const body = (await res.json().catch(() => null)) as
          | { ok?: boolean; data?: UploadImageReply; error?: { message?: string } }
          | null;
        if (!res.ok || !body?.ok || !body.data) {
          return { ok: false, error: body?.error?.message || '图片上传失败' };
        }
        return body.data;
      } catch {
        return { ok: false, error: '图片上传失败，请检查网络连接' };
      }
    },
    messageImage: (sessionId, messageId, attachmentId, thumbnail) =>
      rpc<MessageImageReply>(
        'messageImage',
        { sessionId, messageId, attachmentId, thumbnail },
        { ok: false, error: '图片读取失败' },
      ),
    sessionPermissions: sessionId =>
      rpc<FilePolicyReply>('sessionPermissions', { sessionId }, { ok: false, error: '读取会话权限失败' }),
    setSessionPermissions: (sessionId, preset, approval, revision) =>
      rpc<FilePolicyReply>(
        'setSessionPermissions',
        { sessionId, preset, approval, revision },
        { ok: false, error: '修改会话权限失败' },
      ),
    setSessionWorkspace: (sessionId, path, revision) =>
      rpc<FilePolicyReply>(
        'setSessionWorkspace',
        { sessionId, path, revision },
        { ok: false, error: '切换会话工作空间失败' },
      ),
    createConfirmedTask: async (
      title,
      desc,
      contract,
      runtimeKind = 'chat_api',
      workspaceRoot = '',
      filePreset = 'read-only',
    ) =>
      normalizeSnapshotEnvelope(
        await rpc<ConfirmedTaskResponse>(
          'createConfirmedTask',
          { title, desc, contract, runtimeKind, workspaceRoot, filePreset },
          emptyEnvelope({ ok: false, error: '创建委托失败' }),
        ),
      ),
    createPlannedTask: async (
      title,
      desc,
      contract,
      runtimeKind = 'chat_api',
      workspaceRoot = '',
      filePreset = 'read-only',
    ) =>
      normalizeSnapshotEnvelope(
        await rpc<ConfirmedTaskResponse>(
          'createPlannedTask',
          { title, desc, contract, runtimeKind, workspaceRoot, filePreset },
          emptyEnvelope({ ok: false, error: '创建计划委托失败' }),
        ),
      ),
    reviewTaskPlan: async (taskId, revision, action, feedback) =>
      normalizeSnapshotEnvelope(
        await rpc<ConfirmedTaskResponse>(
          'reviewTaskPlan',
          { taskId, revision, action, feedback },
          emptyEnvelope({ ok: false, error: '审核计划失败' }),
        ),
      ),
    startTask: async taskId => parseSnapshot(JSON.stringify((await rpc('startTask', { taskId }, {})) ?? {})),
    stopTask: async taskId => parseSnapshot(JSON.stringify((await rpc('stopTask', { taskId }, {})) ?? {})),
    removeTask: async taskId => parseSnapshot(JSON.stringify((await rpc('removeTask', { taskId }, {})) ?? {})),
    deleteSession: async sessionId => {
      const raw = await rpc<SessionDeleteResult>(
        'deleteSession',
        { sessionId },
        { ok: false, error: '删除会话失败', snapshot: parseSnapshot('{}') },
      );
      return normalizeSnapshotEnvelope(raw);
    },
    renameSession: async (sessionId, title) => {
      const raw = await rpc<SessionDeleteResult>(
        'renameSession',
        { sessionId, title },
        { ok: false, error: '重命名会话失败', snapshot: parseSnapshot('{}') },
      );
      return normalizeSnapshotEnvelope(raw);
    },
    archiveSession: async (sessionId, archived = true) => {
      const raw = await rpc<SessionDeleteResult>(
        'archiveSession',
        { sessionId, archived },
        { ok: false, error: '归档会话失败', snapshot: parseSnapshot('{}') },
      );
      return normalizeSnapshotEnvelope(raw);
    },
    openWorkspaceFolder: async () => {
      const desktop = electronDesktop();
      if (desktop?.openPath) {
        const info = await client.workspaceInfo();
        const target = info.root || info.defaultParent || '';
        if (!target) return { ok: false, error: '当前会话尚未绑定工作空间目录' };
        return desktop.openPath(target);
      }
      return {
        ok: false,
        error: '远程网页模式下无法直接拉起服务器文件管理器，已为你复制工作区路径',
      };
    },
    attachHelperToTask: async (memberId, taskId) =>
      parseSnapshot(JSON.stringify((await rpc('attachHelperToTask', { memberId, taskId }, {})) ?? {})),
    addHelper: fetchSnapshot,
    editHelper: () => fetchSnapshot(),
    removeKnowledge: async cardId =>
      parseSnapshot(JSON.stringify((await rpc('removeKnowledge', { cardId }, {})) ?? {})),
    setTheme: async (presetId, mode) =>
      parseSnapshot(JSON.stringify((await rpc('setTheme', { presetId, mode }, {})) ?? {})),
    dashboardStats: days =>
      rpc<DashboardStatsReply>('dashboardStats', { days }, { ok: false, stats: null }),
    usageStats: days => rpc<UsageStatsReply>('usageStats', { days }, { ok: false, stats: null }),
    providerBalances: refresh =>
      rpc<BalancesReply>('providerBalances', { refresh }, { ok: false, cards: [] }),
    reworkRequest: (sessionId, note) =>
      rpc<ReworkRequest>('reworkRequest', { sessionId, note }, { ok: false, reason: 'invalid_response', sessionId }),
    createReworkTask: async (sessionId, note) =>
      normalizeSnapshotEnvelope(
        await rpc<ReworkResponse>(
          'createReworkTask',
          { sessionId, note },
          emptyEnvelope({ ok: false, reason: 'invalid_response', sessionId }),
        ),
      ),
    scheduledJobs: () =>
      rpc<ScheduledJobsReply>('scheduledJobs', {}, { ok: false, jobs: [], error: '读取定时委托失败' }),
    saveScheduledJob: draft =>
      rpc<ScheduledJobsReply>('saveScheduledJob', { draft }, { ok: false, jobs: [], error: '保存定时委托失败' }),
    toggleScheduledJob: (jobId, enabled) =>
      rpc<ScheduledJobsReply>('toggleScheduledJob', { jobId, enabled }, { ok: false, jobs: [], error: '更新定时委托失败' }),
    removeScheduledJob: jobId =>
      rpc<ScheduledJobsReply>('removeScheduledJob', { jobId }, { ok: false, jobs: [], error: '删除定时委托失败' }),
    runScheduledJobNow: async jobId => {
      const raw = await rpc<RunScheduledJobReply>('runScheduledJobNow', { jobId }, { ok: false, error: '触发定时委托失败' });
      if (raw.snapshot) {
        const snap = parseSnapshot(JSON.stringify(raw.snapshot));
        snapshotListeners.forEach(fn => fn(snap));
        return { ...raw, snapshot: snap };
      }
      return raw;
    },
    companionLife: () =>
      rpc<CompanionLifeReply>('companionLife', {}, { ok: false, error: '读取日常状态失败' }),
    triggerBiliSurfNow: async () => {
      const raw = await rpc<CompanionActionReply>('triggerBiliSurfNow', {}, { ok: false, error: '触发自主冲浪失败' });
      if (raw.snapshot) {
        const snap = parseSnapshot(JSON.stringify(raw.snapshot));
        snapshotListeners.forEach(fn => fn(snap));
        return { ...raw, snapshot: snap };
      }
      return raw;
    },
    enableAutoBiliSurf: (everyMinutes = 180) =>
      rpc<CompanionActionReply>('enableAutoBiliSurf', { everyMinutes }, { ok: false, error: '开启自动冲浪失败' }),
    actCompanionComment: (commentId, action) =>
      rpc<CompanionActionReply>('actCompanionComment', { commentId, action }, { ok: false, error: '操作评论记录失败' }),
    deleteCompanionObservation: obsId =>
      rpc<CompanionActionReply>('deleteCompanionObservation', { obsId }, { ok: false, error: '删除随笔失败' }),
    writeCompanionDiaryNow: () =>
      rpc<CompanionActionReply>('writeCompanionDiaryNow', {}, { ok: false, error: '触发写日记失败' }),
    companionStoryboard: bvid =>
      rpc<CompanionStoryboardReply>('companionStoryboard', { bvid }, { ok: false, error: '读取分镜图失败' }),
    saveCompanionLifeSettings: settings =>
      rpc<CompanionActionReply>('saveCompanionLifeSettings', { settings }, { ok: false, error: '保存作息与互动设置失败' }),
  };

  return client;
}
