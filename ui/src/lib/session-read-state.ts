import type { AgentSessionCard } from '../types';

export const READ_STATE_STORAGE_KEY = 'personai.session-read-state.v1';

export type SessionReadState = Record<string, number>;

function version(value: unknown): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? Math.max(0, Math.floor(parsed)) : 0;
}

export function parseSessionReadState(raw: string | null): SessionReadState {
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    return Object.fromEntries(
      Object.entries(parsed)
        .filter(([id]) => Boolean(id))
        .map(([id, value]) => [id, version(value)]),
    );
  } catch {
    return {};
  }
}

export function loadSessionReadState(): SessionReadState {
  if (typeof window === 'undefined') return {};
  try {
    return parseSessionReadState(window.localStorage.getItem(READ_STATE_STORAGE_KEY));
  } catch {
    return {};
  }
}

export function saveSessionReadState(state: SessionReadState): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(READ_STATE_STORAGE_KEY, JSON.stringify(state));
  } catch {
    // Storage can be unavailable in private or embedded browser contexts.
  }
}

export function initializeSessionReadState(
  state: SessionReadState,
  sessions: AgentSessionCard[],
): SessionReadState {
  let changed = false;
  const next = { ...state };
  for (const session of sessions) {
    if (Object.prototype.hasOwnProperty.call(next, session.id)) continue;
    next[session.id] = version(session.latestVersion);
    changed = true;
  }
  return changed ? next : state;
}

export function markSessionSeen(
  state: SessionReadState,
  sessionId: string,
  readThroughVersion: number,
): SessionReadState {
  if (!sessionId) return state;
  const nextVersion = Math.max(version(state[sessionId]), version(readThroughVersion));
  if (nextVersion === version(state[sessionId])) return state;
  return { ...state, [sessionId]: nextVersion };
}

export function sessionUnreadCount(
  state: SessionReadState,
  session: AgentSessionCard,
): number {
  const latest = version(session.latestVersion);
  const seen = Object.prototype.hasOwnProperty.call(state, session.id)
    ? version(state[session.id])
    : latest;
  return Math.max(0, latest - seen);
}
