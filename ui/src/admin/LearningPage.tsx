import { useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';
import './learning.css';
import { LearningAssessments, type AssessmentSummary } from './LearningAssessments';

type Status = 'not_started' | 'learning' | 'needs_review' | 'learned';
type Source = { kind: 'manual' | 'conversation'; session_id: string; turn_id: string; user_text: string };
type Node = { id: string; title: string; status: Status; note: string };
type Subject = { id: string; title: string; goal: string; revision: number; scope_label: string; counts: Record<Status, number>; open_mistakes: number };
type Overview = { subjects: Subject[]; statuses: Record<Status, string>; spaces: { id: string; name: string }[]; active_space: string };
type Mistake = { id: string; node_id: string; topic: string; misunderstanding: string; correction: string; follow_up: string; status: 'open' | 'resolved'; source: Source };
type Detail = { id: string; title: string; goal: string; revision: number; nodes: Node[]; next_node: Node | null; misconceptions: Mistake[];
  assessments: AssessmentSummary[];
  events: { id: number; kind: string; node_id: string; created_at: string; details: { note?: string; topic?: string }; source: Source }[] };

export function LearningPage({ client }: { client: AdminClient }) {
  const resource = useResource<Overview>(client, '/learning');
  const [selected, select] = useState('');
  const [creating, setCreating] = useState(false);
  const data = resource.data;
  return <>
    <div className="panel-heading"><div><h1>学习记录</h1><p className="muted">按知识点继续学习，保留错因和来源。“已学过”表示学习进度，不代表已通过评估。</p></div><div><button onClick={resource.reload}>刷新科目</button> <button className="primary" disabled={!data} onClick={() => setCreating(true)}>新建科目</button></div></div>
    <ResourceStatus {...resource} />
    {data && <div className="learning-layout"><section className="panel learning-subjects" aria-label="学习科目">
      {!data.subjects.length && <Empty>还没有学习科目。可以在这里新建，也可以告诉桌宠“建立高数学习计划”。</Empty>}
      {data.subjects.map(subject => <button key={subject.id} className={selected === subject.id ? 'learning-subject selected' : 'learning-subject'} onClick={() => select(subject.id)} aria-pressed={selected === subject.id}>
        <strong>{subject.title}</strong><small>{subject.scope_label}</small><span>{subject.counts.learned} / {Object.values(subject.counts).reduce((a, b) => a + b, 0)} 个知识点已学过 · {subject.open_mistakes} 条待复习错因</span>
      </button>)}
    </section><section>{selected ? <LearningDetail key={selected} client={client} id={selected} labels={data.statuses} onChanged={resource.reload} onDeleted={() => { select(''); resource.reload(); }} /> : <div className="panel"><Empty>选择一个科目，查看下一步和已有记录。</Empty></div>}</section></div>}
    {creating && data && <CreateSubject client={client} data={data} onClose={() => setCreating(false)} onSaved={id => { setCreating(false); select(id); resource.reload(); }} />}
  </>;
}

function CreateSubject({ client, data, onClose, onSaved }: { client: AdminClient; data: Overview; onClose: () => void; onSaved: (id: string) => void }) {
  const [title, setTitle] = useState(''); const [goal, setGoal] = useState(''); const [nodes, setNodes] = useState('');
  const [workspace, setWorkspace] = useState(data.active_space); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  return <Modal title="新建学习科目" onClose={onClose}><form className="form-stack" onSubmit={async event => {
    event.preventDefault(); if (busy) return; setBusy(true); setError('');
    try { const saved = await client.request<Detail>('/learning', 'POST', { title, goal, nodes: nodes.split(/\r?\n/).map(x => x.trim()).filter(Boolean), workspace_id: workspace }); onSaved(saved.id); }
    catch (e) { setError(e instanceof Error ? e.message : '创建失败'); } finally { setBusy(false); }
  }}><label>科目名称<input required maxLength={80} value={title} onChange={e => setTitle(e.target.value)} disabled={busy} placeholder="例如：高等数学" /></label>
    <label>学习目标<textarea maxLength={1000} value={goal} onChange={e => setGoal(e.target.value)} disabled={busy} placeholder="例如：能独立完成极限与求导题" /></label>
    <label>所属桌宠空间<select value={workspace} onChange={e => setWorkspace(e.target.value)} disabled={busy}>{data.spaces.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
    <label>知识点（按学习顺序，每行一个，最多 40 个）<textarea required rows={7} maxLength={4840} value={nodes} onChange={e => setNodes(e.target.value)} disabled={busy} placeholder={'函数与定义域\n极限\n导数\n积分'} /></label>
    {error && <Notice error>{error}</Notice>}<div className="form-actions"><button type="button" onClick={onClose} disabled={busy}>取消</button><button className="primary" disabled={busy}>{busy ? '正在创建…' : '创建'}</button></div>
  </form></Modal>;
}

function LearningDetail({ client, id, labels, onChanged, onDeleted }: { client: AdminClient; id: string; labels: Record<Status, string>; onChanged: () => void; onDeleted: () => void }) {
  const resource = useResource<Detail>(client, '/learning/' + encodeURIComponent(id));
  const [editing, edit] = useState<Node | null>(null); const [mistake, setMistake] = useState(false); const [error, setError] = useState(''); const [busy, setBusy] = useState(false);
  const data = resource.data;
  const saved = () => { edit(null); setMistake(false); resource.reload(); onChanged(); };
  return <><ResourceStatus {...resource} />{error && <Notice error>{error}</Notice>}{data && <>
    <section className="panel"><div className="panel-heading"><h2>{data.title}</h2><div><button onClick={resource.reload}>刷新详情</button> <button className="danger" disabled={busy} onClick={async () => {
      if (!window.confirm('删除这个科目的学习进度、错因和记录？原教材与聊天记录会保留。')) return;
      setBusy(true); setError(''); try { await client.request('/learning/' + encodeURIComponent(id), 'DELETE', { revision: data.revision }); onDeleted(); }
      catch (e) { setError(e instanceof Error ? e.message : '删除失败'); } finally { setBusy(false); }
    }}>删除科目</button></div></div>{data.goal && <p>{data.goal}</p>}
      <Notice>{data.next_node ? <>建议下一步：{data.next_node.title}（{labels[data.next_node.status]}）</> : '这些知识点都已学过，可以复习或进一步评估掌握情况。'}</Notice>
      <p className="muted">在对应桌宠空间说“继续学习{data.title}”，桌宠会读取这里的进度。</p>
      <ol className="learning-nodes">{data.nodes.map(node => <li key={node.id}><div><strong>{node.title}</strong><span className={'learning-status ' + node.status}>{labels[node.status]}</span>{node.note && <p className="muted">{node.note}</p>}</div><button onClick={() => edit(node)}>更新进度</button></li>)}</ol>
    </section>
    <section className="panel"><div className="panel-heading"><h2>错因与复习</h2><button onClick={() => setMistake(true)}>记录错因</button></div>
      {!data.misconceptions.length && <Empty>还没有错因记录。桌宠记录前会请你确认。</Empty>}
      {data.misconceptions.map(item => <details className="learning-mistake" key={item.id} open={item.status === 'open'}><summary><strong>{item.topic}</strong> · {item.status === 'open' ? '待复习' : '已解决'}</summary><small>{data.nodes.find(n => n.id === item.node_id)?.title}</small>
        <dl><dt>原有理解</dt><dd>{item.misunderstanding}</dd><dt>纠正说明</dt><dd>{item.correction}</dd><dt>下一步练习</dt><dd>{item.follow_up}</dd></dl>
        <p className="muted">来源：{item.source.kind === 'manual' ? '管理页手动记录' : '对话确认记录'}</p>
        {item.status === 'open' && <button onClick={() => edit(data.nodes.find(n => n.id === item.node_id) || null)}>更新进度 / 标记解决</button>}
      </details>)}
    </section>
    <LearningAssessments client={client} subject={data} onChanged={saved} />
    <section className="panel"><h2>最近记录</h2>{data.events.map(item => <details className="learning-event" key={item.id}><summary>{new Date(item.created_at).toLocaleString()} · {{ created: '建立科目', progress: '更新进度', misconception: '记录错因', assessment_created: '保存评估题', assessment_answered: '保存作答', assessment_graded: '完成评估', assessment_cancelled: '取消评估' }[item.kind] || item.kind}</summary>
      <p>{item.details.note || item.details.topic}</p><p className="muted">{item.source.kind === 'manual' ? '来自管理页' : '来自对话'}{item.source.session_id && <> · 会话 {item.source.session_id}</>}</p>
      {item.source.user_text && <blockquote>{item.source.user_text}</blockquote>}
    </details>)}</section>
    {editing && <ProgressEditor client={client} data={data} node={editing} labels={labels} onClose={() => edit(null)} onSaved={saved} />}
    {mistake && <MistakeEditor client={client} data={data} onClose={() => setMistake(false)} onSaved={saved} />}
  </>}</>;
}

function ProgressEditor({ client, data, node, labels, onClose, onSaved }: { client: AdminClient; data: Detail; node: Node; labels: Record<Status, string>; onClose: () => void; onSaved: () => void }) {
  const [status, setStatus] = useState<Status>(node.status); const [note, setNote] = useState(''); const [resolved, setResolved] = useState<string[]>([]);
  const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  const mistakes = data.misconceptions.filter(m => m.node_id === node.id && m.status === 'open');
  return <Modal title={'更新进度 · ' + node.title} onClose={onClose}><form className="form-stack" onSubmit={async e => {
    e.preventDefault(); if (busy) return; setBusy(true); setError(''); try { await client.request('/learning/' + data.id + '/progress', 'PUT', { revision: data.revision, node_id: node.id, status, note, resolved_mistake_ids: resolved }); onSaved(); }
    catch (ex) { setError(ex instanceof Error ? ex.message : '保存失败'); } finally { setBusy(false); }
  }}><label>学习进度<select value={status} onChange={e => setStatus(e.target.value as Status)} disabled={busy}>{Object.entries(labels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
    <label>依据或下一步<textarea required maxLength={1500} value={note} onChange={e => setNote(e.target.value)} disabled={busy} placeholder="例如：例题做完了，但还需要练习左右极限" /></label>
    {mistakes.length > 0 && <fieldset><legend>本次已解决的错因</legend>{mistakes.map(m => <label className="switch" key={m.id}><input type="checkbox" checked={resolved.includes(m.id)} disabled={busy} onChange={e => setResolved(old => e.target.checked ? [...old, m.id] : old.filter(x => x !== m.id))} />{m.topic}</label>)}</fieldset>}
    {error && <Notice error>{error}</Notice>}<div className="form-actions"><button type="button" onClick={onClose} disabled={busy}>取消</button><button className="primary" disabled={busy}>保存</button></div>
  </form></Modal>;
}

function MistakeEditor({ client, data, onClose, onSaved }: { client: AdminClient; data: Detail; onClose: () => void; onSaved: () => void }) {
  const [node, setNode] = useState(data.next_node?.id || data.nodes[0].id); const [topic, setTopic] = useState(''); const [wrong, setWrong] = useState(''); const [correction, setCorrection] = useState(''); const [follow, setFollow] = useState('');
  const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  return <Modal title="记录具体错因" onClose={onClose}><form className="form-stack" onSubmit={async e => {
    e.preventDefault(); if (busy) return; setBusy(true); setError(''); try { await client.request('/learning/' + data.id + '/mistakes', 'POST', { revision: data.revision, node_id: node, topic, misunderstanding: wrong, correction, follow_up: follow }); onSaved(); }
    catch (ex) { setError(ex instanceof Error ? ex.message : '保存失败'); } finally { setBusy(false); }
  }}><label>知识点<select value={node} onChange={e => setNode(e.target.value)} disabled={busy}>{data.nodes.map(n => <option key={n.id} value={n.id}>{n.title}</option>)}</select></label>
    <label>错因主题<input required maxLength={120} value={topic} onChange={e => setTopic(e.target.value)} disabled={busy} /></label>
    <label>原有理解<textarea required maxLength={1500} value={wrong} onChange={e => setWrong(e.target.value)} disabled={busy} /></label>
    <label>纠正说明<textarea required maxLength={1500} value={correction} onChange={e => setCorrection(e.target.value)} disabled={busy} /></label>
    <label>下一步练习<textarea required maxLength={1000} value={follow} onChange={e => setFollow(e.target.value)} disabled={busy} /></label>
    {error && <Notice error>{error}</Notice>}<div className="form-actions"><button type="button" onClick={onClose} disabled={busy}>取消</button><button className="primary" disabled={busy}>保存错因</button></div>
  </form></Modal>;
}
