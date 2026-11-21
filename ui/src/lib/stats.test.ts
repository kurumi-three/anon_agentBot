import { describe, expect, it } from 'vitest';
import {
  acceptanceRate,
  axisLabels,
  axisTicks,
  formatDuration,
  formatPercent,
  normalizeSeries,
  seriesValues,
  sortToolsByFailures,
  toAreaPath,
  toPath,
  toolFailureRate,
} from './stats';
import type { DashboardStats } from '../types';

function makeStats(overrides: Partial<DashboardStats> = {}): DashboardStats {
  return {
    generatedAt: '2026-09-23T10:00:00+08:00',
    days: 3,
    totals: { sessions: 2, messages: 6, toolCalls: 4, toolFailures: 1, evaluations: 2 },
    series: [
      { day: '2026-09-21', sessions: 0, messages: 0, toolCalls: 0, toolFailures: 0 },
      { day: '2026-09-22', sessions: 1, messages: 2, toolCalls: 4, toolFailures: 1 },
      { day: '2026-09-23', sessions: 1, messages: 4, toolCalls: 0, toolFailures: 0 },
    ],
    tools: [],
    evaluations: { accepted: 2, rejected: 0, blocked: 0, evaluating: 0, total: 2 },
    ...overrides,
  };
}

describe('normalizeSeries', () => {
  it('归一化到 0..1 且首尾贴边', () => {
    const points = normalizeSeries([0, 5, 10]);
    expect(points[0]).toEqual({ x: 0, y: 0 });
    expect(points[2]).toEqual({ x: 1, y: 1 });
    expect(points[1].y).toBeCloseTo(0.5);
  });

  it('全 0 时给出贴底平线而不是 NaN', () => {
    const points = normalizeSeries([0, 0, 0]);
    expect(points.every((p) => p.y === 0)).toBe(true);
    expect(points.every((p) => Number.isFinite(p.x) && Number.isFinite(p.y))).toBe(true);
  });

  it('空数组返回空', () => {
    expect(normalizeSeries([])).toEqual([]);
  });

  it('单点不除零', () => {
    const points = normalizeSeries([7]);
    expect(points).toHaveLength(1);
    expect(Number.isFinite(points[0].y)).toBe(true);
  });

  it('负值不会产生越界坐标（数据异常时的兜底）', () => {
    const points = normalizeSeries([-5, 10]);
    expect(points.every((p) => Number.isFinite(p.y))).toBe(true);
  });
});

describe('toPath / toAreaPath', () => {
  it('生成合法的 SVG path，且 y 轴翻转', () => {
    const path = toPath([{ x: 0, y: 0 }, { x: 1, y: 1 }], 100, 50);
    // y=0 应是画布底部（50），y=1 应是顶部（0）
    expect(path).toBe('M0.00,50.00 L100.00,0.00');
  });

  it('空点集返回空串而不是 "M"', () => {
    expect(toPath([], 100, 50)).toBe('');
    expect(toAreaPath([], 100, 50)).toBe('');
  });

  it('面积路径是闭合的', () => {
    const area = toAreaPath([{ x: 0, y: 0.5 }, { x: 1, y: 1 }], 100, 50);
    expect(area.endsWith('Z')).toBe(true);
    expect(area).toContain('L100,50');
  });
});

describe('axisTicks', () => {
  it('取整数值刻度', () => {
    const ticks = axisTicks(10);
    expect(ticks[0]).toBe(0);
    expect(ticks.every((t) => Number.isInteger(t))).toBe(true);
    expect(Math.max(...ticks)).toBeGreaterThanOrEqual(10);
  });

  it('无数据时只有 0 一个刻度', () => {
    expect(axisTicks(0)).toEqual([0]);
    expect(axisTicks(-3)).toEqual([0]);
  });

  it('刻度递增', () => {
    const ticks = axisTicks(37);
    expect([...ticks].sort((a, b) => a - b)).toEqual(ticks);
  });
});

describe('acceptanceRate', () => {
  it('已定论时给出通过率', () => {
    expect(acceptanceRate(makeStats())).toBe(1);
  });

  it('没有已定论的验收返回 null（而非 0%）', () => {
    const stats = makeStats({
      evaluations: { accepted: 0, rejected: 0, blocked: 0, evaluating: 3, total: 3 },
    });
    expect(acceptanceRate(stats)).toBeNull();
  });

  it('stats 为 null 时返回 null', () => {
    expect(acceptanceRate(null)).toBeNull();
  });

  it('blocked 不计入分母', () => {
    const stats = makeStats({
      evaluations: { accepted: 1, rejected: 1, blocked: 5, evaluating: 0, total: 7 },
    });
    expect(acceptanceRate(stats)).toBe(0.5);
  });
});

describe('toolFailureRate', () => {
  it('按调用数算失败率', () => {
    expect(toolFailureRate(makeStats())).toBe(0.25);
  });

  it('没有调用时返回 null', () => {
    const stats = makeStats({
      totals: { sessions: 0, messages: 0, toolCalls: 0, toolFailures: 0, evaluations: 0 },
    });
    expect(toolFailureRate(stats)).toBeNull();
  });
});

describe('format helpers', () => {
  it('null 渲染成破折号而不是 0', () => {
    expect(formatPercent(null)).toBe('—');
    expect(formatDuration(null)).toBe('—');
  });

  it('百分比四舍五入', () => {
    expect(formatPercent(0.666)).toBe('67%');
    expect(formatPercent(0)).toBe('0%');
  });

  it('耗时按量级换单位', () => {
    expect(formatDuration(120)).toBe('120ms');
    expect(formatDuration(2500)).toBe('2.5s');
  });
});

describe('seriesValues', () => {
  it('取出指定字段', () => {
    expect(seriesValues(makeStats(), 'toolCalls')).toEqual([0, 4, 0]);
  });

  it('null 安全', () => {
    expect(seriesValues(null, 'messages')).toEqual([]);
  });

  it('字段缺失按 0 处理', () => {
    const stats = makeStats({
      series: [{ day: '2026-09-23' } as never],
    });
    expect(seriesValues(stats, 'messages')).toEqual([0]);
  });
});

describe('sortToolsByFailures', () => {
  it('失败多的排前面', () => {
    const sorted = sortToolsByFailures([
      { toolName: 'a', runs: 100, failures: 0, avgDurationMs: 1 },
      { toolName: 'b', runs: 2, failures: 5, avgDurationMs: 1 },
    ]);
    expect(sorted[0].toolName).toBe('b');
  });

  it('失败数相同时按调用量', () => {
    const sorted = sortToolsByFailures([
      { toolName: 'a', runs: 2, failures: 1, avgDurationMs: 1 },
      { toolName: 'b', runs: 9, failures: 1, avgDurationMs: 1 },
    ]);
    expect(sorted[0].toolName).toBe('b');
  });

  it('不改原数组', () => {
    const input = [
      { toolName: 'a', runs: 1, failures: 0, avgDurationMs: 1 },
      { toolName: 'b', runs: 1, failures: 9, avgDurationMs: 1 },
    ];
    sortToolsByFailures(input);
    expect(input[0].toolName).toBe('a');
  });
});

describe('axisLabels', () => {
  it('少量日期全部显示', () => {
    const labels = axisLabels(['2026-09-21', '2026-09-22']);
    expect(labels).toHaveLength(2);
    expect(labels[0].label).toBe('09-21');
  });

  it('多日期抽稀到指定数量', () => {
    const days = Array.from({ length: 14 }, (_, i) => `2026-09-${String(i + 1).padStart(2, '0')}`);
    const labels = axisLabels(days, 4);
    expect(labels).toHaveLength(4);
    expect(labels[0].index).toBe(0);
    expect(labels[labels.length - 1].index).toBe(13);
  });

  it('空数组返回空', () => {
    expect(axisLabels([])).toEqual([]);
  });
});
