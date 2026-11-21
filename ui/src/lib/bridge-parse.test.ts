import { describe, expect, it } from 'vitest';
import { parseSnapshot } from '../bridge';

/**
 * parseSnapshot 是白名单式重建：只挑出它认识的键，其余静默丢弃。
 * 这个特性很容易在给快照加新字段时被踩到——后端下发正常、前端永远
 * 拿到 undefined，且不报错。这里把已接入的字段逐一锁住。
 */
describe('parseSnapshot', () => {
  const payload = JSON.stringify({
    schemaVersion: 2,
    assistant: { id: 'pet', name: '桌宠', roleId: '', targetId: 't', description: 'd' },
    helpers: [{ id: 'h1' }],
    agentTargets: [{ id: 'a1' }],
    tasks: [{ id: 'task-1', title: 't', desc: '', status: 'pending' }],
    agentSessions: { counts: { total: 3 }, sessions: [{ id: 's1' }] },
    workspace: { id: 'w1' },
    knowledge: [{ id: 'k1' }],
    theme: {
      presetId: 'kolo',
      mode: 'Dark',
      dark: true,
      brand: '#E05252',
      accent: '#A07BE0',
    },
  });

  it('保留 theme —— 回归锁', () => {
    // 白名单漏掉 theme 时，react 侧 applyTheme 永远拿到 undefined：
    // data-theme 被设成 light、品牌色回退默认，表现为「切主题没反应」。
    const snapshot = parseSnapshot(payload);
    expect(snapshot.theme).toBeDefined();
    expect(snapshot.theme?.presetId).toBe('kolo');
    expect(snapshot.theme?.dark).toBe(true);
    expect(snapshot.theme?.brand).toBe('#E05252');
  });

  it('保留既有字段', () => {
    const snapshot = parseSnapshot(payload);
    expect(snapshot.schemaVersion).toBe(2);
    expect(snapshot.helpers).toHaveLength(1);
    expect(snapshot.tasks).toHaveLength(1);
    expect(snapshot.agentTargets).toHaveLength(1);
    expect(snapshot.knowledge).toHaveLength(1);
    expect(snapshot.workspace).toEqual({ id: 'w1' });
    expect(snapshot.agentSessions.counts.total).toBe(3);
  });

  it('缺失字段走安全默认值', () => {
    const snapshot = parseSnapshot('{}');
    expect(snapshot.schemaVersion).toBe(1);
    expect(snapshot.helpers).toEqual([]);
    expect(snapshot.tasks).toEqual([]);
    expect(snapshot.knowledge).toEqual([]);
    expect(snapshot.agentSessions.sessions).toEqual([]);
    expect(snapshot.theme).toBeUndefined();
  });

  it('坏 JSON 不抛异常，且不给出错误的主题', () => {
    const snapshot = parseSnapshot('{not json');
    expect(snapshot.schemaVersion).toBe(1);
    // 解析失败时主题留空，让界面退回默认色而不是闪成错误值
    expect(snapshot.theme).toBeUndefined();
  });

  it('数组字段类型不对时回退为空数组', () => {
    const snapshot = parseSnapshot(JSON.stringify({ helpers: 'nope', tasks: 5 }));
    expect(snapshot.helpers).toEqual([]);
    expect(snapshot.tasks).toEqual([]);
  });
});
