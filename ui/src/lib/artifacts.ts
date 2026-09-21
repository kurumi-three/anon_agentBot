import { useCallback, useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { Artifact, ArtifactPage } from '../types';

export const emptyArtifacts = (sessionId: string): ArtifactPage => ({ sessionId, items: [], total: 0, hasMore: false, nextBefore: 0 });
export function artifactStatus(item: Artifact): string {
  return ({ matches: '上次核实一致', changed: '文件已变化', missing: '文件不存在',
    restricted: '核实受限', unavailable: '无法读取', unstable: '核实期间变化', too_large: '超过核实上限' } as Record<string, string>)[item.verification.status || ''] || '工具已交付 · 尚未核实';
}
// Only plain text is ever read back for display; the backend enforces the same list.
export function isTextArtifact(item: Artifact): boolean {
  return /\.(md|markdown|txt)$/i.test(item.path);
}
export function contentFailureMessage(reason?: string): string {
  return ({
    check_busy: '已有文件正在核实，请稍后再试。',
    not_text: '只能查看 .md / .txt 文本文件的内容。',
    changed: '当前文件已不是交付时的内容，未显示；请核实当前文件。',
    missing: '文件不存在或已移动，未显示。',
    restricted: '核实受限，未读取内容。',
    unavailable: '无法安全读取文件，未显示。',
    unstable: '读取期间文件变化，请稍后再试。',
    too_large: '超过读取大小上限，未显示。',
    artifact_not_found: '成果记录不存在，请刷新。',
  } as Record<string, string>)[reason || ''] || '内容读取未确认，请重试。';
}
export function mergeArtifacts(current: ArtifactPage, incoming: ArtifactPage): ArtifactPage {
  if (current.sessionId !== incoming.sessionId) return current;
  const values = new Map(current.items.map((item) => [item.id, item]));
  for (const item of incoming.items) {
    const old = values.get(item.id);
    if (!old || (old.verification.checkedAt || '') <= (item.verification.checkedAt || '')) values.set(item.id, item);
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
