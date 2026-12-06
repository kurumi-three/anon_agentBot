import { useCallback, useEffect, useSyncExternalStore } from 'react';
import type { AdminClient } from './api';

type Snapshot = { data?: unknown; error: string; loading: boolean };
type Resource = {
  client: AdminClient;
  path: string;
  snapshot: Snapshot;
  generation: number;
  request?: Promise<void>;
  rerun: boolean;
  needsRefresh: boolean;
  writes: Promise<void>;
  listeners: Set<() => void>;
  subscribe: (listener: () => void) => () => void;
  getSnapshot: () => Snapshot;
};
const resources = new WeakMap<AdminClient, Map<string, Resource>>();

function resourceFor(client: AdminClient, path: string): Resource {
  let entries = resources.get(client);
  if (!entries) { entries = new Map(); resources.set(client, entries); }
  const existing = entries.get(path);
  if (existing) return existing;
  const refresh = () => { void readResource(resource, true); };
  const resource: Resource = {
    client, path, snapshot: { error: '', loading: true }, generation: 0,
    rerun: false, needsRefresh: false, writes: Promise.resolve(), listeners: new Set(),
    subscribe(listener) {
      if (!resource.listeners.size) window.addEventListener('personai:admin-soft-refresh', refresh);
      resource.listeners.add(listener);
      return () => {
        resource.listeners.delete(listener);
        if (!resource.listeners.size) window.removeEventListener('personai:admin-soft-refresh', refresh);
      };
    },
    getSnapshot: () => resource.snapshot,
  };
  entries.set(path, resource);
  return resource;
}

function publish(resource: Resource, snapshot: Snapshot): void {
  resource.snapshot = snapshot;
  resource.listeners.forEach(listener => listener());
}

function acceptData(resource: Resource, data: unknown): void {
  // Any read issued before this save answer may contain an older revision.
  resource.generation += 1;
  resource.needsRefresh = false;
  publish(resource, { data, error: '', loading: false });
}

function sameData(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (a === undefined || b === undefined) return false;
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
}

function readResource(resource: Resource, refresh = false): Promise<void> {
  if (resource.request) {
    if (refresh) resource.rerun = true;
    return resource.request;
  }
  // Claim the request before publishing so subscribers cannot start a duplicate.
  const request = Promise.resolve().then(async () => {
    try {
      do {
        resource.rerun = false;
        const generation = resource.generation;
        const nextLoading = resource.snapshot.data === undefined;
        if (resource.snapshot.error !== '' || resource.snapshot.loading !== nextLoading) {
          publish(resource, { ...resource.snapshot, error: '', loading: nextLoading });
        }
        try {
          const data = await resource.client.request(resource.path);
          if (generation === resource.generation) {
            resource.needsRefresh = false;
            if (
              resource.snapshot.loading ||
              resource.snapshot.error !== '' ||
              !sameData(resource.snapshot.data, data)
            ) {
              publish(resource, { data, error: '', loading: false });
            }
          }
        } catch (error) {
          if (generation === resource.generation) {
            const message = error instanceof Error ? error.message : '读取失败';
            if (resource.snapshot.loading || resource.snapshot.error !== message) {
              publish(resource, { ...resource.snapshot, error: message, loading: false });
            }
          }
        }
      } while (resource.rerun);
    } finally {
      resource.request = undefined;
    }
  });
  resource.request = request;
  return request;
}

export function prefetchResource(client: AdminClient, path: string): void {
  const resource = resourceFor(client, path);
  if (resource.snapshot.data === undefined) void readResource(resource);
}

export function useResource<T>(client: AdminClient, path: string) {
  const resource = resourceFor(client, path);
  const snapshot = useSyncExternalStore(resource.subscribe, resource.getSnapshot, resource.getSnapshot);
  useEffect(() => { void readResource(resource); }, [resource]);
  const reload = useCallback(() => { void readResource(resource, true); }, [resource]);
  const setData = useCallback((data: T) => acceptData(resource, data), [resource]);
  return { ...snapshot, data: snapshot.data as T | undefined, reload, setData };
}

type ConfigSnapshot = { revision: string; values: Record<string, unknown> };

/** Serialize writes to one config section, merging each patch when it reaches the queue head. */
export function updateConfig<T extends ConfigSnapshot>(
  client: AdminClient, path: string, patch: Record<string, unknown>, expectedRevision?: string,
): Promise<T> {
  const resource = resourceFor(client, path);
  const values = structuredClone(patch);
  const write = resource.writes.then(async () => {
    if (resource.snapshot.data === undefined || resource.needsRefresh) {
      await readResource(resource);
      if (resource.snapshot.error || resource.needsRefresh) {
        throw new Error(resource.snapshot.error || '无法确认当前配置，请刷新后再保存。');
      }
    }
    const current = resource.snapshot.data as T;
    resource.generation += 1;
    try {
      const saved = await client.request<T>(path, 'PUT', {
        revision: expectedRevision ?? current.revision,
        values: { ...current.values, ...values },
      });
      acceptData(resource, saved);
      return saved;
    } catch (error) {
      // A timed-out write may have committed. Later queued patches need a fresh revision.
      resource.generation += 1;
      resource.needsRefresh = true;
      void readResource(resource, true);
      throw error;
    }
  });
  // Keep later user actions usable after a rejected write.
  resource.writes = write.then(() => undefined, () => undefined);
  return write;
}
