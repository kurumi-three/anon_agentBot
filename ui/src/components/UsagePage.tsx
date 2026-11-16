/** 用量统计：token 消耗与按单价估算的花费。按需拉取，不轮询。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { UsageStats } from '../types';
import type { TaskBridgeClient } from '../bridge';
import { axisLabels } from '../lib/stats';
import {
  cacheHitRate,
  compactTokens,
  costNote,
  formatCost,
  formatHitRate,
  formatTokens,
  swapNote,
  sourceLabel,
  usageSeriesValues,
} from '../lib/usage';
import { LineChart } from './LineChart';
import { SpaceIcon } from './SpaceNav';
import { UsageGuide } from './UsageGuide';

type Props = { bridge: TaskBridgeClient | null; onOpenSettings: () => void };
const RANGES = [7, 14, 30] as const;

export function UsagePage({ bridge, onOpenSettings }: Props) {
  const [days, setDays] = useState<number>(14);
  const [stats, setStats] = useState<UsageStats | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);

  const load = useCallback(async (range: number) => {
    const request = ++generation.current;
    if (!bridge) { setStats(null); setLoading(false); return; }
    setLoading(true); setError(''); setStats(null);
    try {
      const reply = await bridge.usageStats(range);
      if (request !== generation.current) return;
      if (!reply.ok || !reply.stats) throw new Error(reply.reason || '用量加载失败');
      setStats(reply.stats);
    } catch {
      if (request === generation.current) setError('用量暂时无法读取，请重试；模型调用不受影响。');
    } finally {
      if (request === generation.current) setLoading(false);
    }
  }, [bridge]);
  useEffect(() => { void load(days); return () => { ++generation.current; }; }, [days, load]);

  const currency = stats?.currency || 'CNY';
  const totals = stats?.totals;
  const labels = axisLabels((stats?.series || []).map((bucket) => bucket.day));
  const cacheRate = cacheHitRate(totals);
  const sourceTotal = (stats?.bySource || []).reduce(
    (sum, row) => sum + row.promptTokens + row.completionTokens, 0,
  );
  const note = costNote(stats, currency);
  const empty = Boolean(stats && !stats.firstRecordAt);
  const kpis = [
    { label: `花费 · ${days} 天`, value: formatCost(totals?.cost, currency), hint: '按模型单价估算，未定价的不计入', icon: 'tasks' as const },
    { label: `输入 · ${days} 天`, value: formatTokens(totals?.promptTokens), hint: stats ? `其中缓存命中 ${formatTokens(totals?.cachedTokens)}` : '等待读取用量', icon: 'workspace' as const },
    { label: `输出 · ${days} 天`, value: formatTokens(totals?.completionTokens), hint: stats ? `其中推理 ${formatTokens(totals?.reasoningTokens)}` : '等待读取用量', icon: 'archive' as const },
    { label: '模型调用', value: stats ? String(totals?.calls || 0) : '—', hint: cacheRate === null ? '尚无已报告缓存的输入' : `已报告请求命中率 ${formatHitRate(totals)}`, icon: 'dashboard' as const },
  ];

  return <section className="dashboard usage-page" aria-label="用量统计">
    <div className="dashboard-toolbar"><div><h3>模型用量</h3>
      <span className="dashboard-hint">每次模型调用一行记录；花费按「设置 → 模型」里填的单价估算</span></div>
      <div className="dashboard-toolbar-spacer" />
      <div className="dashboard-tabs" aria-label="统计时间范围">{RANGES.map(range => <button key={range} type="button"
        className={`dashboard-tab${range === days ? ' active' : ''}`} aria-pressed={range === days} onClick={() => setDays(range)}>{range} 天</button>)}</div>
      <button type="button" className="toolbar-btn tiny" onClick={() => void load(days)} disabled={!bridge || loading}>{loading ? '读取中…' : '刷新'}</button>
    </div>
    {error && <div className="dashboard-error" role="alert">{error}</div>}
    {empty && <div className="usage-empty">
      <div><strong>还没有用量记录。</strong>
        <p>从这次更新开始，桌宠聊天、QQ、空间委托以及日记、记忆提炼等后台调用都会记在这里。
        想看到花费，先在「设置 → 模型」里给用到的模型填上单价（元/百万 token）。</p></div>
      <button className="toolbar-btn" onClick={onOpenSettings}><SpaceIcon name="settings" size={16} />打开模型设置</button>
    </div>}
    <div className="stat-grid">{kpis.map(item => <article className="stat-card" key={item.label}>
      <div className="stat-card-heading"><span className="stat-card-label">{item.label}</span><span className="stat-card-icon"><SpaceIcon name={item.icon} size={19} /></span></div>
      <div className="stat-card-value">{item.value}</div><div className="stat-card-hint">{item.hint}</div>
    </article>)}</div>
    {totals && <UsageGuide totals={totals} />}
    <div className="dashboard-charts">
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>Token 用量</h3><p>最近 {days} 天 · 按逻辑日统计</p></div></div>
        <LineChart series={[
          { label: '输入', values: usageSeriesValues(stats, 'promptTokens'), color: 'var(--brand)', area: true },
          { label: '输出', values: usageSeriesValues(stats, 'completionTokens'), color: 'var(--green)' },
          { label: '其中缓存命中', values: usageSeriesValues(stats, 'cachedTokens'), color: 'var(--brand-accent)' },
        ]} labels={labels} height={190} formatTick={compactTokens}
          emptyHint={loading ? '读取中…' : error ? '用量暂不可用' : '这段时间还没有调用'} />
      </article>
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>每日花费</h3><p>按当前单价估算，改价会影响历史</p></div></div>
        <LineChart series={[{ label: `花费（${currency === 'USD' ? '$' : '¥'}）`, values: usageSeriesValues(stats, 'cost'), color: 'var(--red)', area: true }]}
          labels={labels} height={190} emptyHint={loading ? '读取中…' : '还没有可计价的花费'} />
      </article>
    </div>
    <div className="overview-bottom">
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>按模型</h3><p>token 量降序</p></div></div>
        <div className="usage-table">{stats?.byModel.map(row => <div key={`${row.providerId}-${row.model}`} className="usage-row">
          <span className="usage-row-name" title={`${row.providerName || row.providerId} · ${row.model}`}>
            <strong>{row.model || '未命名模型'}</strong><small>{row.providerName || '未指定服务'} · {row.calls} 次</small></span>
          <span className="usage-row-metrics">
            <small>输入 {formatTokens(row.promptTokens)}</small>
            <small>输出 {formatTokens(row.completionTokens)}</small>
            <small>缓存命中率 {formatHitRate(row)}</small>
            {swapNote(row) && <small className="usage-row-swap" title={(row.servedAs || []).map(item => `${item.model}：${item.calls} 次`).join('；')}>⚠ {swapNote(row)}</small>}
          </span>
          <span className={`usage-row-cost${row.priced ? '' : ' unpriced'}`}>{formatCost(row.cost, currency)}</span>
        </div>)}{!stats?.byModel.length && <div className="chart-empty">{loading ? '读取中…' : '暂无模型用量'}</div>}</div>
      </article>
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>按来源</h3><p>谁在花你的 token</p></div></div>
        <div className="usage-sources">{stats?.bySource.map(row => {
          const tokens = row.promptTokens + row.completionTokens;
          const share = sourceTotal > 0 ? tokens / sourceTotal : 0;
          return <div key={row.source} className="usage-source">
            <div className="usage-source-head"><span>{sourceLabel(row.source)}</span>
              <small>{row.calls} 次 · {formatTokens(tokens)} · {formatCost(row.cost, currency)}</small></div>
            <div className="usage-bar"><i style={{ width: `${Math.max(2, Math.round(share * 100))}%` }} /></div>
          </div>;
        })}{!stats?.bySource.length && <div className="chart-empty">{loading ? '读取中…' : '暂无来源数据'}</div>}</div>
      </article>
    </div>
    <p className="dashboard-footnote">{note ? `${note} ` : ''}{stats ? `更新于 ${stats.generatedAt.slice(11, 19)} · ` : ''}
      记录保留约一年；花费按当前单价重算，因此改价后历史金额也会变。</p>
  </section>;
}
