// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest';
import { shouldGuardWheel, useWheelSelectGuard } from './wheel-guard';

function select(options: { focused?: boolean } = {}) {
  const element = document.createElement('select');
  document.body.appendChild(element);
  if (options.focused) {
    element.focus();
    // happy-dom 里 focus() 不一定同步 activeElement，直接对齐
    Object.defineProperty(document, 'activeElement', { configurable: true, get: () => element });
  }
  return element;
}

function resetActiveElement() {
  Object.defineProperty(document, 'activeElement', { configurable: true, get: () => document.body });
}

describe('shouldGuardWheel', () => {
  it('guards a select the user has not focused', () => {
    resetActiveElement();
    expect(shouldGuardWheel(select())).toBe(true);
  });

  it('lets a focused select change value with the wheel', () => {
    expect(shouldGuardWheel(select({ focused: true }))).toBe(false);
  });

  it('ignores everything that is not a select', () => {
    for (const tag of ['input', 'textarea', 'div', 'button', 'label']) {
      const element = document.createElement(tag);
      document.body.appendChild(element);
      expect(shouldGuardWheel(element), tag).toBe(false);
    }
  });

  it('ignores non-element targets', () => {
    expect(shouldGuardWheel(null)).toBe(false);
    expect(shouldGuardWheel(document.createTextNode('text'))).toBe(false);
    expect(shouldGuardWheel(window)).toBe(false);
  });
});

describe('useWheelSelectGuard listener wiring', () => {
  it('registers a non-passive capturing wheel listener that guards unfocused selects', async () => {
    const listeners: Array<{ type: string; listener: EventListener; options: unknown }> = [];
    const removed: Array<{ type: string; options: unknown }> = [];
    const add = vi.spyOn(document, 'addEventListener').mockImplementation(
      (type: string, listener: EventListenerOrEventListenerObject, options?: boolean | AddEventListenerOptions) => {
        listeners.push({ type, listener: listener as EventListener, options });
      });
    const remove = vi.spyOn(document, 'removeEventListener').mockImplementation(
      (type: string, _listener: EventListenerOrEventListenerObject, options?: boolean | EventListenerOptions) => {
        removed.push({ type, options });
      });

    // 用 react-dom 的 act 驱动 useEffect
    const { act } = await import('react-dom/test-utils');
    const { createElement } = await import('react');
    const { createRoot } = await import('react-dom/client');
    const container = document.createElement('div');
    const root = createRoot(container);
    await act(async () => {
      root.render(createElement(function Host() {
        useWheelSelectGuard();
        return null;
      }));
    });

    const wheel = listeners.find(entry => entry.type === 'wheel');
    expect(wheel).toBeTruthy();
    // 必须 capture + passive:false，否则 preventDefault() 无效（React 17+ 的坑）
    expect(wheel?.options).toEqual({ capture: true, passive: false });

    // 守卫逻辑本身：未聚焦 select 拦截，聚焦 select 放行
    resetActiveElement();
    const unfocused = select();
    const focused = select({ focused: true });
    const unfocusedEvent = new WheelEvent('wheel', { bubbles: true, cancelable: true });
    Object.defineProperty(unfocusedEvent, 'target', { value: unfocused });
    wheel!.listener(unfocusedEvent);
    expect(unfocusedEvent.defaultPrevented).toBe(true);

    const focusedEvent = new WheelEvent('wheel', { bubbles: true, cancelable: true });
    Object.defineProperty(focusedEvent, 'target', { value: focused });
    wheel!.listener(focusedEvent);
    expect(focusedEvent.defaultPrevented).toBe(false);

    await act(async () => {
      root.unmount();
    });
    expect(removed.some(entry => entry.type === 'wheel')).toBe(true);
    add.mockRestore(); remove.mockRestore();
  });
});