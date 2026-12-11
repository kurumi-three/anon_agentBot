import { useState } from 'react';
import type { AgentPendingInteraction } from '../types';

export function QuestionCard({ interaction, busy, bridgeReady, onAnswer }: {
  interaction: AgentPendingInteraction;
  busy: boolean;
  bridgeReady: boolean;
  onAnswer: (answer: string) => void;
}) {
  const [answer, setAnswer] = useState('');
  const maxLength = interaction.maxLength ?? 2000;
  const disabled = busy || !bridgeReady;
  const submit = () => {
    if (!disabled && answer.trim()) onAnswer(answer.trim());
  };

  return (
    <section
      className="warn-card waiting interaction-card question-card rc-card rc-question"
      aria-label="等待你的回答"
    >
      <div className="rc-card-head">
        <div className="rc-card-title-group">
          <span className="rc-icon-badge tone-brand" aria-hidden="true">
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="8" cy="8" r="6" />
              <path d="M6.2 6.3a1.9 1.9 0 0 1 3.6.7c0 1.2-1.8 1.4-1.8 2.5" />
              <path d="M8 11.7h.01" />
            </svg>
          </span>
          <div className="warn-title rc-card-title">{interaction.title || '桌宠有个问题'}</div>
        </div>
        <span className="rc-status-pill tone-brand">
          <span className="rc-pill-dot" aria-hidden="true" />
          等待回复
        </span>
      </div>

      <form
        className="rc-question-form"
        onSubmit={event => {
          event.preventDefault();
          submit();
        }}
      >
        <div className="rc-card-body">
          <div className="warn-copy interaction-message rc-question-prompt">{interaction.message}</div>
          <label className="question-input rc-question-field">
            <span className="rc-question-label-row">
              <span>你的回答</span>
              <span className="rc-char-count">{answer.length} / {maxLength}</span>
            </span>
            <textarea
              rows={3}
              value={answer}
              maxLength={maxLength}
              disabled={disabled}
              placeholder="输入你的补充或选择，Ctrl+Enter 快速提交…"
              onChange={event => setAnswer(event.target.value)}
              onKeyDown={event => {
                if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
                  event.preventDefault();
                  submit();
                }
              }}
            />
          </label>
        </div>

        <div className="interaction-actions rc-card-footer rc-question-footer">
          <span className="rc-shortcut-hint">Ctrl + Enter 发送</span>
          <button
            type="submit"
            className="toolbar-btn tiny primary rc-btn rc-btn-primary"
            disabled={disabled || !answer.trim()}
          >
            <span>{busy ? '发送中…' : '回答并继续'}</span>
          </button>
        </div>
      </form>
    </section>
  );
}
