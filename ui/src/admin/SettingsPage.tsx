import { useState } from 'react';
import type { AdminClient, ModelProtocol, Provider, ProviderPricing, Settings, ThinkingMode } from './api';
import { Modal, Notice, ResourceStatus, useResource, useToast } from './common';
import { Icon } from './icons';
import { ModelFallbackSection } from './ModelFallback';
import './ProviderPricing.css';

const protocolLabel = (protocol?: ModelProtocol) => ({ openai: 'OpenAI 兼容', 'openai-responses': 'OpenAI Responses', anthropic: 'Anthropic Messages' }[protocol || 'openai']);

export function SettingsPage({ client }: { client: AdminClient }) {
  const resource = useResource<Settings>(client, '/settings');
  const settings = resource.data;
  const { toast, show } = useToast();
  const [editing, setEditing] = useState<Provider | 'new' | null>(null);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const selected = settings?.providers.find(provider => provider.id === settings.selectedProviderId);
  const selectProvider = async (id: string) => {
    if (!settings || saving || resource.loading || id === settings.selectedProviderId) return;
    setSaving(true); setFailed(false);
    try {
      const saved = await client.request<Settings>('/settings', 'PUT', { revision: settings.revision, selectedProviderId: id, autoMemoryEnabled: settings.autoMemoryEnabled, conversationHabitsEnabled: settings.conversationHabitsEnabled });
      resource.setData(saved); show('已保存，下一次聊天调用使用新模型。');
    } catch (e) { setFailed(true); show(e instanceof Error ? e.message : '保存失败'); }
    finally { setSaving(false); }
  };
  return <>
    <div className="panel-heading"><div><h1>模型配置</h1><p className="muted">连接你喜欢的模型，为桌宠选择合适的思考方式。</p></div><button disabled={saving} onClick={resource.reload}><Icon name="refresh" size={15} />刷新</button></div>
    <div className="settings-feedback"><ResourceStatus {...resource} />{!resource.loading && !resource.error && toast && <Notice error={failed}>{toast}</Notice>}</div>
    {settings && <>
      <section className="default-model" aria-label="默认聊天模型"><span className="model-mark"><Icon name="models" size={23} /></span><div className="default-model-copy"><h2><label htmlFor="default-provider">默认聊天模型</label></h2><p>{selected ? selected.model + (selected.enabled ? ' · 用于日常对话与任务' : ' · 此服务已停用，请重新选择') : '选择一个已启用的模型服务，开始与你的桌宠对话。'}</p></div><div className="default-model-select"><select id="default-provider" disabled={saving || !settings} value={settings.selectedProviderId} onChange={e => void selectProvider(e.target.value)}><option value="">未选择</option>{settings.providers.filter(p => p.enabled || p.id === settings.selectedProviderId).map(p => <option key={p.id} value={p.id} disabled={!p.enabled}>{p.name}{p.enabled ? '' : '（已停用）'}</option>)}</select></div></section>
      <ModelFallbackSection client={client} settings={settings} onSaved={resource.reload} />
      <section aria-label="模型服务"><div className="settings-section-heading"><h2>模型服务<span className="count-badge">{settings.providers.length}</span></h2><button className="primary" disabled={saving} onClick={() => setEditing('new')}><Icon name="plus" size={16} />添加模型服务</button></div>
        {settings.providers.length ? <div className="provider-list">{settings.providers.map(provider => <article className="model-provider" key={provider.id}>
          <div className="model-provider-head"><span className="provider-avatar" aria-hidden="true">{provider.name.slice(0, 1).toUpperCase()}</span><div className="provider-title"><h3>{provider.name}{provider.id === settings.selectedProviderId && <span className="provider-default">默认</span>}</h3><small>{protocolLabel(provider.protocol)}{provider.supportsImages ? ' · 支持图片' : ''}</small></div><span className={'provider-status' + (provider.enabled ? ' enabled' : '')}>{provider.enabled ? '已启用' : '已停用'}</span></div>
          <dl className="provider-detail"><div><dt>模型</dt><dd><code>{provider.model}</code></dd></div><div><dt>服务地址</dt><dd>{provider.baseUrl}</dd></div></dl>
          <div className="provider-card-footer"><span className="provider-credential"><Icon name="key" size={14} />{provider.hasCredential ? '已配置密钥' : '未配置密钥'}</span><div className="row-actions"><button disabled={saving} onClick={() => setEditing(provider)}>编辑 / 测试</button><button disabled={saving} className="danger" aria-label={'删除 ' + provider.name} onClick={async () => {
            if (!window.confirm('删除模型服务“' + provider.name + '”？')) return;
            setSaving(true); setFailed(false);
            try { await client.request('/providers/' + encodeURIComponent(provider.id), 'DELETE', { revision: settings.revision }); show('模型服务已删除'); resource.reload(); }
            catch (e) { setFailed(true); show(e instanceof Error ? e.message : '删除失败'); }
            finally { setSaving(false); }
          }}>删除</button></div></div>
        </article>)}</div> : <div className="provider-empty"><span className="model-mark"><Icon name="server" size={24} /></span><h3>连接第一个模型服务</h3><p>支持 OpenAI 兼容、Responses 和 Anthropic 协议。</p><button disabled={saving} onClick={() => setEditing('new')}><Icon name="plus" size={15} />添加模型服务</button></div>}
      </section>
      <p className="settings-note"><Icon name="key" size={15} /><span>API Key 保存后不会回显。模型设置在下一次调用时生效。</span></p>
    </>}
    {editing && settings && <ProviderEditor client={client} settings={settings} initial={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={() => { setFailed(false); setEditing(null); resource.reload(); show('模型服务已保存，下一次调用生效。'); }} />}
  </>;
}

type Check = { ok: boolean; message: string; models?: string[]; contextWindows?: Record<string, number | null> };

function providerModelScope(baseUrl: string, protocol: ModelProtocol, model: string) {
  const url = baseUrl.trim().replace(/\/+$/, '');
  return JSON.stringify([url.endsWith('/v1') ? url : `${url}/v1`, protocol, model.trim()]);
}
/** The typed context window: null when blank, undefined when invalid (decision 0016). */
export function contextWindowValue(text: string): number | null | undefined {
  const value = text.trim().replace(/[,，_\s]/g, '');
  if (!value) return null;
  if (!/^\d+$/.test(value)) return undefined;
  const parsed = Number(value);
  return parsed >= 1000 && parsed <= 10_000_000 ? parsed : undefined;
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

function ProviderEditor({ client, settings, initial, onClose, onSaved }:{ client: AdminClient; settings: Settings; initial: Provider | null; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(initial?.name || '');
  const [baseUrl, setBaseUrl] = useState(initial?.baseUrl || 'https://api.openai.com');
  const [model, setModel] = useState(initial?.model || '');
  const [protocol, setProtocol] = useState<ModelProtocol>(initial?.protocol ?? 'openai');
  const [thinkingMode, setThinkingMode] = useState<ThinkingMode>(initial?.thinkingMode ?? 'default');
  const supportsThinking = protocol === 'openai' && /(^|\/)deepseek-(v4|flash)/i.test(model.trim());
  const temperature = initial?.temperature ?? 0.7;
  const [enabled, setEnabled] = useState(initial?.enabled ?? true);
  const [supportsImages, setSupportsImages] = useState(initial?.supportsImages ?? false);
  const scope = providerModelScope(baseUrl, protocol, model);
  const sameModel = initial && scope === providerModelScope(initial.baseUrl, initial.protocol ?? 'openai', initial.model);
  const [windowDraft, setWindowDraft] = useState<{ scope: string; value: string } | null>(null);
  const contextWindow = windowDraft?.scope === scope ? windowDraft.value : sameModel ? String(initial?.contextWindow ?? '') : '';
  const windowValue = contextWindowValue(contextWindow);
  const [priceRate, setPriceRate] = useState(initial?.priceRate ? String(initial.priceRate) : '');
  const rateValue = priceRateValue(priceRate);
  const [inPrice, setInPrice] = useState(initial?.pricing ? String(initial.pricing.input) : '');
  const [outPrice, setOutPrice] = useState(initial?.pricing ? String(initial.pricing.output) : '');
  const [cachePrice, setCachePrice] = useState(initial?.pricing?.cachedInput != null && initial.pricing.cachedInput !== initial.pricing.input ? String(initial.pricing.cachedInput) : '');
  const typedPricing = pricingValue(inPrice, outPrice, cachePrice);
  const [balanceToken, setBalanceToken] = useState('');
  const [clearBalanceToken, setClearBalanceToken] = useState(false);
  const [balanceUserId, setBalanceUserId] = useState(initial?.balanceUserId || '');
  const [credential, setCredential] = useState('');
  const [catalog, setCatalog] = useState<Check | null>(null);
  const models = catalog?.models ?? [];
  const listedWindow = catalog?.contextWindows?.[model.trim()];
  const catalogWindow = models.includes(model.trim()) ? (typeof listedWindow === 'number' ? listedWindow : null) : undefined;
  const detectedWindow = catalogWindow === undefined
    ? (sameModel && !credential ? initial?.detectedContextWindow : null) : catalogWindow;
  const windowLabel = windowValue === undefined ? '填写的窗口值无效。' : windowValue !== null
    ? `手动填写：${windowValue.toLocaleString()} token。` : detectedWindow != null
      ? `自动识别：${detectedWindow.toLocaleString()} token。` : '上下文窗口未知。';
  const [result, setResult] = useState<Check | null>(null);
  const [busy, setBusy] = useState('');
  const check = async (operation: 'test' | 'models') => {
    if (busy) return;
    setBusy(operation); setResult(null);
    if (operation === 'models') setCatalog(null);
    try {
      const value = await client.request<Check>('/providers/check', 'POST', { operation, id: initial?.id || '', revision: settings.revision, baseUrl, model, protocol, thinkingMode: supportsThinking ? thinkingMode : 'default', temperature, credential: credential || null });
      if (value.ok && operation === 'models' && value.models) setCatalog(value);
      setResult(value);
    } catch (e) { setResult({ ok: false, message: e instanceof Error ? e.message : '检查失败' }); }
    finally { setBusy(''); }
  };
  return <Modal title={initial ? '编辑模型服务' : '添加模型服务'} onClose={onClose}>
    <form className="form-stack" onSubmit={async e => {
      e.preventDefault(); if (busy) return;
      if (windowValue === undefined) { setResult({ ok: false, message: '上下文窗口须为 1000 到 10000000 之间的整数，或留空。' }); return; }
      if (rateValue === undefined) { setResult({ ok: false, message: '标价倍率须为 0.001 到 100 之间的数字，或留空。' }); return; }
      if (typedPricing === undefined) { setResult({ ok: false, message: '自填单价须同时填写输入和输出（元 / 百万 token），或全部留空。' }); return; }
      if (!/^\d*$/.test(balanceUserId.trim())) { setResult({ ok: false, message: '用户 ID 只能是数字，或留空。' }); return; }
      setBusy('save'); setResult(null);
      try { await client.request('/providers', 'PUT', { revision: settings.revision, id: initial?.id || '', name, baseUrl, model, protocol, thinkingMode: supportsThinking ? thinkingMode : 'default', temperature, enabled, supportsImages, contextWindow: windowValue,
        ...(catalogWindow === undefined ? {} : { detectedContextWindow: catalogWindow }),
        priceRate: rateValue, pricing: typedPricing, balanceToken: balanceToken.trim() ? balanceToken.trim() : clearBalanceToken ? '' : null, balanceUserId: balanceUserId.trim(), credential: credential || null }); onSaved(); }
      catch (error) { setResult({ ok: false, message: error instanceof Error ? error.message : '保存失败' }); }
      finally { setBusy(''); }
    }}>
      <label>名称<input value={name} onChange={e => setName(e.target.value)} required disabled={!!busy} /></label>
      <label>模型协议<select value={protocol} onChange={e => { setProtocol(e.target.value as ModelProtocol); setCatalog(null); setResult(null); }} disabled={!!busy}>
        <option value="openai">OpenAI 兼容（Chat Completions）</option>
        <option value="openai-responses">OpenAI Responses</option>
        <option value="anthropic">Anthropic（Messages）</option>
      </select></label>
      <p className="muted">按服务商文档选择协议，并核对对应的 Base URL；不同协议可能需要不同地址。</p>
      <label>服务地址（Base URL）<input value={baseUrl} onChange={e => { setBaseUrl(e.target.value); setCatalog(null); setResult(null); }} required disabled={!!busy} /></label>
      <label>API Key（留空保留原密钥）<input type="password" value={credential} onChange={e => { setCredential(e.target.value); setCatalog(null); setResult(null); }} autoComplete="new-password" disabled={!!busy} /></label>
      <button type="button" disabled={!!busy || !baseUrl.trim()} onClick={() => void check('models')}>{busy === 'models' ? '正在读取…' : '读取模型列表'}</button>
      {!!models.length && <label>从列表选择<select value={models.includes(model) ? model : ''} onChange={e => { if (e.target.value) { setModel(e.target.value); setResult(null); } }} disabled={!!busy}><option value="">选择模型，或在下方手动填写</option>{models.map(id => <option key={id} value={id}>{id}</option>)}</select></label>}
      <label>模型名称<input value={model} onChange={e => { setModel(e.target.value); setResult(null); }} required disabled={!!busy} /></label>
      {supportsThinking && <><label>思考模式<select value={thinkingMode} onChange={e => { setThinkingMode(e.target.value as ThinkingMode); setResult(null); }} disabled={!!busy}>
        <option value="default">服务商默认</option><option value="disabled">快速回复（关闭深度思考）</option><option value="enabled">深度思考</option>
      </select></label><p className="muted">日常聊天建议快速回复；复杂推理可开启深度思考，等待时间通常更长。需要服务商支持此模型的思考模式切换。</p></>}
      <label className="switch"><input type="checkbox" checked={supportsImages} onChange={e => setSupportsImages(e.target.checked)} disabled={!!busy} />支持图片</label>
      <p className="muted">按服务商提供的模型能力设置。勾选后，作为主模型时直接处理图片，不切换到备用视觉模型；连接测试只验证文字请求。</p>
      <label>上下文窗口（token，可手动覆盖）<input inputMode="numeric" value={contextWindow} onChange={e => setWindowDraft({ scope, value: e.target.value })} placeholder={detectedWindow != null ? String(detectedWindow) : '可留空'} disabled={!!busy} /></label>
      <p className="muted">{windowLabel} 用于请求预算和桌宠长对话的自动压缩。留空时采用模型列表中可识别的窗口。</p>
      <label>标价倍率（可留空）<input inputMode="decimal" value={priceRate} onChange={e => setPriceRate(e.target.value)} placeholder="1" disabled={!!busy} /></label>
      <p className="muted">用量页按模型原厂公布的价格（每天从 models.dev 更新）估算花费。中转站按倍率收费时填它的倍率，例如 0.5；官方服务留空。</p>
      <details className="provider-pricing" open={!!initial?.pricing}><summary>自己填写单价</summary>
        <p className="muted">元 / 百万 token。填了就不用原厂标价，也不再乘倍率；缓存命中留空按输入价算。</p>
        <div className="pricing-row">
          <label>输入<input inputMode="decimal" value={inPrice} onChange={e => setInPrice(e.target.value)} disabled={!!busy} /></label>
          <label>输出<input inputMode="decimal" value={outPrice} onChange={e => setOutPrice(e.target.value)} disabled={!!busy} /></label>
          <label>缓存命中<input inputMode="decimal" value={cachePrice} onChange={e => setCachePrice(e.target.value)} disabled={!!busy} /></label>
        </div>
      </details>
      <details className="provider-pricing" open={!!initial?.hasBalanceToken}><summary>余额查询（中转站，可选）</summary>
        <p className="muted">官方服务和多数中转站用上面的 API Key 就能查余额。中转站的密钥设成「不限额度」时，按密钥查不到账户还剩多少，需要填这个站的访问令牌和用户 ID（new-api 类站点在「个人设置」里生成令牌、看到用户 ID）。只用于查余额，加密保存。</p>
        <div className="pricing-row balance-row">
          <label>访问令牌{initial?.hasBalanceToken ? '（留空保留）' : ''}<input type="password" value={balanceToken} onChange={e => { setBalanceToken(e.target.value); setClearBalanceToken(false); }} autoComplete="new-password" disabled={!!busy} /></label>
          <label>用户 ID<input inputMode="numeric" value={balanceUserId} onChange={e => setBalanceUserId(e.target.value)} disabled={!!busy} /></label>
        </div>
        {initial?.hasBalanceToken && <label className="switch"><input type="checkbox" checked={clearBalanceToken} onChange={e => { setClearBalanceToken(e.target.checked); if (e.target.checked) setBalanceToken(''); }} disabled={!!busy} />删除已保存的访问令牌</label>}
      </details>
      <label className="switch"><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} disabled={!!busy} />启用</label>
      <p className="muted">测试使用当前表单，不会保存配置。连接测试最多等待 60 秒，会发送一条固定短消息，可能产生少量费用；不会发送聊天记录。</p>
      {result && <Notice error={!result.ok}>{result.message}</Notice>}
      <div className="form-actions"><button type="button" onClick={onClose}>取消</button><button type="button" disabled={!!busy || !model.trim() || !baseUrl.trim()} onClick={() => void check('test')}>{busy === 'test' ? '正在测试…' : '测试连接'}</button><button className="primary" disabled={!!busy}>{busy === 'save' ? '正在保存…' : '保存'}</button></div>
    </form>
  </Modal>;
}
