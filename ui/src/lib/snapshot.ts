/**
 * 外壳启动时的空快照。
 *
 * 单独成模块是为了让没有应用外壳的地方（页面注册表的渲染测试、预览）
 * 也能拿到同一份种子，而不是各自手写一个形状不全的对象。
 */
import type { Snapshot } from '../types';

export const emptySnapshot: Snapshot = {
  helpers: [],
  tasks: [],
  agentSessions: {
    counts: {
      total: 0,
      running: 0,
      completed: 0,
      failed: 0,
      cancelled: 0,
      byStatus: {},
      byKind: {},
    },
    sessions: [],
  },
};