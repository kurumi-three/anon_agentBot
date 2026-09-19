import { useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { ToolExecution } from '../types';
import { clockTime } from '../lib/derive';
import { emptyToolPage, executionLabel, mergeToolEvent, mergeToolPage } from '../lib/tool-evidence';

export function ToolExecutionCard({ item }: { item: ToolExecution }) {
  const duration = item.duration_ms == null ? '' : item.duration_ms < 1000
    ? `${item.duration_ms} ms` : `${(item.duration_ms / 1000).toFixed(1)} s`;
  return (
    <details className={`tool-execution ${item.status}`} data-execution-id={item.id}>
      <summary>
        <span className="tool-execution-name">{item.tool_name || '工具调用'}</span>
        <span>{executionLabel(item.status)}</span>
        <span className="msg-time">{duration} · {clockTime(item.created_at)}</span>
      </summary>
      <div className="tool-execution-body">
        <p>{item.status === 'interrupted'
          ? '工具可能已产生实际操作，结果尚未确认。请核实后再重试。'
          : item.executed === false ? '没有调用工具处理器。'
          : item.executed === true ? '工具处理器已调用；完成状态不代表任务已通过验收。'
          : '工具调用进行中；取消不代表已回滚操作。'}</p>
        <strong>参数摘要</strong>
        <pre>{JSON.stringify(item.arguments, null, 2)}</pre>
        {item.result_summary && <><strong>结果摘要</strong><pre>{item.result_summary}</pre></>}
        {item.error && <><strong>错误 / 未执行原因</strong><pre>{item.error}</pre></>}
        <p className="tool-execution-id">第 {item.round_number + 1} 轮 · Turn: {item.turn_id || '—'}
          <br />Call: {item.call_id || '—'}<br />记录: {item.id}</p>
      </div>
    </details>
  );
}

// Mounted with a session key: changing tasks discards old requests and local pages.
export function ToolExecutionPanel({ sessionId, bridge }: { sessionId: string; bridge: TaskBridgeClient | null }) {
  const [page, setPage] = useState(() => emptyToolPage(sessionId));
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const [open, setOpen] = useState(false);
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

  return (
    <section className="tool-evidence-panel" aria-label="工具执行记录">
      <button className="tool-evidence-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? '▾' : '▸'} 工具执行记录 · {page.total} 次
        {loading ? ' · 读取中…' : error ? ' · 读取失败' : ''}
      </button>
      {open && <div className="tool-evidence-list">
        <p className="tool-evidence-note">实际工具调用的脱敏、限长摘要，不包含模型内部推理。耗时仅统计工具处理器。</p>
        {error && <p role="alert">{error} <button className="toolbar-btn tiny" disabled={loading}
          onClick={() => initialized.current ? void loadOlder() : setRevision((v) => v + 1)}>重试</button></p>}
        {page.hasMore && <button className="toolbar-btn tiny" disabled={loading} onClick={() => void loadOlder()}>
          {loading ? '读取中…' : '加载更早的执行记录'}</button>}
        {!page.items.length && !loading && !error && <p>暂无执行记录。普通对话或旧版历史不会补造工具步骤。</p>}
        {page.items.map((item) => <ToolExecutionCard key={item.id} item={item} />)}
      </div>}
    </section>
  );
}
