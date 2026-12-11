import { describe, expect, it } from 'vitest';
import {
  sessionKindLabel,
  sessionCategory,
  sessionStatusLabel,
  runtimeEventReducer,
  emptyLiveRuns,
  relativeShortTime,
} from './derive';

describe('session labels', () => {
  it('clears the superseded streaming answer when applying a late requirement', () => {
    const state = runtimeEventReducer(emptyLiveRuns, {
      id: 'delta-1', source: 'test', timestamp: '',
      type: 'agent.runtime.delta', payload: { sessionId: 's1', turnId: 't1', text: 'old answer' },
    });
    const next = runtimeEventReducer(state, {
      id: 'reset-1', source: 'test', timestamp: '',
      type: 'agent.runtime.interaction',
      payload: { sessionId: 's1', turnId: 't1', interaction: { type: 'response_reset' } },
    });
    expect(next.bySession.s1.text).toBe('');
    expect(next.bySession.s1.thinking).toBe(true);
  });
  it('keeps the fallback model that answers this turn (0018) and forgets it on the next turn', () => {
    const event = (type: string, payload: Record<string, unknown>) =>
      ({ id: type, source: 'test', timestamp: '', type, payload: { sessionId: 's1', turnId: 't1', ...payload } });
    let state = runtimeEventReducer(emptyLiveRuns, event('agent.runtime.started', {}));
    state = runtimeEventReducer(state, event('agent.runtime.interaction', { interaction: { type: 'model_fallback', to: 'B / b-model' } }));
    expect(state.bySession.s1.fallbackTo).toBe('B / b-model');
    expect(state.bySession.s1.status).toBe('running');
    state = runtimeEventReducer(state, event('agent.runtime.delta', { text: 'hi' }));
    expect(state.bySession.s1.fallbackTo).toBe('B / b-model');
    state = runtimeEventReducer(state, event('agent.runtime.started', { turnId: 't2' }));
    expect(state.bySession.s1.fallbackTo).toBe('');
  });
  it('把 running 解释为任务运行状态，而不是统一写成讨论模式', () => {
    expect(sessionStatusLabel('running', 'task')).toBe('执行中');
    expect(sessionStatusLabel('running', 'agent')).toBe('执行中');
    expect(sessionStatusLabel('running', 'delegation')).toBe('协作中');
    expect(sessionStatusLabel('running', 'discussion')).toBe('讨论中');
  });

  it('使用能力协作语义描述会话类型和终局', () => {
    expect(sessionKindLabel('task')).toBe('任务');
    expect(sessionCategory('agent')).toBe('task');
    expect(sessionCategory('task')).toBe('task');
    expect(sessionCategory('discussion')).toBe('collaboration');
    expect(sessionCategory('delegation')).toBe('collaboration');
    expect(sessionCategory('chat')).toBe('chat');
    expect(sessionKindLabel('discussion')).toBe('协作记录');
    expect(sessionKindLabel('delegation')).toBe('协作记录');
    expect(sessionStatusLabel('completed', 'discussion')).toBe('已完成');
  });

  it('formats short relative timestamps for sidebar rows', () => {
    const now = Date.parse('2026-12-11T16:00:00Z');
    expect(relativeShortTime('2026-12-11T15:59:30Z', now)).toBe('刚刚');
    expect(relativeShortTime('2026-12-11T15:45:00Z', now)).toBe('15分钟前');
    expect(relativeShortTime('2026-12-11T09:00:00Z', now)).toBe('7小时前');
    expect(relativeShortTime('2026-12-10T10:00:00Z', now)).toBe('昨天');
    expect(relativeShortTime('2026-12-02T10:00:00Z', now)).toBe('9天前');
    expect(relativeShortTime('', now)).toBe('');
  });
});
