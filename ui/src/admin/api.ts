export class ApiError extends Error { constructor(message: string, readonly status: number) { super(message); } }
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
  async request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
    const response = await fetch('/api/v1/admin' + path, { method, cache: 'no-store', credentials: 'omit', headers: { Authorization: 'Bearer ' + this.token, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
    if (response.status === 401) { this.expired(); throw new ApiError('登录令牌无效或已过期', 401); }
    const payload = await response.json().catch(() => null) as { ok?: boolean; data?: T; error?: { message?: string } } | null;
    if (!response.ok || !payload?.ok) throw new ApiError(response.status === 409 ? '数据已被其他窗口修改，请刷新后再保存' : payload?.error?.message || ('请求失败（' + response.status + '）'), response.status);
    return payload.data as T;
  }
}
export type UsageBucket = { calls: number; promptTokens: number; completionTokens: number; cachedTokens: number; cacheReportedCalls?: number; cacheInputTokens?: number; cacheMissTokens?: number; reasoningTokens?: number; cost: number | null };
export type Usage = { days: number; bucket?: 'hour' | 'day' | 'week'; currency: string; totals: UsageBucket & { unpricedCalls: number; estimatedCalls: number; listPricedCalls?: number }; prices?: { fetchedAt: string; cnyPerUsd: number; rateLearnt: boolean }; series: (UsageBucket & { day: string })[]; byModel: (UsageBucket & { model: string; providerName: string; providerId: string; servedCalls?: number; swappedCalls?: number; servedAs?: { model: string; calls: number }[]; servedNames?: { model: string; calls: number }[] })[]; bySource: (UsageBucket & { source: string })[] };
export type MemoryCategory = 'facts' | 'habits' | 'conversations';
export type PendingMemory = { id: string; type: string; key: string; value: unknown; confidence: number; workspaceId?: string; createdAt?: string; policyHint?: string; };
export type MemoryRow = { locator: Record<string, string | number>; title: string; text: string; revision: string; label?: string; channel?: string; scope?: string; createdAt?: string; active?: boolean; policyHint?: string };
export type MemoryPage = { items: MemoryRow[]; total: number; nextBefore?: number | null };
export type LogPage = { items: { id: string; source: string; level: string; text: string }[]; total: number; truncated: boolean };
export type ModelProtocol = 'openai' | 'openai-responses' | 'anthropic';
export type ThinkingMode = 'default' | 'disabled' | 'enabled';
/** 用户自填单价，元 / 百万 token；填了就不用原厂标价。 */
export type ProviderPricing = { input: number; output: number; cachedInput?: number };
export type Provider = { protocol?: ModelProtocol; thinkingMode?: ThinkingMode; supportsImages?: boolean; contextWindow?: number | null; detectedContextWindow?: number | null; priceRate?: number | null; pricing?: ProviderPricing | null; hasBalanceToken?: boolean; balanceUserId?: string; id: string; name: string; baseUrl: string; model: string; temperature: number; enabled: boolean; hasCredential: boolean };
export type Settings = { revision: string; providers: Provider[]; selectedProviderId: string; autoMemoryEnabled: boolean; conversationHabitsEnabled: boolean };
/** 决定 0018：默认模型不可用时按顺序换用的备用模型，以及正在冷却的服务。 */
export type FallbackRest = { providerId: string; category: string; secondsLeft: number; until: number };
export type Fallback = { revision: string; enabled: boolean; providers: string[]; unusable: string[]; limit: number; rests: FallbackRest[] };
