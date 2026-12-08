import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { BalanceCard } from '../types';
import { BalanceCards } from './BalanceCards';

const card = (over: Partial<BalanceCard>): BalanceCard => ({
  id: 'a', names: ['dp'], host: 'api.deepseek.com', kind: 'official', ok: true, text: '¥24.47', amount: 24.47,
  currency: 'CNY', parts: [], note: '', error: '', hint: '', checkedAt: '2026-11-16T18:30:00+0800', stale: false, ...over,
});

describe('balance cards', () => {
  it('shows the amount, or why there is none and what to do', () => {
    const html = renderToStaticMarkup(<BalanceCards cards={[
      card({}),
      card({ id: 'b', names: ['cc', 'cc-flash'], kind: 'relay', ok: false, text: '', error: '这个令牌不限额度', hint: '填访问令牌' }),
    ]} />);
    expect(html).toContain('¥24.47');
    expect(html).toContain('cc · cc-flash');
    expect(html).toContain('这个令牌不限额度');
    expect(html).toContain('填访问令牌');
  });

  it('marks a kept reading and says when it is from', () => {
    const html = renderToStaticMarkup(<BalanceCards cards={[card({ stale: true })]} />);
    expect(html).toContain('bc-stale');
    expect(html).toMatch(/\d\d:\d\d 的值/);
  });

  it('renders nothing without cards, and a placeholder while the first read runs', () => {
    expect(renderToStaticMarkup(<BalanceCards cards={[]} />)).toBe('');
    expect(renderToStaticMarkup(<BalanceCards cards={null} />)).toBe('');
    expect(renderToStaticMarkup(<BalanceCards cards={null} loading />)).toContain('正在查询余额');
  });
});
