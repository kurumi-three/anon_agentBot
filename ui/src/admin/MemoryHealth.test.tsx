import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryHealth } from './MemoryHealth';

describe('memory status', () => {
  it('shows coverage, saved summaries and available acceleration', () => {
    const html = renderToStaticMarkup(<MemoryHealth data={{ episodes: 3500, embedded: 3400, pending: 100, summaries: 7, backend: 'faiss-hnsw', faissAvailable: true }} />);
    expect(html).toContain('3500 条对话记忆');
    expect(html).toContain('3400 条');
    expect(html).toContain('7 个会话摘要');
    expect(html).toContain('FAISS / HNSW');
  });
  it('explains the complete scan when acceleration is unavailable', () => {
    const html = renderToStaticMarkup(<MemoryHealth data={{ episodes: 0, embedded: 0, pending: 0, summaries: 0, backend: 'exact', faissAvailable: false }} />);
    expect(html).toContain('完整向量扫描');
    expect(html).toContain('未包含 FAISS');
  });
});
