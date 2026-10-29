import { useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { AgentSessionTurn, ToolExecution } from '../types';
import { clockTime } from '../lib/derive';
import { emptyToolPage, executionLabel, groupToolActivities, toolActivityLabel, toolActivitySubject, toolActivitySummary, mergeToolEvent, mergeToolPage, type ToolActivityGroup } from '../lib/tool-evidence';

export function ToolExecutionCard({ item }: { item: ToolExecution }) {
  const duration = item.duration_ms == null ? '' : item.duration_ms < 1000
    ? `${item.duration_ms} ms` : `${(item.duration_ms / 1000).toFixed(1)} s`;
  return (
    <details className={`tool-execution ${item.status}`} data-execution-id={item.id}>
      <summary>
        <span className="tool-execution-name">{toolActivityLabel(item.tool_name)}</span><span className="tool-execution-subject" title={toolActivitySubject(item)}>{toolActivitySubject(item)}</span>
        <span>{executionLabel(item.status)}</span>
        <span className="msg-time">{duration} · {clockTime(item.created_at)}</span>
      </summary>
      <div className="tool-execution-body">
        {item.status === 'interrupted' && <p>可能已产生实际操作，结果尚未确认。请核实后再重试。</p>}
        {item.executed === false && <p>此操作未执行。</p>}
        <strong>参数摘要</strong>
        <pre>{JSON.stringify(item.arguments, null, 2)}</pre>
        {item.result_summary && <><strong>结果摘要</strong><pre>{item.result_summary}</pre></>}
        {item.error && <><strong>错误 / 未执行原因</strong><pre>{item.error}</pre></>}
        <details className="tool-execution-meta"><summary>运行信息</summary><p className="tool-execution-id">第 {item.round_number + 1} 轮 · Turn: {item.turn_id || '—'}
          <br />Call: {item.call_id || '—'}<br />记录: {item.id}</p></details>
      </div>
    </details>
  );
}

// Mounted with a session key: no stale requests or pages cross conversations.
export function ToolExecutionPanel({ sessionId, bridge, sessionStatus = '', turns = [] }: {
  sessionId: string; bridge: TaskBridgeClient | null; sessionStatus?: string; turns?: AgentSessionTurn[];
}) {
  const [page, setPage] = useState(() => emptyToolPage(sessionId));
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const alive = useRef(false);
  const busy = useRef(false);
  const initialized = useRef(false);

  useEffect(() => {
    if (!bridge) return;
    let disposed = false;
    alive.current = true;
    busy.current = true;
    setLoading(true);
    const unsubscribe = bridge.subscribeAgentEvents((event) => {
      if (event.type !== 'agent.tool.updated' || event.payload.sessionId !== sessionId) return;
      const item = event.payload.execution as ToolExecution | undefined;
      if (item?.id) setPage((current) => mergeToolEvent(current, item));
    });
    void bridge.toolExecutions(sessionId).then((result) => {
      if (disposed) return;
      if (!result || result.sessionId !== sessionId) throw new Error('unavailable');
      setPage((current) => mergeToolPage(current, result));
      initialized.current = true;
      setError('');
    }).catch(() => {
      if (!disposed) setError('执行记录读取失败，请重试。');
    }).finally(() => {
      if (!disposed) { setLoading(false); busy.current = false; }
    });
    return () => { disposed = true; alive.current = false; unsubscribe(); };
  }, [bridge, sessionId, revision]);

  const loadOlder = async () => {
    if (!bridge || busy.current) return;
    busy.current = true;
    setLoading(true);
    try {
      const result = await bridge.toolExecutions(sessionId, page.nextBefore);
      if (!alive.current) return;
      if (!result || result.sessionId !== sessionId) throw new Error('unavailable');
      setPage((current) => mergeToolPage(current, result, true));
      setError('');
    } catch {
      if (alive.current) setError('较早记录读取失败，请重试。');
    } finally {
      if (alive.current) { busy.current = false; setLoading(false); }
    }
  };

  if (!page.total && !page.items.length && !error) return null;

  return (
    <details className="tool-evidence-panel processing-panel">
      <summary className="tool-evidence-toggle">
        <span className={'process-state-dot ' + (sessionStatus === 'running' ? 'active' : '')} />
        <span className="process-title">处理过程</span>
        <span>{sessionStatus === 'running' ? '处理中' : sessionStatus === 'paused' ? '已暂停' : sessionStatus === 'interrupted' ? '等待继续' : sessionStatus === 'failed' ? '本轮中断' : '处理完成'}</span>
        {error && <span role="alert">记录读取失败</span>}
        <span className="process-overview">{page.hasMore ? '最近记录：' : ''}{toolActivitySummary(page.items)} · 共 {page.total} 步</span>
        <ProcessPreview items={page.items} running={sessionStatus === 'running'} />
      </summary>
      <div className="tool-evidence-list">
        <p className="tool-evidence-note">读取、检索和工具结果按实际执行顺序展示。{page.hasMore ? '更早的步骤可按需加载。' : ''}</p>
        {error && <p role="alert">{error} <button className="toolbar-btn tiny" disabled={loading}
          onClick={() => initialized.current ? void loadOlder() : setRevision(v => v + 1)}>重试读取</button></p>}
        {page.hasMore && <button className="toolbar-btn tiny" disabled={loading} onClick={() => void loadOlder()}>
          {loading ? '读取中…' : '加载更早的步骤'}</button>}
        <ToolExecutionTimeline items={page.items} turns={turns} sessionStatus={sessionStatus} />
      </div>
    </details>
  );
}

function ProcessPreview({items, running}: {items: ToolExecution[]; running: boolean}) {
  const latest = [...items].reverse().find(item => ['pending','waiting','running'].includes(item.status))
    || items[items.length - 1];
  if (!latest) return null;
  return <span className="process-preview" aria-live="polite">
    <span>{executionLabel(latest.status)} · {toolActivityLabel(latest.tool_name)}</span>
    <span title={toolActivitySubject(latest)}>{toolActivitySubject(latest)}</span>
    {running && !['pending','waiting','running'].includes(latest.status) && <span>继续处理中…</span>}
  </span>;
}

function ActivityGroup({group}: {group: ToolActivityGroup}) {
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState(20);
  const failed = group.items.some(item => ['failed','interrupted'].includes(item.status));
  const active = group.items.some(item => ['running','pending','waiting'].includes(item.status));
  const last = group.items[group.items.length - 1];
  return <details className={'process-step' + (failed ? ' has-error' : '')} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><span className={'process-step-dot ' + (active ? 'active' : failed ? 'failed' : 'done')} />
      <strong>{group.label}</strong><span>{group.items.length} 次</span>
      <span className="process-step-subject" title={toolActivitySubject(last)}>{toolActivitySubject(last)}</span>
      <span>{failed ? '含未完成操作' : active ? '进行中' : '已记录'}</span>
    </summary>
    {open && <div className="process-step-calls">
      {group.items.slice(0,limit).map(item => <ToolExecutionCard key={item.id} item={item} />)}
      {limit < group.items.length && <button className="toolbar-btn tiny" onClick={() => setLimit(value => value + 20)}>再显示 {Math.min(20,group.items.length-limit)} 步</button>}
    </div>}
  </details>;
}

function ProcessTurn({items, turn, latest, index, sessionStatus}: {
  items: ToolExecution[]; turn?: AgentSessionTurn; latest: boolean; index: number; sessionStatus: string;
}) {
  const [open, setOpen] = useState(latest);
  useEffect(() => setOpen(latest), [latest]);
  const status = latest ? sessionStatus : turn?.status || '';
  const label = status === 'completed' ? '已完成' : status === 'running' ? '进行中'
    : status === 'interrupted' ? '已保留进度' : status === 'failed' ? '已中断' : status === 'cancelled' ? '已停止' : '历史记录';
  return <details className="process-turn" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><strong>{turn ? (turn.retry_of_turn_id ? '继续处理' : '处理记录') + ' · 第 ' + (index+1) + ' 次尝试' : '处理记录'}</strong>
      <span>{label}</span><span>{items.length} 步</span></summary>
    {open && <div className="process-steps">{groupToolActivities(items).map(group => <ActivityGroup key={group.id} group={group} />)}</div>}
  </details>;
}

export function ToolExecutionTimeline({items, turns = [], sessionStatus}: {
  items: ToolExecution[]; turns?: AgentSessionTurn[]; sessionStatus: string;
}) {
  const byTurn = new Map<string, ToolExecution[]>();
  for (const item of [...items].sort((a,b) => a.sequence-b.sequence)) {
    const group = byTurn.get(item.turn_id || '') || [];
    group.push(item); byTurn.set(item.turn_id || '', group);
  }
  const entries = [...byTurn.entries()];
  return <div className="process-timeline">{entries.map(([id, rows], index) => {
    const turnIndex = turns.findIndex(turn => turn.id === id);
    return <ProcessTurn key={id} items={rows} turn={turns[turnIndex]} index={turnIndex >= 0 ? turnIndex : index}
      latest={turns.length && turnIndex >= 0 ? turnIndex === turns.length-1 : index === entries.length-1} sessionStatus={sessionStatus} />;
  })}</div>;
}
