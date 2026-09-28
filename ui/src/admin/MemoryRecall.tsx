import { useRef, useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';

type Sessions = { items: { id: string; title: string; channel: string; updatedAt: string }[]; semanticEnabled: boolean; status: string };
type Match = { turn_id: string; session_id: string; channel: string; created_at: string; user: string; assistant: string };
type Preview = { items: Match[]; contextCharacters: number; status: string; message: string };
type Source = { available: boolean; title: string; createdAt: string; channel: string; messages: { role: string; text: string }[]; memory: { user: string; assistant: string } };
const channelName = (channel: string) => channel === 'qq' ? 'QQ' : '桌面';

export function MemorySource({ client, turnId, onClose }: { client: AdminClient; turnId: string; onClose: () => void }) {
  const source = useResource<Source>(client, '/memories/source/' + encodeURIComponent(turnId));
  return <Modal title="记忆来源" onClose={onClose}><ResourceStatus {...source} />{source.data && <div className="form-stack">
    <h3>{source.data.title}</h3><small>{channelName(source.data.channel)} · {source.data.createdAt}</small>
    <h3>当前保存的记忆</h3><p style={{ whiteSpace: 'pre-wrap' }}>用户：{source.data.memory.user}</p><p style={{ whiteSpace: 'pre-wrap' }}>助手：{source.data.memory.assistant}</p>
    <h3>原始对话轮次</h3>{source.data.available ? <><p className="muted">这是原始记录；更正记忆不会改写原对话。长内容显示节选。</p>{source.data.messages.map((message, i) => <div key={i}><strong>{message.role === 'user' ? '用户' : '助手当时的回复'}</strong><p style={{ whiteSpace: 'pre-wrap' }}>{message.text}</p></div>)}</> : <Notice>原对话档案已清理，目前只能查看保留的记忆片段。</Notice>}
  </div>}</Modal>;
}

export function MemoryRecall({ client }: { client: AdminClient }) {
  const sessions = useResource<Sessions>(client, '/memories/sessions');
  const [sessionId, setSessionId] = useState('');
  const [query, setQuery] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Preview | null>(null);
  const [error, setError] = useState('');
  const [source, setSource] = useState('');
  const version = useRef(0);
  const change = () => { version.current += 1; setResult(null); setError(''); };
  return <section className="panel"><h2>召回试搜</h2><p>选择一段对话，再输入准备问的问题，查看该对话当前会召回的历史片段。</p>
    <p className="muted">与聊天使用相同的范围、去重和长度限制；当前短期上下文中的轮次会排除。这里只预览过往对话，不生成回复，也不修改记忆。</p>
    <ResourceStatus {...sessions} />{sessions.data?.semanticEnabled && <Notice>语义检索已开启：该范围有匹配索引时，问题会发送给已配置的向量服务，可能产生费用。</Notice>}
    <form className="form-stack" onSubmit={async e => {
      e.preventDefault(); if (busy || !sessionId || !query.trim()) return;
      const current = ++version.current; setBusy(true); setError(''); setResult(null);
      try { const value = await client.request<Preview>('/memories/preview', 'POST', { sessionId, query: query.trim() }); if (version.current === current) setResult(value); }
      catch (e) { if (version.current === current) setError(e instanceof Error ? e.message : '试搜失败'); }
      finally { setBusy(false); }
    }}>
      <label>对话范围<select value={sessionId} onChange={e => { change(); setSessionId(e.target.value); }} required disabled={busy}><option value="">请选择对话</option>{sessions.data?.items.map(row => <option key={row.id} value={row.id}>{channelName(row.channel)} · {row.title} · {row.updatedAt}</option>)}</select></label>
      {sessions.data && !sessions.data.items.length && <Empty>还没有可试搜的桌面或 QQ 对话，请先完成一次聊天。</Empty>}
      <label>要试搜的问题<textarea value={query} onChange={e => { change(); setQuery(e.target.value); }} rows={3} maxLength={2000} required disabled={busy} /></label>
      <button className="primary" disabled={busy || !sessionId || !query.trim()}>{busy ? '正在试搜…' : '查看召回结果'}</button>
    </form>
    {error && <Notice error>{error}</Notice>}
    {result && <><p className="muted">{result.status}</p><p>{result.items.length} 条会进入提示词的过往对话 · 共 {result.contextCharacters} 字符（含说明）</p><p className="muted">{result.message}</p>
      {!result.items.length && <Empty>没有召回片段。可能尚无相关记忆、相关轮次仍在短期上下文中，或召回已关闭。</Empty>}
      {result.items.map(row => <article className="memory-row" key={row.turn_id}><div className="memory-main"><small>{channelName(row.channel)} · {row.created_at}</small><h3>{row.user}</h3><p>{row.assistant}</p></div><div className="row-actions"><button onClick={() => setSource(row.turn_id)}>查看来源</button></div></article>)}
    </>}
    {source && <MemorySource client={client} turnId={source} onClose={() => setSource('')} />}
  </section>;
}
