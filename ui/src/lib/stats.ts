/**
 * 仪表盘的纯计算。
 *
 * 放在 lib/ 是为了能被测试覆盖——这个仓库的 vitest 跑的是 `src/**\/*.test.ts`
 * 且没有 jsdom，所以任何依赖 DOM 的东西都测不了。折线图的坐标计算因此
 * 全部抽成纯函数，组件只负责把结果画成 <path>。
 */
import type { DashboardStats, StatsDayBucket, StatsToolRow } from '../types';

/** 折线图用的归一化点，x/y 都在 0..1，组件再乘画布尺寸。 */
export type ChartPoint = { x: number; y: number };

/** 把一条序列归一化到 0..1 的坐标系。
 *
 *  全是 0 时返回一条贴底的平线（而不是 NaN）——空数据的新装用户会走到这里。
 */
export function normalizeSeries(values: number[]): ChartPoint[] {
  if (values.length === 0) return [];
  if (values.length === 1) return [{ x: 0.5, y: 0 }];
  const max = Math.max(...values);
  const span = max > 0 ? max : 1;
  return values.map((value, index) => ({
    x: index / (values.length - 1),
    y: value / span,
  }));
}

/** 归一化点 → SVG path 的 d 属性。y 轴翻转（SVG 原点在左上）。 */
export function toPath(points: ChartPoint[], width: number, height: number): string {
  if (points.length === 0) return '';
  return points
    .map((point, index) => {
      const x = point.x * width;
      const y = height - point.y * height;
      return `${index === 0 ? 'M' : 'L'}${x.toFixed(2)},${y.toFixed(2)}`;
    })
    .join(' ');
}

/** 折线要填成面积（画渐变背景）时用的闭合 path。 */
export function toAreaPath(points: ChartPoint[], width: number, height: number): string {
  const line = toPath(points, width, height);
  if (!line) return '';
  return `${line} L${width},${height} L0,${height} Z`;
}

/** 纵轴刻度：取「好看」的整数值，避免出现 3.33 这种刻度。 */
export function axisTicks(maxValue: number, count = 4): number[] {
  if (maxValue <= 0) return [0];
  const rough = maxValue / count;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const normalized = rough / magnitude;
  const step = (normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 5 ? 5 : 10) * magnitude;
  const ticks: number[] = [];
  for (let value = 0; value <= maxValue + step / 2; value += step) {
    ticks.push(Math.round(value));
  }
  return ticks;
}

/** 通过率。分母为 0 时返回 null，由界面显示「—」而不是误导性的 0%。 */
export function acceptanceRate(stats: DashboardStats | null): number | null {
  const evaluations = stats?.evaluations;
  if (!evaluations) return null;
  const decided = evaluations.accepted + evaluations.rejected;
  if (decided <= 0) return null;
  return evaluations.accepted / decided;
}

/** 工具失败率。无调用时返回 null。 */
export function toolFailureRate(stats: DashboardStats | null): number | null {
  const totals = stats?.totals;
  if (!totals || totals.toolCalls <= 0) return null;
  return totals.toolFailures / totals.toolCalls;
}

/** 百分比显示。null → 「—」，避免把「没有数据」渲染成 0%。 */
export function formatPercent(value: number | null): string {
  if (value === null || Number.isNaN(value)) return '—';
  return `${Math.round(value * 100)}%`;
}

/** 耗时显示：null → 「—」，毫秒转秒便于阅读。 */
export function formatDuration(ms: number | null): string {
  if (ms === null || Number.isNaN(ms)) return '—';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

/** 从序列里取某个字段，供 normalizeSeries 使用。 */
export function seriesValues(
  stats: DashboardStats | null,
  key: keyof Omit<StatsDayBucket, 'day'>,
): number[] {
  if (!stats) return [];
  return stats.series.map((bucket) => Number(bucket[key]) || 0);
}

/** 工具排行榜按失败数排序（失败优先于调用量——那是更需要看的东西）。 */
export function sortToolsByFailures(tools: StatsToolRow[]): StatsToolRow[] {
  return [...tools].sort((a, b) => b.failures - a.failures || b.runs - a.runs);
}

/** 横轴标签：只显示首尾和中间，避免 14 个日期挤在一起。 */
export function axisLabels(days: string[], maxLabels = 4): Array<{ index: number; label: string }> {
  if (days.length === 0) return [];
  if (days.length <= maxLabels) {
    return days.map((label, index) => ({ index, label: label.slice(5) }));
  }
  const step = (days.length - 1) / (maxLabels - 1);
  return Array.from({ length: maxLabels }, (_, slot) => {
    const index = Math.round(slot * step);
    return { index, label: days[index].slice(5) };
  });
}
