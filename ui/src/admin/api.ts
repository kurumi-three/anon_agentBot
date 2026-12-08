export class ApiError extends Error { constructor(message: string, readonly status: number, readonly field?: string) { super(message); } }
export class AdminClient {
  constructor(private readonly token: string, private readonly expired: () => void = () => undefined) {}
  async upload<T>(path: string, file: Blob, contentType = 'application/zip'): Promise<T> {
    const response = await fetch('/api/v1/admin' + path, { method: 'POST', body: file, credentials: 'omit', cache: 'no-store', headers: { Authorization: 'Bearer ' + this.token, 'Content-Type': contentType } });
    if (response.status === 401) { this.expired(); throw new ApiError('登录令牌无效或已过期', 401); }
    const payload = await response.json().catch(() => null);
    if (!response.ok || !payload?.ok) throw new ApiError(payload?.error?.message || '上传失败', response.status);
    return payload.data as T;
  }
  async download(path: string): Promise<Blob> {
    const response = await fetch('/api/v1/admin' + path, { cache: 'no-store', credentials: 'omit', headers: { Authorization: 'Bearer ' + this.token } });
    if (response.status === 401) { this.expired(); throw new ApiError('登录令牌无效或已过期', 401); }
    if (!response.ok) throw new ApiError('文件读取失败，请稍后重试或查看日志', response.status);
    return response.blob();
  }
  async request<T>(path: string, method = 'GET', body?: unknown, timeoutMs = 30_000, signal?: AbortSignal): Promise<T> {
    const controller = new AbortController();
    const abort = () => controller.abort();
    if (signal?.aborted) controller.abort();
    else signal?.addEventListener('abort', abort, { once: true });
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch('/api/v1/admin' + path, { method, signal: controller.signal, cache: 'no-store', credentials: 'omit', headers: { Authorization: 'Bearer ' + this.token, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
      if (response.status === 401) { this.expired(); throw new ApiError('登录令牌无效或已过期', 401); }
      const payload = await response.json().catch(error => {
        if (controller.signal.aborted) throw error;
        return null;
      }) as { ok?: boolean; data?: T; error?: { message?: string; details?: { field?: string } } } | null;
      if (!response.ok || !payload?.ok) throw new ApiError(response.status === 409 ? '数据已被其他窗口修改，请刷新后再保存' : payload?.error?.message || ('请求失败（' + response.status + '）'), response.status, payload?.error?.details?.field);
      return payload.data as T;
    } catch (error) {
      if (signal?.aborted) throw new DOMException('请求已取消', 'AbortError');
      if (controller.signal.aborted) {
        throw new ApiError(method === 'GET' ? '请求超时，请稍后重试。' : '请求超时，操作可能已生效，请刷新确认后再试。', 408);
      }
      throw error;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
    }
  }
}
export type UsageBucket = { calls: number; promptTokens: number; completionTokens: number; cachedTokens: number; cacheReportedCalls?: number; cacheInputTokens?: number; cacheMissTokens?: number; reasoningTokens?: number; cost: number | null };
export type Usage = { days: number; bucket?: 'hour' | 'day' | 'week'; currency: string; totals: UsageBucket & { unpricedCalls: number; estimatedCalls: number; listPricedCalls?: number }; prices?: { fetchedAt: string; cnyPerUsd: number; rateLearnt: boolean }; series: (UsageBucket & { day: string })[]; byModel: (UsageBucket & { model: string; providerName: string; providerId: string; servedCalls?: number; swappedCalls?: number; servedAs?: { model: string; calls: number }[]; servedNames?: { model: string; calls: number }[] })[]; bySource: (UsageBucket & { source: string })[] };
export type MemoryCategory = 'conversations';
export type MemoryRow = { locator: Record<string, string | number>; title: string; text: string; revision: string; label?: string; channel?: string; scope?: string; createdAt?: string };
export type MemoryPage = { items: MemoryRow[]; total: number; nextBefore?: number | null };
export type MarkdownMemoryDoc = {
  exists: boolean; path: string; content: string; preview?: string; template: string; revision: string;
  chars: number; rawChars: number; promptBudget: number; maxChars: number; truncated: boolean; active: boolean;
};
export type SoulSnapshot = {
  id: string; createdAt: string; reason: string; portrait: string; chars: number; preview: string;
};
export type SoulObservation = {
  id: string; createdAt: string; source: string; summary: string; reaction: string; expressionNote: string;
};
export type BiliCommentRecord = {
  id: string; createdAt: string; bvid: string; message: string; score: number; status: 'draft' | 'posted';
};
export type BiliSurfSnapshot = {
  commentMode: 'draft' | 'auto';
  maxDailyComments: number;
  preferredTopics: string;
  hasSessdata: boolean;
  sessdataSource: 'dedicated' | 'mcp' | 'env' | '';
  hasBiliJct: boolean;
  seenCount: number;
  todayPostedCount: number;
  recentComments: BiliCommentRecord[];
};
export type SoulDocument = MarkdownMemoryDoc & {
  stage: string;
  historyCount: number;
  history: SoulSnapshot[];
  observations: SoulObservation[];
  evidence?: { section: string; trait: string; id: string; source: string; reaction: string }[];
  observerSkillInstalled?: boolean;
  biliSurf?: BiliSurfSnapshot;
};
export type WorkspaceInstructionFile = { scope: 'global' | 'workspace' | 'local'; name: string; path: string; relativePath: string; chars: number; truncated: boolean; preview: string };
export type WorkspaceInstructionsSnapshot = {
  globalFile: { path: string; exists: boolean; chars: number; preview: string };
  workspaces: { id: string; name: string; path: string; isActive: boolean; files: WorkspaceInstructionFile[] }[];
  budgetChars: number; supportedNames: string[];
};
export type LogPage = { items: { id: string; source: string; level: string; text: string }[]; total: number; truncated: boolean };
export type ModelProtocol = 'openai' | 'openai-responses' | 'anthropic';
export type ThinkingMode = 'default' | 'disabled' | 'enabled';
/** 用户自填单价，元 / 百万 token；填了就不用原厂标价。 */
export type ProviderPricing = { input: number; output: number; cachedInput?: number };
export type Provider = { protocol?: ModelProtocol; thinkingMode?: ThinkingMode; reasoningEffort?: import('../lib/reasoning').ReasoningEffort; supportsTools?: boolean; supportsImages?: boolean; codingModel?: boolean; contextWindow?: number | null; maxTokens?: number | null; detectedContextWindow?: number | null; priceRate?: number | null; pricing?: ProviderPricing | null; matchedPricing?: ProviderPricing | null; hasBalanceToken?: boolean; balanceUserId?: string; id: string; name: string; baseUrl: string; model: string; temperature: number; enabled: boolean; hasCredential: boolean };
export type Settings = { revision: string; providers: Provider[]; selectedProviderId: string };
/** 决定 0018：默认模型不可用时按顺序换用的备用模型，以及正在冷却的服务。 */
export type FallbackRest = { providerId: string; category: string; secondsLeft: number; until: number };
export type Fallback = { revision: string; enabled: boolean; providers: string[]; unusable: string[]; limit: number; rests: FallbackRest[] };
export type VersionCheckStatus = 'idle' | 'up_to_date' | 'update_available' | 'no_release' | 'disabled' | 'error';
export type VersionInfo = {
  currentVersion: string;
  latestVersion: string;
  hasUpdate: boolean;
  status: VersionCheckStatus;
  message: string;
  releaseUrl: string;
  releasesPageUrl: string;
  releaseName: string;
  publishedAt: string;
  notesPreview: string;
  checkedAt: string;
  autoCheckEnabled: boolean;
  repo: string;
};
