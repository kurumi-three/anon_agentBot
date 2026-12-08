import { useEffect, useState } from 'react';
import type { AgentSessionCard } from '../types';
import { sessionIsActive } from '../lib/derive';
import { workspaceAttentionLabel } from '../lib/workspace';

const suggestions: Record<string, string> = {
  provider_error: '检查模型设置中的服务地址、模型名称、密钥权限或额度，再重新发起。',
  network_error: '检查网络、代理及服务是否可达；恢复后再重新发起。',
  agent_error: '检查 Agent 运行环境和进程日志，再重新发起。',
  tool_protocol: '模型未能生成有效答复，可在原会话重试；反复发生时检查工具调用兼容性。',
  execution_error: '暂时无法确定具体原因，请展开原始错误进一步检查。',
};

export function SessionDiagnostics({ card, rawError, onDelete, deleteBusy, bridgeReady }: {
  card: AgentSessionCard | null;
  rawError: string;
  onDelete: (id: string) => void;
  deleteBusy: boolean;
  bridgeReady: boolean;
}) {
  const [copyStatus, setCopyStatus] = useState('');
  useEffect(() => setCopyStatus(''), [card?.id, rawError]);
  const lost = Boolean(card && sessionIsActive(card.status) && card.cancellable === false);
  const interrupted = card?.status === 'interrupted';
  const budget = card?.errorReason === 'tool_budget';
  const questionTimedOut = card?.errorReason === 'question_timeout';
  if (!card || (card.status !== 'failed' && !lost && !interrupted)) return null;
  const reason = card.errorReason || 'execution_error';
  const copyError = async () => {
    try {
      await navigator.clipboard.writeText(rawError);
      setCopyStatus('已复制原始错误');
    } catch {
      setCopyStatus('复制失败，请展开原始错误后手动选中复制。');
    }
  };
  return (
    <section className="rail-section warn-card failed" aria-label="会话诊断" key={card.id}>
      <div className="warn-title">
        {budget ? '等待继续' : questionTimedOut ? '等待回答超时' : interrupted ? '上次运行已中断' : lost ? '未找到运行连接' : workspaceAttentionLabel([reason])}
      </div>
      <div className="warn-copy">
        {budget ? '本轮已达到工具请求上限，读取记录已保留，可在原会话点击继续执行。' : questionTimedOut ? '提问已关闭。你可以在原对话补充要求后继续。' : interrupted ? '应用启动时已收尾上次遗留的本地会话。原讨论记录保留，未自动重试；需要时可重新发起。' : lost
          ? '记录仍标为运行中，但当前应用未找到执行连接。可能是重启遗留；删除前后台会再次检查关联运行。'
          : suggestions[reason]}
      </div>
      {!lost && !interrupted && <div className="warn-copy">分类是基于错误文本的提示，不代表已确认根因。</div>}
      {rawError && !budget ? (
        <details>
          <summary>查看原始错误</summary>
          <pre className="diagnostic-error">{rawError}</pre>
          <div className="warn-copy">错误可能包含地址或敏感参数，对外分享前请检查。</div>
          <button className="toolbar-btn tiny" onClick={() => void copyError()}>复制原始错误</button>
        </details>
      ) : !budget && <div className="warn-copy">没有可用的原始错误记录。</div>}
      <button className="toolbar-btn tiny danger" disabled={!bridgeReady || deleteBusy}
        onClick={() => onDelete(card.id)}>
        {deleteBusy ? '删除中…' : '删除记录…'}
      </button>
      <div role="status">{copyStatus}</div>
    </section>
  );
}
