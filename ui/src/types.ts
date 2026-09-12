export type Helper = {
  id: string;
  name: string;
  description?: string;
  instructions?: string;
  callConditions?: string[];
  profilePresetId?: string;
  profileRevision?: number;
  // Legacy projection for snapshots created before structured work profiles.
  persona?: string;
  tint?: string;
  avatar?: {
    kind?: string;
    path?: string;
  };
  avatarUrl?: string;
  providerId?: string;
};

export type LinkedMember = {
  id: string;
  name: string;
  tint?: string;
};

export type TaskStatus = 'pending' | 'running' | 'done' | 'error' | string;

export type Task = {
  id: string;
  title: string;
  desc: string;
  status: TaskStatus;
  result?: string;
  linkedCount?: number;
  linkedMembers?: LinkedMember[];
  running?: boolean;
};

export type AgentTargetCapabilities = {
  streaming: boolean;
  cancel: boolean;
  multiTurn: boolean;
  resume: boolean;
};

export type AgentTarget = {
  id: string;
  memberId: string;
  name: string;
  runtimeKind: string;
  providerId: string;
  defaultModel: string;
  enabled: boolean;
  capabilities: AgentTargetCapabilities;
  description?: string;
  instructions?: string;
  callConditions?: string[];
  profilePresetId?: string;
  profileRevision?: number;
  persona?: string;
  avatar: Record<string, unknown>;
  tint: string;
};

export type AgentSessionStatus =
  | 'running'
  | 'pausing'
  | 'paused'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | string;

export type AgentSessionParticipant = {
  id: string;
  name: string;
  providerId?: string;
  position?: number;
};

export type AgentSessionRecord = {
  id: string;
  workspace_id: string;
  kind: string;
  title: string;
  topic: string;
  agent_target_id: string;
  runtime_kind: string;
  provider_session_id: string;
  parent_session_id: string;
  parent_turn_id: string;
  root_session_id: string;
  handoff_id: string;
  status: AgentSessionStatus;
  created_at: string;
  updated_at: string;
  completed_at?: string | null;
};

export type AgentSessionCard = AgentSessionRecord & {
  error?: string;
  errorReason?: 'provider_error' | 'network_error' | 'agent_error' | 'execution_error' | null;
  participants: AgentSessionParticipant[];
  participantCount: number;
  messageCount: number;
  latestVersion: number;
  childCount: number;
  activeChildCount: number;
  handoffCount: number;
  activeHandoffCount: number;
  resourceCount: number;
  agentRunCount: number;
  activeAgentCount: number;
  cancellable?: boolean;
  commandCount?: number;
  pendingCommandCount?: number;
  pendingInteractionCount?: number;
  controllable?: boolean;
};

export type AgentSessionMessage = {
  id: string;
  session_id: string;
  turn_id?: string | null;
  version: number;
  agent_id?: string;
  role: string;
  kind: string;
  content: string;
  status: string;
  created_at: string;
};

export type AgentSessionTurn = {
  id: string;
  session_id: string;
  agent_id?: string;
  client_submit_id?: string;
  status: string;
  started_at: string;
  completed_at?: string | null;
};

export type AgentSessionCommand = {
  id: string;
  session_id: string;
  command_type: string;
  target_agent_id: string;
  content: string;
  status: string;
  client_submit_id: string;
  result: Record<string, unknown>;
  error: string;
  created_at: string;
  updated_at: string;
  applied_at?: string | null;
};

export type AgentPendingInteraction = {
  interactionId: string;
  sessionId: string;
  turnId: string;
  targetId: string;
  parentSessionId: string;
  rootSessionId: string;
  type: 'confirmation' | string;
  status: string;
  title: string;
  message: string;
  risk: string;
  action: Record<string, unknown>;
  createdAt: string;
};

export type AgentHandoff = {
  id: string;
  source_session_id: string;
  source_turn_id: string;
  target_id: string;
  target_session_id?: string | null;
  target_turn_id: string;
  client_submit_id: string;
  instruction: string;
  context: string;
  status: string;
  error: string;
  created_at: string;
  updated_at: string;
  completed_at?: string | null;
};

export type Handoff = AgentHandoff;

export type AgentSharedResource = {
  id: string;
  root_session_id: string;
  owner_session_id: string;
  kind: string;
  uri: string;
  label: string;
  metadata: Record<string, unknown>;
  created_at: string;
};

export type SharedResource = AgentSharedResource;

export type AgentEvent = {
  id: string;
  type: string;
  source: string;
  timestamp: string;
  payload: Record<string, unknown>;
};

export type AgentSessionCounts = {
  total: number;
  running: number;
  completed: number;
  failed: number;
  cancelled: number;
  byStatus: Record<string, number>;
  byKind: Record<string, number>;
};

export type AgentSessionSnapshot = {
  counts: AgentSessionCounts;
  sessions: AgentSessionCard[];
};

export type AgentSessionDetail = {
  session: AgentSessionRecord;
  cancellable?: boolean;
  controllable?: boolean;
  participants: AgentSessionParticipant[];
  turns: AgentSessionTurn[];
  commands: AgentSessionCommand[];
  pendingInteractions: AgentPendingInteraction[];
  children: AgentSessionRecord[];
  relatedSessions: AgentSessionRecord[];
  handoffs: AgentHandoff[];
  resources: AgentSharedResource[];
  messages: AgentSessionMessage[];
  paging: {
    afterVersion: number;
    nextVersion: number;
    latestVersion: number;
    hasMore: boolean;
  };
  counts: {
    participants: number;
    turns: number;
    messages: number;
    children: number;
    relatedSessions: number;
    handoffs: number;
    resources: number;
    commands: number;
    pendingInteractions: number;
  };
};

export type AgentSessionUpdates = {
  sessionId: string;
  status: AgentSessionStatus;
  updatedAt?: string | null;
  messages: AgentSessionMessage[];
  nextVersion: number;
  latestVersion: number;
  hasMore: boolean;
};

export type SessionCancelResult = {
  ok: boolean;
  reason: string;
  sessionId: string;
  status?: string;
  error?: string;
  turnIds?: string[];
};

export type SessionCancelResponse = {
  result: SessionCancelResult;
  snapshot: Snapshot;
};

export type SessionInputResult = {
  ok: boolean;
  reason: string;
  sessionId: string;
  execution?: {
    sessionId?: string;
    turnId?: string;
    targetId?: string;
    runtimeKind?: string;
    duplicate?: boolean;
    runtimeStarted?: boolean;
  };
};

export type SessionInputResponse = {
  result: SessionInputResult;
  snapshot: Snapshot;
};

export type InteractionDecision = 'approve' | 'reject' | 'revise';

export type InteractionResponseResult = {
  ok: boolean;
  reason: string;
  sessionId: string;
  interactionId?: string;
  decision?: InteractionDecision;
  duplicate?: boolean;
};

export type InteractionResponse = {
  result: InteractionResponseResult;
  snapshot: Snapshot;
};

export type DiscussionControlResult = {
  ok: boolean;
  reason: string;
  sessionId: string;
  duplicate?: boolean;
  commandId?: string;
  command?: AgentSessionCommand;
};

export type DiscussionControlResponse = {
  result: DiscussionControlResult;
  snapshot: Snapshot;
};

// 决策卡：主桌宠整理多 Agent 结果后的结构化沉淀。
export type KnowledgeCard = {
  id: string;
  title: string;
  topic: string;
  conclusion: string;
  evidence: string;
  risks: string;
  next: string;
  raw: string;
  sessionId: string;
  participants: string[];
  status: string;
  createdAt: string;
  usedCount: number;
  lastUsedAt: string | null;
};

export type WorkspaceFact = {
  sessionId: string;
  status: AgentSessionStatus;
  active: boolean;
  terminal: boolean;
  needsAttention: boolean;
  attentionReasons: string[];
  location: 'discussion_table' | 'archive' | string;
  messageVersion: number;
  updatedAt?: string | null;
};

export type WorkspaceArtifact = {
  id: string;
  type: 'discussion_card' | 'attention_badge' | string;
  location: 'discussion_table' | 'archive' | 'attention' | string;
  sessionId: string;
  title?: string;
  topic?: string;
  status?: AgentSessionStatus;
  participants?: AgentSessionParticipant[];
  participantCount?: number;
  messageCount?: number;
  latestVersion?: number;
  latestPreview?: string;
  needsAttention?: boolean;
  reasons?: string[];
  updatedAt?: string | null;
};

export type WorkspaceSnapshot = {
  schemaVersion: number;
  // Opaque snapshot token; message synchronization uses per-session versions.
  version: string;
  facts: {
    sessionCount: number;
    runningCount: number;
    attentionCount: number;
    hasRunning: boolean;
    hasAttention: boolean;
    sessions: WorkspaceFact[];
  };
  artifacts: {
    discussionTable: WorkspaceArtifact[];
    archive: WorkspaceArtifact[];
    attention: WorkspaceArtifact[];
  };
};

export type Snapshot = {
  schemaVersion?: number;
  helpers: Helper[];
  agentTargets?: AgentTarget[];
  tasks: Task[];
  agentSessions: AgentSessionSnapshot;
  workspace?: WorkspaceSnapshot;
  knowledge?: KnowledgeCard[];
};

export type Selection =
  | { type: 'helper'; id: string }
  | { type: 'task'; id: string }
  | { type: 'session'; id: string }
  | null;
