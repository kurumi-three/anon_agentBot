import { useEffect, useLayoutEffect, useState } from 'react';

export type AdminTheme = 'system' | 'light' | 'dark';
const key = 'personai-admin-theme';
function storedTheme(): AdminTheme {
  try {
    const value = localStorage.getItem(key);
    return value === 'light' || value === 'dark' ? value : 'system';
  } catch { return 'system'; }
}

export function useAdminTheme() {
  const [theme, setTheme] = useState<AdminTheme>(storedTheme);
  const [darkSystem, setDarkSystem] = useState(() => window.matchMedia('(prefers-color-scheme: dark)').matches);
  useEffect(() => {
    const query = window.matchMedia('(prefers-color-scheme: dark)');
    const update = () => setDarkSystem(query.matches);
    const sync = (event: StorageEvent) => { if (event.key === key || event.key === null) setTheme(storedTheme()); };
    update(); query.addEventListener('change', update); window.addEventListener('storage', sync);
    return () => { query.removeEventListener('change', update); window.removeEventListener('storage', sync); };
  }, []);
  useLayoutEffect(() => {
    document.documentElement.dataset.adminTheme = theme === 'system' ? (darkSystem ? 'dark' : 'light') : theme;
  }, [theme, darkSystem]);
  const changeTheme = (value: AdminTheme) => {
    setTheme(value);
    try { localStorage.setItem(key, value); } catch { /* Session-only when storage is unavailable. */ }
  };
  return { theme, changeTheme };
}
