import type { TaskContract } from '../types';

export function taskContractDraft(scope: string, constraints: string, criteria: string): TaskContract {
  const acceptanceCriteria = [...new Set(criteria.split(/\r?\n/).map((line) => line.trim()).filter(Boolean))];
  if (scope.length > 2000 || constraints.length > 2000) throw new Error('操作范围和限制要求各最多 2000 字');
  if (acceptanceCriteria.length > 20 || acceptanceCriteria.some((line) => line.length > 500)) {
    throw new Error('验收条件最多 20 条，每条最多 500 字');
  }
  return { scope: scope.trim(), constraints: constraints.trim(), acceptanceCriteria };
}

export function originalCriteria(contract?: TaskContract): Array<{ id: string; label: string; required: boolean }> {
  return (contract?.acceptanceCriteria || []).map((label, i) => ({ id: `contract-${i + 1}`, label, required: true }));
}
