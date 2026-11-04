/**
 * 「全部记录」的读模型：按需全量拉取 + 筛选 + 批量删除。
 *
 * 从外壳抽出来的原因：这块状态只服务档案柜一个页面，却有 9 个 useState
 * 和 3 个回调散在 App 里。收敛后外壳只消费 `archiveList` 这一个对象。
 *
 * 语义保持不变：
 * - 只有 `request()` 之后才拉取（首次进入档案柜时由页面调用）；
 * - 删除过的会话从本地目录里剔除，避免等待后端快照刷新；
 * - "acceptance:xxx" 前缀按验收状态筛，其余按执行状态筛。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { AgentSessionCard, Snapshot } from '../types';
import type { TaskBridgeClient } from '../bridge';
import { acceptanceState, sessionCategory, sessionKindLabel } from './derive';

export interface ArchiveList {
  query: string;
  setQuery: (value: string) => void;
  status: string;
  setStatus: (value: string) => void;
  kind: string;
  setKind: (value: string) => void;
  open: boolean;
  setOpen: (open: boolean | ((current: boolean) => boolean)) => void;
  loading: boolean;
  /** 拉取/刷新全量目录；幂等递增代次。 */
  refresh: () => void;
  /** 目录与实时快照合并后的全量会话（已剔除删除项）。 */
  catalog: AgentSessionCard[];
  /** 删除过的会话 id；目录与快照合并时要剔除。 */
  deletedIds: ReadonlySet<string>;
  /** 选中待批量删除的 id。 */
  selectedIds: ReadonlySet<string>;
  toggleSelected: (id: string) => void;
  clearSelected: () => void;
  selectVisible: (ids: string[]) => void;
  bulkMode: boolean;
  setBulkMode: (open: boolean) => void;
  /** 批量删除：逐条调用，返回实际删除的 id 列表与失败计数。 */
  deleteSelected: (ids: string[]) => Promise<{ deleted: string[]; failed: number; snapshot: Snapshot | null }>;
  deleteBusy: boolean;
  /** 在目录中标记一条已删除（单个删除入口用），不触发重拉。 */
  markDeleted: (id: string) => void;
}

/**
 * 档案柜筛选：`status` 以 `acceptance:` 开头时按验收状态筛，其余按执行状态筛；
 * `globalQuery` 来自工作台的全局搜索框，两者都生效（与原行为一致）。
 */
export function filterArchiveSessions(
  sessions: AgentSessionCard[],
  filters: { query: string; status: string; kind: string; globalQuery?: string },
): AgentSessionCard[] {
  const q = filters.query.trim().toLowerCase();
  const globalQuery = (filters.globalQuery || '').trim().toLowerCase();
  const acceptanceFilter = filters.status.startsWith('acceptance:')
    ? filters.status.slice('acceptance:'.length)
    : '';
  return sessions.filter((session) => {
    if (acceptanceFilter) {
      if (acceptanceState(session) !== acceptanceFilter) return false;
    } else if (filters.status !== 'all' && session.status !== filters.status) {
      return false;
    }
    if (filters.kind !== 'all' && sessionCategory(session.kind) !== filters.kind) return false;
    const fields = [
      session.title,
      session.topic,
      session.kind,
      sessionKindLabel(session.kind),
      ...session.participants.map((participant) => participant.name),
    ].map((value) => (value || '').toLowerCase());
    if (globalQuery && !fields.some((value) => value.includes(globalQuery))) return false;
    if (!q) return true;
    // 全局搜索不比对 kind 机读名，档案柜搜索要比对，便于按类型找回记录。
    return fields.some((value) => value.includes(q));
  });
}

export function useArchiveList(
  bridge: TaskBridgeClient | null,
  options: {
    onNotice: (message: string) => void;
    /** 快照里的会话与目录合并，保持实时状态。 */
    liveSessions: AgentSessionCard[];
  },
): ArchiveList {
  const { onNotice, liveSessions } = options;
  const [catalog, setCatalog] = useState<AgentSessionCard[]>([]);
  const [deletedIds, setDeletedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [bulkMode, setBulkMode] = useState(false);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('all');
  const [kind, setKind] = useState('all');
  const deletedRef = useRef(deletedIds);
  deletedRef.current = deletedIds;

  // 全部记录按需全量拉取
  useEffect(() => {
    if (!bridge || revision === 0) return;
    let disposed = false;
    setLoading(true);
    void bridge
      .listSessions('', '', false, 200)
      .then((items) => {
        if (!disposed) {
          setCatalog(items.filter((item) => !deletedRef.current.has(item.id)));
        }
      })
      .catch(() => {
        if (!disposed) onNotice('全部记录读取失败，请稍后重试');
      })
      .finally(() => {
        if (!disposed) setLoading(false);
      });
    return () => {
      disposed = true;
    };
  }, [bridge, revision, onNotice]);

  // 目录与实时快照合并；删除过的会话不回流。
  const sessions = useMemo(() => {
    const merged = new Map<string, AgentSessionCard>();
    for (const session of catalog) merged.set(session.id, session);
    for (const session of liveSessions) merged.set(session.id, session);
    return Array.from(merged.values())
      .filter((session) => !deletedIds.has(session.id))
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  }, [catalog, liveSessions, deletedIds]);

  const filtered = useMemo(
    () => filterArchiveSessions(sessions, { query, status, kind }),
    [kind, query, status, sessions],
  );

  const refresh = useCallback(() => {
    setRevision((value) => value + 1);
  }, []);

  const toggleSelected = useCallback((id: string) => {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const clearSelected = useCallback(() => {
    setSelectedIds(() => new Set());
  }, []);

  const selectVisible = useCallback((ids: string[]) => {
    setSelectedIds((current) => {
      const visibleIds = ids;
      const allSelected =
        visibleIds.length > 0 && visibleIds.every((id) => current.has(id));
      return allSelected ? new Set() : new Set(visibleIds);
    });
  }, []);

  const markDeleted = useCallback((id: string) => {
    setCatalog((items) => items.filter((item) => item.id !== id));
    setDeletedIds((current) => {
      const next = new Set(current);
      next.add(id);
      return next;
    });
  }, []);

  const [deleteBusy, setDeleteBusy] = useState(false);
  const deleteSelected = useCallback(async (ids: string[]) => {
    if (!bridge || deleteBusy || !ids.length) {
      return { deleted: [], failed: 0, snapshot: null };
    }
    setDeleteBusy(true);
    const unique = Array.from(new Set(ids));
    const deleted: string[] = [];
    let failed = 0;
    let lastSnapshot: Snapshot | null = null;
    try {
      for (const id of unique) {
        try {
          const result = await bridge.deleteSession(id);
          lastSnapshot = result.snapshot;
          if (result.ok) deleted.push(id);
          else failed += 1;
        } catch {
          failed += 1;
        }
      }
      if (deleted.length) {
        setCatalog((items) => items.filter((item) => !deleted.includes(item.id)));
        setDeletedIds((current) => {
          const next = new Set(current);
          deleted.forEach((id) => next.add(id));
          return next;
        });
      }
      setSelectedIds((current) => {
        const next = new Set(current);
        deleted.forEach((id) => next.delete(id));
        return next;
      });
      if (deleted.length || failed === 0) setBulkMode(false);
      setRevision((value) => value + 1);
      onNotice(
        failed
          ? `已删除 ${deleted.length} 条，${failed} 条未删除（可能仍在运行）`
          : `已删除 ${deleted.length} 条会话记录`,
      );
      return { deleted, failed, snapshot: lastSnapshot };
    } finally {
      setDeleteBusy(false);
    }
  }, [bridge, deleteBusy, onNotice]);

  return {
    query, setQuery,
    status, setStatus,
    kind, setKind,
    open, setOpen,
    loading,
    refresh,
    catalog: sessions,
    deletedIds,
    selectedIds,
    toggleSelected,
    clearSelected,
    selectVisible,
    bulkMode,
    setBulkMode,
    deleteSelected,
    deleteBusy,
    markDeleted,
  };
}