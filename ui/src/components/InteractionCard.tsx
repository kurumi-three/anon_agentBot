import { useEffect, useState } from 'react';
import type { AgentPendingInteraction, InteractionDecision } from '../types';

// 等待确认的那一张卡：标题、工具给的完整正文（命令、工作目录、权限说明等原样换行显示）、
// 风险与动作、允许 / 要求修改 / 拒绝。聊天流里显示它，用户不用去侧栏找（0009）。
export function InteractionCard({ interaction, busy, bridgeReady, onRespond }: {
  interaction: AgentPendingInteraction;
  busy: InteractionDecision | null;
  bridgeReady: boolean;
  onRespond: (decision: InteractionDecision, content: string) => void;
}) {
  const [note, setNote] = useState('');
  useEffect(() => setNote(''), [interaction.interactionId]);
  const args = interaction.action.arguments && typeof interaction.action.arguments === 'object'
    ? interaction.action.arguments as Record<string, unknown> : {};
  const target = ['filename', 'path', 'task', 'uri', 'command']
    .map(key => args[key]).find(value => typeof value === 'string' && value.trim());
  const label = String(interaction.action.label || interaction.action.name || '受控操作');
  return <section className="warn-card waiting interaction-card" role="group" aria-label="等待你的确认">
    <div className="warn-title">{interaction.title || 'Agent 正在等待你的确认'}</div>
    <div className="warn-copy interaction-message">{interaction.message || '当前运行需要你确认后才能继续。'}</div>
    <div className="interaction-facts">
      <span className={`risk-chip ${interaction.risk || 'medium'}`}>
        {interaction.risk === 'high' ? '高风险' : interaction.risk === 'low' ? '低风险' : '需审查'}
      </span>
      <span className="interaction-action">{label}{target && interaction.action.name !== 'run_shell' ? ` · ${String(target)}` : ''}</span>
    </div>
    {interaction.action.name === 'save_document' && <details className="eval-artifact-links">
      <summary>查看待保存文档（deliverables 目录，仅新建）</summary>
      <pre className="document-approval-preview">{String(args.content || '').slice(0, 4000)}</pre>
      {String(args.content || '').length > 4000 && <small>这里只预览前 4000 字；授权将保存完整正文。不符合要求可点“要求修改”。</small>}
    </details>}
    <textarea className="interaction-note" value={note} onChange={event => setNote(event.target.value)}
      placeholder="需要调整时，在这里写下修改要求" disabled={Boolean(busy)} />
    <div className="interaction-actions">
      <button className="toolbar-btn tiny primary" onClick={() => onRespond('approve', '')}
        disabled={Boolean(busy) || !bridgeReady}>{busy === 'approve' ? '允许中…' : '允许'}</button>
      <button className="toolbar-btn tiny" onClick={() => onRespond('revise', note.trim())}
        disabled={Boolean(busy) || !note.trim() || !bridgeReady}>{busy === 'revise' ? '发送中…' : '要求修改'}</button>
      <button className="toolbar-btn tiny danger" onClick={() => onRespond('reject', note.trim())}
        disabled={Boolean(busy) || !bridgeReady}>{busy === 'reject' ? '拒绝中…' : '拒绝'}</button>
    </div>
  </section>;
}
