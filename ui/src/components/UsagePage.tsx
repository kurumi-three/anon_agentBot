/** 用量统计：token 消耗与按原厂标价估算的花费。按需拉取，不轮询。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { BalanceCard, UsageStats } from '../types';
import type { TaskBridgeClient } from '../bridge';
import { axisLabels } from '../lib/stats';
import {
  costNote,
  formatCost,
  formatHitRate,
  formatTokens,
  priceTitle,
  servedNote,
  servedTitle,
  swapNote,
  sourceLabel,
  usageSeriesValues,
} from '../lib/usage';
import { BalanceCards } from './BalanceCards';
import { LineChart } from './LineChart';
import { SpaceIcon } from './SpaceNav';
import { UsageGuide } from './UsageGuide';
import { USAGE_RANGES, UsageBars, UsageKpis } from './UsageOverview';

type Props = { bridge: TaskBridgeClient | null; onOpenSettings: () => void };

export function UsagePage({ bridge, onOpenSettings }: Props) {
  const [days, setDays] = useState<number>(30);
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

  // 余额和用量分开取：余额要问各家服务商，慢且可能失败，不能拖住用量。
  const [balances, setBalances] = useState<BalanceCard[] | null>(null);
  const [balanceLoading, setBalanceLoading] = useState(false);
  const balanceRequest = useRef(0);
  const loadBalances = useCallback(async (refresh: boolean) => {
    const request = ++balanceRequest.current;
    if (!bridge) return;
    setBalanceLoading(true);
    const reply = await bridge.providerBalances(refresh);
    if (request !== balanceRequest.current) return;
    if (reply.ok) setBalances(reply.cards);
    setBalanceLoading(false);
  }, [bridge]);
  useEffect(() => { void loadBalances(false); return () => { ++balanceRequest.current; }; }, [loadBalances]);

  const currency = stats?.currency || 'CNY';
  const totals = stats?.totals;
  // 按小时的桶键是 YYYY-MM-DDTHH，轴上只写钟点
  const labels = stats?.bucket === 'hour'
    ? axisLabels((stats.series || []).map((bucket) => bucket.day)).map(item => ({ ...item, label: `${Number(item.label.slice(6, 8))} 时` }))
    : axisLabels((stats?.series || []).map((bucket) => bucket.day));
  const sourceTotal = (stats?.bySource || []).reduce(
    (sum, row) => sum + row.promptTokens + row.completionTokens, 0,
  );
  const note = costNote(stats, currency);
  const empty = Boolean(stats && !stats.firstRecordAt);

  return <section className="dashboard usage-page" aria-label="用量统计">
    <div className="dashboard-toolbar">
      <div className="dashboard-tabs" aria-label="统计时间范围">{USAGE_RANGES.map(range => <button key={range.days} type="button"
        className={`dashboard-tab${range.days === days ? ' active' : ''}`} aria-pressed={range.days === days} onClick={() => setDays(range.days)}>{range.label}</button>)}</div>
      <div className="dashboard-toolbar-spacer" />
      {totals && totals.calls > 0 && <span className="usage-total-cost" title={priceTitle(stats)}>{totals.cost == null
        ? '找不到这些模型的标价'
        : <><b>≈{formatCost(totals.cost, currency)}</b> 标价</>}</span>}
      <button type="button" className="toolbar-btn tiny" onClick={() => { void load(days); void loadBalances(true); }} disabled={!bridge || loading}>{loading ? '读取中…' : '刷新'}</button>
    </div>
    {error && <div className="dashboard-error" role="alert">{error}</div>}
    <BalanceCards cards={balances} loading={balanceLoading} />
    {empty && <div className="usage-empty">
      <div><strong>还没有用量记录。</strong>
        <p>从这次更新开始，桌宠聊天、QQ、空间委托以及日记、记忆提炼等后台调用都会记在这里。
        花费按模型原厂公布的价格估算；走中转站的可以在「设置 → 模型」里填它的倍率。</p></div>
      <button className="toolbar-btn" onClick={onOpenSettings}><SpaceIcon name="settings" size={16} />打开模型设置</button>
    </div>}
    <UsageKpis totals={totals} loading={loading} />
    <UsageBars series={stats?.series || []} loading={loading} bucket={stats?.bucket} />
    {totals?.cost != null && totals.cost > 0 && <article className="dashboard-panel">
      <div className="panel-heading"><div><h3>每日花费</h3><p>按原厂标价估算，以服务商账单为准</p></div></div>
      <LineChart series={[{ label: `花费（${currency === 'USD' ? '$' : '¥'}）`, values: usageSeriesValues(stats, 'cost'), color: 'var(--red)', area: true }]}
        labels={labels} height={150} emptyHint={loading ? '读取中…' : '还没有可计价的花费'} />
    </article>}
    {totals && <details className="usage-guide-fold"><summary>这些数字怎么算？</summary><UsageGuide totals={totals} /></details>}
    <div className="overview-bottom">
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>按模型</h3><p>token 量降序</p></div></div>
        <div className="usage-table">{stats?.byModel.map(row => <div key={`${row.providerId}-${row.model}`} className="usage-row">
          <span className="usage-row-name" title={`${row.providerName || row.providerId} · ${row.model}`}>
            <strong>{row.model || '未命名模型'}</strong><small>{row.providerName || '未指定服务'} · {row.calls} 次</small></span>
          <span className="usage-row-metrics">
            <small>输入 {formatTokens(row.promptTokens)}</small>
            <small>输出 {formatTokens(row.completionTokens)}</small>
            <small>缓存命中率 {formatHitRate(row)}</small>
            {servedNote(row) && <small className="usage-row-served" title={servedTitle(row)}>{servedNote(row)}</small>}
            {swapNote(row) &&<small className="usage-row-swap" title={(row.servedAs || []).map(item => `${item.model}：${item.calls} 次`).join('；')}>⚠ {swapNote(row)}</small>}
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
      记录保留约一年；花费按当前价格重算，价格或倍率变了历史金额也会变。</p>
  </section>;
}
