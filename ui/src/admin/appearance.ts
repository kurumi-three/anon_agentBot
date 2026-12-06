import { useEffect, useLayoutEffect, useState } from 'react';

export type AdminTheme = 'system' | 'light' | 'dark';
const key = 'personai-admin-theme';

function storedTheme(): AdminTheme {
  try {
    const value = localStorage.getItem(key);
    return value === 'light' || value === 'dark' ? value : 'system';
  } catch {
    return 'system';
  }
}

function initialParentTheme(): 'light' | 'dark' | null {
  try {
    if (typeof window === 'undefined') return null;
    const params = new URLSearchParams(window.location.search);
    const paramTheme = params.get('theme');
    if (paramTheme === 'dark' || paramTheme === 'light') return paramTheme;
    const isEmbed = params.get('embed') === '1';
    if (!isEmbed || window.parent === window) return null;
    const attr = window.parent.document?.documentElement?.getAttribute('data-theme');
    return attr === 'dark' || attr === 'light' ? attr : null;
  } catch {
    return null;
  }
}

export function useAdminTheme() {
  const [theme, setTheme] = useState<AdminTheme>(storedTheme);
  const [parentTheme, setParentTheme] = useState<'light' | 'dark' | null>(initialParentTheme);
  const [darkSystem, setDarkSystem] = useState(() => window.matchMedia('(prefers-color-scheme: dark)').matches);

  useEffect(() => {
    const query = window.matchMedia('(prefers-color-scheme: dark)');
    const update = () => setDarkSystem(query.matches);
    const sync = (event: StorageEvent) => {
      if (event.key === key || event.key === null) setTheme(storedTheme());
    };
    const onMessage = (event: MessageEvent) => {
      if (event.data && typeof event.data === 'object' && event.data.type === 'personai:theme-sync') {
        const next = event.data.theme;
        if (next === 'dark' || next === 'light') setParentTheme(next);
      }
    };
    update();
    query.addEventListener('change', update);
    window.addEventListener('storage', sync);
    window.addEventListener('message', onMessage);
    return () => {
      query.removeEventListener('change', update);
      window.removeEventListener('storage', sync);
      window.removeEventListener('message', onMessage);
    };
  }, []);

  useLayoutEffect(() => {
    const resolved = parentTheme ?? (theme === 'system' ? (darkSystem ? 'dark' : 'light') : theme);
    document.documentElement.dataset.adminTheme = resolved;
  }, [parentTheme, theme, darkSystem]);

  const changeTheme = (value: AdminTheme) => {
    setTheme(value);
    try {
      localStorage.setItem(key, value);
    } catch {
      /* Session-only when storage is unavailable. */
    }
  };
  return { theme, changeTheme };
}
