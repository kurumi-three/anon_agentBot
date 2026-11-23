import { useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';

type Output = { kind: 'file'; id: string; label: string; sha256?: string };
type ManifestItem = Omit<Output, 'kind'> & { kind: 'file' | 'assessment' };
type Check = ManifestItem & { ok: boolean; message: string; content?: string; truncated?: boolean };
type Manifest = { id: string; session_id: string; title: string; status: string; revision: number; stale: boolean;
  source_status: string; items: ManifestItem[]; checks: Check[]; checked_at: string; reviewed_at: string; note: string;
  history?: { action: string; status: string; note: string; created_at: string }[] };
const labels: Record<string, string> = { pending: '待校验', ready: '待验收', accepted: '验收通过', needs_changes: '需要修改' };

export function DeliveryPage({ client }: { client: AdminClient }) {
  const list = useResource<{ sessions: { id: string; title: string; kind: string; status: string }[] }>(client, '/deliveries');
  const [sid, setSid] = useState('');
  return <><div className="panel-heading"><div><h1>交付验收</h1><p className="muted">选择会话中已登记的文件，创建清单并验收。</p></div><button onClick={list.reload}>刷新会话</button></div>
    <ResourceStatus {...list} />{list.data && <section className="panel"><label>来源会话<select value={sid} onChange={e => setSid(e.target.value)}><option value="">选择已有成果的会话</option>
      {list.data.sessions.map(s => <option key={s.id} value={s.id}>{s.title || '未命名会话'} · {s.kind === 'chat' ? '聊天' : '任务'}</option>)}</select></label>
      {!list.data.sessions.length && <Empty>暂时没有可交付文件。可以先让桌宠保存一份文档。</Empty>}</section>}
    {sid && <SessionDeliveries key={sid} client={client} sid={sid} />}
  </>;
}

function SessionDeliveries({ client, sid }: { client: AdminClient; sid: string }) {
  const resource = useResource<{ outputs: Output[]; manifests: Manifest[] }>(client, '/deliveries/' + sid);
  const [creating, setCreating] = useState(false); const [selected, select] = useState('');
  return <><ResourceStatus {...resource} />{resource.data && <><section className="panel"><div className="panel-heading"><h2>交付清单</h2><div><button onClick={resource.reload}>刷新清单</button> <button className="primary" disabled={!resource.data.outputs.length} onClick={() => setCreating(true)}>创建交付清单</button></div></div>
    {!resource.data.manifests.length && <Empty>已有成果可登记为一份待验收清单，也可让桌宠调用交付工具提交。</Empty>}
    {resource.data.manifests.map(m => <div className="provider-row" key={m.id}><div><strong>{m.title}</strong><small>{m.items.length} 项 · {m.stale ? '旧轮次交付' : m.source_status !== 'completed' ? '来源轮次尚未完成' : labels[m.status]}</small></div><button onClick={() => select(m.id)}>查看 / 验收</button></div>)}
  </section>{selected && <DeliveryDetail key={selected} client={client} sid={sid} id={selected} onChanged={resource.reload} />}
    {creating && <CreateManifest client={client} sid={sid} outputs={resource.data.outputs} onClose={() => setCreating(false)} onSaved={id => { setCreating(false); select(id); resource.reload(); }} />}
  </>}</>;
}

function CreateManifest({ client, sid, outputs, onClose, onSaved }: { client: AdminClient; sid: string; outputs: Output[]; onClose: () => void; onSaved: (id: string) => void }) {
  const [title, setTitle] = useState(''); const [selected, select] = useState<string[]>([]); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  return <Modal title="创建交付清单" onClose={onClose}><form className="form-stack" onSubmit={async e => {
    e.preventDefault(); if (busy) return; setBusy(true); setError('');
    try { const data = await client.request<Manifest>('/deliveries/' + sid, 'POST', { title, outputs: outputs.filter(o => selected.includes(o.kind + ':' + o.id)).map(({ kind, id }) => ({ kind, id })) }); onSaved(data.id); }
    catch (ex) { setError(ex instanceof Error ? ex.message : '提交失败'); } finally { setBusy(false); }
  }}><label>交付标题<input required maxLength={160} value={title} onChange={e => setTitle(e.target.value)} disabled={busy} /></label>
    <fieldset><legend>选择已生成成果（最多 20 项）</legend>{outputs.map(o => <label className="switch" key={o.kind + o.id}><input type="checkbox" checked={selected.includes(o.kind + ':' + o.id)} disabled={busy} onChange={e => select(old => e.target.checked ? [...old, o.kind + ':' + o.id] : old.filter(x => x !== o.kind + ':' + o.id))} />{o.label}</label>)}</fieldset>
    {error && <Notice error>{error}</Notice>}<div className="form-actions"><button type="button" onClick={onClose} disabled={busy}>取消</button><button className="primary" disabled={busy || !selected.length || selected.length > 20}>提交清单</button></div>
  </form></Modal>;
}

function DeliveryDetail({ client, sid, id, onChanged }: { client: AdminClient; sid: string; id: string; onChanged: () => void }) {
  const path = '/deliveries/' + sid + '/' + id;
  const resource = useResource<Manifest>(client, path);
  const [busy, setBusy] = useState(false); const [error, setError] = useState(''); const [note, setNote] = useState(''); const [preview, setPreview] = useState<Check | null>(null);
  const data = resource.data;
  const act = async (decision: 'check' | 'accept' | 'reject') => {
    if (!data || busy) return; setBusy(true); setError('');
    try { const updated = await client.request<Manifest>(path + '/review', 'POST', { revision: data.revision, decision, note }); if (decision === 'accept' && updated.status !== 'accepted') setError('当前校验未通过，未登记为验收通过，请查看各项原因。'); resource.reload(); onChanged(); }
    catch (ex) { setError(ex instanceof Error ? ex.message : '操作失败'); } finally { setBusy(false); }
  };
  return <section className="panel"><ResourceStatus {...resource} />{error && <Notice error>{error}</Notice>}{data && <>
    <div className="panel-heading"><h2>{data.title} · {labels[data.status]}</h2><button onClick={resource.reload}>刷新详情</button></div>
    {data.stale && <Notice error>会话已进入新轮次。这份清单作为历史保留，请为新的成果提交新清单。</Notice>}
    {!data.stale && data.source_status !== 'completed' && <Notice>来源轮次尚未完成，暂不能验收。</Notice>}
    <p className="muted">校验会核对来源、当前内容指纹和格式；内容是否满足目标仍由你判断。校验、预览和人工验收不调用模型。</p>
    {data.items.map((o, index) => { const check = data.checks.find(c => c.id === o.id && c.kind === o.kind); return <div className="provider-row" key={o.kind + o.id}><div><strong>{o.label}</strong><small>{check ? (check.ok ? '校验通过 · ' : '校验未通过 · ') + check.message : '尚未校验'}</small></div><button disabled={busy} onClick={async () => { setBusy(true); setError(''); try { setPreview(await client.request<Check>(path + '/preview/' + index)); } catch (ex) { setError(ex instanceof Error ? ex.message : '读取失败'); } finally { setBusy(false); } }}>查看当前内容</button></div>; })}
    {data.checked_at && <p className="muted">最近校验：{new Date(data.checked_at).toLocaleString()}；只代表检查时刻。</p>}
    <label>验收说明<textarea value={note} onChange={e => setNote(e.target.value)} maxLength={1500} disabled={busy} placeholder="说明满足了什么，或还需要修改什么" /></label>
    <div className="form-actions"><button disabled={busy || data.stale || data.source_status !== 'completed'} onClick={() => void act('check')}>运行校验</button>
      <button className="danger" disabled={busy || data.stale || data.source_status !== 'completed' || !note.trim()} onClick={() => void act('reject')}>退回修改</button>
      <button className="primary" disabled={busy || data.stale || data.source_status !== 'completed' || !note.trim() || !['ready', 'accepted'].includes(data.status)} onClick={() => void act('accept')}>通过验收</button></div>
    {data.note && <p>最近人工意见：{data.note}</p>}
    {!!data.history?.length && <details><summary>查看校验与验收历史</summary>{data.history.map((event, index) => <p key={index}>{new Date(event.created_at).toLocaleString()} · {labels[event.status]}{event.note && ' · ' + event.note}</p>)}</details>}
    {preview && <Modal title="当前成果内容" onClose={() => setPreview(null)}>{preview.ok ? <><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{preview.content}</pre>{preview.truncated && <p>内容较长，只显示前 10000 字。</p>}</> : <Notice error>{preview.message}</Notice>}</Modal>}
  </>}</section>;
}
