import { useEffect, useRef, useState, type ReactNode } from 'react';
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

export type TurnRecords = {
  // The steps of one turn, keyed by turn id; empty when that turn ran no tools.
  render: (turnId: string) => ReactNode;
  // Paging and read errors, shown once at the top of the conversation.
  header: ReactNode;
};

// Only for a finished reply: a stopped or interrupted turn's end time is when
// it was settled (possibly at the next start-up), not how long it worked.
function elapsed(turn?: AgentSessionTurn): string {
  if (turn?.status !== 'completed' || !turn.started_at || !turn.completed_at) return '';
  const ms = new Date(turn.completed_at).getTime() - new Date(turn.started_at).getTime();
  if (!Number.isFinite(ms) || ms < 0) return '';
  const seconds = Math.round(ms / 1000);
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, '0')}s`;
}

function turnLabel(status: string): string {
  return status === 'completed' ? '已完成' : status === 'running' ? '处理中' : status === 'paused' || status === 'pausing' ? '已暂停'
    : status === 'interrupted' ? '已中断' : status === 'failed' ? '未完成' : status === 'cancelled' ? '已停止' : '已记录';
}

// One turn's header line under the message it answers, like "aono · 已完成 32s ›";
// opening it shows that turn's steps. A stopped turn that never ran a tool
// says so, so a message is never left without any outcome.
export function TurnProcess({ turn, items, assistantName, running }: {
  turn?: AgentSessionTurn; items: ToolExecution[]; assistantName: string; running: boolean;
}) {
  const status = running ? 'running' : turn?.status || '';
  const [open, setOpen] = useState(running);
  useEffect(() => { if (running) setOpen(true); }, [running]);
  if (!items.length) {
    if (status !== 'cancelled' && status !== 'interrupted') return null;
    return <div className="turn-process empty"><span className="turn-process-name">{assistantName}</span>
      <span>{turnLabel(status)}</span><span>没有执行任何操作</span></div>;
  }
  const time = elapsed(turn);
  return <details className={`turn-process ${status}`} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <span className={'process-state-dot ' + (running ? 'active' : '')} />
      <span className="turn-process-name">{assistantName}</span>
      <span>{turnLabel(status)}{time ? ` ${time}` : ''}</span>
      <span className="turn-process-overview">{toolActivitySummary(items) || `${items.length} 步`}</span>
      {!open && <ProcessPreview items={items} running={running} />}
    </summary>
    {open && <div className="process-steps">{groupToolActivities(items).map(group => <ActivityGroup key={group.id} group={group} />)}</div>}
  </details>;
}

// Loads the session's tool records once (with paging and live updates) and
// hands each turn its own steps. Mounted with a session key: no stale
// requests or pages cross conversations.
export function useTurnRecords({ sessionId, bridge, sessionStatus = '', turns = [], assistantName }: {
  sessionId: string; bridge: TaskBridgeClient | null; sessionStatus?: string; turns?: AgentSessionTurn[];
  assistantName: string;
}): TurnRecords {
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

  const byTurn = new Map<string, ToolExecution[]>();
  for (const item of page.items) {
    const key = item.turn_id || '';
    byTurn.set(key, [...(byTurn.get(key) || []), item]);
  }
  const turnById = new Map(turns.map(turn => [turn.id, turn]));
  const latestTurnId = turns.length ? turns[turns.length - 1].id : '';
  const render = (turnId: string) => <TurnProcess key={`turn-process-${turnId}`} turn={turnById.get(turnId)}
    items={byTurn.get(turnId) || []} assistantName={assistantName}
    running={sessionStatus === 'running' && turnId === latestTurnId} />;
  const header = (error || page.hasMore) ? <div className="turn-records-status">
    {error && <p role="alert">{error} <button className="toolbar-btn tiny" disabled={loading}
      onClick={() => initialized.current ? void loadOlder() : setRevision(v => v + 1)}>重试读取</button></p>}
    {page.hasMore && <button className="toolbar-btn tiny" disabled={loading} onClick={() => void loadOlder()}>
      {loading ? '读取中…' : '加载更早的处理记录'}</button>}
  </div> : null;
  return { render, header };
}

// Owns one session's records and hands them to the chat. Mount it with the
// session id as key so a new conversation never shows the previous one's steps.
export function WithTurnRecords({ children, ...args }: Parameters<typeof useTurnRecords>[0] & {
  children: (records: TurnRecords) => ReactNode;
}) {
  return <>{children(useTurnRecords(args))}</>;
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
