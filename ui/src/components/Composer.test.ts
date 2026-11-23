import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Composer } from './Composer';
import type { AgentSessionCard } from '../types';

function render(status: string, mode: 'agent-live' | 'blocked' | 'discussion' | 'archived' = 'agent-live') {
  const noop = () => {};
  return renderToStaticMarkup(createElement(Composer, {
    mode, card: { status, participants: [] } as unknown as AgentSessionCard,
    discussionDraft: 'Only recent docs', onDiscussionDraft: noop,
    onSendInstruction: noop, onTogglePause: noop,
    controlBusy: null, pendingControlCount: 1,
    continueDraft: '', onContinueDraft: noop, onContinue: noop, continueBusy: false,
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


describe('running chat reply: the send button stops it', () => {
  function chat(status: string, draft = '', fields: Record<string, unknown> = {}) {
    const noop = () => {};
    return renderToStaticMarkup(createElement(Composer, {
      mode: 'agent-live', card: { kind: 'chat', status, participants: [] } as unknown as AgentSessionCard,
      discussionDraft: draft, onDiscussionDraft: noop, onSendInstruction: noop, onTogglePause: noop,
      onStop: noop, stopBusy: false, controlBusy: null, pendingControlCount: 0,
      continueDraft: '', onContinueDraft: noop, onContinue: noop, continueBusy: false, ...fields,
    }));
  }

  it('shows ■ instead of send, and no separate pause control', () => {
    const html = chat('running');
    expect(html).toContain('aria-label="停止本次回复"');
    expect(html).toContain('>■<');
    expect(html).not.toContain('>发送<');
    expect(html).not.toContain('暂停');
    expect(html).toContain('<textarea');
  });

  it('turns back into send once something is typed, to add a request', () => {
    const html = chat('running', '再补充一点');
    expect(html).toContain('>发送<');
    expect(html).not.toContain('>■<');
  });

  it('shows the stop progress', () => {
    expect(chat('running', '', { stopBusy: true })).toContain('停止中…');
  });

  it('a paused chat (from an older build) can still be resumed', () => {
    const html = chat('paused');
    expect(html).toContain('继续执行');
    expect(html).not.toContain('>■<');
  });

  it('tasks keep their pause control and send button', () => {
    const html = render('running');
    expect(html).toContain('暂停');
    expect(html).not.toContain('>■<');
  });
});


describe('legacy task input', () => {
  it('offers a continuation input with an honest new-task explanation after archival', () => {
    const html = render('completed', 'archived');
    expect(html).toContain('<textarea'); expect(html).toContain('创建后续任务');
    expect(html).toContain('原记录保留'); expect(html).toContain('继续处理');
    expect(html).not.toContain('重新放回委托箱');
  });
  it('sends live collaboration requirements through the same input without selecting participants', () => {
    const html = render('running', 'discussion');
    expect(html).toContain('<textarea'); expect(html).not.toContain('<select');
    expect(html).not.toContain('重新整理交付');
  });

  it('renders interactive workspace selector beside permissions for idle sessions', () => {
    const noop = () => {};
    const html = renderToStaticMarkup(createElement(Composer, {
      mode: 'continue',
      card: { id: 's1', kind: 'chat', status: 'completed', participants: [] } as unknown as AgentSessionCard,
      discussionDraft: '', onDiscussionDraft: noop, onSendInstruction: noop, onTogglePause: noop,
      controlBusy: null, pendingControlCount: 0,
      continueDraft: '', onContinueDraft: noop, onContinue: noop, continueBusy: false,
      filePolicy: {
        root: 'E:/demo/my-project', mode: 'workspace-write', approval: 'ask', preset: 'workspace-write',
        revision: 1, enforcement: 'partial', enforcementKind: 'application', limitation: '软件层校验',
        fullAccessAvailable: false,
      },
      onFilePreset: noop,
      onSelectWorkspace: noop,
      onChooseWorkspace: noop,
    }));
    expect(html).toContain('composer-workspace');
    expect(html).toContain('my-project');
    expect(html).toContain('默认权限');
    expect(html).not.toContain('<select');
  });
});
