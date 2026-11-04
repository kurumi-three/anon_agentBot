import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import type { SpaceRegistry } from './registry';

/** Navigation and sidebar share the same subscribed registry snapshot. */
export function useSpacePages<Context>(registry: SpaceRegistry<Context>) {
  const revision = useSyncExternalStore(registry.subscribe, registry.revision, registry.revision);
  const [requestedView, requestView] = useState('workspace');
  const pages = useMemo(() => registry.pages(), [registry, revision]);
  const view = registry.resolvePage(requestedView);
  // Commit fallback so re-registering the old id never steals the user's focus.
  useEffect(() => {
    requestView(current => registry.resolvePage(current));
  }, [registry, revision]);
  const setView = useCallback((page: string) => {
    if (registry.has(page)) requestView(page);
  }, [registry]);
  return { view, setView, pages, currentPage: registry.page(view) };
}
