import type { AgentPendingInteraction, InteractionDecision } from '../types';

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
  return <section className="warn-card waiting interaction-card" role="group" aria-label="等待你的确认">
    <div className="warn-title">{interaction.title || 'Agent 正在等待你的确认'}</div>
    <div className="warn-copy interaction-message">{interaction.message || '当前运行需要你确认后才能继续。'}</div>
    <div className="interaction-facts">
      <span className={`risk-chip ${interaction.risk || 'medium'}`}>
        {interaction.risk === 'high' ? '高风险' : interaction.risk === 'low' ? '低风险' : '需审查'}
      </span>
      <span className="interaction-action">{label}{target && interaction.action.name !== 'run_command' ? ` · ${String(target)}` : ''}</span>
    </div>
    {interaction.action.name === 'save_document' && <details className="eval-artifact-links">
      <summary>查看待保存文档（deliverables 目录，仅新建）</summary>
      <pre className="document-approval-preview">{String(args.content || '').slice(0, 4000)}</pre>
      {String(args.content || '').length > 4000 && <small>这里只预览前 4000 字；授权将保存完整正文。</small>}
    </details>}
    <div className="interaction-actions">
      <button className="toolbar-btn tiny primary" onClick={() => onRespond('approve', '')}
        disabled={Boolean(busy) || !bridgeReady}>{busy === 'approve' ? '允许中…' : interaction.approvalScope ? '仅本次' : '允许'}</button>
      {interaction.approvalScope && <>
        <button className="toolbar-btn tiny" onClick={() => onRespond('approve_session', '')}
          disabled={Boolean(busy) || !bridgeReady}>{busy === 'approve_session' ? '提交中…' : '本会话允许'}</button>
        <button className="toolbar-btn tiny" onClick={() => onRespond('approve_workspace', '')}
          disabled={Boolean(busy) || !bridgeReady}>{busy === 'approve_workspace' ? '提交中…' : '保存为工作区规则'}</button>
      </>}
      <button className="toolbar-btn tiny danger" onClick={() => onRespond('reject', '')}
        disabled={Boolean(busy) || !bridgeReady}>{busy === 'reject' ? '拒绝中…' : '拒绝'}</button>
    </div>
  </section>;
}
