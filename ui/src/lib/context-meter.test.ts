import { describe, expect, it } from 'vitest';
import { computeContextMeter, estimateTextTokens, formatCompactTokens } from './context-meter';
import { detectAtMention } from '../components/ComposerForm';
import { PROVIDER_PRESETS } from '../admin/provider-presets';

describe('context-meter', () => {
  it('estimates CJK and Latin tokens and formats compact numbers', () => {
    expect(estimateTextTokens('')).toBe(0);
    expect(estimateTextTokens('hello world!')).toBe(3);
    expect(estimateTextTokens('你好世界你好')).toBe(4);
    expect(formatCompactTokens(850)).toBe('850');
    expect(formatCompactTokens(12_800)).toBe('12.8K');
    expect(formatCompactTokens(128_000)).toBe('128K');
    expect(formatCompactTokens(1_000_000)).toBe('1M');
  });

  it('computes ok, warn, and high tones against a context window', () => {
    expect(computeContextMeter(['', undefined], 1000)).toBeNull();

    const noWindow = computeContextMeter(['hello world']);
    expect(noWindow?.tone).toBe('ok');
    expect(noWindow?.percent).toBeUndefined();
    expect(noWindow?.label).toContain('tokens');

    const ok = computeContextMeter(['a'.repeat(400)], 1000);
    expect(ok?.tone).toBe('ok');
    expect(ok?.percent).toBeLessThan(70);

    const warn = computeContextMeter(['a'.repeat(2900)], 1000);
    expect(warn?.tone).toBe('warn');

    const high = computeContextMeter(['a'.repeat(3500)], 1000);
    expect(high?.tone).toBe('high');
  });
});

describe('detectAtMention', () => {
  it('matches @query at start or after whitespace and ignores email addresses', () => {
    expect(detectAtMention('@src/App', 8)).toEqual({ start: 0, end: 8, query: 'src/App' });
    expect(detectAtMention('请看 @README.md 谢谢', 13)).toEqual({ start: 3, end: 13, query: 'README.md' });
    expect(detectAtMention('联系 user@example.com', 19)).toBeNull();
    expect(detectAtMention('hello @', 7)).toEqual({ start: 6, end: 7, query: '' });
  });
});

describe('PROVIDER_PRESETS', () => {
  it('provides unique well-formed presets including DeepSeek, OpenAI, Anthropic, and key-optional Ollama', () => {
    const ids = PROVIDER_PRESETS.map(item => item.id);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids).toEqual(expect.arrayContaining(['deepseek', 'siliconflow', 'moonshot', 'dashscope', 'zhipu', 'openrouter', 'openai', 'anthropic', 'ollama']));
    for (const preset of PROVIDER_PRESETS) {
      expect(preset.baseUrl).toMatch(/^https?:\/\//);
      expect(preset.model.length).toBeGreaterThan(0);
      expect(preset.contextWindow).toBeGreaterThan(0);
    }
    const ollama = PROVIDER_PRESETS.find(item => item.id === 'ollama');
    expect(ollama?.keyOptional).toBe(true);
  });
});
