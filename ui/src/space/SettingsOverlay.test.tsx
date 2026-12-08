// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, expect, it, vi } from 'vitest';
import { SettingsOverlay } from './SettingsOverlay';

describe('SettingsOverlay', () => {
  it('renders centered dialog with embed=1 before hash and closes on mask click, Escape, or iframe message', async () => {
    const closeSettings = vi.fn();
    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);
    try {
      await act(async () => {
        root.render(
          <SettingsOverlay
            settingsUrl="http://127.0.0.1:18790/admin#models"
            settingsLoading={false}
            closeSettings={closeSettings}
          />,
        );
      });
      const frame = host.querySelector('iframe.space-settings-frame') as HTMLIFrameElement;
      expect(frame).not.toBeNull();
      expect(frame.getAttribute('src')).toBe('http://127.0.0.1:18790/admin?embed=1#models');

      await act(async () => { (host.querySelector('.space-settings-mask') as HTMLElement).click(); });
      expect(closeSettings).toHaveBeenCalledTimes(1);

      await act(async () => { window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })); });
      expect(closeSettings).toHaveBeenCalledTimes(2);

      await act(async () => {
        window.dispatchEvent(new MessageEvent('message', { data: { type: 'personai:close-settings' }, source: frame.contentWindow, origin: 'http://127.0.0.1:18790' }));
      });
      expect(closeSettings).toHaveBeenCalledTimes(3);
    } finally {
      await act(async () => { root.unmount(); });
      host.remove();
    }
  });

  it('opens modal immediately while loading, keeps iframe warm on close, and navigates via postMessage on reopen', async () => {
    const closeSettings = vi.fn();
    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);
    try {
      await act(async () => {
        root.render(
          <SettingsOverlay settingsUrl="" settingsLoading={true} closeSettings={closeSettings} />,
        );
      });
      expect(host.querySelector('[role="dialog"]')).not.toBeNull();
      expect(host.querySelector('.space-settings-boot')).not.toBeNull();

      await act(async () => {
        root.render(
          <SettingsOverlay
            settingsUrl="http://127.0.0.1:18790/admin/embed?page=settings#token=secret"
            settingsLoading={false}
            closeSettings={closeSettings}
          />,
        );
      });
      const frame = host.querySelector('iframe.space-settings-frame') as HTMLIFrameElement;
      expect(frame).not.toBeNull();
      const initialSrc = frame.getAttribute('src');
      expect(initialSrc).toBe('http://127.0.0.1:18790/admin/embed?page=settings&embed=1#token=secret');

      await act(async () => {
        frame.dispatchEvent(new Event('load'));
      });
      expect(host.querySelector('.space-settings-boot')).toBeNull();

      const postMessageSpy = vi.fn();
      Object.defineProperty(frame, 'contentWindow', {
        value: { postMessage: postMessageSpy },
        configurable: true,
      });

      // Close settings: overlay stays mounted with .is-hidden and does not unmount or clear iframe src.
      await act(async () => {
        root.render(
          <SettingsOverlay settingsUrl="" settingsLoading={false} closeSettings={closeSettings} />,
        );
      });
      expect(host.querySelector('[role="dialog"]')).toBeNull();
      expect(host.querySelector('.space-settings-overlay.is-hidden')).not.toBeNull();
      expect(frame.isConnected).toBe(true);
      expect(frame.getAttribute('src')).toBe(initialSrc);

      // Reopen on another page: keeps same iframe src and navigates via postMessage instead of reloading.
      await act(async () => {
        root.render(
          <SettingsOverlay
            settingsUrl="http://127.0.0.1:18790/admin/embed?page=appearance#token=secret"
            settingsLoading={false}
            closeSettings={closeSettings}
          />,
        );
      });
      expect(host.querySelector('[role="dialog"]')).not.toBeNull();
      expect(frame.getAttribute('src')).toBe(initialSrc);
      expect(postMessageSpy).toHaveBeenCalledWith(
        { type: 'personai:navigate', page: 'appearance', workspaceId: '', reopen: true },
        'http://127.0.0.1:18790',
      );
    } finally {
      await act(async () => { root.unmount(); });
      host.remove();
    }
  });

  it('pre-mounts hidden iframe from prewarmUrl so the very first click opens with zero boot spinner', async () => {
    const closeSettings = vi.fn();
    const host = document.body.appendChild(document.createElement('div'));
    const root = createRoot(host);
    try {
      await act(async () => {
        root.render(
          <SettingsOverlay
            settingsUrl=""
            prewarmUrl="http://127.0.0.1:18790/admin/embed?page=general#token=warm"
            settingsLoading={false}
            closeSettings={closeSettings}
          />,
        );
      });
      expect(host.querySelector('[role="dialog"]')).toBeNull();
      expect(host.querySelector('.space-settings-overlay.is-hidden')).not.toBeNull();
      const frame = host.querySelector('iframe.space-settings-frame') as HTMLIFrameElement;
      expect(frame).not.toBeNull();
      expect(frame.getAttribute('src')).toBe('http://127.0.0.1:18790/admin/embed?page=general&embed=1#token=warm');

      await act(async () => {
        frame.dispatchEvent(new Event('load'));
      });

      // First user click opens Settings: already ready, zero boot spinner, no src reload.
      await act(async () => {
        root.render(
          <SettingsOverlay
            settingsUrl="http://127.0.0.1:18790/admin/embed?page=general#token=warm"
            prewarmUrl="http://127.0.0.1:18790/admin/embed?page=general#token=warm"
            settingsLoading={false}
            closeSettings={closeSettings}
          />,
        );
      });
      expect(host.querySelector('[role="dialog"]')).not.toBeNull();
      expect(host.querySelector('.space-settings-boot')).toBeNull();
      expect(frame.getAttribute('src')).toBe('http://127.0.0.1:18790/admin/embed?page=general&embed=1#token=warm');
    } finally {
      await act(async () => { root.unmount(); });
      host.remove();
    }
  });
});


it('isolates background focus, ignores unrelated messages, and restores focus on close and unmount', async () => {
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  const trigger = document.body.appendChild(document.createElement('button'));
  trigger.focus();
  const close = vi.fn();
  const render = (open: boolean) => root.render(<SettingsOverlay settingsUrl={open ? 'http://127.0.0.1:18790/admin#token=fixture' : ''} settingsLoading={false} closeSettings={close} />);
  try {
    await act(async () => render(true));
    expect(trigger.inert).toBe(true);
    expect(document.activeElement).toBe(host.querySelector('.space-settings-close'));
    const overlay = host.querySelector<HTMLElement>('.space-settings-overlay')!;
    const frame = host.querySelector<HTMLIFrameElement>('iframe')!;
    await act(async () => window.dispatchEvent(new MessageEvent('message', { data: { type: 'personai:close-settings' } })));
    expect(close).not.toHaveBeenCalled();
    await act(async () => window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', isComposing: true })));
    expect(close).not.toHaveBeenCalled();
    await act(async () => render(false));
    expect(trigger.inert).toBe(false);
    expect(overlay.inert).toBe(true);
    expect(frame.tabIndex).toBe(-1);
    expect(document.activeElement).toBe(trigger);
    await act(async () => render(true));
    expect(overlay.inert).toBe(false);
    await act(async () => root.unmount());
    expect(trigger.inert).toBe(false);
    expect(document.activeElement).toBe(trigger);
  } finally { host.remove(); trigger.remove(); }
});


it('syncs theme without reopening or navigating an already loaded settings page', async () => {
  const host = document.body.appendChild(document.createElement('div'));
  const root = createRoot(host);
  const props = { settingsUrl: 'http://127.0.0.1:18790/admin/embed?page=general#token=fixture', settingsLoading: false, closeSettings: vi.fn() };
  try {
    await act(async () => root.render(<SettingsOverlay {...props} dark={false} />));
    const frame = host.querySelector('iframe')!;
    const src = frame.getAttribute('src');
    const postMessage = vi.fn();
    Object.defineProperty(frame, 'contentWindow', { value: { postMessage }, configurable: true });
    await act(async () => frame.dispatchEvent(new Event('load')));
    postMessage.mockClear();
    await act(async () => root.render(<SettingsOverlay {...props} dark />));
    expect(host.querySelector('iframe')).toBe(frame);
    expect(frame.getAttribute('src')).toBe(src);
    expect(postMessage.mock.calls).toEqual([
      [{ type: 'personai:theme-sync', theme: 'dark', brand: {} }, 'http://127.0.0.1:18790'],
    ]);
    postMessage.mockClear();
    await act(async () =>
      root.render(
        <SettingsOverlay
          {...props}
          dark
          theme={{ presetId: 'rose', mode: 'Dark', dark: true, brand: '#f43f5e', accent: '#fb7185' }}
        />,
      ),
    );
    expect(postMessage.mock.calls).toEqual([
      [
        {
          type: 'personai:theme-sync',
          theme: 'dark',
          brand: { '--brand': '#f43f5e', '--brand-accent': '#fb7185' },
        },
        'http://127.0.0.1:18790',
      ],
    ]);
  } finally { await act(async () => root.unmount()); host.remove(); }
});
