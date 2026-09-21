import { useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { Artifact, ArtifactContent, ArtifactPage, ToolExecution } from '../types';
import { artifactStatus, contentFailureMessage, isTextArtifact } from '../lib/artifacts';
import { ToolExecutionCard } from './ToolExecutionPanel';

export function ArtifactCard({ item, bridge }: { item: Artifact; bridge: TaskBridgeClient | null }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [evidence, setEvidence] = useState<ToolExecution | null>(null);
  const [content, setContent] = useState<ArtifactContent | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const run = async (action: 'check' | 'evidence' | 'content') => {
    if (!bridge || busy) return;
    setBusy(true); setError('');
    try {
      if (action === 'check') {
        const result = await bridge.verifyArtifact(item.session_id, item.id);
        if (!result.ok && alive.current) setError(result.reason === 'check_busy'
          ? '已有文件正在核实，请稍后再试。' : '核实结果未确认，请刷新记录后重试。');
      } else if (action === 'content') {
        const result = await bridge.artifactContent(item.session_id, item.id);
        if (!alive.current) return;
        if (result.ok) setContent(result);
        else { setContent(null); setError(contentFailureMessage(result.reason)); }
      } else {
        const result = await bridge.artifactEvidence(item.session_id, item.id);
        if (alive.current) { setEvidence(result); if (!result) setError('来源工具记录无法读取'); }
      }
    } catch { if (alive.current) setError('读取失败，请重试'); }
    finally { if (alive.current) setBusy(false); }
  };
  // A read is only shown for the file state it was read from; a newer check replaces it.
  const contentCurrent = content && content.artifact?.verification.checkedAt === item.verification.checkedAt;
  return <details className="artifact-card" data-artifact-id={item.id}>
    <summary><strong>{item.path}</strong><span>{artifactStatus(item)}</span></summary>
    <div className="artifact-body">
      <p>工作区：{item.workspace_root}<br />大小：{item.size_bytes} 字节 · 交付：{item.created_at}</p>
      <p>SHA-256：<code>{item.sha256}</code><br />来源工具记录：{item.execution_id}</p>
      <p>{item.verification.message || '此项由成功执行的工具登记，尚未读取当前文件核实。'}
        {item.verification.checkedAt && <><br />核实时间：{item.verification.checkedAt}（只代表该时刻）</>}</p>
      <div className="interaction-actions">
        <button className="toolbar-btn tiny" disabled={!bridge || busy} onClick={() => void run('check')}>{busy ? '处理中…' : '核实当前文件'}</button>
        {isTextArtifact(item) && <button className="toolbar-btn tiny" disabled={!bridge || busy} onClick={() => void run('content')}>查看内容</button>}
        <button className="toolbar-btn tiny" disabled={!bridge || busy} onClick={() => void run('evidence')}>查看来源工具</button>
      </div>
      {error && <p role="alert">{error}</p>}
      {contentCurrent && <div className="artifact-content">
        <small>
          读取时内容与交付收据一致，按纯文本显示，不渲染、不执行。
          {content.truncated ? `只显示前 ${content.text?.length ?? 0} 字，全文 ${content.totalChars ?? 0} 字。` : '已显示全文。'}
          {content.decodeErrors ? ' 文件含无法按 UTF-8 解码的字节，已用替代符显示。' : ''}
          内容一致不代表满足验收条件。
        </small>
        <pre className="artifact-content-text">{content.text}</pre>
      </div>}
      {evidence && <ToolExecutionCard item={evidence} />}
    </div>
  </details>;
}

export function ArtifactPanel(props: { page: ArtifactPage; bridge: TaskBridgeClient | null; loading: boolean;
  error: string; loadMore: () => void; retry: () => void }) {
  const [open, setOpen] = useState(false);
  return <section className="artifact-panel" aria-label="交付成果">
    <button className="tool-evidence-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? '▾' : '▸'} 交付成果 · {props.page.total} 项{props.loading ? ' · 读取中…' : ''}
    </button>
    {open && <div className="artifact-list">
      <p>来自真实工具的文件交付记录；口头提到的路径不会登记。核实一致不代表质量合格，验收请在右栏关联成果。</p>
      {props.error && <p role="alert">{props.error} <button disabled={props.loading} onClick={props.retry}>重试</button></p>}
      {props.page.hasMore && <button className="toolbar-btn tiny" disabled={props.loading} onClick={props.loadMore}>加载更早成果</button>}
      {!props.page.items.length && !props.loading && <p>暂无文件交付记录。旧记录不补造，待审代码提案不算已应用的成果。</p>}
      {props.page.items.map(item => <ArtifactCard key={item.id} item={item} bridge={props.bridge} />)}
    </div>}
  </section>;
}
