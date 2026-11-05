import { useState } from 'react';
import { MemoryRecall, MemorySource } from './MemoryRecall';
import type { AdminClient, MemoryCategory, MemoryPage as PageData, MemoryRow, PendingMemory } from './api';
import { Empty, Modal, Notice, Pager, ResourceStatus, useResource, useToast, number } from './common';

export function PendingMemoryPanel({ client }: { client: AdminClient }) {
  const resource = useResource<{ items: PendingMemory[]; total: number }>(client, '/memories/pending');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const act = async (row: PendingMemory, action: 'confirm' | 'reject') => {
    if (busy) return;
    setBusy(row.id); setError('');
    try {
      await client.request(`/memories/pending/${encodeURIComponent(row.id)}${action === 'confirm' ? '/confirm' : ''}`, action === 'confirm' ? 'POST' : 'DELETE');
      resource.reload();
    } catch (reason) { setError(reason instanceof Error ? reason.message : '记忆处理失败'); }
    finally { setBusy(''); }
  };
  return <section className="panel" aria-label="待确认记忆">
    <div className="panel-heading"><div><h2>待确认记忆</h2><p className="muted">模型只提出候选，不会直接写入长期记忆。确认后才参与后续召回。</p></div><span className="tag">{resource.data?.total || 0} 条</span></div>
    <ResourceStatus {...resource} />{error && <Notice error>{error}</Notice>}
    {resource.data && (resource.data.items.length ? <div className="memory-list">{resource.data.items.map(row => <article className="memory-row" key={row.id}>
      <div className="memory-main"><span className="tag">{row.type}</span><h3>{row.key}</h3><p>{typeof row.value === 'string' ? row.value : JSON.stringify(row.value)}</p>{row.policyHint && <small>{row.policyHint}</small>}<small>置信度 {Math.round(row.confidence * 100)}%{row.workspaceId ? ` · ${row.workspaceId}` : ''}</small></div>
      <div className="row-actions"><button disabled={!!busy} onClick={() => void act(row, 'confirm')}>确认记住</button><button className="danger" disabled={!!busy} onClick={() => void act(row, 'reject')}>忽略</button></div>
    </article>)}</div> : <Empty>暂无待确认记忆</Empty>)}
  </section>;
}

export function MemoryPage({ client }: { client: AdminClient }) {
  const [view, setView] = useState<'manage' | 'recall'>('manage');
  const [source, setSource] = useState('');
  const [cursors, setCursors] = useState<number[]>([]);
  const [category, setCategory] = useState<MemoryCategory>('facts');
  const [query, setQuery] = useState(''); const [search, setSearch] = useState(''); const [offset, setOffset] = useState(0); const [before, setBefore] = useState(0); const [editing, setEditing] = useState<MemoryRow | null>(null);
  const path = category === 'conversations' ? '/memories?category=conversations&q=' + encodeURIComponent(search) + '&before=' + before + '&limit=50' : '/memories?category=' + category + '&q=' + encodeURIComponent(search) + '&offset=' + offset + '&limit=50';
  const resource = useResource<PageData>(client, path); const { toast, show } = useToast();
  const save = async (row: MemoryRow, title: string, text: string) => { try { await client.request('/memories', 'PUT', { category, locator: row.locator, revision: row.revision, title, text }); setEditing(null); show('已保存'); resource.reload(); } catch (error) { show(error instanceof Error ? error.message : '保存失败'); } };
  const remove = async (row: MemoryRow) => { if (!window.confirm('确定删除这条记忆吗？')) return; try { await client.request('/memories', 'DELETE', { category, locator: row.locator, revision: row.revision, title: '', text: '' }); show('已删除'); resource.reload(); } catch (error) { show(error instanceof Error ? error.message : '删除失败'); } };
  if (view === 'recall') return <><div className="panel-heading"><h1>记忆召回检查</h1><button onClick={() => setView('manage')}>返回记忆列表</button></div><MemoryRecall client={client} /></>;
  return <><div className="panel-heading"><div><h1>长期记忆</h1><p className="muted">编辑后立即影响后续召回；过往对话修改会重建全文索引并清除旧向量。</p></div><button onClick={() => setView('recall')}>召回试搜</button></div><div className="toolbar"><div className="tabs">{([['facts', '事实'], ['habits', '对话习惯'], ['conversations', '过往对话']] as [MemoryCategory, string][]).map(([key, label]) => <button className={category === key ? 'active' : ''} key={key} onClick={() => { setCategory(key); setOffset(0); setBefore(0); setCursors([]); }}>{label}</button>)}</div><form onSubmit={e => { e.preventDefault(); setSearch(query); setOffset(0); setBefore(0); setCursors([]); }}><input value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索记忆" /><button type="submit">搜索</button></form></div><ResourceStatus {...resource} />{toast && <Notice>{toast}</Notice>}{resource.data && <><div className="memory-list">{resource.data.items.length ? resource.data.items.map(row => <article className="memory-row" key={JSON.stringify(row.locator)}><div className="memory-main"><span className="tag">{row.label || category}</span><h3>{row.title || '（无标题）'}</h3><p>{row.text}</p>{row.policyHint && <small>{row.policyHint}</small>}<small>{row.channel || ''}{row.scope ? ' · ' + row.scope : ''}{row.createdAt ? ' · ' + row.createdAt : ''}</small></div><div className="row-actions">{category === 'conversations' && <button onClick={() => setSource(String(row.locator.turnId))}>查看来源</button>}<button onClick={() => setEditing(row)}>编辑</button><button className="danger" onClick={() => remove(row)}>删除</button></div></article>) : <Empty>没有匹配的记忆</Empty>}</div><Pager label={'共 ' + number(resource.data.total) + ' 条'} disabled={resource.loading} previous={category === 'conversations' ? (cursors.length ? () => { setBefore(cursors[cursors.length - 1]); setCursors(cursors.slice(0, -1)); } : undefined) : (offset ? () => setOffset(Math.max(0, offset - 50)) : undefined)} next={category === 'conversations' ? (resource.data?.nextBefore ? () => { setCursors([...cursors, before]); setBefore(resource.data?.nextBefore || 0); } : undefined) : (offset + 50 < resource.data.total ? () => setOffset(offset + 50) : undefined)} /></>}{source && <MemorySource client={client} turnId={source} onClose={() => setSource('')} />}{editing && <MemoryEditor row={editing} category={category} onClose={() => setEditing(null)} onSave={save} />}</>;
}
function MemoryEditor({ row, category, onClose, onSave }: { row: MemoryRow; category: MemoryCategory; onClose: () => void; onSave: (row: MemoryRow, title: string, text: string) => Promise<void> }) {
  const [title, setTitle] = useState(row.title); const [text, setText] = useState(row.text); const [busy, setBusy] = useState(false);
  return <Modal title={category === 'conversations' ? '纠正过往对话' : '编辑记忆'} onClose={onClose}><form className="form-stack" onSubmit={async e => { e.preventDefault(); setBusy(true); await onSave(row, title, text); setBusy(false); }}>{category === 'facts' && <p className="muted">保存编辑视为重新确认当前内容，临时信息会重新计算有效期；更改日期后会重新判断周期。</p>}<label>标题 / 用户原话<input value={title} onChange={e => setTitle(e.target.value)} maxLength={4000} /></label><label>内容 / 助手回复<textarea value={text} onChange={e => setText(e.target.value)} rows={10} maxLength={6000} /></label><div className="form-actions"><button type="button" onClick={onClose}>取消</button><button className="primary" disabled={busy || !text.trim()}>保存</button></div></form></Modal>;
}
