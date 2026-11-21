import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { UsageBars, UsageKpis, compactCount } from './UsageOverview';

describe('usage overview', () => {
  it('compacts counts the way magpie does', () => {
    expect(compactCount(0)).toBe('0');
    expect(compactCount(999)).toBe('999');
    expect(compactCount(1234)).toBe('1.2K');
    expect(compactCount(79_300)).toBe('79.3K');
    expect(compactCount(307_000)).toBe('307K');
    expect(compactCount(23_000_000)).toBe('23M');
    expect(compactCount(null)).toBe('0');
  });

  it('shows the hit rate only when the provider reported cache', () => {
    const reported = renderToStaticMarkup(<UsageKpis totals={{ calls: 3, promptTokens: 10000, completionTokens: 500,
      cachedTokens: 8800, cacheInputTokens: 10000 }} />);
    expect(reported).toContain('命中率 88%');
    expect(reported).toContain('输入 10K · 输出 500');
    const silent = renderToStaticMarkup(<UsageKpis totals={{ calls: 3, promptTokens: 10000, completionTokens: 500, cachedTokens: 0,
      cacheInputTokens: 0 }} />);
    expect(silent).toContain('服务商未报告缓存');
    expect(renderToStaticMarkup(<UsageKpis totals={{ calls: 0, promptTokens: 0, completionTokens: 0, cachedTokens: 0 }} />))
      .toContain('这段时间还没有模型调用');
  });

  it('stacks output on input and scales both to the busiest day', () => {
    const html = renderToStaticMarkup(<UsageBars series={[
      { day: '2026-11-15', promptTokens: 800, completionTokens: 200, cachedTokens: 600 },
      { day: '2026-11-16', promptTokens: 300, completionTokens: 200, cachedTokens: 0 },
    ]} />);
    expect(html).toContain('1K');
    // 输出在上（实），输入含缓存在下（淡）；旧做法把缓存算进实色层，这里会变成 80/20
    expect(html).toContain('<i class="solid" style="height:20%"></i><i class="in" style="height:80%"></i>');
    expect(html).toContain('<i class="solid" style="height:20%"></i><i class="in" style="height:30%"></i>');
    expect(html).toContain('11/15');
    expect(renderToStaticMarkup(<UsageBars series={[]} />)).toContain('这段时间还没有调用');
  });

  it('labels hourly bars by the hour and weekly bars by their Monday', () => {
    const hours = Array.from({ length: 24 }, (_, i) => ({
      day: `2026-11-16T${String((i + 4) % 24).padStart(2, '0')}`, promptTokens: i === 10 ? 500 : 0, completionTokens: 0, cachedTokens: 0,
    }));
    const hourly = renderToStaticMarkup(<UsageBars series={hours} bucket="hour" />);
    expect(hourly).toContain('>4 时<');
    expect(hourly).toContain('11/16 14:00');
    const weekly = renderToStaticMarkup(<UsageBars series={[{ day: '2026-11-09', promptTokens: 9, completionTokens: 1, cachedTokens: 0 }]} bucket="week" />);
    expect(weekly).toContain('11/9');
    expect(weekly).toContain('11/9 起一周');
  });
});
