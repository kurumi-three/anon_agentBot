import { useState } from 'react';
import type { AgentPendingInteraction } from '../types';

export function QuestionCard({ interaction, busy, bridgeReady, onAnswer }: {
  interaction: AgentPendingInteraction;
  busy: boolean;
  bridgeReady: boolean;
  onAnswer: (answer: string) => void;
}) {
  const [answer, setAnswer] = useState('');
  const disabled = busy || !bridgeReady;
  return <section className="warn-card waiting interaction-card question-card" aria-label="等待你的回答">
    <div className="warn-title">{interaction.title || '桌宠有个问题'}</div>
    <div className="warn-copy interaction-message">{interaction.message}</div>
    <form onSubmit={event => {
      event.preventDefault();
      if (!disabled && answer.trim()) onAnswer(answer.trim());
    }}>
      <label className="question-input">你的回答
        <textarea rows={3} value={answer} maxLength={interaction.maxLength ?? 2000}
          disabled={disabled} onChange={event => setAnswer(event.target.value)} />
      </label>
      <div className="interaction-actions">
        <button type="submit" className="toolbar-btn tiny primary" disabled={disabled || !answer.trim()}>
          {busy ? '发送中…' : '回答并继续'}
        </button>
      </div>
    </form>
  </section>;
}
