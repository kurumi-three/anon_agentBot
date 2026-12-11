import { useState } from 'react';
import type { AgentPendingInteraction, InteractionDecision } from '../types';
import { parseConfirmationMessage } from '../lib/review-cards';

function RiskIcon({ risk }: { risk: string }) {
  if (risk === 'high') {
    return (
      <span className="rc-icon-badge tone-rose" aria-hidden="true">
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
          <path d="M8 2.2 13.4 4.3v3.8c0 3.1-2.2 5.2-5.4 6.1-3.2-.9-5.4-3-5.4-6.1V4.3L8 2.2Z" />
          <path d="M8 5.6v2.9M8 10.7h.01" />
        </svg>
      </span>
    );
  }
  if (risk === 'low') {
    return (
      <span className="rc-icon-badge tone-green" aria-hidden="true">
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
          <path d="M8 2.2 13.4 4.3v3.8c0 3.1-2.2 5.2-5.4 6.1-3.2-.9-5.4-3-5.4-6.1V4.3L8 2.2Z" />
          <path d="m5.8 8.2 1.5 1.5 3-3.2" />
        </svg>
      </span>
    );
  }
  return (
    <span className="rc-icon-badge tone-amber" aria-hidden="true">
      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
        <path d="M8 2.2 13.4 4.3v3.8c0 3.1-2.2 5.2-5.4 6.1-3.2-.9-5.4-3-5.4-6.1V4.3L8 2.2Z" />
        <path d="M8 5.7v2.7M8 10.6h.01" />
      </svg>
    </span>
  );
}

function CommandCopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    if (!text) return;
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(text).then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      }).catch(() => {});
    }
  };
  return (
    <button type="button" className={`rc-copy-btn${copied ? ' copied' : ''}`} onClick={copy}>
      <span>{copied ? '已复制' : '复制'}</span>
    </button>
  );
}

// 等待确认的那一张卡：标题、工具给的完整正文（命令、工作目录、权限说明等原样换行显示）、
// 风险与动作、允许 / 拒绝。聊天流里显示它，用户不用去侧栏找（0009）。
// 想让它换个做法，拒绝后直接在对话里说即可，卡上不再放输入框。
export function InteractionCard({ interaction, busy, bridgeReady, onRespond }: {
  interaction: AgentPendingInteraction;
  busy: InteractionDecision | null;
  bridgeReady: boolean;
  onRespond: (decision: InteractionDecision, content: string) => void;
}) {
  const args = interaction.action.arguments && typeof interaction.action.arguments === 'object'
    ? interaction.action.arguments as Record<string, unknown> : {};
  const target = ['filename', 'path', 'task', 'uri', 'command']
    .map(key => args[key]).find(value => typeof value === 'string' && value.trim());
  const label = String(interaction.action.label || interaction.action.name || '受控操作');
  const risk = interaction.risk || 'medium';
  const riskLabel = risk === 'high' ? '高风险' : risk === 'low' ? '低风险' : '需审查';
  const message = interaction.message || '当前运行需要你确认后才能继续。';
  const blocks = parseConfirmationMessage(message);
  const disabled = Boolean(busy) || !bridgeReady;

  return (
    <section
      className={`warn-card waiting interaction-card rc-card rc-approval rc-risk-${risk}`}
      role="group"
      aria-label="等待你的确认"
    >
      <div className="rc-card-head">
        <div className="rc-card-title-group">
          <RiskIcon risk={risk} />
          <div className="warn-title rc-card-title">{interaction.title || 'Agent 正在等待你的确认'}</div>
        </div>
        <div className="interaction-facts rc-head-meta">
          <span className={`risk-chip rc-risk-pill ${risk}`}>
            <span className="rc-pill-dot" aria-hidden="true" />
            {riskLabel}
          </span>
        </div>
      </div>

      <div className="rc-card-body">
        <div className="rc-tool-strip">
          <span className="rc-tool-tag">
            <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              {interaction.action.name === 'run_command' ? (
                <>
                  <path d="m4.5 5.5 3 2.5-3 2.5" />
                  <path d="M8.5 10.5h3" />
                </>
              ) : (
                <>
                  <path d="M9.5 2.5H4.5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h7a1 1 0 0 0 1-1V5.5l-3-3Z" />
                  <path d="M9.5 2.5v3h3" />
                </>
              )}
            </svg>
            <span className="interaction-action">
              {label}{target && interaction.action.name !== 'run_command' ? ` · ${String(target)}` : ''}
            </span>
          </span>
        </div>

        <div className="warn-copy interaction-message rc-structured-message">
          {blocks.map((block, index) => {
            if (block.kind === 'code') {
              const codeText = block.lines.join('\n');
              return (
                <div className="rc-code-box" key={index}>
                  <div className="rc-code-bar">
                    <span className="rc-code-label">{block.label}</span>
                    <CommandCopyButton text={codeText} />
                  </div>
                  <pre className="rc-code-pre"><code>{codeText}</code></pre>
                </div>
              );
            }
            if (block.kind === 'meta') {
              return (
                <div className="rc-meta-box" key={index}>
                  {block.lines.map((line, lineIdx) => (
                    <div className="rc-meta-row" key={lineIdx}>
                      <span className="rc-meta-line">{line}</span>
                    </div>
                  ))}
                </div>
              );
            }
            if (block.kind === 'note') {
              return (
                <div className="rc-note-strip" key={index}>
                  <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <circle cx="8" cy="8" r="6" />
                    <path d="M8 7.2v3.6M8 5.2h.01" />
                  </svg>
                  <span className="rc-note-text">{block.text}</span>
                </div>
              );
            }
            return <p className="rc-prose" key={index}>{block.text}</p>;
          })}
        </div>

        {interaction.action.name === 'save_document' && (
          <details className="eval-artifact-links rc-inline-disclosure">
            <summary className="rc-disclosure-trigger">
              <span className="rc-chevron" aria-hidden="true">
                <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                  <path d="m6 4 4 4-4 4" />
                </svg>
              </span>
              <span>查看待保存文档（deliverables 目录，仅新建）</span>
            </summary>
            <pre className="document-approval-preview rc-doc-preview">{String(args.content || '').slice(0, 4000)}</pre>
            {String(args.content || '').length > 4000 && (
              <small className="rc-preview-footnote">这里只预览前 4000 字；授权将保存完整正文。</small>
            )}
          </details>
        )}
      </div>

      <div className="interaction-actions rc-card-footer rc-approval-footer">
        <button
          type="button"
          className="toolbar-btn tiny danger rc-btn rc-btn-reject"
          onClick={() => onRespond('reject', '')}
          disabled={disabled}
        >
          <span>{busy === 'reject' ? '拒绝中…' : '拒绝'}</span>
        </button>

        <div className="rc-approval-accept-group">
          {interaction.approvalScope && (
            <>
              <button
                type="button"
                className="toolbar-btn tiny rc-btn rc-btn-secondary"
                onClick={() => onRespond('approve_workspace', '')}
                disabled={disabled}
              >
                <span>{busy === 'approve_workspace' ? '提交中…' : '保存为工作区规则'}</span>
              </button>
              <button
                type="button"
                className="toolbar-btn tiny rc-btn rc-btn-secondary"
                onClick={() => onRespond('approve_session', '')}
                disabled={disabled}
              >
                <span>{busy === 'approve_session' ? '提交中…' : '本会话允许'}</span>
              </button>
            </>
          )}
          <button
            type="button"
            className={`toolbar-btn tiny primary rc-btn rc-btn-primary${risk === 'high' ? ' rc-btn-high-risk' : ''}`}
            onClick={() => onRespond('approve', '')}
            disabled={disabled}
          >
            <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />
            </svg>
            <span>{busy === 'approve' ? '允许中…' : interaction.approvalScope ? '仅本次' : '允许'}</span>
          </button>
        </div>
      </div>
    </section>
  );
}
