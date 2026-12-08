import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { AgentSessionTurn, CommandJob, ToolExecution, TurnThought, TurnWidget } from '../types';
import { clockTime } from '../lib/derive';
import {
  emptyToolPage,
  executionLabel,
  interleaveTurnSteps,
  mergeToolEvent,
  mergeToolPage,
  siteBadgeGlyph,
  siteBadgeHue,
  thoughtSummaryLine,
  toolActivityLabel,
  toolActivitySubject,
  turnProcessOverview,
  type ToolActivityGroup,
  type WebFetchSummary,
  type WebSearchHit,
} from '../lib/tool-evidence';
import { WidgetCard } from './SandboxWidget';
import { TurnDiagnostics } from './TurnDiagnostics';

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
  // The steps of one turn, placed right under the user message that started it.
  render: (turnId: string) => ReactNode;
  // Inline visual widgets created during the turn, placed right below the assistant's reply.
  renderWidgets?: (turnId: string) => ReactNode;
  // Paging and read errors, shown once at the top of the conversation.
  header: ReactNode;
  // Whether this turn already has a step line taking over progress display.
  // ChatView hides its own LiveProgress for such turns so two timers never tick at once.
  hasSteps?: (turnId: string) => boolean;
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

function formatSeconds(seconds: number): string {
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m${String(seconds % 60).padStart(2, '0')}s`;
}

/** 折叠行上的读秒：运行中按 started_at 实时走，完成后用 elapsed() 的结果。 */
function useRunningSeconds(running: boolean, startedAt?: string): string {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);
  if (!running || !startedAt) return '';
  const start = new Date(startedAt).getTime();
  if (!Number.isFinite(start)) return '';
  return formatSeconds(Math.max(0, Math.floor((now - start) / 1000)));
}

function turnLabel(status: string): string {
  return status === 'completed' ? '已完成' : status === 'running' ? '处理中' : status === 'paused' || status === 'pausing' ? '已暂停'
    : status === 'interrupted' ? '已中断' : status === 'failed' ? '未完成' : status === 'cancelled' ? '已停止' : '已记录';
}

function GlobeIcon() {
  return (
    <svg className="process-inline-icon" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9.5" />
      <path d="M2.6 12h18.8M12 2.5c2.6 2.6 4 6 4 9.5s-1.4 6.9-4 9.5c-2.6-2.6-4-6-4-9.5s1.4-6.9 4-9.5Z" />
    </svg>
  );
}

function ThinkIcon() {
  return (
    <svg className="process-inline-icon" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M9.5 2A4.5 4.5 0 0 0 5 6.5c0 .6.1 1.2.3 1.7A4.5 4.5 0 0 0 4 16.2c.6.5 1.3.9 2.1 1.1A4 4 0 0 0 10 21h1V2h-1.5Z" />
      <path d="M14.5 2A4.5 4.5 0 0 1 19 6.5c0 .6-.1 1.2-.3 1.7a4.5 4.5 0 0 1 1.3 8c-.6.5-1.3.9-2.1 1.1A4 4 0 0 1 14 21h-1V2h1.5Z" />
    </svg>
  );
}

export function ReasoningStep({ thought }: { thought: TurnThought }) {
  const streaming = Boolean(thought.streaming);
  const [open, setOpen] = useState(streaming);
  const userToggled = useRef(false);
  const bodyRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (streaming && !userToggled.current) setOpen(true);
  }, [streaming]);

  useEffect(() => {
    const el = bodyRef.current;
    if (streaming && open && el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [thought.content, streaming, open]);

  const summary = thoughtSummaryLine(thought.content, streaming);
  return (
    <details
      className={`process-thought${streaming ? ' streaming' : ''}`}
      open={open}
      onToggle={event => {
        userToggled.current = true;
        setOpen(event.currentTarget.open);
      }}
    >
      <summary>
        <ThinkIcon />
        <strong>{streaming ? '正在深度思考' : '深度思考'}</strong>
        {!open && summary && <span className="process-thought-summary">{summary}</span>}
      </summary>
      {open && (
        <div ref={bodyRef} className="process-thought-body">
          {thought.content}
        </div>
      )}
    </details>
  );
}

export function WebSearchStepCard({ item, hits }: { item: ToolExecution; hits: WebSearchHit[] }) {
  const active = ['running', 'pending', 'waiting'].includes(item.status);
  const failed = ['failed', 'interrupted'].includes(item.status);
  const [open, setOpen] = useState(hits.length > 0);
  const query = toolActivitySubject(item);

  return (
    <details
      className={`process-step process-web-step${failed ? ' has-error' : ''}`}
      open={open}
      onToggle={event => setOpen(event.currentTarget.open)}
    >
      <summary>
        <GlobeIcon />
        <strong>{toolActivityLabel(item.tool_name)}</strong>
        <span className="process-step-subject" title={query}>{query}</span>
        <span>{active ? '搜索中…' : failed ? executionLabel(item.status) : hits.length ? `${hits.length} 条来源` : '已完成'}</span>
      </summary>
      {open && (
        <div className="process-web-body">
          {hits.length > 0 ? (
            <div className="web-search-card" role="list">
              {hits.map(hit => {
                const hue = siteBadgeHue(hit.host);
                return (
                  <a
                    key={`${hit.index}-${hit.url}`}
                    role="listitem"
                    className="web-search-hit"
                    href={hit.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    referrerPolicy="no-referrer"
                    title={hit.snippet || hit.url}
                  >
                    <span
                      className="web-site-badge"
                      style={{
                        backgroundColor: `hsla(${hue}, 70%, 52%, 0.16)`,
                        color: `hsl(${hue}, 68%, 42%)`,
                      }}
                      aria-hidden="true"
                    >
                      {siteBadgeGlyph(hit.title, hit.host)}
                    </span>
                    <span className="web-hit-title">{hit.title}</span>
                    <span className="web-hit-host">{hit.host}</span>
                  </a>
                );
              })}
            </div>
          ) : (
            <ToolExecutionCard item={item} />
          )}
        </div>
      )}
    </details>
  );
}

function WebFetchStepCard({ item, fetch }: { item: ToolExecution; fetch: WebFetchSummary }) {
  const active = ['running', 'pending', 'waiting'].includes(item.status);
  const failed = ['failed', 'interrupted'].includes(item.status);
  const [open, setOpen] = useState(false);
  const label = fetch.host || toolActivitySubject(item);

  return (
    <details
      className={`process-step process-web-step${failed ? ' has-error' : ''}`}
      open={open}
      onToggle={event => setOpen(event.currentTarget.open)}
    >
      <summary>
        <GlobeIcon />
        <strong>阅读网页</strong>
        <span className="process-step-subject" title={fetch.url || label}>{label}</span>
        <span>{active ? '读取中…' : executionLabel(item.status)}</span>
      </summary>
      {open && (
        <div className="process-web-body">
          {fetch.url && (
            <div className="web-fetch-card">
              <a href={fetch.url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" className="web-fetch-link">
                {fetch.url}
              </a>
              {fetch.excerpt && <p className="web-fetch-excerpt">{fetch.excerpt}</p>}
            </div>
          )}
          {!fetch.url && <ToolExecutionCard item={item} />}
        </div>
      )}
    </details>
  );
}

// One turn's header line under the message it answers, like "aono · 已完成 32s ›";
// opening it shows that turn's interleaved thoughts and tool steps.
export function TurnProcess({ turn, items, thoughts = [], assistantName, running, commandOutput, bridge, sessionId }: {
  bridge?: TaskBridgeClient | null;
  sessionId?: string;
  turn?: AgentSessionTurn;
  items: ToolExecution[];
  thoughts?: TurnThought[];
  assistantName: string;
  running: boolean;
  commandOutput?: string;
}) {
  const status = running ? 'running' : turn?.status || '';
  const attention = ['failed', 'timeout', 'interrupted'].includes(status)
    || items.some(item => ['failed', 'interrupted'].includes(item.status));
  // 默认折叠成一行实时状态（ProcessPreview 已能显示「正在读取天气数据」这类当前动作），
  // 用户想看细节再点开。三条规则：
  //   1. 运行中不自动展开——展开后步骤流会把回复挤出视野；
  //   2. 失败/超时/中断自动展开——那正是用户需要立刻看到原因的时刻，
  //      首次挂载就已经是失败态的轮次同样适用（打开旧会话时直接看到原因）；
  //   3. 用户手动点过就尊重他的选择，回答结束后不再强行合上。
  const [open, setOpen] = useState(() => attention && !running);
  const userToggled = useRef(false);
  const wasRunning = useRef(running);
  useEffect(() => {
    if (running) {
      wasRunning.current = true;
      // 新一轮开始：除非用户明确点开过，否则回到折叠的单行状态。
      if (!userToggled.current) setOpen(false);
      return;
    }
    if (attention) {
      wasRunning.current = false;
      // 无论 turn.status 是否晚于 sessionStatus 一帧到达，只要进入失败/中断/超时态且用户未手动干预就自动展开。
      if (!userToggled.current) setOpen(true);
      return;
    }
    if (wasRunning.current && turn?.status === 'completed') {
      wasRunning.current = false;
      if (!userToggled.current) setOpen(false);
    }
  }, [running, turn?.status, attention]);

  const hasThoughts = thoughts.some(item => Boolean(item.content.trim()));
  const time = elapsed(turn);
  const runningTime = useRunningSeconds(running, turn?.started_at);
  const shownTime = time || runningTime;
  const diagnosticsPill = bridge?.turnDiagnostics && sessionId && turn ? (
    <TurnDiagnostics bridge={bridge} sessionId={sessionId} turnId={turn.id} running={running} label={time || '耗时'} />
  ) : null;
  if (!items.length && !hasThoughts) {
    if (status !== 'cancelled' && status !== 'interrupted' && status !== 'failed') return null;
    return (
      <div className={`turn-process empty ${status}`}>
        <span className="process-state-dot" />
        <span className="turn-process-name">{assistantName}</span>
        <span>{turnLabel(status)}</span>
        <span className="turn-process-overview">未执行工具操作</span>
        {diagnosticsPill}
      </div>
    );
  }
  const overview = turnProcessOverview(items, thoughts);
  const timeline = open ? interleaveTurnSteps(items, thoughts) : [];

  return <details className={`turn-process ${status}`} open={open} onToggle={event => {
    setOpen(event.currentTarget.open);
  }}>
    <summary onClick={() => { userToggled.current = true; }}>
      <span className={'process-state-dot ' + (running ? 'active' : '')} />
      <span className="turn-process-name">{assistantName}</span>
      <span>{turnLabel(status)}{shownTime ? ` ${shownTime}` : ''}</span>
      {/* 折叠且运行中只留实时动作：overview 是静态计数，和 ProcessPreview 并排会互相抢注意力。 */}
      {!open && running
        ? <ProcessPreview items={items} thoughts={thoughts} running={running} />
        : overview && <span className="turn-process-overview">{overview}</span>}
      {diagnosticsPill}
    </summary>
    {open && <div className="process-steps">
      {commandOutput && <LiveCommandOutput text={commandOutput} />}
      {timeline.map(step => {
        if (step.kind === 'thought') return <ReasoningStep key={step.id} thought={step.thought} />;
        if (step.kind === 'web-search') return <WebSearchStepCard key={step.id} item={step.item} hits={step.hits} />;
        if (step.kind === 'web-fetch') return <WebFetchStepCard key={step.id} item={step.item} fetch={step.fetch} />;
        return <ActivityGroup key={step.id} group={step.group} />;
      })}
    </div>}
  </details>;
}

const jobLabels: Record<string, string> = {
  running: '运行中', completed: '已完成', cancelled: '已停止', interrupted: '已中断', timeout: '已超时', failed: '失败',
};

function BackgroundJob({ job, onStop }: { job: CommandJob; onStop: () => Promise<boolean> }) {
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState('');
  async function stop() {
    setStopping(true);
    setError('');
    try {
      if (!await onStop()) throw new Error();
    } catch {
      setStopping(false);
      setError('未能确认停止，请查看最新状态。');
    }
  }
  return <details className="tool-execution" data-job-id={job.id}>
    <summary>后台命令 {job.id.slice(-8)} · {jobLabels[job.status] || job.status}</summary>
    <div className="tool-execution-body">
      {job.output && <pre>{job.output}</pre>}
      {job.status === 'running' && <button className="toolbar-btn tiny" disabled={stopping}
        onClick={() => void stop()}>{stopping ? '正在停止…' : '停止作业'}</button>}
      {error && job.status === 'running' && <p role="alert">{error}</p>}
    </div>
  </details>;
}

function LiveCommandOutput({ text }: { text: string }) {
  const output = useRef<HTMLPreElement>(null);
  const followTail = useRef(true);
  useEffect(() => {
    const element = output.current;
    if (element && followTail.current) element.scrollTop = element.scrollHeight;
  }, [text]);
  return <div className="tool-execution-body"><strong>命令实时输出</strong>
    <pre ref={output} onScroll={({ currentTarget: element }) => {
      followTail.current = element.scrollHeight - element.scrollTop - element.clientHeight <= 8;
    }}>{text}</pre>
  </div>;
}

// Loads the session's tool records once (with paging and live updates) and
// hands each turn its own steps. Mounted with a session key: no stale
// requests or pages cross conversations.
export function useTurnRecords({ sessionId, bridge, sessionStatus = '', turns = [], assistantName }: {
  sessionId: string;
  bridge: TaskBridgeClient | null;
  sessionStatus?: string;
  turns?: AgentSessionTurn[];
  assistantName: string;
}): TurnRecords {
  const [page, setPage] = useState(() => emptyToolPage(sessionId));
  const [jobs, setJobs] = useState<CommandJob[]>([]);
  const [thoughts, setThoughts] = useState<TurnThought[]>([]);
  const [liveThoughts, setLiveThoughts] = useState<Record<string, TurnThought>>({});
  const [widgets, setWidgets] = useState<TurnWidget[]>([]);
  const [preview, setPreview] = useState<{ executionId: string; text: string } | null>(null);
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
    const updatedJobs = new Set<string>();
    const unsubscribe = bridge.subscribeAgentEvents((event) => {
      if (event.type === 'bridge.resync') {
        setPreview(null);
        setLiveThoughts({});
        setRevision(value => value + 1);
        return;
      }
      if (event.payload.sessionId !== sessionId) return;
      if (event.type === 'agent.job.updated') {
        const job = event.payload.job as CommandJob | undefined;
        if (job?.id) updatedJobs.add(job.id);
        if (job?.id) setJobs(current => {
          if (job.status === 'running' && current.some(item => item.id === job.id && item.status !== 'running')) return current;
          return [job, ...current.filter(item => item.id !== job.id)].slice(0, 50);
        });
        return;
      }
      if (event.type === 'agent.runtime.reasoning') {
        const turnId = typeof event.payload.turnId === 'string' ? event.payload.turnId : '';
        const round = typeof event.payload.round === 'number' ? event.payload.round : 0;
        const text = typeof event.payload.text === 'string' ? event.payload.text : '';
        const reset = Boolean(event.payload.reset);
        if (!turnId) return;
        const key = `${turnId}:${round}`;
        setLiveThoughts(current => {
          if (reset) {
            if (!(key in current)) return current;
            const next = { ...current };
            delete next[key];
            return next;
          }
          if (!text) return current;
          const prev = current[key];
          return {
            ...current,
            [key]: {
              turn_id: turnId,
              session_id: sessionId,
              round_number: round,
              content: (prev?.content || '') + text,
              streaming: true,
            },
          };
        });
        return;
      }
      if (event.type === 'agent.thought.updated') {
        const thought = event.payload.thought as TurnThought | undefined;
        if (!thought?.turn_id) return;
        const key = `${thought.turn_id}:${thought.round_number}`;
        setThoughts(current => {
          const rest = current.filter(item => !(item.turn_id === thought.turn_id && item.round_number === thought.round_number));
          return [...rest, thought];
        });
        setLiveThoughts(current => {
          if (!(key in current)) return current;
          const next = { ...current };
          delete next[key];
          return next;
        });
        return;
      }
      if (event.type === 'agent.widget.updated') {
        const widget = event.payload.widget as TurnWidget | undefined;
        if (!widget?.id) return;
        setWidgets(current => [...current.filter(item => item.id !== widget.id), widget]);
        return;
      }
      if (event.type === 'agent.tool.output') {
        const { executionId, text } = event.payload;
        if (typeof executionId === 'string' && typeof text === 'string') setPreview({ executionId, text });
        return;
      }
      if (event.type !== 'agent.tool.updated') return;
      const item = event.payload.execution as ToolExecution | undefined;
      if (item?.id) setPage((current) => mergeToolEvent(current, item));
    });
    void bridge.toolExecutions(sessionId).then((result) => {
      if (disposed) return;
      if (!result || result.sessionId !== sessionId) throw new Error('unavailable');
      setPage((current) => mergeToolPage(current, result));
      setJobs(current => {
        const byId = new Map(current.map(job => [job.id, job]));
        for (const job of result.jobs || []) {
          if (!updatedJobs.has(job.id)) byId.set(job.id, job);
        }
        return [...byId.values()].slice(0, 50);
      });
      if (Array.isArray(result.thoughts)) {
        setThoughts(current => {
          const byKey = new Map(current.map(t => [`${t.turn_id}:${t.round_number}`, t]));
          for (const item of result.thoughts || []) byKey.set(`${item.turn_id}:${item.round_number}`, item);
          return [...byKey.values()];
        });
      }
      if (Array.isArray(result.widgets)) {
        setWidgets(current => {
          const byId = new Map(current.map(w => [w.id, w]));
          for (const item of result.widgets || []) byId.set(item.id, item);
          return [...byId.values()];
        });
      }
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
  const thoughtsByTurn = new Map<string, TurnThought[]>();
  const mergedThoughts = new Map<string, TurnThought>();
  for (const item of thoughts) {
    mergedThoughts.set(`${item.turn_id}:${item.round_number}`, item);
  }
  const turnRunning = (turnId: string) => sessionStatus === 'running' && turnId === (turns.length ? turns[turns.length - 1].id : '');
  for (const [key, item] of Object.entries(liveThoughts)) {
    if (!mergedThoughts.has(key) && turnRunning(item.turn_id)) {
      mergedThoughts.set(key, item);
    }
  }
  for (const item of mergedThoughts.values()) {
    thoughtsByTurn.set(item.turn_id, [...(thoughtsByTurn.get(item.turn_id) || []), item]);
  }

  const widgetsByTurn = new Map<string, TurnWidget[]>();
  for (const widget of widgets) {
    widgetsByTurn.set(widget.turn_id, [...(widgetsByTurn.get(widget.turn_id) || []), widget]);
  }

  const turnById = new Map(turns.map(turn => [turn.id, turn]));
  const latestTurnId = turns.length ? turns[turns.length - 1].id : '';

  const renderWidgets = (turnId: string) => {
    const list = widgetsByTurn.get(turnId);
    if (!list?.length) return null;
    return <div className="turn-widgets">{list.map(widget => <WidgetCard key={widget.id} widget={widget} />)}</div>;
  };

  const render = (turnId: string) => {
    const items = byTurn.get(turnId) || [];
    const turnThoughts = (thoughtsByTurn.get(turnId) || []).sort((a, b) => a.round_number - b.round_number);
    const commandOutput = preview && items.some(item => item.id === preview.executionId && item.status === 'running')
      ? preview.text : undefined;
    return <div key={turnId}><TurnProcess turn={turnById.get(turnId)} bridge={bridge} sessionId={sessionId}
      items={items} thoughts={turnThoughts} assistantName={assistantName} commandOutput={commandOutput}
      running={sessionStatus === 'running' && turnId === latestTurnId} />
      {jobs.filter(job => job.turnId === turnId).map(job => <BackgroundJob key={job.id} job={job}
        onStop={() => bridge?.stopCommandJob(sessionId, job.id) ?? Promise.resolve(false)} />)}
    </div>;
  };
  const header = (error || page.hasMore) ? <div className="turn-records-status">
    {error && <p role="alert">{error} <button className="toolbar-btn tiny" disabled={loading}
      onClick={() => initialized.current ? void loadOlder() : setRevision(v => v + 1)}>重试读取</button></p>}
    {page.hasMore && <button className="toolbar-btn tiny" disabled={loading} onClick={() => void loadOlder()}>
      {loading ? '读取中…' : '加载更早的处理记录'}</button>}
  </div> : null;
  const hasSteps = (turnId: string) => {
    const items = byTurn.get(turnId) || [];
    const turnThoughts = thoughtsByTurn.get(turnId) || [];
    return items.length > 0 || turnThoughts.some(item => Boolean(item.content.trim()));
  };
  return { render, renderWidgets, header, hasSteps };
}

// Owns one session's records and hands them to the chat. Mount it with the
// session id as key so a new conversation never shows the previous one's steps.
export function WithTurnRecords({ children, ...args }: Parameters<typeof useTurnRecords>[0] & {
  children: (records: TurnRecords) => ReactNode;
}) {
  return <>{children(useTurnRecords(args))}</>;
}

function ProcessPreview({ items, thoughts, running }: { items: ToolExecution[]; thoughts: TurnThought[]; running: boolean }) {
  const streamingThought = [...thoughts].reverse().find(item => item.streaming);
  if (streamingThought) {
    const line = thoughtSummaryLine(streamingThought.content, true);
    return <span className="process-preview" aria-live="polite">
      <span>正在深度思考</span>
      {line && <span title={line}>{line}</span>}
    </span>;
  }
  const latest = [...items].reverse().find(item => ['pending', 'waiting', 'running'].includes(item.status))
    || items[items.length - 1];
  if (!latest) return null;
  return <span className="process-preview" aria-live="polite">
    <span>{executionLabel(latest.status)} · {toolActivityLabel(latest.tool_name)}</span>
    <span title={toolActivitySubject(latest)}>{toolActivitySubject(latest)}</span>
    {running && !['pending', 'waiting', 'running'].includes(latest.status) && <span>继续处理中…</span>}
  </span>;
}

function ActivityGroup({ group }: { group: ToolActivityGroup }) {
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState(20);
  const failed = group.items.some(item => ['failed', 'interrupted'].includes(item.status));
  const active = group.items.some(item => ['running', 'pending', 'waiting'].includes(item.status));
  const last = group.items[group.items.length - 1];
  return <details className={'process-step' + (failed ? ' has-error' : '')} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><span className={'process-step-dot ' + (active ? 'active' : failed ? 'failed' : 'done')} />
      <strong>{group.label}</strong><span>{group.items.length} 次</span>
      <span className="process-step-subject" title={toolActivitySubject(last)}>{toolActivitySubject(last)}</span>
      <span>{failed ? '含未完成操作' : active ? '进行中' : '已记录'}</span>
    </summary>
    {open && <div className="process-step-calls">
      {group.items.slice(0, limit).map(item => <ToolExecutionCard key={item.id} item={item} />)}
      {limit < group.items.length && <button className="toolbar-btn tiny" onClick={() => setLimit(value => value + 20)}>再显示 {Math.min(20, group.items.length - limit)} 步</button>}
    </div>}
  </details>;
}
