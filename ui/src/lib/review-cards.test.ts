import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { inferRecoveryAction, parseConfirmationMessage, parseRawError } from './review-cards';
import { TurnAttemptCard } from '../components/TurnAttemptCard';

describe('parseConfirmationMessage', () => {
  it('splits shell confirmations into prose, code, meta and note blocks without losing lines', () => {
    const message = [
      '将以当前系统用户身份运行以下 PowerShell 命令：',
      '命令：',
      'Write-Output "a <b> & c"; Get-Date',
      '工作目录：E:\\work',
      'Shell：C:\\Windows\\System32\\powershell.exe',
      '',
      '去向：这个操作返回的文本会加入对话。',
    ].join('\n');

    const blocks = parseConfirmationMessage(message);
    expect(blocks).toEqual([
      { kind: 'prose', text: '将以当前系统用户身份运行以下 PowerShell 命令：' },
      { kind: 'code', label: '命令：', lines: ['Write-Output "a <b> & c"; Get-Date'] },
      { kind: 'meta', lines: ['工作目录：E:\\work', 'Shell：C:\\Windows\\System32\\powershell.exe'] },
      { kind: 'note', text: '去向：这个操作返回的文本会加入对话。' },
    ]);
  });
});

describe('parseRawError', () => {
  it('extracts multi-provider fallback rows cleanly even when details contain semicolons', () => {
    const raw =
      '默认模型和备用模型都没能回答：mu / DeepSeek-V4.1-Flash: Provider request failed: 403；模型接口鉴权失败，请检查 API Key 和权限。；dudu / qwen3.8-27b: 模型请求超过总等待时限';

    const parsed = parseRawError(raw);
    expect(parsed.intro).toBe('默认模型和备用模型都没能回答');
    expect(parsed.entries).toEqual([
      {
        source: 'mu / DeepSeek-V4.1-Flash',
        detail: 'Provider request failed: 403；模型接口鉴权失败，请检查 API Key 和权限。',
      },
      {
        source: 'dudu / qwen3.8-27b',
        detail: '模型请求超过总等待时限',
      },
    ]);
  });

  it('keeps non-fallback errors as plain raw text', () => {
    const parsed = parseRawError('RuntimeError: connection reset by peer');
    expect(parsed.entries).toEqual([]);
    expect(parsed.raw).toBe('RuntimeError: connection reset by peer');
  });
});

describe('TurnAttemptCard', () => {
  it('renders archived fallback errors with structured provider items and compact preview', () => {
    const html = renderToStaticMarkup(createElement(TurnAttemptCard, {
      text: '还没有可用的模型配置，请先在模型设置中完成配置。',
      raw: '默认模型和备用模型都没能回答：mu / DeepSeek-V4.1-Flash: 403 鉴权失败；dudu / qwen3.8-27b: 请求超时',
      archived: true,
      retryHere: true,
      retryBusy: false,
      bridgeReady: true,
      onRetry: () => {},
    }));
    expect(html).toContain('rc-attempt-archived');
    expect(html).toContain('上次尝试未完成 · 记录已保留');
    expect(html).toContain('mu / DeepSeek-V4.1-Flash');
    expect(html).toContain('dudu / qwen3.8-27b');
    expect(html).toContain('复制详情');
  });

  it('shows quick-fix action for recoverable errors and hides it on budget boundaries', () => {
    const html = renderToStaticMarkup(createElement(TurnAttemptCard, {
      text: '模型接口鉴权失败（401），请检查 API Key。',
      raw: '401 Unauthorized',
      archived: false,
      retryHere: true,
      retryBusy: false,
      bridgeReady: true,
      onRetry: () => {},
      onQuickFix: () => {},
    }));
    expect(html).toContain('打开模型设置');

    const budgetHtml = renderToStaticMarkup(createElement(TurnAttemptCard, {
      text: '本轮已达到工具调用上限，请确认后继续。',
      budget: true,
      archived: false,
      retryHere: true,
      retryBusy: false,
      bridgeReady: true,
      onRetry: () => {},
      onQuickFix: () => {},
    }));
    expect(budgetHtml).not.toContain('打开模型设置');
    expect(budgetHtml).not.toContain('检查模型设置');
  });
});

describe('inferRecoveryAction', () => {
  it('routes auth/model, workspace/sandbox, and plugin/MCP failures to the right settings page', () => {
    expect(inferRecoveryAction('还没有可用的模型配置')).toEqual({ kind: 'models', label: '打开模型设置' });
    expect(inferRecoveryAction('请求失败', 'Provider request failed: 403')).toEqual({ kind: 'models', label: '打开模型设置' });
    expect(inferRecoveryAction('PathSandboxError: 路径不在当前工作区内')).toEqual({ kind: 'workspace', label: '查看执行与工作区' });
    expect(inferRecoveryAction('MCP 服务暂时离线，插件未启用')).toEqual({ kind: 'plugins', label: '打开插件设置' });
    expect(inferRecoveryAction('发生了一般性解析异常')).toBeNull();
  });
});
