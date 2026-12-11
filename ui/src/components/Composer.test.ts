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

  it('shows ■ 停止 instead of send, and no separate pause control', () => {
    const html = chat('running');
    expect(html).toContain('aria-label="停止本次回复"');
    expect(html).toContain('■ 停止');
    expect(html).not.toContain('>发送<');
    expect(html).not.toContain('暂停');
    expect(html).toContain('<textarea');
  });

  it('turns into busy send label once something is typed, following busySendMode', () => {
    const queueHtml = chat('running', '再补充一点');
    expect(queueHtml).toContain('>排队发送<');
    expect(queueHtml).not.toContain('■ 停止');

    const steerHtml = chat('running', '立刻改方案', { busySendMode: 'steer' });
    expect(steerHtml).toContain('>立即补充<');
    expect(steerHtml).not.toContain('■ 停止');
  });

  it('offers the other send mode on a caret menu so it is reachable without the shortcut', () => {
    const queueHtml = chat('running', '再补充一点');
    // 箭头按钮常驻，菜单内容点开后才渲染（收起态不该带说明文字）。
    expect(queueHtml).toContain('send-btn-caret');
    expect(queueHtml).toContain('aria-label="改用立即补充"');
    expect(queueHtml).toContain('aria-haspopup="menu"');
    expect(queueHtml).not.toContain('send-split-menu');
    // 分裂按钮在场时底部不再重复发送方式，只留换行和命令提示。
    expect(queueHtml).toContain('Shift + Enter 换行 · 输入 / 调用命令');
    expect(queueHtml).not.toContain('Ctrl + Enter 排队发送 · Shift');

    const steerHtml = chat('running', '立刻改方案', { busySendMode: 'steer' });
    expect(steerHtml).toContain('aria-label="改用排队发送"');
  });

  it('renders QueueDock and steer-all placeholder when queued messages exist', () => {
    const html = chat('running', '', {
      queuedCommands: [{
        id: 'cmd-1',
        session_id: 's-1',
        command_type: 'append_instruction',
        target_agent_id: 'coordinator',
        content: '顺便补一下单测',
        status: 'pending',
        delivery: 'queue',
        client_submit_id: 'sub-1',
        result: {},
        error: '',
        created_at: '',
        updated_at: '',
      }],
      onUpdateQueue: async () => true,
    });
    expect(html).toContain('data-queue-dock');
    expect(html).toContain('顺便补一下单测');
    expect(html).toContain('Ctrl+Enter 立即补充全部排队消息');
  });

  it('shows the stop progress', () => {
    expect(chat('running', '', { stopBusy: true })).toContain('停止中…');
  });

  it('a paused chat (from an older build) can still be resumed', () => {
    const html = chat('paused');
    expect(html).toContain('继续执行');
    expect(html).not.toContain('■ 停止');
  });

  it('tasks keep their pause control and send button', () => {
    const html = render('running');
    expect(html).toContain('暂停');
    expect(html).not.toContain('■ 停止');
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

  it('shows a one-click continue bar when paused on tool_budget and hides it otherwise', () => {
    const noop = () => {};
    const pausedHtml = renderToStaticMarkup(createElement(Composer, {
      mode: 'continue',
      card: {
        id: 's-budget', kind: 'chat', status: 'interrupted', errorReason: 'tool_budget',
        latestTurnId: 't-2', agent_target_id: 'pet', participants: [],
      } as unknown as AgentSessionCard,
      discussionDraft: '', onDiscussionDraft: noop, onSendInstruction: noop, onTogglePause: noop,
      controlBusy: null, pendingControlCount: 0,
      continueDraft: '', onContinueDraft: noop, onContinue: noop, continueBusy: false,
      onContinueBudget: noop,
      retryBusy: false,
    }));
    expect(pausedHtml).toContain('composer-budget-bar');
    expect(pausedHtml).toContain('本轮已用完工具步数');
    expect(pausedHtml).toContain('继续执行');

    const busyHtml = renderToStaticMarkup(createElement(Composer, {
      mode: 'continue',
      card: {
        id: 's-budget', kind: 'chat', status: 'interrupted', errorReason: 'tool_budget',
        latestTurnId: 't-2', agent_target_id: 'pet', participants: [],
      } as unknown as AgentSessionCard,
      discussionDraft: '', onDiscussionDraft: noop, onSendInstruction: noop, onTogglePause: noop,
      controlBusy: null, pendingControlCount: 0,
      continueDraft: '', onContinueDraft: noop, onContinue: noop, continueBusy: false,
      onContinueBudget: noop,
      retryBusy: true,
    }));
    expect(busyHtml).toContain('正在继续…');

    const completedHtml = renderToStaticMarkup(createElement(Composer, {
      mode: 'continue',
      card: {
        id: 's-done', kind: 'chat', status: 'completed', errorReason: null, participants: [],
      } as unknown as AgentSessionCard,
      discussionDraft: '', onDiscussionDraft: noop, onSendInstruction: noop, onTogglePause: noop,
      controlBusy: null, pendingControlCount: 0,
      continueDraft: '', onContinueDraft: noop, onContinue: noop, continueBusy: false,
      onContinueBudget: noop,
    }));
    expect(completedHtml).not.toContain('composer-budget-bar');
  });

  it('renders circular context ring and inline model slot inside the unified composer form', () => {
    const noop = () => {};
    const html = renderToStaticMarkup(createElement(Composer, {
      mode: 'continue',
      card: { id: 's-ring', kind: 'chat', status: 'completed', participants: [] } as unknown as AgentSessionCard,
      discussionDraft: '', onDiscussionDraft: noop, onSendInstruction: noop, onTogglePause: noop,
      controlBusy: null, pendingControlCount: 0,
      continueDraft: '', onContinueDraft: noop, onContinue: noop, continueBusy: false,
      contextMeter: {
        estimatedTokens: 96000,
        contextWindow: 128000,
        percent: 75,
        tone: 'warn',
        label: '上下文 ~96.0K / 128K (75%)',
      },
      onCompact: async () => ({ ok: true }),
      modelSwitcher: createElement('span', { className: 'mock-model' }, 'DeepSeek'),
    }));
    expect(html).toContain('context-ring-btn tone-warn');
    expect(html).toContain('75%');
    expect(html).toContain('mock-model');
    expect(html).toContain('is-icon-only');
  });
});
