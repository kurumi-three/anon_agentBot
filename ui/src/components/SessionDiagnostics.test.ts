import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { AgentSessionCard } from '../types';
import { SessionDiagnostics } from './SessionDiagnostics';

const card = { id: 'one', status: 'failed', errorReason: 'network_error' } as AgentSessionCard;
const render = (value: AgentSessionCard, error = '') => renderToStaticMarkup(createElement(
  SessionDiagnostics, { card: value, rawError: error, onDelete: () => {}, deleteBusy: false, bridgeReady: true },
));
describe('session diagnostic details', () => {
  it('explains startup interruption without blaming the provider', () => {
    const html = render({ ...card, status: 'interrupted', errorReason: null });
    expect(html).toContain('上次运行已中断');
    expect(html).toContain('未自动重试');
  });
  it('renders category, advice, escaped error and real actions', () => {
    const html = render(card, '<script>network timeout</script>');
    expect(html).toContain('网络连接失败');
    expect(html).toContain('检查网络');
    expect(html).toContain('&lt;script&gt;');
    expect(html).toContain('复制原始错误');
    expect(html).toContain('删除记录');
  });
  it('does not claim a missing runtime proves a crash or guaranteed deletion', () => {
    const html = render({ ...card, status: 'running', cancellable: false });
    expect(html).toContain('可能是重启遗留');
    expect(html).toContain('再次检查关联运行');
  });
  it('hides old failures after completion', () => {
    expect(render({ ...card, status: 'completed' }, 'old error')).toBe('');
  });
});
