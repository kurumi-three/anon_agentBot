import { describe, expect, it } from 'vitest';
import type { AgentSessionCard } from '../types';
import {
  initializeSessionReadState,
  markSessionSeen,
  parseSessionReadState,
  sessionUnreadCount,
} from './session-read-state';

const card = (id: string, latestVersion: number) =>
  ({ id, latestVersion } as AgentSessionCard);

describe('session read state', () => {
  it('uses the current version as the first-seen baseline', () => {
    expect(initializeSessionReadState({}, [card('s1', 8)])).toEqual({ s1: 8 });
  });

  it('counts only durable versions after the watermark', () => {
    expect(sessionUnreadCount({ s1: 3 }, card('s1', 5))).toBe(2);
    expect(sessionUnreadCount({ s1: 8 }, card('s1', 5))).toBe(0);
  });

  it('never moves a read watermark backwards', () => {
    expect(markSessionSeen({ s1: 7 }, 's1', 4)).toEqual({ s1: 7 });
    expect(markSessionSeen({ s1: 7 }, 's1', 9)).toEqual({ s1: 9 });
  });

  it('ignores broken persisted data', () => {
    expect(parseSessionReadState('{broken')).toEqual({});
    expect(parseSessionReadState('{"s1":"4","s2":-2}')).toEqual({ s1: 4, s2: 0 });
  });
});
