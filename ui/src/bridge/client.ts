import type { TurnChangeResult } from '../types';
import type {AgentEvent, BalancesReply, DiscussionControlResponse, SessionInputResponse, Snapshot} from '../types';

import type {
  ToolExecutionPage,
  ToolExecution,
  ArtifactPage,
  ArtifactCheck,
  ArtifactContent,
  ConfirmedTaskResponse,
  WorkspaceInfo,
  WorkspaceParentReply,
  CompactSessionReply,
  FilePolicyReply,
  ScheduledJobsReply,
  RunScheduledJobReply,
  CompanionLifeReply,
  CompanionActionReply,
  CompanionStoryboardReply,
} from '../types';

import type {NativeBridge, NativeCallback, TaskBridgeClient, UploadImageReply, MessageImageReply, SettingsReply, ChatModelsReply, SlashCommandsReply, WorkspaceFilesReply} from './types';
import type { ReasoningReply } from '../lib/reasoning';
import {parseSnapshot, parseJson, parseSessionDetail} from './parse';
import type { TurnDiagnostics, DiagnosticsExport } from '../lib/diagnostics';

export function wrapBridge(nativeBridge: NativeBridge, native: boolean): TaskBridgeClient {
  type NativeArgument = string | number | boolean;
  // Bound native decode work and avoid a base64 image cache outliving its view.
  let imageQueue: Promise<unknown> = Promise.resolve();
  const messageImage: TaskBridgeClient['messageImage'] = (sessionId, messageId, attachmentId, thumbnail) => {
    const job = () => new Promise<MessageImageReply>(resolve => {
      const fn = nativeBridge.messageImage, signal = nativeBridge.messageImageLoaded;
      if (!fn || !signal) { resolve({ ok: false, error: '当前桌面端不支持历史图片，请重启程序' }); return; }
      const requestId = `image-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      let settled = false;
      const done = (reply: MessageImageReply) => {
        if (settled) return;
        settled = true; window.clearTimeout(timer); signal.disconnect?.(handler); resolve(reply);
      };
      const handler: NativeCallback = raw => {
        const reply = parseJson<MessageImageReply & {requestId?: string}>(raw, {ok:false});
        if (reply.requestId === requestId) done(reply);
      };
      const timer = window.setTimeout(() => done({ok:false,error:'图片读取超时，请重试'}), 15000);
      signal.connect(handler);
      try { fn(sessionId, messageId, attachmentId, thumbnail, requestId, raw => {
        const reply = parseJson<MessageImageReply>(raw, {ok:false});
        if (!reply.ok) done(reply);
      }); } catch { done({ok:false,error:'图片读取失败，请重试'}); }
    });
    const next = imageQueue.then(job, job);
    imageQueue = next;
    return next;
  };
  const call = (method: keyof NativeBridge, ...args: NativeArgument[]): Promise<Snapshot> =>
    new Promise((resolve) => {
      const callback = (payload: string) => resolve(parseSnapshot(payload));
      (nativeBridge[method] as (...values: Array<NativeArgument | NativeCallback>) => void)(...args, callback);
    });

  const callJson = <T>(method: keyof NativeBridge, fallback: T, ...args: NativeArgument[]): Promise<T> =>
    new Promise((resolve) => {
      const callback = (payload: string) => resolve(parseJson(payload, fallback));
      (nativeBridge[method] as (...values: Array<NativeArgument | NativeCallback>) => void)(...args, callback);
    });

  const subscribe = (listener: (snapshot: Snapshot) => void): (() => void) => {
    const sig = nativeBridge.snapshotChanged;
    if (!sig) return () => undefined;
    const handler: NativeCallback = (payload) => listener(parseSnapshot(payload));
    sig.connect(handler);
    return () => sig.disconnect?.(handler);
  };

  const subscribeAgentEvents = (
    listener: (event: AgentEvent) => void,
  ): (() => void) => {
    const sig = nativeBridge.agentEvent;
    if (!sig) return () => undefined;
    const handler: NativeCallback = (payload) => {
      const event = parseJson<AgentEvent | null>(payload, null);
      if (event) listener(event);
    };
    sig.connect(handler);
    return () => sig.disconnect?.(handler);
  };

  // Background artifact jobs (identity check, bounded text read) share one worker gate on the
  // Python side; the result arrives on artifactChecked tagged with our request id.
  const artifactJob = <T extends ArtifactCheck>(
    method: 'verifyArtifact' | 'artifactContent', sessionId: string, artifactId: string,
  ) => new Promise<T>((resolve) => {
    const requestId = `check-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const signal = nativeBridge.artifactChecked;
    let settled = false;
    const done = (result: T) => {
      if (settled) return;
      settled = true; window.clearTimeout(timer); signal?.disconnect?.(handler); resolve(result);
    };
    const handler: NativeCallback = (payload) => {
      const value = parseJson<T & { requestId?: string; sessionId?: string }>(payload, { ok: false } as T);
      if (value.requestId === requestId && value.sessionId === sessionId) done(value);
    };
    const timer = window.setTimeout(() => done({ ok: false, reason: 'check_timeout' } as T), 15000);
    signal?.connect(handler);
    try {
      nativeBridge[method](sessionId, artifactId, requestId, (payload) => {
        const ack = parseJson<T>(payload, { ok: false } as T);
        if (!ack.ok) done(ack);
      });
    } catch { done({ ok: false, reason: 'check_unavailable' } as T); }
  });

  // The balance read asks every service's host on a Python thread; the cards
  // arrive on balancesReady tagged with our request id.
  const balances = (refresh: boolean) => new Promise<BalancesReply>((resolve) => {
    const requestId = `balance-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const signal = nativeBridge.balancesReady;
    let settled = false;
    const done = (reply: BalancesReply) => {
      if (settled) return;
      settled = true; window.clearTimeout(timer); signal?.disconnect?.(handler); resolve(reply);
    };
    const handler: NativeCallback = (payload) => {
      const value = parseJson<BalancesReply & { requestId?: string }>(payload, { ok: false, cards: [] });
      if (value.requestId === requestId) done({ ok: value.ok, reason: value.reason, cards: value.cards || [] });
    };
    const timer = window.setTimeout(() => done({ ok: false, reason: 'timeout', cards: [] }), 30000);
    if (!signal || !nativeBridge.providerBalances) { done({ ok: false, reason: 'unavailable', cards: [] }); return; }
    signal.connect(handler);
    try {
      nativeBridge.providerBalances(refresh, requestId, (payload) => {
        const ack = parseJson<{ ok: boolean; reason?: string }>(payload, { ok: false });
        if (!ack.ok) done({ ok: false, reason: ack.reason, cards: [] });
      });
    } catch { done({ ok: false, reason: 'unavailable', cards: [] }); }
  });

  const modelCall = <T extends ChatModelsReply | ReasoningReply>(method: 'chatModels' | 'selectChatModel' | 'sessionReasoning' | 'setSessionReasoning', ...args: NativeArgument[]) =>
    new Promise<T>(resolve => {
      let settled = false;
      const done = (reply: T | { ok: false; error: string }) => {
        if (settled) return;
        settled = true; window.clearTimeout(timer); resolve(reply as T);
      };
      const timer = window.setTimeout(() => done({ ok: false, error: '模型配置响应超时，请重新读取后确认。' }), 10000);
      try {
        const fn = nativeBridge[method];
        if (!fn) { done({ ok: false, error: '当前桌面端不支持快捷切换，请重启程序。' }); return; }
        (fn as (...values: Array<NativeArgument | NativeCallback>) => void).call(nativeBridge, ...args,
          payload => done(parseJson<T>(payload, { ok: false, error: '模型配置响应无效。' } as T)));
      } catch { done({ ok: false, error: '无法连接模型设置，请重试。' }); }
    });

  return {
    native,
    sessionReasoning: sessionId => modelCall<ReasoningReply>('sessionReasoning', sessionId),
    setSessionReasoning: (sessionId, effort, revision) => modelCall<ReasoningReply>('setSessionReasoning', sessionId, effort, revision),
    chatModels: () => modelCall<ChatModelsReply>('chatModels'),
    selectChatModel: (providerId, revision) => modelCall<ChatModelsReply>('selectChatModel', providerId, revision),
    subscribeChatModels: listener => {
      const signal = nativeBridge.chatModelsChanged;
      const handler: NativeCallback = payload => listener(parseJson<ChatModelsReply>(payload, { ok: false }));
      signal?.connect(handler);
      return () => signal?.disconnect?.(handler);
    },
    openSettings: (page, signal) => new Promise<SettingsReply>(resolve => {
      const open = nativeBridge.openSettings;
      const ready = nativeBridge.settingsReady, failed = nativeBridge.settingsError;
      if (!open || !ready || !failed) {
        resolve({ ok: false, reason: native
          ? '无法打开设置，请重新启动桌宠后重试。'
          : '设置需在桌面版中打开；浏览器预览不连接本地配置。' });
        return;
      }
      if (signal?.aborted) { resolve({ ok: false, reason: 'cancelled' }); return; }
      const requestId = `settings-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      let settled = false;
      const done = (reply: SettingsReply) => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        ready.disconnect?.(onReady);
        failed.disconnect?.(onError);
        signal?.removeEventListener('abort', onAbort);
        resolve(reply);
      };
      const parseReply = (payload: string) =>
        parseJson<SettingsReply & { requestId?: string } | null>(payload, null);
      const onReady: NativeCallback = payload => {
        const reply = parseReply(payload);
        if (reply?.requestId === requestId) done(typeof reply.url === 'string' && reply.url
          ? { ok: true, url: reply.url } : { ok: false, reason: '设置地址无效，请重试。' });
      };
      const onError: NativeCallback = payload => {
        const reply = parseReply(payload);
        if (reply?.requestId === requestId) done({ ok: false, reason: reply.reason || '无法打开设置。' });
      };
      const onAbort = () => done({ ok: false, reason: 'cancelled' });
      const timer = window.setTimeout(() => done({ ok: false, reason: '打开设置超时，请重试。' }), 15000);
      ready.connect(onReady);
      failed.connect(onError);
      signal?.addEventListener('abort', onAbort, { once: true });
      try {
        open(page, requestId, payload => {
          const reply = parseReply(payload);
          if (reply?.ok && typeof reply.url === 'string' && reply.url) {
            done({ ok: true, url: reply.url });
          } else if (!reply?.ok) {
            done({ ok: false, reason: reply?.reason || '无法打开设置。' });
          }
        });
      } catch { done({ ok: false, reason: '无法打开设置，请重新启动桌宠后重试。' }); }
    }),
    subscribeWorkspaceNavigation(listener) {
      let active = true;
      const signal = nativeBridge.workspaceNavigation;
      const handler: NativeCallback = page => { if (active && page) listener(page); };
      signal?.connect(handler);
      // A tray entry can be used while the Web page is still loading.
      nativeBridge.workspacePage?.(payload => {
        const value = parseJson<{ page?: string }>(payload, {});
        if (active && value.page) listener(value.page);
      });
      return () => { active = false; signal?.disconnect?.(handler); };
    },
    artifacts: (sessionId, before = 0, limit = 50) => callJson<ArtifactPage | null>('artifacts', null, sessionId, before, limit),
    artifactEvidence: (sessionId, artifactId) => callJson<ToolExecution | null>('artifactEvidence', null, sessionId, artifactId),
    verifyArtifact: (sessionId, artifactId) => artifactJob<ArtifactCheck>('verifyArtifact', sessionId, artifactId),
    artifactContent: (sessionId, artifactId) => artifactJob<ArtifactContent>('artifactContent', sessionId, artifactId),
    openArtifact: (sessionId, artifactId, mode) => new Promise<ArtifactCheck>((resolve) => {
      const fn = nativeBridge.openArtifact;
      const signal = nativeBridge.artifactChecked;
      if (!fn || !signal) {
        resolve({ ok: false, reason: 'check_unavailable' });
        return;
      }
      const requestId = `open-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      let settled = false;
      const done = (result: ArtifactCheck) => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        signal.disconnect?.(handler);
        resolve(result);
      };
      const handler: NativeCallback = (payload) => {
        const value = parseJson<ArtifactCheck & { requestId?: string; sessionId?: string }>(payload, { ok: false });
        if (value.requestId === requestId && value.sessionId === sessionId) done(value);
      };
      const timer = window.setTimeout(() => done({ ok: false, reason: 'check_timeout' }), 15000);
      signal.connect(handler);
      try {
        fn(sessionId, artifactId, mode, requestId, (payload) => {
          const ack = parseJson<ArtifactCheck>(payload, { ok: false });
          if (!ack.ok) done(ack);
        });
      } catch {
        done({ ok: false, reason: 'check_unavailable' });
      }
    }),
    snapshot: () => call('snapshot'),
    stopCommandJob: (sessionId, jobId) => nativeBridge.stopCommandJob
      ? callJson<boolean>('stopCommandJob', false, sessionId, jobId) : Promise.resolve(false),
    turnFileChanges: (sessionId, turnId, fileId = 0) =>
      callJson<TurnChangeResult>('turnFileChanges', { ok: false }, sessionId, turnId, fileId),
    undoTurnFiles: (sessionId, turnId) =>
      callJson<TurnChangeResult>('undoTurnFiles', { ok: false }, sessionId, turnId),
    turnDiagnostics: (sessionId, turnId) =>
      callJson<TurnDiagnostics | null>('turnDiagnostics', null, sessionId, turnId),
    exportTurnDiagnostics: (sessionId, turnId) =>
      callJson<DiagnosticsExport>('exportTurnDiagnostics', { ok: false, error: '请重启桌面端后重试' }, sessionId, turnId),
    toolExecutions: (sessionId, before = 0, limit = 100) =>
      callJson<ToolExecutionPage | null>('toolExecutions', null, sessionId, before, limit),
    subscribe,
    subscribeAgentEvents,
    sessionDetail: (sessionId) =>
      new Promise((resolve) => {
        nativeBridge.sessionDetail(sessionId, (payload) =>
          resolve(parseSessionDetail(payload)),
        );
      }),
    sessionUpdates: (sessionId, afterVersion, limit = 100) =>
      callJson('sessionUpdates', null, sessionId, afterVersion, limit),
    listSessions: (
      status = '',
      kind = '',
      includeChildren = false,
      limit = 50,
    ) =>
      callJson(
        'listSessions',
        [],
        status,
        kind,
        includeChildren,
        limit,
      ),
    cancelSession: (sessionId) =>
      callJson(
        'cancelSession',
        { result: { ok: false, reason: 'invalid_response', sessionId }, snapshot: parseSnapshot('{}') },
        sessionId,
      ),
    retrySession: (sessionId, turnId, clientSubmitId) => {
      if (!nativeBridge.retrySession) return Promise.reject(new Error('当前桌面端不支持原会话重试，请完全退出后重启'));
      return callJson<SessionInputResponse>('retrySession',
        { result: { ok: false, reason: 'invalid_response', sessionId }, snapshot: parseSnapshot('{}') },
        sessionId, turnId, clientSubmitId);
    },
    continueSession: (sessionId, content, clientSubmitId) =>
      callJson(
        'continueSession',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        content,
        clientSubmitId,
      ),
    continueSessionWithAttachments: (sessionId, content, clientSubmitId, attachments, delivery = 'queue') => {
      const fnWithDelivery = nativeBridge.continueSessionWithAttachmentsDelivery;
      if (fnWithDelivery) {
        return callJson<SessionInputResponse>(
          'continueSessionWithAttachmentsDelivery',
          { result: { ok: false, reason: 'invalid_response', sessionId }, snapshot: parseSnapshot('{}') },
          sessionId,
          content,
          clientSubmitId,
          JSON.stringify(attachments || []),
          delivery,
        );
      }
      // Never silently discard images when paired with an older desktop.
      const fn = nativeBridge.continueSessionWithAttachments;
      if (!fn) {
        if (attachments?.length) return Promise.reject(new Error('当前桌面端不支持图片续聊，请重启程序'));
        return callJson<SessionInputResponse>('continueSession',
          { result: { ok: false, reason: 'invalid_response', sessionId }, snapshot: parseSnapshot('{}') },
          sessionId, content, clientSubmitId);
      }
      return callJson<SessionInputResponse>(
        'continueSessionWithAttachments',
        { result: { ok: false, reason: 'invalid_response', sessionId }, snapshot: parseSnapshot('{}') },
        sessionId,
        content,
        clientSubmitId,
        JSON.stringify(attachments || []),
      );
    },
    updateQueuedInstruction: (sessionId, commandId, action, content = '') => {
      if (!nativeBridge.updateQueuedInstruction) {
        return Promise.resolve({
          result: { ok: false, reason: 'controller_unavailable', sessionId, commandId },
          snapshot: parseSnapshot('{}'),
        });
      }
      return callJson<DiscussionControlResponse>(
        'updateQueuedInstruction',
        { result: { ok: false, reason: 'invalid_response', sessionId, commandId }, snapshot: parseSnapshot('{}') },
        sessionId,
        commandId,
        action,
        content,
      );
    },
    respondInteraction: (
      sessionId,
      interactionId,
      decision,
      content,
      clientSubmitId,
    ) =>
      callJson(
        'respondInteraction',
        {
          result: {
            ok: false,
            reason: 'invalid_response',
            sessionId,
            interactionId,
          },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        interactionId,
        decision,
        content,
        clientSubmitId,
      ),
    appendDiscussionInstruction: (
      sessionId,
      content,
      target,
      clientSubmitId,
    ) =>
      callJson(
        'appendDiscussionInstruction',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        content,
        target,
        clientSubmitId,
      ),
    pauseDiscussion: (sessionId, clientSubmitId) =>
      callJson(
        'pauseDiscussion',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        clientSubmitId,
      ),
    resumeDiscussion: (sessionId, clientSubmitId) =>
      callJson(
        'resumeDiscussion',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        clientSubmitId,
      ),
    retryDiscussionAgent: (sessionId, agentId, clientSubmitId) =>
      callJson(
        'retryDiscussionAgent',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        agentId,
        clientSubmitId,
      ),
    reconvergeDiscussion: (sessionId, clientSubmitId) =>
      callJson(
        'reconvergeDiscussion',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        clientSubmitId,
      ),
    createTask: (title, desc) => call('createTask', title, desc),
    sendChat: (text) => callJson<ConfirmedTaskResponse>('sendChat',
      { result: { ok: false, error: '发送结果未确认，请查看会话列表，避免重复发送。' }, snapshot: parseSnapshot('{}') },
      text),
    slashCommands: name => new Promise<SlashCommandsReply>(resolve => {
      const fn = nativeBridge.slashCommands;
      if (!fn) { resolve({ kind: 'error', error: '当前桌面端不支持读取命令模板。' }); return; }
      const timer = window.setTimeout(() => resolve({ kind: 'error', error: '命令模板读取超时，请重试。' }), 8000);
      try {
        fn(name, payload => {
          window.clearTimeout(timer);
          resolve(parseJson<SlashCommandsReply>(payload, { kind: 'error', error: '无法读取命令模板。' }));
        });
      } catch {
        window.clearTimeout(timer);
        resolve({ kind: 'error', error: '无法读取命令模板。' });
      }
    }),
    workspaceFiles: (root, query) => new Promise<WorkspaceFilesReply>(resolve => {
      const fn = nativeBridge.workspaceFiles;
      if (!fn) { resolve({ ok: false, files: [] }); return; }
      const timer = window.setTimeout(() => resolve({ ok: false, files: [] }), 4000);
      try {
        fn(root, query, payload => {
          window.clearTimeout(timer);
          resolve(parseJson<WorkspaceFilesReply>(payload, { ok: false, files: [] }));
        });
      } catch {
        window.clearTimeout(timer);
        resolve({ ok: false, files: [] });
      }
    }),
    compactSession: (sessionId, focus = '') => new Promise<CompactSessionReply>(resolve => {
      const fn = nativeBridge.compactSession;
      const signal = nativeBridge.compactionFinished;
      if (!fn || !signal) { resolve({ ok: false, error: '当前桌面端不支持手动压缩上下文，请重启程序。' }); return; }
      const requestId = `compact-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      let settled = false;
      const done = (reply: CompactSessionReply) => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        signal.disconnect?.(handler);
        resolve(reply);
      };
      const handler: NativeCallback = payload => {
        const value = parseJson<CompactSessionReply & { requestId?: string }>(payload, { ok: false, error: '压缩结果无效。' });
        if (value.requestId === requestId) done(value);
      };
      const timer = window.setTimeout(() => done({ ok: false, error: '上下文压缩超时，请稍后重试。' }), 35000);
      signal.connect(handler);
      try {
        fn(sessionId, focus, requestId, payload => {
          const ack = parseJson<{ ok?: boolean; error?: string }>(payload, { ok: false, error: '无法启动压缩。' });
          if (!ack.ok) done({ ok: false, error: ack.error || '无法启动上下文压缩。' });
        });
      } catch {
        done({ ok: false, error: '无法连接压缩服务，请重试。' });
      }
    }),
    setDefaultPermissionPreset: (preset) => new Promise<WorkspaceInfo>((resolve) => {
      const fn = nativeBridge.setDefaultPermissionPreset;
      if (!fn) { resolve({ ok: false, error: '当前桌面端不支持保存默认权限，请重启程序。' }); return; }
      fn(preset, payload => resolve(parseJson<WorkspaceInfo>(payload, { ok: false })));
    }),
    // 旧桌面端可能没有这两个 slot，缺失时要给出可读降级而不是抛异常炸掉左栏。
    workspaceInfo: () => new Promise<WorkspaceInfo>((resolve) => {
      const fn = nativeBridge.workspaceInfo;
      if (!fn) { resolve({ ok: false, error: '当前桌面端不支持查询工作区' }); return; }
      fn((payload) => resolve(parseJson<WorkspaceInfo>(payload, { ok: false })));
    }),
    chooseWorkspace: () => new Promise<WorkspaceInfo>((resolve) => {
      const fn = nativeBridge.chooseWorkspace;
      if (!fn) { resolve({ ok: false, error: '当前桌面端不支持选择工作区' }); return; }
      fn((payload) => resolve(parseJson<WorkspaceInfo>(payload, { ok: false })));
    }),
    selectWorkspace: (path) => new Promise<WorkspaceInfo>((resolve) => {
      const fn = nativeBridge.selectWorkspace;
      if (!fn) { resolve({ ok: false, error: '当前桌面端不支持快速切换工作空间，请重启程序' }); return; }
      fn(path, (payload) => resolve(parseJson<WorkspaceInfo>(payload, { ok: false })));
    }),
    createWorkspace: (name, parentDir = '') => new Promise<WorkspaceInfo>((resolve) => {
      const fn = nativeBridge.createWorkspace;
      if (!fn) { resolve({ ok: false, error: '当前桌面端不支持新建工作空间，请重启程序' }); return; }
      fn(name, parentDir, (payload) => resolve(parseJson<WorkspaceInfo>(payload, { ok: false })));
    }),
    pickWorkspaceParent: () => new Promise<WorkspaceParentReply>((resolve) => {
      const fn = nativeBridge.pickWorkspaceParent;
      if (!fn) { resolve({ ok: false, error: '当前桌面端不支持选择存放目录，请重启程序' }); return; }
      fn((payload) => resolve(parseJson<WorkspaceParentReply>(payload, { ok: false })));
    }),
    startChat: (text, root, preset, attachments, reasoningEffort = 'default') => {
      if (nativeBridge.sendChatWithOptions) {
        return callJson<ConfirmedTaskResponse>('sendChatWithOptions',
          { result: { ok: false, error: '发送失败' }, snapshot: parseSnapshot('{}') },
          text, root, preset, JSON.stringify(attachments || []), reasoningEffort);
      }
      if (reasoningEffort !== 'default') return Promise.reject(new Error('当前桌面端不支持思考强度，请重启程序'));
      // Image sends require the attachment-aware slot.
      const withAttachments = nativeBridge.sendChatWithPolicyAttachments;
      if (attachments?.length && !withAttachments) return Promise.reject(new Error('当前桌面端不支持图片发送，请重启程序'));
      if (attachments && attachments.length && withAttachments) {
        return callJson<ConfirmedTaskResponse>('sendChatWithPolicyAttachments',
          { result: { ok: false, error: '发送失败' }, snapshot: parseSnapshot('{}') },
          text, root, preset, JSON.stringify(attachments));
      }
      return nativeBridge.sendChatWithPolicy
        ? callJson<ConfirmedTaskResponse>('sendChatWithPolicy', { result: { ok: false, error: '发送失败' }, snapshot: parseSnapshot('{}') }, text, root, preset)
        : Promise.reject(new Error('当前桌面端不支持会话权限预设，请重启桌面程序'));
    },
    messageImage,
    uploadImage: (dataUrl) => new Promise<UploadImageReply>((resolve) => {
      const fn = nativeBridge.uploadImage;
      if (!fn) { resolve({ ok: false, error: '当前桌面端不支持发送图片，请重启桌面程序' }); return; }
      fn(dataUrl, payload => resolve(parseJson<UploadImageReply>(payload, { ok: false })));
    }),
    sessionPermissions: (sessionId) => new Promise<FilePolicyReply>((resolve) => {
      const fn = nativeBridge.sessionPermissions;
      if (!fn) { resolve({ok:false,error:'当前桌面端不支持会话权限'}); return; }
      fn(sessionId, payload => resolve(parseJson<FilePolicyReply>(payload,{ok:false})));
    }),
    setSessionPermissions: (sessionId,preset,approval,revision) => new Promise<FilePolicyReply>((resolve) => {
      const fn = nativeBridge.setSessionPermissions;
      if (!fn) { resolve({ok:false,error:'当前桌面端不支持会话权限'}); return; }
      fn(sessionId,preset,approval,revision,payload => resolve(parseJson<FilePolicyReply>(payload,{ok:false})));
    }),
    setSessionWorkspace: (sessionId, path, revision) => new Promise<FilePolicyReply>((resolve) => {
      const fn = nativeBridge.setSessionWorkspace;
      if (!fn) { resolve({ ok: false, error: '当前桌面端不支持在已有会话中切换工作空间，请重启程序' }); return; }
      fn(sessionId, path, revision, payload => resolve(parseJson<FilePolicyReply>(payload, { ok: false })));
    }),
    createPlannedTask: (title, desc, contract, runtimeKind = 'chat_api', workspaceRoot = '', filePreset = 'read-only') => callJson<ConfirmedTaskResponse>('createPlannedTask',
      { result: { ok: false, error: '创建结果未确认，请查看委托箱，避免重复创建。' }, snapshot: parseSnapshot('{}') },
      title, desc, JSON.stringify(contract), runtimeKind, workspaceRoot, filePreset),
    reviewTaskPlan: (taskId, revision, action, feedback) => callJson<ConfirmedTaskResponse>('reviewTaskPlan',
      { result: { ok: false, error: '操作结果未确认，请重新打开委托箱核实，不要重复批准。' }, snapshot: parseSnapshot('{}') },
      taskId, revision, action, feedback),
    createConfirmedTask: (title, desc, contract, runtimeKind = 'chat_api', workspaceRoot = '', filePreset = 'read-only') => callJson<ConfirmedTaskResponse>('createConfirmedTask',
      { result: { ok: false, error: '创建结果未确认，请先查看委托箱，避免重复创建。' }, snapshot: parseSnapshot('{}') },
      title, desc, JSON.stringify(contract), runtimeKind, workspaceRoot, filePreset),
    startTask: (taskId) => call('startTask', taskId),
    stopTask: (taskId) => call('stopTask', taskId),
    removeTask: (taskId) => call('removeTask', taskId),
    deleteSession: (sessionId) => callJson('deleteSession', { ok: false, error: '未知错误', snapshot: parseSnapshot('{}') }, sessionId),
    renameSession: (sessionId, title) =>
      nativeBridge.renameSession
        ? callJson('renameSession', { ok: false, error: '重命名失败', snapshot: parseSnapshot('{}') }, sessionId, title)
        : Promise.resolve({ ok: false, error: '当前环境不支持重命名', snapshot: parseSnapshot('{}') }),
    archiveSession: (sessionId, archived = true) =>
      nativeBridge.archiveSession
        ? callJson('archiveSession', { ok: false, error: '归档失败', snapshot: parseSnapshot('{}') }, sessionId, archived)
        : Promise.resolve({ ok: false, error: '当前环境不支持归档', snapshot: parseSnapshot('{}') }),
    openWorkspaceFolder: (path) =>
      nativeBridge.openWorkspaceFolder
        ? callJson('openWorkspaceFolder', { ok: false, error: '打开文件夹失败' }, path)
        : Promise.resolve({ ok: false, error: '当前为网页模式，已复制目录路径' }),
    attachHelperToTask: (memberId, taskId) => call('attachHelperToTask', memberId, taskId),
    addHelper: () => call('addHelper'),
    editHelper: (memberId) => call('editHelper', memberId),
    removeKnowledge: (cardId) => call('removeKnowledge', cardId),
    setTheme: (presetId, mode) => call('setTheme', presetId, mode),
    dashboardStats: (days) => callJson('dashboardStats', { ok: false, stats: null }, days),
    usageStats: (days) => callJson('usageStats', { ok: false, stats: null }, days),
    providerBalances: (refresh) => balances(refresh),
    reworkRequest: (sessionId, note) =>
      callJson('reworkRequest', { ok: false, reason: 'invalid_response', sessionId }, sessionId, note),
    createReworkTask: (sessionId, note) =>
      callJson(
        'createReworkTask',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        note,
      ),
    scheduledJobs: () =>
      callJson<ScheduledJobsReply>('scheduledJobs', { ok: false, jobs: [], error: '当前桌面端不支持定时委托，请重启程序' }),
    saveScheduledJob: (draft) =>
      callJson<ScheduledJobsReply>(
        'saveScheduledJob',
        { ok: false, jobs: [], error: '保存定时委托失败' },
        JSON.stringify(draft),
      ),
    toggleScheduledJob: (jobId, enabled) =>
      callJson<ScheduledJobsReply>(
        'toggleScheduledJob',
        { ok: false, jobs: [], error: '更新定时委托失败' },
        jobId,
        enabled,
      ),
    removeScheduledJob: (jobId) =>
      callJson<ScheduledJobsReply>(
        'removeScheduledJob',
        { ok: false, jobs: [], error: '删除定时委托失败' },
        jobId,
      ),
    runScheduledJobNow: (jobId) =>
      callJson<RunScheduledJobReply>(
        'runScheduledJobNow',
        { ok: false, error: '触发定时委托失败' },
        jobId,
      ),
    companionLife: () =>
      callJson<CompanionLifeReply>('companionLife', { ok: false, error: '当前桌面端尚未更新日常观察舱接口，请重启程序' }),
    triggerBiliSurfNow: () =>
      callJson<CompanionActionReply>('triggerBiliSurfNow', { ok: false, error: '触发自主冲浪失败' }),
    enableAutoBiliSurf: (everyMinutes = 180) =>
      callJson<CompanionActionReply>('enableAutoBiliSurf', { ok: false, error: '开启自动冲浪失败' }, everyMinutes),
    actCompanionComment: (commentId, action) =>
      callJson<CompanionActionReply>('actCompanionComment', { ok: false, error: '操作评论记录失败' }, commentId, action),
    deleteCompanionObservation: (obsId) =>
      callJson<CompanionActionReply>('deleteCompanionObservation', { ok: false, error: '删除随笔失败' }, obsId),
    writeCompanionDiaryNow: () =>
      callJson<CompanionActionReply>('writeCompanionDiaryNow', { ok: false, error: '触发写日记失败' }),
    companionStoryboard: (bvid) =>
      callJson<CompanionStoryboardReply>('companionStoryboard', { ok: false, error: '读取分镜图失败' }, bvid),
    saveCompanionLifeSettings: (patch) =>
      callJson<CompanionActionReply>(
        'saveCompanionLifeSettings',
        { ok: false, error: '保存作息与互动设置失败' },
        JSON.stringify(patch),
      ),
  };
}
