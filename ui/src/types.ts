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

export type TaskContract = { scope?: string; constraints?: string; acceptanceCriteria?: string[] };
export type ApprovedPlan = { revision: number; fingerprint: string; content: string; approvedAt: string };
export type TaskPlan = {
  revision: number; status: string; content?: string; feedback?: string; error?: string;
  workerActive?: boolean; sessionId?: string; history?: TaskPlan[];
};
export type ConfirmedTaskResponse = { result: { ok: boolean; taskId?: string; error?: string }; snapshot: Snapshot };
export type FilePolicy = {
  sessionId?: string; root: string; mode: 'read-only' | 'workspace-write' | 'danger-full-access';
  approval: 'ask' | 'never'; preset?: string; revision: number;
  enforcement: 'partial'; enforcementKind: 'application'; limitation: string;
  fullAccessAvailable: boolean;
  readScope?: 'workspace' | 'anywhere';
  networkTools?: 'configured' | 'blocked';
};
export type FilePolicyReply = { ok: boolean; policy?: FilePolicy; workspace?: WorkspaceInfo; error?: string };

export type WorkspaceItem = {
  id: string;
  name: string;
  path: string;
  exists?: boolean;
  isActive?: boolean;
};

/** 当前会话普通文件的读取与写入边界。 */
export type WorkspaceInfo = {
  ok: boolean;
  root?: string;
  name?: string;
  readScope?: string;
  fullAccessAvailable?: boolean;
  defaultPreset?: FilePolicy['mode'];
  workspaces?: WorkspaceItem[];
  defaultParent?: string;
  cancelled?: boolean;
  error?: string;
};

export type CompactSessionReply = {
  ok: boolean;
  compacted?: boolean;
  compactedMessages?: number;
  throughVersion?: number;
  beforeTokens?: number;
  afterTokens?: number;
  message?: string;
  error?: string;
};

export type WorkspaceParentReply = {
  ok: boolean;
  path?: string;
  cancelled?: boolean;
  error?: string;
};

export type Task = {
  planReview?: TaskPlan;
  taskContract?: TaskContract;
  assistantId?: string;
  assistantName?: string;
  id: string;
  title: string;
  desc: string;
  status: TaskStatus;
  result?: string;
  linkedCount?: number;
  linkedMembers?: LinkedMember[];
  running?: boolean;
  runtimeKind?: string;
  workspaceRoot?: string;
  filePreset?: string;
  sessionId?: string;
  origin?: string;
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

export type ReworkRequest = {
  taskContract?: TaskContract;
  ok: boolean;
  reason: string;
  sessionId: string;
  title?: string;
  desc?: string;
  memberIds?: string[];
  taskId?: string;
};

export type ReworkResponse = {
  result: ReworkRequest;
  snapshot: Snapshot;
};

export type AgentSessionCard = AgentSessionRecord & {
  /** Saved chat channel ("desktop", "qq", …); empty for tasks and discussions. */
  channel?: string;
  /** Origin recorded on the harness spec ("manual", "scheduler", "desk", …). */
  taskOrigin?: string;
  error?: string;
  errorReason?: 'provider_error' | 'network_error' | 'agent_error' | 'execution_error' | 'tool_budget' | 'tool_protocol' | 'question_timeout' | null;
  participants: AgentSessionParticipant[];
  participantCount: number;
  messageCount: number;
  latestVersion: number;
  latestTurnId?: string;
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

export type AttachmentRefJson = {
  attachmentId: string; mediaType: string; bytes: number;
  width: number; height: number; name?: string;
};

export type AgentSessionMessage = {
  attachments?: AttachmentRefJson[];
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

export type DurationEstimate = {
  turnId: string;
  lowerMs: number;
  upperMs: number;
  sampleCount: number;
};

export type AgentSessionTurn = {
  retry_of_turn_id?: string;
  id: string;
  session_id: string;
  agent_id?: string;
  client_submit_id?: string;
  status: string;
  started_at: string;
  completed_at?: string | null;
};

export type BusySendMode = 'queue' | 'steer';

export type QueueAction = 'edit' | 'remove' | 'steer';

export type AgentSessionCommand = {
  id: string;
  session_id: string;
  command_type: string;
  target_agent_id: string;
  content: string;
  status: string;
  delivery?: BusySendMode;
  attachments?: AttachmentRefJson[];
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
  type: 'confirmation' | 'question';
  status: string;
  title: string;
  message: string;
  risk: string;
  action: Record<string, unknown>;
  // Source, detection and destination notes; already appended to message.
  notes?: string[];
  maxLength?: number;
  approvalScope?: { tool: string; directory: string };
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

export type ToolExecution = {
  id: string;
  sequence: number;
  session_id: string;
  turn_id: string | null;
  call_id: string;
  tool_name: string;
  round_number: number;
  status: 'pending' | 'waiting' | 'running' | 'completed' | 'failed' | 'rejected' | 'skipped' | 'cancelled' | 'interrupted';
  arguments: unknown;
  result_summary: string;
  error: string;
  executed: boolean | null;
  duration_ms: number | null;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
};

export type ArtifactVerification = {
  status?: string; checkedAt?: string; message?: string; sha256?: string; sizeBytes?: number;
};
export type Artifact = {
  id: string; sequence: number; session_id: string; execution_id: string;
  turn_id?: string; tool_name?: string; presented?: boolean;
  workspace_root: string; path: string; sha256: string; size_bytes: number;
  mtime_ns: number; created_at: string; description?: string; verification: ArtifactVerification;
};
export type ArtifactPage = {
  sessionId: string; items: Artifact[]; total: number; hasMore: boolean; nextBefore: number;
};
export type ArtifactCheck = { ok: boolean; reason?: string; artifact?: Artifact };
export type ArtifactContent = ArtifactCheck & {
  text?: string; truncated?: boolean; totalChars?: number; decodeErrors?: boolean;
};

export type CommandJob = { id: string; turnId: string; status: string; output: string };

export type TurnThought = {
  turn_id: string;
  session_id: string;
  round_number: number;
  content: string;
  created_at?: string;
  updated_at?: string;
  streaming?: boolean;
};

export type TurnWidget = {
  id: string;
  session_id: string;
  turn_id: string;
  round_number: number;
  title: string;
  html: string;
  created_at: string;
};

export type ToolExecutionPage = {
  sessionId: string;
  jobs?: CommandJob[];
  thoughts?: TurnThought[];
  widgets?: TurnWidget[];
  items: ToolExecution[];
  total: number;
  hasMore: boolean;
  nextBefore: number;
};

export type TurnFileChange = {
  id: number; path: string; state: 'applied' | 'restoring' | 'undone';
  created: number; uncertain: number; mixed: number;
  syntaxStatus?: 'passed' | 'error' | 'unavailable' | null;
  syntaxLine?: number | null; syntaxMessage?: string | null;
};

export type TurnChangeResult = {
  ok: boolean; files?: TurnFileChange[]; settled?: boolean; diff?: string;
  error?: string; conflicts?: string[];
};

export type AgentSessionDetail = {
  fileChangeCounts?: Record<string, number>;
  durationEstimate?: DurationEstimate | null;
  compactionSummary?: string;
  filePolicy?: FilePolicy | null;
  filePolicyError?: string;
  harnessSpec?: { objective?: string; taskContract?: TaskContract; approvedPlan?: ApprovedPlan } | null;
  toolExecutions?: ToolExecutionPage;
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

export type InteractionDecision = 'approve' | 'approve_session' | 'approve_workspace' | 'reject' | 'revise' | 'answer';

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

/** 外观主题。由 Python 侧解析后下发——前端不做系统明暗判断，
 *  也不持有预设表、不重算派生色，避免两边各有一套真相。 */
export type ThemeState = {
  presetId: string;
  /** "Light" | "Dark" | "Auto" */
  mode: string;
  /** mode 已解析后的结果；Auto 的判定只在 Python 侧做一次。 */
  dark: boolean;
  brand: string;
  accent: string;
  /** 品牌派生色阶，由统一主题算法算好后下发。 */
  brandInk?: string;
  brandFill?: string;
  brandLine?: string;
  /** 主按钮填充，比 brandFill 实一些。 */
  brandSoft?: string;
};

export type Snapshot = {
  assistant?: {
    id: string;
    name: string;
    roleId: string;
    targetId: string;
    description: string;
    tint?: string;
  };
  schemaVersion?: number;
  helpers: Helper[];
  agentTargets?: AgentTarget[];
  tasks: Task[];
  agentSessions: AgentSessionSnapshot;
  workspace?: WorkspaceSnapshot;
  knowledge?: KnowledgeCard[];
  theme?: ThemeState;
  busySendMode?: BusySendMode;
};

export type Selection =
  | { type: 'helper'; id: string }
  | { type: 'task'; id: string }
  | { type: 'session'; id: string }
  | null;

/** 仪表盘：单个逻辑日的分桶。与 diary 的逻辑日口径一致（本地时间 04:00 分界）。 */
export type StatsDayBucket = {
  day: string;
  sessions: number;
  messages: number;
  toolCalls: number;
  toolFailures: number;
};

/** 单个工具的聚合。avgDurationMs 在无可用耗时时为 null。 */
export type StatsToolRow = {
  toolName: string;
  runs: number;
  failures: number;
  avgDurationMs: number | null;
};

export type DashboardStats = {
  generatedAt: string;
  days: number;
  totals: {
    sessions: number;
    messages: number;
    toolCalls: number;
    toolFailures: number;
  };
  series: StatsDayBucket[];
  tools: StatsToolRow[];
};

/** dashboardStats 的原始回包；stats 为 null 表示后端聚合失败。 */
export type DashboardStatsReply = {
  ok: boolean;
  reason?: string;
  stats: DashboardStats | null;
};

/** 一处用量聚合。cost 为 null 表示这段调用都没有可用的单价（不是花了 0 元）。 */
export type UsageBucket = {
  calls: number;
  promptTokens: number;
  completionTokens: number;
  cachedTokens: number;
  cacheReportedCalls?: number;
  cacheInputTokens?: number;
  cacheMissTokens?: number;
  reasoningTokens: number;
  cost: number | null;
};

/** day 是桶的起点：按天/按周为 YYYY-MM-DD，按小时为 YYYY-MM-DDTHH。 */
export type UsageDayBucket = UsageBucket & { day: string };
export type UsageBucketUnit = 'hour' | 'day' | 'week';

/** The model a reply named instead of the one asked for, and how often. */
export type ServedAs = { model: string; calls: number };

export type UsageModelRow = UsageBucket & {
  providerId: string;
  providerName: string;
  model: string;
  priced: boolean;
  /** Calls whose reply named a model at all; older records name none. */
  servedCalls?: number;
  /** Calls answered by another model than the one asked for. */
  swappedCalls?: number;
  servedAs?: ServedAs[];
  /** Every name the replies gave, swapped or not, most calls first (top five). */
  servedNames?: ServedAs[];
};

export type UsageSourceRow = UsageBucket & { source: string };

/** usageStats 的聚合结果，与 Python usage_overview 一一对应。 */
export type UsageStats = {
  generatedAt: string;
  days: number;
  /** 柱子的粒度：今天按小时，全部超过 60 天按周，其余按天。旧后端没有这个字段。 */
  bucket?: UsageBucketUnit;
  currency: string;
  totals: UsageBucket & { estimatedCalls: number; unpricedCalls: number; listPricedCalls?: number };
  /** 价从哪来：价表日期与美元汇率。旧后端或空库没有。 */
  prices?: { fetchedAt: string; cnyPerUsd: number; rateLearnt: boolean };
  series: UsageDayBucket[];
  byModel: UsageModelRow[];
  bySource: UsageSourceRow[];
  /** 最早一条记录的时间；null 表示库还是空的。 */
  firstRecordAt: string | null;
};

/** 一个账户的余额卡片，与 Python providers/balances.py 的 BalanceCard 一一对应。 */
export type BalanceCard = {
  id: string;
  /** 共用这个账户（同一地址与密钥）的服务名。 */
  names: string[];
  host: string;
  kind: 'official' | 'relay' | 'account';
  ok: boolean;
  text: string;
  amount: number | null;
  currency: string;
  parts: Array<{ label: string; text: string }>;
  /** 「账户余额」「令牌剩余」等口径说明。 */
  note: string;
  error: string;
  hint: string;
  checkedAt: string;
  /** 这次没查到（超时、限流），显示的是上次的值。 */
  stale: boolean;
};

export type BalancesReply = { ok: boolean; reason?: string; cards: BalanceCard[] };

export type UsageStatsReply = {
  ok: boolean;
  reason?: string;
  stats: UsageStats | null;
};

export type ScheduleKind = 'daily' | 'weekly' | 'interval';
export type ScheduledActionKind = 'task' | 'notify' | 'diary' | 'github_trending' | 'github_study';

export type ScheduledTrigger = {
  kind: ScheduleKind;
  at?: string;
  weekday?: number;
  everyMinutes?: number;
};

export type ScheduledAction = {
  kind: ScheduledActionKind;
  title?: string;
  body?: string;
  desc?: string;
  memberIds?: string[];
  days?: number;
  minStars?: number;
  count?: number;
  language?: string;
  speak?: boolean;
};

export type ScheduledJob = {
  id: string;
  name: string;
  enabled: boolean;
  schedule: ScheduledTrigger;
  action: ScheduledAction;
  lastRunAt: string;
  nextRunAt?: string;
  createdAt: string;
};

export type ScheduledJobDraft = {
  id?: string;
  name: string;
  enabled?: boolean;
  schedule: ScheduledTrigger;
  action: ScheduledAction;
};

export type ScheduledJobsReply = {
  ok: boolean;
  jobs: ScheduledJob[];
  job?: ScheduledJob;
  error?: string;
};

export type RunScheduledJobReply = {
  ok: boolean;
  kind?: ScheduledActionKind;
  jobs?: ScheduledJob[];
  taskId?: string;
  sessionId?: string;
  started?: boolean;
  message?: string;
  error?: string;
  snapshot?: Snapshot;
};

export type CompanionSoulHistoryItem = {
  id: string;
  createdAt: string;
  reason: string;
  portrait: string;
  chars: number;
  preview: string;
};

export type CompanionObservationItem = {
  id: string;
  createdAt: string;
  source: string;
  summary: string;
  reaction: string;
  expressionNote: string;
  score?: number;
};

export type CompanionCommentItem = {
  id: string;
  createdAt: string;
  bvid: string;
  message: string;
  score: number;
  status: 'draft' | 'posted';
  rpid?: string;
};

export type CompanionTimelineItem = {
  id: string;
  kind: 'video' | 'observation' | 'dynamic';
  timestamp: string;
  bvid?: string;
  url?: string;
  title: string;
  author?: string;
  cover?: string;
  duration?: string;
  views?: number;
  likes?: number;
  hasStoryboard?: boolean;
  visualSummary?: string;
  danmakuHotspots?: string[];
  myActions?: string[];
  dynamicText?: string;
  observations: CompanionObservationItem[];
  comments: CompanionCommentItem[];
};

export type CompanionDiaryItem = {
  day: string;
  path?: string;
  content: string;
};

export type CompanionBioClock = {
  enabled: boolean;
  activeStart: string;
  activeEnd: string;
  minIntervalMinutes: number;
  maxIntervalMinutes: number;
  maxDailySurfs: number;
  todaySurfCount: number;
  nextSurfAt: string;
  lastSurfAt: string;
  deferredReason: string;
  isSleepingNow: boolean;
};

export type CompanionLifeSettingsPatch = {
  commentMode?: 'auto' | 'draft';
  maxDailyComments?: number;
  preferredTopics?: string;
  bioEnabled?: boolean;
  activeStart?: string;
  activeEnd?: string;
  minIntervalMinutes?: number;
  maxIntervalMinutes?: number;
  maxDailySurfs?: number;
  rerollNext?: boolean;
};

export type CompanionLifeReply = {
  ok: boolean;
  error?: string;
  assistant?: {
    name: string;
    active: boolean;
    stage: string;
    soulPreview: string;
    soulContent: string;
    historyCount: number;
    history: CompanionSoulHistoryItem[];
  };
  vitals?: {
    isSurfing: boolean;
    activeSessionId: string;
    activeSessionTitle: string;
    surfJobId: string;
    surfJobEnabled: boolean;
    nextSurfAt: string;
    lastSurfAt: string;
    bioClock?: CompanionBioClock;
    mood: number;
    moodLabel: string;
    shareUrge: number;
    shareLabel: string;
    hasSessdata: boolean;
    sessdataSource: string;
    hasBiliJct: boolean;
    commentMode: 'draft' | 'auto' | string;
    preferredTopics: string;
    seenCount: number;
    todayWatchedCount: number;
    todayObservationCount: number;
    todayPostedCount: number;
    draftCommentCount: number;
    maxDailyComments: number;
  };
  timeline?: CompanionTimelineItem[];
  diaries?: CompanionDiaryItem[];
  todayLogicalDay?: string;
  hasTodayDiary?: boolean;
};

export type CompanionActionReply = {
  ok: boolean;
  alreadyRunning?: boolean;
  started?: boolean;
  written?: boolean;
  day?: string;
  taskId?: string;
  sessionId?: string;
  message?: string;
  error?: string;
  life?: CompanionLifeReply;
  snapshot?: Snapshot;
};

export type CompanionStoryboardReply = {
  ok: boolean;
  bvid?: string;
  dataUrl?: string;
  error?: string;
};
