import type { ReactNode } from 'react';

interface Props {
  empty: boolean; detailsOpen: boolean; onCloseDetails: () => void;
  chat: ReactNode; composer: ReactNode; inspector: ReactNode;
}

/** Layout only: session commands and data arrive through the composed panels. */
export function ConversationLayout({ empty, detailsOpen, onCloseDetails, chat, composer, inspector }: Props) {
  return <div className={`im-layout space-conversation${detailsOpen ? ' inspector-open' : ''}`}>
    <div className={`chat-column${empty ? ' new-conversation' : ''}`}>{chat}{composer}</div>
    {detailsOpen && <>
      <button className="inspector-backdrop" aria-label="关闭执行详情" onClick={onCloseDetails} />
      <section className="session-inspector" id="session-inspector" aria-label="执行详情">
        <div className="inspector-heading"><strong>执行详情</strong><button className="space-icon-button" aria-label="关闭执行详情" onClick={onCloseDetails}>×</button></div>
        <div className="inspector-body">{inspector}</div>
      </section>
    </>}
  </div>;
}
