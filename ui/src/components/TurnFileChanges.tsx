import { useEffect, useState } from 'react';
import type { TurnFileChange } from '../types';
import type { TaskBridgeClient } from '../bridge/types';
import { confirmAction } from './ConfirmDialog';

type Props = { bridge: TaskBridgeClient; sessionId: string; turnId: string; count: number };

function FileDiff({ bridge, sessionId, turnId, file }: Omit<Props, 'count'> & { file: TurnFileChange }) {
  const [open, setOpen] = useState(false);
  const [diff, setDiff] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    if (!open) return;
    let active = true;
    setError('');
    void bridge.turnFileChanges!(sessionId, turnId, file.id).then(result => {
      if (!active) return;
      if (result.ok) setDiff(result.diff || '');
      else setError(result.error || '读取差异失败');
    }).catch(() => { if (active) setError('读取差异失败，请重新展开'); });
    return () => { active = false; };
  }, [open, bridge, sessionId, turnId, file.id]);
  const syntax = file.state === 'applied' && !file.uncertain ? file.syntaxStatus : null;
  let label = '';
  if (syntax === 'passed') label = '语法通过';
  if (syntax === 'error') label = [file.syntaxLine ? `第 ${file.syntaxLine} 行` : '语法错误', file.syntaxMessage].filter(Boolean).join(' · ');
  if (syntax === 'unavailable') label = ['语法未检查', file.syntaxMessage].filter(Boolean).join(' · ');
  return <li><button type="button" className="change-file" aria-expanded={open} onClick={() => setOpen(!open)}>
    <span>{open ? '▾' : '▸'} {file.path}</span>
    {label && <small className={'change-syntax syntax-' + syntax}>{label}</small>}
    <small>{file.uncertain ? '写入待核实' : file.mixed ? '含外部修改' : file.state === 'undone' ? '已撤销' : file.created ? '新增' : '修改'}</small>
  </button>
    {open && (error ? <p role="alert">{error}</p> : <pre className="change-diff" tabIndex={0}>{diff ? diff.split('\n').map((line, i) =>
      <span key={i} className={line.startsWith('+') ? 'diff-add' : line.startsWith('-') ? 'diff-remove' : undefined}>{line}{'\n'}</span>
    ) : '正在读取差异…'}</pre>)}
  </li>;
}

export function TurnFileChanges({ bridge, sessionId, turnId, count }: Props) {
  const [open, setOpen] = useState(false);
  const [files, setFiles] = useState<TurnFileChange[]>([]);
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [loadError, setLoadError] = useState('');
  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoadError('');
    void bridge.turnFileChanges!(sessionId, turnId).then(result => {
      if (!active) return;
      if (result.ok) setFiles(result.files || []);
      else setLoadError(result.error || '读取文件列表失败');
    }).catch(() => { if (active) setLoadError('读取文件列表失败，请重新展开'); });
    return () => { active = false; };
  }, [open, bridge, sessionId, turnId, count, revision]);

  const undone = files.length > 0 && files.every(file => file.state === 'undone');
  const undo = async () => {
    if (busy || !bridge.undoTurnFiles) return;
    setBusy(true);
    try {
      const approved = await confirmAction({ title: '撤销本轮文件改动？', tone: 'danger', confirmLabel: '撤销本轮改动',
        description: '修改过的文件将恢复到首次写入前，本轮新建的文件将移除。有冲突时会显示具体文件。' });
      if (!approved) return;
      setError('');
      const result = await bridge.undoTurnFiles(sessionId, turnId);
      if (result.ok) setFiles(current => current.map(file => ({ ...file, state: 'undone' })));
      if (!result.ok) setError([result.error || '撤销失败', ...(result.conflicts || [])].join('\n'));
      setRevision(n => n + 1);
    } catch { setError('未收到撤销结果，请重新展开核对'); }
    finally { setBusy(false); }
  };
  return <section className="turn-file-changes">
    <button type="button" className="change-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? '▾' : '▸'} 本轮改动了 {count} 个文件{undone && ' · 已撤销'}
    </button>
    {open && <div className="change-body">
      <small>工作区内由 write_file / edit_file 写入的文件</small>
      {loadError && <p role="alert">{loadError}</p>}
      {!files.length && !loadError && <p role="status">正在读取文件列表…</p>}
      <ul>{files.map(file => <FileDiff key={file.id} {...{ bridge, sessionId, turnId, file }} />)}</ul>
      {error && <p role="alert">{error}</p>}
      {files.length > 0 && !undone && bridge.undoTurnFiles &&
        <button type="button" className="toolbar-btn tiny" disabled={busy} onClick={() => void undo()}>
          {busy ? '处理中…' : '撤销本轮文件改动'}
        </button>}
    </div>}
  </section>;
}
