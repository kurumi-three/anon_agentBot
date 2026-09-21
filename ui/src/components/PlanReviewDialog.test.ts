import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, it, expect } from 'vitest';
import { ApprovedPlanPanel, PlanReviewDialog } from './PlanReviewDialog';
import type { Task } from '../types';

function render(status: string) {
  const task: Task = { id: 'one', title: 'Guide', desc: '', status: 'pending',
    planReview: { revision: 2, status, content: '<script>bad()</script>',
      history: [{ revision: 1, status: 'review', content: 'Original plan' }] } };
  return renderToStaticMarkup(createElement(PlanReviewDialog, { task, busy: false, error: '', onClose() {}, onAction() {} }));
}

describe('pre-execution plan review', () => {
  it('offers approval and revision only for a reviewable plan; content is escaped', () => {
    const html = render('review');
    expect(html).toContain('批准并执行'); expect(html).toContain('退回修改');
    expect(html).toContain('Original plan'); expect(html).not.toContain('<script>');
  });
  it('cannot approve a generating, stale, failed, cancelled or consumed plan', () => {
    for (const state of ['generating', 'stale', 'error', 'cancelled', 'interrupted', 'launching', 'executing'])
      expect(render(state)).not.toContain('>批准并执行<');
    expect(render('interrupted')).toContain('重新生成计划');
    expect(render('executing')).not.toContain('>重新生成计划<');
  });
  it('keeps approved plan visible in history without affecting legacy sessions', () => {
    expect(renderToStaticMarkup(createElement(ApprovedPlanPanel, {}))).toBe('');
    expect(renderToStaticMarkup(createElement(ApprovedPlanPanel, { plan: {
      content: 'Approved steps', revision: 3, approvedAt: '2026-09-20', fingerprint: 'hash',
    } }))).toContain('Approved steps');
  });
});
