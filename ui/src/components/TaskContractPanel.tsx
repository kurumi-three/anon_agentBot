import type { TaskContract } from '../types';

export function TaskContractPanel({ contract }: { contract?: TaskContract }) {
  if (!contract || !(contract.scope || contract.constraints || contract.acceptanceCriteria?.length)) return null;
  return <details className="task-contract-panel">
    <summary>执行前确认的任务约定</summary>
    <div className="task-contract-body">
      {contract.scope && <><strong>操作范围</strong><p>{contract.scope}</p></>}
      {contract.constraints && <><strong>限制要求</strong><p>{contract.constraints}</p></>}
      {!!contract.acceptanceCriteria?.length && <><strong>原验收条件</strong>
        <ul>{contract.acceptanceCriteria.map((label, i) => <li key={i}>{label}</li>)}</ul></>}
      <small>这是任务约定，不是文件系统沙箱，也不替代每次工具操作的授权。历史约定保持不变，补充要求另行记录。</small>
    </div>
  </details>;
}
