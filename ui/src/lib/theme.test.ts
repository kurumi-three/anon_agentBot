import { describe, expect, it } from 'vitest';
import { brandVariables, themeAttribute, themeLabel } from './theme';
import type { ThemeState } from '../types';

const base: ThemeState = {
  presetId: 'kolo',
  mode: 'Light',
  dark: false,
  brand: '#EA5252',
  accent: '#9C6ADE',
};

describe('brandVariables', () => {
  it('映射全部品牌 token', () => {
    const vars = brandVariables({
      ...base,
      brandInk: '#a33a3a',
      brandFill: '#fdecec',
      brandLine: '#f2baba',
    });
    expect(vars).toEqual({
      '--brand': '#EA5252',
      '--brand-accent': '#9C6ADE',
      '--brand-ink': '#a33a3a',
      '--brand-fill': '#fdecec',
      '--brand-line': '#f2baba',
    });
  });

  it('缺失的派生色不写入，交给 styles.css 兜底', () => {
    const vars = brandVariables(base);
    expect(vars['--brand']).toBe('#EA5252');
    expect(vars).not.toHaveProperty('--brand-ink');
    expect(vars).not.toHaveProperty('--brand-fill');
  });

  it('空主题返回空对象而不是抛错', () => {
    expect(brandVariables(null)).toEqual({});
    expect(brandVariables(undefined)).toEqual({});
  });

  it('不把 undefined 写成字符串', () => {
    const vars = brandVariables({ ...base, brandInk: undefined });
    expect(Object.values(vars)).not.toContain('undefined');
  });
});

describe('themeAttribute', () => {
  it('dark=true 得到 dark', () => {
    expect(themeAttribute({ ...base, dark: true })).toBe('dark');
  });

  it('dark=false 得到 light', () => {
    expect(themeAttribute(base)).toBe('light');
  });

  it('mode 为 Auto 时也不看系统——只认 Python 解析好的 dark', () => {
    // 若这里去读 prefers-color-scheme，就会和 Python 侧的判断打架
    expect(themeAttribute({ ...base, mode: 'Auto', dark: true })).toBe('dark');
    expect(themeAttribute({ ...base, mode: 'Auto', dark: false })).toBe('light');
  });

  it('主题缺失时回退浅色', () => {
    expect(themeAttribute(null)).toBe('light');
    expect(themeAttribute(undefined)).toBe('light');
  });
});

describe('themeLabel', () => {
  it('三段模式各有中文名', () => {
    expect(themeLabel({ ...base, mode: 'Light' })).toContain('浅色');
    expect(themeLabel({ ...base, mode: 'Dark' })).toContain('深色');
    expect(themeLabel({ ...base, mode: 'Auto' })).toContain('跟随系统');
  });

  it('未知 mode 不会渲染成 undefined', () => {
    expect(themeLabel({ ...base, mode: 'Nonsense' })).not.toContain('undefined');
  });

  it('主题缺失返回空串', () => {
    expect(themeLabel(null)).toBe('');
  });
});
