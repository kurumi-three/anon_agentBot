/**
 * 余额卡片：用量页顶部每个账户一张，样式参照 magpie 用量页的余额卡
 * （服务名在上，「余额」与金额同一行）。空间页和管理后台共用，只吃数据，不取数据。
 */
import type { BalanceCard } from '../types';
import './BalanceCards.css';

const KIND_LABEL: Record<BalanceCard['kind'], string> = { official: '官方', relay: '中转站', account: '中转站账户' };

function title(card: BalanceCard): string {
  return card.names.length ? card.names.join(' · ') : card.host;
}

function checkedTime(card: BalanceCard): string {
  const at = new Date(card.checkedAt);
  return Number.isNaN(at.getTime()) ? '' : `${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`;
}

/** 页面上的「刷新」同时重查余额；这里不另放按钮。 */
export function BalanceCards({ cards, loading }: { cards: BalanceCard[] | null; loading?: boolean }) {
  if (!cards) {
    return loading ? <div className="bc-row"><div className="bc-card bc-wait">正在查询余额…</div></div> : null;
  }
  if (!cards.length) return null;
  return <div className="bc-row" aria-label="服务商余额">
    {cards.map(card => <article key={card.id} className={`bc-card${card.ok ? '' : ' bc-failed'}${card.stale ? ' bc-stale' : ''}`}
      title={`${card.host} · ${KIND_LABEL[card.kind]}${card.checkedAt ? ` · ${checkedTime(card)} 查询` : ''}`}>
      <header><strong>{title(card)}</strong><small>{KIND_LABEL[card.kind]}</small></header>
      {card.ok
        ? <div className="bc-amount"><span>{card.note || '余额'}{card.stale ? `（${checkedTime(card)} 的值）` : ''}</span><b>{card.text}</b></div>
        : <div className="bc-error"><span>{card.error}</span>{card.hint && <small>{card.hint}</small>}</div>}
      {card.ok && card.parts.length > 0 && <div className="bc-parts">{card.parts.map(part => <span key={part.label + part.text}>{part.label} {part.text}</span>)}</div>}
    </article>)}
  </div>;
}
