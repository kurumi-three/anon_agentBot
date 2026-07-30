import { describe, expect, it } from 'vitest';
import { friendlySessionError } from './derive';

describe('friendlySessionError', () => {
  it('把常见底层异常转换成用户提示', () => {
    expect(friendlySessionError('httpx.ConnectError: connection refused')).toBe(
      '暂时无法连接模型服务，请检查服务是否正在运行。',
    );
    expect(friendlySessionError('No model config available')).toBe(
      '还没有可用的模型配置，请先在模型设置中完成配置。',
    );
  });

  it('不把未知异常原文直接显示给用户', () => {
    const raw = 'Traceback: internal backend detail';
    const visible = friendlySessionError(raw);
    expect(visible).not.toContain(raw);
    expect(visible).toContain('执行过程中中断');
  });
});
