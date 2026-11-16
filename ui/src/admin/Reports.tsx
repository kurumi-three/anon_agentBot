import { useEffect, useState } from 'react';
import type { AdminClient, LogPage, Usage } from './api';
import { UsageGuide } from '../components/UsageGuide';
import { cacheHitRate, formatHitRate, formatPercent, sourceLabel, swapNote } from '../lib/usage';
import { Empty, Pager, ResourceStatus, money, number, useResource } from './common';
export function UsageChart({ usage }: { usage: Usage }) { const max = Math.max(1, ...usage.series.map(d => d.promptTokens + d.completionTokens)); const last = usage.series[usage.series.length - 1]; return <div className="chart" aria-label={usage.days + ' 天 Token 趋势'}><div className="chart-bars">{usage.series.map(day => <div className="chart-column" key={day.day} title={day.day + ': ' + number(day.promptTokens + day.completionTokens) + ' Token'}><i style={{ height: Math.max(2, 100 * (day.promptTokens + day.completionTokens) / max) + '%' }} /></div>)}</div><div className="chart-axis"><span>{usage.series[0]?.day}</span><span>{last?.day}</span></div></div>; }
function cacheHint(usage: Usage): string {
  // 后台汇总的 totals 带 unpricedCalls 等附加字段，字段可选性与 UsageBucket
  // 略有差异，这里只关心缓存相关的三项。
  const rate = cacheHitRate({
    promptTokens: usage.totals.promptTokens,
    cachedTokens: usage.totals.cachedTokens,
    cacheInputTokens: usage.totals.cacheInputTokens,
  } as Parameters<typeof cacheHitRate>[0]);
  if (rate === null) return '历史、技能说明和工具结果也计入';
  return `历史、技能说明和工具结果也计入 · 已报告请求命中 ${formatPercent(rate)}`;
}

function Metrics({ usage }: { usage: Usage }) {
  const t = usage.totals;
  return <div className="metrics">{[
    ['模型调用', number(t.calls), '一次消息可能触发多次调用'],
    // 缓存命中率是提示词排列是否健康的直接体温计：动态段（时间/记忆）
    // 一旦回了 system，消息 0 每轮都变，这里会立刻从 90%+ 掉到 0%。
    ['输入 Token（含缓存）', number(t.promptTokens), cacheHint(usage)],
    ['输出 Token（含推理）', number(t.completionTokens), '推理明细已包含时不另加'],
    [t.unpricedCalls ? '已定价部分估算' : '估算费用', money(t.cost), number(t.unpricedCalls) + ' 次未定价 · ' + usage.currency],
  ].map(([label, value, hint]) => <div className="metric" key={label}><span>{label}</span><strong>{value}</strong><small>{hint}</small></div>)}</div>;
}
export function UsagePage({ client }: { client: AdminClient }) { const [days, setDays] = useState(30); const resource = useResource<Usage>(client, '/usage?days=' + days); const usage = resource.data; return <><div className="panel-heading"><div><h1>模型用量</h1><p className="muted">调用、Token 和费用估算</p></div><div className="tabs">{[7, 30, 90].map(d => <button key={d} className={days === d ? 'active' : ''} onClick={() => setDays(d)}>{d} 天</button>)}<button onClick={resource.reload}>刷新</button></div></div><ResourceStatus {...resource} />{usage && <><Metrics usage={usage} /><UsageGuide totals={usage.totals} /><section className="panel"><h2>每日 Token</h2><UsageChart usage={usage} /></section><section className="panel"><h2>按模型</h2>{usage.byModel.length ? <div className="table-wrap"><table><thead><tr><th>模型 / 服务</th><th>调用</th><th>输入（含缓存）</th><th>缓存命中率</th><th>输出</th><th>费用</th></tr></thead><tbody>{usage.byModel.map(m => <tr key={m.providerId + ':' + m.model}><td><strong>{m.model}</strong><small>{m.providerName}</small>{swapNote(m) && <small style={{ color: 'var(--warning)' }} title={(m.servedAs || []).map(item => item.model + '：' + item.calls + ' 次').join('；')}>⚠ {swapNote(m)}</small>}</td><td>{number(m.calls)}</td><td>{number(m.promptTokens)}</td><td>{formatHitRate(m)}</td><td>{number(m.completionTokens)}</td><td>{money(m.cost)}</td></tr>)}</tbody></table></div> : <Empty />}</section><section className="panel"><h2>按用途</h2>{usage.bySource.length ? usage.bySource.map(s => <div className="source-row" key={s.source}><strong>{sourceLabel(s.source)}</strong><span>{number(s.calls)} 次</span><span>{number(s.promptTokens + s.completionTokens)} Token</span><span>{money(s.cost)}</span></div>) : <Empty />}</section></>}</>; }
export function LogsPage({ client }: { client: AdminClient }) { const [query, setQuery] = useState(''); const [search, setSearch] = useState(''); const [level, setLevel] = useState(''); const [offset, setOffset] = useState(0); const [auto, setAuto] = useState(false); const path = '/logs?' + new URLSearchParams({ q: search, level, offset: String(offset), limit: '100' }); const resource = useResource<LogPage>(client, path); useEffect(() => { if (!auto || offset) return; const timer = window.setInterval(() => { if (!document.hidden) resource.reload(); }, 5000); return () => window.clearInterval(timer); }, [auto, offset, resource.reload]); return <><div className="panel-heading"><div><h1>运行日志</h1><p className="muted">日志已脱敏，只读取最近四个轮转文件</p></div></div><form className="toolbar" onSubmit={e => { e.preventDefault(); setSearch(query); setOffset(0); }}><input value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索日志内容" maxLength={200} /><select value={level} onChange={e => { setLevel(e.target.value); setOffset(0); }}>{['', 'DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'].map(x => <option key={x} value={x}>{x || '全部级别'}</option>)}</select><button type="submit">搜索</button><label className="check"><input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} />每 5 秒刷新</label></form><ResourceStatus {...resource} />{resource.data && <><div className="log-view">{resource.data.items.length ? resource.data.items.map(row => <div className={'log-row level-' + row.level} key={row.id}><span>{row.level}</span><pre>{row.text}</pre></div>) : <Empty>没有匹配的日志</Empty>}</div><Pager label={'共 ' + number(resource.data.total) + ' 条'} disabled={resource.loading} previous={offset ? () => setOffset(Math.max(0, offset - 100)) : undefined} next={offset + 100 < resource.data.total ? () => setOffset(offset + 100) : undefined} />{resource.data.truncated && <p className="muted">较大的日志文件只读取末尾部分。</p>}</>}</>; }
