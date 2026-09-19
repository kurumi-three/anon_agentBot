import { describe, expect, it } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { TaskComposerDialog } from './TaskComposerDialog';
import { TaskContractPanel } from './TaskContractPanel';
import { EvaluationPanel } from './EvaluationPanel';
import { taskContractDraft } from '../lib/task-contract';
import type { AgentSessionCard } from '../types';

const contract = { scope: 'Only docs/', constraints: 'Do not delete files', acceptanceCriteria: ['Install guide', 'Startup guide'] };

describe('pre-execution task confirmation', () => {
  it('keeps advanced fields optional and collapsed with a single start action', () => {
    const html = renderToStaticMarkup(createElement(TaskComposerDialog, {
      open: true, assistantName: 'Pet', busy: false, onClose: () => {}, onSubmit: () => {},
    }));
    expect(html).toContain('执行前任务确认（可选）');
    expect(html).not.toContain('<details class="task-confirmation" open');
    for (const label of ['操作范围', '限制要求', '验收条件', '仍会单独询问', '开始执行']) expect(html).toContain(label);
    expect(html).not.toContain('新增帮手');
  });

  it('normalizes lines and rejects excessive criteria instead of silently losing requirements', () => {
    expect(taskContractDraft('  docs/ ', '', ' One\n\nTwo\r\n One ')).toEqual({
      scope: 'docs/', constraints: '', acceptanceCriteria: ['One', 'Two'],
    });
    expect(() => taskContractDraft('', '', Array.from({ length: 21 }, (_, i) => `criterion ${i}`).join('\n'))).toThrow();
    expect(() => taskContractDraft('', '', 'x'.repeat(501))).toThrow();
  });

  it('shows saved requirements as text and remains absent for legacy histories', () => {
    expect(renderToStaticMarkup(createElement(TaskContractPanel, {}))).toBe('');
    const html = renderToStaticMarkup(createElement(TaskContractPanel, { contract }));
    for (const text of [contract.scope, contract.constraints, ...contract.acceptanceCriteria]) expect(html).toContain(text);
    const malicious = renderToStaticMarkup(createElement(TaskContractPanel, { contract: { scope: '<script>alert(1)</script>' } }));
    expect(malicious).not.toContain('<script>');
  });

  it('keeps original acceptance visible separately from optional extra criteria', () => {
    const html = renderToStaticMarkup(createElement(EvaluationPanel, {
      card: { id: 'one', status: 'completed', kind: 'task' } as AgentSessionCard,
      taskContract: contract, evaluation: null, history: [], deliverable: 'Done', busy: null, bridgeReady: true,
      onBegin: () => {}, onSubmit: () => {}, onRework: () => {}, onAutoReview: () => {},
    }));
    expect(html).toContain('Install guide');
    expect(html).toContain('Startup guide');
    expect(html).toContain('不会替换原条件');
    expect(html).toContain('补充验收条件');
  });
});
