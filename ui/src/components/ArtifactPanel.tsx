import { useEffect, useRef, useState } from 'react';
import type { TaskBridgeClient } from '../bridge';
import type { Artifact, ArtifactContent, ArtifactPage, ToolExecution } from '../types';
import { artifactStatus, contentFailureMessage, isTextArtifact } from '../lib/artifacts';
import { ToolExecutionCard } from './ToolExecutionPanel';

export function ArtifactCard({ item, bridge }: { item: Artifact; bridge: TaskBridgeClient | null }) {
  const [busy, setBusy] = useState<'check' | 'evidence' | 'content' | null>(null);
  const [error, setError] = useState('');
  const [evidence, setEvidence] = useState<ToolExecution | null>(null);
  const [content, setContent] = useState<ArtifactContent | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const run = async (action: 'check' | 'evidence' | 'content') => {
    if (!bridge || busy) return;
    setBusy(action); setError('');
    if (action === 'content' || action === 'check') setContent(null);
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
    finally { if (alive.current) setBusy(null); }
  };
  // A read belongs to the file state it was read from; a newer check replaces it.
  const contentCurrent = content && content.artifact?.verification.checkedAt === item.verification.checkedAt;
  const filename = item.path.split('/').pop() || item.path;
  return <article className="artifact-card" data-artifact-id={item.id} aria-label={`交付文件 ${filename}`}>
    <div className="artifact-card-head">
      <strong title={item.path}>{filename}</strong><span>{artifactStatus(item)}</span>
    </div>
    <div className="artifact-body">
      {isTextArtifact(item) && <div className="interaction-actions artifact-actions">
        <button type="button" className="toolbar-btn primary tiny" disabled={!bridge || Boolean(busy)}
          aria-expanded={Boolean(contentCurrent)}
          onClick={() => contentCurrent ? setContent(null) : void run('content')}>
          {busy === 'content' ? '读取中…' : contentCurrent ? '收起内容' : '查看内容'}
        </button>
      </div>}
      {error && <p role="alert" className="warn-copy">{error}</p>}
      {contentCurrent && <div className="artifact-content">
        <small>
          {content.truncated ? `只显示前 ${content.text?.length ?? 0} 字，全文 ${content.totalChars ?? 0} 字。` : '已显示全文。'}
          {' 读取时与交付版本一致。'}
          {content.decodeErrors ? ' 部分字节无法按 UTF-8 解码，已用替代符显示。' : ''}
        </small>
        <pre className="artifact-content-text">{content.text}</pre>
      </div>}
      <details className="artifact-info">
        <summary>文件信息与核实</summary>
        <p>文件：{item.path}<br />工作区：{item.workspace_root}</p>
        <p>大小：{item.size_bytes} 字节 · 交付：{item.created_at}</p>
        <p>SHA-256：<code>{item.sha256}</code><br />来源工具记录：{item.execution_id}</p>
        <p>{item.verification.message || '此项由成功执行的工具登记，尚未读取当前文件核实。'}
          {item.verification.checkedAt && <><br />核实时间：{item.verification.checkedAt}（只代表该时刻）</>}
          <br />内容一致不代表满足验收条件。
        </p>
        <div className="interaction-actions">
          <button type="button" className="toolbar-btn tiny" disabled={!bridge || Boolean(busy)}
            onClick={() => void run('check')}>{busy === 'check' ? '核实中…' : '核实当前文件'}</button>
          <button type="button" className="toolbar-btn tiny" disabled={!bridge || Boolean(busy)}
            onClick={() => void run('evidence')}>{busy === 'evidence' ? '读取中…' : '查看来源工具'}</button>
        </div>
        {evidence && <ToolExecutionCard item={evidence} />}
      </details>
    </div>
  </article>;
}

export function ArtifactPanel(props: { page: ArtifactPage; bridge: TaskBridgeClient | null; loading: boolean;
  error: string; loadMore: () => void; retry: () => void }) {
  // Show delivered files immediately; retain an explicit collapse for this session.
  const [expanded, setExpanded] = useState<boolean | null>(null);
  const open = expanded ?? props.page.total > 0;
  if (!props.page.total && !props.page.items.length && !props.error) return null;
  return <section className="artifact-panel" aria-label="交付成果">
    <button className="tool-evidence-toggle" aria-expanded={open} onClick={() => setExpanded(!open)}>
      {open ? '▾' : '▸'} 交付成果 · {props.page.total} 项{props.loading ? ' · 读取中…' : ''}
    </button>
    {props.error && <p role="alert" className="artifact-list warn-copy">{props.error} <button disabled={props.loading} onClick={props.retry}>重试</button></p>}
    {open && <div className="artifact-list">
      {props.page.hasMore && <button className="toolbar-btn tiny" disabled={props.loading} onClick={props.loadMore}>加载更早成果</button>}
      {!props.page.items.length && !props.loading && !props.error && <p>暂无文件交付记录。旧记录不补造，待审代码提案不算已应用的成果。</p>}
      {props.page.items.map(item => <ArtifactCard key={item.id} item={item} bridge={props.bridge} />)}
    </div>}
  </section>;
}
