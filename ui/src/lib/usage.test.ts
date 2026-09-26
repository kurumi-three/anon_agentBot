import { describe, expect, it } from 'vitest';
import type { UsageStats } from '../types';
import { cacheHitRate, compactTokens, costNote, formatCost, formatTokens, sourceLabel, usageSeriesValues } from './usage';

describe('formatTokens', () => {
  it('keeps small counts readable and scales by 万/亿', () => {
    expect(formatTokens(0)).toBe('0');
    expect(formatTokens(999)).toBe('999');
    expect(formatTokens(12345)).toBe('1.23 万');
    expect(formatTokens(1234567)).toBe('123.5 万');
    expect(formatTokens(234567890)).toBe('2.35 亿');
  });

  it('treats missing values as 0 rather than NaN', () => {
    expect(formatTokens(null)).toBe('0');
    expect(formatTokens(undefined)).toBe('0');
  });
});

describe('compactTokens', () => {
  it('keeps axis ticks short enough for the chart gutter', () => {
    expect(compactTokens(0)).toBe('0');
    expect(compactTokens(500)).toBe('500');
    expect(compactTokens(5000)).toBe('5000'); // 不到一万照写四位数字，放得下
    expect(compactTokens(10000)).toBe('1万');
    expect(compactTokens(300000)).toBe('30万');
    expect(compactTokens(1000000)).toBe('100万');
    expect(compactTokens(200000000)).toBe('2亿');
  });

  it('keeps one decimal below 10万 so a 1.5万 step is not rounded away', () => {
    expect(compactTokens(15000)).toBe('1.5万');
  });
});

describe('formatCost', () => {
  it('shows 元 with two decimals, more precision for tiny amounts', () => {
    expect(formatCost(1.2345)).toBe('¥1.23');
    expect(formatCost(0.0031)).toBe('¥0.0031');
    expect(formatCost(0, 'USD')).toBe('$0.00');
  });

  it('renders unknown cost as — rather than 0 元', () => {
    expect(formatCost(null)).toBe('—');
    expect(formatCost(undefined)).toBe('—');
  });
});

describe('cacheHitRate', () => {
  it('divides cached by prompt tokens', () => {
    expect(cacheHitRate({ promptTokens: 100, cachedTokens: 40 } as never)).toBeCloseTo(0.4);
  });

  it('returns null when there is no input to divide by', () => {
    expect(cacheHitRate({ promptTokens: 0, cachedTokens: 0 } as never)).toBeNull();
    expect(cacheHitRate(null)).toBeNull();
  });

  it('clamps a provider reporting more cached than prompt tokens', () => {
    expect(cacheHitRate({ promptTokens: 100, cachedTokens: 300 } as never)).toBe(1);
  });
});

describe('sourceLabel', () => {
  it('translates known keys and passes through unknown ones', () => {
    expect(sourceLabel('desktop')).toBe('桌宠聊天');
    expect(sourceLabel('qq')).toBe('QQ 消息');
    expect(sourceLabel('something_new')).toBe('something_new');
    expect(sourceLabel('')).toBe('其它');
  });
});

describe('usageSeriesValues', () => {
  const stats = {
    series: [
      { day: '2026-09-01', calls: 1, promptTokens: 10, completionTokens: 2, cachedTokens: 0, reasoningTokens: 0, cost: 0.5 },
      { day: '2026-09-02', calls: 2, promptTokens: 20, completionTokens: 4, cachedTokens: 5, reasoningTokens: 1, cost: null },
    ],
  } as unknown as UsageStats;

  it('reads a column of the series', () => {
    expect(usageSeriesValues(stats, 'promptTokens')).toEqual([10, 20]);
    expect(usageSeriesValues(stats, 'calls')).toEqual([1, 2]);
  });

  it('turns a null cost into 0 so the chart can still draw the day', () => {
    expect(usageSeriesValues(stats, 'cost')).toEqual([0.5, 0]);
  });

  it('returns nothing without stats', () => {
    expect(usageSeriesValues(null, 'calls')).toEqual([]);
  });
});

describe('costNote', () => {
  it('mentions unpriced and estimated calls so the total is not read as exact', () => {
    const stats = {
      totals: { unpricedCalls: 3, estimatedCalls: 1 },
    } as unknown as UsageStats;
    const note = costNote(stats);
    expect(note).toContain('3 次调用没有匹配的模型单价');
    expect(note).toContain('1 次为本地估算');
  });

  it('stays empty when every call is priced and measured', () => {
    const stats = { totals: { unpricedCalls: 0, estimatedCalls: 0 } } as unknown as UsageStats;
    expect(costNote(stats)).toBe('');
    expect(costNote(null)).toBe('');
  });
});
