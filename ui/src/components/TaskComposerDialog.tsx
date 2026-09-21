import { useEffect, useRef, useState } from 'react';
import type { TaskContract } from '../types';
import { taskContractDraft } from '../lib/task-contract';

// Every new delegation belongs to the desktop pet; no helper setup is required.
export function TaskComposerDialog(props: {
  open: boolean;
  assistantName: string;
  busy: boolean;
  onClose: () => void;
  onSubmit: (title: string, desc: string, contract: TaskContract, planFirst: boolean) => void;
  error?: string;
}) {
  const { open, assistantName, busy, onClose, onSubmit } = props;
  const [title, setTitle] = useState('');
  const [desc, setDesc] = useState('');
  const [scope, setScope] = useState('');
  const [constraints, setConstraints] = useState('');
  const [criteria, setCriteria] = useState('');
  const [expanded, setExpanded] = useState(false);
  const [planFirst, setPlanFirst] = useState(false);
  const previousOpenRef = useRef(false);
  useEffect(() => {
    if (open && !previousOpenRef.current) {
      setTitle('');
      setPlanFirst(false);
      setDesc('');
      setScope(''); setConstraints(''); setCriteria(''); setExpanded(false);
    }
    previousOpenRef.current = open;
  }, [open]);
  if (!open) return null;
  let contract: TaskContract = {};
  let validationError = '';
  try { contract = taskContractDraft(scope, constraints, criteria); }
  catch (error) { validationError = error instanceof Error ? error.message : '请检查任务确认内容'; }

  return (
    <div className="dialog-mask" onClick={busy ? undefined : onClose}>
      <div className="dialog" role="dialog" aria-modal="true" aria-label="发起委托"
        onClick={(event) => event.stopPropagation()}>
        <div className="dialog-head">
          <span>交给 {assistantName}</span>
          <button className="row-action" onClick={onClose} disabled={busy}>关闭</button>
        </div>
        <input value={title} disabled={busy} onChange={(event) => setTitle(event.target.value)}
          placeholder="委托标题，例如：整理本地模型接入方案" aria-label="委托标题" autoFocus />
        <textarea value={desc} disabled={busy} onChange={(event) => setDesc(event.target.value)}
          placeholder="告诉桌宠你要做什么、限制条件和期望结果。" aria-label="委托内容" />
        <details className="task-confirmation" open={expanded} onToggle={(event) => setExpanded(event.currentTarget.open)}>
          <summary>执行前任务确认（可选）{contract.acceptanceCriteria?.length ? ` · ${contract.acceptanceCriteria.length} 条验收条件` : ''}</summary>
          <label>操作范围
            <textarea aria-label="操作范围" value={scope} disabled={busy} maxLength={2000}
              onChange={(event) => setScope(event.target.value)} placeholder="例如：只处理指定项目的 docs 目录" />
          </label>
          <label>限制要求
            <textarea aria-label="限制要求" value={constraints} disabled={busy} maxLength={2000}
              onChange={(event) => setConstraints(event.target.value)} placeholder="例如：不改源码，不删除原文件" />
          </label>
          <label>验收条件（一行一条）
            <textarea aria-label="验收条件" value={criteria} disabled={busy} maxLength={10020}
              onChange={(event) => setCriteria(event.target.value)} placeholder={'包含安装步骤\n包含启动说明\n包含常见问题说明'} />
          </label>
          <small>点击开始后与任务一起保存，供执行、验收和返工复用。上述范围不是沙箱；需要授权的工具仍会单独询问。</small>
        </details>
        <label className="plan-choice">
          <input type="checkbox" checked={planFirst} disabled={busy}
            onChange={(event) => setPlanFirst(event.target.checked)} />
          先出计划，批准后执行（可选）
        </label>
        {planFirst && <small>先生成文字计划，不调用工具或操作文件。你可以批准、退回修改或取消；每次生成或修改计划会调用一次模型。</small>}
        {(validationError || props.error) && <p role="alert" className="warn-copy">{validationError || props.error}</p>}
        <div className="empty-copy compact-empty">
          使用当前桌宠的人设和记忆。桌宠会按需调用已启用的工具，需要确认时在工作动态中询问你。
        </div>
        <div className="dialog-actions">
          <button className="toolbar-btn primary full"
            disabled={busy || Boolean(validationError) || !(title.trim() || desc.trim())}
            onClick={() => onSubmit(title.trim(), desc.trim(), contract, planFirst)}>
            {busy ? '正在提交…' : planFirst ? '生成计划' : '开始执行'}
          </button>
        </div>
      </div>
    </div>
  );
}
