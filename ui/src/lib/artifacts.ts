import { useCallback, useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { Artifact, ArtifactPage } from '../types';

export const emptyArtifacts = (sessionId: string): ArtifactPage => ({ sessionId, items: [], total: 0, hasMore: false, nextBefore: 0 });

// Only plain text / markup / source files are read back inline; the backend enforces the same list.
export function isPreviewableHtmlArtifact(item: Artifact): boolean {
  return /\.(html|htm|svg)$/i.test(item.path);
}

export function isTextArtifact(item: Artifact): boolean {
  return /\.(md|markdown|txt|json|csv|yaml|yml|py|ts|tsx|js|css|html|htm|svg)$/i.test(item.path);
}

// Non-executable documents and media that are safe to hand to the OS default viewer.
export function isSafeOpenArtifact(item: Artifact): boolean {
  return /\.(md|markdown|txt|json|csv|yaml|yml|pdf|png|jpg|jpeg|gif|webp|svg|html|htm|docx|xlsx|pptx)$/i.test(item.path);
}

export function formatArtifactSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function artifactExtLabel(path: string): string {
  const base = path.split(/[\\/]/).pop() || path;
  const dot = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return 'FILE';
  const ext = base.slice(dot + 1).toUpperCase();
  if (ext === 'MARKDOWN') return 'MD';
  if (ext === 'JPEG') return 'JPG';
  return ext.slice(0, 5);
}

export function artifactExtTone(path: string): 'web' | 'code' | 'doc' | 'data' | 'image' | 'pdf' {
  if (/\.(html|htm)$/i.test(path)) return 'web';
  if (/\.(svg|png|jpg|jpeg|gif|webp|bmp)$/i.test(path)) return 'image';
  if (/\.pdf$/i.test(path)) return 'pdf';
  if (/\.(py|ts|tsx|js|jsx|css|scss|sh|ps1|bat|cmd)$/i.test(path)) return 'code';
  if (/\.(json|csv|yaml|yml|xlsx|xls)$/i.test(path)) return 'data';
  return 'doc';
}

export function isPresentedArtifact(item: Artifact): boolean {
  return Boolean(
    item.presented
    || item.description?.trim()
    || item.tool_name === 'present'
    || item.tool_name === 'save_document',
  );
}

/** Clean trailing parenthetical duplicate notes, matching DSH cardDescription(). */
export function cardDescription(description: string | undefined, fallback: string): string {
  const trimmed = description?.replace(/\s*(?:\([^()]*\)|（[^（）]*）)\s*$/u, '').trim();
  return trimmed ? trimmed : fallback;
}

export function contentFailureMessage(reason?: string): string {
  return ({
    check_busy: '已有文件正在处理，请稍后再试。',
    preview_no_files: '浏览器预览模式不连接本地文件系统。',
    not_text: '当前文件类型不支持内联读取，请使用「打开」或「定位文件」查看。',
    changed: '文件内容在交付后已有更新，可使用「打开」或「定位文件」查看最新版本。',
    missing: '文件不存在或已移动，未显示。',
    restricted: '工作区边界受限，未读取内容。',
    unavailable: '无法安全读取文件，未显示。',
    unstable: '读取期间文件变化，请稍后再试。',
    too_large: '超过内联读取大小上限，请使用「打开」查看。',
    artifact_not_found: '交付记录不存在，请刷新。',
  } as Record<string, string>)[reason || ''] || '内容读取未确认，请重试。';
}

export function openFailureMessage(reason?: string): string {
  return ({
    check_busy: '已有文件正在处理，请稍后再试。',
    preview_no_files: '浏览器预览模式不连接本地文件系统。',
    unsafe_extension: '脚本或可执行文件不支持直接运行，请点「定位文件」在文件夹中查看。',
    missing: '文件已移动或删除，无法打开。',
    restricted: '工作区边界受限，无法打开该路径。',
    unavailable: '无法打开该文件，请重试。',
    artifact_not_found: '交付记录不存在，请刷新。',
    check_unavailable: '当前桌面端暂不支持打开本地文件，请重启程序。',
    check_timeout: '打开文件响应超时，请重试。',
  } as Record<string, string>)[reason || ''] || '操作未确认，请重试。';
}

export function mergeArtifacts(current: ArtifactPage, incoming: ArtifactPage): ArtifactPage {
  if (current.sessionId !== incoming.sessionId) return current;
  const values = new Map(current.items.map((item) => [item.id, item]));
  for (const item of incoming.items) {
    const old = values.get(item.id);
    if (!old || item.sequence > old.sequence || (old.verification.checkedAt || '') <= (item.verification.checkedAt || '')) {
      values.set(item.id, item);
    }
  }
  const items = [...values.values()].sort((a, b) => a.sequence - b.sequence);
  // Pagination follows fetched pages, not an isolated event for an older item.
  return { ...incoming, items, total: Math.max(current.total, incoming.total, items.length),
    nextBefore: current.nextBefore && incoming.nextBefore ? Math.min(current.nextBefore, incoming.nextBefore)
      : incoming.nextBefore || current.nextBefore };
}

export function mergeArtifactEvent(current: ArtifactPage, item: Artifact): ArtifactPage {
  if (item.session_id !== current.sessionId) return current;
  const added = !current.items.some(a => a.id === item.id);
  const newest = current.items[current.items.length - 1]?.sequence || 0;
  const merged = mergeArtifacts(current, { ...current, items: [item],
    total: current.total + (added && (!current.hasMore || item.sequence > newest) ? 1 : 0) });
  return { ...merged, nextBefore: current.nextBefore, hasMore: current.hasMore };
}

// Metadata only; no filesystem reads. Ignore obsolete results after a task switch.
export function useArtifacts(bridge: TaskBridgeClient | null, sessionId: string) {
  const [page, setPage] = useState(() => emptyArtifacts(sessionId));
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const generation = useRef(0);
  const busy = useRef(false);
  useEffect(() => {
    const run = ++generation.current;
    busy.current = false;
    setPage(emptyArtifacts(sessionId)); setError('');
    if (!bridge || !sessionId) { setLoading(false); return; }
    const unsubscribe = bridge.subscribeAgentEvents((event) => {
      if (event.type !== 'agent.artifact.updated' || event.payload.sessionId !== sessionId) return;
      const item = event.payload.artifact as Artifact | undefined;
      if (item?.session_id === sessionId) setPage((previous) => mergeArtifactEvent(previous, item));
    });
    busy.current = true; setLoading(true);
    void bridge.artifacts(sessionId).then(result => {
      if (run !== generation.current) return;
      if (!result || result.sessionId !== sessionId) throw new Error('unavailable');
      setPage(previous => mergeArtifacts(previous, result));
    }).catch(() => { if (run === generation.current) setError('成果记录读取失败，请重试'); })
      .finally(() => { if (run === generation.current) { busy.current = false; setLoading(false); } });
    return () => { ++generation.current; unsubscribe(); };
  }, [bridge, sessionId, revision]);
  const loadMore = useCallback(async () => {
    if (!bridge || busy.current) return;
    const run = generation.current;
    busy.current = true; setLoading(true);
    try {
      const result = await bridge.artifacts(sessionId, page.nextBefore);
      if (run !== generation.current) return;
      if (!result || result.sessionId !== sessionId) throw new Error('unavailable');
      setPage(previous => mergeArtifacts(previous, result)); setError('');
    } catch { if (run === generation.current) setError('成果记录读取失败，请重试'); }
    finally { if (run === generation.current) { busy.current = false; setLoading(false); } }
  }, [bridge, page.nextBefore, sessionId]);
  return { page: page.sessionId === sessionId ? page : emptyArtifacts(sessionId), loading, error, loadMore,
    retry: () => setRevision(v => v + 1) };
}
