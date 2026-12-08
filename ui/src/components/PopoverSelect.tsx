import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
} from 'react';
import { createPortal } from 'react-dom';
import './PopoverSelect.css';

export interface PopoverSelectOption {
  value: string;
  label: string;
  sublabel?: string;
  dot?: 'ready' | 'missing' | 'disabled';
  badges?: string[];
  disabled?: boolean;
  keywords?: string;
}

export interface PopoverSelectProps {
  id?: string;
  value: string;
  options: PopoverSelectOption[];
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  ariaLabel?: string;
  className?: string;
  compact?: boolean;
  searchable?: boolean;
  searchPlaceholder?: string;
  minMenuWidth?: number;
  maxMenuWidth?: number;
  onOpen?: () => void;
}

const MEASURE_STYLE: CSSProperties = { visibility: 'hidden', left: 0, top: 0 };
const useIsomorphicLayoutEffect = typeof window !== 'undefined' ? useLayoutEffect : useEffect;

export function PopoverSelect({
  id,
  value,
  options,
  onChange,
  placeholder = '请选择',
  disabled = false,
  ariaLabel,
  className = '',
  compact = false,
  searchable,
  searchPlaceholder = '搜索选项…',
  minMenuWidth = 240,
  maxMenuWidth = 440,
  onOpen,
}: PopoverSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);
  const [menuStyle, setMenuStyle] = useState<CSSProperties | null>(null);

  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const listboxId = useId();

  const selected = useMemo(
    () => options.find((opt) => opt.value === value) || null,
    [options, value],
  );

  const showSearch = searchable ?? options.length >= 6;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter((opt) => {
      const hay = `${opt.label} ${opt.sublabel || ''} ${(opt.badges || []).join(' ')} ${opt.keywords || ''}`.toLowerCase();
      return hay.includes(q);
    });
  }, [options, query]);

  const close = (restoreFocus = false) => {
    setOpen(false);
    setQuery('');
    if (restoreFocus) {
      queueMicrotask(() => triggerRef.current?.focus());
    }
  };

  const openMenu = () => {
    if (disabled) return;
    const idx = Math.max(
      0,
      options.findIndex((opt) => opt.value === value && !opt.disabled),
    );
    setActiveIndex(idx);
    setQuery('');
    setOpen(true);
    onOpen?.();
  };

  useEffect(() => {
    if (!open) return;
    if (showSearch) {
      queueMicrotask(() => searchRef.current?.focus());
    }
    const handlePointerDown = (ev: MouseEvent | PointerEvent) => {
      const target = ev.target as Node | null;
      if (target && (rootRef.current?.contains(target) || menuRef.current?.contains(target))) {
        return;
      }
      setOpen(false);
      setQuery('');
    };
    document.addEventListener('pointerdown', handlePointerDown, true);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true);
    };
  }, [open, showSearch]);

  useIsomorphicLayoutEffect(() => {
    if (!open) {
      setMenuStyle(null);
      return;
    }
    const place = () => {
      const trigger = triggerRef.current;
      const menu = menuRef.current;
      if (!trigger || !menu) return;
      const rect = trigger.getBoundingClientRect();
      const vw = window.innerWidth || 800;
      const vh = window.innerHeight || 600;
      const margin = 10;

      const desiredMin = Math.min(Math.max(rect.width, minMenuWidth), vw - margin * 2);
      const desiredMax = Math.min(maxMenuWidth, vw - margin * 2);
      const measuredW = Math.min(Math.max(menu.offsetWidth || desiredMin, desiredMin), desiredMax);
      const measuredH = menu.offsetHeight || 220;

      // Align right edge when near right side of modal/viewport; otherwise align left edge
      let left = rect.left + measuredW > vw - margin ? rect.right - measuredW : rect.left;
      left = Math.min(Math.max(left, margin), Math.max(margin, vw - measuredW - margin));

      const spaceBelow = vh - rect.bottom - margin;
      const spaceAbove = rect.top - margin;
      let top = rect.bottom + 6;
      if (measuredH > spaceBelow && spaceAbove > spaceBelow) {
        top = Math.max(margin, rect.top - measuredH - 6);
      }

      setMenuStyle({
        left,
        top,
        minWidth: desiredMin,
        maxWidth: desiredMax,
      });
    };

    place();
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    return () => {
      window.removeEventListener('scroll', place, true);
      window.removeEventListener('resize', place);
    };
  }, [open, filtered.length, minMenuWidth, maxMenuWidth]);

  useEffect(() => {
    if (!open) return;
    const el = menuRef.current?.querySelector<HTMLElement>('[data-highlighted="true"]');
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [activeIndex, open]);

  const moveHighlight = (delta: number) => {
    if (!filtered.length) return;
    let next = activeIndex;
    for (let step = 0; step < filtered.length; step += 1) {
      next = (next + delta + filtered.length) % filtered.length;
      if (!filtered[next]?.disabled) {
        setActiveIndex(next);
        return;
      }
    }
  };

  const commitOption = (opt: PopoverSelectOption | undefined) => {
    if (!opt || opt.disabled) return;
    if (opt.value !== value) {
      onChange(opt.value);
    }
    close(true);
  };

  const handleKeyDown = (ev: KeyboardEvent<HTMLElement>) => {
    if (disabled) return;
    if (!open) {
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp' || ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        openMenu();
      }
      return;
    }
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      close(true);
      return;
    }
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      moveHighlight(1);
      return;
    }
    if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      moveHighlight(-1);
      return;
    }
    if (ev.key === 'Enter') {
      ev.preventDefault();
      commitOption(filtered[activeIndex]);
    }
  };

  // Render inside enclosing <dialog> if inside a #top-layer modal so it never hides behind dialog backdrop
  const portalTarget =
    (typeof document !== 'undefined' && triggerRef.current?.closest('dialog')) ||
    (typeof document !== 'undefined' ? document.body : null);

  return (
    <div
      ref={rootRef}
      className={`p-select${compact ? ' compact' : ''}${className ? ` ${className}` : ''}`}
      onKeyDown={handleKeyDown}
    >
      <div
        ref={triggerRef}
        role="combobox"
        tabIndex={0}
        aria-disabled={disabled || undefined}
        className={`p-select-trigger${open ? ' is-open' : ''}${disabled ? ' is-disabled' : ''}`}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listboxId : undefined}
        title={selected ? `${selected.label}${selected.sublabel ? ` · ${selected.sublabel}` : ''}` : placeholder}
        onClick={() => {
          if (disabled) return;
          if (open) close();
          else openMenu();
        }}
      >
        <span className="p-select-trigger-body">
          {selected?.dot && <span className={`p-select-dot ${selected.dot}`} aria-hidden="true" />}
          <span className={`p-select-trigger-label${selected ? '' : ' is-placeholder'}`}>
            {selected ? selected.label : placeholder}
          </span>
          {selected?.sublabel && (
            <span className="p-select-trigger-sub">{selected.sublabel}</span>
          )}
        </span>
        <svg
          className={`p-select-chevron${open ? ' open' : ''}`}
          width={14}
          height={14}
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2.1"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="m6 9 6 6 6-6" />
        </svg>
      </div>

      {/* Visually-hidden native mirror keeps label[for] & programmatic DOM change tests working without OS popups */}
      <select
        id={id}
        aria-label={ariaLabel}
        aria-hidden="true"
        tabIndex={-1}
        className="p-select-native-mirror"
        disabled={disabled}
        value={value}
        onChange={(ev) => onChange(ev.target.value)}
      >
        {!options.some((o) => o.value === value) && <option value={value}>{placeholder}</option>}
        {options.map((opt) => (
          <option key={opt.value} value={opt.value} disabled={opt.disabled}>
            {opt.label}{opt.sublabel ? ` · ${opt.sublabel}` : ''}
          </option>
        ))}
      </select>

      {open &&
        portalTarget &&
        createPortal(
          <div
            ref={menuRef}
            id={listboxId}
            role="listbox"
            aria-label={ariaLabel || placeholder}
            className="p-select-menu"
            style={menuStyle ?? MEASURE_STYLE}
            onKeyDown={handleKeyDown}
          >
            {showSearch && (
              <div className="p-select-search-wrap">
                <svg
                  width={13}
                  height={13}
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <circle cx="11" cy="11" r="8" />
                  <path d="m21 21-4.3-4.3" />
                </svg>
                <input
                  ref={searchRef}
                  type="text"
                  className="p-select-search"
                  placeholder={searchPlaceholder}
                  value={query}
                  onChange={(ev) => {
                    setQuery(ev.target.value);
                    setActiveIndex(0);
                  }}
                />
              </div>
            )}

            <div className="p-select-list">
              {filtered.length === 0 ? (
                <div className="p-select-empty">没有匹配的选项</div>
              ) : (
                filtered.map((opt, idx) => {
                  const isSelected = opt.value === value;
                  const isHighlighted = idx === activeIndex;
                  return (
                    <button
                      key={opt.value || '__empty__'}
                      type="button"
                      role="option"
                      aria-selected={isSelected}
                      data-highlighted={isHighlighted ? 'true' : undefined}
                      disabled={opt.disabled}
                      className={`p-select-option${isSelected ? ' is-selected' : ''}${isHighlighted ? ' is-highlighted' : ''}`}
                      onMouseEnter={() => {
                        if (!opt.disabled) setActiveIndex(idx);
                      }}
                      onClick={() => commitOption(opt)}
                    >
                      <span className="p-select-option-main">
                        {opt.dot && <span className={`p-select-dot ${opt.dot}`} aria-hidden="true" />}
                        <span className="p-select-option-copy">
                          <span className="p-select-option-label">{opt.label}</span>
                          {opt.sublabel && (
                            <span className="p-select-option-sub">{opt.sublabel}</span>
                          )}
                        </span>
                      </span>
                      {(opt.badges && opt.badges.length > 0) && (
                        <span className="p-select-badges">
                          {opt.badges.map((b, bIdx) => (
                            <span key={bIdx} className="p-select-badge">{b}</span>
                          ))}
                        </span>
                      )}
                      <span className="p-select-check" aria-hidden="true">
                        {isSelected ? (
                          <svg
                            width={15}
                            height={15}
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="2.4"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          >
                            <path d="M20 6 9 17l-5-5" />
                          </svg>
                        ) : null}
                      </span>
                    </button>
                  );
                })
              )}
            </div>
          </div>,
          portalTarget,
        )}
    </div>
  );
}
