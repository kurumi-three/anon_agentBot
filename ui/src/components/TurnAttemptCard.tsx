import { useState } from 'react';
import { inferRecoveryAction, parseRawError, type RecoveryActionKind } from '../lib/review-cards';

function CopyButton({ text, label = '复制' }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    if (!text) return;
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(text).then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1600);
      }).catch(() => {});
    }
  };
  return (
    <button
      type="button"
      className={`rc-copy-btn${copied ? ' copied' : ''}`}
      onClick={copy}
      aria-label={copied ? '已复制' : label}
    >
      {copied ? (
        <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />
        </svg>
      ) : (
        <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.5" />
          <path d="M10.5 5.5V4a1.5 1.5 0 0 0-1.5-1.5H4A1.5 1.5 0 0 0 2.5 4v5A1.5 1.5 0 0 0 4 10.5h1.5" />
        </svg>
      )}
      <span>{copied ? '已复制' : label}</span>
    </button>
  );
}

function RawErrorDetail({ raw, className = '' }: { raw: string; className?: string }) {
  const parsed = parseRawError(raw);
  if (!parsed.raw) return null;

  return (
    <div className={`rc-diagnostic-box${className ? ` ${className}` : ''}`}>
      <div className="rc-diagnostic-bar">
        <span className="rc-diagnostic-title">{parsed.intro || '诊断详情'}</span>
        <CopyButton text={parsed.raw} label="复制详情" />
      </div>
      {parsed.entries.length > 0 ? (
        <ul className="rc-diagnostic-list">
          {parsed.entries.map((entry, idx) => (
            <li className="rc-diagnostic-item" key={`${entry.source}-${idx}`}>
              <span className="rc-diagnostic-source" title={entry.source}>
                <span className="rc-diagnostic-dot" aria-hidden="true" />
                {entry.source}
              </span>
              <span className="rc-diagnostic-reason">{entry.detail}</span>
            </li>
          ))}
        </ul>
      ) : (
        <pre className="attempt-raw-error rc-diagnostic-pre">{parsed.raw}</pre>
      )}
    </div>
  );
}

function StatusIcon({ kind }: { kind: 'error' | 'budget' | 'history' }) {
  if (kind === 'budget') {
    return (
      <span className="rc-icon-badge tone-amber" aria-hidden="true">
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="8" cy="8" r="6" />
          <path d="M6.5 5.75v4.5M9.5 5.75v4.5" />
        </svg>
      </span>
    );
  }
  if (kind === 'history') {
    return (
      <span className="rc-icon-badge tone-muted" aria-hidden="true">
        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="8" cy="8" r="6" />
          <path d="M8 5.2v3.3M8 11.1h.01" />
        </svg>
      </span>
    );
  }
  return (
    <span className="rc-icon-badge tone-rose" aria-hidden="true">
      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
        <circle cx="8" cy="8" r="6" />
        <path d="M8 5.1v3.5M8 11.15h.01" />
      </svg>
    </span>
  );
}

export function TurnAttemptCard({
  text,
  raw,
  budget,
  archived,
  retryHere,
  retryBusy,
  bridgeReady,
  onRetry,
  onQuickFix,
}: {
  text: string;
  raw?: string;
  budget?: boolean;
  archived: boolean;
  retryHere: boolean;
  retryBusy: boolean;
  bridgeReady: boolean;
  onRetry: () => void;
  onQuickFix?: (kind: RecoveryActionKind) => void;
}) {
  const rowClass =
    'msg-row task-error'
    + (budget ? ' budget-boundary' : '')
    + (archived ? ' historical-error' : '');
  const recovery = !budget && onQuickFix ? inferRecoveryAction(text, raw) : null;

  if (archived) {
    const summaryTitle = budget ? '上次读取暂停 · 记录已保留' : '上次尝试未完成 · 记录已保留';
    return (
      <div className={rowClass}>
        <div className="error-msg rc-card rc-attempt-archived" role="status">
          <details className="attempt-history rc-archived-details">
            <summary className="rc-archived-summary">
              <StatusIcon kind={budget ? 'budget' : 'history'} />
              <span className="rc-archived-title">{summaryTitle}</span>
              <span className="rc-archived-preview" title={text}>{text}</span>
              <span className="rc-chevron" aria-hidden="true">
                <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                  <path d="m6 4 4 4-4 4" />
                </svg>
              </span>
            </summary>
            <div className="rc-archived-body">
              <div className="error-msg-body rc-attempt-text">{text}</div>
              {!budget && raw && <RawErrorDetail raw={raw} />}
              {recovery && (
                <div className="rc-archived-actions">
                  <button
                    type="button"
                    className="toolbar-btn tiny rc-btn rc-btn-secondary"
                    onClick={() => onQuickFix?.(recovery.kind)}
                  >
                    <span>{recovery.label}</span>
                  </button>
                </div>
              )}
            </div>
          </details>
        </div>
      </div>
    );
  }

  const buttonText = retryBusy
    ? '正在继续…'
    : retryHere
      ? (budget ? '继续执行' : '在此会话重试')
      : '创建后续任务';

  return (
    <div className={rowClass}>
      <div
        className={`error-msg rc-card ${budget ? 'rc-attempt-budget' : 'rc-attempt-error'}`}
        role={budget ? 'status' : 'alert'}
      >
        <div className="rc-card-head">
          <div className="rc-card-title-group">
            <StatusIcon kind={budget ? 'budget' : 'error'} />
            <div className="error-msg-head rc-card-title">
              {budget ? '已保存当前进度' : '本轮未完成'}
            </div>
          </div>
          <span className={`rc-status-pill ${budget ? 'tone-amber' : 'tone-rose'}`}>
            <span className="rc-pill-dot" aria-hidden="true" />
            {budget ? '可继续' : '已中断'}
          </span>
        </div>

        <div className="rc-card-body">
          <div className="error-msg-body rc-attempt-text">{text}</div>
          {!budget && raw && (
            <details className="attempt-error-details rc-inline-disclosure">
              <summary className="rc-disclosure-trigger">
                <span className="rc-chevron" aria-hidden="true">
                  <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                    <path d="m6 4 4 4-4 4" />
                  </svg>
                </span>
                <span>查看具体原因</span>
              </summary>
              <RawErrorDetail raw={raw} className="rc-diagnostic-nested" />
            </details>
          )}
        </div>

        <div className="rc-card-footer rc-attempt-footer">
          {recovery && (
            <button
              type="button"
              className="toolbar-btn tiny rc-btn rc-btn-secondary"
              onClick={() => onQuickFix?.(recovery.kind)}
            >
              <span>{recovery.label}</span>
            </button>
          )}
          <button
            type="button"
            className={`toolbar-btn tiny rc-btn ${budget ? 'rc-btn-primary' : 'rc-btn-secondary'}`}
            onClick={onRetry}
            disabled={retryBusy || !bridgeReady}
          >
            {budget ? (
              <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M5 3.5 12.5 8 5 12.5V3.5Z" />
              </svg>
            ) : (
              <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M13 8a5 5 0 1 1-1.4-3.48" />
                <path d="M13 3.5v3h-3" />
              </svg>
            )}
            <span>{buttonText}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
