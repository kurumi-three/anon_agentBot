/** Overview uses existing snapshot and on-demand aggregates, without polling. */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { AgentSessionCard, DashboardStats, Snapshot } from '../types';
import type { TaskBridgeClient } from '../bridge';
import { acceptanceRate, axisLabels, formatDuration, formatPercent, seriesValues, sortToolsByFailures, toolFailureRate } from '../lib/stats';
import { sessionKindLabel, sessionStatusLabel, sessionTime, sessionTone, taskIsRunning } from '../lib/derive';
import { LineChart } from './LineChart';
import { SpaceIcon } from './SpaceNav';

type Props = {
  bridge: TaskBridgeClient | null; snapshot: Snapshot;
  sessions: AgentSessionCard[]; attentionCount: number; reviewCount: number;
  onCreate: () => void; onSession: (id: string) => void;
  onAttention: () => void; onReview: () => void; onTasks: () => void; onArchive: () => void;
};
const RANGES = [7, 14, 30] as const;

export function Dashboard({ bridge, snapshot, sessions, attentionCount, reviewCount,
  onCreate, onSession, onAttention, onReview, onTasks, onArchive }: Props) {
  const [days, setDays] = useState<number>(14);
  const [stats, setStats] = useState<DashboardStats | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const generation = useRef(0);
  const load = useCallback(async (range: number) => {
    const request = ++generation.current;
    if (!bridge) { setStats(null); setLoading(false); return; }
    setLoading(true); setError(''); setStats(null);
    try {
      const reply = await bridge.dashboardStats(range);
      if (request !== generation.current) return;
      if (!reply.ok || !reply.stats) throw new Error(reply.reason || '统计加载失败');
      setStats(reply.stats);
    } catch {
      if (request === generation.current) setError('统计暂时无法读取，请重试；会话操作不受影响。');
    } finally {
      if (request === generation.current) setLoading(false);
    }
  }, [bridge]);
  useEffect(() => { void load(days); return () => { ++generation.current; }; }, [days, load]);
  const counts = snapshot.agentSessions.counts;
  const pending = snapshot.tasks.filter(task => !taskIsRunning(task) && task.status !== 'done').length;
  const labels = axisLabels((stats?.series || []).map(bucket => bucket.day));
  const tools = sortToolsByFailures(stats?.tools || []);
  const kpis = [
    { label: '累计会话', value: String(counts.total), hint: `已完成 ${counts.completed}`, icon: 'archive' as const },
    { label: '进行中的会话', value: String(counts.running), hint: '当前执行状态', icon: 'workspace' as const },
    { label: `消息 · ${days} 天`, value: stats ? String(stats.totals.messages) : '—', hint: '所选时间内的记录', icon: 'workspace' as const },
    { label: `工具调用 · ${days} 天`, value: stats ? String(stats.totals.toolCalls) : '—', hint: stats ? `失败 ${stats.totals.toolFailures} 次` : '等待读取统计', icon: 'tasks' as const },
  ];
  return <section className="dashboard" aria-label="空间概览">
    <div className="overview-welcome">
      <div className="overview-greeting"><span className="section-eyebrow">你的桌宠工作空间</span>
        <h2>和 {snapshot.assistant?.name || '桌宠'} 一起，把事情做好。</h2>
        <p>从一句想法开始，到一份可以检查的结果。工作和记录，都在这里。</p>
        <button className="toolbar-btn primary" onClick={onCreate} disabled={!bridge}><SpaceIcon name="plus" size={16} />发起新委托</button>
      </div>
      <div className="overview-inbox" aria-label="待办快捷入口"><h3>接下来可以处理</h3>
        <button disabled={!attentionCount} onClick={onAttention}><SpaceIcon name="alert" size={17} /><span>需要你处理</span><strong>{attentionCount}</strong><SpaceIcon name="arrow" size={15} /></button>
        <button disabled={!reviewCount} onClick={onReview}><SpaceIcon name="check" size={17} /><span>等待验收</span><strong>{reviewCount}</strong><SpaceIcon name="arrow" size={15} /></button>
        <button onClick={onTasks}><SpaceIcon name="tasks" size={17} /><span>待处理委托</span><strong>{pending}</strong><SpaceIcon name="arrow" size={15} /></button>
      </div>
    </div>
    <div className="dashboard-toolbar"><div><h3>工作概况</h3><span className="dashboard-hint">累计状态与所选时间段统计分开展示</span></div>
      <div className="dashboard-toolbar-spacer" /><div className="dashboard-tabs" aria-label="统计时间范围">{RANGES.map(range => <button key={range} type="button"
        className={`dashboard-tab${range === days ? ' active' : ''}`} aria-pressed={range === days} onClick={() => setDays(range)}>{range} 天</button>)}</div>
      <button type="button" className="toolbar-btn tiny" onClick={() => void load(days)} disabled={!bridge || loading}>{loading ? '读取中…' : '刷新'}</button>
    </div>
    {error && <div className="dashboard-error" role="alert">{error}</div>}
    <div className="stat-grid">{kpis.map(item => <article className="stat-card" key={item.label}>
      <div className="stat-card-heading"><span className="stat-card-label">{item.label}</span><span className="stat-card-icon"><SpaceIcon name={item.icon} size={19} /></span></div>
      <div className="stat-card-value">{item.value}</div><div className="stat-card-hint">{item.hint}</div>
    </article>)}</div>
    <div className="dashboard-charts">
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>消息与工具活动</h3><p>最近 {days} 天 · 按逻辑日统计</p></div></div>
        <LineChart series={[
          { label: '消息数', values: seriesValues(stats, 'messages'), color: 'var(--brand)', area: true },
          { label: '工具调用', values: seriesValues(stats, 'toolCalls'), color: 'var(--green)' },
          { label: '工具失败（独立刻度）', values: seriesValues(stats, 'toolFailures'), color: 'var(--red)', ownScale: true },
        ]} labels={labels} height={190} emptyHint={loading ? '读取中…' : error ? '统计暂不可用' : '这段时间还没有记录'} />
      </article>
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>新建会话</h3><p>看工作如何逐日积累</p></div></div>
        <LineChart series={[{ label: '会话数', values: seriesValues(stats, 'sessions'), color: 'var(--brand-accent)', area: true }]}
          labels={labels} height={190} emptyHint={loading ? '读取中…' : error ? '统计暂不可用' : '这段时间还没有会话'} />
      </article>
    </div>
    <div className="overview-bottom">
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>最近工作</h3><p>继续上次的会话，或回看交付</p></div><button className="text-action" onClick={onArchive}>全部档案 <SpaceIcon name="arrow" size={15} /></button></div>
        <div className="recent-work">{sessions.slice(0, 5).map(session => <button key={session.id} className="recent-work-row" onClick={() => onSession(session.id)}>
          <span className="recent-work-icon"><SpaceIcon name="workspace" size={18} /></span><span className="recent-work-copy"><strong>{session.title || session.topic || '未命名会话'}</strong><small>{sessionKindLabel(session.kind)} · {sessionTime(session.updated_at)}</small></span>
          <span className={`state-pill ${sessionTone(session.status)}`}>{sessionStatusLabel(session.status, session.kind)}</span><SpaceIcon name="arrow" size={14} />
        </button>)}{!sessions.length && <div className="chart-empty">还没有工作记录，发起一个新委托吧。</div>}</div>
      </article>
      <article className="dashboard-panel"><div className="panel-heading"><div><h3>执行质量</h3><p>所选 {days} 天内的现存记录</p></div></div>
        <div className="quality-grid"><div><span>工具失败率</span><strong>{formatPercent(toolFailureRate(stats))}</strong></div><div><span>验收通过率</span><strong>{formatPercent(acceptanceRate(stats))}</strong></div></div>
        <h4 className="tool-summary-title">工具调用 · 失败优先</h4>
        <div className="tool-summary">{tools.slice(0, 5).map(tool => <div key={tool.toolName}><span title={tool.toolName}>{tool.toolName}</span><small>{tool.runs} 次 · {tool.failures} 次失败 · {formatDuration(tool.avgDurationMs)}</small></div>)}</div>
        {!tools.length && <div className="chart-empty">{loading ? '读取中…' : '暂无工具统计'}</div>}
        {tools.length > 5 && <details className="tool-summary-more"><summary>查看其余 {tools.length - 5} 个工具</summary><div className="tool-summary">{tools.slice(5).map(tool => <div key={tool.toolName}><span>{tool.toolName}</span><small>{tool.runs} 次 · {tool.failures} 次失败</small></div>)}</div></details>}
      </article>
    </div>
    <p className="dashboard-footnote">{stats ? `更新于 ${stats.generatedAt.slice(11, 19)} · ` : ''}图表按现存历史聚合；清理记录后统计也会变化。未采集的数据不显示为零。</p>
  </section>;
}
