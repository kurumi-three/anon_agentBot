import { describe, expect, it } from 'vitest';
import {
  stageActivityLabel,
  type StagePhase,
  type StageSync,
} from './stage';

function stage(
  phase: StagePhase,
  overrides: Partial<StageSync> = {},
): StageSync {
  return {
    phase,
    round: 0,
    maxRound: 0,
    moderatorReason: null,
    activeSpeakerId: null,
    activeThinking: false,
    speakerMessageId: null,
    speakerText: '',
    spokenIds: [],
    summaryReady: false,
    agentStates: {},
    handoffs: [],
    resources: [],
    ...overrides,
  };
}

describe('stageActivityLabel', () => {
  it('区分单 Agent 执行与多 Agent 讨论', () => {
    const speaking = stage('speaking', {
      activeSpeakerId: 'helper-1',
    });
    expect(stageActivityLabel('task', speaking)).toBe('执行中');
    expect(stageActivityLabel('discussion', speaking)).toBe('讨论中');
  });

  it('优先显示思考、等待确认和主桌宠交付状态', () => {
    expect(
      stageActivityLabel(
        'task',
        stage('speaking', { activeThinking: true }),
      ),
    ).toBe('思考中');
    expect(
      stageActivityLabel(
        'task',
        stage('speaking', {
          agentStates: {
            'helper-1': { status: 'waiting' },
          },
        }),
      ),
    ).toBe('等待确认');
    expect(stageActivityLabel('discussion', stage('summarizing'))).toBe(
      '主桌宠整理交付中',
    );
  });
});
