import { useState } from 'react';
import type { AdminClient } from './api';
import { Empty, Modal, Notice, ResourceStatus, useResource } from './common';

type State = 'awaiting_answer' | 'awaiting_review' | 'graded' | 'cancelled';
type Verdict = '' | 'passed' | 'partial' | 'failed';
type CriterionResult = { criterion_index: number; result: 'met' | 'partial' | 'not_met'; evidence_quote: string; reason: string };
export type AssessmentSummary = { id: string; node_id: string; question: string; status: State; verdict: Verdict; revision: number; updated_at: string };
type Subject = { id: string; revision: number; title: string; nodes: { id: string; title: string }[]; assessments: AssessmentSummary[] };
type Assessment = AssessmentSummary & { subject_revision: number; criteria: string[]; answer: string; results: CriterionResult[]; summary: string; next_step: string;
  answer_source: { kind?: string; session_id?: string; turn_id?: string }; grade_source: { kind?: string } };
const states: Record<State, string> = { awaiting_answer: '待作答', awaiting_review: '待评估', graded: '已评估', cancelled: '已取消' };
const verdicts: Record<Verdict, string> = { '': '', passed: '通过', partial: '部分通过', failed: '不通过' };
const criteriaLabels = { met: '满足', partial: '部分满足', not_met: '未满足' };

export function LearningAssessments({ client, subject, onChanged }: { client: AdminClient; subject: Subject; onChanged: () => void }) {
  const [selected, select] = useState(''); const [creating, setCreating] = useState(false);
  return <section className="panel"><div className="panel-heading"><h2>阶段评估</h2><button onClick={() => setCreating(true)}>录入评估题</button></div>
    <p className="muted">可对桌宠说“考考我{subject.title}”。每次一道短题，先保存题目和要点，再作答。结论只针对本次表现。</p>
    {!subject.assessments?.length && <Empty>还没有评估。可请桌宠出题，也可手动录入已有题目。</Empty>}
    <div className="assessment-list">{subject.assessments?.map(item => <button className={selected === item.id ? 'assessment-item selected' : 'assessment-item'} key={item.id} onClick={() => select(item.id)} aria-pressed={selected === item.id}>
      <strong>{subject.nodes.find(n => n.id === item.node_id)?.title} · {item.status === 'graded' ? verdicts[item.verdict] : states[item.status]}</strong>
      <span>{item.question}</span><small>{new Date(item.updated_at).toLocaleString()}</small>
    </button>)}</div>
    {selected && <AssessmentDetail key={selected} client={client} subjectId={subject.id} id={selected} onChanged={onChanged} />}
    {creating && <NewAssessment client={client} subject={subject} onClose={() => setCreating(false)} onSaved={id => { setCreating(false); select(id); onChanged(); }} />}
  </section>;
}

function NewAssessment({ client, subject, onClose, onSaved }: { client: AdminClient; subject: Subject; onClose: () => void; onSaved: (id: string) => void }) {
  const [node, setNode] = useState(subject.nodes[0].id); const [question, setQuestion] = useState(''); const [criteria, setCriteria] = useState('');
  const [error, setError] = useState(''); const [busy, setBusy] = useState(false);
  return <Modal title="录入一道评估题" onClose={onClose}><form className="form-stack" onSubmit={async e => {
    e.preventDefault(); if (busy) return; setBusy(true); setError('');
    try { const saved = await client.request<Assessment>('/learning/' + subject.id + '/assessments', 'POST', { revision: subject.revision, node_id: node, question, criteria: criteria.split(/\r?\n/).map(x => x.trim()).filter(Boolean) }); onSaved(saved.id); }
    catch (ex) { setError(ex instanceof Error ? ex.message : '保存失败'); } finally { setBusy(false); }
  }}><label>评估知识点<select value={node} onChange={e => setNode(e.target.value)} disabled={busy}>{subject.nodes.map(n => <option key={n.id} value={n.id}>{n.title}</option>)}</select></label>
    <label>题目<textarea required rows={4} maxLength={2500} value={question} onChange={e => setQuestion(e.target.value)} disabled={busy} placeholder="提出一个需要解释、计算或迁移应用的问题，不在题面给出答案" /></label>
    <label>判分要点（每行一条，1—5 条）<textarea required rows={4} maxLength={2504} value={criteria} onChange={e => setCriteria(e.target.value)} disabled={busy} /></label>
    <p className="muted">提交后固定题目和要点；需要换题时取消旧评估，再建立新题。</p>
    {error && <Notice error>{error}</Notice>}<div className="form-actions"><button type="button" onClick={onClose} disabled={busy}>取消</button><button className="primary" disabled={busy}>保存评估题</button></div>
  </form></Modal>;
}

function AssessmentDetail({ client, subjectId, id, onChanged }: { client: AdminClient; subjectId: string; id: string; onChanged: () => void }) {
  const path = '/learning/' + subjectId + '/assessments/' + id;
  const resource = useResource<Assessment>(client, path);
  const [answer, setAnswer] = useState(''); const [reviewing, setReviewing] = useState(false); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  const data = resource.data;
  const changed = () => { setReviewing(false); resource.reload(); onChanged(); };
  return <div className="assessment-detail"><ResourceStatus {...resource} />{error && <Notice error>{error}</Notice>}{data && <>
    <div className="panel-heading"><h3>{states[data.status]}{data.verdict && ' · ' + verdicts[data.verdict]}</h3><div><button onClick={resource.reload}>刷新评估</button>{(data.status === 'awaiting_answer' || data.status === 'awaiting_review') && <> <button disabled={busy} onClick={async () => {
      if (!window.confirm('取消这次未完成的评估？题目和已有作答将保留。')) return;
      setBusy(true); setError(''); try { await client.request(path + '/cancel', 'POST', { revision: data.revision }); changed(); } catch (ex) { setError(ex instanceof Error ? ex.message : '取消失败'); } finally { setBusy(false); }
    }}>取消评估</button></>}</div></div>
    <p className="assessment-question">{data.question}</p>
    {data.status === 'awaiting_answer' && <form className="form-stack" onSubmit={async e => {
      e.preventDefault(); if (busy) return; setBusy(true); setError(''); try { await client.request(path + '/answer', 'POST', { revision: data.revision, answer }); changed(); }
      catch (ex) { setError(ex instanceof Error ? ex.message : '提交失败'); } finally { setBusy(false); }
    }}><label>你的作答<textarea required rows={5} maxLength={6000} value={answer} onChange={e => setAnswer(e.target.value)} disabled={busy} placeholder="写下计算过程或解释；提交后保留这次作答原文" /></label><div className="form-actions"><button className="primary" disabled={busy}>保存作答</button></div></form>}
    {data.answer && <><h4>作答原文</h4><blockquote>{data.answer}</blockquote><p className="muted">{data.answer_source.kind === 'conversation' ? '来自对话中的用户输入' : '来自管理页手动提交'}{data.answer_source.session_id && ' · 会话 ' + data.answer_source.session_id}</p></>}
    {data.status !== 'awaiting_answer' && <><h4>固定判分要点</h4><ol>{data.criteria.map((criterion, index) => <li key={index}>{criterion}</li>)}</ol></>}
    {data.status === 'awaiting_review' && <><Notice>作答已保存。可以对桌宠说“评估我刚才的作答”，或按要点进行人工评估。</Notice><button onClick={() => setReviewing(true)}>人工评估</button></>}
    {data.status === 'graded' && <><p className="muted">评估来源：{data.grade_source.kind === 'conversation' ? 'AI 辅助评估，请核对理由' : '人工评估'}</p>
      {data.results.map(row => <div className="assessment-criterion" key={row.criterion_index}><strong>{row.criterion_index + 1}. {data.criteria[row.criterion_index]} · {criteriaLabels[row.result]}</strong>
        {row.evidence_quote ? <blockquote>{row.evidence_quote}</blockquote> : <p className="muted">作答中未提供相关证据</p>}<p>{row.reason}</p></div>)}
      <h4>评估总结</h4><p>{data.summary}</p><Notice>下一步：{data.next_step}</Notice><p className="muted">这次结果只覆盖上述题目与要点，不等于整个知识点或科目已完全掌握。已有错因不会自动被清除。</p>
    </>}
    {reviewing && data.status === 'awaiting_review' && <GradeEditor client={client} path={path} data={data} onClose={() => setReviewing(false)} onSaved={changed} />}
  </>}</div>;
}

function GradeEditor({ client, path, data, onClose, onSaved }: { client: AdminClient; path: string; data: Assessment; onClose: () => void; onSaved: () => void }) {
  const [results, setResults] = useState<CriterionResult[]>(data.criteria.map((_, index) => ({ criterion_index: index, result: 'not_met', evidence_quote: '', reason: '' })));
  const [summary, setSummary] = useState(''); const [next, setNext] = useState(''); const [error, setError] = useState(''); const [busy, setBusy] = useState(false);
  const update = (index: number, patch: Partial<CriterionResult>) => setResults(old => old.map((r, i) => i === index ? { ...r, ...patch } : r));
  return <Modal title="逐项人工评估" onClose={onClose}><form className="form-stack" onSubmit={async e => {
    e.preventDefault(); if (busy) return; setBusy(true); setError(''); try { await client.request(path + '/grade', 'POST', { revision: data.revision, subject_revision: data.subject_revision, results, summary, next_step: next }); onSaved(); }
    catch (ex) { setError(ex instanceof Error ? ex.message : '评估保存失败'); } finally { setBusy(false); }
  }}><details><summary>查看作答原文</summary><blockquote>{data.answer}</blockquote></details>
    {results.map((row, index) => <fieldset className="assessment-grade-item" key={index}><legend>{index + 1}. {data.criteria[index]}</legend>
      <label>要点结果<select value={row.result} onChange={e => update(index, { result: e.target.value as CriterionResult['result'] })} disabled={busy}>{Object.entries(criteriaLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label>作答原文引用<textarea required={row.result !== 'not_met'} maxLength={2000} value={row.evidence_quote} onChange={e => update(index, { evidence_quote: e.target.value })} disabled={busy} placeholder="从上面的作答逐字引用；完全缺少相关证据且未满足时可留空" /></label>
      <label>判分理由<textarea required maxLength={1500} value={row.reason} onChange={e => update(index, { reason: e.target.value })} disabled={busy} /></label>
    </fieldset>)}
    <label>评估总结<textarea required maxLength={1500} value={summary} onChange={e => setSummary(e.target.value)} disabled={busy} /></label>
    <label>下一步建议<textarea required maxLength={1000} value={next} onChange={e => setNext(e.target.value)} disabled={busy} /></label>
    <p className="muted">结论由各项结果自动汇总；未满足的要点会使知识点回到“需要复习”。</p>
    {error && <Notice error>{error}</Notice>}<div className="form-actions"><button type="button" onClick={onClose} disabled={busy}>取消</button><button className="primary" disabled={busy}>保存评估结论</button></div>
  </form></Modal>;
}
