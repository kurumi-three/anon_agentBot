// 主桌宠最终交付的 summary：按「结论/关键依据/风险取舍/下一步」柔性切段。
// 与 Python 侧 decision_cards 的四段关键词约定保持一致,别单方面改。

export type SummarySection = { label: string; body: string };

const SUMMARY_KEYS: Array<{ label: string; patterns: string[] }> = [
  { label: '结论', patterns: ['结论', '总结', '交付'] },
  { label: '关键依据', patterns: ['关键依据', '依据', '理由', '要点'] },
  { label: '风险 / 取舍', patterns: ['风险', '取舍', '权衡', '注意'] },
  { label: '下一步', patterns: ['下一步', '后续', '行动', '建议'] },
];

export function parseSummary(text: string): SummarySection[] {
  const raw = (text || '').trim();
  if (!raw) return [];
  const lines = raw.split(/\n+/);
  const sections: SummarySection[] = [];
  let current: SummarySection | null = null;

  const matchKey = (line: string): string | null => {
    const head = line.replace(/^[\s\-*#>0-9.、)）]+/, '').slice(0, 12);
    for (const key of SUMMARY_KEYS) {
      for (const p of key.patterns) {
        // 形如「结论：xxx」「**结论**」「结论 -」
        if (head.startsWith(p)) return key.label;
      }
    }
    return null;
  };

  for (const line of lines) {
    const key = matchKey(line);
    if (key) {
      const rest = line.replace(/^[\s\-*#>0-9.、)）]+/, '').replace(/^[^：:]*[：:]\s*/, '');
      current = { label: key, body: rest.trim() };
      sections.push(current);
    } else if (current) {
      current.body += (current.body ? '\n' : '') + line.trim();
    }
  }

  if (!sections.length) return [{ label: '结论', body: raw }];
  return sections.filter((s) => s.body);
}
