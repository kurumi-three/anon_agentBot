import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { ArtifactCard } from './ArtifactPanel';
import { emptyArtifacts, mergeArtifacts, mergeArtifactEvent, artifactStatus, isTextArtifact, contentFailureMessage } from '../lib/artifacts';
import type { Artifact } from '../types';

const item: Artifact = { id: 'one', sequence: 1, session_id: 's', execution_id: 'tool-1', path: 'deliverables/guide.md',
  workspace_root: 'C:/project', sha256: 'a'.repeat(64), size_bytes: 32, mtime_ns: 1, created_at: 'now', verification: {} };
describe('file delivery evidence', () => {
  it('shows unverified state without a pass claim or executable file link', () => {
    const html = renderToStaticMarkup(createElement(ArtifactCard, { item, bridge: null }));
    expect(html).toContain('尚未核实'); expect(html).toContain('tool-1');
    expect(html).toContain('核实当前文件'); expect(html).toContain('查看来源工具'); expect(html).toContain('查看内容');
    expect(html).not.toContain('href=');
    expect(artifactStatus({ ...item, verification: { status: 'matches' } })).toBe('上次核实一致');
  });
  it('offers content reading only for plain text files and explains refusals', () => {
    expect(isTextArtifact(item)).toBe(true);
    expect(isTextArtifact({ ...item, path: 'study/数学/第一章.TXT' })).toBe(true);
    expect(isTextArtifact({ ...item, path: 'deliverables/report.pdf' })).toBe(false);
    const html = renderToStaticMarkup(createElement(ArtifactCard, { item: { ...item, path: 'deliverables/report.pdf' }, bridge: null }));
    expect(html).not.toContain('查看内容');
    expect(contentFailureMessage('changed')).toContain('不是交付时的内容');
    expect(contentFailureMessage('not_text')).toContain('文本文件');
    expect(contentFailureMessage('unknown_reason')).toContain('未确认');
  });
  it('escapes file paths supplied by tools', () => {
    const html = renderToStaticMarkup(createElement(ArtifactCard, { item: { ...item, path: '<img src=x onerror=alert(1)>' }, bridge: null }));
    expect(html).not.toContain('<img'); expect(html).toContain('&lt;img');
  });
  it('merges pages without losing newer checks or crossing sessions', () => {
    const current = { ...emptyArtifacts('s'), items: [{ ...item, verification: { status: 'changed', checkedAt: '2026-09-20' } }], total: 1 };
    const incoming = { ...emptyArtifacts('s'), items: [{ ...item, verification: { status: 'matches', checkedAt: '2026-09-19' } }], total: 1 };
    expect(mergeArtifacts(current, incoming).items[0].verification.status).toBe('changed');
    expect(mergeArtifacts(current, { ...incoming, sessionId: 'other' })).toEqual(current);
    expect(mergeArtifacts(current, incoming).items).toHaveLength(1);
  });
  it('an old file check event cannot jump the pagination frontier or double count it', () => {
    const recent = { ...emptyArtifacts('s'), items: [{ ...item, id: 'latest', sequence: 51 }], total: 51, hasMore: true, nextBefore: 51 };
    const withOld = mergeArtifactEvent(recent, item);
    expect(withOld.nextBefore).toBe(51);
    expect(withOld.total).toBe(51);
    expect(withOld.hasMore).toBe(true);
    expect(mergeArtifactEvent(withOld, item).total).toBe(51);
  });
});
