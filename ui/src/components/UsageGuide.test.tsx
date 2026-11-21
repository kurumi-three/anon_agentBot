import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { UsageGuide, usageBreakdown } from './UsageGuide';

describe('usage categories', () => {
  it('does not add cache or reasoning twice and separates unknown coverage', () => {
    const totals = { promptTokens: 12000, completionTokens: 1000, cachedTokens: 8000, reasoningTokens: 500,
      cacheInputTokens: 10000, cacheReportedCalls: 2 };
    expect(usageBreakdown(totals)).toMatchObject({ total: 13000, miss: 2000, unknown: 2000, rate: .8 });
    const html = renderToStaticMarkup(<UsageGuide totals={totals} />);
    expect(html).toContain('13,000'); expect(html).toContain('命中率：80%');
  });
  it('shows missing reporting separately from an explicit zero hit rate', () => {
    expect(usageBreakdown({ promptTokens: 100, completionTokens: 2, cachedTokens: 0 }).rate).toBeNull();
    expect(usageBreakdown({ promptTokens: 100, completionTokens: 2, cachedTokens: 0, cacheInputTokens: 100 }).rate).toBe(0);
  });
});
