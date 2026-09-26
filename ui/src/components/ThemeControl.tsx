/**
 * 顶栏的主题切换控件。
 *
 * 与设置中心「外观」页共用同一份预设与持久化（都写 app-config.json 的 uiTheme），
 * 这里改完 Python 会重推快照，设置页下次打开自然是最新值。
 *
 * 预设色本身不在这里定义——只从当前 theme 拿 brand/accent 做预览色，
 * 清单来自 Python 下发的 presetId。
 */
import { useEffect, useRef, useState } from 'react';
import type { ThemeState } from '../types';
import { themeLabel } from '../lib/theme';

type Props = {
  theme?: ThemeState;
  disabled?: boolean;
  onChange: (presetId: string, mode: string) => void;
};

/** 与 Python theme_presets.THEME_PRESETS 的 id 一一对应；label 仅用于显示。 */
const PRESETS: ReadonlyArray<{ id: string; label: string }> = [
  { id: 'personai', label: '原色' },
  { id: 'kolo', label: '绯红' },
  { id: 'sakura', label: '樱粉' },
  { id: 'aqua', label: '水蓝' },
  { id: 'matcha', label: '抹茶' },
  { id: 'lilac', label: '丁香' },
];

/** 各预设的预览色，仅用于色块显示——真正的应用色由 Python 下发。 */
const PRESET_SWATCH: Record<string, [string, string]> = {
  personai: ['#3b82f6', '#8a7bd8'],
  kolo: ['#EA5252', '#9C6ADE'],
  sakura: ['#FF9BB3', '#7986CB'],
  aqua: ['#5D9CEC', '#EC87C0'],
  matcha: ['#66BB6A', '#FFB74D'],
  lilac: ['#9575CD', '#4DB6AC'],
};

const MODES: ReadonlyArray<{ id: string; label: string }> = [
  { id: 'Light', label: '浅色' },
  { id: 'Dark', label: '深色' },
  { id: 'Auto', label: '跟随系统' },
];

export function ThemeControl({ theme, disabled, onChange }: Props) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  // 点外面关掉。与选项一样用 mousedown：若这里用 click，同一元素上
  // mousedown(选项) 会先于 click(关闭) 触发，选完颜色浮层就被关掉了，
  // 连续调「预设 + 明暗」要重新打开一次。
  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const presetId = theme?.presetId || 'personai';
  const mode = theme?.mode || 'Auto';

  return (
    <div className="theme-control" ref={rootRef}>
      <button
        type="button"
        className="topbar-stat theme-trigger"
        disabled={disabled}
        onClick={() => setOpen((value) => !value)}
        title="外观：配色预设与明暗"
      >
        <span
          className="theme-dot"
          style={{ background: theme?.brand || '#3b82f6' }}
        />
        {themeLabel(theme) || '外观'}
      </button>
      {open && (
        <div className="theme-popover">
          <div className="theme-popover-title">配色预设</div>
          <div className="theme-preset-grid">
            {PRESETS.map((preset) => {
              const [brand, accent] = PRESET_SWATCH[preset.id] || ['#3b82f6', '#8a7bd8'];
              return (
                <button
                  key={preset.id}
                  type="button"
                  className={`theme-preset${preset.id === presetId ? ' active' : ''}`}
                  // 用 mousedown 而不是 click：外点关闭也监听 mousedown，
                  // 两者都挂 click 时关闭会先执行、按钮被卸载，click 就丢了。
                  onMouseDown={() => onChange(preset.id, mode)}
                >
                  <span className="theme-swatch" style={{ background: brand }} />
                  <span className="theme-swatch" style={{ background: accent }} />
                  <span className="theme-preset-name">{preset.label}</span>
                </button>
              );
            })}
          </div>
          <div className="theme-popover-title">明暗</div>
          <div className="theme-mode-row">
            {MODES.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`theme-mode${item.id === mode ? ' active' : ''}`}
                onMouseDown={() => onChange(presetId, item.id)}
              >
                {item.label}
              </button>
            ))}
          </div>
          <div className="theme-popover-hint">
            与设置中心「外观」页同源；设置中心本身跟随系统明暗。
          </div>
        </div>
      )}
    </div>
  );
}
