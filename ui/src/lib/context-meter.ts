export type ContextMeterState = {
  estimatedTokens: number;
  contextWindow?: number;
  percent?: number;
  tone: 'ok' | 'warn' | 'high';
  label: string;
};

/** Rough bilingual token estimate matching server heuristic (~1.5 CJK chars / ~4 Latin chars per token). */
export function estimateTextTokens(text: string): number {
  if (!text) return 0;
  let cjk = 0;
  let other = 0;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0x3000 && code <= 0x9fff) cjk += 1;
    else other += 1;
  }
  return Math.ceil(cjk / 1.5 + other / 4);
}

export function formatCompactTokens(tokens: number): string {
  const n = Math.max(0, Math.round(tokens));
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n % 1_000_000 === 0 ? 0 : 1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 100_000 ? 0 : 1)}K`;
  return String(n);
}

export function computeContextMeter(
  texts: Array<string | undefined>,
  contextWindow?: number,
): ContextMeterState | null {
  let total = 0;
  let count = 0;
  for (const text of texts) {
    if (!text) continue;
    total += estimateTextTokens(text) + 12;
    count += 1;
  }
  if (count === 0) return null;
  if (contextWindow && contextWindow > 0) {
    const ratio = total / contextWindow;
    const percent = Math.min(100, Math.max(1, Math.round(ratio * 100)));
    const tone = ratio >= 0.85 ? 'high' : ratio >= 0.7 ? 'warn' : 'ok';
    return {
      estimatedTokens: total,
      contextWindow,
      percent,
      tone,
      label: `上下文 ~${formatCompactTokens(total)} / ${formatCompactTokens(contextWindow)} (${percent}%)`,
    };
  }
  return {
    estimatedTokens: total,
    tone: 'ok',
    label: `上下文 ~${formatCompactTokens(total)} tokens`,
  };
}
