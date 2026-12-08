import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { ArtifactCard, ArtifactPanel, ProducedFilesRow, TurnDeliverables } from './ArtifactPanel';
import { buildSandboxSrcDoc } from './SandboxWidget';
import {
  artifactExtLabel,
  cardDescription,
  contentFailureMessage,
  emptyArtifacts,
  formatArtifactSize,
  isPresentedArtifact,
  isPreviewableHtmlArtifact,
  isSafeOpenArtifact,
  isTextArtifact,
  mergeArtifactEvent,
  mergeArtifacts,
  openFailureMessage,
} from '../lib/artifacts';
import type { Artifact } from '../types';

const presentedItem: Artifact = {
  id: 'one',
  sequence: 1,
  session_id: 's',
  execution_id: 'tool-1',
  turn_id: 'turn-1',
  tool_name: 'present',
  presented: true,
  path: 'deliverables/guide.md',
  workspace_root: 'C:/project',
  sha256: 'a'.repeat(64),
  size_bytes: 2048,
  mtime_ns: 1,
  created_at: 'now',
  description: '项目安装与启动指南（Markdown）',
  verification: {},
};

const editedItem: Artifact = {
  ...presentedItem,
  id: 'two',
  sequence: 2,
  tool_name: 'write_file',
  presented: false,
  description: '',
  path: 'src/todo.py',
};

describe('deliverables UI (DeepSeek Harness 1:1)', () => {
  it('renders single-row 60px capsule card with SVG icon, trimmed description and split [打开 | ▾] button without outer header or hash clutter', () => {
    const html = renderToStaticMarkup(createElement(ArtifactCard, { item: presentedItem, bridge: null }));
    expect(html).toContain('dsh-file-card');
    expect(html).toContain('guide.md');
    expect(html).toContain('项目安装与启动指南');
    expect(html).not.toContain('（Markdown）');
    expect(html).toContain('dsh-split-open');
    expect(html).toContain('打开');
    expect(html).toContain('的更多文件操作');
    expect(html).not.toContain('href=');
    expect(html).not.toContain('SHA-256');
    expect(html).not.toContain('尚未核实');
  });

  it('separates ordinary file mutations into lightweight 本轮文件改动 chips vs presented cards', () => {
    expect(isPresentedArtifact(presentedItem)).toBe(true);
    expect(isPresentedArtifact(editedItem)).toBe(false);
    expect(cardDescription('待办脚本 (v1)', 'PY')).toBe('待办脚本');

    const html = renderToStaticMarkup(createElement(TurnDeliverables, {
      items: [editedItem, presentedItem],
      bridge: null,
    }));
    expect(html).toContain('本轮文件改动');
    expect(html).toContain('todo.py');
    expect(html).toContain('data-produced-files-row');
    expect(html).toContain('data-presented-files-row');
    expect(html).toContain('guide.md');
    expect(html).not.toContain('交付文件 ·');
  });

  it('distinguishes inline-readable text/code, safe-open documents, and unsafe script primary actions', () => {
    expect(isTextArtifact(presentedItem)).toBe(true);
    expect(isTextArtifact({ ...presentedItem, path: 'study/数学/第一章.TXT' })).toBe(true);
    expect(isTextArtifact({ ...presentedItem, path: 'src/app.py' })).toBe(true);
    expect(isTextArtifact({ ...presentedItem, path: 'deliverables/report.pdf' })).toBe(false);

    expect(isSafeOpenArtifact({ ...presentedItem, path: 'deliverables/report.pdf' })).toBe(true);
    expect(isSafeOpenArtifact({ ...presentedItem, path: 'scripts/deploy.ps1' })).toBe(false);
    expect(isSafeOpenArtifact({ ...presentedItem, path: 'bin/setup.exe' })).toBe(false);

    const pdfHtml = renderToStaticMarkup(createElement(ArtifactCard, {
      item: { ...presentedItem, path: 'deliverables/report.pdf', description: '' },
      bridge: null,
    }));
    expect(pdfHtml).toContain('>打开<');
    expect(pdfHtml).toContain('PDF · 2.0 KB');

    const exeHtml = renderToStaticMarkup(createElement(ArtifactCard, {
      item: { ...presentedItem, path: 'bin/setup.exe', description: '' },
      bridge: null,
    }));
    expect(exeHtml).toContain('>定位<');

    expect(formatArtifactSize(512)).toBe('512 B');
    expect(artifactExtLabel('deliverables/guide.markdown')).toBe('MD');
    expect(contentFailureMessage('changed')).toContain('更新');
    expect(contentFailureMessage('not_text')).toContain('内联读取');
    expect(openFailureMessage('unsafe_extension')).toContain('定位文件');
  });

  it('escapes file paths supplied by tools in both presented cards and produced chips', () => {
    const xssCard = renderToStaticMarkup(createElement(ArtifactCard, {
      item: { ...presentedItem, path: '<img src=x onerror=alert(1)>' },
      bridge: null,
    }));
    expect(xssCard).not.toContain('<img');
    expect(xssCard).toContain('&lt;img');

    const xssRow = renderToStaticMarkup(createElement(ProducedFilesRow, {
      items: [{ ...editedItem, path: '<img src=x onerror=alert(1)>' }],
      bridge: null,
    }));
    expect(xssRow).not.toContain('<img');
    expect(xssRow).toContain('&lt;img');
  });

  it('collapses beyond 4 presented cards with 全部 N 个文件 toggle and excludes turn-anchored items from fallback panel', () => {
    const items = Array.from({ length: 6 }, (_, index) => ({
      ...presentedItem,
      id: `item-${index + 1}`,
      sequence: index + 1,
      path: `deliverables/file-${index + 1}.md`,
    }));
    const html = renderToStaticMarkup(createElement(TurnDeliverables, {
      items,
      bridge: null,
    }));
    expect(html).toContain('file-1.md');
    expect(html).toContain('file-4.md');
    expect(html).not.toContain('file-5.md');
    expect(html).toContain('全部 6 个文件');

    const emptyFallback = renderToStaticMarkup(createElement(ArtifactPanel, {
      page: { sessionId: 's', items: [presentedItem], total: 1, hasMore: false, nextBefore: 1 },
      bridge: null,
      loading: false,
      error: '',
      loadMore: () => undefined,
      retry: () => undefined,
      excludeTurnIds: new Set(['turn-1']),
    }));
    expect(emptyFallback).toBe('');
  });

  it('merges pages without losing newer checks or crossing sessions, and updates re-presented files', () => {
    const current = { ...emptyArtifacts('s'), items: [{ ...presentedItem, verification: { status: 'changed', checkedAt: '2026-09-20' } }], total: 1 };
    const incoming = { ...emptyArtifacts('s'), items: [{ ...presentedItem, verification: { status: 'matches', checkedAt: '2026-09-19' } }], total: 1 };
    expect(mergeArtifacts(current, incoming).items[0].verification.status).toBe('changed');
    expect(mergeArtifacts(current, { ...incoming, sessionId: 'other' })).toEqual(current);
    expect(mergeArtifacts(current, incoming).items).toHaveLength(1);

    const updatedByPresent = { ...emptyArtifacts('s'), items: [{ ...presentedItem, sequence: 3, description: '更新版说明' }], total: 1 };
    expect(mergeArtifacts(current, updatedByPresent).items[0].description).toBe('更新版说明');
  });

  it('an old file event cannot jump the pagination frontier or double count it', () => {
    const recent = { ...emptyArtifacts('s'), items: [{ ...presentedItem, id: 'latest', sequence: 51 }], total: 51, hasMore: true, nextBefore: 51 };
    const withOld = mergeArtifactEvent(recent, presentedItem);
    expect(withOld.nextBefore).toBe(51);
    expect(withOld.total).toBe(51);
    expect(withOld.hasMore).toBe(true);
    expect(mergeArtifactEvent(withOld, presentedItem).total).toBe(51);
  });

  it('offers isolated sandbox preview hint for delivered html and svg files', () => {
    expect(isPreviewableHtmlArtifact(presentedItem)).toBe(false);
    expect(isPreviewableHtmlArtifact({ ...presentedItem, path: 'deliverables/dashboard.html' })).toBe(true);
    expect(isPreviewableHtmlArtifact({ ...presentedItem, path: 'deliverables/chart.SVG' })).toBe(true);
    const html = renderToStaticMarkup(createElement(ArtifactCard, {
      item: { ...presentedItem, path: 'deliverables/dashboard.html' },
      bridge: null,
    }));
    expect(html).toContain('点击预览页面');
    const srcDoc = buildSandboxSrcDoc('<div>Card</div>', true, 'frame-1');
    expect(srcDoc).toContain("default-src 'none'");
    expect(srcDoc).toContain('--w-bg:#171923');
    expect(srcDoc).toContain('<div>Card</div>');
  });
});
