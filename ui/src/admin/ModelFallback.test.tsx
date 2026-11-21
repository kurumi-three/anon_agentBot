import { describe, expect, it } from 'vitest';
import { moved, restText } from './ModelFallback';

// Decision 0018: the fallback list's order and the rest notes.
describe('fallback list order', () => {
  it('swaps neighbours and ignores moves past either end', () => {
    expect(moved(['a', 'b', 'c'], 1, -1)).toEqual(['b', 'a', 'c']);
    expect(moved(['a', 'b', 'c'], 1, 1)).toEqual(['a', 'c', 'b']);
    const list = ['a', 'b'];
    expect(moved(list, 0, -1)).toBe(list);
    expect(moved(list, 1, 1)).toBe(list);
  });
});

describe('rest note', () => {
  it('names the reason and the time left', () => {
    expect(restText('http-429', 42)).toBe('限流，42 秒后再试');
    expect(restText('http-401', 1800)).toBe('鉴权失败，30 分钟后再试');
    expect(restText('http-503', 61)).toBe('服务端错误，2 分钟后再试');
    expect(restText('connect', 60)).toBe('连接失败，1 分钟后再试');
  });
});
