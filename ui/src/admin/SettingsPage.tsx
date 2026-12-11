import { useEffect, useRef, useState } from 'react';
import { PopoverSelect, type PopoverSelectOption } from '../components/PopoverSelect';
import type { ReasoningEffort, ReasoningOption } from '../lib/reasoning';
import type { AdminClient, ModelProtocol, Provider, ProviderPricing, Settings, ThinkingMode } from './api';
import { Modal, Notice, ResourceStatus, useResource, useToast } from './common';
import { Icon } from './icons';
import { ModelFallbackSection } from './ModelFallback';
import { PROVIDER_PRESETS, type ProviderPreset } from './provider-presets';
import { confirmAction } from '../components/ConfirmDialog';
import './ProviderPricing.css';

const protocolLabel = (protocol?: ModelProtocol) =>
  ({ openai: 'OpenAI', 'openai-responses': 'Responses', anthropic: 'Anthropic' }[protocol || 'openai']);

export function isEmbeddingOnlyProvider(p: Pick<Provider, 'name' | 'model'>): boolean {
  const rawName = (p.name || '').toLowerCase();
  const rawModel = (p.model || '').trim().toLowerCase();
  if (rawName.includes('仅记忆')) return true;
  if (!rawModel) return false;
  if (
    rawModel === 'bge-small-zh-v1.5-chunked-v1' ||
    rawModel.includes('embedding') ||
    rawModel.includes('embed-') ||
    rawModel.includes('-embed') ||
    rawModel.includes('_embed') ||
    rawModel.includes('bge-') ||
    rawModel.includes('rerank') ||
    rawModel.includes('multilingual-e5') ||
    rawModel.endsWith('-tts') ||
    rawModel.includes('whisper') ||
    rawModel.includes('paraformer') ||
    rawModel.includes('sensevoice') ||
    rawModel.includes('funasr') ||
    rawModel.includes('tts-1') ||
    rawModel.includes('cosyvoice') ||
    rawModel.includes('fish-speech')
  ) {
    return true;
  }
  const tail = rawModel.split('/').pop() || rawModel;
  return tail.startsWith('e5-') || tail.startsWith('gte-');
}

const LOCAL_BGE_MODEL = 'bge-small-zh-v1.5-chunked-v1';

export function isManagedLocalEmbeddingProvider(
  p: Pick<Provider, 'name' | 'model' | 'baseUrl'>,
): boolean {
  if (p.model === LOCAL_BGE_MODEL) return true;
  const host = (p.baseUrl || '').toLowerCase();
  const isLoopback = host.includes('127.0.0.1') || host.includes('localhost');
  return isLoopback && p.name.includes('本地向量 BGE-small');
}

function shortEndpoint(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    return parsed.host + (parsed.pathname && parsed.pathname !== '/' ? parsed.pathname : '');
  } catch {
    return rawUrl;
  }
}

const INPUT_CAPACITY_PRESETS: { label: string; tokens: number }[] = [
  { label: '32K', tokens: 32_000 },
  { label: '64K', tokens: 64_000 },
  { label: '128K', tokens: 128_000 },
  { label: '256K', tokens: 256_000 },
  { label: '400K', tokens: 400_000 },
  { label: '1M', tokens: 1_000_000 },
];

const OUTPUT_CAPACITY_PRESETS: { label: string; tokens: number }[] = [
  { label: '8K', tokens: 8_000 },
  { label: '16K', tokens: 16_000 },
  { label: '32K', tokens: 32_000 },
  { label: '64K', tokens: 64_000 },
];

const CAPACITY_PATTERN = /^(\d+(?:\.\d+)?)([km])?$/i;
const CAPACITY_SCALE = { k: 1_000, m: 1_000_000 } as const;

/**
 * Parse DSH-style token capacity shorthand (`400k`, `256K`, `1M`, `1.5m`, `128,000`).
 * Returns `null` when blank, integer token count when valid, or `undefined` when invalid.
 */
export function parseTokenCapacity(
  text: string,
  minTokens: number,
  maxTokens: number,
): number | null | undefined {
  const cleaned = text.trim().replace(/[,，_\s]/g, '').replace(/tokens?$/i, '');
  if (!cleaned) return null;
  const match = CAPACITY_PATTERN.exec(cleaned);
  if (!match) return undefined;
  const numStr = match[1]!;
  const suffix = match[2]?.toLowerCase() as 'k' | 'm' | undefined;
  if (!suffix && numStr.includes('.')) return undefined;
  const scale = suffix ? CAPACITY_SCALE[suffix] : 1;
  const scaled = Number(numStr) * scale;
  if (!Number.isFinite(scaled)) return undefined;
  const rounded = Math.round(scaled);
  if (Math.abs(scaled - rounded) >= 1e-6) return undefined;
  return rounded >= minTokens && rounded <= maxTokens ? rounded : undefined;
}

/** Format stored token count in compact K/M notation (`400000` -> `'400K'`, `1000000`/`1048576` -> `'1M'`). */
export function formatTokenCapacity(value: number | null | undefined): string {
  if (value == null || !Number.isInteger(value) || value <= 0) return '';
  if (value % 1_000_000 === 0) return `${value / 1_000_000}M`;
  if (value % 1_048_576 === 0) return `${value / 1_048_576}M`;
  if (value % 1_000 === 0) return `${value / 1_000}K`;
  if (value % 1_024 === 0) return `${value / 1_024}K`;
  return String(value);
}

/** The typed context window: null when blank, undefined when invalid (decision 0016 + K/M shorthand). */
export function contextWindowValue(text: string): number | null | undefined {
  return parseTokenCapacity(text, 1_000, 10_000_000);
}

/** The typed max output tokens cap: null when blank, undefined when invalid. */
export function maxTokensValue(text: string): number | null | undefined {
  return parseTokenCapacity(text, 256, 1_000_000);
}

/** The typed rate on list prices: null when blank or 1, undefined when invalid. */
export function priceRateValue(text: string): number | null | undefined {
  const value = text.trim().replace(/[倍x×\s]/gi, '');
  if (!value) return null;
  if (!/^\d*\.?\d+$/.test(value)) return undefined;
  const parsed = Number(value);
  if (parsed === 1) return null;
  return parsed >= 0.001 && parsed <= 100 ? parsed : undefined;
}

/** Typed prices (yuan per million): null when all blank, undefined when incomplete or invalid. */
export function pricingValue(input: string, output: string, cached: string): ProviderPricing | null | undefined {
  const parts = [input, output, cached].map(text => text.trim());
  if (parts.every(part => !part)) return null;
  const numbers = parts.map(part => (part === '' ? null : /^\d*\.?\d+$/.test(part) ? Number(part) : NaN));
  const [inPrice, outPrice, cachePrice] = numbers;
  if (inPrice === null || outPrice === null || numbers.some(n => n !== null && (!Number.isFinite(n) || n > 100_000))) return undefined;
  return cachePrice === null ? { input: inPrice, output: outPrice } : { input: inPrice, output: outPrice, cachedInput: cachePrice };
}

export function SettingsPage({
  client,
  onNavigate,
}: {
  client: AdminClient;
  onNavigate?: (page: string) => void;
}) {
  const resource = useResource<Settings>(client, '/settings');
  const settings = resource.data;
  const { toast, show } = useToast();
  const [editing, setEditing] = useState<Provider | 'new' | { preset: ProviderPreset } | null>(null);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const selected = settings?.providers.find(provider => provider.id === settings.selectedProviderId);
  const visibleProviders = settings?.providers.filter(
    provider => !isManagedLocalEmbeddingProvider(provider) || provider.id === settings.selectedProviderId,
  ) ?? [];
  const hasUsableChatProvider = visibleProviders.some(
    provider => provider.enabled && !isEmbeddingOnlyProvider(provider),
  );

  const selectProvider = async (id: string) => {
    if (!settings || saving || resource.loading || id === settings.selectedProviderId) return;
    setSaving(true);
    setFailed(false);
    try {
      const saved = await client.request<Settings>('/settings', 'PUT', {
        revision: settings.revision,
        selectedProviderId: id,
      });
      resource.setData(saved);
      show('已保存，下一次聊天调用使用新模型。');
    } catch (e) {
      setFailed(true);
      show(e instanceof Error ? e.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <div className="panel-heading">
        <div>
          <h1>语言模型</h1>
          <p className="muted">管理日常对话与多模态模型服务、默认路由及故障自动切换。</p>
        </div>
        <div className="row-actions">
          <button className="primary" disabled={saving || !settings} onClick={() => setEditing('new')}>
            <Icon name="plus" size={15} />添加服务
          </button>
          <button disabled={saving} onClick={resource.reload}>
            <Icon name="refresh" size={14} />刷新
          </button>
        </div>
      </div>

      {(resource.loading || resource.error || toast) && (
        <div className="settings-feedback">
          <ResourceStatus {...resource} />
          {!resource.loading && !resource.error && toast && <Notice error={failed}>{toast}</Notice>}
        </div>
      )}

      {settings && (
        <>
          {!hasUsableChatProvider && (
            <section className="onboarding-card" aria-label="首次配置快速开始">
              <div className="onboarding-head">
                <div>
                  <span className="onboarding-eyebrow">快速开始 · 3 步可用</span>
                  <h2>先接入一个聊天模型，即可开始对话</h2>
                  <p className="muted">点击下方任意常用服务商自动填入接口地址与默认模型，粘贴 API Key 并测试通过即可（本地 Ollama 免密钥）。</p>
                </div>
              </div>
              <ol className="onboarding-steps">
                <li><strong>1. 选择服务商</strong><span>点下方预设自动填表</span></li>
                <li><strong>2. 填入密钥并测试</strong><span>验证连通后保存</span></li>
                <li><strong>3. 回到工作台</strong><span>直接发消息或选项目目录</span></li>
              </ol>
              <div className="provider-preset-grid" role="group" aria-label="常用模型服务商快捷入口">
                {PROVIDER_PRESETS.slice(0, 6).map(preset => (
                  <button
                    key={preset.id}
                    type="button"
                    className="provider-preset-chip"
                    onClick={() => setEditing({ preset })}
                  >
                    <strong>{preset.label}</strong>
                    <span>{preset.keyOptional ? '本地免 Key' : preset.model}</span>
                  </button>
                ))}
                <button
                  type="button"
                  className="provider-preset-chip custom"
                  onClick={() => setEditing('new')}
                >
                  <strong>其他兼容接口</strong>
                  <span>手动填写 Base URL</span>
                </button>
              </div>
            </section>
          )}
          <section className="default-model" aria-label="默认聊天模型">
            <div className="default-model-copy">
              <h2>默认聊天模型</h2>
              <p>
                {selected
                  ? `${selected.name} · ${selected.model}${selected.enabled ? ' · 用于日常对话与工作台任务' : ' · 此服务已停用，请重新选择'}`
                  : '选择一个已启用的模型服务作为默认模型。'}
              </p>
            </div>
            <div className="default-model-select">
              <PopoverSelect
                id="default-provider"
                ariaLabel="默认聊天模型"
                placeholder="未选择默认模型"
                searchPlaceholder="搜索服务名或模型 ID…"
                disabled={saving || !settings}
                value={settings.selectedProviderId}
                minMenuWidth={320}
                maxMenuWidth={460}
                options={[
                  ...(!settings.selectedProviderId
                    ? [{ value: '', label: '未选择', disabled: true }]
                    : []),
                  ...visibleProviders
                    .filter(p => p.enabled || p.id === settings.selectedProviderId)
                    .map((p): PopoverSelectOption => {
                      const embedOnly = isEmbeddingOnlyProvider(p);
                      const badges: string[] = [protocolLabel(p.protocol)];
                      if (p.supportsImages) badges.push('视觉');
                      if (p.supportsTools === false) badges.push('纯对话');
                      const win = p.contextWindow ?? p.detectedContextWindow;
                      if (win != null) badges.push(formatTokenCapacity(win));
                      if (embedOnly) badges.push('仅记忆');
                      if (!p.enabled) badges.push('已停用');
                      return {
                        value: p.id,
                        label: p.name,
                        sublabel: p.model,
                        dot: !p.enabled ? 'disabled' : p.hasCredential ? 'ready' : 'missing',
                        badges,
                        disabled: !p.enabled || (embedOnly && p.id !== settings.selectedProviderId),
                      };
                    }),
                ]}
                onChange={nextId => void selectProvider(nextId)}
              />
            </div>
          </section>

          <section className="models-list-section" aria-label="模型服务">
            <div className="settings-section-heading">
              <h2>
                已配置服务<span className="count-badge">{visibleProviders.length}</span>
              </h2>
            </div>
            {visibleProviders.length ? (
              <div className="provider-list">
                {visibleProviders.map(provider => {
                  const dotState = !provider.enabled ? 'disabled' : provider.hasCredential ? 'ready' : 'missing';
                  const dotTitle = !provider.enabled
                    ? '已停用'
                    : provider.hasCredential
                      ? '已启用 · 已配置密钥'
                      : '已启用 · 未配置密钥';
                  const effectiveWin = provider.contextWindow ?? provider.detectedContextWindow;
                  return (
                    <article className="model-provider" key={provider.id}>
                      <div className="model-provider-row">
                        <div className="provider-identity">
                          <span className={`provider-dot ${dotState}`} title={dotTitle} aria-label={dotTitle} />
                          <div className="provider-main">
                            <div className="provider-name-line">
                              <h3>{provider.name}</h3>
                              {provider.id === settings.selectedProviderId && (
                                <span className="provider-default">默认</span>
                              )}
                              <span className="provider-tag">{protocolLabel(provider.protocol)}</span>
                              {provider.supportsImages && <span className="provider-tag">视觉</span>}
                              {provider.supportsTools === false && <span className="provider-tag muted-tag">纯对话</span>}
                              {isEmbeddingOnlyProvider(provider) && (
                                <span className="provider-tag muted-tag">被动模型 · 不参与对话</span>
                              )}
                              {effectiveWin != null && (
                                <span className="provider-tag">{formatTokenCapacity(effectiveWin)}</span>
                              )}
                              {!provider.enabled && <span className="provider-tag muted-tag">已停用</span>}
                              {provider.enabled && !provider.hasCredential && (
                                <span className="provider-tag warn-tag">未配密钥</span>
                              )}
                            </div>
                            <div className="provider-sub-line">
                              <code>{provider.model}</code>
                              <span className="provider-endpoint" title={provider.baseUrl}>
                                {shortEndpoint(provider.baseUrl)}
                              </span>
                            </div>
                          </div>
                        </div>
                        <div className="row-actions">
                          {onNavigate && isEmbeddingOnlyProvider(provider) && (
                            <button
                              type="button"
                              disabled={saving}
                              onClick={() => onNavigate('vector-model')}
                            >
                              向量模型设置
                            </button>
                          )}
                          {provider.enabled &&
                            provider.id !== settings.selectedProviderId &&
                            !isEmbeddingOnlyProvider(provider) && (
                              <button
                                type="button"
                                className="provider-set-default-btn"
                                disabled={saving}
                                onClick={() => void selectProvider(provider.id)}
                              >
                                设为默认
                              </button>
                            )}
                          <button disabled={saving} onClick={() => setEditing(provider)}>
                            编辑 / 测试
                          </button>
                          <button
                            disabled={saving}
                            className="danger"
                            aria-label={'删除 ' + provider.name}
                            onClick={async () => {
                              const ok = await confirmAction({
                                title: `删除模型服务「${provider.name}」？`,
                                description: '删除后该配置将被移除，请确认未作为当前默认模型使用。',
                                confirmLabel: '删除',
                                tone: 'danger',
                              });
                              if (!ok) return;
                              setSaving(true);
                              setFailed(false);
                              try {
                                await client.request('/providers/' + encodeURIComponent(provider.id), 'DELETE', {
                                  revision: settings.revision,
                                });
                                show('模型服务已删除');
                                resource.reload();
                              } catch (e) {
                                setFailed(true);
                                show(e instanceof Error ? e.message : '删除失败');
                              } finally {
                                setSaving(false);
                              }
                            }}
                          >
                            删除
                          </button>
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>
            ) : (
              <div className="provider-empty">
                <span className="model-mark">
                  <Icon name="server" size={22} />
                </span>
                <h3>连接第一个模型服务</h3>
                <p>支持 OpenAI 兼容、Responses 和 Anthropic 协议。</p>
                <button className="primary" disabled={saving} onClick={() => setEditing('new')}>
                  <Icon name="plus" size={15} />添加模型服务
                </button>
              </div>
            )}
          </section>

          <ModelFallbackSection client={client} settings={settings} onSaved={resource.reload} />
          {onNavigate && (
            <div className="subpage-inline-entry" style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
              <button type="button" onClick={() => onNavigate('vector-model')}>
                前往「向量模型」独立配置 Embedding 接口 →
              </button>
              <button type="button" onClick={() => onNavigate('decision-model')}>
                前往「决策模型」独立配置轻量判断接口 →
              </button>
            </div>
          )}
          <p className="settings-note">
            <Icon name="key" size={14} />
            <span>API Key 加密存储且不会回显；向量模型与决策模型均已在上方独立标签页配置，不会混入此处语言模型列表。</span>
          </p>
        </>
      )}

      {editing && settings && (
        <ProviderEditor
          client={client}
          settings={settings}
          initial={editing === 'new' || 'preset' in editing ? null : editing}
          initialPreset={editing !== 'new' && 'preset' in editing ? editing.preset : null}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setFailed(false);
            setEditing(null);
            resource.reload();
            show('模型服务已保存，下一次调用生效。');
          }}
        />
      )}
    </>
  );
}

type Check = {
  ok: boolean;
  message: string;
  models?: string[];
  contextWindows?: Record<string, number | null>;
};

function providerModelScope(baseUrl: string, protocol: ModelProtocol, model: string) {
  const url = baseUrl.trim().replace(/\/+$/, '');
  return JSON.stringify([url.endsWith('/v1') ? url : `${url}/v1`, protocol, model.trim()]);
}

function ProviderEditor({
  client,
  settings,
  initial,
  initialPreset = null,
  onClose,
  onSaved,
}: {
  client: AdminClient;
  settings: Settings;
  initial: Provider | null;
  initialPreset?: ProviderPreset | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const credentialRef = useRef<HTMLInputElement>(null);
  const [activePreset, setActivePreset] = useState<ProviderPreset | null>(initial ? null : initialPreset);
  const [name, setName] = useState(initial?.name || initialPreset?.name || '');
  const [baseUrl, setBaseUrl] = useState(initial?.baseUrl || initialPreset?.baseUrl || '');
  const [model, setModel] = useState(initial?.model || initialPreset?.model || '');
  const [protocol, setProtocol] = useState<ModelProtocol>(initial?.protocol ?? initialPreset?.protocol ?? 'openai');
  const [customProtocol, setCustomProtocol] = useState(() => (initial?.protocol ?? initialPreset?.protocol ?? 'openai') !== 'openai');
  const [thinkingMode, setThinkingMode] = useState<ThinkingMode>(initial?.thinkingMode ?? 'default');
  const [reasoningEffort, setReasoningEffort] = useState<ReasoningEffort>(() => {
    if (initial?.reasoningEffort && initial.reasoningEffort !== 'default') return initial.reasoningEffort;
    if ((initial?.protocol ?? 'openai') === 'openai' && /^(deepseek-v4|deepseek-flash)/i.test((initial?.model || '').split('/').pop() || '')) {
      if (initial?.thinkingMode === 'enabled') return 'enabled';
      if (initial?.thinkingMode === 'disabled') return 'off';
    }
    return 'default';
  });
  const [reasoningOptions, setReasoningOptions] = useState<ReasoningOption[]>([{ value: 'default', label: '模型默认' }]);
  const [reasoningError, setReasoningError] = useState('');
  useEffect(() => {
    let disposed = false;
    setReasoningError('');
    void client.request<{ options: ReasoningOption[] }>(`/models/reasoning?protocol=${encodeURIComponent(protocol)}&model=${encodeURIComponent(model)}`)
      .then(reply => { if (!disposed) setReasoningOptions(reply.options || [{ value: 'default', label: '模型默认' }]); })
      .catch(() => { if (!disposed) setReasoningError('思考能力读取失败，保存时会重新校验。'); });
    return () => { disposed = true; };
  }, [client, model, protocol]);
  const temperature = initial?.temperature ?? 0.7;
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [supportsTools, setSupportsTools] = useState(initial?.supportsTools ?? initialPreset?.supportsTools ?? true);
  const [supportsImages, setSupportsImages] = useState(initial?.supportsImages ?? initialPreset?.supportsImages ?? false);

  const scope = providerModelScope(baseUrl, protocol, model);
  const sameModel =
    initial && scope === providerModelScope(initial.baseUrl, initial.protocol ?? 'openai', initial.model);

  const [windowDraft, setWindowDraft] = useState<{ scope: string; value: string } | null>(() =>
    !initial && initialPreset
      ? {
          scope: providerModelScope(initialPreset.baseUrl, initialPreset.protocol, initialPreset.model),
          value: formatTokenCapacity(initialPreset.contextWindow),
        }
      : null,
  );
  const contextWindow =
    windowDraft?.scope === scope
      ? windowDraft.value
      : sameModel
        ? formatTokenCapacity(initial?.contextWindow)
        : '';
  const windowValue = contextWindowValue(contextWindow);

  const [maxOutDraft, setMaxOutDraft] = useState<{ scope: string; value: string } | null>(null);
  const maxOutputText =
    maxOutDraft?.scope === scope
      ? maxOutDraft.value
      : sameModel
        ? formatTokenCapacity(initial?.maxTokens)
        : '';
  const maxOutValue = maxTokensValue(maxOutputText);

  const [priceRate, setPriceRate] = useState(initial?.priceRate ? String(initial.priceRate) : '');
  const rateValue = priceRateValue(priceRate);
  const [inPrice, setInPrice] = useState(initial?.pricing ? String(initial.pricing.input) : '');
  const [outPrice, setOutPrice] = useState(initial?.pricing ? String(initial.pricing.output) : '');
  const [cachePrice, setCachePrice] = useState(
    initial?.pricing?.cachedInput != null && initial.pricing.cachedInput !== initial.pricing.input
      ? String(initial.pricing.cachedInput)
      : '',
  );
  const typedPricing = pricingValue(inPrice, outPrice, cachePrice);

  const [balanceToken, setBalanceToken] = useState('');
  const [clearBalanceToken, setClearBalanceToken] = useState(false);
  const [balanceUserId, setBalanceUserId] = useState(initial?.balanceUserId || '');
  const [credential, setCredential] = useState('');
  const [catalog, setCatalog] = useState<Check | null>(null);
  const models = catalog?.models ?? [];
  const listedWindow = catalog?.contextWindows?.[model.trim()];
  const catalogWindow = models.includes(model.trim())
    ? typeof listedWindow === 'number'
      ? listedWindow
      : null
    : undefined;
  const detectedWindow =
    catalogWindow === undefined
      ? sameModel && !credential
        ? initial?.detectedContextWindow
        : null
      : catalogWindow;

  const windowLabel =
    windowValue === undefined
      ? '容量格式无效（支持如 128K、400K、1M）'
      : windowValue !== null
        ? `手动填写：${windowValue.toLocaleString()} token。`
        : detectedWindow != null
          ? `自动识别：${detectedWindow.toLocaleString()} token。`
          : '上下文窗口未知。';

  const maxOutLabel =
    maxOutValue === undefined
      ? '格式无效（支持如 8K、32K、64K）'
      : maxOutValue !== null
        ? `${maxOutValue.toLocaleString()} token`
        : '使用提供商默认值';

  const matched = sameModel ? initial?.matchedPricing : null;
  const pricingSummaryNote =
    typedPricing
      ? `自定义 ¥${typedPricing.input} / ¥${typedPricing.output}`
      : rateValue
        ? `原厂标价 × ${rateValue}`
        : matched
          ? `已匹配原厂价 · 输入 ¥${matched.input} / 输出 ¥${matched.output}`
          : '默认按内置 models.dev 原厂价表估算';

  const [result, setResult] = useState<Check | null>(null);
  const [busy, setBusy] = useState('');

  const check = async (operation: 'test' | 'models') => {
    if (busy) return;
    setBusy(operation);
    setResult(null);
    if (operation === 'models') setCatalog(null);
    try {
      const value = await client.request<Check>('/providers/check', 'POST', {
        operation,
        id: initial?.id || '',
        revision: settings.revision,
        baseUrl,
        model,
        protocol,
        thinkingMode, reasoningEffort,
        temperature,
        credential: credential || null,
      });
      if (value.ok && operation === 'models' && value.models) setCatalog(value);
      setResult(value);
    } catch (e) {
      setResult({ ok: false, message: e instanceof Error ? e.message : '检查失败' });
    } finally {
      setBusy('');
    }
  };

  const applyPreset = (preset: ProviderPreset) => {
    setActivePreset(preset);
    setName(preset.name);
    setBaseUrl(preset.baseUrl);
    setModel(preset.model);
    setProtocol(preset.protocol);
    setCustomProtocol(preset.protocol !== 'openai');
    setSupportsTools(preset.supportsTools);
    setSupportsImages(preset.supportsImages);
    setWindowDraft({
      scope: providerModelScope(preset.baseUrl, preset.protocol, preset.model),
      value: formatTokenCapacity(preset.contextWindow),
    });
    setCatalog(null);
    setResult(null);
    window.setTimeout(() => credentialRef.current?.focus(), 0);
  };

  return (
    <Modal title={initial ? '编辑模型服务' : '添加模型服务'} onClose={onClose}>
      <form
        className="dsh-provider-form"
        onSubmit={async e => {
          e.preventDefault();
          if (busy) return;
          if (windowValue === undefined) {
            setResult({ ok: false, message: '上下文窗口须为 1K ~ 10M 之间的容量（如 128K、400K、1M），或留空。' });
            return;
          }
          if (maxOutValue === undefined) {
            setResult({ ok: false, message: '最大输出须为 256 ~ 1M 之间的容量（如 8K、32K、64K），或留空。' });
            return;
          }
          if (rateValue === undefined) {
            setResult({ ok: false, message: '标价倍率须为 0.001 到 100 之间的数字，或留空。' });
            return;
          }
          if (typedPricing === undefined) {
            setResult({ ok: false, message: '自定义单价须同时填写输入和输出（元 / 百万 token），或全部留空。' });
            return;
          }
          if (!/^\d*$/.test(balanceUserId.trim())) {
            setResult({ ok: false, message: '用户 ID 只能是数字，或留空。' });
            return;
          }
          setBusy('save');
          setResult(null);
          try {
            await client.request('/providers', 'PUT', {
              revision: settings.revision,
              id: initial?.id || '',
              name,
              baseUrl,
              model,
              protocol: customProtocol ? protocol : 'openai',
              thinkingMode, reasoningEffort,
              temperature,
              enabled,
              supportsTools,
              supportsImages,
              contextWindow: windowValue,
              maxTokens: maxOutValue,
              ...(catalogWindow === undefined ? {} : { detectedContextWindow: catalogWindow }),
              priceRate: rateValue,
              pricing: typedPricing,
              balanceToken: balanceToken.trim() ? balanceToken.trim() : clearBalanceToken ? '' : null,
              balanceUserId: balanceUserId.trim(),
              credential: credential || null,
            });
            onSaved();
          } catch (error) {
            setResult({ ok: false, message: error instanceof Error ? error.message : '保存失败' });
          } finally {
            setBusy('');
          }
        }}
      >
        {!initial && (
          <div className="provider-preset-picker">
            <div className="provider-preset-bar-head">
              <span>常用服务商一键填充</span>
              {activePreset?.keyUrl && (
                <a href={activePreset.keyUrl} target="_blank" rel="noreferrer">
                  获取 {activePreset.label} API Key ↗
                </a>
              )}
            </div>
            <div className="provider-preset-pills" role="group" aria-label="模型服务商预设">
              {PROVIDER_PRESETS.map(preset => (
                <button
                  key={preset.id}
                  type="button"
                  className={`provider-preset-pill${activePreset?.id === preset.id ? ' active' : ''}`}
                  disabled={!!busy}
                  onClick={() => applyPreset(preset)}
                >
                  {preset.label}
                </button>
              ))}
            </div>
            {activePreset && <p className="provider-preset-hint">{activePreset.hint}</p>}
          </div>
        )}
        <div className="dsh-form-grid-2">
          <label>
            显示名称
            <input
              type="text"
              value={name}
              placeholder="例如 硅基流动 / DeepSeek"
              autoComplete="off"
              spellCheck={false}
              onChange={e => setName(e.target.value)}
              required
              disabled={!!busy}
            />
          </label>
          <label>
            服务地址（Base URL）
            <input
              type="text"
              value={baseUrl}
              placeholder="例如 https://api.openai.com/v1 或 https://api.deepseek.com/v1"
              autoComplete="off"
              spellCheck={false}
              onChange={e => {
                setBaseUrl(e.target.value);
                setCatalog(null);
                setResult(null);
              }}
              required
              disabled={!!busy}
            />
          </label>
        </div>

        <label>
          API 密钥{initial?.hasCredential ? '（已配置，留空保持不变）' : activePreset?.keyOptional ? '（本地服务可留空）' : ''}
          <input
            ref={credentialRef}
            type="password"
            value={credential}
            placeholder={initial?.hasCredential ? '已保存密钥 — 输入新值可替换' : activePreset?.keyOptional ? '本地 Ollama 可不填' : 'sk-...'}
            onChange={e => {
              setCredential(e.target.value);
              setCatalog(null);
              setResult(null);
            }}
            autoComplete="new-password"
            disabled={!!busy}
          />
        </label>

        <div className="dsh-model-input-row">
          <label>
            模型参数值
            <input
              value={model}
              placeholder="输入模型参数值，例如 gpt-4o 或 deepseek-chat"
              onChange={e => {
                setModel(e.target.value);
                setResult(null);
              }}
              required
              disabled={!!busy}
            />
          </label>
          <button
            type="button"
            disabled={!!busy || !baseUrl.trim()}
            onClick={() => void check('models')}
          >
            {busy === 'models' ? '正在读取…' : '读取模型列表'}
          </button>
        </div>

        {!!models.length && (
          <label>
            从服务商目录选择
            <PopoverSelect
              ariaLabel="从服务商目录选择"
              placeholder="选择模型，或在上方手动填写"
              searchPlaceholder="输入关键词快速过滤模型…"
              searchable={models.length >= 5}
              disabled={!!busy}
              value={models.includes(model) ? model : ''}
              minMenuWidth={320}
              maxMenuWidth={500}
              options={models.map(id => {
                const cw = catalog?.contextWindows?.[id];
                return {
                  value: id,
                  label: id,
                  badges: cw != null ? [formatTokenCapacity(cw)] : undefined,
                };
              })}
              onChange={nextModel => {
                if (nextModel) {
                  setModel(nextModel);
                  setResult(null);
                }
              }}
            />
          </label>
        )}

        <div className="dsh-adv-section">
          <span className="dsh-adv-title">高级配置</span>

          <div className="dsh-caps-bar">
            <label className="dsh-cap-check" title="关闭后向该模型请求时不附带工具定义（省约 6K 输入 Token，也兼容不支持 Function Calling 的纯聊天模型）">
              <input
                type="checkbox"
                checked={supportsTools}
                onChange={e => setSupportsTools(e.target.checked)}
                disabled={!!busy}
              />
              工具调用
            </label>
            <label className="dsh-cap-check">
              <input
                type="checkbox"
                checked={supportsImages}
                onChange={e => setSupportsImages(e.target.checked)}
                disabled={!!busy}
              />
              图片输入
            </label>
            {(reasoningOptions.length > 1 || reasoningEffort !== 'default') && <label className="dsh-cap-check">
              默认思考
              <PopoverSelect
                compact
                searchable={false}
                ariaLabel="模型默认思考强度"
                value={reasoningEffort}
                disabled={!!busy}
                minMenuWidth={180}
                options={[
                  ...(!reasoningOptions.some(option => option.value === reasoningEffort)
                    ? [{ value: reasoningEffort, label: '已保存的档位不适用' }]
                    : []),
                  ...reasoningOptions.map(option => ({ value: option.value, label: option.label })),
                ]}
                onChange={next => {
                  setReasoningEffort(next as ReasoningEffort);
                  setThinkingMode('default');
                }}
              />
            </label>}
            {reasoningError && <span role="status">{reasoningError}</span>}
            <label className="dsh-cap-check">
              <input
                type="checkbox"
                checked={customProtocol}
                onChange={e => {
                  const next = e.target.checked;
                  setCustomProtocol(next);
                  if (!next) setProtocol('openai');
                  setCatalog(null);
                  setResult(null);
                }}
                disabled={!!busy}
              />
              自定义协议
            </label>
            <label className="dsh-cap-check">
              <input
                type="checkbox"
                checked={enabled}
                onChange={e => setEnabled(e.target.checked)}
                disabled={!!busy}
              />
              启用
            </label>
          </div>

          {customProtocol && (
            <label>
              接口协议
              <PopoverSelect
                searchable={false}
                ariaLabel="接口协议"
                value={protocol}
                disabled={!!busy}
                options={[
                  { value: 'openai', label: 'OpenAI 兼容', sublabel: 'Chat Completions' },
                  { value: 'openai-responses', label: 'OpenAI Responses', sublabel: '/v1/responses' },
                  { value: 'anthropic', label: 'Anthropic', sublabel: '/v1/messages' },
                ]}
                onChange={next => {
                  setProtocol(next as ModelProtocol);
                  setCatalog(null);
                  setResult(null);
                }}
              />
            </label>
          )}

          <div className="dsh-capacity-grid">
            <div className="dsh-capacity-col">
              <div className="dsh-capacity-head">
                <span>输入</span>
                <small className={windowValue === undefined ? 'invalid' : ''} title={windowLabel}>
                  {windowLabel}
                </small>
              </div>
              <input
                aria-label="上下文窗口"
                value={contextWindow}
                onChange={e => setWindowDraft({ scope, value: e.target.value })}
                placeholder={
                  detectedWindow != null
                    ? `${formatTokenCapacity(detectedWindow)}（自动识别）`
                    : '使用提供商默认值'
                }
                disabled={!!busy}
              />
              <div className="dsh-preset-chips" role="group" aria-label="输入窗口快捷容量">
                {INPUT_CAPACITY_PRESETS.map(preset => {
                  const active = windowValue === preset.tokens;
                  return (
                    <button
                      key={preset.label}
                      type="button"
                      className={'dsh-preset-chip' + (active ? ' active' : '')}
                      disabled={!!busy}
                      onClick={() =>
                        setWindowDraft({ scope, value: active ? '' : preset.label })
                      }
                    >
                      {preset.label}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="dsh-capacity-col">
              <div className="dsh-capacity-head">
                <span>输出</span>
                <small className={maxOutValue === undefined ? 'invalid' : ''}>
                  {maxOutLabel}
                </small>
              </div>
              <input
                aria-label="最大输出"
                value={maxOutputText}
                onChange={e => setMaxOutDraft({ scope, value: e.target.value })}
                placeholder="使用提供商默认值"
                disabled={!!busy}
              />
              <div className="dsh-preset-chips" role="group" aria-label="最大输出快捷容量">
                {OUTPUT_CAPACITY_PRESETS.map(preset => {
                  const active = maxOutValue === preset.tokens;
                  return (
                    <button
                      key={preset.label}
                      type="button"
                      className={'dsh-preset-chip' + (active ? ' active' : '')}
                      disabled={!!busy}
                      onClick={() =>
                        setMaxOutDraft({ scope, value: active ? '' : preset.label })
                      }
                    >
                      {preset.label}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
        </div>

        <details
          className="provider-pricing"
          open={!!initial?.pricing || !!initial?.priceRate || !!initial?.hasBalanceToken}
        >
          <summary>
            <span>
              计费与中转站选项
              <span className="provider-pricing-badge">{pricingSummaryNote}</span>
            </span>
          </summary>
          <div className="pricing-row">
            <label>
              中转倍率
              <input
                inputMode="decimal"
                value={priceRate}
                onChange={e => setPriceRate(e.target.value)}
                placeholder="1.0"
                disabled={!!busy}
              />
            </label>
            <label>
              输入价 (¥/M)
              <input
                inputMode="decimal"
                value={inPrice}
                onChange={e => setInPrice(e.target.value)}
                placeholder={matched ? String(matched.input) : '自动'}
                disabled={!!busy}
              />
            </label>
            <label>
              输出价 (¥/M)
              <input
                inputMode="decimal"
                value={outPrice}
                onChange={e => setOutPrice(e.target.value)}
                placeholder={matched ? String(matched.output) : '自动'}
                disabled={!!busy}
              />
            </label>
            <label>
              缓存命中 (¥/M)
              <input
                inputMode="decimal"
                value={cachePrice}
                onChange={e => setCachePrice(e.target.value)}
                placeholder={matched?.cachedInput != null ? String(matched.cachedInput) : '同输入'}
                disabled={!!busy}
              />
            </label>
          </div>
          <div className="balance-row">
            <label>
              中转站余额令牌{initial?.hasBalanceToken ? '（留空保留）' : '（可选，new-api 类站点）'}
              <input
                type="password"
                value={balanceToken}
                onChange={e => {
                  setBalanceToken(e.target.value);
                  setClearBalanceToken(false);
                }}
                autoComplete="new-password"
                placeholder="无限额度密钥查余额时填写"
                disabled={!!busy}
              />
            </label>
            <label>
              中转用户 ID
              <input
                inputMode="numeric"
                value={balanceUserId}
                onChange={e => setBalanceUserId(e.target.value)}
                placeholder="可选"
                disabled={!!busy}
              />
            </label>
          </div>
          {initial?.hasBalanceToken && (
            <label className="dsh-cap-check" style={{ marginTop: 8 }}>
              <input
                type="checkbox"
                checked={clearBalanceToken}
                onChange={e => {
                  setClearBalanceToken(e.target.checked);
                  if (e.target.checked) setBalanceToken('');
                }}
                disabled={!!busy}
              />
              清除已保存的余额访问令牌
            </label>
          )}
        </details>

        {result && <Notice error={!result.ok}>{result.message}</Notice>}

        <div className="dsh-modal-footer">
          <button
            type="button"
            disabled={!!busy || !model.trim() || !baseUrl.trim()}
            onClick={() => void check('test')}
          >
            {busy === 'test' ? '正在测试…' : '测试连接'}
          </button>
          <div className="dsh-modal-footer-right">
            <button type="button" onClick={onClose}>
              取消
            </button>
            <button className="primary dsh-save-dark" disabled={!!busy}>
              {busy === 'save' ? '保存中…' : '保存'}
            </button>
          </div>
        </div>
      </form>
    </Modal>
  );
}
