import { describe, expect, it } from 'vitest';
import type { AgentSessionCard, SessionEvaluation } from '../types';
import {
  acceptanceLabel,
  acceptanceState,
  acceptanceTone,
  sessionKindLabel,
  sessionCategory,
  sessionStatusLabel,
  runtimeEventReducer,
  emptyLiveRuns,
} from './derive';

const evaluation = (status: string, stale = false): SessionEvaluation => ({
  id: 'e1', session_id: 's1', status, criteria: [], results: [], summary: '',
  evaluator_id: '', execution_version: 2, execution_completed_at: '',
  created_at: '', updated_at: '', stale,
});

describe('acceptance state', () => {
  it('keeps ordinary conversations out of task acceptance', () => {
    expect(acceptanceState({ kind: 'chat', status: 'completed', evaluation: null })).toBe('');
    expect(sessionKindLabel('chat')).toBe('日常对话');
    expect(sessionStatusLabel('running', 'chat')).toBe('回复中');
  });
  const card = (status: string, evaluationRecord?: SessionEvaluation | null) =>
    ({ status, evaluation: evaluationRecord } as AgentSessionCard);

  it('只有执行完成的会话才有验收状态；失败/取消/运行中没有', () => {
    expect(acceptanceState(card('failed'))).toBe('');
    expect(acceptanceState(card('cancelled', evaluation('accepted')))).toBe('');
    expect(acceptanceState(card('running', evaluation('accepted')))).toBe('');
  });

  it('执行完成但没人验收 → 待验收；旧结论过期 → 待重新验收', () => {
    expect(acceptanceState(card('completed'))).toBe('pending');
    expect(acceptanceState(card('completed', null))).toBe('pending');
    expect(acceptanceState(card('completed', evaluation('accepted', true)))).toBe('stale');
    expect(acceptanceLabel('stale')).toBe('待重新验收');
  });

  it('验收结论与执行状态分开显示，执行失败和验收未通过是两回事', () => {
    expect(acceptanceState(card('completed', evaluation('rejected')))).toBe('rejected');
    expect(acceptanceLabel('rejected')).toBe('未通过');
    expect(sessionStatusLabel('completed', 'task')).toBe('已完成');
    expect(acceptanceTone('rejected')).toBe('error');
    expect(acceptanceTone('accepted')).toBe('done');
    expect(acceptanceTone('pending')).toBe('review');
    expect(acceptanceState(card('completed', evaluation('blocked')))).toBe('blocked');
    expect(acceptanceState(card('completed', evaluation('evaluating')))).toBe('evaluating');
  });
});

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
});
