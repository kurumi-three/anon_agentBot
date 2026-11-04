"""Bounded SQLite learning records with scope checks and optimistic revisions."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sqlite3
import uuid

from personai.config import get_personai_dir

STATUSES = {'not_started': '未开始', 'learning': '学习中', 'needs_review': '需要复习', 'learned': '已学过'}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS subjects (
 id TEXT PRIMARY KEY, channel TEXT NOT NULL, scope TEXT NOT NULL,
 title TEXT NOT NULL, title_key TEXT NOT NULL, goal TEXT NOT NULL,
 current_node TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 1,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(channel,scope,title_key));
CREATE TABLE IF NOT EXISTS nodes (
 id TEXT PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
 position INTEGER NOT NULL, title TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'not_started' CHECK(status IN ('not_started','learning','needs_review','learned')),
 note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL, UNIQUE(subject_id,position));
CREATE TABLE IF NOT EXISTS misconceptions (
 id TEXT PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
 node_id TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
 topic TEXT NOT NULL, topic_key TEXT NOT NULL, misunderstanding TEXT NOT NULL,
 correction TEXT NOT NULL, follow_up TEXT NOT NULL, source_json TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(node_id,topic_key));
CREATE TABLE IF NOT EXISTS learning_events (
 id INTEGER PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
 node_id TEXT NOT NULL, kind TEXT NOT NULL, details_json TEXT NOT NULL, source_json TEXT NOT NULL,
 created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS subjects_scope ON subjects(channel,scope,updated_at);
CREATE INDEX IF NOT EXISTS events_subject ON learning_events(subject_id,id);
'''


from .assessment_schema import SCHEMA as ASSESSMENT_SCHEMA
SCHEMA += ASSESSMENT_SCHEMA


class Conflict(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def text(value, label, maximum, *, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > maximum:
        raise ValueError(f'{label}不能为空且最多 {maximum} 字' if not empty else f'{label}最多 {maximum} 字')
    return value.strip()


def validate_scope(scope):
    if not isinstance(scope, tuple) or len(scope) != 2 or scope[0] not in ('desktop', 'qq', 'task'):
        raise ValueError('学习记录的会话范围无效')
    text(scope[1], '空间', 300, empty=scope[0] == 'desktop')
    return scope


@contextmanager
def connection(*, write=False):
    path = get_personai_dir() / 'learning' / 'learning.db'
    if not write and not path.exists():
        yield None
        return
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path.resolve().as_uri() + ('?mode=rwc' if write else '?mode=ro'), uri=True, timeout=3)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA foreign_keys=ON')
        if write:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript(SCHEMA)
        conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield conn
        if write:
            conn.commit()
    finally:
        conn.close()


def _subject(conn, subject_id, scope=None, revision=None):
    row = conn.execute('SELECT * FROM subjects WHERE id=?', (text(subject_id, '科目 ID', 80),)).fetchone() if conn else None
    if row is None or (scope is not None and (row['channel'], row['scope']) != validate_scope(scope)):
        raise ValueError('当前范围内没有这个科目，请先读取学习进度')
    if revision is not None and (type(revision) is not int or row['revision'] != revision):
        raise Conflict('学习记录已变化，请刷新进度后重试')
    return dict(row)


def _source(source):
    if not isinstance(source, dict) or source.get('kind') not in ('conversation', 'manual'):
        raise ValueError('学习记录必须注明来源')
    result = {'kind': source['kind']}
    for key in ('session_id', 'turn_id', 'user_text'):
        result[key] = text(source.get(key, ''), key, 6000 if key == 'user_text' else 100, empty=True)
    if source['kind'] == 'conversation' and not all(result[k] for k in ('session_id', 'turn_id', 'user_text')):
        raise ValueError('缺少学习记录的对话来源')
    return json.dumps(result, ensure_ascii=False)


def _event(conn, sid, nid, kind, details, source, stamp):
    conn.execute('INSERT INTO learning_events(subject_id,node_id,kind,details_json,source_json,created_at) VALUES(?,?,?,?,?,?)',
                 (sid, nid, kind, json.dumps(details, ensure_ascii=False), source, stamp))


def _advance(conn, sid, nid, stamp):
    conn.execute('UPDATE subjects SET current_node=?, revision=revision+1, updated_at=? WHERE id=?', (nid, stamp, sid))


def create_subject(scope, title, goal, nodes, *, source):
    channel, space = validate_scope(scope)
    title, goal = text(title, '科目名称', 80), text(goal, '学习目标', 1000, empty=True)
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 40:
        raise ValueError('请提供 1—40 个按学习顺序排列的知识点')
    titles = [text(n, '知识点', 120) for n in nodes]
    if len(set(n.casefold() for n in titles)) != len(titles):
        raise ValueError('知识点名称不能重复')
    source_json, stamp, sid = _source(source), now(), uuid.uuid4().hex
    with connection(write=True) as conn:
        if conn.execute('SELECT COUNT(*) FROM subjects WHERE channel=? AND scope=?', scope).fetchone()[0] >= 40:
            raise ValueError('当前范围最多保留 40 个科目，请先整理旧记录')
        try:
            conn.execute('INSERT INTO subjects(id,channel,scope,title,title_key,goal,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                         (sid, channel, space, title, title.casefold(), goal, stamp, stamp))
        except sqlite3.IntegrityError as exc:
            raise ValueError('已有同名科目，请读取已有进度，避免重复创建') from exc
        for index, name in enumerate(titles):
            conn.execute('INSERT INTO nodes(id,subject_id,position,title,updated_at) VALUES(?,?,?,?,?)',
                         (uuid.uuid4().hex, sid, index, name, stamp))
        _event(conn, sid, '', 'created', {'title': title, 'nodes': titles}, source_json, stamp)
        return _detail(conn, sid, scope)


def list_subjects(scope=None):
    with connection() as conn:
        if conn is None:
            return []
        where, values = (' WHERE channel=? AND scope=?', validate_scope(scope)) if scope is not None else ('', ())
        rows = conn.execute('SELECT * FROM subjects' + where + ' ORDER BY updated_at DESC,id LIMIT 200', values).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            counts = dict(conn.execute('SELECT status,COUNT(*) FROM nodes WHERE subject_id=? GROUP BY status', (row['id'],)))
            item['counts'] = {s: counts.get(s, 0) for s in STATUSES}
            item['open_mistakes'] = conn.execute("SELECT COUNT(*) FROM misconceptions WHERE subject_id=? AND status='open'", (row['id'],)).fetchone()[0]
            results.append(item)
        return results


def _detail(conn, sid, scope=None):
    result = _subject(conn, sid, scope)
    result['nodes'] = [dict(r) for r in conn.execute('SELECT * FROM nodes WHERE subject_id=? ORDER BY position', (sid,))]
    result['misconceptions'] = []
    for row in conn.execute('SELECT * FROM misconceptions WHERE subject_id=? ORDER BY updated_at DESC,id LIMIT 120', (sid,)):
        item = dict(row)
        item['source'] = json.loads(item.pop('source_json'))
        result['misconceptions'].append(item)
    result['events'] = []
    for row in conn.execute('SELECT * FROM learning_events WHERE subject_id=? ORDER BY id DESC LIMIT 30', (sid,)):
        item = dict(row)
        item['details'] = json.loads(item.pop('details_json'))
        item['source'] = json.loads(item.pop('source_json'))
        result['events'].append(item)
    active = next((n for n in result['nodes'] if n['id'] == result['current_node'] and n['status'] != 'learned'), None)
    review = next((n for n in result['nodes'] if n['status'] == 'needs_review'), None)
    remaining = next((n for n in result['nodes'] if n['status'] != 'learned'), None)
    result['next_node'] = review or active or remaining
    from .assessments import summaries
    result['assessments'] = summaries(conn, sid)
    return result


def get_subject(sid, scope=None):
    with connection() as conn:
        return _detail(conn, sid, scope)


def update_node(sid, nid, status, note, *, scope=None, revision, source, resolved_ids=()):
    if type(revision) is not int or revision < 1:
        raise Conflict('请先读取最新学习进度，再提交修改')
    if status not in STATUSES:
        raise ValueError('未知的学习进度')
    note, source_json, stamp = text(note, '进度说明', 1500), _source(source), now()
    if not isinstance(resolved_ids, (list, tuple)) or len(resolved_ids) > 40 or any(not isinstance(x, str) for x in resolved_ids):
        raise ValueError('已解决错因列表无效')
    with connection(write=True) as conn:
        _subject(conn, sid, scope, revision)
        if conn.execute('SELECT 1 FROM nodes WHERE id=? AND subject_id=?', (nid, sid)).fetchone() is None:
            raise ValueError('知识点不属于当前科目')
        for mid in set(resolved_ids):
            changed = conn.execute("UPDATE misconceptions SET status='resolved',updated_at=? WHERE id=? AND subject_id=? AND node_id=?", (stamp, mid, sid, nid)).rowcount
            if not changed:
                raise ValueError('要解决的错因不属于这个知识点')
        unresolved = conn.execute("SELECT 1 FROM misconceptions WHERE subject_id=? AND node_id=? AND status='open'", (sid, nid)).fetchone()
        if status == 'learned' and unresolved:
            raise ValueError('这个知识点仍有未解决错因，请先复习或明确标记已解决的条目')
        conn.execute('UPDATE nodes SET status=?,note=?,updated_at=? WHERE id=?', (status, note, stamp, nid))
        _advance(conn, sid, nid, stamp)
        _event(conn, sid, nid, 'progress', {'status': status, 'note': note, 'resolved_ids': list(resolved_ids)}, source_json, stamp)
        return _detail(conn, sid, scope)


def record_misconception(sid, nid, topic, misunderstanding, correction, follow_up, *, scope=None, revision, source):
    if type(revision) is not int or revision < 1:
        raise Conflict('请先读取最新学习进度，再提交修改')
    topic = text(topic, '错因主题', 120)
    misunderstanding = text(misunderstanding, '原有理解', 1500)
    correction = text(correction, '纠正说明', 1500)
    follow_up = text(follow_up, '下一步练习', 1000)
    source_json, stamp = _source(source), now()
    with connection(write=True) as conn:
        _subject(conn, sid, scope, revision)
        if conn.execute('SELECT 1 FROM nodes WHERE id=? AND subject_id=?', (nid, sid)).fetchone() is None:
            raise ValueError('知识点不属于当前科目')
        exists = conn.execute('SELECT id FROM misconceptions WHERE node_id=? AND topic_key=?', (nid, topic.casefold())).fetchone()
        if not exists and conn.execute('SELECT COUNT(*) FROM misconceptions WHERE subject_id=?', (sid,)).fetchone()[0] >= 120:
            raise ValueError('当前科目错因条目已达 120 条，请在后台整理后再记录')
        mid = exists['id'] if exists else uuid.uuid4().hex
        conn.execute('''INSERT INTO misconceptions(id,subject_id,node_id,topic,topic_key,misunderstanding,correction,follow_up,source_json,created_at,updated_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(node_id,topic_key) DO UPDATE SET
                     misunderstanding=excluded.misunderstanding, correction=excluded.correction,
                     follow_up=excluded.follow_up, source_json=excluded.source_json, status='open',updated_at=excluded.updated_at''',
                     (mid, sid, nid, topic, topic.casefold(), misunderstanding, correction, follow_up, source_json, stamp, stamp))
        conn.execute("UPDATE nodes SET status='needs_review',updated_at=? WHERE id=?", (stamp, nid))
        _advance(conn, sid, nid, stamp)
        _event(conn, sid, nid, 'misconception', {'id': mid, 'topic': topic, 'misunderstanding': misunderstanding,
               'correction': correction, 'follow_up': follow_up}, source_json, stamp)
        return _detail(conn, sid, scope)


def delete_subject(sid, revision):
    if type(revision) is not int or revision < 1:
        raise Conflict('请先读取最新学习进度，再删除')
    with connection(write=True) as conn:
        _subject(conn, sid, revision=revision)
        conn.execute('DELETE FROM subjects WHERE id=?', (sid,))
