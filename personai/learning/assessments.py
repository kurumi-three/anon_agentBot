"""Frozen questions/rubrics, learner answers and evidence-linked assessments."""
from datetime import datetime
import json
import sqlite3
import uuid

from . import store

VERDICTS = {'passed': '通过', 'partial': '部分通过', 'failed': '不通过'}
RESULTS = {'met': '满足', 'partial': '部分满足', 'not_met': '未满足'}
STATES = {'awaiting_answer': '待作答', 'awaiting_review': '待评估', 'graded': '已评估', 'cancelled': '已取消'}


def exists(conn):
    return conn is not None and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='learning_assessments'").fetchone() is not None


def _revision(value):
    if type(value) is not int or value < 1:
        raise store.Conflict('请先读取最新评估记录，再提交修改')


def _get(conn, sid, aid, scope=None, revision=None):
    subject = store._subject(conn, sid, scope)
    row = conn.execute('SELECT * FROM learning_assessments WHERE id=? AND subject_id=?',
                       (store.text(aid, '评估 ID', 80), sid)).fetchone() if exists(conn) else None
    if row is None:
        raise ValueError('当前科目内没有这次评估')
    result = dict(row)
    if revision is not None and result['revision'] != revision:
        raise store.Conflict('评估记录已变化，请刷新后重试')
    for key in ('criteria', 'results', 'create_source', 'answer_source', 'grade_source'):
        result[key] = json.loads(result.pop(key + '_json'))
    result['subject_revision'] = subject['revision']
    return result


def get(sid, aid, scope=None):
    with store.connection() as conn:
        return _get(conn, sid, aid, scope)


def summaries(conn, sid):
    if not exists(conn):
        return []
    return [dict(row) for row in conn.execute('''SELECT id,node_id,question,status,verdict,revision,created_at,updated_at
        FROM learning_assessments WHERE subject_id=?
        ORDER BY CASE WHEN status IN ('awaiting_answer','awaiting_review') THEN 0 ELSE 1 END, rowid DESC LIMIT 60''', (sid,))]


def session_pending(scope, session_id):
    """Only an assessment started in this chat can make a bare reply an answer."""
    with store.connection() as conn:
        if not exists(conn):
            return []
        rows = conn.execute('''SELECT a.id,a.subject_id,a.question,a.status,a.create_source_json
            FROM learning_assessments a JOIN subjects s ON s.id=a.subject_id
            WHERE s.channel=? AND s.scope=? AND a.status IN ('awaiting_answer','awaiting_review')''', store.validate_scope(scope))
        return [{k: row[k] for k in ('id', 'subject_id', 'question', 'status')} for row in rows
                if json.loads(row['create_source_json']).get('session_id') == session_id]


def create(sid, nid, question, criteria, *, scope=None, revision, source):
    _revision(revision)
    question = store.text(question, '评估题目', 2500)
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= 5:
        raise ValueError('每次评估需要 1—5 条明确的判分要点')
    criteria = [store.text(x, '判分要点', 500) for x in criteria]
    if len(set(criteria)) != len(criteria):
        raise ValueError('判分要点不能重复')
    source_json, stamp, aid = store._source(source), store.now(), uuid.uuid4().hex
    with store.connection(write=True) as conn:
        store._subject(conn, sid, scope, revision)
        if conn.execute('SELECT 1 FROM nodes WHERE id=? AND subject_id=?', (nid, sid)).fetchone() is None:
            raise ValueError('知识点不属于当前科目')
        if conn.execute('SELECT COUNT(*) FROM learning_assessments WHERE subject_id=?', (sid,)).fetchone()[0] >= 300:
            raise ValueError('当前科目评估已达 300 次，请先整理学习记录')
        try:
            conn.execute('''INSERT INTO learning_assessments(id,subject_id,node_id,question,criteria_json,create_source_json,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?)''', (aid, sid, nid, question, json.dumps(criteria, ensure_ascii=False), source_json, stamp, stamp))
        except sqlite3.IntegrityError as exc:
            raise ValueError('这个知识点已有待作答或待评估题目，请先完成或取消旧评估') from exc
        store._advance(conn, sid, nid, stamp)
        store._event(conn, sid, nid, 'assessment_created', {'assessment_id': aid, 'question': question}, source_json, stamp)
        return _get(conn, sid, aid, scope)


def submit(sid, aid, answer, *, scope=None, revision, source):
    _revision(revision)
    answer = store.text(answer, '作答', 6000)
    source_json, stamp = store._source(source), store.now()
    with store.connection(write=True) as conn:
        assessment = _get(conn, sid, aid, scope, revision)
        if assessment['status'] != 'awaiting_answer':
            raise store.Conflict('这次评估已提交作答或结束；重做请创建新评估')
        if source['kind'] == 'conversation':
            if answer != source['user_text'].strip():
                raise ValueError('必须保存用户本轮的真实作答，不能由模型改写或补答')
            if source['turn_id'] == assessment['create_source'].get('turn_id'):
                raise ValueError('题目刚创建，请先等待用户在下一轮作答')
            when = source.get('message_created_at')
            if not isinstance(when, str) or datetime.fromisoformat(when.replace('Z', '+00:00')) < datetime.fromisoformat(assessment['created_at']):
                raise ValueError('作答来源早于题目，请使用用户看到题目后的新输入')
        conn.execute("UPDATE learning_assessments SET answer=?,answer_source_json=?,status='awaiting_review',revision=revision+1,updated_at=? WHERE id=?",
                     (answer, source_json, stamp, aid))
        conn.execute('UPDATE subjects SET revision=revision+1,updated_at=? WHERE id=?', (stamp, sid))
        store._event(conn, sid, assessment['node_id'], 'assessment_answered', {'assessment_id': aid}, source_json, stamp)
        return _get(conn, sid, aid, scope)


def _check_results(criteria, answer, results):
    if not isinstance(results, list) or len(results) != len(criteria):
        raise ValueError('必须逐项评估所有判分要点')
    checked, seen = [], set()
    for item in results:
        if not isinstance(item, dict) or set(item) != {'criterion_index', 'result', 'evidence_quote', 'reason'}:
            raise ValueError('每项评估必须包含要点序号、结果、作答引用和理由')
        index = item['criterion_index']
        if type(index) is not int or index < 0 or index >= len(criteria) or index in seen:
            raise ValueError('判分要点序号无效或重复')
        seen.add(index)
        result = item['result']
        if result not in RESULTS:
            raise ValueError('未知的要点评估结果')
        quote = store.text(item['evidence_quote'], '作答引用', 2000, empty=result == 'not_met')
        if quote and quote not in answer:
            raise ValueError('评估引用必须来自已保存的作答原文，不能编造证据')
        reason = store.text(item['reason'], '判分理由', 1500)
        checked.append({'criterion_index': index, 'result': result, 'evidence_quote': quote, 'reason': reason})
    checked.sort(key=lambda x: x['criterion_index'])
    outcome = ('passed' if all(x['result'] == 'met' for x in checked) else
               'failed' if all(x['result'] == 'not_met' for x in checked) else 'partial')
    return checked, outcome


def grade(sid, aid, results, summary, next_step, *, scope=None, revision, subject_revision, source):
    _revision(revision)
    _revision(subject_revision)
    summary, next_step = store.text(summary, '评估总结', 1500), store.text(next_step, '下一步建议', 1000)
    source_json, stamp = store._source(source), store.now()
    with store.connection(write=True) as conn:
        store._subject(conn, sid, scope, subject_revision)
        assessment = _get(conn, sid, aid, scope, revision)
        if assessment['status'] != 'awaiting_review' or not assessment['answer']:
            raise ValueError('只有已保存真实作答且尚未评估的记录可以判分')
        checked, verdict = _check_results(assessment['criteria'], assessment['answer'], results)
        conn.execute("""UPDATE learning_assessments SET results_json=?,verdict=?,summary=?,next_step=?,grade_source_json=?,
                     status='graded',revision=revision+1,updated_at=? WHERE id=?""",
                     (json.dumps(checked, ensure_ascii=False), verdict, summary, next_step, source_json, stamp, aid))
        nid = assessment['node_id']
        open_mistakes = conn.execute("SELECT 1 FROM misconceptions WHERE node_id=? AND status='open'", (nid,)).fetchone()
        status = 'learned' if verdict == 'passed' and not open_mistakes else 'needs_review'
        note = '本次评估' + VERDICTS[verdict] + '。' + next_step
        if verdict == 'passed' and open_mistakes:
            note += ' 仍有未解决错因，请继续复习。'
        conn.execute('UPDATE nodes SET status=?,note=?,updated_at=? WHERE id=?', (status, note[:1500], stamp, nid))
        store._advance(conn, sid, nid, stamp)
        store._event(conn, sid, nid, 'assessment_graded', {'assessment_id': aid, 'verdict': verdict, 'note': summary}, source_json, stamp)
        return _get(conn, sid, aid, scope)


def cancel(sid, aid, *, scope=None, revision, source):
    _revision(revision)
    source_json, stamp = store._source(source), store.now()
    with store.connection(write=True) as conn:
        assessment = _get(conn, sid, aid, scope, revision)
        if assessment['status'] not in ('awaiting_answer', 'awaiting_review'):
            raise ValueError('只能取消尚未完成的评估；已完成的结论作为历史保留')
        conn.execute("UPDATE learning_assessments SET status='cancelled',revision=revision+1,updated_at=? WHERE id=?", (stamp, aid))
        conn.execute('UPDATE subjects SET revision=revision+1,updated_at=? WHERE id=?', (stamp, sid))
        store._event(conn, sid, assessment['node_id'], 'assessment_cancelled', {'assessment_id': aid}, source_json, stamp)
        return _get(conn, sid, aid, scope)
