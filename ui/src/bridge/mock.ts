import type {
  AgentEvent,
  FilePolicy,
  AgentSessionCard,
  AgentSessionCommand,
  AgentSessionCounts,
  AgentSessionDetail,
  AgentSessionMessage,
  AgentSessionUpdates,
  AgentSessionTurn,
  AgentTarget,
  DiscussionControlResponse,
  DashboardStats,
  Helper,
  InteractionResponse,
  KnowledgeCard,
  ReworkRequest,
  ReworkResponse,
  SessionCancelResponse,
  SessionInputResponse,
  Snapshot,
  Task,
  UsageStats,
  BalanceCard,
} from '../types';

import type {TaskContract, ScheduledJob, ScheduledJobDraft} from '../types';
import {taskContractDraft} from '../lib/task-contract';
import type {NativeBridge, NativeCallback, AttachmentRefJson} from './types';
import {asJson, parseJson} from './parse';

// ══════════════════════════════════════════════
//  Mock bridge:浏览器预览。带一个「讨论逐轮推进模拟器」,
//  让编排舞台在没有 Python 后端时也能演出完整节奏。
// ══════════════════════════════════════════════

const sampleHelpers: Helper[] = [
  {
    id: 'helper-general',
    name: '通用帮手',
    description: '处理没有明确专业归属的委托，负责统筹目标和边界。',
    instructions: '先确认目标、约束和期望产出，再拆出最小可执行步骤。',
    callConditions: ['任务没有明确专业归属时', '需要统筹最终结果时'],
    profilePresetId: 'general',
    profileRevision: 1,
    persona: '处理没有明确专业归属的委托，负责统筹目标和边界。',
    tint: '#8db8ff',
  },
  {
    id: 'helper-research',
    name: '资料帮手',
    description: '负责查找、整理和对比资料，说明来源与限制。',
    instructions: '区分事实、假设和待验证信息，无法验证的内容不能当作事实。',
    callConditions: ['需要查找或核对资料时', '结论需要来源和证据时'],
    profilePresetId: 'research',
    profileRevision: 1,
    persona: '负责查找、整理和对比资料，说明来源与限制。',
    tint: '#e7bd70',
  },
  {
    id: 'helper-execute',
    name: '执行帮手',
    description: '负责把明确委托推进成具体、可验证的产出。',
    instructions: '优先交付可直接使用的结果，完成后说明验证结果和遗留风险。',
    callConditions: ['目标和边界已经明确时', '方案需要实施和验证时'],
    profilePresetId: 'execution',
    profileRevision: 1,
    persona: '负责把明确委托推进成具体、可验证的产出。',
    tint: '#79c99e',
  },
];

const sampleAgentTargets: AgentTarget[] = sampleHelpers.map((helper) => ({
  id: `mock-target-${helper.id}`,
  memberId: helper.id,
  name: helper.name,
  runtimeKind: 'chat_api',
  providerId: helper.providerId || 'mock',
  defaultModel: 'mock-preview',
  enabled: true,
  capabilities: {
    streaming: true,
    cancel: true,
    multiTurn: true,
    resume: true,
  },
  description: helper.description || helper.persona || '',
  instructions: helper.instructions || '',
  callConditions: helper.callConditions || [],
  profilePresetId: helper.profilePresetId || 'custom',
  profileRevision: helper.profileRevision || 1,
  persona: helper.persona || '',
  avatar: helper.avatar || {},
  tint: helper.tint || '',
}));

sampleAgentTargets.unshift({
  id: 'agent-target-personai-pet', memberId: 'pet', name: '桌宠', runtimeKind: 'chat_api',
  providerId: '', defaultModel: 'mock-preview', enabled: true,
  capabilities: { streaming: true, cancel: true, multiTurn: true, resume: true },
  avatar: {}, tint: '#d9a94b',
});

let sampleTasks: Task[] = [
  {
    id: 'task-preview',
    title: '整理本地模型接入方案',
    desc: '比较可用方案,整理风险和下一步实施顺序。',
    status: 'pending',
    linkedCount: 3,
    linkedMembers: sampleHelpers.map((h) => ({ id: h.id, name: h.name, tint: h.tint })),
    running: false,
  },
];

let mockScheduledJobs: ScheduledJob[] = [
  {
    id: 'job-seed-diary',
    name: '每天写日记',
    enabled: true,
    schedule: { kind: 'daily', at: '23:20' },
    action: { kind: 'diary' },
    lastRunAt: '',
    nextRunAt: '2026-11-26T23:20:00',
    createdAt: '2026-11-25T20:00:00',
  },
  {
    id: 'job-seed-water',
    name: '久坐喝水提醒',
    enabled: true,
    schedule: { kind: 'interval', everyMinutes: 60 },
    action: { kind: 'notify', title: '起身活动一下', body: '已经专注一小时啦，喝口水休息两分钟吧~' },
    lastRunAt: '',
    nextRunAt: '2026-11-26T11:30:00',
    createdAt: '2026-11-25T20:00:00',
  },
];

type MockSession = AgentSessionCard & {
  _taskContract?: TaskContract;
  _messages: AgentSessionMessage[];
  _turns: AgentSessionTurn[];
  _commands?: AgentSessionCommand[];
  _retryQueue?: Array<{ agentId: string; commandId: string }>;
  _reconvergeCommandIds?: string[];
};

function nowIso(): string {
  return new Date().toISOString();
}

const seededSummary =
  '结论:桌宠空间只保留一个主桌宠身份,能力帮手按任务参与并由主桌宠统一交付。\n' +
  '关键依据:Agent Session 已统一提供快照、增量消息与运行状态,界面不需要再维护模式或独立人格。\n' +
  '风险/取舍:如果继续把帮手包装成私聊对象,用户会误以为它们拥有独立长期关系。\n' +
  '下一步:让会话列表、消息流和档案柜统一使用任务状态与能力帮手语义。';

// 知识库种子卡：模拟主桌宠整理一场 mock 协作后沉淀的决策。
let mockKnowledge: KnowledgeCard[] = [
  {
    id: 'dec-seed-arch',
    title: '统一主桌宠会话适配',
    topic: '确认主桌宠、能力帮手与任务状态的产品边界。',
    conclusion: '主桌宠保持一套长期人设，能力帮手只提供结构化工作结果。',
    evidence: '会话快照、版本增量和运行状态已经由统一服务提供。',
    risks: '把能力帮手包装成私聊对象会重新引入多人格误解。',
    next: '继续统一会话列表、消息流和档案柜的用户语义。',
    raw: '结论:主桌宠保持统一身份…(种子示例)',
    sessionId: 'session-seed-done',
    participants: ['通用帮手', '执行帮手'],
    status: 'adopted',
    createdAt: '2026-07-16T08:08:00.000Z',
    usedCount: 1,
    lastUsedAt: '2026-07-18T10:00:00.000Z',
  },
  {
    id: 'dec-seed-art',
    title: '房间美术方向',
    topic: '像素 tileset 还是 3D。',
    conclusion: '保持 2D 像素,用本地 pixel-office 素材升级质感。',
    evidence: '素材本地已有且与角色同风格;3D 需重写渲染层。',
    risks: 'LimeZu 高档素材授权灰色,不随仓库分发。',
    next: '需要更高质感时由用户自行下载 LimeZu 后接入。',
    raw: '结论:保持 2D 像素…(种子示例)',
    sessionId: 'session-seed-art',
    participants: ['资料帮手'],
    status: 'adopted',
    createdAt: '2026-07-18T09:00:00.000Z',
    usedCount: 0,
    lastUsedAt: null,
  },
];

const MOCK_WORKSPACE_A = 'E:\\mock-workspace\\personai';
const MOCK_WORKSPACE_B = 'E:\\mock-workspace\\another-project';
const MOCK_WORKSPACES_PARENT = 'E:\\mock-workspace';
let mockWorkspaceRoot = MOCK_WORKSPACE_A;
const mockWorkspaces = [
  { id: 'demo', name: 'demo-project', path: MOCK_WORKSPACE_A, exists: true },
  { id: 'another', name: 'another-project', path: MOCK_WORKSPACE_B, exists: true },
];
const mockFilePolicies = new Map<string, FilePolicy>();

function mockFilePolicy(sessionId: string): FilePolicy {
  let policy = mockFilePolicies.get(sessionId);
  if (!policy) {
    policy = { root: MOCK_WORKSPACE_A, mode: 'read-only', approval: 'ask', preset: 'read-only',
      revision: 1, enforcement: 'partial', enforcementKind: 'application',
      limitation: '仅注册文件工具的软件层校验；没有操作系统隔离。', fullAccessAvailable: false };
    mockFilePolicies.set(sessionId, policy);
  }
  return policy;
}

let mockDefaultPreset: FilePolicy['mode'] = 'workspace-write';

function mockWorkspaceInfo() {
  const name = mockWorkspaceRoot.split(/[\\/]/).filter(Boolean).pop() || mockWorkspaceRoot;
  return {
    root: mockWorkspaceRoot,
    name,
    readScope: 'anywhere',
    fullAccessAvailable: false,
    defaultPreset: mockDefaultPreset,
    defaultParent: MOCK_WORKSPACES_PARENT,
    workspaces: mockWorkspaces.map(item => ({ ...item, isActive: item.path === mockWorkspaceRoot })),
  };
}

let mockSessions: MockSession[] = [
  {
    id: 'session-seed-done',
    workspace_id: '',
    kind: 'discussion',
    title: '统一主桌宠会话适配',
    topic: '确认主桌宠、能力帮手与任务状态的产品边界。',
    agent_target_id: '',
    runtime_kind: '',
    provider_session_id: '',
    parent_session_id: '',
    parent_turn_id: '',
    root_session_id: 'session-seed-done',
    handoff_id: '',
    status: 'completed',
    created_at: '2026-07-16T08:00:00.000Z',
    updated_at: '2026-07-16T08:08:00.000Z',
    completed_at: '2026-07-16T08:08:00.000Z',
    participants: [
      { id: 'helper-general', name: '通用帮手', providerId: 'default', position: 0 },
      { id: 'helper-execute', name: '执行帮手', providerId: 'local', position: 1 },
    ],
    participantCount: 2,
    messageCount: 3,
    latestVersion: 3,
    childCount: 2,
    activeChildCount: 0,
    handoffCount: 0,
    activeHandoffCount: 0,
    resourceCount: 0,
    agentRunCount: 2,
    activeAgentCount: 0,
    cancellable: false,
    _turns: [],
    _messages: [
      {
        id: 'seed-m1', session_id: 'session-seed-done', version: 1, agent_id: 'helper-execute',
        role: 'assistant', kind: 'speaker', status: 'completed',
        content: '会话服务负责运行状态与增量消息，界面只消费统一契约。', created_at: '2026-07-16T08:04:00.000Z',
      },
      {
        id: 'seed-m2', session_id: 'session-seed-done', version: 2, agent_id: 'helper-general',
        role: 'assistant', kind: 'speaker', status: 'completed',
        content: '能力帮手不维护独立人格，结果应由主桌宠整理后统一交付。', created_at: '2026-07-16T08:06:00.000Z',
      },
      {
        id: 'seed-m3', session_id: 'session-seed-done', version: 3, agent_id: '',
        role: 'moderator', kind: 'summary', status: 'completed',
        content: seededSummary, created_at: '2026-07-16T08:08:00.000Z',
      },
    ],
  },
  {
    id: 'session-seed-agent',
    workspace_id: '',
    kind: 'agent',
    title: '方案复核',
    topic: '复核讨论方案中的边界与遗漏。',
    agent_target_id: 'mock-target-helper-general',
    runtime_kind: 'chat_api',
    provider_session_id: '',
    parent_session_id: '',
    parent_turn_id: '',
    root_session_id: 'session-seed-agent',
    handoff_id: '',
    status: 'completed',
    created_at: '2026-07-16T09:00:00.000Z',
    updated_at: '2026-07-16T09:03:00.000Z',
    completed_at: '2026-07-16T09:03:00.000Z',
    participants: [
      { id: 'helper-general', name: '通用帮手', providerId: 'default', position: 0 },
    ],
    participantCount: 1,
    messageCount: 2,
    latestVersion: 2,
    childCount: 0,
    activeChildCount: 0,
    handoffCount: 0,
    activeHandoffCount: 0,
    resourceCount: 0,
    agentRunCount: 0,
    activeAgentCount: 0,
    cancellable: false,
    _turns: [],
    _messages: [
      {
        id: 'seed-agent-m1',
        session_id: 'session-seed-agent',
        version: 1,
        agent_id: 'helper-general',
        role: 'user',
        kind: 'prompt',
        status: 'completed',
        content: '检查当前方案是否遗漏关键边界。',
        created_at: '2026-07-16T09:00:00.000Z',
      },
      {
        id: 'seed-agent-m2',
        session_id: 'session-seed-agent',
        version: 2,
        agent_id: 'helper-general',
        role: 'assistant',
        kind: 'assistant',
        status: 'completed',
        content: '当前主要遗漏是失败恢复和用户干预入口。',
        created_at: '2026-07-16T09:03:00.000Z',
      },
    ],
  },
];

// ── 一个极简事件发射器,冒充 QWebChannel 的 snapshotChanged ──
class MockSignal {
  private listeners = new Set<NativeCallback>();
  connect(cb: NativeCallback) {
    this.listeners.add(cb);
  }
  disconnect(cb: NativeCallback) {
    this.listeners.delete(cb);
  }
  emit(payload: string) {
    for (const cb of this.listeners) cb(payload);
  }
}

function speakerLine(helper: { id: string; name: string }, round: number): string {
  const lines: Record<string, string[]> = {
    'helper-research': [
      '已梳理本地服务、命令行、内嵌三种接入路径,正在核对部署差异。',
      '补充:内嵌方案在离线场景更稳,但升级要连带发版。',
    ],
    'helper-general': [
      '建议把模型调用收敛到服务层,房间只消费统一的任务与会话状态。',
      '边界上,provider 配置应与房间解耦,便于以后接入更多帮手。',
    ],
    'helper-execute': [
      '可落地顺序:先服务层封装 → 再补接入契约测试 → 最后灰度切换。',
      '风险点是并发会话的取消传播,需要一个统一的 cancel 通道。',
    ],
  };
  const arr = lines[helper.id] || [`从${helper.name}的角度补充了一个推进点。`];
  return arr[Math.min(round, arr.length - 1)];
}

/** 浏览器回退用的预设色。真机走 Python 下发（theme_presets.snapshot_theme），
 *  这里只为 dev 模式能看出切换效果——所以浅深两套都要有，
 *  否则切深色时会回退到 styles.css 里按浅色调的派生色（会出现刺眼的浅色高亮）。 */
const MOCK_PRESET_COLORS: Record<
  string,
  { light: { brand: string; accent: string }; dark: { brand: string; accent: string } }
> = {
  personai: { light: { brand: '#3b82f6', accent: '#8a7bd8' }, dark: { brand: '#60a5fa', accent: '#a78bfa' } },
  kolo: { light: { brand: '#EA5252', accent: '#9C6ADE' }, dark: { brand: '#E05252', accent: '#A07BE0' } },
  sakura: { light: { brand: '#FF9BB3', accent: '#7986CB' }, dark: { brand: '#F06292', accent: '#5C6BC0' } },
  aqua: { light: { brand: '#5D9CEC', accent: '#EC87C0' }, dark: { brand: '#4A89DC', accent: '#D770AD' } },
  matcha: { light: { brand: '#66BB6A', accent: '#FFB74D' }, dark: { brand: '#4CAF50', accent: '#FFA726' } },
  lilac: { light: { brand: '#9575CD', accent: '#4DB6AC' }, dark: { brand: '#7E57C2', accent: '#26A69A' } },
};

/** 把 hex 往 base 上混，与 Python theme_presets.blend 同算法。 */
function mixColor(color: string, alpha: number, base: string): string {
  const parse = (value: string): [number, number, number] | null => {
    const text = value.trim().replace('#', '');
    const full = text.length === 3 ? text.split('').map((c) => c + c).join('') : text;
    if (full.length !== 6 || !/^[0-9a-f]{6}$/i.test(full)) return null;
    return [
      parseInt(full.slice(0, 2), 16),
      parseInt(full.slice(2, 4), 16),
      parseInt(full.slice(4, 6), 16),
    ];
  };
  const from = parse(color);
  const to = parse(base);
  if (!from || !to) return color;
  const mix = (a: number, b: number) => Math.round(a * alpha + b * (1 - alpha));
  return (
    '#' +
    [mix(from[0], to[0]), mix(from[1], to[1]), mix(from[2], to[2])]
      .map((v) => v.toString(16).padStart(2, '0'))
      .join('')
  );
}

function prefersDark(): boolean {
  try {
    return !!window.matchMedia?.('(prefers-color-scheme: dark)').matches;
  } catch {
    return false;
  }
}

/** 浏览器回退用的假统计：形状与 Python stats_overview 一致，
 *  数值是确定的伪随机，便于 dev 模式下看折线图的渲染效果。 */
function mockStats(days: number, sessionCount: number): DashboardStats {
  const total = Math.max(1, Math.min(days, 30));
  const series = Array.from({ length: total }, (_, index) => {
    const date = new Date();
    date.setDate(date.getDate() - (total - 1 - index));
    const wave = Math.sin(index / 2) + 1;
    return {
      day: date.toISOString().slice(0, 10),
      sessions: Math.round(wave),
      messages: Math.round(wave * 6),
      toolCalls: Math.round(wave * 8),
      toolFailures: index % 4 === 0 ? 1 : 0,
    };
  });
  return {
    generatedAt: new Date().toISOString(),
    days: total,
    totals: {
      sessions: sessionCount,
      messages: series.reduce((sum, item) => sum + item.messages, 0),
      toolCalls: series.reduce((sum, item) => sum + item.toolCalls, 0),
      toolFailures: series.reduce((sum, item) => sum + item.toolFailures, 0),
    },
    series,
    tools: [
      { toolName: 'web_search', runs: 12, failures: 1, avgDurationMs: 2100 },
      { toolName: 'list_files', runs: 8, failures: 0, avgDurationMs: 12 },
      { toolName: 'web_fetch', runs: 3, failures: 2, avgDurationMs: 1800 },
    ],
  };
}

/** 浏览器回退用的假用量：形状与 Python usage_overview 一致。 */
function mockBalances(): BalanceCard[] {
  const at = new Date().toISOString();
  const card = (over: Partial<BalanceCard>): BalanceCard => ({
    id: '', names: [], host: '', kind: 'official', ok: true, text: '', amount: null, currency: '', parts: [],
    note: '', error: '', hint: '', checkedAt: at, stale: false, ...over,
  });
  return [
    card({ id: 'p_mock_deepseek', names: ['DeepSeek'], host: 'api.deepseek.com', text: '¥86.40', amount: 86.4, currency: 'CNY' }),
    card({ id: 'p_mock_relay', names: ['中转站'], host: 'relay.example.com', kind: 'relay', text: '$23.75', amount: 23.75, currency: 'USD', note: '账户余额' }),
    card({ id: 'p_mock_unlimited', names: ['另一个中转'], host: 'api.example.net', kind: 'relay', ok: false,
      error: '这个令牌不限额度，按令牌查不到账户余额', hint: '在「设置 → 模型 → 余额查询」里填这个站的访问令牌和用户 ID（站点「个人设置」里能找到）' }),
  ];
}

function mockUsage(days: number): UsageStats {
  const total = Math.max(1, Math.min(days, 30));
  const series = Array.from({ length: total }, (_, index) => {
    const date = new Date();
    date.setDate(date.getDate() - (total - 1 - index));
    const wave = Math.sin(index / 2) + 1.6;
    const promptTokens = Math.round(wave * 12000);
    const completionTokens = Math.round(wave * 3000);
    return {
      day: date.toISOString().slice(0, 10),
      calls: Math.round(wave * 6),
      promptTokens,
      completionTokens,
      cachedTokens: Math.round(promptTokens * 0.4),
      reasoningTokens: Math.round(completionTokens * 0.2),
      cost: Number(((promptTokens * 0.8 + completionTokens * 2) / 1e6 * 7).toFixed(4)),
    };
  });
  const sum = (pick: (item: (typeof series)[number]) => number) =>
    series.reduce((acc, item) => acc + pick(item), 0);
  return {
    generatedAt: new Date().toISOString(),
    days: total,
    currency: 'CNY',
    totals: {
      calls: sum((item) => item.calls),
      promptTokens: sum((item) => item.promptTokens),
      completionTokens: sum((item) => item.completionTokens),
      cachedTokens: sum((item) => item.cachedTokens),
      reasoningTokens: sum((item) => item.reasoningTokens),
      cost: Number(sum((item) => item.cost ?? 0).toFixed(4)),
      estimatedCalls: 2,
      unpricedCalls: 3,
    },
    series,
    byModel: [
      {
        providerId: 'p_mock_deepseek', providerName: 'DeepSeek', model: 'deepseek-v4-pro',
        priced: true, calls: 24, promptTokens: 182400, completionTokens: 46800,
        cachedTokens: 71000, reasoningTokens: 9100, cost: 1.2374,
      },
      {
        providerId: 'p_mock_grok', providerName: '中转', model: 'grok-4.5',
        priced: false, calls: 9, promptTokens: 44200, completionTokens: 12300,
        cachedTokens: 0, reasoningTokens: 0, cost: null,
      },
    ],
    bySource: [
      { source: 'desktop', calls: 18, promptTokens: 121000, completionTokens: 30400, cachedTokens: 52000, reasoningTokens: 6400, cost: 0.9124 },
      { source: 'task', calls: 8, promptTokens: 63400, completionTokens: 15200, cachedTokens: 19000, reasoningTokens: 2700, cost: 0.325 },
      { source: 'diary', calls: 4, promptTokens: 31200, completionTokens: 8100, cachedTokens: 0, reasoningTokens: 0, cost: null },
      { source: 'memory', calls: 3, promptTokens: 11000, completionTokens: 5400, cachedTokens: 0, reasoningTokens: 0, cost: null },
    ],
    firstRecordAt: new Date(Date.now() - total * 86400000).toISOString(),
  };
}

export function createMockBridge(): NativeBridge {
  const reasoning = new Map<string, { effort: string; revision: number }>();
  const signal = new MockSignal();
  const eventSignal = new MockSignal();
  const modelSignal = new MockSignal();
  const balanceSignal = new MockSignal();
  let modelVersion = 1;
  const modelChoices = [
    { id: 'preview-default', name: '预览服务', model: 'chat-default' },
    { id: 'preview-fast', name: '预览服务', model: 'chat-fast' },
  ];
  let selectedModel = modelChoices[0];
  const modelReply = () => ({ ok: true, selection: { revision: String(modelVersion),
    selectedProviderId: selectedModel.id, current: selectedModel, choices: modelChoices } });
  let simTimers: ReturnType<typeof setTimeout>[] = [];
  let eventSequence = 0;
  const mockTheme = { presetId: 'personai', mode: 'Auto' };
  const currentSnapshot = (): Snapshot => ({
    schemaVersion: 2,
    assistant: { id: 'pet', name: '桌宠', roleId: '', targetId: 'agent-target-personai-pet',
      description: '你的桌宠助手', tint: '#d9a94b' },
    helpers: sampleHelpers,
    agentTargets: sampleAgentTargets,
    tasks: sampleTasks,
    agentSessions: { counts: computeCounts(), sessions: mockSessions.map(stripInternal) },
    knowledge: mockKnowledge,
    theme: (() => {
      const dark = mockTheme.mode === 'Dark' || (mockTheme.mode === 'Auto' && prefersDark());
      const preset = MOCK_PRESET_COLORS[mockTheme.presetId] || MOCK_PRESET_COLORS.personai;
      const palette = dark ? preset.dark : preset.light;
      const base = dark ? '#24232a' : '#fffdf9';
      return {
        presetId: mockTheme.presetId,
        mode: mockTheme.mode,
        dark,
        brand: palette.brand,
        accent: palette.accent,
        brandInk: dark
          ? mixColor(palette.brand, 0.6, '#ffffff')
          : mixColor(palette.brand, 0.8, '#000000'),
        brandFill: mixColor(palette.brand, dark ? 0.16 : 0.1, base),
        brandLine: mixColor(palette.brand, dark ? 0.42 : 0.32, base),
        brandSoft: mixColor(palette.brand, dark ? 0.34 : 0.26, base),
      };
    })(),
  });
  const snapshotStr = () => asJson(currentSnapshot());
  const publish = () => signal.emit(snapshotStr());
  const targetIdForMember = (memberId: string): string =>
    sampleAgentTargets.find((target) => target.memberId === memberId)?.id || '';
  const publishAgentEvent = (
    type: string,
    payload: Record<string, unknown>,
  ): void => {
    eventSequence += 1;
    const event: AgentEvent = {
      id: `mock-event-${eventSequence}`,
      type,
      source: 'mock_bridge',
      timestamp: nowIso(),
      payload,
    };
    eventSignal.emit(asJson(event));
  };

  const sessionIsActive = (status: string): boolean =>
    ['running', 'pausing', 'paused'].includes(status);

  function commandsFor(session: MockSession): AgentSessionCommand[] {
    if (!session._commands) session._commands = [];
    return session._commands;
  }

  function createMockCommand(
    session: MockSession,
    commandType: string,
    clientSubmitId: string,
    targetAgentId = '',
    content = '',
  ): { command: AgentSessionCommand; duplicate: boolean } {
    const existing = commandsFor(session).find(
      (command) => command.client_submit_id === clientSubmitId,
    );
    if (existing) return { command: existing, duplicate: true };
    const now = nowIso();
    const command: AgentSessionCommand = {
      id: `mock-command-${session.id}-${commandsFor(session).length + 1}`,
      session_id: session.id,
      command_type: commandType,
      target_agent_id: targetAgentId,
      content,
      status: 'pending',
      client_submit_id: clientSubmitId,
      result: {},
      error: '',
      created_at: now,
      updated_at: now,
      applied_at: null,
    };
    commandsFor(session).push(command);
    bump(session);
    return { command, duplicate: false };
  }

  function finishMockCommand(
    session: MockSession,
    commandId: string,
    status = 'completed',
    result: Record<string, unknown> = {},
    error = '',
  ): void {
    if (!commandId) return;
    const command = commandsFor(session).find((item) => item.id === commandId);
    if (!command) return;
    command.status = status;
    command.result = result;
    command.error = error;
    command.updated_at = nowIso();
    command.applied_at = command.updated_at;
    bump(session);
  }

  function computeCounts(): AgentSessionCounts {
    const byStatus: Record<string, number> = {};
    const byKind: Record<string, number> = {};
    mockSessions.forEach((s) => {
      byStatus[s.status] = (byStatus[s.status] || 0) + 1;
      byKind[s.kind] = (byKind[s.kind] || 0) + 1;
    });
    return {
      total: mockSessions.length,
      running: byStatus.running || 0,
      completed: byStatus.completed || 0,
      failed: byStatus.failed || 0,
      cancelled: byStatus.cancelled || 0,
      byStatus,
      byKind,
    };
  }

  function stripInternal(s: MockSession): AgentSessionCard {
    const {
      _messages,
      _turns,
      _commands,
      _retryQueue,
      _reconvergeCommandIds,
      _taskContract,
      ...card
    } = s;
    void _messages;
    void _turns;
    void _commands;
    void _retryQueue;
    void _reconvergeCommandIds;
    void _taskContract;
    return card;
  }

  function buildRework(s: MockSession, note: string): ReworkRequest {
    const latestOutput =
      [...s._messages].reverse().find((m) => m.kind === 'summary')?.content ||
      [...s._messages].reverse().find((m) => m.role === 'assistant')?.content ||
      '';
    const parts = [`【原要求】\n${s.topic || s.title || '（未记录）'}`];
    if (latestOutput) parts.push(`【上次结果】\n${latestOutput}`);
    if (note.trim()) parts.push(`【补充要求】\n${note.trim()}`);
    parts.push('【本次要求】\n请结合补充要求修正后重新交付，已经完成的部分保持不变。');
    return {
      ok: true,
      reason: 'rework_ready',
      taskContract: s._taskContract,
      sessionId: s.id,
      title: `返工：${(s.title || s.topic || '未命名委托').replace(/^(返工|重试)：/, '')}`,
      desc: parts.join('\n\n'),
      memberIds: s.participants.map((p) => p.id),
    };
  }

  function bump(s: MockSession) {
    s.messageCount = s._messages.length;
    s.latestVersion = s._messages.length;
    s.commandCount = commandsFor(s).length;
    s.pendingCommandCount = commandsFor(s).filter((command) =>
      ['pending', 'processing'].includes(command.status),
    ).length;
    s.updated_at = nowIso();
  }

  function updateRunCounts(s: MockSession) {
    s.childCount = s._turns.length;
    s.agentRunCount = s._turns.length;
    s.activeChildCount = s._turns.filter((turn) => turn.status === 'running').length;
    s.activeAgentCount = s.activeChildCount;
  }

  function runSingleAgentSimulation(session: MockSession, prompt: string) {
    simTimers.forEach(clearTimeout);
    simTimers = [];
    const participant = session.participants[0];
    if (!participant) return;
    const now = nowIso();
    const turn: AgentSessionTurn = {
      id: `turn-${session.id}-initial`,
      session_id: session.id,
      agent_id: participant.id,
      status: 'running',
      started_at: now,
    };
    session._turns.push(turn);
    session._messages.push({
      id: `msg-${session.id}-1`,
      session_id: session.id,
      turn_id: turn.id,
      version: 1,
      agent_id: participant.id,
      role: 'user',
      kind: 'prompt',
      status: 'completed',
      content: prompt || '请根据你的能力完成这项委托。',
      created_at: now,
    });
    updateRunCounts(session);
    bump(session);
    publishAgentEvent('agent.runtime.started', {
      sessionId: session.id,
      turnId: turn.id,
      targetId: session.agent_target_id,
      runtimeKind: 'chat_api',
      parentSessionId: '',
      rootSessionId: session.id,
    });
    publish();

    const advance = (): void => {
      if (!sessionIsActive(session.status)) return;
      if (session.status === 'pausing') {
        session.status = 'paused';
        commandsFor(session).filter(c => c.command_type === 'pause' && c.status === 'pending')
          .forEach(c => finishMockCommand(session, c.id, 'completed', { status: 'paused' }));
        bump(session);
        publish();
      }
      if (session.status === 'paused') {
        simTimers.push(setTimeout(advance, 250));
        return;
      }
      commandsFor(session).filter(c => c.command_type === 'append_instruction' && c.status === 'pending')
        .forEach(command => {
          const message: AgentSessionMessage = {
            id: `msg-${session.id}-${session._messages.length + 1}`,
            session_id: session.id, turn_id: turn.id, version: session._messages.length + 1,
            role: 'user', kind: 'instruction', status: 'completed', agent_id: '',
            content: command.content, created_at: nowIso(),
          };
          session._messages.push(message);
          finishMockCommand(session, command.id, 'completed', { messageId: message.id });
        });
      const text = speakerLine(participant, 0);
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        turn_id: turn.id,
        version: session._messages.length + 1,
        agent_id: participant.id,
        role: 'assistant',
        kind: 'assistant',
        status: 'completed',
        content: text,
        created_at: nowIso(),
      });
      turn.status = 'completed';
      turn.completed_at = nowIso();
      session.status = 'completed';
      session.cancellable = false;
      session.controllable = false;
      session.completed_at = turn.completed_at;
      updateRunCounts(session);
      bump(session);
      sampleTasks = sampleTasks.map((task) =>
        task.id === session.workspace_id
          ? { ...task, running: false, status: 'done', result: text }
          : task,
      );
      const runtimePayload = {
        sessionId: session.id,
        turnId: turn.id,
        targetId: session.agent_target_id,
        parentSessionId: '',
        rootSessionId: session.id,
      };
      publishAgentEvent('agent.runtime.delta', { ...runtimePayload, text });
      publishAgentEvent('agent.runtime.finished', {
        ...runtimePayload,
        status: 'completed',
        persistenceError: '',
      });
      publish();
    };
    simTimers.push(setTimeout(advance, 3000));
  }

  // 模拟一场讨论逐轮推进
  function runSimulation(session: MockSession) {
    simTimers.forEach(clearTimeout);
    simTimers = [];
    const parts = session.participants;
    const steps: Array<() => void> = [];

    // 快速首轮:每个帮手 思考(running turn) → 发言(message)
    parts.forEach((p, i) => {
      steps.push(() => {
        const turn: AgentSessionTurn = {
          id: `turn-${session.id}-${i}`,
          session_id: session.id,
          agent_id: p.id,
          status: 'running',
          started_at: nowIso(),
        };
        session._turns.push(turn);
        updateRunCounts(session);
        session.updated_at = nowIso();
        publishAgentEvent('agent.runtime.started', {
          sessionId: session.id,
          turnId: turn.id,
          targetId: targetIdForMember(p.id),
          runtimeKind: 'chat_api',
          parentSessionId: '',
          rootSessionId: session.root_session_id || session.id,
        });
        publish();
      });
      steps.push(() => {
        const turn = session._turns.find((t) => t.agent_id === p.id && t.status === 'running');
        if (turn) {
          turn.status = 'completed';
          turn.completed_at = nowIso();
        }
        updateRunCounts(session);
        const text = speakerLine(p, 0);
        session._messages.push({
          id: `msg-${session.id}-${session._messages.length + 1}`,
          session_id: session.id,
          version: session._messages.length + 1,
          agent_id: p.id,
          role: 'assistant',
          kind: 'speaker',
          status: 'completed',
          content: text,
          created_at: nowIso(),
        });
        bump(session);
        const runtimePayload = {
          sessionId: session.id,
          turnId: turn?.id || '',
          targetId: targetIdForMember(p.id),
          parentSessionId: '',
          rootSessionId: session.root_session_id || session.id,
        };
        publishAgentEvent('agent.runtime.delta', { ...runtimePayload, text });
        publishAgentEvent('agent.runtime.finished', {
          ...runtimePayload,
          status: 'completed',
          persistenceError: '',
        });
        publish();
      });
    });

    // 主桌宠调度决策 → 再安排一位能力帮手补充。
    steps.push(() => {
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        version: session._messages.length + 1,
        agent_id: '',
        role: 'moderator',
        kind: 'moderator',
        status: 'completed',
        content: '让执行帮手补充落地顺序',
        created_at: nowIso(),
      });
      bump(session);
      publish();
    });
    const chosen = parts[parts.length - 1];
    steps.push(() => {
      const turn: AgentSessionTurn = {
        id: `turn-${session.id}-extra`,
        session_id: session.id,
        agent_id: chosen.id,
        status: 'running',
        started_at: nowIso(),
      };
      session._turns.push(turn);
      updateRunCounts(session);
      session.updated_at = nowIso();
      publishAgentEvent('agent.runtime.started', {
        sessionId: session.id,
        turnId: turn.id,
        targetId: targetIdForMember(chosen.id),
        runtimeKind: 'chat_api',
        parentSessionId: '',
        rootSessionId: session.root_session_id || session.id,
      });
      publish();
    });
    steps.push(() => {
      const turn = session._turns.find((t) => t.id === `turn-${session.id}-extra`);
      if (turn) {
        turn.status = 'completed';
        turn.completed_at = nowIso();
      }
      updateRunCounts(session);
      const text = speakerLine(chosen, 1);
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        version: session._messages.length + 1,
        agent_id: chosen.id,
        role: 'assistant',
        kind: 'speaker',
        status: 'completed',
        content: text,
        created_at: nowIso(),
      });
      bump(session);
      const runtimePayload = {
        sessionId: session.id,
        turnId: turn?.id || '',
        targetId: targetIdForMember(chosen.id),
        parentSessionId: '',
        rootSessionId: session.root_session_id || session.id,
      };
      publishAgentEvent('agent.runtime.delta', { ...runtimePayload, text });
      publishAgentEvent('agent.runtime.finished', {
        ...runtimePayload,
        status: 'completed',
        persistenceError: '',
      });
      publish();
    });

    // 收敛
    const finishSummary = () => {
      if (!sessionIsActive(session.status)) return;
      const reconvergeCommandIds = [
        ...(session._reconvergeCommandIds || []),
      ];
      session._reconvergeCommandIds = [];
      if (reconvergeCommandIds.length) {
        publishAgentEvent('discussion.reconverging', {
          sessionId: session.id,
          commandIds: reconvergeCommandIds,
        });
      }
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        version: session._messages.length + 1,
        agent_id: '',
        role: 'moderator',
        kind: 'summary',
        status: 'completed',
        content: seededSummary,
        created_at: nowIso(),
      });
      session.status = 'completed';
      session.completed_at = nowIso();
      session.cancellable = false;
      session.controllable = false;
      bump(session);
      reconvergeCommandIds.forEach((commandId) =>
        finishMockCommand(session, commandId, 'completed', {
          status: 'completed',
          latestVersion: session.latestVersion,
        }),
      );
      // 同步把关联委托标记完成
      sampleTasks = sampleTasks.map((t) =>
        t.id === session.workspace_id ? { ...t, running: false, status: 'done' } : t,
      );
      // 知识闭环:收敛沉淀一张决策卡(镜像 Python 侧 on_summary 的行为)
      mockKnowledge = [
        {
          id: `dec-${session.id}`,
          title: (session.title || session.topic || '未命名委托').slice(0, 40),
          topic: session.topic || session.title || '',
          conclusion: '优先采用本地服务层统一接入,房间只消费任务与会话状态。',
          evidence: '三种接入路径中,服务层对上层改动最小、可复用现有快照通道。',
          risks: '内嵌运行启动快但耦合高;命令行隔离好但延迟高。',
          next: '先在服务层封装 provider 调用,再补一版接入契约测试。',
          raw: seededSummary,
          sessionId: session.id,
          participants: session.participants.map((p) => p.name || p.id),
          status: 'adopted',
          createdAt: nowIso(),
          usedCount: 0,
          lastUsedAt: null,
        },
        ...mockKnowledge.filter((c) => c.sessionId !== session.id),
      ];
      publish();
    };
    steps.push(finishSummary);

    const performRetry = (agentId: string, commandId: string): void => {
      const participant = parts.find((item) => item.id === agentId);
      if (!participant) {
        finishMockCommand(
          session,
          commandId,
          'failed',
          { agentId, status: 'failed' },
          'agent_not_found',
        );
        return;
      }
      if (commandId) {
        publishAgentEvent('discussion.agent.retrying', {
          sessionId: session.id,
          commandId,
          agentId,
        });
      }
      const now = nowIso();
      const turn: AgentSessionTurn = {
        id: `turn-${session.id}-retry-${session._turns.length + 1}`,
        session_id: session.id,
        agent_id: agentId,
        status: 'completed',
        started_at: now,
        completed_at: now,
      };
      session._turns.push(turn);
      const text = `补充：${speakerLine(participant, 1)}`;
      session._messages.push({
        id: `msg-${session.id}-${session._messages.length + 1}`,
        session_id: session.id,
        turn_id: turn.id,
        version: session._messages.length + 1,
        agent_id: agentId,
        role: 'assistant',
        kind: 'speaker',
        status: 'completed',
        content: text,
        created_at: now,
      });
      updateRunCounts(session);
      bump(session);
      finishMockCommand(session, commandId, 'completed', {
        agentId,
        status: 'completed',
      });
      const runtimePayload = {
        sessionId: session.id,
        turnId: turn.id,
        targetId: targetIdForMember(agentId),
        parentSessionId: '',
        rootSessionId: session.root_session_id || session.id,
      };
      publishAgentEvent('agent.runtime.started', {
        ...runtimePayload,
        runtimeKind: 'chat_api',
      });
      publishAgentEvent('agent.runtime.delta', { ...runtimePayload, text });
      publishAgentEvent('agent.runtime.finished', {
        ...runtimePayload,
        status: 'completed',
        persistenceError: '',
      });
      publish();
    };

    // 串行推进让暂停真正停在 Agent 安全检查点；暂停期间旧 timer 不会跑完会话。
    const scheduleAdvance = (delay: number): void => {
      const timer = setTimeout(advance, delay);
      simTimers.push(timer);
    };
    const advance = (): void => {
      const hasActiveTurn = session._turns.some(
        (turn) => turn.status === 'running',
      );
      if (session.status === 'pausing' && !hasActiveTurn) {
        session.status = 'paused';
        session.updated_at = nowIso();
        commandsFor(session)
          .filter(
            (command) =>
              command.command_type === 'pause' &&
              ['pending', 'processing'].includes(command.status),
          )
          .forEach((command) =>
            finishMockCommand(session, command.id, 'completed', {
              status: 'paused',
            }),
          );
        publishAgentEvent('discussion.paused', {
          sessionId: session.id,
          status: 'paused',
        });
        publish();
        scheduleAdvance(250);
        return;
      }
      if (session.status === 'paused') {
        scheduleAdvance(250);
        return;
      }
      if (
        session.status !== 'running' &&
        !(session.status === 'pausing' && hasActiveTurn)
      ) {
        return;
      }
      if (!hasActiveTurn && session._retryQueue?.length) {
        const retry = session._retryQueue.shift();
        if (retry) performRetry(retry.agentId, retry.commandId);
        scheduleAdvance(1300);
        return;
      }
      if (!hasActiveTurn && session._reconvergeCommandIds?.length) {
        steps.length = 0;
        finishSummary();
        return;
      }
      const step = steps.shift();
      if (!step) return;
      step();
      scheduleAdvance(1300);
    };
    scheduleAdvance(600);
  }

  const acceptedControlReasons: Record<string, string> = {
    append_instruction: 'instruction_queued',
    pause: 'pause_requested',
    resume: 'resume_requested',
    retry_agent: 'retry_queued',
    reconverge: 'reconverge_queued',
  };

  const duplicateControlResult = (
    session: MockSession,
    command: AgentSessionCommand,
  ): DiscussionControlResponse['result'] => ({
    ok: !['failed', 'cancelled'].includes(command.status),
    reason:
      command.status === 'failed'
        ? command.error || 'command_failed'
        : command.status === 'cancelled'
          ? 'command_cancelled'
          : acceptedControlReasons[command.command_type] || 'command_accepted',
    sessionId: session.id,
    duplicate: true,
    commandId: command.id,
    command,
  });

  const respondControl = (
    callback: NativeCallback,
    result: DiscussionControlResponse['result'],
  ): void => {
    const response: DiscussionControlResponse = {
      result,
      snapshot: currentSnapshot(),
    };
    callback(asJson(response));
    publish();
  };

  return {
    snapshotChanged: signal,
    chatModelsChanged: modelSignal,
    chatModels(callback) { callback(JSON.stringify(modelReply())); },
    selectChatModel(id, revision, callback) {
      const chosen = modelChoices.find(p => p.id === id);
      if (revision !== String(modelVersion) || !chosen) {
        callback(JSON.stringify({ ...modelReply(), ok: false, error: '配置已变化，请重新选择。', conflict: true })); return;
      }
      selectedModel = chosen; ++modelVersion;
      const raw = JSON.stringify(modelReply());
      modelSignal.emit(raw); callback(raw);
    },
    agentEvent: eventSignal,
    snapshot(callback) {
      callback(snapshotStr());
    },
    createTask(title, desc, callback) {
      const id = `task-${Date.now()}`;
      sampleTasks = [
        ...sampleTasks,
        {
          id,
          title: title || '未命名委托',
          desc,
          status: 'pending',
          linkedCount: 0,
          linkedMembers: [],
          running: false,
        },
      ];
      callback(snapshotStr());
    },
    slashCommands(name, callback) {
      callback(asJson(!name ? { kind: 'catalog', directory: '', names: ['review'] }
        : name === 'review' ? { kind: 'template', body: '请审查当前工作区的改动。\n\n审查重点：$ARGUMENTS' }
          : { kind: 'unknown' }));
    },
    workspaceFiles(_root, query, callback) {
      const sample = [
        { path: 'README.md', name: 'README.md' },
        { path: 'personai/app.py', name: 'app.py' },
        { path: 'ui/src/App.tsx', name: 'App.tsx' },
      ];
      const needle = (query || '').trim().toLowerCase();
      const files = needle ? sample.filter(item => item.path.toLowerCase().includes(needle)) : sample;
      callback(asJson({ ok: true, files }));
    },
    compactionFinished: (() => {
      const listeners = new Set<NativeCallback>();
      (globalThis as Record<string, unknown>).__mockCompactionEmit = (payload: string) => {
        for (const fn of listeners) fn(payload);
      };
      return {
        connect: (cb: NativeCallback) => listeners.add(cb),
        disconnect: (cb: NativeCallback) => listeners.delete(cb),
      };
    })(),
    compactSession(_sessionId, _focus, requestId, callback) {
      callback(asJson({ ok: true }));
      const emit = (globalThis as Record<string, unknown>).__mockCompactionEmit as ((p: string) => void) | undefined;
      window.setTimeout(() => {
        emit?.(asJson({ ok: true, compacted: true, compactedMessages: 4, beforeTokens: 4200, afterTokens: 1100, message: '已压缩较早的 4 条消息（估算上下文 4200 → 1100 tokens），完整记录仍保留。', requestId }));
      }, 10);
    },
    setDefaultPermissionPreset(preset, callback) {
      if (preset !== 'read-only' && preset !== 'workspace-write') {
        callback(asJson({ ok: false, error: '预设不可用' }));
        return;
      }
      mockDefaultPreset = preset;
      callback(asJson({ ok: true, ...mockWorkspaceInfo() }));
    },
    workspaceInfo(callback) {
      callback(asJson({ ok: true, ...mockWorkspaceInfo() }));
    },
    chooseWorkspace(callback) {
      // 模拟选目录：在两个固定路径之间切换，方便在浏览器预览里看到联动。
      mockWorkspaceRoot = mockWorkspaceRoot === MOCK_WORKSPACE_A ? MOCK_WORKSPACE_B : MOCK_WORKSPACE_A;
      callback(asJson({ ok: true, ...mockWorkspaceInfo() }));
    },
    selectWorkspace(path, callback) {
      const clean = String(path || '').trim();
      if (!clean) {
        callback(asJson({ ok: false, error: '路径不能为空' }));
        return;
      }
      mockWorkspaceRoot = clean;
      if (!mockWorkspaces.some(item => item.path === clean)) {
        const name = clean.split(/[\\/]/).filter(Boolean).pop() || clean;
        mockWorkspaces.push({ id: `ws-${mockWorkspaces.length + 1}`, name, path: clean, exists: true });
      }
      callback(asJson({ ok: true, ...mockWorkspaceInfo() }));
    },
    createWorkspace(name, parentDir, callback) {
      const clean = String(name || '').trim();
      if (!clean) {
        callback(asJson({ ok: false, error: '请输入工作空间名称' }));
        return;
      }
      const base = (parentDir || MOCK_WORKSPACES_PARENT).replace(/[\\/]+$/, '');
      const full = `${base}\\${clean}`;
      if (mockWorkspaces.some(item => item.path === full)) {
        callback(asJson({ ok: false, error: `目录已存在：${full}` }));
        return;
      }
      mockWorkspaces.push({ id: `ws-${mockWorkspaces.length + 1}`, name: clean, path: full, exists: true });
      mockWorkspaceRoot = full;
      callback(asJson({ ok: true, ...mockWorkspaceInfo() }));
    },
    pickWorkspaceParent(callback) {
      callback(asJson({ ok: true, path: MOCK_WORKSPACES_PARENT }));
    },
    sessionReasoning(sessionId, callback) {
      const state = reasoning.get(sessionId) || { effort: 'default', revision: 0 };
      callback(asJson({ ok: true, preference: { ...state, sessionId, model: 'preview', effectiveEffort: state.effort,
        editable: true, notice: '', options: [{ value: 'default', label: '模型默认' },
          { value: 'off', label: '关闭' }, { value: 'low', label: '低' }, { value: 'high', label: '高' }] } }));
    },
    setSessionReasoning(sessionId, effort, revision, callback) {
      const current = reasoning.get(sessionId) || { effort: 'default', revision: 0 };
      if (!sessionId || current.revision !== revision) { callback(asJson({ ok: false, error: '请重新读取思考设置' })); return; }
      reasoning.set(sessionId, { effort, revision: revision + 1 });
      this.sessionReasoning!(sessionId, callback);
    },
    sendChatWithOptions(text, root, preset, attachmentsJson, effort, callback) {
      this.sendChatWithPolicyAttachments!(text, root, preset, attachmentsJson, raw => {
        const reply = parseJson<{ result?: { ok?: boolean; taskId?: string } }>(raw, {});
        if (reply.result?.ok && reply.result.taskId) reasoning.set(reply.result.taskId, { effort, revision: 0 });
        callback(raw);
      });
    },
    sendChatWithPolicy(text, root, preset, callback) {
      if (!['read-only', 'workspace-write'].includes(preset)) {
        callback(asJson({ result: { ok: false, error: '权限预设不可用' }, snapshot: currentSnapshot() }));
        return;
      }
      this.sendChat(text, (raw: string) => {
        const response = parseJson<{result?: {ok?: boolean; taskId?: string}}>(raw, {});
        const id = response?.result?.taskId;
        if (response?.result?.ok && id) {
          mockFilePolicies.set(id, {...mockFilePolicy(id), root: root || mockWorkspaceRoot,
            mode: preset as FilePolicy['mode'], preset: preset as FilePolicy['preset']});
        }
        callback(raw);
      });
    },
    sendChatWithPolicyAttachments(text, root, preset, attachmentsJson, callback) {
      // 预览环境：附件引用透传，模型提示语里补一句占位，行为与桌面端一致。
      let refs: AttachmentRefJson[] = [];
      try { refs = parseJson<AttachmentRefJson[]>(attachmentsJson, []); } catch { refs = []; }
      const note = refs.length ? `\n[图片×${refs.length}：预览环境不接入真实视觉模型]` : '';
      (this as unknown as {sendChatWithPolicy: (...a: unknown[]) => void})
        .sendChatWithPolicy(text ? text + note : `[图片×${refs.length}]`, root, preset, callback);
    },
    continueSessionWithAttachments(sessionId, content, clientSubmitId, attachmentsJson, callback) {
      let refs: AttachmentRefJson[] = [];
      try { refs = parseJson<AttachmentRefJson[]>(attachmentsJson, []); } catch { refs = []; }
      const note = refs.length ? `\n[图片×${refs.length}]` : '';
      (this as unknown as {continueSession: (...a: unknown[]) => void}).continueSession(sessionId, content ? content + note : `[图片×${refs.length}]`, clientSubmitId, callback);
    },
    continueSessionWithAttachmentsDelivery(sessionId, content, clientSubmitId, attachmentsJson, delivery, callback) {
      (this as unknown as {continueSessionWithAttachments: (...a: unknown[]) => void}).continueSessionWithAttachments(
        sessionId,
        content,
        clientSubmitId,
        attachmentsJson,
        (raw: string) => {
          const parsed = parseJson<SessionInputResponse>(raw, { result: { ok: false, reason: 'invalid_response', sessionId }, snapshot: currentSnapshot() });
          const found = mockSessions.find(s => s.id === sessionId);
          const cmd = found ? commandsFor(found).find(c => c.client_submit_id === clientSubmitId) : undefined;
          if (cmd) cmd.delivery = delivery === 'steer' ? 'steer' : 'queue';
          callback(asJson({ ...parsed, snapshot: currentSnapshot() }));
        },
      );
    },
    updateQueuedInstruction(sessionId, commandId, action, content, callback) {
      const found = mockSessions.find(s => s.id === sessionId);
      if (!found) {
        respondControl(callback, { ok: false, reason: 'session_not_found', sessionId, commandId });
        return;
      }
      const pending = commandsFor(found).filter(c => c.command_type === 'append_instruction' && c.status === 'pending');
      if (action === 'edit') {
        const target = pending.find(c => c.id === commandId);
        const text = (content || '').trim();
        if (!text) { respondControl(callback, { ok: false, reason: 'input_empty', sessionId, commandId }); return; }
        if (!target) { respondControl(callback, { ok: false, reason: 'already_started', sessionId, commandId }); return; }
        target.content = text;
        target.updated_at = nowIso();
        publishAgentEvent('agent.command.updated', { sessionId, command: target });
        respondControl(callback, { ok: true, reason: 'command_updated', sessionId, commandId, command: target });
        return;
      }
      if (action === 'remove') {
        const target = pending.find(c => c.id === commandId);
        if (!target) { respondControl(callback, { ok: false, reason: 'already_started', sessionId, commandId }); return; }
        target.status = 'cancelled';
        target.error = 'user_removed';
        target.updated_at = nowIso();
        publishAgentEvent('agent.command.updated', { sessionId, command: target });
        respondControl(callback, { ok: true, reason: 'command_removed', sessionId, commandId, command: target });
        return;
      }
      if (action === 'steer') {
        if (['pausing', 'paused'].includes(found.status)) {
          respondControl(callback, { ok: false, reason: 'steer_requires_running', sessionId, commandId });
          return;
        }
        const targets = commandId ? pending.filter(c => c.id === commandId) : pending;
        if (!targets.length) {
          respondControl(callback, { ok: false, reason: 'already_started', sessionId, commandId });
          return;
        }
        for (const item of targets) {
          item.delivery = 'steer';
          item.updated_at = nowIso();
          publishAgentEvent('agent.command.updated', { sessionId, command: item });
        }
        respondControl(callback, { ok: true, reason: 'command_steered', sessionId, commandId: targets[0].id, command: targets[0] });
        return;
      }
      respondControl(callback, { ok: false, reason: 'unsupported_command', sessionId, commandId });
    },
    uploadImage(dataUrl, callback) {
      // 预览环境不落盘：返回一个稳定的假引用，让粘贴→预览→发送链路可验证。
      const match = /^data:(image\/[a-z+]+);base64,/.exec(dataUrl || '');
      if (!match) { callback(asJson({ ok: false, error: '仅支持粘贴 PNG / JPEG / WebP / GIF 图片', code: 'invalid_data_url' })); return; }
      const size = Math.max(1, Math.round((dataUrl.length - (dataUrl.indexOf(',') + 1)) * 3 / 4));
      const id = `sha256:${(dataUrl.length.toString(16) + '0').padEnd(64, '0').slice(0, 64)}`;
      callback(asJson({ ok: true, attachment: {
        attachmentId: id, mediaType: match[1], bytes: size, width: 0, height: 0, name: 'pasted',
      } }));
    },
    sessionPermissions(sessionId, callback) {
      callback(asJson({ok: true, policy: mockFilePolicy(sessionId)}));
    },
    setSessionPermissions(sessionId, preset, approval, revision, callback) {
      const saved = mockFilePolicy(sessionId);
      if (revision !== saved.revision || !['read-only', 'workspace-write'].includes(preset)) {
        callback(asJson({ok: false, error: '权限已变化或预设不可用，请刷新后重试'}));
        return;
      }
      const next = {...saved, mode: preset as FilePolicy['mode'], preset: preset as FilePolicy['preset'],
        approval: (approval || saved.approval) as FilePolicy['approval']};
      if (next.mode !== saved.mode || next.approval !== saved.approval) next.revision += 1;
      mockFilePolicies.set(sessionId, next);
      callback(asJson({ok: true, policy: next}));
      publish();
    },
    setSessionWorkspace(sessionId, path, revision, callback) {
      const saved = mockFilePolicy(sessionId);
      const clean = String(path || '').trim();
      if (revision !== saved.revision || !clean) {
        callback(asJson({ ok: false, error: '工作区已变化或路径无效，请刷新后重试' }));
        return;
      }
      const next = clean === saved.root ? saved : { ...saved, root: clean, revision: saved.revision + 1 };
      mockFilePolicies.set(sessionId, next);
      mockWorkspaceRoot = clean;
      if (!mockWorkspaces.some(item => item.path === clean)) {
        const name = clean.split(/[\\/]/).filter(Boolean).pop() || clean;
        mockWorkspaces.push({ id: `ws-${mockWorkspaces.length + 1}`, name, path: clean, exists: true });
      }
      callback(asJson({ ok: true, policy: next, workspace: { ok: true, ...mockWorkspaceInfo() } }));
      publish();
    },
    sendChat(text, callback) {
      // 对话不是委托：没有任务契约、不进委托箱、不要求验收。
      const content = (text || '').trim();
      if (!content) {
        callback(asJson({ result: { ok: false, error: '请先输入内容' }, snapshot: currentSnapshot() }));
        return;
      }
      const id = `session-chat-${Date.now()}`;
      const session: MockSession = {
        id,
        workspace_id: '',
        agent_target_id: 'agent-target-personai-pet',
        runtime_kind: 'chat_api',
        provider_session_id: '',
        parent_session_id: '',
        parent_turn_id: '',
        root_session_id: id,
        handoff_id: '',
        kind: 'chat',
        title: content.slice(0, 40) || '新对话',
        topic: content,
        status: 'running',
        created_at: nowIso(),
        updated_at: nowIso(),
        completed_at: null,
        participants: [{ id: 'pet', name: '桌宠', providerId: 'default', position: 0 }],
        participantCount: 1,
        messageCount: 1,
        latestVersion: 1,
        childCount: 0,
        activeChildCount: 0,
        handoffCount: 0,
        activeHandoffCount: 0,
        resourceCount: 0,
        agentRunCount: 0,
        activeAgentCount: 0,
        cancellable: true,
        commandCount: 0,
        pendingCommandCount: 0,
        controllable: true,
        _turns: [],
        _messages: [{
          id: `${id}-m1`, session_id: id, version: 1, agent_id: '', role: 'user',
          kind: 'prompt', status: 'completed', content, created_at: nowIso(),
        }],
        _commands: [],
        _retryQueue: [],
        _reconvergeCommandIds: [],
      };
      mockSessions = [session, ...mockSessions];
      callback(asJson({ result: { ok: true, taskId: id }, snapshot: currentSnapshot() }));
      runSingleAgentSimulation(session, content);
    },
    createConfirmedTask(title, desc, contractJson, runtimeKind = 'chat_api', workspaceRoot = '', filePreset = 'read-only', callback) {
      // Direct execution remains the default for simple tasks.
      try {
        const input = JSON.parse(contractJson) as TaskContract;
        const contract = taskContractDraft(input.scope || '', input.constraints || '', (input.acceptanceCriteria || []).join('\n'));
        if (!(title.trim() || desc.trim())) throw new Error('请填写任务目标');
        const id = `task-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
        sampleTasks = [...sampleTasks, { id, title, desc, taskContract: contract, status: 'pending', running: false,
          runtimeKind, workspaceRoot, filePreset }];
        callback?.(asJson({ result: { ok: true, taskId: id }, snapshot: currentSnapshot() }));
      } catch (error) {
        callback?.(asJson({ result: { ok: false, error: error instanceof Error ? error.message : '任务确认无效' }, snapshot: currentSnapshot() }));
      }
    },
    createPlannedTask(title, desc, contractJson, runtimeKind = 'chat_api', workspaceRoot = '', filePreset = 'read-only', callback) {
      const id = `task-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      sampleTasks = [...sampleTasks, { id, title, desc, taskContract: JSON.parse(contractJson),
        status: 'pending', planReview: { status: 'pending', revision: 0 }, runtimeKind, workspaceRoot, filePreset }];
      callback?.(asJson({ result: { ok: true, taskId: id }, snapshot: currentSnapshot() }));
    },
    reviewTaskPlan(_id, _revision, _action, _feedback, callback) {
      callback(asJson({ result: { ok: false, error: '浏览器预览不调用真实模型或执行任务，请在桌面程序中使用计划审核。' }, snapshot: currentSnapshot() }));
    },
    startTask(taskId, callback) {
      const task = sampleTasks.find((t) => t.id === taskId);
      if (task?.planReview) { callback(snapshotStr()); return; }
      const linked = [{ id: 'pet', name: '桌宠' }];
      const singleAgent = linked.length === 1;
      const singleTargetId = 'agent-target-personai-pet';
      sampleTasks = sampleTasks.map((t) =>
        t.id === taskId ? { ...t, running: true, status: 'running' } : t,
      );
      const session: MockSession = {
        _taskContract: task?.taskContract,
        id: `session-${Date.now()}`,
        workspace_id: taskId,
        agent_target_id: singleTargetId,
        runtime_kind: singleAgent ? (task?.runtimeKind || 'chat_api') : '',
        provider_session_id: '',
        parent_session_id: '',
        parent_turn_id: '',
        root_session_id: '',
        handoff_id: '',
        kind: singleAgent ? 'task' : 'delegation',
        title: task?.title || '新讨论',
        topic: task?.desc || '',
        status: 'running',
        created_at: nowIso(),
        updated_at: nowIso(),
        completed_at: null,
        participants: linked.map((m, i) => ({
          id: m.id,
          name: m.name,
          providerId: i === 0 ? 'default' : 'local',
          position: i,
        })),
        participantCount: linked.length,
        messageCount: 0,
        latestVersion: 0,
        childCount: 0,
        activeChildCount: 0,
        handoffCount: 0,
        activeHandoffCount: 0,
        resourceCount: 0,
        agentRunCount: 0,
        activeAgentCount: 0,
        cancellable: true,
        commandCount: 0,
        pendingCommandCount: 0,
        controllable: true,
        _turns: [],
        _messages: [],
        _commands: [],
        _retryQueue: [],
        _reconvergeCommandIds: [],
      };
      session.root_session_id = session.id;
      mockSessions = [session, ...mockSessions];
      callback(snapshotStr());
      if (singleAgent) {
        runSingleAgentSimulation(
          session,
          [task?.title, task?.desc].filter(Boolean).join('\n\n'),
        );
      } else {
        runSimulation(session);
      }
    },
    stopTask(taskId, callback) {
      simTimers.forEach(clearTimeout);
      simTimers = [];
      mockSessions
        .filter(
          (session) =>
            session.workspace_id === taskId && sessionIsActive(session.status),
        )
        .forEach((session) => {
          commandsFor(session)
            .filter((command) =>
              ['pending', 'processing'].includes(command.status),
            )
            .forEach((command) =>
              finishMockCommand(
                session,
                command.id,
                'cancelled',
                {},
                'session_cancelled',
              ),
            );
          session._retryQueue = [];
          session._reconvergeCommandIds = [];
        });
      sampleTasks = sampleTasks.map((t) =>
        t.id === taskId ? { ...t, running: false, status: 'pending' } : t,
      );
      mockSessions = mockSessions.map((s) =>
        s.workspace_id === taskId && sessionIsActive(s.status)
          ? {
              ...s,
              status: 'cancelled',
              cancellable: false,
              controllable: false,
              updated_at: nowIso(),
            }
          : s,
      );
      callback(snapshotStr());
      publish();
    },
    deleteSession(sessionId, callback) {
      const target = mockSessions.find((session) => session.id === sessionId);
      const busy = target && sessionIsActive(target.status) && target.cancellable !== false;
      const ok = Boolean(target && !busy);
      if (ok) {
        mockSessions = mockSessions.filter((session) => session.id !== sessionId);
        mockFilePolicies.delete(sessionId);
      }
      callback(asJson({ ok, error: busy ? '会话仍在运行，请先停止后再删除。'
        : target ? '' : '未找到该会话记录', snapshot: JSON.parse(snapshotStr()) }));
      publish();
    },
    renameSession(sessionId, title, callback) {
      const clean = title.trim();
      const target = mockSessions.find((session) => session.id === sessionId);
      if (!target || !clean) {
        callback(asJson({ ok: false, error: !clean ? '会话标题不能为空。' : '未找到该会话记录', snapshot: JSON.parse(snapshotStr()) }));
        return;
      }
      mockSessions = mockSessions.map((session) =>
        session.id === sessionId ? { ...session, title: clean } : session,
      );
      callback(asJson({ ok: true, error: '', snapshot: JSON.parse(snapshotStr()) }));
      publish();
    },
    archiveSession(sessionId, archived, callback) {
      const target = mockSessions.find((session) => session.id === sessionId);
      if (!target) {
        callback(asJson({ ok: false, error: '未找到该会话记录', snapshot: JSON.parse(snapshotStr()) }));
        return;
      }
      if (archived) {
        mockSessions = mockSessions.filter((session) => session.id !== sessionId);
      }
      callback(asJson({ ok: true, error: '', snapshot: JSON.parse(snapshotStr()) }));
      publish();
    },
    openWorkspaceFolder(_path, callback) {
      callback(asJson({ ok: true, error: '' }));
    },
    removeTask(taskId, callback) {
      sampleTasks = sampleTasks.filter((t) => t.id !== taskId);
      callback(snapshotStr());
      publish();
    },
    sessionDetail(sessionId, callback) {
      const s = mockSessions.find((x) => x.id === sessionId);
      if (!s) {
        callback(asJson(null));
        return;
      }
      const {
        _messages,
        _turns,
        _commands,
        _retryQueue,
        _reconvergeCommandIds,
        _taskContract,
        participants,
        participantCount,
        messageCount,
        latestVersion,
        ...session
      } = s;
      void participantCount;
      void messageCount;
      void latestVersion;
      void _retryQueue;
      void _reconvergeCommandIds;
      const detail: AgentSessionDetail = {
        filePolicy: mockFilePolicy(sessionId),
        harnessSpec: { objective: s.topic || s.title, taskContract: _taskContract },
        session,
        cancellable: s.cancellable,
        controllable: s.controllable,
        participants,
        turns: _turns,
        commands: _commands || [],
        pendingInteractions: [],
        children: [],
        relatedSessions: [session],
        handoffs: [],
        resources: [],
        messages: _messages,
        paging: { afterVersion: 0, nextVersion: _messages.length, latestVersion: _messages.length, hasMore: false },
        counts: {
          participants: participants.length,
          turns: _turns.length,
          messages: _messages.length,
          children: 0,
          relatedSessions: 1,
          handoffs: 0,
          resources: 0,
          commands: (_commands || []).length,
          pendingInteractions: 0,
        },
      };
      callback(asJson(detail));
    },
    toolExecutions(sessionId, _before, _limit, callback) {
      callback(asJson({ sessionId, items: [], thoughts: [], widgets: [], jobs: [], total: 0, hasMore: false, nextBefore: 0 }));
    },
    artifacts(sessionId, _before, _limit, callback) {
      callback(asJson({ sessionId, items: [], total: 0, hasMore: false, nextBefore: 0 }));
    },
    artifactEvidence(_sessionId, _artifactId, callback) { callback(asJson(null)); },
    verifyArtifact(_sessionId, _artifactId, _requestId, callback) {
      callback(asJson({ ok: false, reason: 'preview_no_files' }));
    },
    artifactContent(_sessionId, _artifactId, _requestId, callback) {
      callback(asJson({ ok: false, reason: 'preview_no_files' }));
    },
    openArtifact(_sessionId, _artifactId, _mode, _requestId, callback) {
      callback(asJson({ ok: false, reason: 'preview_no_files' }));
    },
    sessionUpdates(sessionId, afterVersion, limit, callback) {
      const s = mockSessions.find((item) => item.id === sessionId);
      if (!s) {
        callback(asJson(null));
        return;
      }
      const safeAfter = Math.max(0, afterVersion);
      const safeLimit = Math.max(1, limit);
      const messages = s._messages
        .filter((message) => message.version > safeAfter)
        .slice(0, safeLimit);
      const nextVersion = messages.length
        ? messages[messages.length - 1].version
        : safeAfter;
      const updates: AgentSessionUpdates = {
        sessionId,
        status: s.status,
        updatedAt: s.updated_at,
        messages,
        nextVersion,
        latestVersion: s.latestVersion,
        hasMore: nextVersion < s.latestVersion,
      };
      callback(asJson(updates));
    },
    listSessions(status, kind, includeChildren, limit, callback) {
      const sessions = mockSessions
        .filter((session) => !status || session.status === status)
        .filter((session) => !kind || session.kind === kind)
        .filter((session) => includeChildren || !session.parent_session_id)
        .slice(0, Math.max(1, limit))
        .map(stripInternal);
      callback(asJson(sessions));
    },
    cancelSession(sessionId, callback) {
      simTimers.forEach(clearTimeout);
      simTimers = [];
      const found = mockSessions.find((s) => s.id === sessionId);
      const ok = Boolean(
        found && sessionIsActive(found.status) && found.cancellable,
      );
      if (ok && found) {
        commandsFor(found)
          .filter((command) =>
            ['pending', 'processing'].includes(command.status),
          )
          .forEach((command) =>
            finishMockCommand(
              found,
              command.id,
              'cancelled',
              {},
              'session_cancelled',
            ),
          );
        found._retryQueue = [];
        found._reconvergeCommandIds = [];
        found.status = 'cancelled';
        found.cancellable = false;
        found.controllable = false;
        found.completed_at = nowIso();
        found.updated_at = nowIso();
        sampleTasks = sampleTasks.map((t) =>
          t.id === found.workspace_id ? { ...t, running: false, status: 'pending' } : t,
        );
      }
      const response: SessionCancelResponse = {
        result: {
          ok,
          reason: ok ? 'cancel_requested' : 'not_running',
          sessionId,
          status: found?.status,
          turnIds: found?._turns
            .filter((turn) => turn.status === 'running')
            .map((turn) => turn.id),
        },
        snapshot: currentSnapshot(),
      };
      callback(asJson(response));
      publish();
    },
    respondInteraction(
      sessionId,
      interactionId,
      decision,
      _content,
      _clientSubmitId,
      callback,
    ) {
      const response: InteractionResponse = {
        result: {
          ok: false,
          reason: 'interaction_not_found',
          sessionId,
          interactionId,
          decision:
            decision === 'approve' || decision === 'reject' || decision === 'revise' || decision === 'answer'
              ? decision
              : undefined,
        },
        snapshot: currentSnapshot(),
      };
      callback(asJson(response));
    },
    retrySession(sessionId, turnId, clientSubmitId, callback) {
      const found = mockSessions.find(session => session.id === sessionId);
      const latest = found?._turns[found._turns.length - 1];
      if (!found || !latest || (turnId && latest.id !== turnId) || !['failed', 'interrupted', 'cancelled'].includes(latest.status)) {
        callback(asJson({result: {ok:false,reason:'retry_turn_changed',sessionId},snapshot:currentSnapshot()})); return;
      }
      this.continueSession(sessionId, '继续处理上一轮未完成的要求', clientSubmitId, callback);
    },
    continueSession(sessionId, content, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      let result: SessionInputResponse['result'];
      if (!found) {
        result = { ok: false, reason: 'session_not_found', sessionId };
      } else if (!found.agent_target_id) {
        result = { ok: false, reason: 'unsupported_session_type', sessionId };
      } else if (found.status === 'running') {
        result = { ok: false, reason: 'session_busy', sessionId };
      } else if (!content.trim()) {
        result = { ok: false, reason: 'input_empty', sessionId };
      } else {
        const duplicate = found._turns.find(
          (turn) => turn.client_submit_id === clientSubmitId,
        );
        const turnId = duplicate?.id || `turn-${Date.now()}`;
        if (!duplicate) {
          const now = nowIso();
          found.status = 'running';
          found.cancellable = true;
          found.updated_at = now;
          found.completed_at = null;
          found._turns.push({
            id: turnId,
            session_id: sessionId,
            agent_id: found.participants[0]?.id || '',
            client_submit_id: clientSubmitId,
            status: 'running',
            started_at: now,
          });
          found._messages.push({
            id: `message-${Date.now()}-user`,
            session_id: sessionId,
            turn_id: turnId,
            version: found.latestVersion + 1,
            agent_id: found.participants[0]?.id || '',
            role: 'user',
            kind: 'prompt',
            content: content.trim(),
            status: 'completed',
            created_at: now,
          });
          found.latestVersion += 1;
          found.messageCount = found._messages.length;
          eventSignal.emit(asJson({
            id: `mock-event-${++eventSequence}`,
            type: 'agent.runtime.started',
            source: 'mock',
            timestamp: now,
            payload: {
              sessionId,
              turnId,
              targetId: found.agent_target_id,
            },
          }));
          const timer = setTimeout(() => {
            const text = '已根据追加要求继续处理，并把新的结论补充到这场会话中。';
            found._messages.push({
              id: `message-${Date.now()}-assistant`,
              session_id: sessionId,
              turn_id: turnId,
              version: found.latestVersion + 1,
              agent_id: found.participants[0]?.id || '',
              role: 'assistant',
              kind: 'assistant',
              content: text,
              status: 'completed',
              created_at: nowIso(),
            });
            found.latestVersion += 1;
            found.messageCount = found._messages.length;
            found.status = 'completed';
            found.cancellable = false;
            found.completed_at = nowIso();
            found.updated_at = found.completed_at;
            const turn = found._turns.find((item) => item.id === turnId);
            if (turn) {
              turn.status = 'completed';
              turn.completed_at = found.completed_at;
            }
            eventSignal.emit(asJson({
              id: `mock-event-${++eventSequence}`,
              type: 'agent.runtime.finished',
              source: 'mock',
              timestamp: nowIso(),
              payload: {
                sessionId,
                turnId,
                targetId: found.agent_target_id,
                status: 'completed',
              },
            }));
            publish();
          }, 700);
          simTimers.push(timer);
        }
        result = {
          ok: true,
          reason: 'accepted',
          sessionId,
          execution: {
            sessionId,
            turnId,
            targetId: found.agent_target_id,
            runtimeKind: found.runtime_kind,
            duplicate: Boolean(duplicate),
            runtimeStarted: !duplicate,
          },
        };
      }
      const response: SessionInputResponse = {
        result,
        snapshot: currentSnapshot(),
      };
      callback(asJson(response));
      publish();
    },
    appendDiscussionInstruction(
      sessionId,
      content,
      target,
      clientSubmitId,
      callback,
    ) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (!clientSubmitId.trim()) {
        respondControl(callback, {
          ok: false,
          reason: 'client_submit_id_required',
          sessionId,
        });
        return;
      }
      if (
        !['discussion', 'delegation', 'agent', 'task'].includes(found.kind) ||
        Boolean(found.parent_session_id)
      ) {
        respondControl(callback, {
          ok: false,
          reason: 'unsupported_session_type',
          sessionId,
        });
        return;
      }
      if (!sessionIsActive(found.status) || found.controllable === false) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_active',
          sessionId,
        });
        return;
      }
      const instruction = content.trim();
      if (!instruction) {
        respondControl(callback, {
          ok: false,
          reason: 'input_empty',
          sessionId,
        });
        return;
      }
      const targetAliases: Record<string, string> = {
        '': 'coordinator',
        moderator: 'coordinator',
        '*': 'all',
      };
      const normalizedTarget = targetAliases[target.trim()] || target.trim();
      if (
        !['coordinator', 'all'].includes(normalizedTarget) &&
        !found.participants.some((participant) => participant.id === normalizedTarget)
      ) {
        respondControl(callback, {
          ok: false,
          reason: 'target_not_found',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'append_instruction',
        clientSubmitId,
        normalizedTarget,
        instruction,
      );
      publishAgentEvent('discussion.instruction.requested', {
        sessionId,
        command,
      });
      if (['agent', 'task', 'chat'].includes(found.kind)) {
        respondControl(callback, {
          ok: true, reason: 'instruction_queued', sessionId,
          duplicate: false, commandId: command.id, command,
        });
        return;
      }
      const message: AgentSessionMessage = {
        id: `msg-${found.id}-${found._messages.length + 1}`,
        session_id: found.id,
        version: found._messages.length + 1,
        agent_id: normalizedTarget,
        role: 'user',
        kind: 'instruction',
        status: 'completed',
        content: instruction,
        created_at: nowIso(),
      };
      found._messages.push(message);
      if (normalizedTarget === 'all') {
        found._retryQueue = [
          ...(found._retryQueue || []),
          ...found.participants.map((participant) => ({
            agentId: participant.id,
            commandId: '',
          })),
        ];
      } else if (
        found.participants.some((participant) => participant.id === normalizedTarget)
      ) {
        found._retryQueue = [
          ...(found._retryQueue || []),
          { agentId: normalizedTarget, commandId: '' },
        ];
      }
      bump(found);
      finishMockCommand(found, command.id, 'completed', {
        target: normalizedTarget,
        messageId: message.id,
        messageVersion: message.version,
      });
      publishAgentEvent('discussion.instruction.applied', {
        sessionId,
        commandId: command.id,
        target: normalizedTarget,
        message,
      });
      respondControl(callback, {
        ok: true,
        reason: 'instruction_queued',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    pauseDiscussion(sessionId, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (['pausing', 'paused'].includes(found.status)) {
        respondControl(callback, {
          ok: true,
          reason: 'already_paused',
          sessionId,
        });
        return;
      }
      if (found.status !== 'running' || found.controllable === false) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_active',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'pause',
        clientSubmitId,
      );
      found.status = 'pausing';
      found.updated_at = nowIso();
      publishAgentEvent('discussion.pause.requested', { sessionId, command });
      respondControl(callback, {
        ok: true,
        reason: 'pause_requested',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    resumeDiscussion(sessionId, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (!['pausing', 'paused'].includes(found.status)) {
        respondControl(callback, {
          ok: false,
          reason: 'not_paused',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'resume',
        clientSubmitId,
      );
      commandsFor(found)
        .filter(
          (item) =>
            item.command_type === 'pause' &&
            ['pending', 'processing'].includes(item.status),
        )
        .forEach((item) =>
          finishMockCommand(found, item.id, 'completed', {
            status: 'superseded_by_resume',
          }),
        );
      found.status = 'running';
      found.updated_at = nowIso();
      finishMockCommand(found, command.id, 'completed', { status: 'running' });
      publishAgentEvent('discussion.resume.requested', { sessionId, command });
      publishAgentEvent('discussion.resumed', {
        sessionId,
        status: 'running',
      });
      respondControl(callback, {
        ok: true,
        reason: 'resume_requested',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    retryDiscussionAgent(sessionId, agentId, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (!sessionIsActive(found.status) || found.controllable === false) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_active',
          sessionId,
        });
        return;
      }
      if (!found.participants.some((participant) => participant.id === agentId)) {
        respondControl(callback, {
          ok: false,
          reason: 'agent_not_found',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'retry_agent',
        clientSubmitId,
        agentId,
      );
      found._retryQueue = [
        ...(found._retryQueue || []),
        { agentId, commandId: command.id },
      ];
      publishAgentEvent('discussion.agent.retry_requested', {
        sessionId,
        command,
      });
      respondControl(callback, {
        ok: true,
        reason: 'retry_queued',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    reconvergeDiscussion(sessionId, clientSubmitId, callback) {
      const found = mockSessions.find((session) => session.id === sessionId);
      if (!found) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_found',
          sessionId,
        });
        return;
      }
      const existing = commandsFor(found).find(
        (command) => command.client_submit_id === clientSubmitId,
      );
      if (existing) {
        respondControl(callback, duplicateControlResult(found, existing));
        return;
      }
      if (!sessionIsActive(found.status) || found.controllable === false) {
        respondControl(callback, {
          ok: false,
          reason: 'session_not_active',
          sessionId,
        });
        return;
      }
      const { command } = createMockCommand(
        found,
        'reconverge',
        clientSubmitId,
      );
      found._reconvergeCommandIds = [
        ...(found._reconvergeCommandIds || []),
        command.id,
      ];
      publishAgentEvent('discussion.reconverge.requested', {
        sessionId,
        command,
      });
      respondControl(callback, {
        ok: true,
        reason: 'reconverge_queued',
        sessionId,
        duplicate: false,
        commandId: command.id,
        command,
      });
    },
    attachHelperToTask(memberId, taskId, callback) {
      const helper = sampleHelpers.find((h) => h.id === memberId);
      if (helper) {
        sampleTasks = sampleTasks.map((task) => {
          if (task.id !== taskId) return task;
          const existing = task.linkedMembers ?? [];
          if (existing.some((m) => m.id === memberId)) return task;
          const linkedMembers = [...existing, { id: helper.id, name: helper.name, tint: helper.tint }];
          return { ...task, linkedMembers, linkedCount: linkedMembers.length };
        });
      }
      callback(snapshotStr());
    },
    addHelper(callback) {
      callback(snapshotStr());
    },
    editHelper(_memberId, callback) {
      callback(snapshotStr());
    },
    removeKnowledge(cardId, callback) {
      mockKnowledge = mockKnowledge.filter((c) => c.id !== cardId);
      callback(snapshotStr());
      publish();
    },
    setTheme(presetId, mode, callback) {
      mockTheme.presetId = presetId;
      mockTheme.mode = mode;
      callback(snapshotStr());
      publish();
    },
    dashboardStats(days, callback) {
      callback(asJson({ ok: true, stats: mockStats(days, mockSessions.length) }));
    },
    usageStats(days, callback) {
      callback(asJson({ ok: true, stats: mockUsage(days) }));
    },
    balancesReady: balanceSignal,
    providerBalances(_refresh, requestId, callback) {
      callback(asJson({ ok: true }));
      window.setTimeout(() => balanceSignal.emit(asJson({ requestId, ok: true, cards: mockBalances() })), 300);
    },
    reworkRequest(sessionId, note, callback) {
      const found = mockSessions.find((s) => s.id === sessionId);
      if (!found) {
        callback(asJson({ ok: false, reason: 'session_not_found', sessionId }));
        return;
      }
      callback(asJson(buildRework(found, note)));
    },
    createReworkTask(sessionId, note, callback) {
      const found = mockSessions.find((s) => s.id === sessionId);
      if (!found) {
        callback(asJson({ result: { ok: false, reason: 'session_not_found', sessionId }, snapshot: currentSnapshot() }));
        return;
      }
      const request = buildRework(found, note);
      const id = `task-${Date.now()}`;
      const linkedMembers = sampleHelpers
        .filter((h) => (request.memberIds || []).includes(h.id))
        .map((h) => ({ id: h.id, name: h.name, tint: h.tint }));
      sampleTasks = [
        ...sampleTasks,
        {
          id,
          title: request.title || '返工',
          taskContract: request.taskContract,
          desc: request.desc || '',
          status: 'pending',
          linkedCount: linkedMembers.length,
          linkedMembers,
          running: false,
        },
      ];
      const response: ReworkResponse = {
        result: { ...request, reason: 'rework_task_created', taskId: id },
        snapshot: currentSnapshot(),
      };
      callback(asJson(response));
      publish();
    },
    scheduledJobs(callback) {
      callback(asJson({ ok: true, jobs: mockScheduledJobs }));
    },
    saveScheduledJob(draftJson, callback) {
      const draft = parseJson<ScheduledJobDraft>(draftJson, {
        name: '',
        schedule: { kind: 'daily', at: '09:00' },
        action: { kind: 'notify', title: '提醒', body: '' },
      });
      if (!draft.name.trim()) {
        callback(asJson({ ok: false, jobs: mockScheduledJobs, error: '请填写定时委托名称' }));
        return;
      }
      const existing = draft.id ? mockScheduledJobs.find((item) => item.id === draft.id) : undefined;
      const saved: ScheduledJob = {
        id: existing?.id || `job-${Date.now()}`,
        name: draft.name.trim(),
        enabled: draft.enabled ?? existing?.enabled ?? true,
        schedule: draft.schedule,
        action: draft.action,
        lastRunAt: existing?.lastRunAt || '',
        nextRunAt: nowIso(),
        createdAt: existing?.createdAt || nowIso(),
      };
      mockScheduledJobs = existing
        ? mockScheduledJobs.map((item) => (item.id === saved.id ? saved : item))
        : [...mockScheduledJobs, saved];
      callback(asJson({ ok: true, job: saved, jobs: mockScheduledJobs }));
    },
    toggleScheduledJob(jobId, enabled, callback) {
      mockScheduledJobs = mockScheduledJobs.map((item) =>
        item.id === jobId ? { ...item, enabled, nextRunAt: enabled ? nowIso() : '' } : item,
      );
      callback(asJson({ ok: true, jobs: mockScheduledJobs }));
    },
    removeScheduledJob(jobId, callback) {
      mockScheduledJobs = mockScheduledJobs.filter((item) => item.id !== jobId);
      callback(asJson({ ok: true, jobs: mockScheduledJobs }));
    },
    runScheduledJobNow(jobId, callback) {
      const found = mockScheduledJobs.find((item) => item.id === jobId);
      if (!found) {
        callback(asJson({ ok: false, error: '未找到该定时委托' }));
        return;
      }
      mockScheduledJobs = mockScheduledJobs.map((item) =>
        item.id === jobId ? { ...item, lastRunAt: nowIso() } : item,
      );
      callback(asJson({ ok: true, kind: found.action.kind, jobs: mockScheduledJobs, message: `已触发「${found.name}」` }));
    },
    companionLife(callback) {
      callback(asJson({
        ok: true,
        assistant: {
          name: 'anon',
          active: false,
          stage: '初生白纸',
          soulPreview: '',
          soulContent: '# anon 的人格演化档案\n',
          historyCount: 0,
          history: [],
        },
        vitals: {
          isSurfing: false,
          activeSessionId: '',
          activeSessionTitle: '',
          surfJobId: '',
          surfJobEnabled: false,
          nextSurfAt: '',
          lastSurfAt: '',
          mood: 76,
          moodLabel: '自在惬意',
          shareUrge: 48,
          shareLabel: '攒了点小感悟',
          hasSessdata: true,
          sessdataSource: 'dedicated',
          hasBiliJct: true,
          commentMode: 'draft',
          preferredTopics: '纪录片, 独立游戏, 科普',
          seenCount: 2,
          todayWatchedCount: 2,
          todayObservationCount: 1,
          todayPostedCount: 0,
          draftCommentCount: 1,
          maxDailyComments: 3,
        },
        timeline: [
          {
            id: 'video-BV1xx411c7mD',
            kind: 'video',
            timestamp: nowIso(),
            bvid: 'BV1xx411c7mD',
            url: 'https://www.bilibili.com/video/BV1xx411c7mD',
            title: '深夜便利店的灯光为什么让人安心？城市夜景摄影随谈',
            author: '街角胶片馆',
            cover: '',
            duration: '08:42',
            views: 38200,
            likes: 4120,
            observations: [
              {
                id: 'obs-demo-1',
                createdAt: nowIso(),
                source: '《深夜便利店的灯光为什么让人安心？》BV1xx411c7mD',
                summary: 'UP主拍了凌晨两点的街角便利店和晚归行人的剪影，弹幕都在聊下班路上的热关东煮。',
                reaction: '很喜欢这种不刻意煽情却有暖意的镜头，比起喧闹的网梗，安静讲日常细节的内容更让我着迷。',
                expressionNote: '暖白灯把雨夜切出一小块落脚地',
                score: 8,
              },
            ],
            comments: [
              {
                id: 'cmt-demo-1',
                createdAt: nowIso(),
                bvid: 'BV1xx411c7mD',
                message: '雨夜路过暖白灯光的便利店确实像有个临时避风港，03:15 那段收音里的雨声太舒服了。',
                score: 9,
                status: 'draft',
              },
            ],
          },
        ],
        diaries: [
          {
            day: nowIso().slice(0, 10),
            content: `# ${nowIso().slice(0, 10)}\n\n今天第一次自己去逛了视频站，没有急着到处说话，只是安静看了几段街景和科普。原来人类在深夜评论区里写下的小事这么鲜活。`,
          },
        ],
        todayLogicalDay: nowIso().slice(0, 10),
        hasTodayDiary: true,
      }));
    },
    triggerBiliSurfNow(callback) {
      callback(asJson({ ok: true, started: true, message: '已派 anon 去 B 站自主逛一轮！' }));
    },
    enableAutoBiliSurf(everyMinutes, callback) {
      callback(asJson({ ok: true, message: `已开启每 ${Math.round(everyMinutes / 60) || 3} 小时自动冲浪委托` }));
    },
    actCompanionComment(_commentId, action, callback) {
      callback(asJson({ ok: true, message: action === 'publish' ? '已批准发出评论草稿' : '已删除评论记录' }));
    },
    deleteCompanionObservation(_obsId, callback) {
      callback(asJson({ ok: true, message: '已移除该条随笔' }));
    },
    writeCompanionDiaryNow(callback) {
      callback(asJson({ ok: true, started: true, message: '正在后台撰写今日日记~' }));
    },
    companionStoryboard(bvid, callback) {
      callback(asJson({ ok: false, bvid, error: '预览环境无分镜缓存' }));
    },
    saveCompanionLifeSettings(_settingsJson, callback) {
      callback(asJson({ ok: true, message: '日常作息与互动设置已更新' }));
    },
  };
}
