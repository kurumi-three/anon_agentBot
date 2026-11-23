import type {
  AgentEvent,
  AgentSessionCard,
  AgentSessionDetail,
  AgentSessionUpdates,
  DiscussionControlResponse,
  DashboardStatsReply,
  EvaluationResponse,
  InteractionResponse,
  ReworkRequest,
  ReworkResponse,
  SessionCancelResponse,
  SessionInputResponse,
  Snapshot,
  UsageStatsReply,
  BalancesReply,
  FilePolicyReply,
} from '../types';

import type {
  ToolExecutionPage,
  ToolExecution,
  ArtifactPage,
  ArtifactCheck,
  ArtifactContent,
  TaskContract,
  ConfirmedTaskResponse,
  WorkspaceInfo,
  WorkspaceParentReply,
  CompactSessionReply,
} from '../types';

import type { AttachmentRefJson } from '../types';
export type { AttachmentRefJson } from '../types';
export type MessageImageReply = { ok: boolean; dataUrl?: string; error?: string };
export type LoadMessageImage = (sessionId: string, messageId: string, attachmentId: string, thumbnail: boolean) => Promise<MessageImageReply>;

export type UploadImageReply = {
  ok: boolean;
  attachment?: AttachmentRefJson;
  error?: string;
  code?: string;
};

export type ChatModelChoice = { id: string; name: string; model: string };
export type ChatModelSelection = {
  revision: string; selectedProviderId: string;
  current: ChatModelChoice | null; choices: ChatModelChoice[];
};
export type ChatModelsReply = { ok: boolean; selection?: ChatModelSelection; error?: string; conflict?: boolean };

export type SettingsReply = { ok: boolean; url?: string; reason?: string };

export type SlashCommandsReply =
  | { kind: 'catalog'; directory: string; names: string[] }
  | { kind: 'template'; body: string }
  | { kind: 'unknown' }
  | { kind: 'error'; error: string };

export type NativeCallback = (payload: string) => void;
export type NativeSignal = {
  connect(callback: NativeCallback): void;
  disconnect?(callback: NativeCallback): void;
};




export type NativeBridge = {
  chatModels?(callback: NativeCallback): void;
  selectChatModel?(providerId: string, revision: string, callback: NativeCallback): void;
  chatModelsChanged?: NativeSignal;
  openSettings?(page: string, requestId: string, callback: NativeCallback): void;
  settingsReady?: NativeSignal;
  settingsError?: NativeSignal;
  workspacePage?(callback: NativeCallback): void;
  workspaceNavigation?: NativeSignal;
  artifactChecked?: NativeSignal;
  balancesReady?: NativeSignal;
  providerBalances?(refresh: boolean, requestId: string, callback: NativeCallback): void;
  messageImageLoaded?: NativeSignal;
  messageImage?(sessionId: string, messageId: string, attachmentId: string, thumbnail: boolean, requestId: string, callback: NativeCallback): void;
  artifacts(sessionId: string, before: number, limit: number, callback: NativeCallback): void;
  artifactEvidence(sessionId: string, artifactId: string, callback: NativeCallback): void;
  verifyArtifact(sessionId: string, artifactId: string, requestId: string, callback: NativeCallback): void;
  artifactContent(sessionId: string, artifactId: string, requestId: string, callback: NativeCallback): void;
  snapshotChanged?: NativeSignal;
  agentEvent?: NativeSignal;
  snapshot(callback: NativeCallback): void;
  createTask(title: string, desc: string, callback: NativeCallback): void;
  sendChat(text: string, callback: NativeCallback): void;
  sendChatWithPolicy?(text: string, root: string, preset: string, callback: NativeCallback): void;
  sendChatWithPolicyAttachments?(text: string, root: string, preset: string, attachmentsJson: string, callback: NativeCallback): void;
  retrySession?(sessionId: string, turnId: string, clientSubmitId: string, callback: NativeCallback): void;
  continueSessionWithAttachments?(sessionId: string, content: string, clientSubmitId: string, attachmentsJson: string, callback: NativeCallback): void;
  uploadImage?(dataUrl: string, callback: NativeCallback): void;
  sessionPermissions?(sessionId: string, callback: NativeCallback): void;
  setSessionPermissions?(sessionId: string, preset: string, approval: string, revision: number, callback: NativeCallback): void;
  setSessionWorkspace?(sessionId: string, path: string, revision: number, callback: NativeCallback): void;
  slashCommands?(name: string, callback: NativeCallback): void;
  compactionFinished?: NativeSignal;
  compactSession?(sessionId: string, focus: string, requestId: string, callback: NativeCallback): void;
  setDefaultPermissionPreset?(preset: string, callback: NativeCallback): void;
  workspaceInfo?(callback: NativeCallback): void;
  chooseWorkspace?(callback: NativeCallback): void;
  selectWorkspace?(path: string, callback: NativeCallback): void;
  createWorkspace?(name: string, parentDir: string, callback: NativeCallback): void;
  pickWorkspaceParent?(callback: NativeCallback): void;
  createConfirmedTask(title: string, desc: string, contractJson: string, runtimeKind?: string, workspaceRoot?: string, filePreset?: string, callback?: NativeCallback): void;
  createPlannedTask(title: string, desc: string, contractJson: string, runtimeKind?: string, workspaceRoot?: string, filePreset?: string, callback?: NativeCallback): void;
  reviewTaskPlan(taskId: string, revision: number, action: string, feedback: string, callback: NativeCallback): void;
  startTask(taskId: string, callback: NativeCallback): void;
  stopTask(taskId: string, callback: NativeCallback): void;
  removeTask(taskId: string, callback: NativeCallback): void;
  deleteSession(sessionId: string, callback: NativeCallback): void;
  sessionDetail(sessionId: string, callback: NativeCallback): void;
  toolExecutions(sessionId: string, before: number, limit: number, callback: NativeCallback): void;
  sessionUpdates(
    sessionId: string,
    afterVersion: number,
    limit: number,
    callback: NativeCallback,
  ): void;
  listSessions(
    status: string,
    kind: string,
    includeChildren: boolean,
    limit: number,
    callback: NativeCallback,
  ): void;
  cancelSession(sessionId: string, callback: NativeCallback): void;
  continueSession(
    sessionId: string,
    content: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  respondInteraction(
    sessionId: string,
    interactionId: string,
    decision: string,
    content: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  appendDiscussionInstruction(
    sessionId: string,
    content: string,
    target: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  pauseDiscussion(
    sessionId: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  resumeDiscussion(
    sessionId: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  retryDiscussionAgent(
    sessionId: string,
    agentId: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  reconvergeDiscussion(
    sessionId: string,
    clientSubmitId: string,
    callback: NativeCallback,
  ): void;
  attachHelperToTask(memberId: string, taskId: string, callback: NativeCallback): void;
  addHelper(callback: NativeCallback): void;
  editHelper(memberId: string, callback: NativeCallback): void;
  removeKnowledge(cardId: string, callback: NativeCallback): void;
  setTheme(presetId: string, mode: string, callback: NativeCallback): void;
  dashboardStats(days: number, callback: NativeCallback): void;
  usageStats(days: number, callback: NativeCallback): void;
  beginEvaluation(sessionId: string, criteriaJson: string, callback: NativeCallback): void;
  submitEvaluation(
    sessionId: string,
    status: string,
    resultsJson: string,
    summary: string,
    callback: NativeCallback,
  ): void;
  reworkRequest(sessionId: string, note: string, callback: NativeCallback): void;
  createReworkTask(sessionId: string, note: string, callback: NativeCallback): void;
  autoReview(sessionId: string, callback: NativeCallback): void;
};

declare global {
  interface Window {
    qt?: { webChannelTransport: unknown };
    QWebChannel?: new (
      transport: unknown,
      callback: (channel: { objects: { taskBridge: NativeBridge } }) => void,
    ) => void;
  }
}

export type SessionDeleteResult = {
  ok: boolean;
  error?: string;
  snapshot: Snapshot;
};

export type TaskBridgeClient = {
  chatModels(): Promise<ChatModelsReply>;
  selectChatModel(providerId: string, revision: string): Promise<ChatModelsReply>;
  subscribeChatModels(listener: (reply: ChatModelsReply) => void): () => void;
  openSettings(page: string, signal?: AbortSignal): Promise<SettingsReply>;
  subscribeWorkspaceNavigation(listener: (page: string) => void): () => void;
  native: boolean;
  subscribe(listener: (snapshot: Snapshot) => void): () => void;
  subscribeAgentEvents(listener: (event: AgentEvent) => void): () => void;
  snapshot(): Promise<Snapshot>;
  sessionDetail(sessionId: string): Promise<AgentSessionDetail | null>;
  toolExecutions(sessionId: string, before?: number, limit?: number): Promise<ToolExecutionPage | null>;
  artifacts(sessionId: string, before?: number, limit?: number): Promise<ArtifactPage | null>;
  artifactEvidence(sessionId: string, artifactId: string): Promise<ToolExecution | null>;
  verifyArtifact(sessionId: string, artifactId: string): Promise<ArtifactCheck>;
  artifactContent(sessionId: string, artifactId: string): Promise<ArtifactContent>;
  sessionUpdates(
    sessionId: string,
    afterVersion: number,
    limit?: number,
  ): Promise<AgentSessionUpdates | null>;
  listSessions(
    status?: string,
    kind?: string,
    includeChildren?: boolean,
    limit?: number,
  ): Promise<AgentSessionCard[]>;
  cancelSession(sessionId: string): Promise<SessionCancelResponse>;
  retrySession(sessionId: string, turnId: string, clientSubmitId: string): Promise<SessionInputResponse>;
  continueSession(
    sessionId: string,
    content: string,
    clientSubmitId: string,
  ): Promise<SessionInputResponse>;
  respondInteraction(
    sessionId: string,
    interactionId: string,
    decision: string,
    content: string,
    clientSubmitId: string,
  ): Promise<InteractionResponse>;
  appendDiscussionInstruction(
    sessionId: string,
    content: string,
    target: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  pauseDiscussion(
    sessionId: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  resumeDiscussion(
    sessionId: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  retryDiscussionAgent(
    sessionId: string,
    agentId: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  reconvergeDiscussion(
    sessionId: string,
    clientSubmitId: string,
  ): Promise<DiscussionControlResponse>;
  createTask(title: string, desc: string): Promise<Snapshot>;
  sendChat(text: string): Promise<ConfirmedTaskResponse>;
  slashCommands(name: string): Promise<SlashCommandsReply>;
  compactSession(sessionId: string, focus?: string): Promise<CompactSessionReply>;
  setDefaultPermissionPreset(preset: string): Promise<WorkspaceInfo>;
  workspaceInfo(): Promise<WorkspaceInfo>;
  chooseWorkspace(): Promise<WorkspaceInfo>;
  selectWorkspace(path: string): Promise<WorkspaceInfo>;
  createWorkspace(name: string, parentDir?: string): Promise<WorkspaceInfo>;
  pickWorkspaceParent(): Promise<WorkspaceParentReply>;
  startChat(text: string, root: string, preset: string, attachments?: AttachmentRefJson[]): Promise<ConfirmedTaskResponse>;
  continueSessionWithAttachments(sessionId: string, content: string, clientSubmitId: string, attachments?: AttachmentRefJson[]): Promise<SessionInputResponse>;
  uploadImage(dataUrl: string): Promise<UploadImageReply>;
  messageImage: LoadMessageImage;
  sessionPermissions(sessionId: string): Promise<FilePolicyReply>;
  setSessionPermissions(sessionId: string, preset: string, approval: string, revision: number): Promise<FilePolicyReply>;
  setSessionWorkspace(sessionId: string, path: string, revision: number): Promise<FilePolicyReply>;
  createConfirmedTask(title: string, desc: string, contract: TaskContract, runtimeKind?: string, workspaceRoot?: string, filePreset?: string): Promise<ConfirmedTaskResponse>;
  createPlannedTask(title: string, desc: string, contract: TaskContract, runtimeKind?: string, workspaceRoot?: string, filePreset?: string): Promise<ConfirmedTaskResponse>;
  reviewTaskPlan(taskId: string, revision: number, action: string, feedback: string): Promise<ConfirmedTaskResponse>;
  startTask(taskId: string): Promise<Snapshot>;
  stopTask(taskId: string): Promise<Snapshot>;
  removeTask(taskId: string): Promise<Snapshot>;
  deleteSession(sessionId: string): Promise<SessionDeleteResult>;
  attachHelperToTask(memberId: string, taskId: string): Promise<Snapshot>;
  addHelper(): Promise<Snapshot>;
  editHelper(memberId: string): Promise<Snapshot>;
  removeKnowledge(cardId: string): Promise<Snapshot>;
  setTheme(presetId: string, mode: string): Promise<Snapshot>;
  dashboardStats(days: number): Promise<DashboardStatsReply>;
  usageStats(days: number): Promise<UsageStatsReply>;
  providerBalances(refresh: boolean): Promise<BalancesReply>;
  beginEvaluation(
    sessionId: string,
    criteria: Array<string | { id?: string; label: string; required?: boolean }>,
  ): Promise<EvaluationResponse>;
  submitEvaluation(
    sessionId: string,
    status: string,
    results: Array<Record<string, unknown>>,
    summary: string,
  ): Promise<EvaluationResponse>;
  reworkRequest(sessionId: string, note: string): Promise<ReworkRequest>;
  createReworkTask(sessionId: string, note: string): Promise<ReworkResponse>;
  autoReview(sessionId: string): Promise<EvaluationResponse>;
};
