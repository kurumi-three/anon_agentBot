import { useEffect, useLayoutEffect, useState } from 'react';
import { BRAND_CSS_VARS } from '../lib/theme';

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
  // 父窗口下发的品牌色阶。空对象表示独立打开后台，此时用 design-tokens.css 的默认值。
  const [brand, setBrand] = useState<Record<string, string>>({});

  useEffect(() => {
    const query = window.matchMedia('(prefers-color-scheme: dark)');
    const update = () => setDarkSystem(query.matches);
    const sync = (event: StorageEvent) => {
      if (event.key === key || event.key === null) setTheme(storedTheme());
    };
    const onMessage = (event: MessageEvent) => {
      if (event.source !== window.parent) return;
      if (event.data && typeof event.data === 'object' && event.data.type === 'personai:theme-sync') {
        const next = event.data.theme;
        if (next === 'dark' || next === 'light') setParentTheme(next);
        const incoming = (event.data as { brand?: unknown }).brand;
        setBrand(
          incoming && typeof incoming === 'object'
            ? Object.fromEntries(
                Object.entries(incoming as Record<string, unknown>).filter(
                  ([name, value]) =>
                    BRAND_CSS_VARS.includes(name) && typeof value === 'string' && value.trim() !== '',
                ) as [string, string][],
              )
            : {},
        );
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

  // 品牌色写进行内样式，优先级高于 design-tokens.css 的默认值。
  // 先清后写：父窗口切回默认预设时不会再单独发「删除」，留着旧值会让后台卡在上一个主题。
  useLayoutEffect(() => {
    const root = document.documentElement;
    for (const name of BRAND_CSS_VARS) root.style.removeProperty(name);
    for (const [name, value] of Object.entries(brand)) root.style.setProperty(name, value);
  }, [brand]);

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
