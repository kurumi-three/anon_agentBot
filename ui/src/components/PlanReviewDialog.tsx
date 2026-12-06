import { useEffect, useRef, useState } from 'react';
import type { ApprovedPlan, Task } from '../types';
import { MessageContent } from './MessageContent';

export const planStatusLabel = (status: string) => ({
  pending: '待生成计划', generating: '正在生成计划', review: '待审核计划',
  cancelled: '规划已取消', interrupted: '规划已中断', stale: '计划已过期',
  error: '需要重试', launching: '已批准，启动待核实', executing: '已交给执行入口',
}[status] || '计划状态异常');

export function ApprovedPlanPanel({ plan }: { plan?: ApprovedPlan }) {
  if (!plan) return null;
  return <details className="task-contract-panel approved-plan">
    <summary>执行前批准的计划 · 第 {plan.revision} 版</summary>
    <div className="task-contract-body"><div className="plan-content"><MessageContent text={plan.content} /></div>
      <small>批准时间：{plan.approvedAt}。计划批准不替代工具授权。</small></div>
  </details>;
}

export function PlanReviewDialog(props: {
  task: Task; busy: boolean; error: string; onClose: () => void;
  onAction: (action: 'generate' | 'approve' | 'cancel', feedback: string) => void;
}) {
  const { task, busy, error, onClose, onAction } = props;
  const [feedback, setFeedback] = useState('');
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    const previous = document.activeElement;
    panel.current?.focus();
    return () => { if (previous instanceof HTMLElement && previous.isConnected) previous.focus(); };
  }, []);
  const p = task.planReview!;
  const claimed = p.status === 'launching' || p.status === 'executing';
  const generating = p.status === 'generating';
  const retry = ['pending', 'error', 'cancelled', 'interrupted', 'stale'].includes(p.status);
  return <aside className="dialog plan-dialog" ref={panel} tabIndex={-1} aria-label="执行前计划审核"
    onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); onClose(); } }}>
      <div className="dialog-head"><span>计划审核 · {task.title || '未命名委托'}</span>
        <button className="row-action" onClick={onClose}>关闭</button></div>
      <strong>{planStatusLabel(p.status)} · 第 {p.revision} 版</strong>
      <small>这里只规划，不执行工具。批准后才启动委托，需要授权的操作仍会单独询问。</small>
      {generating && <p role="status">桌宠正在拟定计划，可以稍后从「更多 → 委托」重新打开。</p>}
      {p.status === 'interrupted' && <p>上次生成被进程退出打断，没有开始执行。请重新生成。</p>}
      {p.status === 'stale' && <p>任务要求已变化，请重新生成后审核，旧计划不能批准。</p>}
      {claimed && <p>该批准已交给执行入口，不能重复批准。请在工作台或全部记录核实结果；若启动时退出了程序，也不会自动重放任务。</p>}
      {p.feedback && <details><summary>本版修改意见</summary><p>{p.feedback}</p></details>}
      {p.content && <div className="plan-content" tabIndex={0}><MessageContent text={p.content} /></div>}
      {!!p.history?.length && <details><summary>历史计划（{p.history.length}）</summary>
        <div className="plan-history">{p.history.map((old) => <details key={old.revision}>
          <summary>第 {old.revision} 版 · {planStatusLabel(old.status)}</summary>
          {old.feedback && <p>修改意见：{old.feedback}</p>}
          <div className="plan-content"><MessageContent text={old.content || old.error || '无有效计划'} /></div>
        </details>)}</div>
      </details>}
      {(p.error || error) && <p role="alert" className="warn-copy">{error || p.error}</p>}
      {(p.status === 'review' || retry) && <textarea aria-label="计划修改意见" value={feedback}
        maxLength={2000} disabled={busy} onChange={(event) => setFeedback(event.target.value)}
        placeholder="退回修改时填写意见，例如：只整理文档，不改源码。" />}
      {p.workerActive && p.status === 'cancelled' && <small>已取消，迟到结果不会采用。正在等待网络请求结束，结束后可重新生成。</small>}
      <div className="dialog-actions plan-actions">
        {p.status === 'review' && <>
          <button className="toolbar-btn primary" disabled={busy} onClick={() => onAction('approve', '')}>批准并执行</button>
          <button className="toolbar-btn" disabled={busy || !feedback.trim() || p.workerActive}
            onClick={() => onAction('generate', feedback.trim())}>退回修改</button>
        </>}
        {retry && <button className="toolbar-btn primary" disabled={busy || p.workerActive}
          onClick={() => onAction('generate', feedback.trim())}>{p.revision ? '重新生成计划' : '生成计划'}</button>}
        {!claimed && p.status !== 'cancelled' && <button className="toolbar-btn" disabled={busy}
          onClick={() => onAction('cancel', '')}>取消规划</button>}
      </div>
  </aside>;
}
