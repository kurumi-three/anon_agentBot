/**
 * 用量页的纯计算与展示格式化。
 *
 * 与 lib/stats.ts 同样的理由放在 lib/：这个仓库的 vitest 跑 src/**.test.ts 且没有
 * jsdom，组件测不了，所以能算的都抽成纯函数。
 */
import type { UsageBucket, UsageStats } from '../types';

/** token 数显示：过万换算成「万」，避免一长串数字读不出量级。 */
export function formatTokens(value: number | null | undefined): string {
  const number = Number(value ?? 0);
  if (!Number.isFinite(number)) return '—';
  if (number >= 1e8) return `${(number / 1e8).toFixed(2)} 亿`;
  if (number >= 1e4) return `${(number / 1e4).toFixed(number >= 1e5 ? 1 : 2)} 万`;
  return String(Math.round(number));
}

/** 花费显示。null 是「没有单价、算不出来」，不是 0 元，必须显示成「—」。 */
export function formatCost(value: number | null | undefined, currency = 'CNY'): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  const symbol = currency === 'USD' ? '$' : '¥';
  if (value > 0 && value < 0.01) return `${symbol}${value.toFixed(4)}`;
  return `${symbol}${value.toFixed(2)}`;
}

/** 命中率只读这三项：桌面空间与管理后台的用量行都带着它们。 */
type CacheFields = Pick<UsageBucket, 'promptTokens' | 'cachedTokens'> & { cacheInputTokens?: number };

/** 仅计算有缓存报告的请求；旧接口缺少覆盖字段时兼容原输入口径。 */
export function cacheHitRate(bucket: CacheFields | null | undefined): number | null {
  const prompt = Number(bucket?.cacheInputTokens ?? bucket?.promptTokens ?? 0);
  if (prompt <= 0) return null;
  const cached = Number(bucket?.cachedTokens ?? 0);
  return Math.max(0, Math.min(1, cached / prompt));
}

/**
 * 命中率写成百分比，与 magpie 的 hitPct 一致：平时取整；只有取整会显示成
 * 100% 或 0%、而实际不是全中或全没中时，才多给一到两位小数。
 */
export function formatPercent(rate: number): string {
  let digits = 0;
  let text = (100 * rate).toFixed(digits);
  while (digits < 2 && rate > 0 && rate < 1 && (Number(text) >= 100 || Number(text) <= 0)) {
    text = (100 * rate).toFixed(++digits);
  }
  if (rate < 1 && Number(text) >= 100) text = '99.99';
  else if (rate > 0 && Number(text) <= 0) text = '0.01';
  return `${text}%`;
}

type ServedFields = { swappedCalls?: number; servedCalls?: number; servedAs?: { model: string; calls: number }[]; servedNames?: { model: string; calls: number }[] };

/**
 * 回复里自报的模型名，例如「实际回答：deepseek-ai/DeepSeek-V4.1-Flash-1017」；
 * 不论是否被换都显示。没有任何回复报过模型名（旧记录、或服务不报）时为空。
 */
export function servedNote(row: ServedFields | null | undefined): string {
  const names = (row?.servedNames || []).map(item => item.model).filter(Boolean);
  if (!names.length) return '';
  return `实际回答：${names.slice(0, 2).join('、')}${names.length > 2 ? ' 等' : ''}`;
}

/** 悬停提示：每个自报模型名各回答了几次。 */
export function servedTitle(row: ServedFields | null | undefined): string {
  return (row?.servedNames || []).map(item => `${item.model}：${item.calls} 次`).join('；');
}

/**
 * 回复里的模型和请求的不一样时的提示，例如「3/40 次实际由 gpt-4o-mini 回答」；
 * 没有被换过、或旧记录没存回复模型时为空。
 */
export function swapNote(row: ServedFields | null | undefined): string {
  const swappedCalls = Number(row?.swappedCalls || 0);
  if (swappedCalls <= 0) return '';
  const names = (row?.servedAs || []).map(item => item.model).filter(Boolean);
  const shown = names.slice(0, 2).join('、') + (names.length > 2 ? ' 等' : '');
  return `${swappedCalls}/${Number(row?.servedCalls || 0)} 次实际由 ${shown || '其他模型'} 回答`;
}

/** 命中率的显示文字；没有可计算的输入时为「未报告」。 */
export function formatHitRate(bucket: CacheFields | null | undefined): string {
  const rate = cacheHitRate(bucket);
  return rate === null ? '未报告' : formatPercent(rate);
}

/** 纵轴刻度的紧凑写法：轴宽只有几十像素，「300000」会被裁掉，写成「30万」。 */
export function compactTokens(value: number): string {
  if (!Number.isFinite(value)) return '';
  if (value >= 1e8) return `${Math.round(value / 1e8)}亿`;
  if (value >= 1e4) {
    const wan = value / 1e4;
    // 10 万以内保留一位小数，否则 0.5 万会被四舍五入成 1 万
    return `${wan >= 10 ? Math.round(wan) : Number(wan.toFixed(1))}万`;
  }
  return String(Math.round(value));
}

/** 调用来源的中文名。后端只存英文键，展示时在这里翻译。 */
export const SOURCE_LABELS: Record<string, string> = {
  chat: '聊天',
  desktop: '桌宠聊天',
  qq: 'QQ 消息',
  task: '空间委托',
  diary: '日记生成',
  memory: '记忆提炼',
  study: '项目精读',
  evaluation: '自动验收',
  review: '子任务审查',
  compaction: '上下文压缩',
  skill: '技能审查',
  automation: '游戏解说',
  vision: '屏幕感知',
  other: '其它',
};

export function sourceLabel(source: string): string {
  if (source === 'qq_emoji_classification') return 'QQ 表情分类';
  const key = String(source || '').trim();
  return SOURCE_LABELS[key] || key || '其它';
}

/** 一条折线序列的取值。 */
export function usageSeriesValues(
  stats: UsageStats | null,
  key: 'promptTokens' | 'completionTokens' | 'cachedTokens' | 'calls' | 'cost',
): number[] {
  if (!stats) return [];
  return stats.series.map((bucket) => {
    const value = bucket[key];
    return typeof value === 'number' && Number.isFinite(value) ? value : 0;
  });
}

/** 按模型/来源取最靠前的一行；分组表用它做「其它」合并的阈值判断。 */
export function topRows<T extends UsageBucket>(rows: T[], limit: number): T[] {
  return [...rows].slice(0, Math.max(0, limit));
}

/** 总花费上的悬停说明：价从哪来、什么时候的、汇率多少。 */
type PricedReport = Pick<UsageStats, 'prices'> & {
  totals: { calls: number; unpricedCalls: number; listPricedCalls?: number };
};

export function priceTitle(stats: PricedReport | null): string {
  const prices = stats?.prices;
  if (!prices) return '';
  const day = prices.fetchedAt ? prices.fetchedAt.slice(0, 10) : '未知';
  const rate = `${prices.rateLearnt ? '' : '约'}1 美元 = ${prices.cnyPerUsd.toFixed(2)} 元${prices.rateLearnt ? '' : '（还没取到汇率）'}`;
  const typed = Number(stats?.totals.listPricedCalls ?? 0) < Number(stats?.totals.calls ?? 0) - Number(stats?.totals.unpricedCalls ?? 0)
    ? '；自己填了单价的服务按你填的算' : '';
  return `按模型原厂在 models.dev 公布的价格估算（价表 ${day}），${rate}${typed}。中转站实际收费以它的账单为准。`;
}

/** 花费的口径说明：有没有未定价的调用，决定要不要提示「显示的是部分花费」。 */
export function costNote(stats: UsageStats | null, currency = 'CNY'): string {
  if (!stats) return '';
  const unpriced = Number(stats.totals.unpricedCalls || 0);
  const estimated = Number(stats.totals.estimatedCalls || 0);
  const parts: string[] = [];
  if (unpriced > 0) {
    parts.push(`${unpriced} 次调用找不到模型标价，未计入花费`);
  }
  if (estimated > 0) {
    parts.push(`${estimated} 次为本地估算（仅统计文字和工具描述，不含图片或未收到的推理内容）`);
  }
  if (!parts.length) return '';
  void currency;
  return parts.join('；') + '。';
}
