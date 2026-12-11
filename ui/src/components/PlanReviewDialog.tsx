import { useEffect, useRef, useState } from 'react';
import type { ApprovedPlan, Task } from '../types';
import { MessageContent } from './MessageContent';

export const planStatusLabel = (status: string) => ({
  pending: '待生成计划', generating: '正在生成计划', review: '待审核计划',
  cancelled: '规划已取消', interrupted: '规划已中断', stale: '计划已过期',
  error: '需要重试', launching: '已批准，启动待核实', executing: '已交给执行入口',
}[status] || '计划状态异常');

function planStatusTone(status: string): string {
  if (status === 'review') return 'tone-brand';
  if (status === 'executing' || status === 'launching') return 'tone-green';
  if (status === 'error' || status === 'interrupted') return 'tone-rose';
  if (status === 'generating' || status === 'stale') return 'tone-amber';
  return 'tone-muted';
}

export function ApprovedPlanPanel({ plan }: { plan?: ApprovedPlan }) {
  if (!plan) return null;
  return (
    <details className="task-contract-panel approved-plan rc-approved-plan">
      <summary className="rc-approved-summary">
        <span className="rc-icon-badge tone-green" aria-hidden="true">
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
            <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />
          </svg>
        </span>
        <span className="rc-approved-title">执行前批准的计划 · 第 {plan.revision} 版</span>
        <span className="rc-chevron" aria-hidden="true">
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
            <path d="m6 4 4 4-4 4" />
          </svg>
        </span>
      </summary>
      <div className="task-contract-body rc-approved-body">
        <div className="plan-content rc-plan-surface"><MessageContent text={plan.content} /></div>
        <small className="rc-plan-footnote">批准时间：{plan.approvedAt}。计划批准不替代工具授权。</small>
      </div>
    </details>
  );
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
  const tone = planStatusTone(p.status);

  return (
    <aside
      className="dialog plan-dialog rc-plan-drawer"
      ref={panel}
      tabIndex={-1}
      aria-label="执行前计划审核"
      onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); onClose(); } }}
    >
      <div className="dialog-head rc-plan-head">
        <div className="rc-plan-head-title">
          <span className="rc-plan-eyebrow">计划审核</span>
          <span className="rc-plan-task-name">{task.title || '未命名委托'}</span>
        </div>
        <button type="button" className="row-action rc-close-btn" onClick={onClose}>关闭</button>
      </div>

      <div className="rc-plan-scroll">
        <div className="rc-plan-status-bar">
          <span className={`rc-status-pill ${tone}`}>
            <span className="rc-pill-dot" aria-hidden="true" />
            {planStatusLabel(p.status)}
          </span>
          <strong className="rc-plan-rev">第 {p.revision} 版</strong>
        </div>

        <div className="rc-note-strip rc-plan-scope-note">
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <circle cx="8" cy="8" r="6" />
            <path d="M8 7.2v3.6M8 5.2h.01" />
          </svg>
          <small>这里只规划，不执行工具。批准后才启动委托，需要授权的操作仍会单独询问。</small>
        </div>

        {generating && (
          <p role="status" className="rc-plan-banner tone-amber">
            桌宠正在拟定计划，可以稍后从「更多 → 委托」重新打开。
          </p>
        )}
        {p.status === 'interrupted' && (
          <p className="rc-plan-banner tone-rose">上次生成被进程退出打断，没有开始执行。请重新生成。</p>
        )}
        {p.status === 'stale' && (
          <p className="rc-plan-banner tone-amber">任务要求已变化，请重新生成后审核，旧计划不能批准。</p>
        )}
        {claimed && (
          <p className="rc-plan-banner tone-green">
            该批准已交给执行入口，不能重复批准。请在工作台或全部记录核实结果；若启动时退出了程序，也不会自动重放任务。
          </p>
        )}

        {p.feedback && (
          <details className="rc-inline-disclosure">
            <summary className="rc-disclosure-trigger">
              <span className="rc-chevron" aria-hidden="true">
                <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                  <path d="m6 4 4 4-4 4" />
                </svg>
              </span>
              <span>本版修改意见</span>
            </summary>
            <p className="rc-plan-feedback-quote">{p.feedback}</p>
          </details>
        )}

        {p.content && (
          <div className="plan-content rc-plan-surface" tabIndex={0}>
            <MessageContent text={p.content} />
          </div>
        )}

        {!!p.history?.length && (
          <details className="rc-inline-disclosure rc-plan-history-wrap">
            <summary className="rc-disclosure-trigger">
              <span className="rc-chevron" aria-hidden="true">
                <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                  <path d="m6 4 4 4-4 4" />
                </svg>
              </span>
              <span>历史计划（{p.history.length}）</span>
            </summary>
            <div className="plan-history rc-plan-history">
              {p.history.map((old) => (
                <details className="rc-plan-history-item" key={old.revision}>
                  <summary>
                    <span>第 {old.revision} 版 · {planStatusLabel(old.status)}</span>
                  </summary>
                  {old.feedback && <p className="rc-plan-feedback-quote">修改意见：{old.feedback}</p>}
                  <div className="plan-content rc-plan-surface">
                    <MessageContent text={old.content || old.error || '无有效计划'} />
                  </div>
                </details>
              ))}
            </div>
          </details>
        )}

        {(p.error || error) && <p role="alert" className="warn-copy rc-plan-banner tone-rose">{error || p.error}</p>}

        {(p.status === 'review' || retry) && (
          <label className="rc-plan-feedback-field">
            <span>修改意见（可选）</span>
            <textarea
              aria-label="计划修改意见"
              value={feedback}
              maxLength={2000}
              disabled={busy}
              onChange={(event) => setFeedback(event.target.value)}
              placeholder="退回修改时填写意见，例如：只整理文档，不改源码。"
            />
          </label>
        )}

        {p.workerActive && p.status === 'cancelled' && (
          <small className="rc-plan-footnote">
            已取消，迟到结果不会采用。正在等待网络请求结束，结束后可重新生成。
          </small>
        )}
      </div>

      <div className="dialog-actions plan-actions rc-card-footer rc-plan-footer">
        {!claimed && p.status !== 'cancelled' && (
          <button
            type="button"
            className="toolbar-btn rc-btn rc-btn-reject"
            disabled={busy}
            onClick={() => onAction('cancel', '')}
          >
            <span>取消规划</span>
          </button>
        )}
        <div className="rc-approval-accept-group">
          {p.status === 'review' && (
            <>
              <button
                type="button"
                className="toolbar-btn rc-btn rc-btn-secondary"
                disabled={busy || !feedback.trim() || p.workerActive}
                onClick={() => onAction('generate', feedback.trim())}
              >
                <span>退回修改</span>
              </button>
              <button
                type="button"
                className="toolbar-btn primary rc-btn rc-btn-primary"
                disabled={busy}
                onClick={() => onAction('approve', '')}
              >
                <span>批准并执行</span>
              </button>
            </>
          )}
          {retry && (
            <button
              type="button"
              className="toolbar-btn primary rc-btn rc-btn-primary"
              disabled={busy || p.workerActive}
              onClick={() => onAction('generate', feedback.trim())}
            >
              <span>{p.revision ? '重新生成计划' : '生成计划'}</span>
            </button>
          )}
        </div>
      </div>
    </aside>
  );
}
