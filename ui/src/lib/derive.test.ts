import { describe, expect, it } from 'vitest';
import { sessionKindLabel, sessionStatusLabel } from './derive';

describe('session labels', () => {
  it('把 running 解释为任务运行状态，而不是统一写成讨论模式', () => {
    expect(sessionStatusLabel('running', 'task')).toBe('执行中');
    expect(sessionStatusLabel('running', 'agent')).toBe('执行中');
    expect(sessionStatusLabel('running', 'delegation')).toBe('协作中');
    expect(sessionStatusLabel('running', 'discussion')).toBe('讨论中');
  });

  it('使用能力协作语义描述会话类型和终局', () => {
    expect(sessionKindLabel('task')).toBe('单 Agent 执行');
    expect(sessionKindLabel('discussion')).toBe('多 Agent 讨论');
    expect(sessionKindLabel('delegation')).toBe('多 Agent 协作');
    expect(sessionStatusLabel('completed', 'discussion')).toBe('已完成');
  });
});
