import { useState } from 'react';
import type { AdminClient } from './api';
import { money, number, Pager, ResourceStatus, useResource } from './common';
import { formatHitRate, sourceLabel } from '../lib/usage';

type Session = { id: string; title: string };
type Counts = { calls: number; promptTokens: number; completionTokens: number; cost: number | null;
  cachedTokens: number; cacheReportedCalls: number; cacheInputTokens: number; cacheMissTokens: number;
  unpricedCalls: number; unpricedTokens: number };
type Ledger = { totals: Counts; members: (Session & Counts)[]; bySource: ({source: string} & Counts)[]; retentionDays: number; modelRoute?: {providerId: string; reason: string} };

function Detail({ client, id }: { client: AdminClient; id: string }) {
  const ledger = useResource<Ledger>(client, '/usage/sessions/' + encodeURIComponent(id));
  const data = ledger.data;
  return <><ResourceStatus {...ledger} />{data && <>
    <p>现存记录累计 {number(data.totals.calls)} 次调用，已计价部分 {money(data.totals.cost)}。
      缺价 {number(data.totals.unpricedCalls)} 次，共 {number(data.totals.unpricedTokens)} Token。
      用量保留 {data.retentionDays} 天。</p>
    {data.modelRoute && <p>最近工作台文本路由　{data.modelRoute.providerId} · {data.modelRoute.reason}</p>}
    <div className="table-wrap"><table><thead><tr><th>会话</th><th>调用</th><th>输入</th><th>缓存命中率</th><th>输出</th><th>已计价费用</th></tr></thead>
      <tbody>{data.members.map(m => <tr key={m.id}><td>{m.title || m.id}</td><td>{number(m.calls)}</td>
        <td>{number(m.promptTokens)}</td><td>{formatHitRate(m)}</td><td>{number(m.completionTokens)}</td><td>{money(m.cost)}</td></tr>)}</tbody>
    </table></div>
    {data.bySource.map(s => <div className="source-row" key={s.source}><span>{sourceLabel(s.source)}</span>
      <span>{number(s.calls)} 次</span><span>{number(s.promptTokens + s.completionTokens)} Token</span><span>{money(s.cost)}</span></div>)}
    <button onClick={ledger.reload}>刷新会话用量</button>
  </>}</>;
}

export function SessionUsage({ client }: { client: AdminClient }) {
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [offset, setOffset] = useState(0);
  const [id, select] = useState('');
  const roots = useResource<{items: Session[]; hasMore: boolean}>(client,
    '/usage/sessions?' + new URLSearchParams({ q: search, offset: String(offset) }));
  const items = roots.data?.items || [];
  return <section className="panel"><h2>会话及子任务累计用量</h2>
    <form className="toolbar" onSubmit={e => { e.preventDefault(); setSearch(query.trim()); setOffset(0); select(''); }}>
      <input aria-label="会话标题或 ID" placeholder="会话标题或 ID" maxLength={200} value={query} onChange={e => setQuery(e.target.value)} />
      <button>查找会话</button></form>
    <ResourceStatus {...roots} />
    {items.length > 0 && <label>根会话 <select value={id} onChange={e => select(e.target.value)}>
      <option value="">请选择</option>{items.map(item => <option key={item.id} value={item.id}>{item.title || item.id}</option>)}
    </select></label>}
    {roots.data && !items.length && <p>没有匹配的会话</p>}
    {(offset > 0 || roots.data?.hasMore) && <Pager label={'第 ' + (1 + offset / 50) + ' 页'} disabled={roots.loading}
      previous={offset ? () => { setOffset(offset - 50); select(''); } : undefined}
      next={roots.data?.hasMore ? () => { setOffset(offset + 50); select(''); } : undefined} />}
    {id && <Detail client={client} id={id} />}
  </section>;
}
