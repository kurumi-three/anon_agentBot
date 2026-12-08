// @vitest-environment happy-dom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { HealthIncidents } from './HealthIncidents';

const health = { checkedAt: '2026-01-01T00:00:00Z', incidents: [{
  id: 'synthetic-incident', title: '演示连接', message: '<script>bad()</script>',
  actionPage: 'demo', fresh: false, lastObservedAt: '2026-01-01T00:00:00Z',
}] };

describe('health incidents', () => {
  it('escapes plugin messages and retains an unavailable observation', () => {
    const html = renderToStaticMarkup(<HealthIncidents health={health} />);
    expect(html).toContain('&lt;script&gt;');
    expect(html).not.toContain('<script>');
    expect(html).toContain('保留上次异常');
    expect(html).toContain('2026-01-01T00:00:00Z');
    expect(renderToStaticMarkup(<HealthIncidents health={{ ...health, incidents: [] }} />)).toBe('');
  });

  it('opens the declared page and removes a recovered incident', async () => {
    const container = document.createElement('div');
    const root = createRoot(container);
    const navigate = vi.fn();
    window.addEventListener('personai:admin-navigate', navigate);
    try {
      await act(async () => root.render(<HealthIncidents health={health} />));
      await act(async () => container.querySelector('button')!.click());
      expect(navigate.mock.calls[0][0].detail).toBe('demo');
      await act(async () => root.render(<HealthIncidents health={{ ...health, incidents: [] }} />));
      expect(container.textContent).toBe('');
    } finally {
      await act(async () => root.unmount());
      window.removeEventListener('personai:admin-navigate', navigate);
    }
  });
});
