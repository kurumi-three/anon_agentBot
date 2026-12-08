/**
 * 外观主题的应用逻辑。
 *
 * 纯函数放这里是为了能被测试覆盖——这个仓库的 vitest 只跑 `src/**\/*.test.ts`
 * （不是 .test.tsx），没有 jsdom，所以任何依赖 DOM 的东西都测不了。
 * 因此 `applyTheme` 只做「把值写进 DOM」这一步，其余全部是纯函数。
 */
import type { ThemeState } from '../types';

/** 主题下发给 CSS 的变量名映射。与 styles.css 的品牌层 token 一一对应。 */
const BRAND_VARS: ReadonlyArray<[keyof ThemeState, string]> = [
  ['brand', '--brand'],
  ['accent', '--brand-accent'],
  ['brandInk', '--brand-ink'],
  ['brandFill', '--brand-fill'],
  ['brandLine', '--brand-line'],
  ['brandSoft', '--brand-soft'],
];

/** 品牌层 CSS 变量名。跨帧同步主题时需要按这份名单读取行内值。 */
export const BRAND_CSS_VARS: ReadonlyArray<string> = BRAND_VARS.map(([, cssVar]) => cssVar);

/**
 * 从主题状态挑出要写入的 CSS 变量。
 *
 * 只返回有值的项：Python 侧可能还没带上派生色（旧版本快照），
 * 这时不写变量、让 styles.css 的默认值兜底，而不是写成 "undefined"。
 */
export function brandVariables(theme: ThemeState | undefined | null): Record<string, string> {
  if (!theme) return {};
  const out: Record<string, string> = {};
  for (const [key, cssVar] of BRAND_VARS) {
    const value = theme[key];
    if (typeof value === 'string' && value.trim()) {
      out[cssVar] = value.trim();
    }
  }
  return out;
}

/** data-theme 的取值。ThemeState.dark 已在 Python 侧解析过，这里不再判断系统。 */
export function themeAttribute(theme: ThemeState | undefined | null): 'dark' | 'light' {
  return theme?.dark ? 'dark' : 'light';
}

/**
 * 把主题写进 DOM。唯一的副作用点。
 *
 * 注意：预设色是写在 html 的行内 style 上的，会覆盖 styles.css 里
 * `:root` 的默认品牌色，但**不覆盖** `[data-theme='dark']`——
 * 行内样式优先级高于任何选择器，所以深色下的品牌色也必须是 Python
 * 算好的那一份（这正是 snapshot_theme 下发 brandInk/brandFill 的原因）。
 */
export function applyTheme(theme: ThemeState | undefined | null): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.setAttribute('data-theme', themeAttribute(theme));
  // 先清掉上一轮的品牌变量再写：这些是行内样式，优先级高于 [data-theme='dark']，
  // 留旧值会让深色下的品牌色阶不更新（表现为「切了深色但按钮填充还是浅色那块」）。
  for (const [, cssVar] of BRAND_VARS) {
    root.style.removeProperty(cssVar);
  }
  for (const [cssVar, value] of Object.entries(brandVariables(theme))) {
    root.style.setProperty(cssVar, value);
  }
}

/** 顶栏控件用的短标签。 */
export function themeLabel(theme: ThemeState | undefined | null): string {
  if (!theme) return '';
  const mode = theme.mode === 'Dark' ? '深色' : theme.mode === 'Light' ? '浅色' : '跟随系统';
  return `${theme.presetId} · ${mode}`;
}
