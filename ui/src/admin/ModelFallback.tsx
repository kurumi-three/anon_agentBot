import { useEffect, useState } from 'react';
import type { AdminClient, Fallback, Settings } from './api';
import { Notice, ResourceStatus, useResource, useToast } from './common';
import './ModelFallback.css';

const restLabel: Record<string, string> = {
  connect: '连接失败', 'http-429': '限流', 'http-401': '鉴权失败', 'http-403': '无权限',
  'http-402': '余额不足', 'http-404': '模型或接口不存在', 'http-400-account': '余额或模型问题', 'http-422-account': '余额或模型问题',
};

export function restText(category: string, secondsLeft: number): string {
  const reason = restLabel[category] || (category.startsWith('http-5') ? '服务端错误' : category);
  const minutes = Math.ceil(secondsLeft / 60);
  return `${reason}，${secondsLeft < 60 ? secondsLeft + ' 秒' : minutes + ' 分钟'}后再试`;
}

/** 移动列表中的一项；越界时原样返回。 */
export function moved(list: string[], index: number, offset: number): string[] {
  const target = index + offset;
  if (index < 0 || index >= list.length || target < 0 || target >= list.length) return list;
  const next = [...list];
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

export function ModelFallbackSection({ client, settings, onSaved }: { client: AdminClient; settings: Settings; onSaved: () => void }) {
  const resource = useResource<Fallback>(client, '/fallback');
  const data = resource.data;
  const { reload } = resource;
  // Both revisions hash the same settings: when the page's moves on (a provider
  // edited), re-read the list so a save here is not refused as stale.
  const stale = Boolean(data && data.revision !== settings.revision);
  useEffect(() => { if (stale) reload(); }, [stale, settings.revision, reload]);
  const { toast, show } = useToast();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [adding, setAdding] = useState('');
  const name = (id: string) => {
    const p = settings.providers.find(item => item.id === id);
    return p ? `${p.name} / ${p.model}` : `已删除的服务（${id}）`;
  };
  const save = async (enabled: boolean, providers: string[], message: string) => {
    if (!data || busy) return;
    setBusy(true); setFailed(false);
    try { resource.setData(await client.request<Fallback>('/fallback', 'PUT', { revision: data.revision, enabled, providers })); show(message); onSaved(); }
    catch (e) { setFailed(true); show(e instanceof Error ? e.message : '保存失败'); }
    finally { setBusy(false); }
  };
  const lift = async (id: string) => {
    if (busy) return;
    setBusy(true); setFailed(false);
    try { resource.setData(await client.request<Fallback>('/fallback/rests/' + encodeURIComponent(id), 'DELETE')); show('已解除，下一轮对话会重新尝试它。'); }
    catch (e) { setFailed(true); show(e instanceof Error ? e.message : '操作失败'); }
    finally { setBusy(false); }
  };
  const choices = data ? settings.providers.filter(p => p.enabled && p.id !== settings.selectedProviderId && !data.providers.includes(p.id)) : [];
  return <section className="model-fallback" aria-label="备用模型">
    <h2>备用模型</h2>
    <p>默认模型连不上、限流、余额不足或鉴权失败时，本轮还没出字也没执行工具，就按顺序换下一个。请求已发出后超时、内容被拦截、请求本身有误时不换。对话内容会发给名单里的服务；绑定了模型的帮手不换。</p>
    <ResourceStatus {...resource} />
    {!resource.loading && toast && <Notice error={failed}>{toast}</Notice>}
    {data && <>
      <label className="switch"><input type="checkbox" checked={data.enabled} disabled={busy || (!data.enabled && !data.providers.length)} onChange={e => void save(e.target.checked, data.providers, e.target.checked ? '已开启，下一轮对话生效。' : '已关闭。')} />默认模型不可用时换用备用模型</label>
      {data.providers.length ? <ol>{data.providers.map((id, index) => <li key={id}>
        <span className="fallback-name">{name(id)}{data.unusable.includes(id) && <small className="fallback-rest">（已停用或配置不完整，会跳过）</small>}</span>
        <button disabled={busy || index === 0} aria-label={'上移 ' + name(id)} onClick={() => void save(data.enabled, moved(data.providers, index, -1), '顺序已保存。')}>↑</button>
        <button disabled={busy || index === data.providers.length - 1} aria-label={'下移 ' + name(id)} onClick={() => void save(data.enabled, moved(data.providers, index, 1), '顺序已保存。')}>↓</button>
        <button disabled={busy} className="danger" onClick={() => { const next = data.providers.filter(item => item !== id); void save(data.enabled && next.length > 0, next, '已移除。'); }}>移除</button>
      </li>)}</ol> : <p className="muted">还没有备用模型。</p>}
      {data.providers.length < data.limit && <div className="fallback-add">
        <select aria-label="添加备用模型" value={adding} disabled={busy || !choices.length} onChange={e => setAdding(e.target.value)}>
          <option value="">{choices.length ? '选择一个已启用的模型服务' : '没有可添加的模型服务'}</option>
          {choices.map(p => <option key={p.id} value={p.id}>{p.name} / {p.model}</option>)}
        </select>
        <button disabled={busy || !adding} onClick={() => { const next = [...data.providers, adding]; setAdding(''); void save(data.enabled, next, '已添加。'); }}>添加</button>
      </div>}
      {data.rests.length > 0 && <div className="fallback-rests"><strong>暂时跳过</strong><ul>{data.rests.map(rest => <li key={rest.providerId}>
        <span className="fallback-name">{name(rest.providerId)}：{restText(rest.category, rest.secondsLeft)}</span>
        <button disabled={busy} onClick={() => void lift(rest.providerId)}>立即重试</button>
      </li>)}</ul></div>}
    </>}
  </section>;
}
