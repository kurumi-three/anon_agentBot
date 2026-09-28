import type {AgentEvent, Snapshot} from '../types';

import type {
  ToolExecutionPage,
  ToolExecution,
  ArtifactPage,
  ArtifactCheck,
  ArtifactContent,
  ConfirmedTaskResponse,
} from '../types';

import type {NativeBridge, NativeCallback, TaskBridgeClient} from './types';
import {parseSnapshot, parseJson, parseSessionDetail} from './parse';

export function wrapBridge(nativeBridge: NativeBridge, native: boolean): TaskBridgeClient {
  type NativeArgument = string | number | boolean;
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

  return {
    native,
    openSettings: (page) => nativeBridge.openSettings
      ? callJson('openSettings', { ok: false, reason: '无法打开设置，请重新启动桌宠后重试。' }, page)
      : Promise.resolve({ ok: false, reason: '设置需在桌面版中打开；浏览器预览不连接本地配置。' }),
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
    snapshot: () => call('snapshot'),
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
    createPlannedTask: (title, desc, contract) => callJson<ConfirmedTaskResponse>('createPlannedTask',
      { result: { ok: false, error: '创建结果未确认，请查看委托箱，避免重复创建。' }, snapshot: parseSnapshot('{}') },
      title, desc, JSON.stringify(contract)),
    reviewTaskPlan: (taskId, revision, action, feedback) => callJson<ConfirmedTaskResponse>('reviewTaskPlan',
      { result: { ok: false, error: '操作结果未确认，请重新打开委托箱核实，不要重复批准。' }, snapshot: parseSnapshot('{}') },
      taskId, revision, action, feedback),
    createConfirmedTask: (title, desc, contract) => callJson<ConfirmedTaskResponse>('createConfirmedTask',
      { result: { ok: false, error: '创建结果未确认，请先查看委托箱，避免重复创建。' }, snapshot: parseSnapshot('{}') },
      title, desc, JSON.stringify(contract)),
    startTask: (taskId) => call('startTask', taskId),
    stopTask: (taskId) => call('stopTask', taskId),
    removeTask: (taskId) => call('removeTask', taskId),
    deleteSession: (sessionId) => callJson('deleteSession', { ok: false, error: '未知错误', snapshot: parseSnapshot('{}') }, sessionId),
    attachHelperToTask: (memberId, taskId) => call('attachHelperToTask', memberId, taskId),
    addHelper: () => call('addHelper'),
    editHelper: (memberId) => call('editHelper', memberId),
    removeKnowledge: (cardId) => call('removeKnowledge', cardId),
    setTheme: (presetId, mode) => call('setTheme', presetId, mode),
    dashboardStats: (days) => callJson('dashboardStats', { ok: false, stats: null }, days),
    usageStats: (days) => callJson('usageStats', { ok: false, stats: null }, days),
    beginEvaluation: (sessionId, criteria) =>
      callJson(
        'beginEvaluation',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        JSON.stringify(criteria),
      ),
    submitEvaluation: (sessionId, status, results, summary) =>
      callJson(
        'submitEvaluation',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
        status,
        JSON.stringify(results),
        summary,
      ),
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
    autoReview: (sessionId) =>
      callJson(
        'autoReview',
        {
          result: { ok: false, reason: 'invalid_response', sessionId },
          snapshot: parseSnapshot('{}'),
        },
        sessionId,
      ),
  };
}
