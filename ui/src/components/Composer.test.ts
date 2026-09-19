import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Composer } from './Composer';
import type { AgentSessionCard } from '../types';

function render(status: string, mode: 'agent-live' | 'blocked' = 'agent-live') {
  const noop = () => {};
  return renderToStaticMarkup(createElement(Composer, {
    mode, card: { status, participants: [] } as unknown as AgentSessionCard,
    discussionDraft: 'Only recent docs', onDiscussionDraft: noop,
    discussionTarget: 'coordinator', onDiscussionTarget: noop,
    onSendInstruction: noop, onTogglePause: noop, onReconverge: noop,
    controlBusy: null, pendingControlCount: 1,
    continueDraft: '', onContinueDraft: noop, onContinue: noop, continueBusy: false,
    onRetryAsTask: noop, retryBusy: false,
  }));
}

describe('live pet task controls', () => {
  it('keeps input available without member selection or multi-agent commands', () => {
    const html = render('running');
    expect(html).toContain('<textarea');
    expect(html).toContain('Only recent docs');
    expect(html).toContain('暂停');
    expect(html).toContain('已收到 1 条指令');
    expect(html).not.toContain('<select');
    expect(html).not.toContain('重新整理交付');
  });

  it('distinguishes a requested pause from an effective pause and keeps input', () => {
    expect(render('pausing')).toContain('准备暂停：等待当前模型请求或工具操作结束');
    expect(render('paused')).toContain('已暂停。可以先补充要求');
    expect(render('paused')).toContain('继续执行');
    expect(render('paused')).toContain('<textarea');
  });

  it('does not offer unavailable controls when the live binding is lost', () => {
    expect(render('running', 'blocked')).toContain('任务控制暂时不可用');
    expect(render('running', 'blocked')).not.toContain('<textarea');
  });
});
